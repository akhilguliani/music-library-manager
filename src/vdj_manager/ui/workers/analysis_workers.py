"""Workers for audio analysis operations with parallel processing.

Every worker runs its per-track job through
``analysis.batch_runner.run_tracks`` (the loop the CLI uses), so a GUI run
gets the same protection: a crashing decoder only fails its own track, a
drive that drops out pauses the run instead of failing every track, and the
run waits while macOS reports thermal pressure. Pause, resume and cancel
come from PausableAnalysisWorker.
"""

import functools
import logging
import multiprocessing
import os
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

from PySide6.QtCore import QMutex, QThread, QWaitCondition, Signal

from vdj_manager.core.models import Song

from ...analysis.batch_runner import Item, RunControl, RunGuards, run_tracks, tensorflow_workers
from ...analysis.stderr import suppress_stderr
from ...files.validator import volume_root
from ...player.paths import media_path


def _no_result(result: dict) -> bool:
    """Whether a job found nothing for its track. Such a track is run again
    if the music drive dropped out while it was being processed."""
    status = str(result.get("status", ""))
    return status in ("failed", "none", "ok (unknown)") or status.startswith("error")


def _offline(file_path: str) -> bool:
    """Whether the file is on a ``/Volumes`` drive that is not mounted."""
    root = volume_root(file_path)
    return root is not None and not os.path.ismount(root)


def _music_volume(paths: list[str]) -> str | None:
    """The ``/Volumes/<name>`` most of the tracks are on, if any."""
    roots = Counter(root for root in map(volume_root, paths) if root)
    return roots.most_common(1)[0][0] if roots else None


# ------------------------------------------------------------------
# Top-level worker functions (required for ProcessPoolExecutor pickling)
# ------------------------------------------------------------------

# Process-level cache for expensive objects. A pool subprocess handles many
# files, so caching the AnalysisCache connection and analyzer/backend
# objects avoids redundant construction per file.
_process_cache: dict = {}


def _analyze_energy_single(file_path: str, cache_db_path: str | None = None) -> dict:
    """Analyze energy for a single file in a subprocess.

    Caches AnalysisCache and EnergyAnalyzer at process level so they
    are reused across files within the same subprocess.

    Returns:
        Dict with file_path, format, energy (int|None), and status.
    """
    fmt = Path(file_path).suffix.lower()
    try:
        cache = None
        if cache_db_path:
            if "analysis_cache" not in _process_cache:
                from vdj_manager.analysis.analysis_cache import AnalysisCache

                _process_cache["analysis_cache"] = AnalysisCache(db_path=Path(cache_db_path))
            cache = _process_cache["analysis_cache"]
            cached = cache.get(file_path, "energy")
            if cached is not None:
                return {
                    "file_path": file_path,
                    "format": fmt,
                    "energy": int(cached),
                    "status": "cached",
                }

        if "energy_analyzer" not in _process_cache:
            from vdj_manager.analysis.energy import EnergyAnalyzer

            _process_cache["energy_analyzer"] = EnergyAnalyzer()
        analyzer = _process_cache["energy_analyzer"]

        with suppress_stderr():
            energy = analyzer.analyze(file_path)
        if energy is not None:
            if cache is not None:
                cache.put(file_path, "energy", str(energy))
            return {"file_path": file_path, "format": fmt, "energy": energy, "status": "ok"}
        return {"file_path": file_path, "format": fmt, "energy": None, "status": "failed"}
    except Exception as e:
        return {"file_path": file_path, "format": fmt, "energy": None, "status": f"error: {e}"}


