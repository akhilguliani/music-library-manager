"""Integration tests for the music player feature."""

from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtWidgets import QApplication

from vdj_manager.core.models import Infos, Song, Tags
from vdj_manager.player.engine import TrackInfo
from vdj_manager.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_song(path: str, play_count: int = 0) -> Song:
    return Song(
        file_path=path,
        tags=Tags(author="Artist", title="Title"),
        infos=Infos(song_length=240.0, play_count=play_count),
    )


class TestPlaybackIntegration:
    """Tests for playback integration with database."""

    def test_double_click_starts_playback(self, qapp):
        """Double-clicking a track should call play_track on bridge."""
        window = MainWindow()
        song = _make_song("/test/song.mp3")
        with patch.object(window._playback_bridge, "play_track") as mock_play:
            window._on_track_play_requested(song)
            mock_play.assert_called_once()
            track = mock_play.call_args[0][0]
            assert track.file_path == "/test/song.mp3"

    def test_track_finished_increments_play_count(self, qapp):
        """Track completion should increment play count in database."""
        window = MainWindow()
        mock_db = MagicMock()
        song = _make_song("/test/song.mp3", play_count=3)
        mock_db.get_song.return_value = song
        window._database = mock_db

        track = TrackInfo(file_path="/test/song.mp3", title="Song")
        window._on_track_playback_finished(track)

        mock_db.update_song_infos.assert_called_once()
        call_kwargs = mock_db.update_song_infos.call_args
        assert call_kwargs[1]["PlayCount"] == 4
        assert "LastPlay" in call_kwargs[1]

    def test_track_finished_no_db_is_noop(self, qapp):
        """Track completion without database should not crash."""
        window = MainWindow()
        track = TrackInfo(file_path="/test/song.mp3")
        # Should not raise
        window._on_track_playback_finished(track)

    def test_rating_change_updates_database(self, qapp):
        """Rating change should update Tags/@Rating in database."""
        window = MainWindow()
        mock_db = MagicMock()
        window._database = mock_db

        window._on_rating_changed("/test/song.mp3", 4)

        mock_db.update_song_tags.assert_called_once_with("/test/song.mp3", Rating=4)

    def test_debounced_save(self, qapp):
        """Multiple rapid changes should batch into one save."""
        window = MainWindow()
        mock_db = MagicMock()
        window._database = mock_db

        # Trigger multiple saves
        window._on_rating_changed("/a.mp3", 3)
        window._on_rating_changed("/b.mp3", 5)

        # Save should be pending but not yet executed
        assert window._save_pending is True
        mock_db.snapshot.assert_not_called()

        # Force the timer: one snapshot, written by a background worker
        with patch("vdj_manager.ui.main_window.DatabaseSaveWorker") as worker_cls:
            window._flush_save()
            window._flush_save()  # a second tick while writing starts nothing
            mock_db.snapshot.assert_called_once()
            worker_cls.assert_called_once()
            worker_cls.return_value.start.assert_called_once()

            mock_db.dirty = False
            window._on_save_written(True)
        worker_cls.assert_called_once_with(mock_db.snapshot.return_value, parent=window)
        mock_db.mark_saved.assert_called_once_with(worker_cls.return_value.snapshot)
        assert window._save_pending is False

    def test_close_flushes_save(self, qapp):
        """Closing the window should flush any pending saves."""
        window = MainWindow()
        mock_db = MagicMock()
        mock_db.dirty = True
        window._database = mock_db
        window._save_pending = True

        with patch.object(window._playback_bridge, "shutdown"):
            window.close()

        mock_db.save.assert_called_once()
        window._database = None  # nothing left for teardown to save

    def test_mini_player_and_player_panel_exist(self, qapp):
        """MainWindow should have both MiniPlayer and PlayerPanel."""
        window = MainWindow()
        from vdj_manager.ui.widgets.mini_player import MiniPlayer
        from vdj_manager.ui.widgets.player_panel import PlayerPanel

        assert isinstance(window.mini_player, MiniPlayer)
        assert isinstance(window.player_panel, PlayerPanel)

    def test_cue_change_updates_database(self, qapp):
        """Cue point changes should call update_song_pois on database."""
        window = MainWindow()
        mock_db = MagicMock()
        window._database = mock_db

        cues = [
            {"pos": 10.0, "name": "Start", "num": 1},
            {"pos": 60.0, "name": "Drop", "num": 2},
        ]
        window._on_cues_changed("/test/song.mp3", cues)

        mock_db.update_song_pois.assert_called_once_with("/test/song.mp3", cues)

    def test_cue_change_no_db_is_noop(self, qapp):
        """Cue point changes without database should not crash."""
        window = MainWindow()
        # Should not raise
        window._on_cues_changed("/test/song.mp3", [])

    def test_cue_change_schedules_save(self, qapp):
        """Cue point changes should schedule a debounced save."""
        window = MainWindow()
        mock_db = MagicMock()
        window._database = mock_db

        window._on_cues_changed("/test/song.mp3", [{"pos": 5.0, "name": "X", "num": 1}])

        assert window._save_pending is True
        mock_db.save.assert_not_called()
