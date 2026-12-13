"""Tag editor for one track: database tags (Common, Extended) and the
tags embedded in the audio file (File Tags)."""

from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from vdj_manager.core.models import Song

_NOTES = (
    "C",
    "C#",
    "Db",
    "D",
    "D#",
    "Eb",
    "E",
    "F",
    "F#",
    "Gb",
    "G",
    "G#",
    "Ab",
    "A",
    "A#",
    "Bb",
    "B",
)
STANDARD_KEYS = [
    "",
    *(f"{note}{mode}" for note in _NOTES for mode in ("", "m")),
    *(f"{number}{letter}" for number in range(1, 13) for letter in "AB"),  # Camelot
]

COMMON_GENRES = [
    "",
    "House",
    "Deep House",
    "Tech House",
    "Progressive House",
    "Techno",
    "Minimal Techno",
    "Hard Techno",
    "Trance",
    "Progressive Trance",
    "Psytrance",
    "Drum & Bass",
    "Dubstep",
    "Bass Music",
    "EDM",
    "Electro",
    "Breakbeat",
    "Disco",
    "Nu-Disco",
    "Funk",
    "Hip-Hop",
    "R&B",
    "Pop",
    "Rock",
    "Ambient",
    "Downtempo",
    "Chillout",
    "Afro House",
    "Melodic House",
    "Organic House",
    "Garage",
    "UK Garage",
    "Jersey Club",
    "Latin",
    "Reggaeton",
    "Dancehall",
]

# (label, widget attribute, XML attribute, Tags field); the widget kind
# decides how the value is shown and compared.
_COMMON_FIELDS = (
    ("Title:", "tag_title_input", "Title", "title"),
    ("Artist:", "tag_artist_input", "Author", "author"),
    ("Album:", "tag_album_input", "Album", "album"),
    ("Genre:", "tag_genre_combo", "Genre", "genre"),
    ("Year:", "tag_year_spin", "Year", "year"),
    ("BPM:", "tag_bpm_spin", "Bpm", "bpm"),
    ("Key:", "tag_key_combo", "Key", "key"),
    ("Energy:", "tag_energy_spin", "Grouping", None),  # from Song.energy
    ("Rating:", "tag_rating_spin", "Rating", "rating"),
    ("Comment:", "tag_comment_input", "Comment", "comment"),
)
_EXTENDED_FIELDS = (
    ("Mood:", "tag_mood_input", "User2", "user2"),
    ("Composer:", "tag_composer_input", "Composer", "composer"),
    ("Remix:", "tag_remix_input", "Remix", "remix"),
    ("Label:", "tag_label_input", "Label", "label"),
    ("Track #:", "tag_track_number_spin", "TrackNumber", "track_number"),
    ("Color:", "tag_color_input", "Color", "color"),
    ("Flag:", "tag_flag_spin", "Flag", "flag"),
)
_PLACEHOLDERS = {
    "tag_title_input": "Track title",
    "tag_artist_input": "Artist name",
    "tag_album_input": "Album name",
    "tag_comment_input": "Comment",
    "tag_mood_input": "#happy #uplifting #summer",
    "tag_color_input": "VDJ color value",
}
_SPIN_MAX = {
    "tag_year_spin": 2100,
    "tag_energy_spin": 10,
    "tag_rating_spin": 5,
    "tag_track_number_spin": 999,
    "tag_flag_spin": 1,
}
_TOOLTIPS = {
    "tag_energy_spin": "Energy level (1-10, 0 = clear)",
    "tag_mood_input": "Mood/style hashtags (User2 field)",
}
_COMBO_ITEMS = {"tag_genre_combo": COMMON_GENRES, "tag_key_combo": STANDARD_KEYS}

# File Tags tab: (label, tag name); the line edit is ``file_tag_<name>``
_FILE_TAG_FIELDS = (
    ("Title:", "title"),
    ("Artist:", "artist"),
    ("Album:", "album"),
    ("Genre:", "genre"),
    ("Year:", "year"),
    ("Track #:", "track_number"),
    ("BPM:", "bpm"),
    ("Key:", "key"),
    ("Composer:", "composer"),
    ("Comment:", "comment"),
)


