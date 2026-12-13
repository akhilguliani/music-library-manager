"""Tests for normalization worker."""

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

# Skip all tests if PySide6 is not available
pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from vdj_manager.normalize.measurement_cache import MeasurementCache
from vdj_manager.normalize.processor import NormalizationResult
from vdj_manager.ui.models.task_state import TaskState, TaskStatus, TaskType
from vdj_manager.ui.state.checkpoint_manager import CheckpointManager
from vdj_manager.ui.workers.normalization_worker import (
    ApplyNormalizationWorker,
    NormalizationWorker,
    result_dict,
)

# Threads instead of processes, so the patched job functions are visible.
_PATCH_POOL = patch(
    "vdj_manager.analysis.batch_runner.new_pool",
    side_effect=ThreadPoolExecutor,
)


def process_events_until(condition_fn, timeout_ms=5000, interval_ms=10):
    """Process Qt events until condition is true or timeout."""
    app = QCoreApplication.instance()
    start = time.time()
    timeout_sec = timeout_ms / 1000

    while not condition_fn():
        if time.time() - start > timeout_sec:
            return False
        app.processEvents()
        time.sleep(interval_ms / 1000)

    return True


@pytest.fixture(scope="module")
def app():
    """Create a QApplication for testing."""
    existing = QApplication.instance()
    if existing:
        yield existing
    else:
        app = QApplication(["test"])
        yield app


@pytest.fixture
def temp_checkpoint_dir():
    """Create a temporary directory for checkpoints."""
    with TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def checkpoint_manager(temp_checkpoint_dir):
    """Create a checkpoint manager with temp directory."""
    return CheckpointManager(checkpoint_dir=temp_checkpoint_dir)


@pytest.fixture
def task_state():
    """Create a task state for testing."""
    paths = [f"/path/to/track{i}.mp3" for i in range(5)]
    return TaskState(
        task_id="test_norm_task",
        task_type=TaskType.NORMALIZE,
        status=TaskStatus.PENDING,
        total_items=len(paths),
        pending_paths=list(paths),
        config={"target_lufs": -14.0},
    )


