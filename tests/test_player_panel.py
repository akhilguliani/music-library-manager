"""Tests for the PlayerPanel widget."""

from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QApplication

from vdj_manager.player.bridge import PlaybackBridge
from vdj_manager.player.engine import TrackInfo
from vdj_manager.ui.widgets.player_panel import PlayerPanel


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.fixture
def player_panel(qapp):
    bridge = PlaybackBridge()
    panel = PlayerPanel(bridge)
    return panel, bridge


class TestPlayerPanel:
    """Tests for PlayerPanel widget."""

    def test_initial_state(self, player_panel):
        """Panel should show no track loaded initially."""
        panel, _ = player_panel
        assert panel.title_label.text() == "No track loaded"
        assert panel.artist_label.text() == ""
        assert panel.bpm_label.text() == "BPM: --"

    def test_track_changed_updates_metadata(self, qapp, player_panel):
        """Track change should update all metadata labels."""
        panel, bridge = player_panel
        track = TrackInfo(
            file_path="/test.mp3",
            title="Test Song",
            artist="Test Artist",
            bpm=128.0,
            key="Am",
            energy=7,
            mood="#happy",
        )
        with patch.object(panel, "_load_album_art"), patch.object(panel, "_load_waveform"):
            bridge._emit_track(track)
            qapp.processEvents()

        assert panel.title_label.text() == "Test Song"
        assert panel.artist_label.text() == "Test Artist"
        assert panel.bpm_label.text() == "BPM: 128"
        assert panel.key_label.text() == "Key: Am"
        assert panel.energy_label.text() == "Energy: 7"
        assert panel.mood_label.text() == "Mood: #happy"

    def test_track_with_cue_points(self, qapp, player_panel):
        """Track with cue points should set them on waveform widget."""
        panel, bridge = player_panel
        track = TrackInfo(
            file_path="/cue.mp3",
            title="Cue Song",
            cue_points=[
                {"pos": 30.0, "name": "Intro", "num": 1},
                {"pos": 90.0, "name": "Drop", "num": 2},
            ],
        )
        with patch.object(panel, "_load_album_art"), patch.object(panel, "_load_waveform"):
            bridge._emit_track(track)
            qapp.processEvents()

        assert len(panel.waveform._cue_points) == 2
        assert panel.waveform._cue_points[0].pos == 30.0
        assert panel.waveform._cue_points[0].name == "Intro"
        assert panel.waveform._cue_points[0].num == 1
        assert panel.waveform._cue_points[1].pos == 90.0
        assert panel.waveform._cue_points[1].name == "Drop"
        assert panel.waveform._cue_points[1].num == 2

    def test_track_without_metadata(self, qapp, player_panel):
        """Track without metadata should show defaults."""
        panel, bridge = player_panel
        track = TrackInfo(file_path="/music/cool_track.mp3")
        with patch.object(panel, "_load_album_art"), patch.object(panel, "_load_waveform"):
            bridge._emit_track(track)
            qapp.processEvents()

        assert panel.title_label.text() == "cool_track"
        assert panel.artist_label.text() == "Unknown Artist"
        assert panel.bpm_label.text() == "BPM: --"

    def test_position_updates_waveform(self, qapp, player_panel):
        """Position changes should update waveform widget."""
        panel, bridge = player_panel
        bridge._emit_position(60.0, 240.0)
        qapp.processEvents()

        assert panel.waveform._duration == 240.0
        assert abs(panel.waveform._position - 0.25) < 0.01

    def test_queue_changed_updates_list(self, qapp, player_panel):
        """Queue changes should update the queue list widget."""
        panel, bridge = player_panel
        tracks = [
            TrackInfo(file_path="/a.mp3", title="Song A", artist="Artist 1"),
            TrackInfo(file_path="/b.mp3", title="Song B"),
        ]
        bridge._emit_queue(tracks)
        qapp.processEvents()

        assert panel.queue_list.count() == 2
        assert "Artist 1 - Song A" in panel.queue_list.item(0).text()
        assert "Song B" in panel.queue_list.item(1).text()

    def test_track_finished_adds_to_history(self, qapp, player_panel):
        """Finished tracks should appear at top of history list."""
        panel, bridge = player_panel
        track = TrackInfo(file_path="/done.mp3", title="Done Song", artist="Done Artist")
        bridge._emit_track_finished(track)
        qapp.processEvents()

        assert panel.history_list.count() >= 1
        assert "Done Artist - Done Song" in panel.history_list.item(0).text()

    def test_history_max_100(self, qapp, player_panel):
        """History should cap at 100 entries."""
        panel, bridge = player_panel
        panel.history_list.clear()
        for i in range(105):
            bridge._emit_track_finished(TrackInfo(file_path=f"/t{i}.mp3", title=f"T{i}"))
            qapp.processEvents()

        assert panel.history_list.count() == 100

    def test_speed_slider_initial(self, player_panel):
        """Speed slider should start at 100 (1.0x)."""
        panel, _ = player_panel
        assert panel.speed_slider.value() == 100
        assert panel.speed_label.text() == "1.0x"

    def test_speed_changed_updates_ui(self, qapp, player_panel):
        """Speed change from bridge should update slider and label."""
        panel, bridge = player_panel
        bridge.speed_changed.emit(1.5)
        qapp.processEvents()
        assert panel.speed_slider.value() == 150
        assert panel.speed_label.text() == "1.5x"

    def test_rating_changed_signal(self, qapp, player_panel):
        """Rating change should emit rating_changed with file path."""
        panel, bridge = player_panel
        # Set a current track first
        track = TrackInfo(file_path="/rated.mp3", title="Rated")
        with patch.object(panel, "_load_album_art"), patch.object(panel, "_load_waveform"):
            bridge._emit_track(track)
            qapp.processEvents()

        received = []
        panel.rating_changed.connect(lambda fp, r: received.append((fp, r)))
        panel.star_rating.rating_changed.emit(4)
        qapp.processEvents()

        assert received == [("/rated.mp3", 4)]

    def test_repeat_cycle(self, qapp, player_panel):
        """Repeat button should cycle through Off -> One -> All -> Off."""
        panel, _ = player_panel
        assert "Off" in panel.repeat_btn.text()

        panel.repeat_btn.click()
        qapp.processEvents()
        assert "One" in panel.repeat_btn.text()

        panel.repeat_btn.click()
        qapp.processEvents()
        assert "All" in panel.repeat_btn.text()

        panel.repeat_btn.click()
        qapp.processEvents()
        assert "Off" in panel.repeat_btn.text()

    def test_waveform_seek_connects_to_bridge(self, qapp, player_panel):
        """Waveform seek signal should be connected to bridge.seek."""
        panel, bridge = player_panel
        with patch.object(bridge, "seek") as mock_seek:
            panel.waveform.seek_requested.emit(60.0)
            qapp.processEvents()
            mock_seek.assert_called_once_with(60.0)

    def test_cues_changed_forwards_with_file_path(self, qapp, player_panel):
        """Waveform cue changes should emit cues_changed with file path."""
        panel, bridge = player_panel
        track = TrackInfo(file_path="/test/cue_edit.mp3", title="Cue Edit")
        with patch.object(panel, "_load_album_art"), patch.object(panel, "_load_waveform"):
            bridge._emit_track(track)
            qapp.processEvents()

        received = []
        panel.cues_changed.connect(lambda fp, cues: received.append((fp, cues)))

        cue_list = [{"pos": 10.0, "name": "Start", "num": 1}]
        panel.waveform.cues_changed.emit(cue_list)
        qapp.processEvents()

        assert len(received) == 1
        assert received[0][0] == "/test/cue_edit.mp3"
        assert received[0][1] == cue_list

    def test_cues_changed_no_track_is_noop(self, qapp, player_panel):
        """Cue changes without a current track should not emit."""
        panel, bridge = player_panel
        panel._current_track = None

        received = []
        panel.cues_changed.connect(lambda fp, cues: received.append((fp, cues)))

        panel.waveform.cues_changed.emit([{"pos": 5.0, "name": "X", "num": 1}])
        qapp.processEvents()

        assert received == []

    def _load_track_with_cues(self, qapp, panel, bridge, **kwargs):
        """Helper: emit a track (with cues) and pump the event loop."""
        track = TrackInfo(**kwargs)
        with patch.object(panel, "_load_album_art"), patch.object(panel, "_load_waveform"):
            bridge._emit_track(track)
            qapp.processEvents()
        return track

    def test_export_cues_writes_file(self, qapp, player_panel, tmp_path):
        """Exporting writes the current track's cues to the chosen file."""
        panel, bridge = player_panel
        self._load_track_with_cues(
            qapp,
            panel,
            bridge,
            file_path="/music/song.mp3",
            title="Song",
            artist="Artist",
            cue_points=[{"pos": 10.5, "name": "Intro", "num": 1}],
        )

        out = tmp_path / "song_cues.csv"
        with (
            patch(
                "vdj_manager.ui.widgets.player_panel.QFileDialog.getSaveFileName",
                return_value=(str(out), "CSV Files (*.csv)"),
            ),
            patch("vdj_manager.ui.widgets.player_panel.QMessageBox.information") as info,
        ):
            panel._on_export_cues()

        assert out.exists()
        assert "Intro" in out.read_text()
        info.assert_called_once()

    def test_export_cues_no_cues_shows_info(self, qapp, player_panel):
        """Export with no cues shows an info dialog and skips the file dialog."""
        panel, _ = player_panel
        panel.cue_table.set_cue_points([])

        with (
            patch("vdj_manager.ui.widgets.player_panel.QFileDialog.getSaveFileName") as dlg,
            patch("vdj_manager.ui.widgets.player_panel.QMessageBox.information") as info,
        ):
            panel._on_export_cues()

        dlg.assert_not_called()
        info.assert_called_once()

    def test_export_cues_cancel_is_noop(self, qapp, player_panel):
        """Cancelling the save dialog writes nothing."""
        panel, bridge = player_panel
        self._load_track_with_cues(
            qapp,
            panel,
            bridge,
            file_path="/s.mp3",
            cue_points=[{"pos": 1.0, "name": "A", "num": 1}],
        )

        with (
            patch(
                "vdj_manager.ui.widgets.player_panel.QFileDialog.getSaveFileName",
                return_value=("", ""),
            ),
            patch("vdj_manager.ui.widgets.player_panel.QMessageBox.information") as info,
        ):
            panel._on_export_cues()

        info.assert_not_called()

    def test_export_appends_extension_from_filter(self, qapp, player_panel, tmp_path):
        """A path without an extension gets one from the selected filter."""
        panel, bridge = player_panel
        self._load_track_with_cues(
            qapp,
            panel,
            bridge,
            file_path="/s.mp3",
            title="S",
            cue_points=[{"pos": 1.0, "name": "A", "num": 1}],
        )

        out_base = tmp_path / "mycues"  # no extension
        with (
            patch(
                "vdj_manager.ui.widgets.player_panel.QFileDialog.getSaveFileName",
                return_value=(str(out_base), "JSON Files (*.json)"),
            ),
            patch("vdj_manager.ui.widgets.player_panel.QMessageBox.information"),
        ):
            panel._on_export_cues()

        assert (tmp_path / "mycues.json").exists()

    def test_default_cue_filename(self, qapp, player_panel):
        """Default filename is derived from the current track's file stem."""
        panel, bridge = player_panel
        self._load_track_with_cues(
            qapp,
            panel,
            bridge,
            file_path="/music/My Track.mp3",
            title="X",
            cue_points=[{"pos": 1.0, "name": "A", "num": 1}],
        )
        assert panel._default_cue_filename() == "My Track_cues.csv"

    def test_default_cue_filename_no_track(self, player_panel):
        """Default filename falls back to 'cues.csv' when no track is loaded."""
        panel, _ = player_panel
        panel._current_track = None
        assert panel._default_cue_filename() == "cues.csv"

    def test_default_cue_filename_windows_path(self, qapp, player_panel):
        """Default filename handles Windows-style track paths on any OS."""
        panel, bridge = player_panel
        self._load_track_with_cues(
            qapp,
            panel,
            bridge,
            file_path="D:\\Music\\My Song.mp3",
            title="X",
            cue_points=[{"pos": 1.0, "name": "A", "num": 1}],
        )
        assert panel._default_cue_filename() == "My Song_cues.csv"


