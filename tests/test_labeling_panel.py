"""Tests for the Labeling panel (generic label tasks with playback)."""

from unittest.mock import MagicMock

import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from vdj_manager.analysis.labels import SKIP, LabelStore, LabelTask, QueueItem, make_options
from vdj_manager.core.models import Infos, Song, Tags
from vdj_manager.ui.widgets.labeling_panel import LabelingPanel, NewTaskDialog


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _db(n=3):
    songs = {
        f"D:/m/{i}.mp3": Song(
            FilePath=f"D:/m/{i}.mp3",
            tags=Tags(Author="Artist", Title=f"Song {i}", User2="#groove #sensual"),
            infos=Infos(SongLength=200.0),
        )
        for i in range(n)
    }
    db = MagicMock()
    db.songs = songs
    db.get_song.side_effect = songs.get
    return db


def _store(tmp_path, hide=False):
    store = LabelStore(tmp_path / "labels.db")
    source = {"kind": "hashtag", "tag": "sensual", "hide_tags": hide}
    task = LabelTask("check", "Is this #sensual?", make_options(["yes", "no"]), source)
    store.create_task(task, [QueueItem(f"D:/m/{i}.mp3", f"hint {i}") for i in range(3)])
    return store


def _panel(tmp_path, bridge=None, hide=False):
    panel = LabelingPanel(bridge, store=_store(tmp_path, hide))
    panel.set_database(_db())
    panel.open_task("check")
    QCoreApplication.processEvents()
    return panel


def test_options_become_buttons_and_card_shows_track(qapp, tmp_path):
    panel = _panel(tmp_path)
    assert [b.text() for b in panel._option_buttons] == ["[1] Yes", "[2] No"]
    assert panel.title_label.text() == "Artist - Song 0"
    assert panel.hint_label.text() == "hint 0"
    assert "#sensual" in panel.tags_label.text()
    assert panel.progress_label.text() == "0 / 3 answered"


def test_hidden_tags_for_unbiased_checks(qapp, tmp_path):
    panel = _panel(tmp_path, hide=True)
    assert panel.tags_label.text() == ""


def test_answer_skip_back_and_resume(qapp, tmp_path):
    panel = _panel(tmp_path)
    store = panel._store
    panel.answer("yes")
    panel.answer(SKIP)
    assert store.answers("check", include_skips=True) == {"D:/m/0.mp3": "yes", "D:/m/1.mp3": SKIP}
    assert panel.current_item().file_path == "D:/m/2.mp3"
    panel.go_back()
    assert panel.current_item().file_path == "D:/m/1.mp3"
    panel.answer("no")  # changes the earlier answer
    assert store.answers("check")["D:/m/1.mp3"] == "no"
    # a fresh panel resumes at the first unanswered track
    again = LabelingPanel(None, store=store)
    again.set_database(_db())
    again.open_task("check")
    assert again.current_item().file_path == "D:/m/2.mp3"
    again.answer("yes")
    assert again.current_item() is None and "All done" in again.title_label.text()


def test_previous_answer_is_highlighted(qapp, tmp_path):
    panel = _panel(tmp_path)
    panel.answer("no")
    panel.go_back()
    assert [b.isChecked() for b in panel._option_buttons] == [False, True]


def test_task_list_shows_progress(qapp, tmp_path):
    panel = _panel(tmp_path)
    panel.answer("yes")
    assert panel.task_list.item(0).text() == "check  (1/3)"


def test_playback_starts_at_preview_point_and_keeps_db_path(qapp, tmp_path):
    bridge = MagicMock()
    bridge.engine.current_track = None
    panel = _panel(tmp_path, bridge=bridge)
    played = bridge.play_track.call_args.args[0]
    assert played.file_path == "D:/m/0.mp3"  # the engine resolves the local file
    assert played.start_s == pytest.approx(0.30 * 200.0)
    panel.jump()
    bridge.seek.assert_called_with(0.60 * 200.0)
    bridge.engine.current_track = played
    panel.toggle_play()
    bridge.toggle_play_pause.assert_called_once()


def test_database_reload_does_not_restart_audio(qapp, tmp_path):
    bridge = MagicMock()
    panel = _panel(tmp_path, bridge=bridge)
    calls = bridge.play_track.call_count
    panel.set_database(_db())
    assert bridge.play_track.call_count == calls


