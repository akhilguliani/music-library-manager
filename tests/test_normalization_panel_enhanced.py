"""Tests for NormalizationPanel enhancements: apply, CSV export, limit."""

import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from vdj_manager.core.models import Song, Tags
from vdj_manager.ui.widgets.normalization_panel import NormalizationPanel


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class TestNormalizationPanelEnhanced:
    """Tests for normalization panel enhanced features."""

    def test_apply_button_exists(self, qapp):
        panel = NormalizationPanel()
        assert panel.apply_btn is not None
        assert panel.apply_btn.text() == "Apply Normalization"

    def test_apply_button_disabled_initially(self, qapp):
        panel = NormalizationPanel()
        assert not panel.apply_btn.isEnabled()

    def test_export_csv_button_exists(self, qapp):
        panel = NormalizationPanel()
        assert panel.export_csv_btn is not None
        assert panel.export_csv_btn.text() == "Export CSV"

    def test_export_csv_disabled_initially(self, qapp):
        panel = NormalizationPanel()
        assert not panel.export_csv_btn.isEnabled()

    def test_limit_spinner_exists(self, qapp):
        panel = NormalizationPanel()
        assert panel.limit_spin is not None
        assert panel.limit_spin.value() == 0  # All
        assert panel.limit_spin.specialValueText() == "All"

    def test_destructive_checkbox_exists(self, qapp):
        panel = NormalizationPanel()
        assert panel.destructive_check is not None
        assert not panel.destructive_check.isChecked()

    def test_buttons_enabled_after_measurement(self, qapp):
        panel = NormalizationPanel()
        # Simulate adding results
        panel.results_table.add_result(
            "/music/song.mp3",
            {
                "success": True,
                "current_lufs": -14.0,
                "gain_db": 0.5,
            },
        )

        panel._on_measurement_finished(True, "Done")

        assert panel.apply_btn.isEnabled()
        assert panel.export_csv_btn.isEnabled()

    def test_apply_no_results_shows_info(self, qapp):
        panel = NormalizationPanel()
        with patch.object(QMessageBox, "information") as mock_info:
            panel._on_apply_clicked()
            mock_info.assert_called_once()

    def test_destructive_shows_warning(self, qapp):
        panel = NormalizationPanel()
        panel.destructive_check.setChecked(True)
        # Add a result so it doesn't short-circuit on empty results
        panel.results_table.add_result(
            "/music/song.mp3",
            {
                "success": True,
                "current_lufs": -14.0,
                "gain_db": 0.5,
            },
        )

        with patch.object(
            QMessageBox, "warning", return_value=QMessageBox.StandardButton.No
        ) as mock_warn:
            panel._on_apply_clicked()
            mock_warn.assert_called_once()

    def test_limit_respected_in_paths(self, qapp):
        panel = NormalizationPanel()
        songs = [Song(file_path=f"/music/song{i}.mp3", tags=Tags()) for i in range(10)]
        panel._tracks = songs
        panel.limit_spin.setValue(3)

        paths = panel._get_audio_paths()
        assert len(paths) == 3

    def test_limit_zero_means_all(self, qapp):
        panel = NormalizationPanel()
        songs = [Song(file_path=f"/music/song{i}.mp3", tags=Tags()) for i in range(5)]
        panel._tracks = songs
        panel.limit_spin.setValue(0)

        paths = panel._get_audio_paths()
        assert len(paths) == 5

    def test_export_csv_writes_file(self, qapp):
        panel = NormalizationPanel()
        panel.results_table.add_result(
            "/music/song.mp3",
            {
                "success": True,
                "current_lufs": -14.0,
                "gain_db": 0.5,
            },
        )

        with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as f:
            csv_path = f.name

        with patch.object(QFileDialog, "getSaveFileName", return_value=(csv_path, "")):
            with patch.object(QMessageBox, "information"):
                panel._on_export_csv()

        # File should have been written
        content = Path(csv_path).read_text()
        assert "song.mp3" in content
        Path(csv_path).unlink()

    def test_on_apply_finished_re_enables_buttons(self, qapp):
        panel = NormalizationPanel()
        panel.results_table.add_result(
            "/music/song.mp3",
            {
                "success": True,
                "current_lufs": -14.0,
                "gain_db": 0.5,
            },
        )

        panel._on_apply_finished(True, "Done")

        assert panel.start_btn.isEnabled()
        assert panel.apply_btn.isEnabled()

    def test_is_running_checks_both_workers(self, qapp):
        panel = NormalizationPanel()
        assert not panel.is_running()

        # Mock running worker
        mock_worker = MagicMock()
        mock_worker.isRunning.return_value = True
        panel._worker = mock_worker
        assert panel.is_running()

        panel._worker = None
        panel._apply_worker = mock_worker
        assert panel.is_running()