class TestWaveformLoading:
    """Changing track must never wait for a decode (it froze the UI for 1 s)."""

    def test_only_latest_request_runs_after_the_current_decode(self, player_panel):
        panel, _ = player_panel
        with patch("vdj_manager.ui.workers.player_workers.WaveformWorker") as worker_cls:
            panel._load_waveform("/a.mp3")
            panel._load_waveform("/b.mp3")
            panel._load_waveform("/c.mp3")

            assert [c.args[0] for c in worker_cls.call_args_list] == ["/a.mp3"]
            running = worker_cls.return_value
            running.wait.assert_not_called()
            running.quit.assert_not_called()

            panel._on_waveform_worker_finished()
            assert [c.args[0] for c in worker_cls.call_args_list] == ["/a.mp3", "/c.mp3"]

            panel._on_waveform_worker_finished()
            assert worker_cls.call_count == 2
            assert panel._waveform_worker is None

    def test_real_worker_is_released_when_done(self, qapp, player_panel):
        panel, _ = player_panel
        with patch(
            "vdj_manager.player.waveform.WaveformCache", side_effect=RuntimeError("no cache")
        ):
            panel._load_waveform("/missing.mp3")
            worker = panel._waveform_worker
            assert worker is not None and worker.parent() is panel
            worker.wait(5000)
            qapp.processEvents()
        assert panel._waveform_worker is None