def _make_widget(name: str) -> QWidget:
    """The input for a field, by its attribute-name suffix."""
    if name.endswith("_combo"):
        combo = QComboBox()
        combo.setEditable(True)
        combo.addItems(_COMBO_ITEMS[name])
        return combo
    if name == "tag_bpm_spin":
        bpm = QDoubleSpinBox()
        bpm.setRange(0.0, 999.0)
        bpm.setDecimals(1)
        bpm.setSpecialValueText("None")
        return bpm
    if name.endswith("_spin"):
        spin = QSpinBox()
        spin.setRange(0, _SPIN_MAX[name])
        spin.setSpecialValueText("None")
        return spin
    edit = QLineEdit()
    edit.setPlaceholderText(_PLACEHOLDERS.get(name, ""))
    return edit


def _show(widget: QWidget, value: Any) -> None:
    if isinstance(widget, QLineEdit):
        widget.setText(value or "")
    elif isinstance(widget, QComboBox):
        index = widget.findText(value or "")
        if index >= 0:
            widget.setCurrentIndex(index)
        else:
            widget.setCurrentText(value or "")
    elif isinstance(widget, (QSpinBox, QDoubleSpinBox)):
        widget.setValue(value or 0)


def _update(widget: QWidget, old: Any) -> tuple[bool, str | None]:
    """(changed, new XML value) for a field; an emptied field clears the attribute."""
    if isinstance(widget, (QLineEdit, QComboBox)):
        text = (widget.text() if isinstance(widget, QLineEdit) else widget.currentText()).strip()
        if text:
            return text != (old or ""), text
        return bool(old), None
    assert isinstance(widget, (QSpinBox, QDoubleSpinBox))
    value = widget.value()
    if value > 0:
        return not old or abs(value - old) > 0.05, str(value)
    return bool(old), None