def _analyze_mood_single(
    file_path: str,
    cache_db_path: str | None = None,
    artist: str | None = None,
    title: str | None = None,
    lastfm_api_key: str | None = None,
    enable_online: bool = False,
    skip_cache: bool = False,
    model_name: str = "mtg-jamendo",
    threshold: float = 0.1,
    max_tags: int = 5,
) -> dict:
    """Analyze mood for a single file in a subprocess.

    When enable_online is True and artist+title are available, tries
    online lookup (Last.fm -> MusicBrainz) before falling back to
    local model analysis.

    Args:
        skip_cache: If True, ignore cached results and re-analyze.
        model_name: Backend model to use ("mtg-jamendo" or "heuristic").
        threshold: Minimum confidence for multi-label selection.
        max_tags: Maximum number of mood tags per track.

    Returns:
        Dict with file_path, format, mood (str), mood_tags (list), and status.
    """
    fmt = Path(file_path).suffix.lower()
    try:
        from vdj_manager.analysis.mood_backend import MoodModel, cache_key_for_model

        cache_type = cache_key_for_model(MoodModel(model_name))

        cache = None
        if cache_db_path:
            if "analysis_cache" not in _process_cache:
                from vdj_manager.analysis.analysis_cache import AnalysisCache

                _process_cache["analysis_cache"] = AnalysisCache(db_path=Path(cache_db_path))
            cache = _process_cache["analysis_cache"]
            if skip_cache:
                cache.invalidate(file_path)
            else:
                cached = cache.get(file_path, cache_type)
                if cached is not None:
                    mood_tags = cached.split(",")
                    return {
                        "file_path": file_path,
                        "format": fmt,
                        "mood": ", ".join(mood_tags),
                        "mood_tags": mood_tags,
                        "status": "cached",
                    }

        # Try online lookup first
        if enable_online and artist and title:
            from vdj_manager.analysis.online_mood import lookup_online_mood

            mood, source = lookup_online_mood(artist, title, lastfm_api_key)
            if mood:
                mood_tags = [mood]
                if cache is not None:
                    cache.put(file_path, cache_type, mood)
                return {
                    "file_path": file_path,
                    "format": fmt,
                    "mood": mood,
                    "mood_tags": mood_tags,
                    "status": f"ok ({source})",
                }

        # Fall back to local model analysis
        from vdj_manager.analysis.mood_backend import get_backend

        backend_key = f"mood_backend:{model_name}"
        if backend_key not in _process_cache:
            _process_cache[backend_key] = get_backend(MoodModel(model_name))
        backend = _process_cache[backend_key]

        with suppress_stderr():
            mood_tags = backend.get_mood_tags(file_path, threshold, max_tags)
        if mood_tags:
            mood_str = ", ".join(mood_tags)
            if cache is not None:
                cache.put(file_path, cache_type, ",".join(mood_tags))
            return {
                "file_path": file_path,
                "format": fmt,
                "mood": mood_str,
                "mood_tags": mood_tags,
                "status": f"ok (local:{model_name})",
            }

        # Try fallback model (mtg-jamendo ↔ heuristic)
        fallback_name = "heuristic" if model_name == "mtg-jamendo" else "mtg-jamendo"
        try:
            fallback_key = f"mood_backend:{fallback_name}"
            if fallback_key not in _process_cache:
                _process_cache[fallback_key] = get_backend(MoodModel(fallback_name))
            fallback = _process_cache[fallback_key]
            if fallback.is_available:
                with suppress_stderr():
                    mood_tags = fallback.get_mood_tags(file_path, threshold, max_tags)
                if mood_tags:
                    mood_str = ", ".join(mood_tags)
                    if cache is not None:
                        cache.put(file_path, cache_type, ",".join(mood_tags))
                    return {
                        "file_path": file_path,
                        "format": fmt,
                        "mood": mood_str,
                        "mood_tags": mood_tags,
                        "status": f"ok (local:{fallback_name})",
                    }
        except Exception:
            pass

        # Last resort — never return "failed". Not cached while the file's
        # drive is unmounted: the track is retried once the drive is back.
        if cache is not None and not _offline(file_path):
            cache.put(file_path, cache_type, "unknown")
        return {
            "file_path": file_path,
            "format": fmt,
            "mood": "unknown",
            "mood_tags": ["unknown"],
            "status": "ok (unknown)",
        }
    except Exception as e:
        logger.warning("Mood analysis failed for %s: %s", file_path, e)
        return {
            "file_path": file_path,
            "format": fmt,
            "mood": "unknown",
            "mood_tags": ["unknown"],
            "status": "ok (unknown)",
        }


