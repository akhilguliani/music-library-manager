"""Analysis panel with energy, mood, genre, and MIK import sub-tabs."""

import logging
import multiprocessing
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from vdj_manager.analysis.analysis_cache import DEFAULT_ANALYSIS_CACHE_PATH
from vdj_manager.config import AUDIO_EXTENSIONS, get_lastfm_api_key
from vdj_manager.core.database import VDJDatabase
from vdj_manager.core.models import Song
from vdj_manager.ui.saving import (
    ENERGY_NOTE,
    confirm_mood_tags,
    has_energy,
    has_genre,
    ready_to_write,
    save_database,
    tracks_to_overwrite,
)
from vdj_manager.ui.theme import ThemeManager
from vdj_manager.ui.widgets.empty_state import EmptyStateWidget
from vdj_manager.ui.widgets.progress_widget import ProgressWidget
from vdj_manager.ui.widgets.results_table import ConfigurableResultsTable
from vdj_manager.ui.workers.analysis_workers import (
    EnergyWorker,
    GenreWorker,
    MIKImportWorker,
    MoodWorker,
)

logger = logging.getLogger(__name__)


@dataclass
class _Tab:
    """The widgets of one analysis sub-tab and its completion handler."""

    buttons: tuple[QPushButton, ...]
    status: QLabel
    results: ConfigurableResultsTable
    progress: ProgressWidget
    finished: Callable[[dict], None]


