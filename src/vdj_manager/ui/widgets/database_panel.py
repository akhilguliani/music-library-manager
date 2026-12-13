"""Database status panel with track list and statistics."""

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import (
    QModelIndex,
    QPoint,
    QSettings,
    QSortFilterProxyModel,
    Qt,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from vdj_manager.config import LOCAL_VDJ_DB, MYNVME_VDJ_DB
from vdj_manager.core.database import VDJDatabase
from vdj_manager.core.models import DatabaseStats, Song
from vdj_manager.ui.delegates.album_art_delegate import AlbumArtCache, AlbumArtDelegate
from vdj_manager.ui.delegates.tag_edit_delegates import (
    BPMEditDelegate,
    EnergyEditDelegate,
    KeyEditDelegate,
    TextEditDelegate,
)
from vdj_manager.ui.models.multi_column_filter import MultiColumnFilterProxyModel
from vdj_manager.ui.models.track_model import TrackTableModel
from vdj_manager.ui.saving import ready_to_write, save_database
from vdj_manager.ui.theme import ThemeManager
from vdj_manager.ui.widgets.column_browser import ColumnBrowser
from vdj_manager.ui.widgets.column_filter_row import ColumnFilterRow
from vdj_manager.ui.widgets.empty_state import EmptyStateWidget
from vdj_manager.ui.widgets.tag_editor import TagEditor
from vdj_manager.ui.workers.database_worker import (
    BackupWorker,
    CleanWorker,
    DatabaseLoadResult,
    DatabaseLoadWorker,
    ValidateWorker,
)


class DatabasePanel(QWidget):
    """Panel for viewing database status and browsing tracks.

    This panel provides:
    - Database selection (Local, MyNVMe, or custom)
    - Database statistics display
    - Track table with virtual scrolling
    - Search/filter functionality

    Signals:
        database_loaded: Emitted when a database is loaded (VDJDatabase)
        track_selected: Emitted when a track is selected (Song)
        track_double_clicked: Emitted when a track is double-clicked (Song)
    """

    database_loaded = Signal(object)  # VDJDatabase
    track_selected = Signal(object)  # Song
    track_double_clicked = Signal(object)  # Song
    play_next_requested = Signal(object)  # list[Song]
    add_to_queue_requested = Signal(object)  # list[Song]
    save_requested = Signal()  # Request debounced save via MainWindow

    _SEARCH_DEBOUNCE_MS = 200
    _MAX_LOG_ENTRIES = 20

    def __init__(self, parent: QWidget | None = None) -> None:
        """Initialize the database panel.

        Args:
            parent: Optional parent widget.
        """
        super().__init__(parent)

        self._database: VDJDatabase | None = None
        self._tracks: list[Song] = []
        self._load_worker: DatabaseLoadWorker | None = None
        self._backup_worker: BackupWorker | None = None
        self._validate_worker: ValidateWorker | None = None
        self._clean_worker: CleanWorker | None = None

        self._setup_ui()

    @property
    def database(self) -> VDJDatabase | None:
        """Get the currently loaded database."""
        return self._database

    @property
    def tracks(self) -> list[Song]:
        """Get the currently loaded tracks."""
        return self._tracks

    def _setup_ui(self) -> None:
        """Set up the panel UI."""
        layout = QVBoxLayout(self)

        # Database selection + actions (merged header)
        selection_group = self._create_selection_group()
        layout.addWidget(selection_group)

        # Stacked widget: empty state (page 0) vs main content (page 1)
        self._stacked = QStackedWidget()

        # Page 0: Empty state
        self._empty_state = EmptyStateWidget(
            title="No database loaded",
            description="Select a database source above and click Load to get started.",
        )
        self._stacked.addWidget(self._empty_state)

        # Page 1: Main content
        content_widget = QWidget()
        content_layout = QVBoxLayout(content_widget)
        content_layout.setContentsMargins(0, 0, 0, 0)

        # Compact stats summary
        self.stats_summary_label = QLabel("No database loaded")
        self.stats_summary_label.setProperty("class", "info")
        content_layout.addWidget(self.stats_summary_label)

        # Create splitter for track table, tag editor, and log
        splitter = QSplitter(Qt.Orientation.Vertical)

        # Horizontal splitter: column browser (left) + track table (right)
        self._browser_splitter = QSplitter(Qt.Orientation.Horizontal)

        self._column_browser = ColumnBrowser()
        self._column_browser.setVisible(False)
        self._column_browser.filter_changed.connect(self._on_browser_filter_changed)
        self._browser_splitter.addWidget(self._column_browser)

        # Track table group
        tracks_group = self._create_tracks_group()
        self._browser_splitter.addWidget(tracks_group)

        # Give most space to track table
        self._browser_splitter.setStretchFactor(0, 1)
        self._browser_splitter.setStretchFactor(1, 3)

        splitter.addWidget(self._browser_splitter)

        # Tag editing group (hidden until a track is selected)
        self.tag_editor = TagEditor()
        self.tag_editor.setVisible(False)
        self.tag_editor.tags_edited.connect(self._on_tags_edited)
        self.tag_editor.message.connect(self._on_editor_message)
        splitter.addWidget(self.tag_editor)

        # Operation log
        log_group = QGroupBox("Operation Log")
        log_layout = QVBoxLayout(log_group)
        self.operation_log = QListWidget()
        self.operation_log.setMaximumHeight(150)
        log_layout.addWidget(self.operation_log)
        splitter.addWidget(log_group)

        # Set stretch factors (give most space to tracks)
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 1)

        content_layout.addWidget(splitter)
        self._stacked.addWidget(content_widget)

        # Start on empty state
        self._stacked.setCurrentIndex(0)
        layout.addWidget(self._stacked)

    def _create_selection_group(self) -> QGroupBox:
        """Create the database selection and actions group box."""
        group = QGroupBox("Database")
        layout = QHBoxLayout(group)

        # Database dropdown
        layout.addWidget(QLabel("Source:"))
        self.db_combo = QComboBox()
        self.db_combo.addItem("Local", LOCAL_VDJ_DB)
        self.db_combo.addItem("MyNVMe", MYNVME_VDJ_DB)
        self.db_combo.addItem("Custom...", None)
        self._restore_last_source()
        self.db_combo.currentIndexChanged.connect(self._on_db_selection_changed)
        layout.addWidget(self.db_combo)

        # Load button
        self.load_btn = QPushButton("Load")
        self.load_btn.clicked.connect(self._on_load_clicked)
        layout.addWidget(self.load_btn)

        layout.addSpacing(16)

        # Action buttons
        self.backup_btn = QPushButton("Backup")
        self.backup_btn.setEnabled(False)
        self.backup_btn.setToolTip("Create a timestamped backup of the database")
        self.backup_btn.clicked.connect(self._on_backup_clicked)
        layout.addWidget(self.backup_btn)

        self.validate_btn = QPushButton("Validate")
        self.validate_btn.setEnabled(False)
        self.validate_btn.setToolTip("Check file existence and validate entries")
        self.validate_btn.clicked.connect(self._on_validate_clicked)
        layout.addWidget(self.validate_btn)

        self.clean_btn = QPushButton("Clean")
        self.clean_btn.setEnabled(False)
        self.clean_btn.setToolTip("Remove invalid entries from database")
        self.clean_btn.clicked.connect(self._on_clean_clicked)
        layout.addWidget(self.clean_btn)

        layout.addStretch()

        # Status label (right-aligned)
        self.status_label = QLabel("Not loaded")
        self.status_label.setStyleSheet(f"color: {ThemeManager().theme.text_tertiary};")
        layout.addWidget(self.status_label)

        return group

    def _create_tracks_group(self) -> QGroupBox:
        """Create the track table group box."""
        group = QGroupBox("Tracks")
        layout = QVBoxLayout(group)

        # Search bar
        search_layout = QHBoxLayout()
        search_layout.addWidget(QLabel("Search:"))
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filter tracks...")
        # Debounce search to avoid per-keystroke proxy invalidation
        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(self._SEARCH_DEBOUNCE_MS)
        self._search_debounce.timeout.connect(self._on_search_changed)
        self.search_input.textChanged.connect(lambda _: self._search_debounce.start())
        search_layout.addWidget(self.search_input)

        self.result_count_label = QLabel("")
        search_layout.addWidget(self.result_count_label)

        layout.addLayout(search_layout)

        # Track table with chained proxy models:
        # TrackTableModel → QSortFilterProxyModel (global) → MultiColumnFilterProxyModel
        self.track_model = TrackTableModel()
        self.proxy_model = QSortFilterProxyModel()
        self.proxy_model.setSourceModel(self.track_model)
        self.proxy_model.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.proxy_model.setFilterKeyColumn(-1)  # Search all columns

        self._column_filter_model = MultiColumnFilterProxyModel()
        self._column_filter_model.setSourceModel(self.proxy_model)

        self.track_table = QTableView()
        # Tab leaves the table (arrow keys move inside it); Qt tables trap Tab by default
        self.track_table.setTabKeyNavigation(False)
        self.track_table.setModel(self._column_filter_model)
        self.track_table.setAlternatingRowColors(True)
        self.track_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.track_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.track_table.setSortingEnabled(True)
        self.track_table.verticalHeader().setVisible(False)
        self.track_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.track_table.customContextMenuRequested.connect(self._on_track_context_menu)
        self.track_table.setDragEnabled(True)

        # Album art delegate + cache
        self._art_cache = AlbumArtCache(parent=self)
        self._art_delegate = AlbumArtDelegate(self._art_cache, parent=self.track_table)
        self.track_table.setItemDelegateForColumn(0, self._art_delegate)
        self._art_cache.art_ready.connect(self.track_model.notify_art_changed)

        # Inline tag editing delegates
        self.track_table.setItemDelegateForColumn(1, TextEditDelegate(self.track_table))
        self.track_table.setItemDelegateForColumn(2, TextEditDelegate(self.track_table))
        self.track_table.setItemDelegateForColumn(3, BPMEditDelegate(self.track_table))
        self.track_table.setItemDelegateForColumn(4, KeyEditDelegate(self.track_table))
        self.track_table.setItemDelegateForColumn(5, EnergyEditDelegate(self.track_table))
        self.track_table.setItemDelegateForColumn(7, TextEditDelegate(self.track_table))
        self.track_table.setItemDelegateForColumn(8, TextEditDelegate(self.track_table))

        # Edit triggers: F2 or single-click on selected cell (preserves double-click-to-play)
        self.track_table.setEditTriggers(
            QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.SelectedClicked
        )

        # Connect tag edit signal
        self.track_model.tag_edit_requested.connect(self._on_tag_edit_requested)

        # Row height for album art thumbnails
        self.track_table.verticalHeader().setDefaultSectionSize(44)

        # Set column resize modes
        header = self.track_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)  # Art
        header.resizeSection(0, 44)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)  # Title
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)  # Artist
        header.setDefaultSectionSize(100)

        # Per-column filter row (hidden by default, toggle with Ctrl+F)
        self._filter_row = ColumnFilterRow(
            header=header,
            column_count=self.track_model.columnCount(),
            skip_columns={0},  # Skip art column
            parent=group,
        )
        self._filter_row.setVisible(False)
        self._filter_row.filter_changed.connect(self._on_column_filter_changed)
        layout.addWidget(self._filter_row)

        # Connect selection — store reference so it stays valid if model swaps
        self._selection_model = self.track_table.selectionModel()
        self._selection_model.currentRowChanged.connect(self._on_track_selected)
        self.track_table.doubleClicked.connect(self._on_track_double_clicked)

        layout.addWidget(self.track_table)

        return group

    def _on_db_selection_changed(self, index: int) -> None:
        """Handle database selection change."""
        if self.db_combo.currentData() is None:
            # Custom selection - show file dialog
            file_path, _ = QFileDialog.getOpenFileName(
                self,
                "Select VDJ Database",
                str(Path.home()),
                "XML Files (*.xml);;All Files (*)",
            )

            if file_path:
                # Add custom path to combo
                path = Path(file_path)
                self.db_combo.insertItem(
                    self.db_combo.count() - 1,
                    path.name,
                    path,
                )
                self.db_combo.setCurrentIndex(self.db_combo.count() - 2)
            else:
                # Cancelled - revert to first item
                self.db_combo.setCurrentIndex(0)

    _LAST_SOURCE_KEY = "database/last_source"

    def _restore_last_source(self) -> None:
        """Select the database loaded last time (Local or MyNVMe)."""
        last = QSettings().value(self._LAST_SOURCE_KEY, "")
        for i in range(self.db_combo.count()):
            data = self.db_combo.itemData(i)
            if data is not None and str(data) == last:
                self.db_combo.setCurrentIndex(i)
                return

    def _remember_source(self, path) -> None:
        if str(path) in (str(LOCAL_VDJ_DB), str(MYNVME_VDJ_DB)):
            QSettings().setValue(self._LAST_SOURCE_KEY, str(path))

    def _on_load_clicked(self) -> None:
        """Handle load button click."""
        db_path = self.db_combo.currentData()
        if db_path is None:
            return

        self.load_database(db_path)

    def load_database(self, path: Path) -> None:
        """Load a database from the given path.

        Args:
            path: Path to database.xml file.
        """
        if self._load_worker is not None and self._load_worker.isRunning():
            QMessageBox.warning(
                self,
                "Load in Progress",
                "A database is already being loaded. Please wait.",
            )
            return

        # Loading replaces the in-memory database: save its edits first.
        if self._database is not None and self._database.dirty:
            if not save_database(self, self._database):
                return

        # Update UI
        self.load_btn.setEnabled(False)
        self.status_label.setText("Loading...")
        self._set_status_color("loading")

        # Start worker
        self._load_worker = DatabaseLoadWorker(path)
        self._load_worker.progress.connect(self._on_load_progress)
        self._load_worker.finished_work.connect(self._on_load_finished)
        self._load_worker.error.connect(self._on_load_error)
        self._load_worker.start()

    @Slot(str)
    def _on_load_progress(self, message: str) -> None:
        """Handle loading progress update."""
        self.status_label.setText(message)

    @Slot(object)
    def _on_load_finished(self, result: DatabaseLoadResult) -> None:
        """Handle loading completion."""
        self.load_btn.setEnabled(True)

        if result.success:
            self._database = result.database
            self._tracks = result.tracks

            # Clear stale album art cache from previous database
            self._art_cache.clear()

            # Switch from empty state to main content
            self._stacked.setCurrentIndex(1)

            # Update stats
            self._update_stats(result.stats)

            # Update track table
            self.track_model.set_tracks(result.tracks)
            self._update_result_count()

            # Update column browser if visible
            if self._column_browser.isVisible():
                self._column_browser.set_tracks(result.tracks)

            self.status_label.setText(f"Loaded {len(result.tracks)} tracks")
            self._set_status_color("success")
            self._log_operation(f"Loaded database with {len(result.tracks)} tracks")

            # Enable action buttons
            self.backup_btn.setEnabled(True)
            self.validate_btn.setEnabled(True)
            self.clean_btn.setEnabled(True)

            if self._database is not None:
                self._remember_source(self._database.db_path)
            # Emit signal
            self.database_loaded.emit(self._database)
        else:
            self.status_label.setText(f"Error: {result.error}")
            self._set_status_color("error")

    @Slot(str)
    def _on_load_error(self, error: str) -> None:
        """Handle loading error."""
        self.load_btn.setEnabled(True)
        self.status_label.setText(f"Error: {error}")
        self._set_status_color("error")

    def _update_stats(self, stats: DatabaseStats | None) -> None:
        """Update the statistics display.

        Args:
            stats: Database statistics.
        """
        if stats is None:
            self.stats_summary_label.setText("No database loaded")
            t = ThemeManager().theme
            self.stats_summary_label.setStyleSheet(
                f"color: {t.text_tertiary}; font-size: 11px; padding: 2px 4px;"
            )
            return

        parts = [
            f"{stats.total_songs:,} tracks",
            f"{stats.audio_files:,} audio",
            f"{stats.with_energy:,} energy",
            f"{stats.with_cue_points:,} cues",
        ]
        if stats.windows_paths > 0:
            parts.append(f"{stats.windows_paths:,} Windows")
        if stats.netsearch > 0:
            parts.append(f"{stats.netsearch:,} streaming")

        self.stats_summary_label.setText("  |  ".join(parts))
        t = ThemeManager().theme
        self.stats_summary_label.setStyleSheet(
            f"color: {t.text_muted}; font-size: 11px; padding: 2px 4px;"
        )

    @Slot()
    def _on_search_changed(self) -> None:
        """Handle debounced search input change."""
        self.proxy_model.setFilterFixedString(self.search_input.text())
        self._update_result_count()

    # Map model field names to VDJ XML attribute names
    _FIELD_TO_XML = {
        "title": "Title",
        "artist": "Author",
        "bpm": "Bpm",
        "key": "Key",
        "energy": "Grouping",
        "genre": "Genre",
        "mood": "User2",
    }

    def _refresh_single_track(self, file_path: str) -> None:
        """Re-read a single track from the database and update the model in-place.

        Avoids full model reset by emitting dataChanged for just one row.
        """
        if self._database is None:
            return
        updated_song = self._database.get_song(file_path)
        if updated_song is not None:
            i = self.track_model.find_track_row(file_path)
            if i >= 0:
                self._tracks[i] = updated_song
                self.track_model.update_track(i, updated_song)
                # The editor compares against the stored values: keep them
                # current, without touching what is being typed there
                editing = self.tag_editor.track
                if editing is not None and editing.file_path == file_path:
                    self.tag_editor.set_stored(updated_song)

    def _on_tags_edited(self, file_path: str, updates: dict, done: str) -> None:
        """Apply the tag editor's changes to the database."""
        if self._database is None:
            return
        self._database.update_song_tags(file_path, **updates)
        self._refresh_single_track(file_path)
        self.save_requested.emit()
        self._on_editor_message(done, "success")
        editing = self.tag_editor.track
        if editing is not None and editing.file_path == file_path:
            self.tag_editor.show_track(editing)

    def _on_editor_message(self, text: str, status: str) -> None:
        self.status_label.setText(text)
        self._set_status_color(status)
        if status == "success":
            self._log_operation(text)

    def _on_tag_edit_requested(self, file_path: str, field: str, value: str) -> None:
        """Handle inline tag edit from the track table."""
        if self._database is None:
            return

        xml_attr = self._FIELD_TO_XML.get(field)
        if xml_attr is None:
            return

        self._database.update_song_tags(file_path, **{xml_attr: value or None})
        self._refresh_single_track(file_path)

        # Request debounced save via MainWindow (avoids binding to stale database)
        self.save_requested.emit()

        self._log_operation(f"Updated {field} for {file_path.rsplit('/', 1)[-1]}")

    def _on_column_filter_changed(self, column: int, text: str) -> None:
        """Handle per-column filter change."""
        self._column_filter_model.set_column_filter(column, text)
        self._update_result_count()

    def toggle_filter_row(self) -> None:
        """Toggle visibility of the per-column filter row."""
        visible = not self._filter_row.isVisible()
        self._filter_row.setVisible(visible)
        if visible:
            self._filter_row.set_focus_column(1)  # Focus Title column
        else:
            self._filter_row.clear_all()
            self._column_filter_model.clear_all_filters()
            self._update_result_count()

    def toggle_column_browser(self) -> None:
        """Toggle visibility of the column browser panel."""
        visible = not self._column_browser.isVisible()
        self._column_browser.setVisible(visible)
        if visible and self._tracks:
            self._column_browser.set_tracks(self._tracks)

    def _on_browser_filter_changed(self, matching_paths: set | None) -> None:
        """Handle column browser filter change.

        Args:
            matching_paths: Set of file paths to include, or None for "show all".
        """
        self._column_filter_model.set_inclusion_filter(matching_paths)
        self._update_result_count()

    def _map_to_source(self, view_index: QModelIndex) -> QModelIndex:
        """Map a view index through both proxy models to the source model.

        Args:
            view_index: Index from the track_table's model (column_filter_model).

        Returns:
            Source model index (TrackTableModel).
        """
        mid_index = self._column_filter_model.mapToSource(view_index)
        return self.proxy_model.mapToSource(mid_index)

    def _update_result_count(self) -> None:
        """Update the result count label."""
        filtered = self._column_filter_model.rowCount()
        total = self.track_model.rowCount()

        if filtered == total:
            self.result_count_label.setText(f"{total} tracks")
        else:
            self.result_count_label.setText(f"{filtered} / {total} tracks")

    @Slot(QModelIndex, QModelIndex)
    def _on_track_selected(self, current: QModelIndex, _previous: QModelIndex) -> None:
        """Show the track the cursor moved to.

        ``currentRowChanged`` fires before the selection is updated, so the
        row comes from ``current``; ``selectedRows()`` is still the old one.
        """
        if not current.isValid():
            return

        source_index = self._map_to_source(current)
        track = self.track_model.get_track(source_index.row())
        if track:
            self.tag_editor.show_track(track)
            self.track_selected.emit(track)

    @Slot(QModelIndex)
    def _on_track_double_clicked(self, index: QModelIndex) -> None:
        """Handle track double-click for playback."""
        source_index = self._map_to_source(index)
        track = self.track_model.get_track(source_index.row())
        if track:
            self.track_double_clicked.emit(track)

    def get_selected_track(self) -> Song | None:
        """Get the currently selected track.

        Returns:
            Selected Song or None.
        """
        indexes = self.track_table.selectionModel().selectedRows()
        if not indexes:
            return None

        source_index = self._map_to_source(indexes[0])
        return self.track_model.get_track(source_index.row())

    def get_selected_tracks(self) -> list[Song]:
        """Get all currently selected tracks in visual (top-to-bottom) order.

        Returns:
            List of selected Song objects sorted by visual row position.
        """
        rows = sorted(self.track_table.selectionModel().selectedRows(), key=lambda idx: idx.row())
        tracks = []
        for proxy_index in rows:
            source_index = self._map_to_source(proxy_index)
            track = self.track_model.get_track(source_index.row())
            if track:
                tracks.append(track)
        return tracks

    @Slot()
    def _on_track_context_menu(self, position: QPoint) -> None:
        """Show context menu for track table."""
        selected = self.get_selected_tracks()
        if not selected:
            return

        menu = QMenu(self)
        count = len(selected)

        if count == 1:
            play_now_action = menu.addAction("Play Now")
        else:
            play_now_action = None

        play_next_action = menu.addAction(f"Play Next ({count} track{'s' if count > 1 else ''})")
        add_queue_action = menu.addAction(f"Add to Queue ({count} track{'s' if count > 1 else ''})")

        action = menu.exec(self.track_table.viewport().mapToGlobal(position))
        if action is None:
            return

        if action == play_now_action:
            self.track_double_clicked.emit(selected[0])
        elif action == play_next_action:
            self.play_next_requested.emit(selected)
        elif action == add_queue_action:
            self.add_to_queue_requested.emit(selected)

    def refresh_tracks(self, tracks: list | None = None) -> None:
        """Refresh the track table with updated data.

        Args:
            tracks: New track list.  If None, re-reads from the loaded database.
        """
        if tracks is not None:
            self._tracks = tracks
        elif self._database is not None:
            self._tracks = list(self._database.iter_songs())
        self.track_model.set_tracks(self._tracks)
        if self._column_browser.isVisible():
            self._column_browser.set_tracks(self._tracks)
        self._update_result_count()

    def _set_status_color(self, status: str) -> None:
        """Update the status label color based on status keyword."""
        self.status_label.setStyleSheet(f"color: {ThemeManager().status_color(status)}")

    def _log_operation(self, message: str) -> None:
        """Add a timestamped entry to the operation log.

        Args:
            message: Operation description.
        """
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.operation_log.insertItem(0, f"[{timestamp}] {message}")
        while self.operation_log.count() > self._MAX_LOG_ENTRIES:
            self.operation_log.takeItem(self.operation_log.count() - 1)

    def _on_backup_clicked(self) -> None:
        """Handle backup button click."""
        if self._database is None:
            return
        if self._backup_worker is not None and self._backup_worker.isRunning():
            QMessageBox.warning(self, "Backup In Progress", "A backup is already running.")
            return

        db_path = self._database.db_path
        self.backup_btn.setEnabled(False)
        self.status_label.setText("Creating backup...")
        self._set_status_color("loading")

        self._backup_worker = BackupWorker(db_path)
        self._backup_worker.finished_work.connect(self._on_backup_finished)
        self._backup_worker.error.connect(self._on_backup_error)
        self._backup_worker.start()

    @Slot(object)
    def _on_backup_finished(self, backup_path: str) -> None:
        """Handle backup completion."""
        self.backup_btn.setEnabled(True)
        self.status_label.setText(f"Backup created: {Path(backup_path).name}")
        self._set_status_color("success")
        self._log_operation(f"Backup created: {Path(backup_path).name}")

    @Slot(str)
    def _on_backup_error(self, error: str) -> None:
        """Handle backup error."""
        self.backup_btn.setEnabled(True)
        self.status_label.setText(f"Backup failed: {error}")
        self._set_status_color("error")

    def _on_validate_clicked(self) -> None:
        """Handle validate button click."""
        if not self._tracks:
            return
        if self._validate_worker is not None and self._validate_worker.isRunning():
            QMessageBox.warning(self, "Validation In Progress", "Validation is already running.")
            return

        self.validate_btn.setEnabled(False)
        self.status_label.setText("Validating...")
        self._set_status_color("loading")

        self._validate_worker = ValidateWorker(self._tracks)
        self._validate_worker.finished_work.connect(self._on_validate_finished)
        self._validate_worker.error.connect(self._on_validate_error)
        self._validate_worker.start()

    @Slot(object)
    def _on_validate_finished(self, report: dict) -> None:
        """Handle validation completion."""
        self.validate_btn.setEnabled(True)

        total = report.get("total", 0)
        valid = report.get("audio_valid", 0)
        missing = report.get("audio_missing", 0)
        non_audio = report.get("non_audio", 0)
        windows = report.get("windows_paths", 0)

        summary = (
            f"Validation: {valid} valid, {missing} missing, "
            f"{non_audio} non-audio, {windows} Windows paths"
        )
        self.status_label.setText(summary)
        self._set_status_color("success" if missing == 0 else "warning")

        # Store for potential clean operation
        self._last_validation = report

        # Show dialog with details
        detail_lines = [f"Total entries: {total}"]
        detail_lines.append(f"Valid audio files: {valid}")
        if missing > 0:
            detail_lines.append(f"Missing files: {missing}")
        if non_audio > 0:
            detail_lines.append(f"Non-audio entries: {non_audio}")
        if windows > 0:
            detail_lines.append(f"Windows paths: {windows}")
        netsearch = report.get("netsearch", 0)
        if netsearch > 0:
            detail_lines.append(f"Streaming entries: {netsearch}")
        offline = report.get("audio_offline", 0)
        if offline > 0:
            drives = ", ".join(report.get("offline_volumes", []))
            detail_lines.append(f"Drive not connected ({drives}): {offline}")

        QMessageBox.information(self, "Validation Results", "\n".join(detail_lines))
        self._log_operation(summary)

    @Slot(str)
    def _on_validate_error(self, error: str) -> None:
        """Handle validation error."""
        self.validate_btn.setEnabled(True)
        self.status_label.setText(f"Validation failed: {error}")
        self._set_status_color("error")

    def _on_clean_clicked(self) -> None:
        """Handle clean button click."""
        if self._database is None or not self._tracks:
            return
        if self._clean_worker is not None and self._clean_worker.isRunning():
            QMessageBox.warning(self, "Clean In Progress", "Clean is already running.")
            return

        # Determine what to clean
        from vdj_manager.files.validator import FileValidator

        validator = FileValidator()
        categories = validator.categorize_entries(iter(self._tracks))

        non_audio = categories.get("non_audio", [])
        missing = categories.get("audio_missing", [])
        offline = categories.get("audio_offline", [])
        to_remove = non_audio + missing
        offline_note = f"\n\n{validator.offline_note(len(offline))}" if offline else ""

        if not to_remove:
            QMessageBox.information(
                self,
                "Nothing to Clean",
                f"No invalid entries found in the database.{offline_note}",
            )
            return

        # Confirm with user
        msg = (
            f"Found {len(to_remove)} entries to remove:\n"
            f"  - {len(non_audio)} non-audio entries\n"
            f"  - {len(missing)} missing files{offline_note}\n\n"
            f"A backup will be created first. Continue?"
        )
        reply = QMessageBox.question(
            self,
            "Confirm Clean",
            msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        if not ready_to_write(self, self._database, "pre_clean"):
            return

        self.clean_btn.setEnabled(False)
        self.status_label.setText("Cleaning...")
        self._set_status_color("loading")

        self._clean_worker = CleanWorker(self._database, to_remove)
        self._clean_worker.finished_work.connect(self._on_clean_finished)
        self._clean_worker.error.connect(self._on_clean_error)
        self._clean_worker.start()

    @Slot(object)
    def _on_clean_finished(self, removed_count: int) -> None:
        """Handle clean completion."""
        self.clean_btn.setEnabled(True)
        self.status_label.setText(f"Cleaned {removed_count} entries")
        self._set_status_color("success")
        self._log_operation(f"Cleaned {removed_count} invalid entries")

        # Refresh tracks
        if self._database is not None:
            self._tracks = list(self._database.iter_songs())
            self.track_model.set_tracks(self._tracks)
            self._update_result_count()
            stats = self._database.get_stats()
            self._update_stats(stats)

    @Slot(str)
    def _on_clean_error(self, error: str) -> None:
        """Handle clean error."""
        self.clean_btn.setEnabled(True)
        self.status_label.setText(f"Clean failed: {error}")
        self._set_status_color("error")
