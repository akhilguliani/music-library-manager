"""Database writes from the GUI: one place for the guards and the dialogs.

VirtualDJ rewrites database.xml when it quits, so nothing may be written
while it is open. ``ready_to_write`` is the check before an operation
starts; ``save_database`` is the save at its end, which keeps the changes
in memory and lets the user retry instead of leaving a panel stuck. The
file is written in a worker thread (``run_off_thread``), so the window keeps
painting during the ~0.6 s a large library takes.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QEventLoop, Qt, QThread
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from vdj_manager.core.database import VDJDatabase, write_snapshot

logger = logging.getLogger(__name__)


class _Call(QThread):
    """Runs one function; keeps its result or exception."""

    def __init__(self, fn: Callable[[], Any]) -> None:
        super().__init__()
        self._fn = fn
        self.result: Any = None
        self.failure: BaseException | None = None

    def run(self) -> None:
        try:
            self.result = self._fn()
        except BaseException as e:  # re-raised on the calling thread
            self.failure = e


def run_off_thread(fn: Callable[..., Any], *args: Any) -> Any:
    """Run ``fn(*args)`` in a worker thread and wait for it without freezing
    the window: repaints, timers and worker signals keep running, while
    clicks and keys are held back until it is done (so nothing else can be
    started in between). Returns the result or re-raises the exception.

    ``fn`` must not touch widgets or the live database tree.
    """
    call = _Call(lambda: fn(*args))
    loop = QEventLoop()
    call.finished.connect(loop.quit)
    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        call.start()
        loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
        call.wait()
    finally:
        QApplication.restoreOverrideCursor()
    if call.failure is not None:
        raise call.failure
    return call.result


def ready_to_write(
    parent: QWidget, database: VDJDatabase, backup_label: str, require_backup: bool = True
) -> bool:
    """Check VirtualDJ is closed and back the database up (``prepare_write``).

    Returns False (after telling the user why) when the operation must not
    start. With ``require_backup=False`` a failed backup is only logged.
    """
    from vdj_manager.core.database import VirtualDJRunningError, prepare_write

    try:
        prepare_write(database.db_path, backup_label)
    except VirtualDJRunningError as e:
        QMessageBox.warning(parent, "VirtualDJ Is Running", str(e))
        return False
    except Exception as e:
        logger.warning("Backup failed before %s", backup_label, exc_info=True)
        if require_backup:
            QMessageBox.warning(parent, "Backup Failed", f"Could not create a backup:\n{e}")
        return not require_backup
    return True


def save_database(parent: QWidget, database: VDJDatabase) -> bool:
    """Save, asking the user to retry on failure. Returns True once saved."""
    while True:
        try:
            database.save(write=lambda snapshot: run_off_thread(write_snapshot, snapshot))
            return True
        except Exception as e:
            logger.error("Failed to save database", exc_info=True)
            reply = QMessageBox.warning(
                parent,
                "Database Not Saved",
                f"{e}\n\nYour changes are still in memory. Retry?",
                QMessageBox.StandardButton.Retry | QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Retry:
                return False