def test_add_task_dedupes_names_and_skips_empty(qapp, tmp_path):
    panel = _panel(tmp_path)
    task = LabelTask("check", "Q?", make_options(["a", "b"]), {"kind": "custom"})
    panel.add_task(task, [QueueItem("D:/m/0.mp3")])
    assert "check (2)" in [t.name for t in panel._store.tasks()]
    panel.add_task(LabelTask("empty", "Q?", make_options(["a"]), {}), [])
    assert "empty" not in [t.name for t in panel._store.tasks()]
    assert "empty" in panel.status_label.text()


def test_new_task_dialog_params_follow_builder(qapp):
    dialog = NewTaskDialog()
    keys = [dialog.builder_combo.itemData(i) for i in range(dialog.builder_combo.count())]
    dialog.builder_combo.setCurrentIndex(keys.index("element_close_calls"))
    assert dialog.params() == {"first": "water", "second": "wind", "n": 50}
    dialog.builder_combo.setCurrentIndex(keys.index("hashtag_check"))
    assert dialog.params() == {"tag": "sensual", "n": 50}


def test_new_button_needs_database(qapp, tmp_path):
    panel = LabelingPanel(None, store=LabelStore(tmp_path / "l.db"))
    assert not panel.new_btn.isEnabled()
    panel.set_database(_db())
    assert panel.new_btn.isEnabled()


def test_switching_tasks_removes_old_option_buttons(qapp, tmp_path):
    from PySide6.QtWidgets import QPushButton

    panel = _panel(tmp_path)
    task = LabelTask("el", "Which?", make_options(["earth", "water", "none"]), {"kind": "elements"})
    panel._store.create_task(task, [QueueItem("D:/m/0.mp3")])
    panel.open_task("el")
    QCoreApplication.processEvents()
    option_texts = [b.text() for b in panel.findChildren(QPushButton) if b.text().startswith("[")]
    assert option_texts == ["[1] Earth", "[2] Water", "[3] None"]


def test_keys_inside_main_window_are_not_ambiguous(qapp, tmp_path):
    """Regression: Space was registered twice (main window + panel), so Qt
    treated it as ambiguous and ran neither: nothing played. (A test window
    is not active under pytest on macOS, so check the wiring, not key events.)"""
    from collections import Counter

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QShortcut

    from vdj_manager.ui.main_window import MainWindow

    window = MainWindow()
    panel = window.labeling_panel
    panel.autoplay_check.setChecked(False)  # no real VLC/waveform work
    window_keys = Counter(
        s.key().toString()
        for s in window.findChildren(QShortcut)
        if s.parent() is window and s.key().toString()
    )
    panel_keys = Counter(s.key().toString() for s in panel.findChildren(QShortcut))
    assert not set(window_keys) & set(panel_keys)
    assert all(n == 1 for n in panel_keys.values())

    calls = []
    panel.toggle_play = lambda: calls.append("panel")
    window._playback_bridge.toggle_play_pause = lambda: calls.append("bridge")
    window._navigation.navigate_to("Labeling")
    window._on_play_pause_shortcut()
    window._navigation.navigate_to("Player")
    window._on_play_pause_shortcut()
    assert calls == ["panel", "bridge"]
    panel._store = _store(tmp_path)
    panel.set_database(_db())
    panel.open_task("check")
    assert all(b.focusPolicy() == Qt.FocusPolicy.NoFocus for b in panel._option_buttons)
    window.close()


def test_card_says_which_database_to_load(qapp, tmp_path):
    """Regression: with no (or the wrong) database the card showed a bare path."""
    from vdj_manager.config import MYNVME_VDJ_DB

    store = LabelStore(tmp_path / "l.db")
    source = {"kind": "custom", "database": str(MYNVME_VDJ_DB)}
    store.create_task(
        LabelTask("t", "Q?", make_options(["a", "b"]), source), [QueueItem("D:/m/x.mp3")]
    )
    panel = LabelingPanel(None, store=store)
    panel.open_task("t")
    assert panel.title_label.text() == "x"
    assert panel.details_label.text().startswith("No database loaded: load the MyNVMe database")
    panel.set_database(_db())  # loaded, but the track isn't in it
    assert "Track not in the loaded database: load the MyNVMe" in panel.details_label.text()


def test_built_task_records_its_database(qapp, tmp_path):
    from pathlib import Path

    panel = LabelingPanel(None, store=LabelStore(tmp_path / "l.db"))
    db = _db()
    db.db_path = Path("/x/database.xml")
    panel.set_database(db)
    task = LabelTask("t", "Q?", make_options(["a"]), {"kind": "custom"})
    panel._on_built((task, [QueueItem("D:/m/0.mp3")]))
    assert panel._store.task("t").source["database"] == "/x/database.xml"