def _fetch_genre_single(
    file_path: str,
    cache_db_path: str | None = None,
    artist: str | None = None,
    title: str | None = None,
    lastfm_api_key: str | None = None,
    enable_online: bool = False,
    skip_cache: bool = False,
) -> dict:
    """Fetch genre for a single file in a subprocess.

    Two-pass approach:
    1. Read embedded file tags via FileTagEditor (fast, no network).
    2. If no genre found and online enabled, try Last.fm / MusicBrainz.

    Returns:
        Dict with file_path, format, genre (str|None), source, and status.
    """
    fmt = Path(file_path).suffix.lower()
    try:
        cache = None
        if cache_db_path:
            if "analysis_cache" not in _process_cache:
                from vdj_manager.analysis.analysis_cache import AnalysisCache

                _process_cache["analysis_cache"] = AnalysisCache(db_path=Path(cache_db_path))
            cache = _process_cache["analysis_cache"]
            if skip_cache:
                cache.invalidate(file_path, "genre")
            else:
                cached = cache.get(file_path, "genre")
                if cached is not None:
                    return {
                        "file_path": file_path,
                        "format": fmt,
                        "genre": cached,
                        "source": "cache",
                        "status": "cached",
                    }

        # Pass 1: Read embedded file tags
        if os.path.isfile(file_path):
            from vdj_manager.files.id3_editor import FileTagEditor

            if "file_tag_editor" not in _process_cache:
                _process_cache["file_tag_editor"] = FileTagEditor()
            editor = _process_cache["file_tag_editor"]

            try:
                file_tags = editor.read_tags(file_path)
                raw_genre = file_tags.get("genre")
                if raw_genre and raw_genre.strip():
                    from vdj_manager.analysis.online_genre import normalize_genre

                    genre = normalize_genre(raw_genre)
                    if genre:
                        if cache is not None:
                            cache.put(file_path, "genre", genre)
                        return {
                            "file_path": file_path,
                            "format": fmt,
                            "genre": genre,
                            "source": "file-tag",
                            "status": "ok (file-tag)",
                        }
            except Exception:
                logger.debug("Failed to read file tags for %s", file_path)

        # Pass 2: Online lookup
        if enable_online and artist and title:
            from vdj_manager.analysis.online_genre import lookup_online_genre

            online_genre, source = lookup_online_genre(artist, title, lastfm_api_key)
            if online_genre:
                if cache is not None:
                    cache.put(file_path, "genre", online_genre)
                return {
                    "file_path": file_path,
                    "format": fmt,
                    "genre": online_genre,
                    "source": source,
                    "status": f"ok ({source})",
                }

        return {
            "file_path": file_path,
            "format": fmt,
            "genre": None,
            "source": "none",
            "status": "none",
        }
    except Exception as e:
        return {
            "file_path": file_path,
            "format": fmt,
            "genre": None,
            "source": "none",
            "status": f"error: {e}",
        }


def _import_mik_single(file_path: str, cache_db_path: str | None = None) -> dict:
    """Import MIK tags for a single file in a subprocess.

    Returns:
        Dict with file_path, format, energy, key, and status.
    """
    fmt = Path(file_path).suffix.lower()
    try:
        cache = None
        if cache_db_path:
            if "analysis_cache" not in _process_cache:
                from vdj_manager.analysis.analysis_cache import AnalysisCache

                _process_cache["analysis_cache"] = AnalysisCache(db_path=Path(cache_db_path))
            cache = _process_cache["analysis_cache"]
            cached = cache.get(file_path, "mik")
            if cached is not None:
                # cached format: "energy:key" e.g. "8:Am" or ":Am" or "8:"
                parts = cached.split(":", 1)
                energy = int(parts[0]) if parts[0] else None
                key = parts[1] if len(parts) > 1 and parts[1] else None
                if energy or key:
                    return {
                        "file_path": file_path,
                        "format": fmt,
                        "energy": energy,
                        "key": key,
                        "status": "cached",
                    }

        from vdj_manager.analysis.audio_features import MixedInKeyReader

        reader = MixedInKeyReader()
        mik_data = reader.read_tags(file_path)
        if mik_data.get("energy") or mik_data.get("key"):
            if cache is not None:
                energy_str = str(mik_data.get("energy") or "")
                key_str = mik_data.get("key") or ""
                cache.put(file_path, "mik", f"{energy_str}:{key_str}")
            return {
                "file_path": file_path,
                "format": fmt,
                "energy": mik_data.get("energy"),
                "key": mik_data.get("key"),
                "status": "found",
            }
        return {
            "file_path": file_path,
            "format": fmt,
            "energy": None,
            "key": None,
            "status": "none",
        }
    except Exception as e:
        return {
            "file_path": file_path,
            "format": fmt,
            "energy": None,
            "key": None,
            "status": f"error: {e}",
        }


# ------------------------------------------------------------------
# Pausable analysis worker base
# ------------------------------------------------------------------


