"""Tests for the worker bases (the run loops are tested with their workers)."""

import time
from typing import Any

import pytest

# Skip all tests if PySide6 is not available
pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from vdj_manager.ui.models.task_state import TaskState, TaskStatus, TaskType
from vdj_manager.ui.workers.base_worker import PausableWorker, SimpleWorker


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


class MockPausableWorker(PausableWorker):
    """The base has no run loop of its own; these tests never start it."""


class MockSimpleWorker(SimpleWorker):
    """Mock simple worker for testing."""

    def __init__(self, return_value: Any = None, raise_error: Exception | None = None):
        super().__init__()
        self.return_value = return_value
        self.raise_error = raise_error

    def do_work(self) -> Any:
        if self.raise_error:
            raise self.raise_error
        return self.return_value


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
def task_state():
    """Create a task state with test items."""
    paths = [f"/path/to/file{i}.mp3" for i in range(10)]
    return TaskState(
        task_id="test_task",
        task_type=TaskType.NORMALIZE,
        status=TaskStatus.PENDING,
        total_items=len(paths),
        pending_paths=list(paths),
        config={"target_lufs": -14.0},
    )


class TestPausableWorker:
    """Tests for PausableWorker base class."""

    def test_worker_creation(self, app, task_state):
        """Test worker can be created."""
        worker = MockPausableWorker(task_state)
        assert worker is not None
        assert worker.task_state is task_state
        assert worker.batch_size == PausableWorker.DEFAULT_BATCH_SIZE

    def test_worker_custom_batch_size(self, app, task_state):
        """Test worker with custom batch size."""
        worker = MockPausableWorker(task_state, batch_size=5)
        assert worker.batch_size == 5

    def test_worker_initial_state(self, app, task_state):
        """Test worker initial state."""
        worker = MockPausableWorker(task_state)
        assert not worker.is_paused
        assert not worker.is_cancelled

    def test_pause_sets_state(self, app, task_state):
        """Test that pause sets the paused state."""
        worker = MockPausableWorker(task_state)

        worker.pause()

        assert worker.is_paused
        assert task_state.status == TaskStatus.PAUSED

    def test_resume_clears_pause(self, app, task_state):
        """Test that resume clears the paused state."""
        worker = MockPausableWorker(task_state)

        worker.pause()
        assert worker.is_paused

        worker.resume()
        assert not worker.is_paused
        assert task_state.status == TaskStatus.RUNNING

    def test_cancel_sets_state(self, app, task_state):
        """Test that cancel sets the cancelled state."""
        worker = MockPausableWorker(task_state)

        worker.cancel()

        assert worker.is_cancelled
        assert task_state.status == TaskStatus.CANCELLED


class TestSimpleWorker:
    """Tests for SimpleWorker class."""

    def test_simple_worker_success(self, app):
        """Test simple worker completes successfully."""
        worker = MockSimpleWorker(return_value={"data": "test"})

        results = []
        worker.finished_work.connect(lambda r: results.append(r))

        worker.start()
        success = process_events_until(lambda: len(results) > 0, timeout_ms=10000)
        assert success, "Worker did not finish in time"

        assert len(results) == 1
        assert results[0] == {"data": "test"}

    def test_simple_worker_error(self, app):
        """Test simple worker handles errors."""
        worker = MockSimpleWorker(raise_error=ValueError("Test error"))

        errors = []
        worker.error.connect(lambda e: errors.append(e))

        worker.start()
        success = process_events_until(lambda: len(errors) > 0, timeout_ms=10000)
        assert success, "Worker did not finish in time"

        assert len(errors) == 1
        assert "Test error" in errors[0]
