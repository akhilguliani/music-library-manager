"""Tests for the tag editor widget and its hand-off to the Database panel."""

from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from vdj_manager.core.models import Song, Tags
from vdj_manager.ui.widgets.database_panel import DatabasePanel
from vdj_manager.ui.widgets.tag_editor import TagEditor


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _edits(editor: TagEditor) -> list[tuple[str, dict]]:
    seen: list[tuple[str, dict]] = []
    editor.tags_edited.connect(lambda path, updates, _done: seen.append((path, updates)))
    return seen


class TestTagEditor:
    def test_save_emits_only_the_changed_fields(self, qapp):
        editor = TagEditor()
        seen = _edits(editor)
        editor.show_track(
            Song(file_path="/m/a.mp3", tags=Tags(title="A", author="X", year=2020, grouping="7"))
        )
        editor.tag_title_input.setText("B")
        editor.tag_year_spin.setValue(0)
        editor.tag_energy_spin.setValue(8)
        editor.tag_bpm_spin.setValue(92.5)
        editor._on_tag_save_clicked()
        assert seen == [("/m/a.mp3", {"Title": "B", "Year": None, "Bpm": "92.5", "Grouping": "8"})]

    def test_nothing_emitted_without_changes(self, qapp):
        editor = TagEditor()
        seen = _edits(editor)
        editor.show_track(Song(file_path="/m/a.mp3", tags=Tags(title="A", bpm=100.0, rating=3)))
        editor._on_tag_save_clicked()
        assert seen == []

    def test_track_without_tags(self, qapp):
        editor = TagEditor()
        seen = _edits(editor)
        editor.show_track(Song(file_path="/m/a.mp3"))
        assert editor.tag_title_input.text() == ""
        editor.tag_genre_combo.setCurrentText("Zouk")
        editor._on_tag_save_clicked()
        assert seen == [("/m/a.mp3", {"Genre": "Zouk"})]

    def test_file_to_vdj_emits_the_file_values(self, qapp, tmp_path):
        audio = tmp_path / "a.mp3"
        audio.write_bytes(b"x")
        editor = TagEditor()
        seen = _edits(editor)
        editor.show_track(Song(file_path=str(audio), tags=Tags(title="Old")))
        with (
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
            patch(
                "vdj_manager.files.id3_editor.FileTagEditor.read_tags",
                return_value={"title": "From file"},
            ),
        ):
            editor._on_sync_file_to_vdj()
        assert seen == [(str(audio), {"Title": "From file"})]


class TestPanelAppliesEdits:
    def test_second_edit_compares_against_the_saved_value(self, qapp):
        """The editor kept the track as it was before the first save, so
        changing a value back (A -> B -> A) was seen as 'no change'."""
        panel = DatabasePanel()
        first = Song(file_path="/m/a.mp3", tags=Tags(title="A"))
        panel._tracks = [first]
        panel.track_model.set_tracks(panel._tracks)
        db = MagicMock()
        db.get_song.return_value = Song(file_path="/m/a.mp3", tags=Tags(title="B"))
        panel._database = db
        editor = panel.tag_editor

        editor.show_track(first)
        editor.tag_title_input.setText("B")
        editor._on_tag_save_clicked()
        assert editor.track.tags.title == "B"

        editor.tag_title_input.setText("A")
        editor._on_tag_save_clicked()
        assert [c.kwargs for c in db.update_song_tags.call_args_list] == [
            {"Title": "B"},
            {"Title": "A"},
        ]

    def test_inline_table_edit_keeps_what_is_typed_in_the_editor(self, qapp):
        panel = DatabasePanel()
        first = Song(file_path="/m/a.mp3", tags=Tags(title="A"))
        panel._tracks = [first]
        panel.track_model.set_tracks(panel._tracks)
        db = MagicMock()
        db.get_song.return_value = Song(file_path="/m/a.mp3", tags=Tags(title="A", key="8A"))
        panel._database = db
        panel.tag_editor.show_track(first)
        panel.tag_editor.tag_comment_input.setText("typed, not saved")

        panel._on_tag_edit_requested("/m/a.mp3", "key", "8A")

        assert panel.tag_editor.tag_comment_input.text() == "typed, not saved"
        assert panel.tag_editor.track.tags.key == "8A"

    def test_no_success_message_without_a_database(self, qapp):
        panel = DatabasePanel()
        panel.status_label.setText("")
        panel.tag_editor.show_track(Song(file_path="/m/a.mp3", tags=Tags(title="A")))
        panel.tag_editor.tag_title_input.setText("B")
        panel.tag_editor._on_tag_save_clicked()
        assert panel.status_label.text() == ""


class TestMissingFile:
    def test_sync_buttons_say_when_the_file_is_missing(self, qapp):
        """A click on a missing file used to do nothing at all."""
        editor = TagEditor()
        editor.show_track(Song(file_path="/nowhere/a.mp3", tags=Tags(title="A")))
        with patch.object(QMessageBox, "warning") as warning:
            editor._on_sync_vdj_to_file()
            editor._on_sync_file_to_vdj()
            editor._on_file_tag_save()
        assert warning.call_count == 3


class TestSelectionFeedsTheEditor:
    def test_editor_shows_the_row_just_clicked(self, qapp):
        """The handler read selectedRows() inside currentRowChanged, which
        still held the previous row: the editor was always one track behind."""
        panel = DatabasePanel()
        panel._tracks = [
            Song(file_path=f"/m/{name}.mp3", tags=Tags(title=name)) for name in ("a", "b", "c")
        ]
        panel.track_model.set_tracks(panel._tracks)
        selected = []
        panel.track_selected.connect(selected.append)

        for row in (0, 2, 1):
            panel.track_table.selectRow(row)
            index = panel.track_table.currentIndex()
            expected = panel.track_model.get_track(panel._map_to_source(index).row())
            assert panel.tag_editor.track is expected
            assert selected[-1] is expected
        assert len({t.file_path for t in selected}) == 3