class PausableAnalysisWorker(QThread):
    """Base class for analysis workers with pause/resume/cancel.

    Extends QThread directly with pause/resume threading primitives.
    Compatible with ProgressWidget.connect_worker() via matching signals.

    Signals:
        progress: (current, total, percent) for ProgressWidget.
        result_ready: (dict) streamed per-result for ConfigurableResultsTable.
        status_changed: (str) for ProgressWidget status tracking.
        finished_work: (object) result dict on completion.
        error: (str) error message.
        notice: (str) run message, e.g. waiting for a drive or for thermals.
    """

    progress = Signal(int, int, float)  # current, total, percent
    result_ready = Signal(dict)  # per-file result dict
    status_changed = Signal(str)  # status string
    finished_work = Signal(object)  # result dict
    error = Signal(str)  # error message
    notice = Signal(str)  # run message (waiting for a drive, thermal pause)

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self._mutex = QMutex()
        self._pause_condition = QWaitCondition()
        self._is_paused = False
        self._is_cancelled = False

    @property
    def is_paused(self) -> bool:
        return self._is_paused

    @property
    def is_cancelled(self) -> bool:
        return self._is_cancelled

    def pause(self) -> None:
        """Request pause after current item."""
        self._mutex.lock()
        try:
            self._is_paused = True
            self.status_changed.emit("paused")
        finally:
            self._mutex.unlock()

    def resume(self) -> None:
        """Resume from pause."""
        self._mutex.lock()
        try:
            self._is_paused = False
            self.status_changed.emit("running")
            self._pause_condition.wakeAll()
        finally:
            self._mutex.unlock()

    def cancel(self) -> None:
        """Request cancellation."""
        self._mutex.lock()
        try:
            self._is_cancelled = True
            self._is_paused = False
            self.status_changed.emit("cancelled")
            self._pause_condition.wakeAll()
        finally:
            self._mutex.unlock()

    def _wait_if_paused(self) -> bool:
        """Block while paused, return False if cancelled."""
        self._mutex.lock()
        try:
            while self._is_paused and not self._is_cancelled:
                self._pause_condition.wait(self._mutex)
            return not self._is_cancelled
        finally:
            self._mutex.unlock()

    def _check_cancelled(self) -> bool:
        """Non-blocking cancel check."""
        self._mutex.lock()
        try:
            return self._is_cancelled
        finally:
            self._mutex.unlock()

    def _sleep(self, seconds: float) -> None:
        """Sleep that returns at once on cancel."""
        self._mutex.lock()
        try:
            if not self._is_cancelled:
                self._pause_condition.wait(self._mutex, int(seconds * 1000))
        finally:
            self._mutex.unlock()

    def _notice(self, message: str) -> None:
        logger.info(message)
        self.notice.emit(message)

    def _run_tracks(
        self,
        job: Callable[..., dict],
        tracks: list[Song],
        args: Callable[[Song, str], tuple],
        workers: int,
        record: Callable[[dict], None],
        blank: dict[str, Any],
        thermal: bool = False,
    ) -> list[dict]:
        """Run ``job(*args(track, local_path))`` for every track with crash
        isolation, the drive guard, pause and cancel; returns the results,
        each passed to ``record`` (counts, ``tag_updates``) and then streamed
        via ``result_ready``.

        The job reads the local file (a ``D:/...`` database path resolved to
        the external drive, as the CLI does; cache entries are keyed by it).
        Results carry the database path again, so the panel can look the
        song up.

        ``blank`` = the job's result fields for a track whose worker process
        crashed. ``thermal``: wait while macOS reports thermal pressure
        (for CPU-heavy jobs).
        """
        results: list[dict] = []
        if not tracks:
            return results
        # Two database entries can point at one file: it is analysed once.
        db_paths: dict[str, list[str]] = {}
        items: list[Item] = []
        for track in tracks:
            local = media_path(track.file_path)
            if local not in db_paths:
                items.append((local, args(track, local)))
            db_paths.setdefault(local, []).append(track.file_path)

        def on_result(found: dict) -> None:
            for db_path in db_paths[found["file_path"]]:
                result = {**found, "file_path": db_path}
                record(result)
                results.append(result)
                self.result_ready.emit(result)
                self._emit_progress(len(results), len(tracks))

        def crashed(path: str) -> dict:
            return {
                "file_path": path,
                "format": Path(path).suffix.lower(),
                **blank,
                "status": "error: worker process crashed while processing this file",
            }

        run_tracks(
            job,
            items,
            workers=workers,
            on_result=on_result,
            log=self._notice,
            guards=RunGuards(volume=_music_volume([path for path, _ in items]), thermal=thermal),
            control=RunControl(
                paused=lambda: self._is_paused,
                wait_if_paused=self._wait_if_paused,
                cancelled=self._check_cancelled,
                sleep=self._sleep,
            ),
            is_error=_no_result,
            crashed=crashed,
        )
        return results

    def _emit_progress(self, current: int, total: int) -> None:
        """Emit progress signal with percent."""
        percent = (current / total * 100) if total > 0 else 0.0
        self.progress.emit(current, total, percent)

    def do_work(self) -> dict:
        """Override in subclass."""
        raise NotImplementedError

    def run(self) -> None:
        """Execute do_work with status signals."""
        try:
            self.status_changed.emit("running")
            result = self.do_work()
            if not self._is_cancelled:
                self.status_changed.emit("completed")
            self.finished_work.emit(result)
        except Exception as e:
            self.status_changed.emit("failed")
            self.error.emit(str(e))


