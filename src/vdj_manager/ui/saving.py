"""Database writes from the GUI: one place for the guards and the dialogs.

VirtualDJ rewrites database.xml when it quits, so nothing may be written
while it is open. ``ready_to_write`` is the check before an operation
starts; ``save_database`` is the save at its end, which keeps the changes
in memory and lets the user retry instead of leaving a panel stuck.
"""

from __future__ import annotations

import logging

from PySide6.QtWidgets import QMessageBox, QWidget

from vdj_manager.core.database import VDJDatabase

logger = logging.getLogger(__name__)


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
            database.save()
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
