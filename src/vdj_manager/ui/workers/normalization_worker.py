"""Loudness workers: measure, and apply normalization, with checkpoints.

Both run through ``analysis.batch_runner.run_tracks`` like the analysis
workers: one pool for the whole run, a worker crash costs one file, a file
that failed while the music drive dropped out is run again, and the run
waits while macOS reports thermal pressure.
"""

import logging
import multiprocessing
from pathlib import Path
from typing import Any

from PySide6.QtCore import Signal

from vdj_manager.analysis.batch_runner import Item, RunControl, RunGuards, run_tracks
from vdj_manager.config import DEFAULT_LUFS_TARGET
from vdj_manager.files.validator import music_volume
from vdj_manager.normalize.measurement_cache import MeasurementCache
from vdj_manager.normalize.processor import (
    NormalizationResult,
    _measure_single_file,
    _normalize_single_file,
)
from vdj_manager.ui.models.task_state import TaskState, TaskStatus
from vdj_manager.ui.state.checkpoint_manager import CheckpointManager
from vdj_manager.ui.workers.base_worker import PausableWorker

logger = logging.getLogger(__name__)

FFMPEG = "ffmpeg"
CACHE_LOOKUP_CHUNK = 500  # paths per measurement-cache query


def result_dict(
    path: str, result: NormalizationResult | None, error: str | None = None
) -> dict[str, Any]:
    """A measurement as the dict that is streamed to the UI and checkpointed."""
    if error or result is None:
        return {"path": path, "success": False, "error": error or "No result"}
    return {
        "path": result.file_path,
        "success": result.success,
        "current_lufs": result.current_lufs,
        "gain_db": result.gain_db,
        "error": result.error,
    }


# Pool jobs (top-level, so they pickle)


def _measure_job(args: tuple) -> dict[str, Any]:
    return result_dict(args[0], _measure_single_file(args))


def _normalize_job(args: tuple) -> dict[str, Any]:
    return result_dict(args[0], _normalize_single_file(args))


def _failed(result: dict[str, Any]) -> bool:
    return not result["success"]


def _crashed(path: str) -> dict[str, Any]:
    return result_dict(path, None, error="worker process crashed while processing this file")


