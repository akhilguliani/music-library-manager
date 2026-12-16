"""SQLite-backed cache for loudness measurements.

Persists LUFS measurements across sessions so files don't need to be
re-analyzed by ffmpeg when they haven't changed. A measurement belongs to
the file, not to a target: one row per file is used whatever target it was
measured for, and ``gain_db`` is worked out for the target asked for. Rows
are invalidated when the file's mtime or size changes on disk.

The table still has a ``target_lufs`` column and key from when measurements
were stored per target; ``put`` removes a file's other rows.
"""

import contextlib
import os
import sqlite3
from datetime import datetime
from pathlib import Path

from ..config import CHECKPOINT_DIR

# Default location alongside other persisted state
DEFAULT_CACHE_PATH = Path(CHECKPOINT_DIR).parent / "measurements.db"
_LOOKUP_CHUNK = 500  # paths per query in get_batch

_COLUMNS = "file_path, mtime, file_size, integrated_lufs, true_peak, lra, threshold"


def _hit(row: sqlite3.Row, target_lufs: float) -> dict:
    lufs = row["integrated_lufs"]
    return {
        "integrated_lufs": lufs,
        "true_peak": row["true_peak"],
        "lra": row["lra"],
        "threshold": row["threshold"],
        "gain_db": round(target_lufs - lufs, 2) if lufs is not None else None,
    }


_SCHEMA = """
CREATE TABLE IF NOT EXISTS measurements (
    file_path   TEXT    NOT NULL,
    target_lufs REAL    NOT NULL,
    mtime       REAL    NOT NULL,
    file_size   INTEGER NOT NULL,
    integrated_lufs REAL,
    true_peak   REAL,
    lra         REAL,
    threshold   REAL,
    gain_db     REAL,
    measured_at TEXT    NOT NULL,
    PRIMARY KEY (file_path, target_lufs)
)
"""


class MeasurementCache:
    """Persistent cache of LUFS loudness measurements.

    Stores measurements in a SQLite database so that subsequent runs
    can skip ffmpeg for files that haven't been modified.

    Args:
        db_path: Path to the SQLite database file.
                 Defaults to ``~/.vdj_manager/measurements.db``.
    """

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or DEFAULT_CACHE_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        """Create the measurements table if it doesn't exist."""
        with self._connect() as conn:
            conn.execute(_SCHEMA)

    @contextlib.contextmanager
    def _connect(self):
        """Open a connection with WAL mode, auto-close on exit.

        Using a contextmanager ensures the connection is always closed,
        preventing file descriptor leaks in long-running ProcessPoolExecutor
        workers that process thousands of files.
        """
        conn = sqlite3.connect(str(self.db_path), timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get(self, file_path: str, target_lufs: float) -> dict | None:
        """Look up a cached measurement.

        Returns the cached result dict if the file has not been modified
        (same mtime and size), otherwise ``None``.

        Args:
            file_path: Absolute path to the audio file.
            target_lufs: The target ``gain_db`` is worked out for.

        Returns:
            A dict with keys ``integrated_lufs``, ``true_peak``, ``lra``,
            ``threshold``, ``gain_db``; or ``None`` on cache miss.
        """
        try:
            stat = os.stat(file_path)
        except OSError:
            return None

        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM measurements WHERE file_path = ? "
                "ORDER BY measured_at DESC",
                (file_path,),
            ).fetchall()

        for row in rows:  # newest first; a row from before the file changed is stale
            if row["mtime"] == stat.st_mtime and row["file_size"] == stat.st_size:
                return _hit(row, target_lufs)
        return None

    def put(
        self,
        file_path: str,
        target_lufs: float,
        result: dict,
    ) -> None:
        """Store a measurement result.

        Replaces every existing entry for the file.

        Args:
            file_path: Absolute path to the audio file.
            target_lufs: The target LUFS the measurement was made against.
            result: Dict containing measurement data. Expected keys:
                    ``integrated_lufs``, ``gain_db``, and optionally
                    ``true_peak``, ``lra``, ``threshold``.
        """
        try:
            stat = os.stat(file_path)
        except OSError:
            return  # Can't cache if file doesn't exist

        with self._connect() as conn:
            conn.execute("DELETE FROM measurements WHERE file_path = ?", (file_path,))
            conn.execute(
                """
                INSERT OR REPLACE INTO measurements
                    (file_path, target_lufs, mtime, file_size,
                     integrated_lufs, true_peak, lra, threshold,
                     gain_db, measured_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    file_path,
                    target_lufs,
                    stat.st_mtime,
                    stat.st_size,
                    result.get("integrated_lufs"),
                    result.get("true_peak"),
                    result.get("lra"),
                    result.get("threshold"),
                    result.get("gain_db"),
                    datetime.now().isoformat(),
                ),
            )

    def get_batch(self, file_paths: list[str], target_lufs: float) -> dict[str, dict]:
        """Look up cached measurements for multiple files.

        Uses ``WHERE IN`` queries instead of N individual lookups,
        then validates mtime/size against the filesystem.

        Args:
            file_paths: List of absolute file paths.
            target_lufs: The target ``gain_db`` is worked out for.

        Returns:
            Dict mapping file_path → result dict for cache hits only.
        """
        if not file_paths:
            return {}

        hits: dict[str, dict] = {}
        rows: list = []
        with self._connect() as conn:
            # Chunked: SQLite caps the number of variables in one statement
            for start in range(0, len(file_paths), _LOOKUP_CHUNK):
                chunk = file_paths[start : start + _LOOKUP_CHUNK]
                placeholders = ",".join("?" * len(chunk))
                rows += conn.execute(
                    f"SELECT {_COLUMNS} FROM measurements "
                    f"WHERE file_path IN ({placeholders}) ORDER BY measured_at",
                    chunk,
                ).fetchall()

        stats: dict[str, os.stat_result | None] = {}
        for row in rows:  # oldest first, so a file's newest valid row wins
            fp = row["file_path"]
            if fp not in stats:
                try:
                    stats[fp] = os.stat(fp)
                except OSError:
                    stats[fp] = None
            stat = stats[fp]
            if stat and row["mtime"] == stat.st_mtime and row["file_size"] == stat.st_size:
                hits[fp] = _hit(row, target_lufs)

        return hits

    def invalidate(self, file_path: str) -> None:
        """Remove all cached entries for a file path.

        Args:
            file_path: Absolute path to invalidate.
        """
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM measurements WHERE file_path = ?",
                (file_path,),
            )

    def clear(self) -> None:
        """Remove all cached measurements."""
        with self._connect() as conn:
            conn.execute("DELETE FROM measurements")

    def stats(self) -> dict:
        """Return cache statistics.

        Returns:
            Dict with ``count`` (number of entries) and
            ``db_size_bytes`` (file size on disk).
        """
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM measurements").fetchone()
            count = row["cnt"] if row else 0

        try:
            db_size = self.db_path.stat().st_size
        except OSError:
            db_size = 0

        return {"count": count, "db_size_bytes": db_size}