# -- Apply = VirtualDJ level corrections ----------------------------------------

_PANEL = "vdj_manager.ui.widgets.normalization_panel"
_LEVEL = "vdj_manager.normalize.vdj_level"


def _scanned(path, volume):
    from vdj_manager.core.models import Infos, Scan

    return Song(file_path=path, scan=Scan(Bpm=0.5, Volume=volume), infos=Infos(SongLength=200))


@pytest.fixture
def level_panel(qapp, tmp_path):
    """A panel with two D:/ tracks on the "drive": one level 6 dB off, one right."""
    from vdj_manager.normalize.vdj_level import volume_for

    ref = -11.5
    songs = [
        _scanned("D:/Main/loud.mp3", volume_for(-16.0, ref)),
        _scanned("D:/Main/ok.mp3", volume_for(-10.0, ref)),
        _scanned("D:/Samples/kick.mp3", volume_for(-16.0, ref)),  # excluded folder
        _scanned("D:/Main/gone.mp3", 1.0),  # not on the drive
    ]
    local = {s.file_path: str(tmp_path / s.file_path[3:]) for s in songs[:3]}
    panel = NormalizationPanel()
    panel.set_database(MagicMock(), songs)
    with patch("vdj_manager.player.paths.media_path", side_effect=lambda p: local.get(p, p)):
        yield panel, local


def test_windows_path_tracks_are_measured_from_the_drive(level_panel):
    """The panel skipped every D:/ path, so the MyNVMe database had 0 tracks."""
    panel, local = level_panel
    assert panel._get_audio_paths() == list(local.values())
    # Destructive mode never follows a database path to the music drive.
    assert panel._get_audio_paths(on_disk_only=True) == []


def _finish_apply(panel, local, lufs=-10.0):
    panel._apply_tracks = panel._audio_tracks()  # what the Apply click resolves
    for path in local.values():
        panel._collect_loudness(path, {"success": True, "current_lufs": lufs})
    panel._on_apply_finished(True, "Successfully measured 3 tracks")


def test_apply_writes_confirmed_level_corrections(level_panel):
    """Non-destructive Apply only measured: it reported success and wrote nothing."""
    from vdj_manager.normalize.vdj_level import volume_for

    panel, local = level_panel
    applied = []
    panel.levels_applied.connect(applied.append)
    with (
        patch(f"{_LEVEL}.second_readings", side_effect=lambda paths: dict.fromkeys(paths, -10.2)),
        patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes) as ask,
        patch("vdj_manager.ui.saving.ready_to_write", return_value=True) as ready,
        patch("vdj_manager.ui.saving.save_database", return_value=True) as save,
    ):
        _finish_apply(panel, local)
    assert "Correct 1 levels and fill 0 empty ones?" in ask.call_args.args[2]
    ready.assert_called_once()
    (call,) = panel._database.update_song_scan.call_args_list  # not the Samples track
    assert call.args == ("D:/Main/loud.mp3",)
    assert float(call.kwargs["Volume"]) == pytest.approx(volume_for(-10.0, -11.5))
    save.assert_called_once()
    assert applied == [1]


def test_apply_writes_nothing_when_declined_or_unconfirmed(level_panel):
    panel, local = level_panel
    with (
        patch(f"{_LEVEL}.second_readings", side_effect=lambda paths: dict.fromkeys(paths, -10.2)),
        patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No),
        patch("vdj_manager.ui.saving.ready_to_write") as ready,
    ):
        _finish_apply(panel, local)
    ready.assert_not_called()
    with (
        patch(f"{_LEVEL}.second_readings", side_effect=lambda paths: dict.fromkeys(paths, -16.0)),
        patch.object(QMessageBox, "question") as ask,
        patch.object(QMessageBox, "information") as info,
    ):
        _finish_apply(panel, local)  # the second reading disagrees
    ask.assert_not_called()
    assert "measurements disagree" in info.call_args.args[2]
    panel._database.update_song_scan.assert_not_called()


def test_destructive_apply_does_not_touch_levels(level_panel):
    panel, local = level_panel
    with patch.object(QMessageBox, "question") as ask, patch.object(QMessageBox, "information"):
        panel._on_apply_finished(True, "Rewrote 0 audio files")  # nothing collected
    ask.assert_not_called()
    panel._database.update_song_scan.assert_not_called()
