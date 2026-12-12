"""GUI database writes: VirtualDJ guard, save failures, quitting, switching."""

from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtCore import QThread
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from vdj_manager.core.database import VDJDatabase, VirtualDJRunningError
from vdj_manager.ui.main_window import MainWindow
from vdj_manager.ui.saving import ready_to_write, save_database

Button = QMessageBox.StandardButton


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(qapp):
    win = MainWindow()
    yield win
    # Leave nothing that would make closing the window save or ask.
    win._database = None
    win._save_timer.stop()


@pytest.fixture
def real_db(tmp_path):
    path = tmp_path / "database.xml"
    path.write_bytes(
        b'<?xml version="1.0" encoding="UTF-8"?>\r\n'
        b'<VirtualDJ_Database Version="2024">\r\n'
        b' <Song FilePath="/test/song.mp3">\r\n'
        b'  <Tags Author="Artist" Title="Title" />\r\n'
        b" </Song>\r\n"
        b"</VirtualDJ_Database>\r\n"
    )
    db = VDJDatabase(path)
    db.load()
    return db


class TestReadyToWrite:
    def test_refuses_while_virtualdj_runs(self, qapp):
        db = MagicMock()
        with (
            patch("vdj_manager.core.database.virtualdj_running", return_value=True),
            patch("vdj_manager.core.backup.BackupManager") as backup,
            patch.object(QMessageBox, "warning") as warning,
        ):
            assert not ready_to_write(None, db, "pre_test")
        warning.assert_called_once()
        backup.assert_not_called()

    def test_backs_up_when_clear(self, qapp):
        db = MagicMock()
        with patch("vdj_manager.core.backup.BackupManager") as backup:
            assert ready_to_write(None, db, "pre_test")
        backup.return_value.create_backup.assert_called_once_with(db.db_path, label="pre_test")

    def test_backup_failure_blocks_unless_optional(self, qapp):
        db = MagicMock()
        with (
            patch("vdj_manager.core.backup.BackupManager", side_effect=OSError("disk full")),
            patch.object(QMessageBox, "warning") as warning,
        ):
            assert not ready_to_write(None, db, "pre_test")
            assert ready_to_write(None, db, "pre_test", require_backup=False)
        warning.assert_called_once()


class TestSaveDatabase:
    def test_retry_until_saved(self, qapp):
        db = MagicMock()
        db.save.side_effect = [VirtualDJRunningError(), None]
        with patch.object(QMessageBox, "warning", return_value=Button.Retry):
            assert save_database(None, db)
        assert db.save.call_count == 2

    def test_cancel_reports_not_saved(self, qapp):
        db = MagicMock()
        db.save.side_effect = OSError("read-only")
        with patch.object(QMessageBox, "warning", return_value=Button.Cancel):
            assert not save_database(None, db)


class TestPanelsSurviveFailedSave:
    def test_remove_reenables_button_and_says_not_saved(self, window):
        panel = window.files_panel
        panel._database = MagicMock()
        panel._database.remove_song.return_value = True
        panel._database.save.side_effect = OSError("read-only")
        panel._database.iter_songs.return_value = iter([])
        panel.remove_btn.setEnabled(False)

        with patch.object(QMessageBox, "warning", return_value=Button.Cancel):
            panel._on_remove_finished({"paths_to_remove": ["/a.mp3"]})

        assert panel.remove_btn.isEnabled()
        assert "NOT saved" in panel.remove_status.text()


class TestDebouncedSave:
    """Rating/cue/play-count edits are written by a worker thread."""

    def _wait_for_write(self, window, qapp):
        worker = window._saving[0]
        assert worker.wait(5000)
        qapp.processEvents()

    def test_write_happens_off_the_main_thread_and_clears_pending(self, window, real_db, qapp):
        window._database = real_db
        real_db.update_song_tags("/test/song.mp3", Title="Rated")
        window._save_pending = True

        with patch.object(real_db, "save") as blocking_save:
            window._flush_save()
            assert window._saving is not None
            self._wait_for_write(window, qapp)
            blocking_save.assert_not_called()

        assert window._saving is None
        assert not window._save_pending
        assert not real_db.dirty
        assert b'Title="Rated"' in real_db.db_path.read_bytes()

    def test_edit_during_write_is_saved_by_a_follow_up(self, window, real_db, qapp):
        window._database = real_db
        real_db.update_song_tags("/test/song.mp3", Title="First")
        window._save_pending = True

        window._flush_save()
        real_db.update_song_tags("/test/song.mp3", Title="Second")
        self._wait_for_write(window, qapp)

        assert real_db.dirty and window._save_pending
        assert window._save_timer.isActive()

    def test_virtualdj_running_keeps_edit_pending_and_retries(self, window, real_db, qapp):
        window._database = real_db
        real_db.update_song_tags("/test/song.mp3", Title="Rated")
        before = real_db.db_path.read_bytes()
        window._save_pending = True

        with patch("vdj_manager.core.database.virtualdj_running", return_value=True):
            window._flush_save()
            self._wait_for_write(window, qapp)

        assert window._save_pending and real_db.dirty
        assert window._save_timer.isActive()
        assert "VirtualDJ is running" in window.statusBar().currentMessage()
        assert real_db.db_path.read_bytes() == before

    def test_write_failure_is_reported_and_stays_pending(self, window, real_db, qapp):
        window._database = real_db
        real_db.update_song_tags("/test/song.mp3", Title="Rated")
        window._save_pending = True

        with patch("vdj_manager.core.database.os.replace", side_effect=OSError("disk full")):
            window._flush_save()
            self._wait_for_write(window, qapp)

        assert "Failed to save" in window.statusBar().currentMessage()
        assert window._save_pending and real_db.dirty
        real_db.save()  # leave nothing for teardown to ask about

    def test_quit_waits_for_the_write_in_progress(self, window, real_db, qapp):
        window._database = real_db
        real_db.update_song_tags("/test/song.mp3", Title="Rated")
        window._save_pending = True
        window._flush_save()

        with patch.object(window._playback_bridge, "shutdown"):
            window.closeEvent(QCloseEvent())

        assert not real_db.dirty
        assert b'Title="Rated"' in real_db.db_path.read_bytes()

    def test_loading_another_database_saves_the_current_one_first(self, window, tmp_path):
        panel = window.database_panel
        panel._database = MagicMock(dirty=True)

        with patch("vdj_manager.ui.widgets.database_panel.DatabaseLoadWorker") as worker:
            panel.load_database(tmp_path / "other.xml")

        panel._database.save.assert_called_once()
        worker.return_value.start.assert_called_once()

    def test_load_is_abandoned_when_the_save_fails(self, window, tmp_path):
        panel = window.database_panel
        panel._database = MagicMock(dirty=True)
        panel._database.save.side_effect = OSError("read-only")

        with (
            patch("vdj_manager.ui.widgets.database_panel.DatabaseLoadWorker") as worker,
            patch.object(QMessageBox, "warning", return_value=Button.Cancel),
        ):
            panel.load_database(tmp_path / "other.xml")

        worker.assert_not_called()


