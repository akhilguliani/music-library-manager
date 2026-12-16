"""VirtualDJ's per-track level (``Scan/@Volume``) from measured loudness.

VirtualDJ stores how loud a track *is* (a linear factor: louder track,
larger value) and its auto-gain compensates for it. The value is not a gain
to apply: in a 15,000-track library it rises with integrated LUFS
(correlation 0.93, 2026-12-15), and a level of 1.0 corresponds to about
-11.5 LUFS. Writing "gain to reach the target" there, as this tool once did,
turns quiet tracks down further.

``plan_levels`` corrects the level only where VirtualDJ's own analysis is
clearly off, and leaves alone what it cannot judge:

- tracks VirtualDJ has not scanned (no ``Scan`` element): it sets the level
  itself when it scans, together with BPM and beat grid;
- tracks with a hand-set gain (``Infos/@Gain``): the DJ's trim wins;
- tracks whose loudness reading is not backed by a second, independent one
  (``confirm_levels``): a single meter can be wrong about a damaged file.
"""

from __future__ import annotations

import math
import statistics
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from ..config import VDJ_LEVEL
from ..core.database import VDJDatabase
from ..core.models import Song


def level_db(volume: float) -> float:
    """VirtualDJ's level factor in dB."""
    return 20.0 * math.log10(volume)


def volume_for(lufs: float, reference: float) -> float:
    """The level VirtualDJ would store for a track of this loudness."""
    return round(10.0 ** ((lufs - reference) / 20.0), 6)


def scan_level(song: Song) -> float | None:
    """VirtualDJ's stored level for a song, if it has a usable one."""
    volume = song.scan.volume if song.scan else None
    return volume if volume and volume > 0 else None


def valid_lufs(value: float | None) -> bool:
    """False for readings no real file has (missing, non-finite, above 0 LUFS)."""
    return value is not None and math.isfinite(value) and value <= 0


def reference_lufs(tracks: list[tuple[Song, str]], lufs: dict[str, float]) -> tuple[float, int]:
    """LUFS that corresponds to level 1.0 in this database: the median of
    (LUFS - level) over scanned, measured tracks. Falls back to the
    configured value when too few tracks have both. Returns (value, tracks used)."""
    offsets = [
        lufs[local] - level_db(level)
        for song, local in tracks
        if local in lufs and (level := scan_level(song))
    ]
    if len(offsets) < VDJ_LEVEL["min_reference_tracks"]:
        return VDJ_LEVEL["reference_lufs"], len(offsets)
    return round(statistics.median(offsets), 2), len(offsets)


def second_opinion(mik: dict[str, float], sampled: dict[str, float]) -> dict[str, float]:
    """An independent loudness reading per path: Mixed In Key's LUFS where it
    has one, else the feature layer's sampled loudness raised by
    ``sampled_offset_db`` (it reads three short windows, so a little low)."""
    shift = VDJ_LEVEL["sampled_offset_db"]
    return {path: value + shift for path, value in sampled.items()} | mik


def second_readings(local_paths: list[str]) -> dict[str, float]:
    """``second_opinion`` for these tracks from Mixed In Key's collection and
    the feature cache (both read-only)."""
    from ..analysis.analysis_cache import DEFAULT_ANALYSIS_CACHE_PATH, AnalysisCache
    from ..analysis.feature_store import load_cached_batch
    from ..analysis.mik_data import mik_lufs

    cache = AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH)
    sampled = {}
    for path, entry in load_cached_batch(cache, local_paths, with_models=False).items():
        value = entry["features"].get("loudness_integrated")
        if value is not None:
            sampled[path] = float(value)
    return second_opinion(mik_lufs(local_paths), sampled)


@dataclass
class LevelChange:
    song: Song
    local: str
    lufs: float
    current: float | None  # VirtualDJ's level now; None = empty, to be filled
    new: float
    off_db: float | None  # how far VirtualDJ's level is from the loudness (+ = it plays too loud)


_DISAGREE = "measurements disagree"


@dataclass
class LevelPlan:
    reference: float
    reference_tracks: int
    changes: list[LevelChange] = field(default_factory=list)
    kept: Counter[str] = field(default_factory=Counter)
    # Changes withdrawn because the second reading disagrees: (change, second reading)
    doubtful: list[tuple[LevelChange, float]] = field(default_factory=list)

    @property
    def fills(self) -> int:
        """Changes that fill an empty level (the others correct one)."""
        return sum(1 for change in self.changes if change.current is None)