class TestNormalizationWorker:
    """Tests for NormalizationWorker."""

    def test_worker_creation(self, app, task_state, checkpoint_manager):
        """Test worker can be created."""
        worker = NormalizationWorker(
            task_state,
            target_lufs=-14.0,
            checkpoint_manager=checkpoint_manager,
        )
        assert worker is not None
        assert worker.target_lufs == -14.0

    def test_worker_parallel_workers_config(self, app, task_state, checkpoint_manager):
        """Test worker respects max_workers configuration."""
        import multiprocessing

        cpu_count = multiprocessing.cpu_count()

        # Default workers should be CPU count - 1
        worker = NormalizationWorker(
            task_state,
            checkpoint_manager=checkpoint_manager,
        )
        assert worker.max_workers == max(1, cpu_count - 1)

        # Custom workers setting
        worker_custom = NormalizationWorker(
            task_state,
            checkpoint_manager=checkpoint_manager,
            max_workers=4,
        )
        assert worker_custom.max_workers == 4

    def test_result_dict_success(self):
        measured = NormalizationResult(
            file_path="/path/to/track.mp3", success=True, current_lufs=-12.5, gain_db=-1.5
        )
        assert result_dict("/path/to/track.mp3", measured) == {
            "path": "/path/to/track.mp3",
            "success": True,
            "current_lufs": -12.5,
            "gain_db": -1.5,
            "error": None,
        }

    def test_result_dict_failure(self):
        failed = NormalizationResult(
            file_path="/path/to/track.mp3", success=False, error="File not found"
        )
        result = result_dict("/path/to/track.mp3", failed)
        assert result["success"] is False
        assert result["error"] == "File not found"

    def test_result_dict_with_error_override(self):
        result = result_dict("/path/to/track.mp3", None, error="Custom error")
        assert result["success"] is False
        assert result["error"] == "Custom error"

    def test_worker_processes_items(self, app, task_state, checkpoint_manager):
        """Test worker processes all items."""

        with _PATCH_POOL:
            worker = NormalizationWorker(
                task_state,
                checkpoint_manager=checkpoint_manager,
                batch_size=2,
            )

            results = []
            finished = []

            worker.result_ready.connect(lambda p, r: results.append((p, r)))
            worker.finished_work.connect(lambda s, m: finished.append((s, m)))

            worker.start()
            success = process_events_until(lambda: len(finished) > 0, timeout_ms=10000)
            assert success, "Worker did not finish in time"

            assert len(finished) == 1
            assert finished[0][0] is True  # success

    def test_worker_saves_checkpoints(self, app, task_state, checkpoint_manager):
        """Test worker saves checkpoints after batches."""
        with _PATCH_POOL:
            worker = NormalizationWorker(
                task_state,
                checkpoint_manager=checkpoint_manager,
                batch_size=2,
            )

            checkpoint_signals = []
            finished = []

            worker.checkpoint_saved.connect(lambda tid: checkpoint_signals.append(tid))
            worker.finished_work.connect(lambda s, m: finished.append((s, m)))

            worker.start()
            success = process_events_until(lambda: len(finished) > 0, timeout_ms=10000)
            assert success

            # Should have saved checkpoints
            assert len(checkpoint_signals) >= 1

            # Verify checkpoint file exists
            loaded = checkpoint_manager.load(task_state.task_id)
            assert loaded is not None

    @patch("vdj_manager.ui.workers.normalization_worker._measure_single_file")
    def test_worker_handles_pause_and_resume(
        self, mock_measure_fn, app, task_state, checkpoint_manager
    ):
        """Test worker can be paused and resumed."""

        # Patch _measure_single_file to be slow enough for pause to take effect
        def slow_measure(args):
            time.sleep(0.2)
            return NormalizationResult(
                file_path=args[0],
                success=True,
                current_lufs=-14.0,
                gain_db=0.0,
            )

        mock_measure_fn.side_effect = slow_measure

        with _PATCH_POOL:
            worker = NormalizationWorker(
                task_state,
                checkpoint_manager=checkpoint_manager,
                batch_size=1,
                max_workers=1,
            )

            results = []
            finished = []

            worker.result_ready.connect(lambda p, r: results.append((p, r)))
            worker.finished_work.connect(lambda s, m: finished.append((s, m)))

            worker.start()

            # Let some work happen
            time.sleep(0.15)
            app.processEvents()

            # Pause
            worker.pause()
            results_at_pause = len(results)

            time.sleep(0.3)
            app.processEvents()

            # Nothing new is started while paused; the files already running
            # (two per worker process at most) are still reported.
            assert len(results) <= results_at_pause + 2
            assert len(results) < 5

            # Resume
            worker.resume()

            success = process_events_until(lambda: len(finished) > 0, timeout_ms=10000)
            assert success

            # Should complete all items
            assert finished[0][0] is True

    @patch("vdj_manager.ui.workers.normalization_worker._measure_single_file")
    def test_worker_handles_cancel(self, mock_measure_fn, app, task_state, checkpoint_manager):
        """Test worker can be cancelled."""

        # Patch _measure_single_file (called by _process_batch_parallel) to be slow
        def slow_measure(args):
            time.sleep(0.3)
            return NormalizationResult(
                file_path=args[0],
                success=True,
                current_lufs=-14.0,
                gain_db=0.0,
            )

        mock_measure_fn.side_effect = slow_measure

        with _PATCH_POOL:
            worker = NormalizationWorker(
                task_state,
                checkpoint_manager=checkpoint_manager,
                batch_size=1,
            )

            finished = []
            worker.finished_work.connect(lambda s, m: finished.append((s, m)))

            worker.start()
            time.sleep(0.15)
            app.processEvents()

            worker.cancel()

            success = process_events_until(lambda: len(finished) > 0, timeout_ms=10000)
            assert success

            # Should report cancellation
            assert finished[0][0] is False
            assert "Cancel" in finished[0][1]

            # Checkpoint should be saved
            loaded = checkpoint_manager.load(task_state.task_id)
            assert loaded is not None
            assert loaded.status == TaskStatus.CANCELLED


