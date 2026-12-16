"""What the Analysis and Workflow panels share when they run analysis workers."""

from typing import cast

from PySide6.QtWidgets import QWidget

from vdj_manager.core.database import VDJDatabase
from vdj_manager.ui.saving import save_database


class AnalysisRunMixin:
    """For a panel that keeps its workers as ``_<kind>_worker`` attributes."""

    _database: VDJDatabase | None
    _unsaved_count: int

    def _apply_result_to_db(self, result: dict) -> None:
        """Apply a worker result's tag updates to the database.

        Runs on the main thread (signal connection), so the database is
        never mutated from a worker thread. Only memory changes here; the
        save happens once, when the run finishes.
        """
        tag_updates = result.get("tag_updates")
        if not tag_updates or self._database is None:
            return
        self._database.update_song_tags(result["file_path"], **tag_updates)
        self._unsaved_count += 1

    def _save_if_needed(self) -> bool:
        """Save the database if results were applied. False if they stay unsaved."""
        if self._unsaved_count > 0 and self._database is not None:
            if not save_database(cast(QWidget, self), self._database):
                return False
            self._unsaved_count = 0
        return True