def plan_levels(
    tracks: list[tuple[Song, str]],
    lufs: dict[str, float],
    tolerance: float = VDJ_LEVEL["tolerance_db"],
) -> LevelPlan:
    """Levels to write: missing ones, and those more than ``tolerance`` dB
    away from the measured loudness. Pass the plan through ``confirm_levels``
    before writing."""
    reference, used = reference_lufs(tracks, lufs)
    plan = LevelPlan(reference, used)
    for song, local in tracks:
        loudness = lufs.get(local)
        if loudness is None:
            plan.kept["not measured"] += 1
        elif song.scan is None:
            plan.kept["not scanned by VirtualDJ yet"] += 1
        elif song.infos and song.infos.gain:
            plan.kept["hand-set gain"] += 1
        else:
            current = scan_level(song)
            # A level below the loudness means auto-gain boosts the track too much.
            off = (loudness - reference) - level_db(current) if current else None
            if off is not None and abs(off) <= tolerance:
                plan.kept["within tolerance"] += 1
            else:
                new = volume_for(loudness, reference)
                plan.changes.append(LevelChange(song, local, loudness, current, new, off))
    return plan


def confirm_levels(
    plan: LevelPlan, second: dict[str, float], agree_db: float = VDJ_LEVEL["agree_db"]
) -> LevelPlan:
    """Keep only the changes whose loudness a second reading backs (within
    ``agree_db``); the others move to ``kept`` / ``doubtful``. A single meter
    can be wrong about a damaged file."""
    confirmed = []
    for change in plan.changes:
        other = second.get(change.local)
        if other is None:
            plan.kept["no second measurement"] += 1
        elif abs(other - change.lufs) > agree_db:
            plan.kept[_DISAGREE] += 1
            plan.doubtful.append((change, other))
        else:
            confirmed.append(change)
    plan.changes = confirmed
    return plan


def full_file_lufs(local_path: str) -> float | None:
    """Integrated loudness of the whole file in stereo, decoded with
    libsndfile: a reading that shares neither ffmpeg's decoder nor the
    mono mix of the sampled one. None when the file cannot be decoded."""
    import soundfile as sf

    from ..analysis.audio_features import stereo_integrated_loudness

    try:
        samples, rate = sf.read(local_path, dtype="float32", always_2d=True)
    except Exception:
        return None
    return stereo_integrated_loudness(samples, rate) if len(samples) else None


def settle_doubtful(
    plan: LevelPlan,
    measure: Callable[[str], float | None] = full_file_lufs,
    agree_db: float = VDJ_LEVEL["recheck_agree_db"],
) -> LevelPlan:
    """Give each doubtful change a third reading and reinstate it when that
    reading backs the measured loudness. The sampled second reading is a mono
    mix and under-reads wide-stereo recordings: 24 of 26 doubtful tracks were
    classical or piano pieces measured correctly (2026-12-16); the other two
    were damaged files, which stay doubtful."""
    still = []
    for change, other in plan.doubtful:
        third = measure(change.local)
        if third is not None and abs(third - change.lufs) <= agree_db:
            plan.changes.append(change)
        else:
            still.append((change, other))
    plan.doubtful = still
    del plan.kept[_DISAGREE]
    if still:
        plan.kept[_DISAGREE] = len(still)
    return plan


def checked_plan(
    tracks: list[tuple[Song, str]],
    lufs: dict[str, float],
    tolerance: float = VDJ_LEVEL["tolerance_db"],
    on_recheck: Callable[[int], None] | None = None,
) -> LevelPlan:
    """The plan both front ends write: ``plan_levels``, confirmed by a second
    reading, disputes settled by a third. ``on_recheck(n)`` is told before the
    (slow) third reading of ``n`` tracks. Reads caches and decodes files, so
    the GUI runs it off the main thread."""
    plan = plan_levels(tracks, lufs, tolerance)
    # Only the would-be changes need a second reading.
    confirm_levels(plan, second_readings([change.local for change in plan.changes]))
    if plan.doubtful:
        if on_recheck:
            on_recheck(len(plan.doubtful))
        settle_doubtful(plan)
    return plan


def write_levels(db: VDJDatabase, plan: LevelPlan) -> int:
    """Put the plan's levels into ``db`` (the caller guards, backs up and saves)."""
    for change in plan.changes:
        db.update_song_scan(change.song.file_path, Volume=f"{change.new:.6f}")
    return len(plan.changes)