class TestWorkerEdgeCases:
    """Edge case tests for normalization worker."""

    def test_empty_task(self, app, checkpoint_manager):
        """Test worker with no items."""
        task_state = TaskState(
            task_id="empty_task",
            task_type=TaskType.NORMALIZE,
            total_items=0,
            pending_paths=[],
        )

        with _PATCH_POOL:
            worker = NormalizationWorker(
                task_state,
                checkpoint_manager=checkpoint_manager,
            )

            finished = []
            worker.finished_work.connect(lambda s, m: finished.append((s, m)))

            worker.start()
            success = process_events_until(lambda: len(finished) > 0, timeout_ms=10000)
            assert success

            assert finished[0][0] is True
            assert task_state.status == TaskStatus.COMPLETED

    def test_all_failures(self, app, task_state, checkpoint_manager):
        """Test worker when all items fail."""

        with _PATCH_POOL:
            worker = NormalizationWorker(
                task_state,
                checkpoint_manager=checkpoint_manager,
                batch_size=2,
            )

            finished = []
            worker.finished_work.connect(lambda s, m: finished.append((s, m)))

            worker.start()
            success = process_events_until(lambda: len(finished) > 0, timeout_ms=10000)
            assert success

            # Should still complete (with failures noted)
            assert finished[0][0] is True
            assert "failed" in finished[0][1].lower()
            assert len(task_state.failed_paths) == 5


def _fake_measure(success=True, delay=0.0):
    def measure(args):
        time.sleep(delay)
        if success:
            return NormalizationResult(
                file_path=args[0], success=True, current_lufs=-13.5, gain_db=-0.5
            )
        return NormalizationResult(file_path=args[0], success=False, error="decode failed")

    return measure


def _run(worker):
    finished = []
    worker.finished_work.connect(lambda ok, message: finished.append((ok, message)))
    worker.start()
    assert process_events_until(lambda: len(finished) > 0, timeout_ms=10000)
    worker.wait()
    return finished[0]


_MEASURE = "vdj_manager.ui.workers.normalization_worker._measure_single_file"
_NORMALIZE = "vdj_manager.ui.workers.normalization_worker._normalize_single_file"


