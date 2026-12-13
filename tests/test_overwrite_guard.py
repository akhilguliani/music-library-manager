"""Analyses ask before replacing values that already exist."""

from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from vdj_manager.core.models import Song, Tags
from vdj_manager.ui.saving import (
    confirm_mood_tags,
    has_energy,
    has_genre,
    tracks_to_overwrite,
)
from vdj_manager.ui.widgets.analysis_panel import AnalysisPanel

Button = QMessageBox.StandardButton


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _tracks():
    return [
        Song(file_path="/m/a.mp3", tags=Tags(grouping="7", genre="Zouk", user2="#fire")),
        Song(file_path="/m/b.mp3", tags=Tags()),
        Song(file_path="/m/c.mp3", tags=Tags(grouping="3")),
    ]


def test_no_question_when_nothing_would_be_replaced(qapp):
    tracks = [Song(file_path="/m/b.mp3", tags=Tags())]
    with patch.object(QMessageBox, "question") as question:
        assert tracks_to_overwrite(None, "an energy value", tracks, has_energy) == tracks
        assert confirm_mood_tags(None, tracks)
    question.assert_not_called()


@pytest.mark.parametrize(
    "reply, expected",
    [
        (Button.Yes, ["/m/a.mp3", "/m/b.mp3", "/m/c.mp3"]),
        (Button.No, ["/m/b.mp3"]),
        (Button.Cancel, None),
    ],
)
def test_replace_keep_or_cancel(qapp, reply, expected):
    with patch.object(QMessageBox, "question", return_value=reply) as question:
        chosen = tracks_to_overwrite(None, "an energy value", _tracks(), has_energy)
    assert (chosen and [t.file_path for t in chosen]) == expected
    assert "2 of 3 tracks already have an energy value" in question.call_args.args[2]


def test_genre_and_mood_predicates(qapp):
    tracks = _tracks()
    assert [has_genre(t) for t in tracks] == [True, False, False]
    with patch.object(QMessageBox, "question", return_value=Button.No) as question:
        assert not confirm_mood_tags(None, tracks)
    assert "1 of 3 tracks already have hashtags" in question.call_args.args[2]


def test_energy_analyze_all_keeps_existing_values_when_asked(qapp):
    """The Energy tab's Analyze All used to overwrite every Grouping value."""
    panel = AnalysisPanel()
    panel._database = MagicMock()
    panel._tracks = _tracks()
    with (
        patch.object(panel, "_get_audio_tracks", return_value=_tracks()),
        patch.object(QMessageBox, "question", return_value=Button.No),
        patch("vdj_manager.ui.widgets.analysis_panel.ready_to_write", return_value=True),
        patch("vdj_manager.ui.widgets.analysis_panel.EnergyWorker") as worker,
    ):
        panel._on_energy_clicked(untagged_only=False)
    assert [t.file_path for t in worker.call_args.args[0]] == ["/m/b.mp3"]


def test_energy_analyze_all_cancel_starts_nothing(qapp):
    panel = AnalysisPanel()
    panel._database = MagicMock()
    with (
        patch.object(panel, "_get_audio_tracks", return_value=_tracks()),
        patch.object(QMessageBox, "question", return_value=Button.Cancel),
        patch("vdj_manager.ui.widgets.analysis_panel.ready_to_write") as ready,
        patch("vdj_manager.ui.widgets.analysis_panel.EnergyWorker") as worker,
    ):
        panel._on_energy_clicked(untagged_only=False)
    ready.assert_not_called()
    worker.assert_not_called()
