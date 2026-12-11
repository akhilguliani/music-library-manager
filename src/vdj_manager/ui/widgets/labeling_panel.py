"""Labeling panel: answer label tasks track by track, with playback.

Generic over :class:`~vdj_manager.analysis.labels.LabelTask`: the buttons
and shortcuts come from the task's options. Number keys answer, ``S``
skips, ``Backspace`` goes back, ``Space`` plays/pauses, ``J`` jumps
through the track (30% → 60% → 85%). New tasks come from the registered
queue builders (:data:`~vdj_manager.analysis.label_queues.BUILDERS`).
"""

from __future__ import annotations

import dataclasses
import logging
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from vdj_manager.analysis.label_queues import BUILDERS
from vdj_manager.analysis.labels import SKIP, LabelStore, LabelTask, QueueItem
from vdj_manager.ui.workers.base_worker import SimpleWorker

logger = logging.getLogger(__name__)

PREVIEW_POINTS = (0.30, 0.60, 0.85)  # J cycles through these


def build_task(songs: list, store: LabelStore, builder: str, params: dict[str, Any]):
    """Build a task + queue from the library songs (slow parts: features, model)."""
    from vdj_manager.analysis.label_queues import LabelContext, build
    from vdj_manager.analysis.track_filter import choose_tracks

    candidates, _ = choose_tracks(songs)
    ctx = LabelContext(candidates)
    needs = BUILDERS[builder].needs
    if needs:
        from vdj_manager.analysis.analysis_cache import DEFAULT_ANALYSIS_CACHE_PATH, AnalysisCache
        from vdj_manager.analysis.energy_scale import load_inputs

        cache = AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH)
        if needs == "model":
            from vdj_manager.analysis.elements import current_model, load_seeds, training_labels
            from vdj_manager.analysis.model_suite import ModelSuite
            from vdj_manager.analysis.tag_history import TagHistory

            ctx.labels = training_labels(
                load_seeds(), store.answers_by_source("elements"), candidates
            )
            ctx.model, _, _, ctx.inputs = current_model(
                candidates, TagHistory(), cache, ModelSuite().required_models(), ctx.labels
            )
        else:
            ctx.inputs = load_inputs(cache, [local for _, local in candidates], with_mik=False)
    return build(builder, ctx, params)


class _BuildWorker(SimpleWorker):
    def __init__(self, songs, store, builder, params, parent=None):
        super().__init__(parent)
        self._args = (songs, store, builder, params)

    def do_work(self):
        return build_task(*self._args)


