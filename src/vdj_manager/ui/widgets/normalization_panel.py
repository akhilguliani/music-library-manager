"""Normalization panel with workflow controls and parallel processing."""

import os

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from vdj_manager.analysis.batch_runner import cpu_workers
from vdj_manager.config import DEFAULT_LUFS_TARGET, VDJ_LEVEL
from vdj_manager.core.database import VDJDatabase
from vdj_manager.core.models import Song
from vdj_manager.normalize.measurement_cache import MeasurementCache
from vdj_manager.ui.models.task_state import TaskState, TaskStatus, TaskType
from vdj_manager.ui.state.checkpoint_manager import CheckpointManager
from vdj_manager.ui.widgets.empty_state import EmptyStateWidget
from vdj_manager.ui.widgets.progress_widget import ProgressWidget
from vdj_manager.ui.widgets.results_table import ResultsTable
from vdj_manager.ui.workers.normalization_worker import (
    ApplyNormalizationWorker,
    NormalizationWorker,
)


class NormalizationPanel(QWidget):
    """Panel for measuring and normalizing audio loudness.

    This panel provides:
    - Configuration for target LUFS and batch size
    - Start/Stop controls for measurement
    - Progress display with pause/resume
    - Results table showing LUFS values

    Signals:
        measurement_started: Emitted when measurement starts
        measurement_completed: Emitted when measurement completes (results)
    """

    measurement_started = Signal()
    measurement_completed = Signal(list)  # List of result dicts
    levels_applied = Signal(int)  # tracks whose VirtualDJ level was written

    def __init__(self, parent: QWidget | None = None) -> None:
        """Initialize the normalization panel.

        Args:
            parent: Optional parent widget.
        """
        super().__init__(parent)

        self._database: VDJDatabase | None = None
        self._tracks: list[Song] = []
        self._worker: NormalizationWorker | None = None
        self._apply_worker: ApplyNormalizationWorker | None = None
        self._checkpoint_manager = CheckpointManager()
        self._measurement_cache = MeasurementCache()
        self._task_state: TaskState | None = None
        self._apply_lufs: dict[str, float] = {}  # local path -> LUFS of the running apply

        self._setup_ui()

    @property
    def database(self) -> VDJDatabase | None:
        """Get the current database."""
        return self._database

    def set_database(self, database: VDJDatabase | None, tracks: list[Song] | None = None) -> None:
        """Set the database to use for normalization.

        Args:
            database: VDJDatabase instance.
            tracks: Optional list of tracks (if already loaded).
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

        self._update_track_count()

    def _setup_ui(self) -> None:
        """Set up the panel UI."""
        layout = QVBoxLayout(self)

        # Stacked widget: empty state (page 0) vs main content (page 1)
        self._stacked = QStackedWidget()

        # Page 0: Empty state
        self._empty_state = EmptyStateWidget(
            title="No database loaded",
            description="Load a database from the Database tab to measure and normalize loudness.",
        )
        self._stacked.addWidget(self._empty_state)

        # Page 1: Main content
        content_widget = QWidget()
        content_layout = QVBoxLayout(content_widget)
        content_layout.setContentsMargins(0, 0, 0, 0)

        # Configuration section
        config_group = self._create_config_group()
        content_layout.addWidget(config_group)

        # Create splitter for progress and results
        splitter = QSplitter(Qt.Orientation.Vertical)

        # Progress section
        progress_group = QGroupBox("Progress")
        progress_layout = QVBoxLayout(progress_group)
        self.progress_widget = ProgressWidget()
        progress_layout.addWidget(self.progress_widget)
        splitter.addWidget(progress_group)

        # Results section
        results_group = QGroupBox("Results")
        results_layout = QVBoxLayout(results_group)
        self.results_table = ResultsTable()
        results_layout.addWidget(self.results_table)
        splitter.addWidget(results_group)

        # Set stretch factors
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)

        content_layout.addWidget(splitter)
        self._stacked.addWidget(content_widget)

        # Start on empty state
        self._stacked.setCurrentIndex(0)
        layout.addWidget(self._stacked)

    def _create_config_group(self) -> QGroupBox:
        """Create the configuration group box."""
        group = QGroupBox("Configuration")
        layout = QVBoxLayout(group)

        # Form layout for settings
        form_layout = QFormLayout()

        # Target LUFS
        self.lufs_spin = QDoubleSpinBox()
        self.lufs_spin.setRange(-30.0, 0.0)
        self.lufs_spin.setValue(DEFAULT_LUFS_TARGET)
        self.lufs_spin.setSuffix(" LUFS")
        self.lufs_spin.setDecimals(1)
        self.lufs_spin.setToolTip("Target integrated loudness (streaming standard: -14 LUFS)")
        form_layout.addRow("Target:", self.lufs_spin)

        # VirtualDJ level tolerance
        self.tolerance_spin = QDoubleSpinBox()
        self.tolerance_spin.setRange(0.5, 12.0)
        self.tolerance_spin.setSingleStep(0.5)
        self.tolerance_spin.setValue(VDJ_LEVEL["tolerance_db"])
        self.tolerance_spin.setSuffix(" dB")
        self.tolerance_spin.setDecimals(1)
        self.tolerance_spin.setToolTip(
            "Apply corrects a VirtualDJ level only when it is further than this "
            "from the measured loudness"
        )
        form_layout.addRow("Level tolerance:", self.tolerance_spin)

        # Batch size
        self.batch_spin = QSpinBox()
        self.batch_spin.setRange(10, 500)
        self.batch_spin.setValue(50)
        self.batch_spin.setToolTip("Files per batch (checkpoint frequency)")
        form_layout.addRow("Batch Size:", self.batch_spin)

        # Parallel workers
        cpu_count = os.cpu_count() or 1
        default_workers = cpu_workers()
        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(1, 20)
        self.workers_spin.setValue(default_workers)
        self.workers_spin.setToolTip(f"Number of parallel workers (detected {cpu_count} CPU cores)")
        form_layout.addRow("Workers:", self.workers_spin)

        # Limit
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(0, 999999)
        self.limit_spin.setValue(0)
        self.limit_spin.setSpecialValueText("All")
        self.limit_spin.setToolTip("Limit number of tracks to process (0 = all)")
        form_layout.addRow("Limit:", self.limit_spin)

        # Track count info
        self.track_count_label = QLabel("No database loaded")
        form_layout.addRow("Tracks:", self.track_count_label)

        layout.addLayout(form_layout)

        # Control buttons
        button_layout = QHBoxLayout()

        self.start_btn = QPushButton("Start Measurement")
        self.start_btn.setEnabled(False)
        self.start_btn.clicked.connect(self._on_start_clicked)
        button_layout.addWidget(self.start_btn)

        self.apply_btn = QPushButton("Apply Normalization")
        self.apply_btn.setEnabled(False)
        self.apply_btn.setToolTip(
            "Correct VirtualDJ's per-track level where it is clearly off "
            "(audio files are not changed unless Destructive is ticked)"
        )
        self.apply_btn.clicked.connect(self._on_apply_clicked)
        button_layout.addWidget(self.apply_btn)

        self.export_csv_btn = QPushButton("Export CSV")
        self.export_csv_btn.setEnabled(False)
        self.export_csv_btn.setToolTip("Export measurement results to CSV")
        self.export_csv_btn.clicked.connect(self._on_export_csv)
        button_layout.addWidget(self.export_csv_btn)

        button_layout.addStretch()

        # Options
        self.use_cache_check = QCheckBox("Use cache")
        self.use_cache_check.setChecked(True)
        self.use_cache_check.setToolTip("Skip files that have already been measured")
        button_layout.addWidget(self.use_cache_check)

        self.destructive_check = QCheckBox("Destructive")
        self.destructive_check.setToolTip(
            "Rewrite the audio files to the target loudness instead of "
            "correcting VirtualDJ's level (asks first)"
        )
        button_layout.addWidget(self.destructive_check)

        layout.addLayout(button_layout)

        return group

    def _update_track_count(self) -> None:
        """Update the track count label."""
        if not self._tracks:
            self.track_count_label.setText("No database loaded")
            self.start_btn.setEnabled(False)
        else:
            # Count audio files only
            audio_count = sum(
                1
                for t in self._tracks
                if not t.is_netsearch
                and t.extension
                in {".mp3", ".m4a", ".aac", ".flac", ".wav", ".aiff", ".aif", ".ogg", ".opus"}
            )
            self.track_count_label.setText(f"{audio_count} audio files")
            self.start_btn.setEnabled(audio_count > 0)

    def _audio_tracks(self) -> list[tuple[Song, str]]:
        """``(song, readable file)`` for every audio track, respecting the limit.

        A ``D:/`` database path is read from the music drive; one that cannot
        be found there is left out.
        """
        from vdj_manager.analysis.track_filter import AUDIO_EXTENSIONS
        from vdj_manager.player.paths import media_path

        tracks = []
        for track in self._tracks:
            if track.is_netsearch or track.extension not in AUDIO_EXTENSIONS:
                continue
            local = media_path(track.file_path)
            if track.is_windows_path and local == track.file_path:
                continue  # not on this machine
            tracks.append((track, local))
        limit = self.limit_spin.value()
        return tracks[:limit] if limit > 0 else tracks

    def _get_audio_paths(self, on_disk_only: bool = False) -> list[str]:
        """Files to process. ``on_disk_only`` leaves out tracks whose database
        path is not the file itself (the destructive mode never follows a
        ``D:/`` path to the music drive)."""
        return [
            local
            for song, local in self._audio_tracks()
            if not on_disk_only or local == song.file_path
        ]

    def _on_start_clicked(self) -> None:
        """Handle start button click."""
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.warning(
                self,
                "Already Running",
                "A measurement is already in progress.",
            )
            return

        paths = self._get_audio_paths()
        if not paths:
            QMessageBox.information(
                self,
                "No Tracks",
                "No audio tracks available for measurement.",
            )
            return

        # Create task state
        self._task_state = self._checkpoint_manager.create_task(
            TaskType.MEASURE,
            paths,
            config={
                "target_lufs": self.lufs_spin.value(),
                "batch_size": self.batch_spin.value(),
                "max_workers": self.workers_spin.value(),
            },
        )

        # Create worker with parallel processing and optional cache
        cache = self._measurement_cache if self.use_cache_check.isChecked() else None
        self._worker = NormalizationWorker(
            self._task_state,
            target_lufs=self.lufs_spin.value(),
            checkpoint_manager=self._checkpoint_manager,
            batch_size=self.batch_spin.value(),
            max_workers=self.workers_spin.value(),
            measurement_cache=cache,
        )

        # Connect signals
        self.progress_widget.connect_worker(self._worker)
        self._worker.result_ready.connect(self.results_table.add_result)
        self._worker.finished_work.connect(self._on_measurement_finished)

        # Clear previous results
        self.results_table.clear()

        # Start
        self.progress_widget.start(len(paths))
        self.start_btn.setEnabled(False)
        self._worker.start()

        self.measurement_started.emit()

    @Slot(bool, str)
    def _on_measurement_finished(self, success: bool, message: str) -> None:
        """Handle measurement completion."""
        self.start_btn.setEnabled(True)

        # Enable apply and export buttons
        has_results = self.results_table.row_count() > 0
        self.apply_btn.setEnabled(has_results)
        self.export_csv_btn.setEnabled(has_results)

        # Collect results
        results = self.results_table.get_all_results()
        self.measurement_completed.emit(results)

        # Clean up completed checkpoint
        if self._task_state and self._task_state.status == TaskStatus.COMPLETED:
            self._checkpoint_manager.delete(self._task_state.task_id)

    def resume_task(self, task_state: TaskState) -> None:
        """Resume a paused or interrupted task.

        Args:
            task_state: TaskState to resume.
        """
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.warning(
                self,
                "Already Running",
                "A measurement is already in progress.",
            )
            return

        self._task_state = task_state

        # Get worker config (with defaults for backwards compatibility)
        default_workers = cpu_workers()

        # Create worker with existing state and parallel processing
        cache = self._measurement_cache if self.use_cache_check.isChecked() else None
        self._worker = NormalizationWorker(
            task_state,
            target_lufs=task_state.config.get("target_lufs", DEFAULT_LUFS_TARGET),
            checkpoint_manager=self._checkpoint_manager,
            batch_size=task_state.config.get("batch_size", 50),
            max_workers=task_state.config.get("max_workers", default_workers),
            measurement_cache=cache,
        )

        # Connect signals
        self.progress_widget.connect_worker(self._worker)
        self._worker.result_ready.connect(self.results_table.add_result)
        self._worker.finished_work.connect(self._on_measurement_finished)

        # Add existing results to table
        self.results_table.clear()
        for result in task_state.results:
            path = result.get("path", "")
            self.results_table.add_result(path, result)

        # Update progress to show existing progress
        self.progress_widget.start(task_state.total_items)
        self.progress_widget.update_progress(
            task_state.processed_count,
            task_state.total_items,
            task_state.progress_percent,
        )

        self.start_btn.setEnabled(False)
        self._worker.start()

        self.measurement_started.emit()

    def is_running(self) -> bool:
        """Check if a measurement or normalization is currently running.

        Returns:
            True if running.
        """
        if self._worker is not None and self._worker.isRunning():
            return True
        if self._apply_worker is not None and self._apply_worker.isRunning():
            return True
        return False

    def _on_apply_clicked(self) -> None:
        """Handle apply normalization button click."""
        if self.is_running():
            QMessageBox.warning(self, "Already Running", "An operation is already in progress.")
            return

        if self.results_table.row_count() == 0:
            QMessageBox.information(self, "No Results", "Run measurement first.")
            return

        if self.destructive_check.isChecked():
            reply = QMessageBox.warning(
                self,
                "Destructive Normalization",
                "This will modify audio files in-place. Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        destructive = self.destructive_check.isChecked()
        paths = self._get_audio_paths(on_disk_only=destructive)
        if not paths:
            return

        task_state = self._checkpoint_manager.create_task(
            TaskType.NORMALIZE,
            paths,
            config={
                "target_lufs": self.lufs_spin.value(),
                "destructive": self.destructive_check.isChecked(),
                "batch_size": self.batch_spin.value(),
            },
        )

        cache = self._measurement_cache if self.use_cache_check.isChecked() else None
        self._apply_worker = ApplyNormalizationWorker(
            task_state,
            target_lufs=self.lufs_spin.value(),
            destructive=self.destructive_check.isChecked(),
            checkpoint_manager=self._checkpoint_manager,
            batch_size=self.batch_spin.value(),
            max_workers=self.workers_spin.value(),
            measurement_cache=cache,
        )

        self._apply_lufs = {}
        self.progress_widget.connect_worker(self._apply_worker)
        self._apply_worker.result_ready.connect(self.results_table.add_result)
        if not destructive:
            self._apply_worker.result_ready.connect(self._collect_loudness)
        self._apply_worker.finished_work.connect(self._on_apply_finished)

        self.results_table.clear()
        self.progress_widget.start(len(paths))
        self.apply_btn.setEnabled(False)
        self.start_btn.setEnabled(False)
        self._apply_worker.start()

    @Slot(str, dict)
    def _collect_loudness(self, path: str, result: dict) -> None:
        from vdj_manager.normalize.vdj_level import valid_lufs

        if result.get("success") and valid_lufs(result.get("current_lufs")):
            self._apply_lufs[path] = result["current_lufs"]

    @Slot(bool, str)
    def _on_apply_finished(self, success: bool, message: str) -> None:
        """Handle normalization completion."""
        self.start_btn.setEnabled(True)
        self.apply_btn.setEnabled(self.results_table.row_count() > 0)
        self.export_csv_btn.setEnabled(self.results_table.row_count() > 0)
        if success and self._apply_lufs:
            self._apply_levels()

    def _apply_levels(self) -> None:
        """Turn the finished measurements into VirtualDJ level corrections:
        plan, confirm with a second reading, ask, back up, write."""
        from vdj_manager.analysis.track_filter import skip_reason
        from vdj_manager.normalize.vdj_level import (
            confirm_levels,
            plan_levels,
            second_readings,
            settle_doubtful,
        )
        from vdj_manager.ui.saving import ready_to_write, run_off_thread, save_database

        if self._database is None:
            return
        # The same tracks the command line corrects (folders and lengths left alone).
        tracks = [(song, local) for song, local in self._audio_tracks() if not skip_reason(song)]
        plan = plan_levels(tracks, self._apply_lufs, self.tolerance_spin.value())
        confirm_levels(plan, second_readings([change.local for change in plan.changes]))
        if plan.doubtful:  # decodes whole files: keep the window painting
            run_off_thread(settle_doubtful, plan)
        self._apply_lufs = {}
        kept = "\n".join(f"  {count}  {reason}" for reason, count in plan.kept.most_common())
        if not plan.changes:
            QMessageBox.information(
                self,
                "VirtualDJ Levels",
                f"No level needs correcting.\n\nLeft as they are:\n{kept}",
            )
            return
        fills = sum(1 for change in plan.changes if change.current is None)
        reply = QMessageBox.question(
            self,
            "Correct VirtualDJ Levels",
            f"Correct {len(plan.changes) - fills} levels and fill {fills} empty ones?\n"
            f"(VirtualDJ level 1.0 = {plan.reference:.1f} LUFS in this database)\n\n"
            f"Left as they are:\n{kept}\n\n"
            "The database is backed up first. Audio files are not changed.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        if not ready_to_write(self, self._database, "pre_levels"):
            return
        for change in plan.changes:
            self._database.update_song_scan(change.song.file_path, Volume=f"{change.new:.6f}")
        if save_database(self, self._database):
            self.levels_applied.emit(len(plan.changes))

    def _on_export_csv(self) -> None:
        """Handle CSV export button click."""
        if self.results_table.row_count() == 0:
            return

        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Results",
            "normalization_results.csv",
            "CSV Files (*.csv)",
        )
        if not file_path:
            return

        count = self.results_table.export_to_csv(file_path)
        QMessageBox.information(self, "Export Complete", f"Exported {count} results to CSV.")