class _Sleeper(QThread):
    """A worker that runs until cancelled."""

    def __init__(self):
        super().__init__()
        self.cancelled = False

    def cancel(self):
        self.cancelled = True

    def run(self):
        while not self.cancelled:
            self.msleep(5)


class TestQuit:
    def test_declining_keeps_window_and_worker(self, window):
        worker = _Sleeper()
        window.analysis_panel._energy_worker = worker
        worker.start()
        event = QCloseEvent()
        try:
            with patch.object(QMessageBox, "question", return_value=Button.No):
                window.closeEvent(event)
            assert not event.isAccepted()
            assert worker.isRunning()
        finally:
            worker.cancel()
            worker.wait()
            window.analysis_panel._energy_worker = None

    def test_quitting_stops_worker_and_saves_its_results(self, window):
        worker = _Sleeper()
        panel = window.analysis_panel
        panel._energy_worker = worker
        window._database = MagicMock(dirty=True)
        worker.start()
        try:
            with (
                patch.object(QMessageBox, "question", return_value=Button.Yes),
                patch.object(window._playback_bridge, "shutdown"),
            ):
                window.closeEvent(QCloseEvent())
            assert not worker.isRunning()
            window._database.save.assert_called_once()
        finally:
            worker.cancel()
            worker.wait()
            panel._energy_worker = None

    def test_failed_save_can_keep_the_window_open(self, window):
        window._database = MagicMock(dirty=True)
        window._database.save.side_effect = OSError("read-only")
        event = QCloseEvent()

        with (
            patch.object(QMessageBox, "warning", return_value=Button.Cancel),
            patch.object(QMessageBox, "question", return_value=Button.No),
            patch.object(window._playback_bridge, "shutdown") as shutdown,
        ):
            window.closeEvent(event)

        assert not event.isAccepted()
        shutdown.assert_not_called()


class TestRunOffThread:
    """End-of-operation saves write the file off the main thread."""

    def test_runs_in_another_thread_and_returns_the_result(self, qapp):
        from vdj_manager.ui.saving import run_off_thread

        main = QThread.currentThread()
        assert run_off_thread(lambda a, b: (QThread.currentThread() is not main, a + b), 2, 3) == (
            True,
            5,
        )

    def test_reraises_on_the_calling_thread(self, qapp):
        from vdj_manager.ui.saving import run_off_thread

        def boom():
            raise OSError("read-only")

        with pytest.raises(OSError, match="read-only"):
            run_off_thread(boom)

    def test_window_keeps_running_while_it_waits(self, qapp):
        """Timers (and so repaints and worker signals) fire during the wait."""
        import time

        from PySide6.QtCore import QTimer

        from vdj_manager.ui.saving import run_off_thread

        ticks = []
        timer = QTimer()
        timer.timeout.connect(lambda: ticks.append(1))
        timer.start(10)
        run_off_thread(time.sleep, 0.2)
        timer.stop()
        assert len(ticks) >= 3

    def test_save_database_writes_the_real_file_off_thread(self, qapp, real_db):
        main = QThread.currentThread()
        seen = []
        real_db.update_song_tags("/test/song.mp3", Genre="Zouk")
        from vdj_manager.core import database as core_db

        original = core_db.write_snapshot

        def spy(snapshot):
            seen.append(QThread.currentThread() is main)
            original(snapshot)

        with patch("vdj_manager.ui.saving.write_snapshot", spy):
            assert save_database(None, real_db)
        assert seen == [False]
        assert not real_db.dirty
        assert b'Genre="Zouk"' in real_db.db_path.read_bytes()

    def test_virtualdj_running_still_reaches_the_retry_dialog(self, qapp, real_db):
        real_db.update_song_tags("/test/song.mp3", Genre="Zouk")
        with (
            patch("vdj_manager.core.database.virtualdj_running", return_value=True),
            patch.object(QMessageBox, "warning", return_value=Button.Cancel) as warning,
        ):
            assert not save_database(None, real_db)
        warning.assert_called_once()
        assert real_db.dirty