class AnalysisPanel(QWidget):
    """Panel for audio analysis operations.

    Provides sub-tabs for:
    - Energy level analysis (1-10 scale)
    - Mood classification
    - Genre detection
    - Mixed In Key tag import

    Signals:
        database_changed: Emitted when database is modified.
    """

    database_changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self._database: VDJDatabase | None = None
        self._tracks: list[Song] = []
        self._energy_worker: EnergyWorker | None = None
        self._mik_worker: MIKImportWorker | None = None
        self._mood_worker: MoodWorker | None = None
        self._genre_worker: GenreWorker | None = None
        self._unsaved_count: int = 0
        self._exists: dict[str, bool] = {}  # file checks, per loaded database / click

        self._setup_ui()

    def set_database(self, database: VDJDatabase | None, tracks: list[Song] | None = None) -> None:
        """Set the database and tracks for analysis.

        Args:
            database: VDJDatabase instance.
            tracks: Optional list of tracks.
        """
        self._database = database
        if tracks is not None:
            self._tracks = tracks
        elif database is not None:
            self._tracks = list(database.iter_songs())
        else:
            self._tracks = []

        # Switch to content when database is loaded, empty state otherwise
        self._stacked.setCurrentIndex(1 if database is not None else 0)

        self._exists.clear()
        has_db = database is not None and len(self._tracks) > 0
        for tab in self._tabs.values():
            self._set_buttons(tab, has_db)
        self._update_track_info()

    def _setup_ui(self) -> None:
        """Set up the panel UI with sub-tabs."""
        layout = QVBoxLayout(self)

        # Stacked widget: empty state (page 0) vs main content (page 1)
        self._stacked = QStackedWidget()

        # Page 0: Empty state
        self._empty_state = EmptyStateWidget(
            title="No database loaded",
            description="Load a database from the Database tab to analyze energy, mood, and genre.",
        )
        self._stacked.addWidget(self._empty_state)

        # Page 1: Main content
        content_widget = QWidget()
        content_layout = QVBoxLayout(content_widget)
        content_layout.setContentsMargins(0, 0, 0, 0)

        # Settings bar
        settings_group = QGroupBox("Settings")
        config_layout = QHBoxLayout(settings_group)
        config_layout.setContentsMargins(8, 4, 8, 4)

        config_layout.addWidget(QLabel("Workers:"))
        cpu_count = multiprocessing.cpu_count()
        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(1, 20)
        self.workers_spin.setValue(max(1, cpu_count - 1))
        self.workers_spin.setToolTip(
            f"Parallel workers for analysis ({cpu_count} CPU cores detected)"
        )
        config_layout.addWidget(self.workers_spin)

        config_layout.addWidget(QLabel("Limit:"))
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(0, 999999)
        self.limit_spin.setValue(0)
        self.limit_spin.setSpecialValueText("All")
        self.limit_spin.setToolTip("Limit number of tracks to process (0 = all)")
        config_layout.addWidget(self.limit_spin)

        config_layout.addWidget(QLabel("Max Duration:"))
        self.max_duration_spin = QSpinBox()
        self.max_duration_spin.setRange(0, 999)
        self.max_duration_spin.setValue(0)
        self.max_duration_spin.setSuffix(" min")
        self.max_duration_spin.setSpecialValueText("No limit")
        self.max_duration_spin.setToolTip("Skip tracks longer than this (minutes, 0 = no limit)")
        config_layout.addWidget(self.max_duration_spin)

        config_layout.addStretch()
        content_layout.addWidget(settings_group)

        self.sub_tabs = QTabWidget()
        self.sub_tabs.setTabPosition(QTabWidget.TabPosition.North)

        self._create_energy_tab()
        self._create_mik_tab()
        self._create_mood_tab()
        self._create_genre_tab()

        self._tabs = {
            "energy": _Tab(
                (self.energy_all_btn, self.energy_untagged_btn),
                self.energy_status,
                self.energy_results,
                self.energy_progress,
                self._on_energy_finished,
            ),
            "mik": _Tab(
                (self.mik_scan_btn,),
                self.mik_status,
                self.mik_results,
                self.mik_progress,
                self._on_mik_finished,
            ),
            "mood": _Tab(
                (self.mood_btn, self.mood_reanalyze_btn, self.mood_reanalyze_all_btn),
                self.mood_status,
                self.mood_results,
                self.mood_progress,
                self._on_mood_finished,
            ),
            "genre": _Tab(
                (self.genre_btn, self.genre_untagged_btn, self.genre_redetect_btn),
                self.genre_status,
                self.genre_results,
                self.genre_progress,
                self._on_genre_finished,
            ),
        }
        # Pause/resume/cancel go to whichever worker the tab is running.
        for kind, tab in self._tabs.items():
            for signal, action in (
                (tab.progress.pause_requested, "pause"),
                (tab.progress.resume_requested, "resume"),
                (tab.progress.cancel_requested, "cancel"),
            ):
                signal.connect(lambda k=kind, a=action: self._control(k, a))

        content_layout.addWidget(self.sub_tabs)
        self._stacked.addWidget(content_widget)

        # Start on empty state
        self._stacked.setCurrentIndex(0)
        layout.addWidget(self._stacked)

    def _create_energy_tab(self) -> None:
        """Create the energy analysis sub-tab."""
        tab = QWidget()
        layout = QVBoxLayout(tab)

        # Info
        self.energy_info_label = QLabel("No database loaded")
        self.energy_info_label.setStyleSheet(f"color: {ThemeManager().theme.text_tertiary};")
        layout.addWidget(self.energy_info_label)

        # Controls
        controls_layout = QHBoxLayout()

        self.energy_all_btn = QPushButton("Analyze All")
        self.energy_all_btn.setEnabled(False)
        self.energy_all_btn.setToolTip("Analyze energy for all audio tracks")
        self.energy_all_btn.clicked.connect(lambda: self._on_energy_clicked(untagged_only=False))
        controls_layout.addWidget(self.energy_all_btn)

        self.energy_untagged_btn = QPushButton("Analyze Untagged")
        self.energy_untagged_btn.setEnabled(False)
        self.energy_untagged_btn.setToolTip("Only analyze tracks without energy tags")
        self.energy_untagged_btn.clicked.connect(
            lambda: self._on_energy_clicked(untagged_only=True)
        )
        controls_layout.addWidget(self.energy_untagged_btn)

        controls_layout.addStretch()

        self.energy_status = QLabel("")
        controls_layout.addWidget(self.energy_status)

        layout.addLayout(controls_layout)

        # Progress widget with pause/resume/cancel
        self.energy_progress = ProgressWidget()
        self.energy_progress.setVisible(False)
        layout.addWidget(self.energy_progress)

        # Results table
        self.energy_results = ConfigurableResultsTable(
            [
                {"name": "Track", "key": "file_path"},
                {"name": "Fmt", "key": "format", "width": 50},
                {"name": "Energy", "key": "energy", "width": 80},
                {"name": "Status", "key": "status", "width": 100},
            ]
        )
        layout.addWidget(self.energy_results)

        self.sub_tabs.addTab(tab, "Energy")

    def _create_mik_tab(self) -> None:
        """Create the MIK import sub-tab."""
        tab = QWidget()
        layout = QVBoxLayout(tab)

        # Info
        self.mik_info_label = QLabel("No database loaded")
        self.mik_info_label.setStyleSheet(f"color: {ThemeManager().theme.text_tertiary};")
        layout.addWidget(self.mik_info_label)

        # Controls
        controls_layout = QHBoxLayout()

        self.mik_scan_btn = QPushButton("Scan && Import")
        self.mik_scan_btn.setEnabled(False)
        self.mik_scan_btn.setToolTip("Scan audio files for MIK tags and import them")
        self.mik_scan_btn.clicked.connect(self._on_mik_clicked)
        controls_layout.addWidget(self.mik_scan_btn)

        controls_layout.addStretch()

        self.mik_status = QLabel("")
        controls_layout.addWidget(self.mik_status)

        layout.addLayout(controls_layout)

        # Progress widget with pause/resume/cancel
        self.mik_progress = ProgressWidget()
        self.mik_progress.setVisible(False)
        layout.addWidget(self.mik_progress)

        # Results table
        self.mik_results = ConfigurableResultsTable(
            [
                {"name": "Track", "key": "file_path"},
                {"name": "Fmt", "key": "format", "width": 50},
                {"name": "Energy", "key": "energy", "width": 80},
                {"name": "Key", "key": "key", "width": 100},
                {"name": "Status", "key": "status", "width": 100},
            ]
        )
        layout.addWidget(self.mik_results)

        self.sub_tabs.addTab(tab, "MIK Import")

    def _create_mood_tab(self) -> None:
        """Create the mood analysis sub-tab."""
        tab = QWidget()
        layout = QVBoxLayout(tab)

        # Info
        self.mood_info_label = QLabel("No database loaded")
        self.mood_info_label.setStyleSheet(f"color: {ThemeManager().theme.text_tertiary};")
        layout.addWidget(self.mood_info_label)

        # Online mood controls
        online_layout = QHBoxLayout()

        self.mood_online_checkbox = QCheckBox("Enable online lookup (Last.fm / MusicBrainz)")
        self.mood_online_checkbox.setChecked(True)
        self.mood_online_checkbox.setToolTip(
            "Fetch mood from online databases by artist+title before falling back to local analysis"
        )
        self.mood_online_checkbox.stateChanged.connect(lambda _: self._update_track_info())
        online_layout.addWidget(self.mood_online_checkbox)

        self.mood_api_key_label = QLabel("")
        self._update_api_key_label()
        online_layout.addWidget(self.mood_api_key_label)

        online_layout.addStretch()
        layout.addLayout(online_layout)

        # Model settings
        model_layout = QHBoxLayout()

        model_layout.addWidget(QLabel("Model:"))
        self.mood_model_combo = QComboBox()
        self.mood_model_combo.addItem("MTG-Jamendo (recommended)", "mtg-jamendo")
        self.mood_model_combo.addItem("Heuristic (legacy)", "heuristic")
        self.mood_model_combo.setToolTip("Mood analysis model to use")
        model_layout.addWidget(self.mood_model_combo)

        self.mood_threshold_spin = QDoubleSpinBox()
        self.mood_threshold_spin.setRange(0.01, 0.50)
        self.mood_threshold_spin.setSingleStep(0.01)
        self.mood_threshold_spin.setValue(0.10)
        self.mood_threshold_spin.setPrefix("Threshold: ")
        self.mood_threshold_spin.setToolTip(
            "Min confidence to include a mood tag (lower = more tags)"
        )
        model_layout.addWidget(self.mood_threshold_spin)

        self.mood_max_tags_spin = QSpinBox()
        self.mood_max_tags_spin.setRange(1, 10)
        self.mood_max_tags_spin.setValue(5)
        self.mood_max_tags_spin.setPrefix("Max tags: ")
        self.mood_max_tags_spin.setToolTip("Maximum number of mood tags per track")
        model_layout.addWidget(self.mood_max_tags_spin)

        model_layout.addStretch()
        layout.addLayout(model_layout)

        # Controls
        controls_layout = QHBoxLayout()

        self.mood_btn = QPushButton("Analyze Mood")
        self.mood_btn.setEnabled(False)
        self.mood_btn.setToolTip("Analyze mood/emotion for audio tracks")
        self.mood_btn.clicked.connect(self._on_mood_clicked)
        controls_layout.addWidget(self.mood_btn)

        self.mood_reanalyze_btn = QPushButton("Re-analyze Unknown")
        self.mood_reanalyze_btn.setEnabled(False)
        self.mood_reanalyze_btn.setToolTip("Re-analyze tracks tagged #unknown using online lookup")
        self.mood_reanalyze_btn.clicked.connect(self._on_mood_reanalyze_clicked)
        controls_layout.addWidget(self.mood_reanalyze_btn)

        self.mood_reanalyze_all_btn = QPushButton("Re-analyze All")
        self.mood_reanalyze_all_btn.setEnabled(False)
        self.mood_reanalyze_all_btn.setToolTip(
            "Invalidate mood cache and re-analyze all tracks with the selected model"
        )
        self.mood_reanalyze_all_btn.clicked.connect(self._on_mood_reanalyze_all_clicked)
        controls_layout.addWidget(self.mood_reanalyze_all_btn)

        controls_layout.addStretch()

        self.mood_status = QLabel("")
        controls_layout.addWidget(self.mood_status)

        layout.addLayout(controls_layout)

        # Progress widget with pause/resume/cancel
        self.mood_progress = ProgressWidget()
        self.mood_progress.setVisible(False)
        layout.addWidget(self.mood_progress)

        # Results table
        self.mood_results = ConfigurableResultsTable(
            [
                {"name": "Track", "key": "file_path"},
                {"name": "Fmt", "key": "format", "width": 50},
                {"name": "Mood", "key": "mood", "width": 120},
                {"name": "Status", "key": "status", "width": 100},
            ]
        )
        layout.addWidget(self.mood_results)

        self.sub_tabs.addTab(tab, "Mood")

    def _create_genre_tab(self) -> None:
        """Create the genre detection sub-tab."""
        tab = QWidget()
        layout = QVBoxLayout(tab)

        # Info
        self.genre_info_label = QLabel("No database loaded")
        self.genre_info_label.setStyleSheet(f"color: {ThemeManager().theme.text_tertiary};")
        layout.addWidget(self.genre_info_label)

        # Online toggle
        online_layout = QHBoxLayout()
        self.genre_online_checkbox = QCheckBox("Enable online lookup (Last.fm / MusicBrainz)")
        self.genre_online_checkbox.setChecked(True)
        self.genre_online_checkbox.setToolTip(
            "Look up genre from online databases by artist+title when file tags are empty"
        )
        self.genre_online_checkbox.stateChanged.connect(lambda _: self._update_track_info())
        online_layout.addWidget(self.genre_online_checkbox)

        self.genre_api_key_label = QLabel("")
        self._update_genre_api_key_label()
        online_layout.addWidget(self.genre_api_key_label)

        online_layout.addStretch()
        layout.addLayout(online_layout)

        # Controls
        controls_layout = QHBoxLayout()

        self.genre_btn = QPushButton("Detect Genre")
        self.genre_btn.setEnabled(False)
        self.genre_btn.setToolTip("Detect genre for all audio tracks")
        self.genre_btn.clicked.connect(lambda: self._on_genre_clicked(untagged_only=False))
        controls_layout.addWidget(self.genre_btn)

        self.genre_untagged_btn = QPushButton("Untagged Only")
        self.genre_untagged_btn.setEnabled(False)
        self.genre_untagged_btn.setToolTip("Only detect genre for tracks without genre tags")
        self.genre_untagged_btn.clicked.connect(lambda: self._on_genre_clicked(untagged_only=True))
        controls_layout.addWidget(self.genre_untagged_btn)

        self.genre_redetect_btn = QPushButton("Re-detect All")
        self.genre_redetect_btn.setEnabled(False)
        self.genre_redetect_btn.setToolTip("Invalidate genre cache and re-detect all tracks")
        self.genre_redetect_btn.clicked.connect(self._on_genre_redetect_all_clicked)
        controls_layout.addWidget(self.genre_redetect_btn)

        controls_layout.addStretch()

        self.genre_status = QLabel("")
        controls_layout.addWidget(self.genre_status)

        layout.addLayout(controls_layout)

        # Progress widget with pause/resume/cancel
        self.genre_progress = ProgressWidget()
        self.genre_progress.setVisible(False)
        layout.addWidget(self.genre_progress)

        # Results table
        self.genre_results = ConfigurableResultsTable(
            [
                {"name": "Track", "key": "file_path"},
                {"name": "Fmt", "key": "format", "width": 50},
                {"name": "Genre", "key": "genre", "width": 120},
                {"name": "Source", "key": "source", "width": 80},
                {"name": "Status", "key": "status", "width": 100},
            ]
        )
        layout.addWidget(self.genre_results)

        self.sub_tabs.addTab(tab, "Genre")

    def _update_genre_api_key_label(self) -> None:
        """Update the Last.fm API key status label for the genre tab."""
        tm = ThemeManager()
        key = get_lastfm_api_key()
        if key:
            self.genre_api_key_label.setText("API key: configured")
            self.genre_api_key_label.setStyleSheet(
                f"color: {tm.status_color('success')}; font-size: 11px;"
            )
        else:
            self.genre_api_key_label.setText("API key: not set (set LASTFM_API_KEY env var)")
            self.genre_api_key_label.setStyleSheet(
                f"color: {tm.status_color('warning')}; font-size: 11px;"
            )

    def _update_api_key_label(self) -> None:
        """Update the Last.fm API key status label."""
        tm = ThemeManager()
        key = get_lastfm_api_key()
        if key:
            self.mood_api_key_label.setText("API key: configured")
            self.mood_api_key_label.setStyleSheet(
                f"color: {tm.status_color('success')}; font-size: 11px;"
            )
        else:
            self.mood_api_key_label.setText("API key: not set (set LASTFM_API_KEY env var)")
            self.mood_api_key_label.setStyleSheet(
                f"color: {tm.status_color('warning')}; font-size: 11px;"
            )

    def _update_track_info(self) -> None:
        """Update track info labels across all tabs."""
        if not self._tracks:
            for label in (
                self.energy_info_label,
                self.mik_info_label,
                self.mood_info_label,
                self.genre_info_label,
            ):
                label.setText("No database loaded")
            return

        audio_tracks = self._get_audio_tracks()
        local = [t for t in audio_tracks if not t.is_windows_path]
        remote = [t for t in audio_tracks if t.is_windows_path]
        untagged = [t for t in audio_tracks if t.energy is None]

        if remote:
            self.energy_info_label.setText(
                f"{len(audio_tracks)} tracks ({len(local)} local, {len(remote)} remote), "
                f"{len(untagged)} without energy"
            )
            self.mik_info_label.setText(
                f"{len(audio_tracks)} tracks ({len(local)} local, {len(remote)} remote) to scan"
            )
        else:
            self.energy_info_label.setText(
                f"{len(audio_tracks)} audio tracks, {len(untagged)} without energy tags"
            )
            self.mik_info_label.setText(f"{len(audio_tracks)} audio tracks to scan")

        mood_tracks = self._get_mood_tracks()
        mood_local = [t for t in mood_tracks if not t.is_windows_path]
        mood_remote = [t for t in mood_tracks if t.is_windows_path]
        unknown_mood = [
            t
            for t in mood_tracks
            if t.tags and t.tags.user2 and "#unknown" in (t.tags.user2 or "").split()
        ]
        if mood_remote:
            self.mood_info_label.setText(
                f"{len(mood_tracks)} tracks ({len(mood_local)} local, {len(mood_remote)} remote), "
                f"{len(unknown_mood)} with #unknown mood"
            )
        else:
            self.mood_info_label.setText(
                f"{len(mood_tracks)} eligible tracks, {len(unknown_mood)} with #unknown mood"
            )

        genre_tracks = self._get_genre_tracks()
        genre_local = [t for t in genre_tracks if not t.is_windows_path]
        genre_remote = [t for t in genre_tracks if t.is_windows_path]
        no_genre = [t for t in genre_tracks if not (t.tags and t.tags.genre)]
        if genre_remote:
            self.genre_info_label.setText(
                f"{len(genre_tracks)} tracks ({len(genre_local)} local, "
                f"{len(genre_remote)} remote), {len(no_genre)} without genre"
            )
        else:
            self.genre_info_label.setText(
                f"{len(genre_tracks)} eligible tracks, {len(no_genre)} without genre"
            )

    # ------------------------------------------------------------------
    # Track selection
    # ------------------------------------------------------------------

    def _file_exists(self, track: Song) -> bool:
        """Whether a local-path track's file exists (checked once per load/click)."""
        path = track.file_path
        if path not in self._exists:
            self._exists[path] = Path(path).exists()
        return self._exists[path]

    def _within_limits(self, tracks: list[Song]) -> list[Song]:
        """Apply the Max Duration and Limit settings (tracks without a
        length are kept)."""
        max_duration = self.max_duration_spin.value() * 60
        if max_duration > 0:
            tracks = [
                t
                for t in tracks
                if not (t.infos and t.infos.song_length and t.infos.song_length > max_duration)
            ]
        limit = self.limit_spin.value()
        return tracks[:limit] if limit > 0 else tracks

    def _audio(self) -> list[Song]:
        return [t for t in self._tracks if not t.is_netsearch and t.extension in AUDIO_EXTENSIONS]

    def _get_audio_tracks(self, untagged_only: bool = False) -> list[Song]:
        """Audio tracks whose file can be read (``D:/`` tracks are resolved by
        the workers), optionally only those without an energy value."""
        return self._within_limits(
            [
                t
                for t in self._audio()
                if not (untagged_only and t.energy is not None)
                and (t.is_windows_path or self._file_exists(t))
            ]
        )

    def _lookup_tracks(self) -> list[Song]:
        """Audio tracks that can be read or looked up online by artist/title."""
        return [
            t
            for t in self._audio()
            if t.is_windows_path
            or self._file_exists(t)
            or (t.tags and (t.tags.author or t.tags.title))
        ]

    def _get_mood_tracks(self) -> list[Song]:
        return self._within_limits(self._lookup_tracks())

    def _get_genre_tracks(self, untagged_only: bool = False) -> list[Song]:
        return self._within_limits(
            [t for t in self._lookup_tracks() if not (untagged_only and t.tags and t.tags.genre)]
        )

    # ------------------------------------------------------------------
    # Running a worker (shared by every sub-tab)
    # ------------------------------------------------------------------

    def _workers(self) -> list[Any]:
        return [self._energy_worker, self._mik_worker, self._mood_worker, self._genre_worker]

    def is_running(self) -> bool:
        """Check if any analysis operation is currently running."""
        return any(worker is not None and worker.isRunning() for worker in self._workers())

    def _can_start(self) -> bool:
        if self.is_running():
            QMessageBox.warning(self, "Already Running", "An analysis is already in progress.")
            return False
        self._exists.clear()
        return self._database is not None

    def _no_tracks(self, title: str = "No Tracks", text: str = "No tracks to analyze.") -> None:
        QMessageBox.information(self, title, text)

    def _ready(self, backup_label: str) -> bool:
        assert self._database is not None
        return ready_to_write(self, self._database, backup_label, require_backup=False)

    def _confirm(self, title: str, text: str) -> bool:
        reply = QMessageBox.question(
            self,
            title,
            text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _worker_args(self) -> dict[str, Any]:
        return {
            "max_workers": self.workers_spin.value(),
            "cache_db_path": str(DEFAULT_ANALYSIS_CACHE_PATH),
        }

    @staticmethod
    def _online_args(checkbox: QCheckBox) -> dict[str, Any]:
        online = checkbox.isChecked()
        return {
            "enable_online": online,
            "lastfm_api_key": get_lastfm_api_key() if online else None,
        }

    def _mood_args(self) -> dict[str, Any]:
        return {
            "model_name": self.mood_model_combo.currentData(),
            "threshold": self.mood_threshold_spin.value(),
            "max_tags": self.mood_max_tags_spin.value(),
        }

    @staticmethod
    def _set_buttons(tab: _Tab, enabled: bool) -> None:
        for button in tab.buttons:
            button.setEnabled(enabled)

    def _control(self, kind: str, action: str) -> None:
        """Pause, resume or cancel the worker of a sub-tab."""
        worker = getattr(self, f"_{kind}_worker")
        if worker is not None:
            getattr(worker, action)()

    def _launch(self, kind: str, worker: Any, total: int, status: str) -> None:
        """Start ``worker`` for a sub-tab: lock its buttons and wire results,
        progress, notices and completion."""
        tab = self._tabs[kind]
        self._set_buttons(tab, False)
        tab.status.setText(status)
        tab.results.clear()
        setattr(self, f"_{kind}_worker", worker)

        worker.finished_work.connect(tab.finished)
        worker.error.connect(lambda message: self._on_error(kind, message))
        worker.notice.connect(tab.status.setText)
        worker.result_ready.connect(tab.results.add_result)
        worker.result_ready.connect(self._apply_result_to_db)

        tab.progress.reset()
        tab.progress.start(total)
        tab.progress.setVisible(True)
        worker.progress.connect(tab.progress.update_progress)
        worker.status_changed.connect(tab.progress.on_status_changed)
        worker.finished_work.connect(lambda _: tab.progress.on_finished(True, "Done"))

        worker.start()

    def _finish(self, kind: str, status: str, changed: bool) -> None:
        """End of a run: save, unlock the buttons, report."""
        saved = self._save_if_needed()
        tab = self._tabs[kind]
        self._set_buttons(tab, True)
        tab.status.setText(status if saved else f"{status} — NOT saved to the database")
        if changed:
            self.database_changed.emit()

    def _on_error(self, kind: str, error: str) -> None:
        """A worker failed as a whole."""
        tab = self._tabs[kind]
        self._set_buttons(tab, True)
        tab.status.setText(f"Error: {error}")

    @Slot(dict)
    def _apply_result_to_db(self, result: dict) -> None:
        """Apply a worker result's tag updates to the database.

        Runs on the main thread (signal connection), so the database is
        never mutated from a worker thread. Only memory changes here; the
        save happens once, when the worker finishes.
        """
        tag_updates = result.get("tag_updates")
        if not tag_updates or self._database is None:
            return
        self._database.update_song_tags(result["file_path"], **tag_updates)
        self._unsaved_count += 1

    def _save_if_needed(self) -> bool:
        """Save database if there are pending changes. False if they stay unsaved."""
        if self._unsaved_count > 0 and self._database is not None:
            if not save_database(self, self._database):
                return False
            self._unsaved_count = 0
        return True

    @staticmethod
    def _format_failure_summary(results: list[dict], failed_count: int) -> str:
        """Build a failure breakdown by format, e.g. ' (.flac: 2, .wav: 1)'."""
        if failed_count == 0:
            return ""
        fmt_counts: Counter[str] = Counter()
        for r in results:
            status = str(r.get("status", "")).lower()
            if status in ("failed", "none") or status.startswith("error"):
                fmt_counts[r.get("format", "?")] += 1
        if not fmt_counts:
            return ""
        breakdown = ", ".join(f"{fmt}: {cnt}" for fmt, cnt in fmt_counts.most_common())
        return f" ({breakdown})"

    def _finish_counted(self, kind: str, result: dict, verb: str = "analyzed") -> None:
        """Finish a run whose result counts analyzed / cached / failed tracks."""
        done, failed, cached = result["analyzed"], result["failed"], result.get("cached", 0)
        parts = [f"{done} {verb}", *([f"{cached} cached"] if cached else []), f"{failed} failed"]
        summary = f"Done: {', '.join(parts)}"
        summary += self._format_failure_summary(result.get("results", []), failed)
        self._finish(kind, summary, done + cached > 0)

    # ------------------------------------------------------------------
    # Energy
    # ------------------------------------------------------------------

    def _on_energy_clicked(self, untagged_only: bool = False) -> None:
        if not self._can_start():
            return
        tracks = self._get_audio_tracks(untagged_only=untagged_only)
        if not tracks:
            return self._no_tracks()
        chosen = tracks_to_overwrite(self, "an energy value", tracks, has_energy, ENERGY_NOTE)
        if chosen and self._ready("pre_energy"):
            worker = EnergyWorker(chosen, **self._worker_args())
            self._launch("energy", worker, len(chosen), "Analyzing...")

    @Slot(object)
    def _on_energy_finished(self, result: dict) -> None:
        self._finish_counted("energy", result)

    # ------------------------------------------------------------------
    # Mixed In Key import
    # ------------------------------------------------------------------

    def _on_mik_clicked(self) -> None:
        if not self._can_start():
            return
        tracks = self._get_audio_tracks()
        if not tracks:
            return self._no_tracks(text="No tracks to scan.")
        if self._ready("pre_mik"):
            worker = MIKImportWorker(tracks, **self._worker_args())
            self._launch("mik", worker, len(tracks), "Scanning...")

    @Slot(object)
    def _on_mik_finished(self, result: dict) -> None:
        found, updated = result["found"], result["updated"]
        self._finish("mik", f"Done: {found} found, {updated} updated", updated > 0)

    # ------------------------------------------------------------------
    # Mood
    # ------------------------------------------------------------------

    def _on_mood_clicked(self) -> None:
        if not self._can_start():
            return
        tracks = self._get_mood_tracks()
        if not tracks:
            return self._no_tracks()
        if confirm_mood_tags(self, tracks) and self._ready("pre_mood"):
            worker = MoodWorker(
                tracks,
                **self._worker_args(),
                **self._online_args(self.mood_online_checkbox),
                **self._mood_args(),
            )
            self._launch("mood", worker, len(tracks), "Analyzing...")

    def _on_mood_reanalyze_clicked(self) -> None:
        """Re-analyze tracks tagged #unknown, with the online lookup."""
        if not self._can_start():
            return
        tracks = [
            t
            for t in self._get_mood_tracks()
            if t.tags and "#unknown" in (t.tags.user2 or "").split()
        ]
        if not tracks:
            return self._no_tracks("No Unknown Tracks", "No tracks with #unknown mood tag found.")
        if self._ready("pre_mood_reanalyze"):
            worker = MoodWorker(
                tracks,
                **self._worker_args(),
                enable_online=True,
                lastfm_api_key=get_lastfm_api_key(),
                skip_cache=True,
                **self._mood_args(),
            )
            status = f"Re-analyzing {len(tracks)} unknown tracks..."
            self._launch("mood", worker, len(tracks), status)

    def _on_mood_reanalyze_all_clicked(self) -> None:
        """Re-analyze every track, invalidating the mood cache first."""
        if not self._can_start():
            return
        tracks = self._get_mood_tracks()
        if not tracks:
            return self._no_tracks()
        if not self._confirm(
            "Re-analyze All",
            f"This will re-analyze mood for all {len(tracks)} audio tracks, "
            "invalidating existing mood cache.\n\nContinue?",
        ):
            return
        if not self._ready("pre_mood_reanalyze_all"):
            return
        from vdj_manager.analysis.analysis_cache import AnalysisCache

        AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH).invalidate_by_type_prefix("mood:")
        worker = MoodWorker(
            tracks,
            **self._worker_args(),
            **self._online_args(self.mood_online_checkbox),
            skip_cache=True,
            **self._mood_args(),
        )
        self._launch("mood", worker, len(tracks), f"Re-analyzing all {len(tracks)} tracks...")

    @Slot(object)
    def _on_mood_finished(self, result: dict) -> None:
        if result.get("error"):
            self._finish("mood", f"Error: {result['error']}", False)
        else:
            self._finish_counted("mood", result)

    # ------------------------------------------------------------------
    # Genre
    # ------------------------------------------------------------------

    def _on_genre_clicked(self, untagged_only: bool = False) -> None:
        if not self._can_start():
            return
        tracks = self._get_genre_tracks(untagged_only=untagged_only)
        if not tracks:
            return self._no_tracks()
        chosen = tracks_to_overwrite(self, "a genre", tracks, has_genre)
        if chosen and self._ready("pre_genre"):
            worker = GenreWorker(
                chosen, **self._worker_args(), **self._online_args(self.genre_online_checkbox)
            )
            self._launch("genre", worker, len(chosen), "Detecting...")

    def _on_genre_redetect_all_clicked(self) -> None:
        """Re-detect genre for every track, invalidating the genre cache first."""
        if not self._can_start():
            return
        tracks = self._get_genre_tracks()
        if not tracks:
            return self._no_tracks()
        if not self._confirm(
            "Re-detect All",
            f"This will re-detect genre for all {len(tracks)} audio tracks, "
            "invalidating existing genre cache.\n\nContinue?",
        ):
            return
        if not self._ready("pre_genre_redetect"):
            return
        from vdj_manager.analysis.analysis_cache import AnalysisCache

        AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH).invalidate_by_type("genre")
        worker = GenreWorker(
            tracks,
            **self._worker_args(),
            **self._online_args(self.genre_online_checkbox),
            skip_cache=True,
        )
        self._launch("genre", worker, len(tracks), f"Re-detecting all {len(tracks)} tracks...")

    @Slot(object)
    def _on_genre_finished(self, result: dict) -> None:
        self._finish_counted("genre", result, verb="detected")
