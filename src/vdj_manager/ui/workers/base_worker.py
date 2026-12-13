"""Worker bases: pause/resume/cancel, the task-state worker, the simple worker."""

import logging
from abc import abstractmethod
from typing import Any

from PySide6.QtCore import QMutex, QThread, QWaitCondition, Signal, SignalInstance

from vdj_manager.analysis.batch_runner import RunControl
from vdj_manager.ui.models.task_state import TaskState, TaskStatus

logger = logging.getLogger(__name__)


class PauseControl:
    """Pause, resume and cancel for a worker thread (mix in before QThread).

    The worker class declares ``status_changed = Signal(str)`` and
    ``notice = Signal(str)`` itself (Qt signals must sit on the QObject
    class) and calls ``_init_pause_control()`` in ``__init__``.
    """

    status_changed: SignalInstance
    notice: SignalInstance

    def _init_pause_control(self) -> None:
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

    def _set_status(self, status: str) -> None:
        self.status_changed.emit(status)

    def pause(self) -> None:
        """No new work is started; work already running still finishes."""
        self._mutex.lock()
        try:
            self._is_paused = True
            self._set_status(TaskStatus.PAUSED.value)
        finally:
            self._mutex.unlock()

    def resume(self) -> None:
        self._mutex.lock()
        try:
            self._is_paused = False
            self._set_status(TaskStatus.RUNNING.value)
            self._pause_condition.wakeAll()
        finally:
            self._mutex.unlock()

    def cancel(self) -> None:
        self._mutex.lock()
        try:
            self._is_cancelled = True
            self._is_paused = False  # unblock a paused worker
            self._set_status(TaskStatus.CANCELLED.value)
            self._pause_condition.wakeAll()
        finally:
            self._mutex.unlock()

    def _wait_if_paused(self) -> bool:
        """Block while paused; False if cancelled."""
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
        """A run message (waiting for a drive, thermal pause) for the log and the UI."""
        logger.info(message)
        self.notice.emit(message)

    def _run_control(self) -> RunControl:
        """This worker's pause and cancel, as ``run_tracks`` wants them."""
        return RunControl(
            paused=lambda: self._is_paused,
            wait_if_paused=self._wait_if_paused,
            cancelled=self._check_cancelled,
            sleep=self._sleep,
        )


class PausableWorker(PauseControl, QThread):
    """A pausable worker over a checkpointed ``TaskState``.

    Holds the task state, the signals the progress widget listens to and
    pause/resume/cancel (which also update ``task_state.status``). The
    subclass writes ``run()``.

    Signals:
        progress: (current, total, percent)
        result_ready: (path, result_dict) per processed item
        finished_work: (success, message)
        error: (error_message)
        status_changed: (new_status)
        notice: (message) run message, e.g. waiting for a drive or for thermals
    """

    # Signals for UI communication
    progress = Signal(int, int, float)  # current, total, percent
    result_ready = Signal(str, dict)  # path, result_dict
    finished_work = Signal(bool, str)  # success, message
    error = Signal(str)  # error message
    status_changed = Signal(str)  # new status
    notice = Signal(str)  # run message

    # Default batch size for checkpoint granularity
    DEFAULT_BATCH_SIZE = 50

    def __init__(
        self,
        task_state: TaskState,
        batch_size: int | None = None,
        parent: Any = None,
    ) -> None:
        """Initialize the pausable worker.

        Args:
            task_state: TaskState containing items to process.
            batch_size: Number of items per batch. Defaults to 50.
            parent: Optional parent QObject.
        """
        super().__init__(parent)
        self.task_state = task_state
        self.batch_size = batch_size or self.DEFAULT_BATCH_SIZE
        self._init_pause_control()

    def _set_status(self, status: str) -> None:
        self.task_state.status = TaskStatus(status)
        super()._set_status(status)


class SimpleWorker(QThread):
    """Simple non-pausable worker for quick operations.

    Use this for operations that don't need pause/resume support,
    like loading database or quick queries.

    Signals:
        finished_work: Emitted when work completes (result)
        error: Emitted on error (error_message)
    """

    finished_work = Signal(object)  # result
    error = Signal(str)  # error message

    def __init__(self, parent: Any = None) -> None:
        """Initialize the simple worker."""
        super().__init__(parent)

    @abstractmethod
    def do_work(self) -> Any:
        """Perform the work.

        Subclasses must implement this method.

        Returns:
            Result of the work.
        """
        raise NotImplementedError

    def run(self) -> None:
        """Execute the work."""
        try:
            result = self.do_work()
            self.finished_work.emit(result)
        except Exception as e:
            self.error.emit(str(e))