class TestSharedRunner:
    """The loudness workers run through analysis.batch_runner."""

    def test_every_file_is_measured_once_and_checkpointed_per_batch(
        self, app, task_state, checkpoint_manager
    ):
        with _PATCH_POOL, patch(_MEASURE, side_effect=_fake_measure()) as measure:
            worker = NormalizationWorker(
                task_state, checkpoint_manager=checkpoint_manager, batch_size=2
            )
            checkpoints, results = [], []
            worker.checkpoint_saved.connect(checkpoints.append)
            worker.result_ready.connect(lambda path, result: results.append(path))
            ok, message = _run(worker)
            app.processEvents()

        assert (ok, message) == (True, "Successfully measured 5 tracks")
        assert sorted(c.args[0][0] for c in measure.call_args_list) == sorted(results)
        assert len(results) == 5 and not task_state.pending_paths
        assert len(checkpoints) == 3  # 5 files: after 2, after 4, at the end

    def test_status_runs_then_completes(self, app, task_state, checkpoint_manager):
        with _PATCH_POOL, patch(_MEASURE, side_effect=_fake_measure()):
            worker = NormalizationWorker(task_state, checkpoint_manager=checkpoint_manager)
            statuses = []
            worker.status_changed.connect(statuses.append)
            _run(worker)
            app.processEvents()

        assert statuses == ["running", "completed"]

    def test_cancelled_before_start_measures_nothing(self, app, task_state, checkpoint_manager):
        with _PATCH_POOL, patch(_MEASURE, side_effect=_fake_measure()) as measure:
            worker = NormalizationWorker(task_state, checkpoint_manager=checkpoint_manager)
            worker.cancel()
            ok, message = _run(worker)

        assert (ok, message) == (False, "Cancelled by user")
        measure.assert_not_called()

    def test_crashed_worker_process_costs_one_file(self, app, task_state, checkpoint_manager):
        from concurrent.futures.process import BrokenProcessPool

        bad = task_state.pending_paths[2]

        def measure(args):
            if args[0] == bad:
                raise BrokenProcessPool("worker died")
            return _fake_measure()(args)

        with _PATCH_POOL, patch(_MEASURE, side_effect=measure):
            worker = NormalizationWorker(task_state, checkpoint_manager=checkpoint_manager)
            ok, message = _run(worker)

        assert ok and message == "Completed: 4 measured, 1 failed"
        assert list(task_state.failed_paths) == [bad]
        assert "crashed" in task_state.failed_paths[bad]

    def test_waiting_for_the_drive_is_announced(self, app, checkpoint_manager):
        paths = [f"/Volumes/Gone/{i}.mp3" for i in range(2)]
        state = TaskState(
            task_id="drive",
            task_type=TaskType.NORMALIZE,
            total_items=2,
            pending_paths=list(paths),
        )
        drive = {"mounted": False}

        with (
            _PATCH_POOL,
            patch(_MEASURE, side_effect=_fake_measure()),
            patch("os.path.ismount", side_effect=lambda root: drive["mounted"]),
        ):
            worker = NormalizationWorker(state, checkpoint_manager=checkpoint_manager)
            worker._sleep = lambda seconds: drive.update(mounted=True)  # it comes back
            notices = []
            worker.notice.connect(notices.append)
            ok, _message = _run(worker)
            app.processEvents()

        assert ok and len(state.completed_paths) == 2
        assert any("Gone" in text for text in notices)


class TestCachedFiles:
    @pytest.mark.parametrize(
        "worker_class, message",
        [
            (NormalizationWorker, "Successfully measured 5 tracks"),
            (ApplyNormalizationWorker, "Successfully applied normalization to 5 tracks"),
        ],
    )
    def test_cached_files_are_reported_without_a_pool_job(
        self, app, task_state, checkpoint_manager, tmp_path, worker_class, message
    ):
        cache = MeasurementCache(db_path=tmp_path / "m.db")
        cached = task_state.pending_paths[:2]
        hits = {p: {"integrated_lufs": -10.0, "gain_db": -4.0} for p in cached}

        with (
            _PATCH_POOL,
            patch(_MEASURE, side_effect=_fake_measure()) as measure,
            patch.object(MeasurementCache, "get_batch", return_value=hits),
        ):
            worker = worker_class(
                task_state, checkpoint_manager=checkpoint_manager, measurement_cache=cache
            )
            assert _run(worker) == (True, message)

        assert sorted(c.args[0][0] for c in measure.call_args_list) == sorted(
            f"/path/to/track{i}.mp3" for i in (2, 3, 4)
        )
        by_path = {r["path"]: r for r in task_state.results}
        assert by_path[cached[0]]["gain_db"] == -4.0


class TestApplyWorker:
    def test_destructive_rewrites_through_the_normalize_job(
        self, app, task_state, checkpoint_manager
    ):
        with (
            _PATCH_POOL,
            patch(_NORMALIZE, side_effect=_fake_measure()) as normalize,
            patch(_MEASURE) as measure,
        ):
            worker = ApplyNormalizationWorker(
                task_state, destructive=True, backup=False, checkpoint_manager=checkpoint_manager
            )
            ok, _message = _run(worker)

        assert ok and normalize.call_count == 5
        measure.assert_not_called()
        assert normalize.call_args_list[0].args[0][3] is False  # backup flag passed on