# ------------------------------------------------------------------
# Worker classes
# ------------------------------------------------------------------
#
# None of these workers mutates the database. Each result dict carries
# ``tag_updates`` so the panel applies the change on the main thread.


def _cpu_workers() -> int:
    return max(1, multiprocessing.cpu_count() - 1)


def _artist_title(track: Song) -> tuple[str, str]:
    tags = track.tags
    return ((tags.author or "") if tags else "", (tags.title or "") if tags else "")


class EnergyWorker(PausableAnalysisWorker):
    """Analyzes energy levels in parallel, streaming results via result_ready."""

    def __init__(
        self,
        tracks: list[Song],
        max_workers: int | None = None,
        cache_db_path: str | None = None,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._tracks = tracks
        self._max_workers = max_workers or _cpu_workers()
        self._cache_db_path = cache_db_path

    def do_work(self) -> dict:
        counts = {"analyzed": 0, "failed": 0, "cached": 0}

        def record(result: dict) -> None:
            status = result["status"]
            if status in ("ok", "cached") and result["energy"] is not None:
                result["tag_updates"] = {"Grouping": str(result["energy"])}
                counts["cached" if status == "cached" else "analyzed"] += 1
            else:
                counts["failed"] += 1

        results = self._run_tracks(
            _analyze_energy_single,
            self._tracks,
            lambda track, local: (local, self._cache_db_path),
            self._max_workers,
            record,
            {"energy": None},
            thermal=True,
        )
        return {**counts, "results": results}


class MIKImportWorker(PausableAnalysisWorker):
    """Imports Mixed In Key energy and key from file tags in parallel."""

    def __init__(
        self,
        tracks: list[Song],
        max_workers: int | None = None,
        cache_db_path: str | None = None,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._tracks = tracks
        self._max_workers = max_workers or _cpu_workers()
        self._cache_db_path = cache_db_path

    def do_work(self) -> dict:
        counts = {"found": 0, "updated": 0}
        existing_energy = {t.file_path: t.energy for t in self._tracks}

        def record(result: dict) -> None:
            if result["status"] in ("found", "cached"):
                counts["found"] += 1
                tag_updates = {}
                if result.get("energy") and not existing_energy.get(result["file_path"]):
                    tag_updates["Grouping"] = str(result["energy"])
                if result.get("key"):
                    tag_updates["Key"] = result["key"]
                if tag_updates:
                    result["tag_updates"] = tag_updates
                    counts["updated"] += 1
                    result["status"] = "updated"
                else:
                    result["status"] = "exists"

        results = self._run_tracks(
            _import_mik_single,
            self._tracks,
            lambda track, local: (local, self._cache_db_path),
            self._max_workers,
            record,
            {"energy": None, "key": None},
        )
        return {**counts, "results": results}


class MoodWorker(PausableAnalysisWorker):
    """Analyzes mood in parallel: online lookup (Last.fm / MusicBrainz) with
    a local-model fallback. Multi-label: writes several mood hashtags to
    User2 (e.g. "#happy #uplifting #summer")."""

    def __init__(
        self,
        tracks: list[Song],
        max_workers: int | None = None,
        cache_db_path: str | None = None,
        enable_online: bool = False,
        lastfm_api_key: str | None = None,
        skip_cache: bool = False,
        model_name: str = "mtg-jamendo",
        threshold: float = 0.1,
        max_tags: int = 5,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._tracks = tracks
        self._max_workers = max_workers or _cpu_workers()
        self._cache_db_path = cache_db_path
        self._enable_online = enable_online
        self._lastfm_api_key = lastfm_api_key
        self._skip_cache = skip_cache
        self._model_name = model_name
        self._threshold = threshold
        self._max_tags = max_tags

    def _worker_count(self) -> int:
        """One worker online (rate limits); TensorFlow models are capped
        like the CLI's (more workers only cost memory)."""
        if self._enable_online:
            return 1
        if self._model_name == "mtg-jamendo":
            return min(self._max_workers, tensorflow_workers())
        return self._max_workers

    def do_work(self) -> dict:
        if not self._enable_online:
            from vdj_manager.analysis.mood_backend import MoodModel, get_backend

            backend = get_backend(MoodModel(self._model_name))
            if not backend.is_available:
                return {
                    "analyzed": 0,
                    "failed": 0,
                    "cached": 0,
                    "results": [],
                    "error": f"Backend '{self._model_name}' is not available "
                    "(essentia-tensorflow not installed)",
                }

        from vdj_manager.analysis.mood_backend import MOOD_TOOL_HASHTAGS

        counts = {"analyzed": 0, "failed": 0, "cached": 0}
        existing_user2 = {t.file_path: (t.tags.user2 or "") if t.tags else "" for t in self._tracks}

        def record(result: dict) -> None:
            status = result.get("status", "")
            mood_tags = result.get("mood_tags", [])
            if mood_tags and (status.startswith("ok") or status == "cached"):
                words = existing_user2.get(result["file_path"], "").split()
                if self._skip_cache:
                    # Re-analyzing: strip every known mood hashtag first
                    words = [w for w in words if w not in MOOD_TOOL_HASHTAGS]
                present = set(words)
                words += [h for h in sorted({f"#{t}" for t in mood_tags}) if h not in present]
                result["tag_updates"] = {"User2": " ".join(words).strip()}
                counts["cached" if status == "cached" else "analyzed"] += 1
            else:
                counts["failed"] += 1

        job = functools.partial(
            _analyze_mood_single,
            lastfm_api_key=self._lastfm_api_key,
            enable_online=self._enable_online,
            skip_cache=self._skip_cache,
            model_name=self._model_name,
            threshold=self._threshold,
            max_tags=self._max_tags,
        )
        results = self._run_tracks(
            job,
            self._tracks,
            lambda track, local: (local, self._cache_db_path, *_artist_title(track)),
            self._worker_count(),
            record,
            {"mood": "unknown", "mood_tags": []},
            thermal=not self._enable_online,
        )
        return {**counts, "results": results}


class GenreWorker(PausableAnalysisWorker):
    """Detects genre in parallel: embedded file tags first, then an online
    lookup (Last.fm / MusicBrainz) for tracks without one."""

    def __init__(
        self,
        tracks: list[Song],
        max_workers: int | None = None,
        cache_db_path: str | None = None,
        enable_online: bool = False,
        lastfm_api_key: str | None = None,
        skip_cache: bool = False,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._tracks = tracks
        self._max_workers = max_workers or _cpu_workers()
        self._cache_db_path = cache_db_path
        self._enable_online = enable_online
        self._lastfm_api_key = lastfm_api_key
        self._skip_cache = skip_cache

    def do_work(self) -> dict:
        counts = {"analyzed": 0, "failed": 0, "cached": 0}

        def record(result: dict) -> None:
            genre = result.get("genre")
            status = result.get("status", "")
            if genre and (status.startswith("ok") or status == "cached"):
                result["tag_updates"] = {"Genre": genre}
                counts["cached" if status == "cached" else "analyzed"] += 1
            else:
                counts["failed"] += 1

        job = functools.partial(
            _fetch_genre_single,
            lastfm_api_key=self._lastfm_api_key,
            enable_online=self._enable_online,
            skip_cache=self._skip_cache,
        )
        results = self._run_tracks(
            job,
            self._tracks,
            lambda track, local: (local, self._cache_db_path, *_artist_title(track)),
            1 if self._enable_online else self._max_workers,  # online: rate limits
            record,
            {"genre": None, "source": "none"},
        )
        return {**counts, "results": results}
