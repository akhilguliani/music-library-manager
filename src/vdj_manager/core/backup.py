"""Backup management for VDJ databases."""

import logging
import re
import shutil
from datetime import datetime
from pathlib import Path

from ..config import BACKUP_DIR, BACKUP_RETENTION

logger = logging.getLogger(__name__)
_STAMP = re.compile(r"_(\d{8}_\d{6})$")


def _backup_time(path: Path) -> datetime:
    """When a backup was made: the stamp in its name, else its mtime."""
    match = _STAMP.search(path.stem)
    if match:
        try:
            return datetime.strptime(match.group(1), "%Y%m%d_%H%M%S")
        except ValueError:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime)


class BackupManager:
    """Manages timestamped backups of VDJ database files."""

    def __init__(self, backup_dir: Path | None = None):
        self.backup_dir = backup_dir or BACKUP_DIR
        self.backup_dir.mkdir(parents=True, exist_ok=True)

    def create_backup(self, db_path: Path, label: str | None = None) -> Path:
        """Create a timestamped backup of a database file.

        Args:
            db_path: Path to the database file to backup
            label: Optional label to include in backup filename

        Returns:
            Path to the created backup file
        """
        if not db_path.exists():
            raise FileNotFoundError(f"Database file not found: {db_path}")

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        # Create a descriptive backup name
        db_name = db_path.stem
        if "MyNVMe" in str(db_path):
            source_label = "mynvme"
        elif "Application Support" in str(db_path):
            source_label = "local"
        else:
            source_label = "unknown"

        if label:
            backup_name = f"{db_name}_{source_label}_{label}_{timestamp}.xml"
        else:
            backup_name = f"{db_name}_{source_label}_{timestamp}.xml"

        backup_path = self.backup_dir / backup_name
        shutil.copy2(db_path, backup_path)

        # Update mtime to current time so backups sort correctly by creation order
        # (copy2 preserves source mtime, which breaks sorting when creating multiple backups)
        backup_path.touch()

        if BACKUP_RETENTION["auto"]:
            try:
                removed = self.prune()
            except OSError as e:
                logger.warning("Backup pruning failed: %s", e)
            else:
                if removed:
                    logger.info("Pruned %d old backups", len(removed))

        return backup_path

    def list_backups(self, source: str | None = None) -> list[Path]:
        """List all backup files, optionally filtered by source.

        Args:
            source: Filter by source label ('local', 'mynvme', etc.)

        Returns:
            List of backup file paths, sorted by modification time (newest first)
        """
        pattern = "*.xml"
        if source:
            pattern = f"*_{source}_*.xml"

        backups = list(self.backup_dir.glob(pattern))
        return sorted(backups, key=lambda p: p.stat().st_mtime, reverse=True)

    def get_latest_backup(self, source: str | None = None) -> Path | None:
        """Get the most recent backup file.

        Args:
            source: Filter by source label ('local', 'mynvme', etc.)

        Returns:
            Path to the most recent backup, or None if no backups exist
        """
        backups = self.list_backups(source)
        return backups[0] if backups else None

    def restore_backup(self, backup_path: Path, target_path: Path) -> None:
        """Restore a backup to a target location.

        Args:
            backup_path: Path to the backup file
            target_path: Path where to restore the backup
        """
        if not backup_path.exists():
            raise FileNotFoundError(f"Backup file not found: {backup_path}")

        # Create a safety backup of current file before restoring
        if target_path.exists():
            self.create_backup(target_path, label="pre_restore")

        shutil.copy2(backup_path, target_path)

    def plan_prune(self, now: datetime | None = None) -> list[Path]:
        """Backups the retention policy (``config.BACKUP_RETENTION``) would
        delete, oldest last. Per database (local, mynvme, ...) it keeps the
        newest ``keep_recent``, the newest of each day for ``daily_days``
        days, and the newest of each month before that."""
        now = now or datetime.now()
        keep_recent = BACKUP_RETENTION["keep_recent"]
        daily_days = BACKUP_RETENTION["daily_days"]
        by_source: dict[str, list[tuple[datetime, Path]]] = {}
        for path in self.backup_dir.glob("*.xml"):
            parts = path.stem.split("_")
            source = parts[1] if len(parts) > 1 else "unknown"
            by_source.setdefault(source, []).append((_backup_time(path), path))
        remove = []
        for backups in by_source.values():
            backups.sort(reverse=True)
            seen: set[tuple[int, ...]] = set()
            for i, (made, path) in enumerate(backups):
                recent_day = (now - made).days <= daily_days
                slot = (made.year, made.month, made.day) if recent_day else (made.year, made.month)
                if i >= keep_recent and slot in seen:
                    remove.append((made, path))
                seen.add(slot)
        return [path for _, path in sorted(remove, reverse=True)]

    def prune(self, now: datetime | None = None) -> list[Path]:
        """Delete what :meth:`plan_prune` lists; returns the deleted paths."""
        removed = self.plan_prune(now)
        for path in removed:
            path.unlink()
        return removed

    def get_backup_info(self, backup_path: Path) -> dict:
        """Get information about a backup file.

        Args:
            backup_path: Path to the backup file

        Returns:
            Dict with backup metadata
        """
        stat = backup_path.stat()
        name_parts = backup_path.stem.split("_")

        return {
            "path": backup_path,
            "size": stat.st_size,
            "created": datetime.fromtimestamp(stat.st_mtime),
            "source": name_parts[1] if len(name_parts) > 1 else "unknown",
            "label": name_parts[2] if len(name_parts) > 3 else None,
        }

    @property
    def total_backup_size(self) -> int:
        """Calculate total size of all backups in bytes."""
        return sum(f.stat().st_size for f in self.backup_dir.glob("*.xml"))