class _LoudnessWorker(PausableWorker):
    """Shared run loop of the two loudness workers.

    Signals (besides PausableWorker's):
        checkpoint_saved: (task_id) after each checkpoint.
        notice: (message) run message, e.g. waiting for a drive or for thermals.
    """

    checkpoint_saved = Signal(str)
    notice = Signal(str)

    DONE_WORD = "measured"
    DONE_ALL = "Successfully measured {count} tracks"

    def __init__(
        self,
        task_state: TaskState,
        target_lufs: float = DEFAULT_LUFS_TARGET,
        checkpoint_manager: CheckpointManager | None = None,
        batch_size: int = 50,
        max_workers: int | None = None,
        measurement_cache: MeasurementCache | None = None,
        parent: Any = None,
    ) -> None:
        """
        Args:
            task_state: TaskState with the files to process.
            target_lufs: Target loudness in LUFS.
            checkpoint_manager: Where checkpoints are saved.
            batch_size: Files between checkpoints.
            max_workers: Parallel processes (default: CPU count - 1).
            measurement_cache: Cache that lets measured files be skipped.
            parent: Optional parent QObject.
        """
        super().__init__(task_state, batch_size=batch_size, parent=parent)
        self.target_lufs = target_lufs
        self.checkpoint_manager = checkpoint_manager or CheckpointManager()
        self.max_workers = max_workers or max(1, multiprocessing.cpu_count() - 1)
        self._cache_db_path: str | None = (
            str(measurement_cache.db_path) if measurement_cache else None
        )
        self._since_checkpoint = 0
        self._batches_done = 0
        self._num_batches = 0

    def get_result_dict(
        self, path: str, result: NormalizationResult | None, error: str | None = None
    ) -> dict:
        return result_dict(path, result, error)

    def process_item(self, path: str) -> dict[str, Any]:
        """One file, in this thread (the run itself goes through the pool)."""
        result: dict[str, Any] = self._job()(self._args(path))
        return result

    # -- what the subclasses decide -----------------------------------

    def _job(self) -> Any:
        return _measure_job

    def _args(self, path: str) -> tuple:
        return (path, self.target_lufs, FFMPEG, self._cache_db_path)

    def _from_cache(self, paths: list[str]) -> list[str]:
        """Record what needs no pool job; returns the paths that still do."""
        return paths

    # -- the run ----------------------------------------------------------

    def run(self) -> None:
        self.task_state.status = TaskStatus.RUNNING
        self.status_changed.emit(TaskStatus.RUNNING.value)
        try:
            paths = self._from_cache(list(self.task_state.pending_paths))
            items: list[Item] = [(path, (self._args(path),)) for path in paths]
            self._num_batches = -(-len(items) // self.batch_size)
            run_tracks(
                self._job(),
                items,
                workers=self.max_workers,
                on_result=self._record,
                log=self._notice,
                guards=RunGuards(volume=music_volume(paths), thermal=True),
                control=RunControl(
                    paused=lambda: self._is_paused,
                    wait_if_paused=self._wait_if_paused,
                    cancelled=self._check_cancelled,
                    sleep=self._sleep,
                ),
                is_error=_failed,
                crashed=_crashed,
            )
            if self._check_cancelled():
                self._save_checkpoint()
                self.finished_work.emit(False, "Cancelled by user")
                return

            self.task_state.status = TaskStatus.COMPLETED
            self.status_changed.emit(TaskStatus.COMPLETED.value)
            self._save_checkpoint()
            failed = len(self.task_state.failed_paths)
            done = len(self.task_state.completed_paths)
            if failed:
                message = f"Completed: {done} {self.DONE_WORD}, {failed} failed"
            else:
                message = self.DONE_ALL.format(count=done)
            self.finished_work.emit(True, message)
        except Exception as e:
            logger.exception("Loudness run failed")
            self.task_state.status = TaskStatus.FAILED
            self.status_changed.emit(TaskStatus.FAILED.value)
            self._save_checkpoint()
            self.error.emit(str(e))
            self.finished_work.emit(False, f"Error: {e}")

    def _record(self, result: dict[str, Any], checkpoint: bool = True) -> None:
        """Store one file's result, stream it and report progress."""
        path = result["path"]
        if result["success"]:
            self.task_state.mark_completed(path, result)
        else:
            self.task_state.mark_failed(path, result.get("error") or "Unknown error")
        self.result_ready.emit(path, result)

        total = self.task_state.total_items
        processed = self.task_state.processed_count
        self.progress.emit(processed, total, (processed / total) * 100 if total > 0 else 0)

        if checkpoint:
            self._since_checkpoint += 1
            if self._since_checkpoint >= self.batch_size:
                self._since_checkpoint = 0
                self._batches_done += 1
                self._save_checkpoint()
                self.batch_complete.emit(self._batches_done, self._num_batches)

    def _notice(self, message: str) -> None:
        logger.info(message)
        self.notice.emit(message)

    def _save_checkpoint(self) -> None:
        try:
            self.checkpoint_manager.save(self.task_state)
            self.checkpoint_saved.emit(self.task_state.task_id)
        except Exception as e:
            # A checkpoint is a convenience: report, keep going
            self.error.emit(f"Failed to save checkpoint: {e}")


class NormalizationWorker(_LoudnessWorker):
    """Measures the loudness of every pending file."""


class ApplyNormalizationWorker(_LoudnessWorker):
    """Applies normalization.

    - Non-destructive: measurements (from the cache where possible) for the
      VDJ Volume update; audio files are not touched.
    - Destructive: rewrites each audio file with the loudnorm filter.
    """

    DONE_WORD = "applied"
    DONE_ALL = "Successfully applied normalization to {count} tracks"

    def __init__(
        self,
        task_state: TaskState,
        target_lufs: float = DEFAULT_LUFS_TARGET,
        destructive: bool = False,
        backup: bool = True,
        checkpoint_manager: CheckpointManager | None = None,
        batch_size: int = 10,
        max_workers: int | None = None,
        measurement_cache: MeasurementCache | None = None,
        parent: Any = None,
    ) -> None:
        """
        Args:
            destructive: Rewrite the audio files.
            backup: Keep a copy of each file before rewriting it.
            (the rest as for the measuring worker)
        """
        super().__init__(
            task_state,
            target_lufs=target_lufs,
            checkpoint_manager=checkpoint_manager,
            batch_size=batch_size,
            max_workers=max_workers,
            measurement_cache=measurement_cache,
            parent=parent,
        )
        self.destructive = destructive
        self.backup = backup

    def _job(self) -> Any:
        return _normalize_job if self.destructive else _measure_job

    def _args(self, path: str) -> tuple:
        if self.destructive:
            return (path, self.target_lufs, FFMPEG, self.backup, self._cache_db_path)
        return super()._args(path)

    def _from_cache(self, paths: list[str]) -> list[str]:
        """Non-destructive: files already measured are reported at once."""
        if self.destructive or not self._cache_db_path:
            return paths
        cache = MeasurementCache(db_path=Path(self._cache_db_path))
        todo: list[str] = []
        for start in range(0, len(paths), CACHE_LOOKUP_CHUNK):
            chunk = paths[start : start + CACHE_LOOKUP_CHUNK]
            hits = cache.get_batch(chunk, self.target_lufs)
            for path in chunk:
                if self._check_cancelled():
                    return []
                hit = hits.get(path)
                if hit is None:
                    todo.append(path)
                    continue
                measured = NormalizationResult(
                    file_path=path,
                    success=True,
                    current_lufs=hit["integrated_lufs"],
                    gain_db=hit["gain_db"],
                )
                self._record(result_dict(path, measured), checkpoint=False)
        return todo
