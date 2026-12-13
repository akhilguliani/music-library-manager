"""Shared test fixtures and configuration."""

import gc
import sys

import pytest


def pytest_configure(config):
    """Set multiprocessing start method to 'spawn' for macOS Qt compatibility.

    On macOS, fork() after Qt threads are created causes segfaults because
    forked processes inherit the parent's thread state (including Qt's
    internal threads) in a broken state. Using 'spawn' avoids this entirely.
    """
    if sys.platform == "darwin":
        import multiprocessing

        try:
            multiprocessing.set_start_method("spawn", force=True)
        except RuntimeError:
            pass  # Already set


@pytest.fixture(autouse=True)
def _isolated_labels(tmp_path, monkeypatch):
    """Never let a test touch the user's real labels database."""
    monkeypatch.setattr("vdj_manager.analysis.labels.LABELS_DB", tmp_path / "labels.db")


@pytest.fixture(autouse=True)
def _virtualdj_closed(monkeypatch):
    """Saves refuse while VirtualDJ is open; tests must not depend on that."""
    monkeypatch.setattr("vdj_manager.core.database.virtualdj_running", lambda: False)


@pytest.fixture(autouse=True)
def _no_thermal_wait(monkeypatch):
    """Runs through ``run_tracks`` must not shell out to pmset or pause
    because the test machine is hot."""
    monkeypatch.setattr("vdj_manager.analysis.batch_runner.wait_for_thermals", lambda *a, **k: 0.0)


@pytest.fixture(autouse=True, scope="session")
def _isolated_logs(tmp_path_factory):
    """Keep test output out of the user's ~/.vdj_manager/logs: CLI tests call
    setup_logging(), whose file handler then stays for the whole session."""
    patcher = pytest.MonkeyPatch()
    patcher.setattr("vdj_manager.config.LOG_DIR", tmp_path_factory.mktemp("logs"))
    yield
    patcher.undo()


@pytest.fixture(autouse=True, scope="session")
def _isolated_qsettings(tmp_path_factory):
    """Keep QSettings (e.g. the last database source) out of the user's prefs."""
    from PySide6.QtCore import QCoreApplication, QSettings

    QCoreApplication.setOrganizationName("VDJ Manager Tests")
    QCoreApplication.setApplicationName("VDJ Manager Tests")
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(
        QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path_factory.mktemp("qs"))
    )


@pytest.fixture(autouse=True)
def _qt_cleanup():
    """Clean up Qt state after each test to prevent cross-test segfaults.

    Qt workers started in tests may leave behind queued signals and
    C++ objects. Without cleanup, processEvents() in a later test can
    deliver signals to already-deleted objects, causing segfaults.
    """
    yield
    try:
        from PySide6.QtCore import QCoreApplication

        app = QCoreApplication.instance()
        if app is not None:
            app.processEvents()
    except ImportError:
        pass
    # Force garbage collection to release any Qt wrappers whose
    # C++ counterparts are still alive
    gc.collect()


def pytest_sessionfinish(session, exitstatus):
    """Tear down leftover Qt widgets before interpreter shutdown.

    Tests create panels without explicitly destroying them. If those widgets
    are still alive at interpreter exit, Python finalizes wrappers in arbitrary
    order and newer PySide6 releases (6.12+) abort or segfault with
    "shared QObject was deleted directly". Destroying them here, while the
    QApplication is still valid, makes shutdown deterministic.
    """
    try:
        from PySide6.QtCore import QCoreApplication, QEvent
        from PySide6.QtWidgets import QApplication
    except ImportError:
        return

    app = QCoreApplication.instance()
    if app is None:
        return
    if isinstance(app, QApplication):
        # Closing a main window may ask about running workers or unsaved
        # changes left behind by a test: a real modal dialog would hang here.
        from PySide6.QtWidgets import QMessageBox

        for name in ("question", "warning", "information", "critical"):
            setattr(QMessageBox, name, lambda *a, **k: QMessageBox.StandardButton.Yes)
        for widget in QApplication.topLevelWidgets():
            widget.close()
            widget.deleteLater()
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    gc.collect()
