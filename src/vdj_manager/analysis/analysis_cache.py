"""SQLite-backed cache for analysis results.

Persists energy, mood, and MIK analysis results across sessions so files
don't need to be re-analyzed when they haven't changed. Results are keyed
by (file_path, analysis_type) and automatically invalidated when the
file's mtime or size changes on disk.
"""

import contextlib
import os
import sqlite3
from datetime import datetime
from pathlib import Path

from ..config import CHECKPOINT_DIR

# Default location alongside other persisted state
DEFAULT_ANALYSIS_CACHE_PATH = Path(CHECKPOINT_DIR).parent / "analysis.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS analysis_results (
    file_path      TEXT    NOT NULL,
    analysis_type  TEXT    NOT NULL,
    mtime          REAL    NOT NULL,
    file_size      INTEGER NOT NULL,
    result_value   TEXT,
    analyzed_at    TEXT    NOT NULL,
    PRIMARY KEY (file_path, analysis_type)
)
"""


class AnalysisCache:
    """Persistent cache of audio analysis results.

    Stores analysis results in a SQLite database so that subsequent runs
    can skip expensive analysis for files that haven't been modified.

    Args:
        db_path: Path to the SQLite database file.
                 Defaults to ``~/.vdj_manager/analysis.db``.
    """

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or DEFAULT_ANALYSIS_CACHE_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        """Create the analysis_results table if it doesn't exist.

        Also runs one-time migrations (e.g. renaming legacy cache keys).
        """
        with self._connect() as conn:
            conn.execute(_SCHEMA)
            # Migrate legacy "mood" keys to "mood:heuristic"
            conn.execute(
                "UPDATE analysis_results SET analysis_type = 'mood:heuristic' "
                "WHERE analysis_type = 'mood'"
            )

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

    def get(self, file_path: str, analysis_type: str) -> str | None:
        """Look up a cached analysis result.

        Returns the cached result value if the file has not been modified
        (same mtime and size), otherwise ``None``.

        Args:
            file_path: Absolute path to the audio file.
            analysis_type: Type of analysis (e.g. "energy", "mood", "mik").

        Returns:
            The result value string, or ``None`` on cache miss.
        """
        try:
            stat = os.stat(file_path)
        except OSError:
            return None

        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM analysis_results " "WHERE file_path = ? AND analysis_type = ?",
                (file_path, analysis_type),
            ).fetchone()

        if row is None:
            return None

        # Invalidate if file changed
        if row["mtime"] != stat.st_mtime or row["file_size"] != stat.st_size:
            return None

        return row["result_value"]

    def put(
        self,
        file_path: str,
        analysis_type: str,
        result_value: str,
    ) -> None:
        """Store an analysis result.

        Overwrites any existing entry for the same ``(file_path, analysis_type)``.

        Args:
            file_path: Absolute path to the audio file.
            analysis_type: Type of analysis (e.g. "energy", "mood", "mik").
            result_value: The analysis result to cache.
        """
        try:
            stat = os.stat(file_path)
        except OSError:
            return  # Can't cache if file doesn't exist

        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO analysis_results
                    (file_path, analysis_type, mtime, file_size,
                     result_value, analyzed_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    file_path,
                    analysis_type,
                    stat.st_mtime,
                    stat.st_size,
                    result_value,
                    datetime.now().isoformat(),
                ),
            )

    def put_batch(self, rows: list[tuple[str, str, str]]) -> int:
        """Store many ``(file_path, analysis_type, result_value)`` rows in one
        transaction. Files that no longer exist are skipped. Returns rows stored.
        """
        now = datetime.now().isoformat()
        values = []
        for file_path, analysis_type, result_value in rows:
            try:
                stat = os.stat(file_path)
            except OSError:
                continue
            values.append(
                (file_path, analysis_type, stat.st_mtime, stat.st_size, result_value, now)
            )
        if values:
            with self._connect() as conn:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO analysis_results
                        (file_path, analysis_type, mtime, file_size,
                         result_value, analyzed_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    values,
                )
        return len(values)

    def get_batch(self, file_paths: list[str], analysis_type: str) -> dict[str, str]:
        """Look up cached results for multiple files.

        Uses a single ``WHERE IN`` query instead of N individual lookups,
        then validates mtime/size against the filesystem.

        Args:
            file_paths: List of absolute file paths.
            analysis_type: Type of analysis.

        Returns:
            Dict mapping file_path → result_value for cache hits only.
        """
        if not file_paths:
            return {}

        hits: dict[str, str] = {}
        placeholders = ",".join("?" * len(file_paths))
        params: list = list(file_paths) + [analysis_type]

        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT file_path, mtime, file_size, result_value "
                f"FROM analysis_results "
                f"WHERE file_path IN ({placeholders}) AND analysis_type = ?",
                params,
            ).fetchall()

        for row in rows:
            fp = row["file_path"]
            try:
                stat = os.stat(fp)
            except OSError:
                continue
            if row["mtime"] != stat.st_mtime or row["file_size"] != stat.st_size:
                continue
            if row["result_value"] is not None:
                hits[fp] = row["result_value"]

        return hits

    def invalidate(self, file_path: str, analysis_type: str | None = None) -> None:
        """Remove cached entries for a file path.

        Args:
            file_path: Absolute path to invalidate.
            analysis_type: If provided, only invalidate this specific type.
                           If ``None``, removes all types for the file.
        """
        with self._connect() as conn:
            if analysis_type is not None:
                conn.execute(
                    "DELETE FROM analysis_results WHERE file_path = ? AND analysis_type = ?",
                    (file_path, analysis_type),
                )
            else:
                conn.execute(
                    "DELETE FROM analysis_results WHERE file_path = ?",
                    (file_path,),
                )

    def invalidate_by_type(self, analysis_type: str) -> int:
        """Remove all cached entries for a specific analysis type.

        Args:
            analysis_type: Exact type to invalidate (e.g. "mood:heuristic").

        Returns:
            Number of entries removed.
        """
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM analysis_results WHERE analysis_type = ?",
                (analysis_type,),
            )
            return cursor.rowcount

    def invalidate_by_type_prefix(self, prefix: str) -> int:
        """Remove all cached entries whose type starts with prefix.

        Useful for invalidating all mood results regardless of model:
        ``invalidate_by_type_prefix("mood:")`` removes both
        ``mood:heuristic`` and ``mood:mtg-jamendo``.

        Args:
            prefix: Type prefix to match (e.g. "mood:").

        Returns:
            Number of entries removed.
        """
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM analysis_results WHERE analysis_type LIKE ?",
                (prefix + "%",),
            )
            return cursor.rowcount

    def clear(self) -> None:
        """Remove all cached analysis results."""
        with self._connect() as conn:
            conn.execute("DELETE FROM analysis_results")

    def stats(self) -> dict:
        """Return cache statistics.

        Returns:
            Dict with ``count`` (number of entries) and
            ``db_size_bytes`` (file size on disk).
        """
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM analysis_results").fetchone()
            count = row["cnt"] if row else 0

        try:
            db_size = self.db_path.stat().st_size
        except OSError:
            db_size = 0

        return {"count": count, "db_size_bytes": db_size}