class NewTaskDialog(QDialog):
    """Pick a queue builder and its parameters."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("New labeling task")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        self.builder_combo = QComboBox()
        for key, spec in BUILDERS.items():
            self.builder_combo.addItem(spec.title, key)
        layout.addWidget(self.builder_combo)
        self.description = QLabel()
        self.description.setWordWrap(True)
        layout.addWidget(self.description)
        self.form_host = QWidget()
        self.form = QFormLayout(self.form_host)
        layout.addWidget(self.form_host)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._fields: dict[str, QWidget] = {}
        self.builder_combo.currentIndexChanged.connect(self._rebuild_form)
        self._rebuild_form()

    def _rebuild_form(self) -> None:
        while self.form.rowCount():
            self.form.removeRow(0)
        self._fields = {}
        spec = BUILDERS[self.builder()]
        self.description.setText(spec.description)
        for name, default in spec.params.items():
            widget: QWidget
            if name in spec.choices:
                combo = QComboBox()
                combo.addItems(list(spec.choices[name]))
                combo.setCurrentText(str(default))
                widget = combo
            elif isinstance(default, int):
                spin = QSpinBox()
                spin.setRange(1, 2000)
                spin.setValue(default)
                widget = spin
            else:
                widget = QLineEdit(str(default))
            self.form.addRow(name.replace("_", " "), widget)
            self._fields[name] = widget

    def builder(self) -> str:
        return str(self.builder_combo.currentData())

    def params(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, widget in self._fields.items():
            if isinstance(widget, QSpinBox):
                out[name] = widget.value()
            elif isinstance(widget, QComboBox):
                out[name] = widget.currentText()
            elif isinstance(widget, QLineEdit):
                out[name] = widget.text().strip()
        return out


class LabelingPanel(QWidget):
    """Answer label tasks one track at a time."""

    def __init__(self, playback_bridge=None, store: LabelStore | None = None, parent=None):
        super().__init__(parent)
        self._bridge = playback_bridge
        self._store = store or LabelStore()
        self._database = None
        self._task: LabelTask | None = None
        self._queue: list[QueueItem] = []
        self._answers: dict[str, str] = {}
        self._index = 0
        self._done = 0  # answered tracks of the open task (incl. skips)
        self._track: Any = None  # TrackInfo of the card shown
        self._preview_step = 0
        self._worker: _BuildWorker | None = None
        self._option_buttons: list[QPushButton] = []
        self._setup_ui()
        self._setup_shortcuts()
        self.refresh_tasks()

    # -- UI ------------------------------------------------------------------

    def _setup_ui(self) -> None:
        layout = QHBoxLayout(self)

        left = QVBoxLayout()
        left.addWidget(QLabel("<b>Label tasks</b>"))
        self.task_list = QListWidget()
        self.task_list.currentItemChanged.connect(self._on_task_selected)
        left.addWidget(self.task_list, stretch=1)
        row = QHBoxLayout()
        self.new_btn = QPushButton("New…")
        self.new_btn.clicked.connect(self._on_new_task)
        self.new_btn.setEnabled(False)
        self.delete_btn = QPushButton("Delete")
        self.delete_btn.clicked.connect(self._on_delete_task)
        row.addWidget(self.new_btn)
        row.addWidget(self.delete_btn)
        left.addLayout(row)
        self.status_label = QLabel("Load a database to create tasks.")
        self.status_label.setWordWrap(True)
        left.addWidget(self.status_label)
        layout.addLayout(left, stretch=1)

        right = QVBoxLayout()
        self.question_label = QLabel("Pick or create a task")
        self.question_label.setStyleSheet("font-size: 18px; font-weight: bold;")
        right.addWidget(self.question_label)
        self.progress_label = QLabel("")
        right.addWidget(self.progress_label)
        self.title_label = QLabel("")
        self.title_label.setStyleSheet("font-size: 22px;")
        self.title_label.setWordWrap(True)
        right.addWidget(self.title_label)
        self.details_label = QLabel("")
        self.details_label.setWordWrap(True)
        right.addWidget(self.details_label)
        self.tags_label = QLabel("")
        self.tags_label.setWordWrap(True)
        right.addWidget(self.tags_label)
        self.hint_label = QLabel("")
        self.hint_label.setStyleSheet("font-style: italic;")
        right.addWidget(self.hint_label)

        self.options_row = QHBoxLayout()
        right.addLayout(self.options_row)

        controls = QHBoxLayout()
        self.back_btn = QPushButton("← Back (Backspace)")
        self.back_btn.clicked.connect(self.go_back)
        self.skip_btn = QPushButton("Skip (S)")
        self.skip_btn.clicked.connect(lambda: self.answer(SKIP))
        self.play_btn = QPushButton("Play/Pause (Space)")
        self.play_btn.clicked.connect(self.toggle_play)
        self.jump_btn = QPushButton("Jump (J)")
        self.jump_btn.clicked.connect(self.jump)
        self.autoplay_check = QCheckBox("Auto-play")
        self.autoplay_check.setChecked(self._bridge is not None)
        self.autoplay_check.setEnabled(self._bridge is not None)
        for w in (self.back_btn, self.skip_btn, self.play_btn, self.jump_btn, self.autoplay_check):
            w.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            controls.addWidget(w)
        controls.addStretch()
        right.addLayout(controls)
        right.addStretch()
        layout.addLayout(right, stretch=3)
        self._set_card_enabled(False)

    def _setup_shortcuts(self) -> None:
        # Space is the main window's play/pause shortcut, which calls
        # toggle_play() while this panel is shown (a second Space shortcut
        # here would make the key ambiguous, and Qt then runs neither).
        ctx = Qt.ShortcutContext.WidgetWithChildrenShortcut
        for key, slot in (
            ("S", lambda: self.answer(SKIP)),
            ("Backspace", self.go_back),
            ("J", self.jump),
        ):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.setContext(ctx)
            shortcut.activated.connect(slot)
        self._option_shortcuts: list[QShortcut] = []

    def _set_card_enabled(self, enabled: bool) -> None:
        for w in (self.back_btn, self.skip_btn, self.play_btn, self.jump_btn):
            w.setEnabled(enabled)
        for b in self._option_buttons:
            b.setEnabled(enabled)

    # -- database / tasks --------------------------------------------------------

    def set_database(self, database, tracks=None) -> None:
        self._database = database
        self.new_btn.setEnabled(database is not None)
        self.status_label.setText(
            "" if database is not None else "Load a database to create tasks."
        )
        if self._task:
            self._show_current(autoplay=False)

    def refresh_tasks(self, select: str | None = None) -> None:
        current = select or (self._task.name if self._task else None)
        progress = self._store.progress()
        self.task_list.blockSignals(True)
        self.task_list.clear()
        for task in self._store.tasks():
            item = QListWidgetItem(self._task_label(task.name, *progress.get(task.name, (0, 0))))
            item.setData(Qt.ItemDataRole.UserRole, task.name)
            self.task_list.addItem(item)
            if task.name == current:
                self.task_list.setCurrentItem(item)
        self.task_list.blockSignals(False)
        if current and self.task_list.currentItem() is not None:
            self.open_task(current)

    def _select_row(self, name: str) -> None:
        for row in range(self.task_list.count()):
            item = self.task_list.item(row)
            if (
                item.data(Qt.ItemDataRole.UserRole) == name
                and item is not self.task_list.currentItem()
            ):
                self.task_list.blockSignals(True)
                self.task_list.setCurrentItem(item)
                self.task_list.blockSignals(False)

    @staticmethod
    def _task_label(name: str, done: int, total: int) -> str:
        return f"{name}  ({done}/{total})"

    def _on_task_selected(self, item, _previous=None) -> None:
        if item is not None:
            self.open_task(item.data(Qt.ItemDataRole.UserRole))

    def open_task(self, name: str) -> None:
        task = self._store.task(name)
        if task is None:
            return
        self._task = task
        self._select_row(name)
        self._queue = self._store.queue(name)
        self._answers = self._store.answers(name, include_skips=True)
        self._done = sum(q.file_path in self._answers for q in self._queue)
        self._index = next(
            (i for i, q in enumerate(self._queue) if q.file_path not in self._answers),
            len(self._queue),
        )
        self.question_label.setText(task.question)
        self._build_option_buttons()
        self._show_current()

    def _build_option_buttons(self) -> None:
        for b in self._option_buttons:
            self.options_row.removeWidget(b)
            b.hide()
            b.setParent(None)  # detach now; deleteLater alone leaves it floating
            b.deleteLater()
        for s in self._option_shortcuts:
            s.setEnabled(False)
            s.deleteLater()
        self._option_buttons, self._option_shortcuts = [], []
        assert self._task is not None
        for opt in self._task.options:
            btn = QPushButton(f"[{opt.key}] {opt.text}")
            btn.setMinimumHeight(44)
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # keys never re-click an answer
            btn.clicked.connect(lambda _=False, v=opt.value: self.answer(v))
            self.options_row.addWidget(btn)
            self._option_buttons.append(btn)
            shortcut = QShortcut(QKeySequence(opt.key.upper()), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda v=opt.value: self.answer(v))
            self._option_shortcuts.append(shortcut)

    def _on_new_task(self) -> None:
        dialog = NewTaskDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.start_build(dialog.builder(), dialog.params())

    def start_build(self, builder: str, params: dict[str, Any]) -> None:
        """Build a task in the background (features and model load take seconds)."""
        if self._database is None or self._worker is not None:
            return
        self.status_label.setText("Building queue…")
        self.new_btn.setEnabled(False)
        songs = list(self._database.songs.values())
        self._worker = _BuildWorker(songs, self._store, builder, params, self)
        self._worker.finished_work.connect(self._on_built)
        self._worker.error.connect(self._on_build_error)
        self._worker.finished.connect(self._worker.deleteLater)
        self._worker.start()

    def _on_built(self, result) -> None:
        self._worker = None
        self.new_btn.setEnabled(True)
        task, queue = result
        if self._database is not None:
            source = {**task.source, "database": str(self._database.db_path)}
            task = dataclasses.replace(task, source=source)
        self.add_task(task, queue)

    def _on_build_error(self, message: str) -> None:
        self._worker = None
        self.new_btn.setEnabled(True)
        self.status_label.setText(f"Could not build the queue: {message}")

    def add_task(self, task: LabelTask, queue: list[QueueItem]) -> None:
        """Store a built task (unique name) and open it."""
        if not queue:
            self.status_label.setText("That queue is empty: nothing to label.")
            return
        names = {
            self.task_list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self.task_list.count())
        }
        base, n = task.name, 2
        while task.name in names:
            task = dataclasses.replace(task, name=f"{base} ({n})")
            n += 1
        self._store.create_task(task, queue)
        self.status_label.setText(f"Created “{task.name}” with {len(queue)} tracks.")
        self.refresh_tasks(select=task.name)

    def _on_delete_task(self) -> None:
        if self._task is None:
            return
        reply = QMessageBox.question(
            self, "Delete task", f"Delete “{self._task.name}” and its answers?"
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._store.delete_task(self._task.name)
        self._task = None
        self._queue = []
        self.question_label.setText("Pick or create a task")
        self._build_empty_card("")
        self.refresh_tasks()

    # -- labeling --------------------------------------------------------------

    def current_item(self) -> QueueItem | None:
        return self._queue[self._index] if 0 <= self._index < len(self._queue) else None

    def _song(self, file_path: str):
        return self._database.get_song(file_path) if self._database is not None else None

    def _build_empty_card(self, text: str) -> None:
        self.title_label.setText(text)
        for w in (self.details_label, self.tags_label, self.hint_label):
            w.setText("")
        self._set_card_enabled(False)
        self.back_btn.setEnabled(self._index > 0)

    def _show_current(self, autoplay: bool = True) -> None:
        if self._task is None:
            return
        self.progress_label.setText(f"{self._done} / {len(self._queue)} answered")
        item = self.current_item()
        self._track = None
        if item is None:
            self._build_empty_card("All done — thanks! Pick another task or create one.")
            self._stop()
            return
        self._set_card_enabled(True)
        song = self._song(item.file_path)
        if song is None:
            self.title_label.setText(Path(item.file_path.replace("\\", "/")).stem)
            self.details_label.setText(self._missing_database_text())
        else:
            from vdj_manager.player.engine import TrackInfo

            self._track = TrackInfo.from_song(song)
            self.title_label.setText(song.display_name)
            bits = [
                f"{song.actual_bpm:.0f} BPM" if song.actual_bpm else "",
                (song.tags.key or "") if song.tags else "",
                f"energy {song.energy}" if song.energy else "",
                ((song.tags.genre or "") if song.tags else ""),
            ]
            self.details_label.setText("  ·  ".join(b for b in bits if b))
        hide = bool(self._task.source.get("hide_tags"))
        user2 = (song.tags.user2 or "") if song is not None and song.tags else ""
        self.tags_label.setText("" if hide or not user2 else f"Tags: {user2}")
        self.hint_label.setText(item.hint)
        chosen = self._answers.get(item.file_path)
        for btn, opt in zip(self._option_buttons, self._task.options):
            btn.setChecked(opt.value == chosen)
        self._preview_step = 0
        if autoplay and self.autoplay_check.isChecked():
            self._play()

    def _missing_database_text(self) -> str:
        """Why the card has no track details, and what to do about it."""
        from vdj_manager.config import LOCAL_VDJ_DB, MYNVME_VDJ_DB

        assert self._task is not None
        built_from = str(self._task.source.get("database", ""))
        names = {str(LOCAL_VDJ_DB): "the Local database", str(MYNVME_VDJ_DB): "the MyNVMe database"}
        which = names.get(built_from) or built_from or "the database this task was built from"
        if self._database is None:
            return f"No database loaded: load {which} on the Database tab to hear this track."
        return f"Track not in the loaded database: load {which} on the Database tab."

    def answer(self, value: str) -> None:
        item = self.current_item()
        if self._task is None or item is None:
            return
        self._store.answer(self._task.name, item.file_path, value)
        self._done += item.file_path not in self._answers
        self._answers[item.file_path] = value
        self._index += 1
        self._show_current()
        self._update_list_progress()

    def go_back(self) -> None:
        if self._task is None or self._index <= 0:
            return
        self._index -= 1
        self._show_current()

    def _update_list_progress(self) -> None:
        item = self.task_list.currentItem()
        if self._task is not None and item is not None:
            item.setText(self._task_label(self._task.name, self._done, len(self._queue)))

    # -- playback (the engine resolves D:/ paths to the local drive) ----------

    def _play(self) -> None:
        """Play the shown track from the first preview point."""
        if self._bridge is None or self._track is None:
            return
        start = PREVIEW_POINTS[0] * self._track.duration_s
        self._bridge.play_track(dataclasses.replace(self._track, start_s=start))

    def _stop(self) -> None:
        if self._bridge is not None:
            self._bridge.stop()

    def toggle_play(self) -> None:
        """Play the shown track, or pause/resume it if it is already loaded."""
        if self._bridge is None or self._track is None:
            return
        current = self._bridge.engine.current_track
        if current is None or current.file_path != self._track.file_path:
            self._play()
        else:
            self._bridge.toggle_play_pause()

    def jump(self) -> None:
        """Cycle the playhead through 30% / 60% / 85% of the track."""
        if self._bridge is None or self._track is None:
            return
        self._preview_step = (self._preview_step + 1) % len(PREVIEW_POINTS)
        self._bridge.seek(PREVIEW_POINTS[self._preview_step] * self._track.duration_s)
