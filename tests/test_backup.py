"""Tests for backup manager."""

from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from unittest.mock import patch

import pytest

from vdj_manager.config import BACKUP_RETENTION
from vdj_manager.core.backup import BackupManager


@pytest.fixture
def temp_backup_dir():
    """Create temporary backup directory."""
    with TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def sample_db_file():
    """Create a sample database file."""
    with NamedTemporaryFile(mode="w", suffix=".xml", delete=False) as f:
        f.write('<?xml version="1.0"?><VirtualDJ_Database></VirtualDJ_Database>')
        f.flush()
        yield Path(f.name)
    Path(f.name).unlink(missing_ok=True)


class TestBackupManager:
    def test_create_backup(self, temp_backup_dir, sample_db_file):
        """Test creating a backup."""
        mgr = BackupManager(backup_dir=temp_backup_dir)
        backup_path = mgr.create_backup(sample_db_file)

        assert backup_path.exists()
        assert backup_path.suffix == ".xml"
        # Backup name contains the original file stem
        assert sample_db_file.stem in backup_path.name

    def test_create_backup_with_label(self, temp_backup_dir, sample_db_file):
        """Test creating backup with custom label."""
        mgr = BackupManager(backup_dir=temp_backup_dir)
        backup_path = mgr.create_backup(sample_db_file, label="test_label")

        assert "test_label" in backup_path.name

    def test_list_backups(self, temp_backup_dir, sample_db_file):
        """Test listing backups."""
        mgr = BackupManager(backup_dir=temp_backup_dir)

        # Create multiple backups
        mgr.create_backup(sample_db_file, label="first")
        mgr.create_backup(sample_db_file, label="second")
        mgr.create_backup(sample_db_file, label="third")

        backups = mgr.list_backups()
        assert len(backups) == 3

        # All backups should contain labels
        backup_names = [b.name for b in backups]
        assert any("first" in n for n in backup_names)
        assert any("second" in n for n in backup_names)
        assert any("third" in n for n in backup_names)

    def test_get_latest_backup(self, temp_backup_dir, sample_db_file):
        """Test getting latest backup."""
        import time

        mgr = BackupManager(backup_dir=temp_backup_dir)

        mgr.create_backup(sample_db_file, label="old")
        time.sleep(
            1.1
        )  # Ensure different timestamps (need >1 second for reliable mtime difference)
        latest_path = mgr.create_backup(sample_db_file, label="latest")

        latest = mgr.get_latest_backup()
        assert latest == latest_path

    def test_get_latest_backup_empty(self, temp_backup_dir):
        """Test getting latest backup when none exist."""
        mgr = BackupManager(backup_dir=temp_backup_dir)
        assert mgr.get_latest_backup() is None

    def _make(self, directory, name):
        path = directory / name
        path.write_text("<x/>")
        return path

    def test_prune_keeps_recent_daily_and_monthly(self, temp_backup_dir):
        """Newest N, then one per day, then one per month, per database."""
        mgr = BackupManager(backup_dir=temp_backup_dir)
        now = datetime(2026, 12, 12, 12, 0, 0)
        names = [
            "database_mynvme_pre_a_20261212_100000.xml",  # recent 1
            "database_mynvme_pre_b_20261212_090000.xml",  # recent 2
            "database_mynvme_pre_c_20261212_080000.xml",  # same day: removed
            "database_mynvme_pre_d_20261211_090000.xml",  # newest of its day
            "database_mynvme_pre_e_20261211_080000.xml",  # removed
            "database_mynvme_pre_f_20260915_090000.xml",  # newest of September
            "database_mynvme_pre_g_20260901_090000.xml",  # removed
            "database_local_pre_h_20260101_090000.xml",  # other database: recent
        ]
        for name in names:
            self._make(temp_backup_dir, name)
        with patch.dict(BACKUP_RETENTION, {"keep_recent": 2, "daily_days": 30}):
            plan = mgr.plan_prune(now)
            assert sorted(p.name.split("_")[3] for p in plan) == ["c", "e", "g"]
            assert len(mgr.list_backups()) == 8  # the plan deletes nothing
            assert mgr.prune(now) == plan
        assert len(mgr.list_backups()) == 5

    def test_prune_ignores_folder_backups(self, temp_backup_dir):
        mgr = BackupManager(backup_dir=temp_backup_dir)
        (temp_backup_dir / "folders_mynvme_20200101_000000").mkdir()
        with patch.dict(BACKUP_RETENTION, {"keep_recent": 0}):
            assert mgr.prune() == []
        assert (temp_backup_dir / "folders_mynvme_20200101_000000").is_dir()

    def test_backup_prunes_only_when_auto_is_on(self, temp_backup_dir, sample_db_file):
        mgr = BackupManager(backup_dir=temp_backup_dir)
        old = self._make(temp_backup_dir, "database_unknown_pre_x_20200105_000000.xml")
        older = self._make(temp_backup_dir, "database_unknown_pre_y_20200101_000000.xml")
        with patch.dict(BACKUP_RETENTION, {"keep_recent": 1, "auto": False}):
            mgr.create_backup(sample_db_file)
            assert older.exists()
            with patch.dict(BACKUP_RETENTION, {"auto": True}):
                mgr.create_backup(sample_db_file, label="again")
        assert old.exists() and not older.exists()

    def test_total_backup_size(self, temp_backup_dir, sample_db_file):
        """Test calculating total backup size."""
        mgr = BackupManager(backup_dir=temp_backup_dir)

        mgr.create_backup(sample_db_file)
        mgr.create_backup(sample_db_file)

        total_size = mgr.total_backup_size
        assert total_size > 0

    def test_get_backup_info(self, temp_backup_dir, sample_db_file):
        """Test getting backup info."""
        mgr = BackupManager(backup_dir=temp_backup_dir)
        backup_path = mgr.create_backup(sample_db_file, label="info_test")

        info = mgr.get_backup_info(backup_path)

        assert info["path"] == backup_path
        assert info["size"] > 0
        assert isinstance(info["created"], datetime)

    def test_backup_nonexistent_file(self, temp_backup_dir):
        """Test backing up non-existent file raises error."""
        mgr = BackupManager(backup_dir=temp_backup_dir)

        with pytest.raises(FileNotFoundError):
            mgr.create_backup(Path("/nonexistent/file.xml"))

    def test_backup_mtime_reflects_creation_time(self, temp_backup_dir, sample_db_file):
        """Test that backup file mtime reflects backup creation time, not source mtime.

        Bug fix: shutil.copy2 preserves source mtime, which broke sorting backups
        by creation order. The fix touches the file after copying to update mtime.
        """
        import time

        mgr = BackupManager(backup_dir=temp_backup_dir)

        # Create first backup
        first_backup = mgr.create_backup(sample_db_file, label="first")
        first_mtime = first_backup.stat().st_mtime

        # Wait to ensure different timestamps
        time.sleep(0.1)

        # Create second backup
        second_backup = mgr.create_backup(sample_db_file, label="second")
        second_mtime = second_backup.stat().st_mtime

        # Second backup should have a later mtime
        assert (
            second_mtime > first_mtime
        ), f"Second backup mtime ({second_mtime}) should be > first backup mtime ({first_mtime})"


def test_prune_backups_command_previews_then_deletes(temp_backup_dir):
    from click.testing import CliRunner

    from vdj_manager.cli import cli

    for day in (1, 2, 3):
        (temp_backup_dir / f"database_local_pre_x_2020010{day}_000000.xml").write_text("<x/>")
    manager = BackupManager(backup_dir=temp_backup_dir)
    with (
        patch("vdj_manager.cli.BackupManager", return_value=manager),
        patch.dict(BACKUP_RETENTION, {"keep_recent": 1}),
    ):
        preview = CliRunner().invoke(cli, ["db", "prune-backups"])
        assert "Would delete 2 backups" in preview.output
        assert len(manager.list_backups()) == 3
        applied = CliRunner().invoke(cli, ["db", "prune-backups", "--apply"])
    assert "Deleted 2 backups" in applied.output
    assert [p.name for p in manager.list_backups()] == ["database_local_pre_x_20200103_000000.xml"]