class TagEditor(QGroupBox):
    """Edits the selected track's tags.

    Signals:
        tags_edited: (file path, {XML attribute: value or None}, what to
            report once written) for the owner to apply to the database; it
            answers with ``set_stored`` or ``show_track``.
        message: (text, status word) for the owner's status line.
    """

    tags_edited = Signal(str, dict, str)
    message = Signal(str, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Edit Tags", parent)
        self._track: Song | None = None
        # Path whose embedded tags the File Tags fields currently show
        self._file_tags_path: str | None = None
        # Read file tags only for the track the selection settles on
        self._file_tag_timer = QTimer(self)
        self._file_tag_timer.setSingleShot(True)
        self._file_tag_timer.setInterval(150)
        self._file_tag_timer.timeout.connect(lambda: self._on_file_tag_read(quiet=True))
        self._setup_ui()

    @property
    def track(self) -> Song | None:
        return self._track

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        self.tag_track_label = QLabel("No track selected")
        layout.addWidget(self.tag_track_label)

        self.tag_tabs = QTabWidget()
        for title, fields in (("Common", _COMMON_FIELDS), ("Extended", _EXTENDED_FIELDS)):
            page = QWidget()
            form = QFormLayout(page)
            for label, name, _xml, _field in fields:
                widget = _make_widget(name)
                widget.setToolTip(_TOOLTIPS.get(name, ""))
                setattr(self, name, widget)
                form.addRow(label, widget)
            self.tag_tabs.addTab(page, title)

        file_page = QWidget()
        file_form = QFormLayout(file_page)
        for label, name in _FILE_TAG_FIELDS:
            edit = QLineEdit()
            setattr(self, f"file_tag_{name}", edit)
            file_form.addRow(label, edit)
        file_buttons = QHBoxLayout()
        self.file_tag_read_btn = self._button(
            file_buttons, "Read from File", self._on_file_tag_read
        )
        self.file_tag_save_btn = self._button(file_buttons, "Save to File", self._on_file_tag_save)
        self.file_tag_sync_vdj_btn = self._button(
            file_buttons, "VDJ → File", self._on_sync_vdj_to_file, "Write VDJ database tags to file"
        )
        self.file_tag_import_btn = self._button(
            file_buttons,
            "File → VDJ",
            self._on_sync_file_to_vdj,
            "Import file tags into VDJ database",
        )
        file_buttons.addStretch()
        file_form.addRow(file_buttons)
        self._file_tags_tab_index = self.tag_tabs.addTab(file_page, "File Tags")
        self.tag_tabs.currentChanged.connect(self._on_tag_tab_changed)
        layout.addWidget(self.tag_tabs)

        buttons = QHBoxLayout()
        self.tag_save_btn = self._button(
            buttons, "Save Tags", self._on_tag_save_clicked, "Save tag changes to VDJ database"
        )
        self.tag_revert_btn = self._button(
            buttons, "Revert", self._on_tag_revert_clicked, "Revert to saved values"
        )
        self.tag_save_btn.setEnabled(False)
        self.tag_revert_btn.setEnabled(False)
        buttons.addStretch()
        layout.addLayout(buttons)

    @staticmethod
    def _button(layout: QHBoxLayout, text: str, slot: Any, tooltip: str = "") -> QPushButton:
        button = QPushButton(text)
        button.setToolTip(tooltip)
        button.clicked.connect(slot)
        layout.addWidget(button)
        return button

    # ------------------------------------------------------------------
    # Database tags
    # ------------------------------------------------------------------

    def _stored(self, field: str | None) -> Any:
        """The track's current value for a field (``None`` field = energy)."""
        assert self._track is not None
        if field is None:
            return self._track.energy
        return getattr(self._track.tags, field, None)

    def set_stored(self, track: Song) -> None:
        """The current track as the database now has it; fields are left as typed."""
        self._track = track

    def show_track(self, track: Song) -> None:
        """Show a track's tags in the fields."""
        self.setVisible(True)
        self._track = track
        self.tag_track_label.setText(track.display_name)
        self.tag_save_btn.setEnabled(True)
        self.tag_revert_btn.setEnabled(True)

        for _label, name, _xml, field in (*_COMMON_FIELDS, *_EXTENDED_FIELDS):
            _show(getattr(self, name), self._stored(field))

        # File tags need a local file (errors are reported on click)
        is_local = not track.is_windows_path
        for button in (
            self.file_tag_read_btn,
            self.file_tag_save_btn,
            self.file_tag_sync_vdj_btn,
            self.file_tag_import_btn,
        ):
            button.setEnabled(is_local)

        # The File Tags fields belong to one file: never leave another track's
        # values on screen (Save to File would write them into this track).
        if self._file_tags_path != track.file_path:
            self._show_file_tags({}, None)
            if is_local and self.tag_tabs.currentIndex() == self._file_tags_tab_index:
                self._file_tag_timer.start()

    def _on_tag_revert_clicked(self) -> None:
        if self._track is not None:
            self.show_track(self._track)

    def _on_tag_save_clicked(self) -> None:
        """Write the changed Common and Extended fields to the database."""
        if self._track is None:
            return
        updates: dict[str, str | None] = {}
        for _label, name, xml, field in (*_COMMON_FIELDS, *_EXTENDED_FIELDS):
            changed, value = _update(getattr(self, name), self._stored(field))
            if changed:
                updates[xml] = value
        if updates:
            self._edited(updates, f"Tags saved for {self._track.display_name}")

    def _edited(self, updates: dict[str, str | None], text: str) -> None:
        assert self._track is not None
        self.tags_edited.emit(self._track.file_path, updates, text)

    # ------------------------------------------------------------------
    # File tags
    # ------------------------------------------------------------------

    def _on_tag_tab_changed(self, index: int) -> None:
        if index == self._file_tags_tab_index and self._track is not None:
            self._on_file_tag_read()

    def _show_file_tags(self, file_tags: dict, path: str | None) -> None:
        """Fill the File Tags fields and remember which file they came from."""
        for _label, name in _FILE_TAG_FIELDS:
            getattr(self, f"file_tag_{name}").setText(file_tags.get(name) or "")
        self._file_tags_path = path

    def _local_file(self, quiet: bool = True) -> str | None:
        """The current track's file path if its tags can be read or written."""
        track = self._track
        if track is None:
            return None
        if track.is_windows_path:
            if not quiet:
                QMessageBox.information(
                    self, "Not Available", "Cannot read file tags for Windows-path tracks."
                )
            return None
        if not Path(track.file_path).exists():
            if not quiet:
                QMessageBox.warning(self, "File Not Found", f"File not found:\n{track.file_path}")
            return None
        return track.file_path

    def _confirm(self, title: str, text: str) -> bool:
        reply = QMessageBox.question(
            self, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        return reply == QMessageBox.StandardButton.Yes

    def _on_file_tag_read(self, _checked: bool = False, quiet: bool = False) -> None:
        """Read embedded tags from the audio file.

        ``quiet`` skips the dialogs (used when a selection change re-reads).
        """
        file_path = self._local_file(quiet)
        if file_path is None:
            return
        try:
            from vdj_manager.files.id3_editor import FileTagEditor

            file_tags = FileTagEditor().read_tags(file_path)
        except Exception as e:
            if not quiet:
                QMessageBox.warning(self, "Read Error", f"Failed to read file tags:\n{e}")
            return
        self._show_file_tags(file_tags, file_path)

    def _write_file_tags(self, file_path: str, file_tags: dict, done: str, failed: str) -> bool:
        """Write tags into the file and report; False if nothing was written."""
        try:
            from vdj_manager.files.id3_editor import FileTagEditor

            ok = FileTagEditor().write_tags(file_path, file_tags)
        except Exception as e:
            QMessageBox.warning(self, "Write Error", f"Failed to write file tags:\n{e}")
            return False
        self.message.emit(done if ok else failed, "success" if ok else "error")
        return bool(ok)

    def _on_file_tag_save(self) -> None:
        """Write the File Tags fields to the audio file."""
        file_path = self._local_file(quiet=False)
        if file_path is None:
            return
        if self._file_tags_path != file_path:
            # Fields were never read from this file: writing them would replace
            # its tags with blanks or with another track's values.
            self.message.emit("Read the file's tags before saving", "error")
            return
        file_tags = {
            name: getattr(self, f"file_tag_{name}").text().strip() or None
            for _label, name in _FILE_TAG_FIELDS
        }
        assert self._track is not None
        self._write_file_tags(
            file_path,
            file_tags,
            f"File tags saved for {self._track.display_name}",
            "File tags save failed",
        )

    def _on_sync_vdj_to_file(self) -> None:
        """Overwrite the file's tags with the database values."""
        file_path = self._local_file(quiet=False)
        if file_path is None or not self._confirm(
            "Confirm Sync", "Overwrite file tags with VDJ database values?"
        ):
            return
        from vdj_manager.files.id3_editor import vdj_tags_to_file_tags

        assert self._track is not None
        if self._write_file_tags(
            file_path,
            vdj_tags_to_file_tags(self._track),
            f"VDJ tags synced to file for {self._track.display_name}",
            "Sync failed",
        ):
            self._on_file_tag_read()

    def _on_sync_file_to_vdj(self) -> None:
        """Overwrite the database tags with the file's values."""
        file_path = self._local_file(quiet=False)
        if file_path is None or not self._confirm(
            "Confirm Import", "Overwrite VDJ database tags with values from the audio file?"
        ):
            return
        try:
            from vdj_manager.files.id3_editor import FileTagEditor, file_tags_to_vdj_kwargs

            vdj_kwargs = file_tags_to_vdj_kwargs(FileTagEditor().read_tags(file_path))
        except Exception as e:
            QMessageBox.warning(self, "Import Error", f"Failed to import:\n{e}")
            return
        if vdj_kwargs:
            assert self._track is not None
            self._edited(vdj_kwargs, f"File tags imported to VDJ for {self._track.display_name}")
