"""Version history of every tag the tool writes (``~/.vdj_manager/tags.db``).

Kept separate from the analysis cache so clearing caches never loses it.

Tables:

``calibrations``
    Calibration snapshots keyed by (vocabulary version, features version,
    model-set fingerprint): a calibration is only reused for the same key.
``runs``
    One row per applied run: vocabulary family/version, features version,
    model list, calibration, strictness and database.
``events``
    Every tag added or removed per track per run, with score and reason.
``owned``
    Tags each vocabulary family currently owns on each track (with the run
    and score that last confirmed them). A family only ever removes its own
    tags, so dance runs never touch element tags (and vice versa) and
    hand-typed tags are never removed.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import TAG_HISTORY_DB

_SCHEMA = """
CREATE TABLE IF NOT EXISTS calibrations (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    vocab_version    TEXT NOT NULL,
    features_version TEXT NOT NULL,
    models_fp        TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    n_tracks         INTEGER NOT NULL,
    data             TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at       TEXT NOT NULL,
    vocab            TEXT NOT NULL,
    vocab_version    TEXT NOT NULL,
    features_version TEXT NOT NULL,
    models           TEXT NOT NULL,
    calibration_id   INTEGER REFERENCES calibrations(id),
    strictness       REAL NOT NULL,
    db_path          TEXT,
    params           TEXT
);
CREATE TABLE IF NOT EXISTS events (
    run_id    INTEGER NOT NULL REFERENCES runs(id),
    vocab     TEXT NOT NULL,
    file_path TEXT NOT NULL,
    tag       TEXT NOT NULL,
    action    TEXT NOT NULL CHECK (action IN ('add', 'remove')),
    score     REAL,
    reason    TEXT
);
CREATE INDEX IF NOT EXISTS events_by_file ON events(file_path, vocab);
CREATE TABLE IF NOT EXISTS owned (
    vocab     TEXT NOT NULL,
    file_path TEXT NOT NULL,
    tag       TEXT NOT NULL,
    run_id    INTEGER NOT NULL REFERENCES runs(id),
    score     REAL,
    PRIMARY KEY (vocab, file_path, tag)
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def sqlite_connection(db_path: Path) -> Iterator[sqlite3.Connection]:
    """One transaction on ``db_path``; the connection is always closed
    (``with conn`` alone only commits)."""
    conn = sqlite3.connect(db_path, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def open_store(db_path: Path, schema: str) -> None:
    """Create the parent folder and the schema (WAL journal)."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite_connection(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(schema)


class TagHistory:
    """SQLite-backed tag version history."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else TAG_HISTORY_DB
        open_store(self.db_path, _SCHEMA)
        with self._connect() as conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
            if "params" not in columns:  # databases created before run params
                conn.execute("ALTER TABLE runs ADD COLUMN params TEXT")

    def _connect(self):
        return sqlite_connection(self.db_path)

    def _in_chunks(self, conn, sql: str, paths: list[str], *params) -> Iterator[sqlite3.Row]:
        for i in range(0, len(paths), 500):
            chunk = paths[i : i + 500]
            yield from conn.execute(sql.format(marks=",".join("?" * len(chunk))), [*params, *chunk])

    # -- calibrations ------------------------------------------------------

    def save_calibration(self, key: tuple[str, str, str], n_tracks: int, data: dict) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO calibrations (vocab_version, features_version, models_fp, "
                "created_at, n_tracks, data) VALUES (?, ?, ?, ?, ?, ?)",
                (*key, _now(), n_tracks, json.dumps(data, separators=(",", ":"))),
            )
            return int(cur.lastrowid or 0)

    def latest_calibration(self, key: tuple[str, str, str]) -> tuple[int, dict] | None:
        """Newest calibration for exactly this (vocab, features, models) key."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, data FROM calibrations WHERE vocab_version = ? AND "
                "features_version = ? AND models_fp = ? ORDER BY id DESC LIMIT 1",
                key,
            ).fetchone()
        return (int(row["id"]), json.loads(row["data"])) if row else None

    # -- runs ----------------------------------------------------------------

    def start_run(
        self,
        *,
        vocab: str,
        vocab_version: str,
        features_version: str,
        models: list[str],
        calibration_id: int | None,
        strictness: float,
        db_path: str | None,
        params: dict[str, Any] | None = None,
    ) -> int:
        """Open a run; ``params`` holds family-specific settings (JSON)."""
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO runs (started_at, vocab, vocab_version, features_version, models, "
                "calibration_id, strictness, db_path, params) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _now(),
                    vocab,
                    vocab_version,
                    features_version,
                    json.dumps(models),
                    calibration_id,
                    strictness,
                    db_path,
                    json.dumps(params) if params else None,
                ),
            )
            return int(cur.lastrowid or 0)

    def runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,))
            return [dict(r) for r in rows]

    # -- ownership and events ----------------------------------------------

    def owned_tags(self, vocab: str, file_paths: list[str]) -> dict[str, set[str]]:
        """Tags ``vocab`` owns on each track."""
        out: dict[str, set[str]] = {p: set() for p in file_paths}
        with self._connect() as conn:
            sql = "SELECT file_path, tag FROM owned WHERE vocab = ? AND file_path IN ({marks})"
            for row in self._in_chunks(conn, sql, file_paths, vocab):
                out[row["file_path"]].add(row["tag"])
        return out

    def tracks_with_history(self, vocab: str, file_paths: list[str]) -> set[str]:
        """Tracks that already had a run for ``vocab`` (legacy cleanup done)."""
        with self._connect() as conn:
            sql = "SELECT DISTINCT file_path FROM events WHERE vocab = ? AND file_path IN ({marks})"
            return {row["file_path"] for row in self._in_chunks(conn, sql, file_paths, vocab)}

    def record_changes(
        self,
        run_id: int,
        vocab: str,
        changes: list[tuple[str, list[str], dict[str, str], list[str], dict[str, float]]],
    ) -> None:
        """Record applied changes and update ownership.

        Each change: ``(file_path, added, removed {tag: reason}, kept_owned,
        scores {tag-without-#: score})``.
        """
        events: list[tuple] = []
        deletes: list[tuple] = []
        upserts: list[tuple] = []
        for path, added, removed, kept, scores in changes:
            for tag, reason in removed.items():
                events.append((run_id, vocab, path, tag, "remove", None, reason))
                deletes.append((vocab, path, tag))
            for tag in added:
                score = scores.get(tag.lstrip("#"))
                events.append((run_id, vocab, path, tag, "add", score, None))
                upserts.append((vocab, path, tag, run_id, score))
            for tag in kept:
                upserts.append((vocab, path, tag, run_id, scores.get(tag.lstrip("#"))))
        with self._connect() as conn:
            conn.executemany("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?)", events)
            conn.executemany(
                "DELETE FROM owned WHERE vocab = ? AND file_path = ? AND tag = ?", deletes
            )
            conn.executemany("INSERT OR REPLACE INTO owned VALUES (?, ?, ?, ?, ?)", upserts)

    def remap_path(self, old: str, new: str) -> None:
        """Follow a database path rename (``files remap``, ``files replaced``).

        Where ``new`` already owns a tag (both entries were tagged), its own
        row stays and the old one goes.
        """
        with self._connect() as conn:
            conn.execute("UPDATE events SET file_path = ? WHERE file_path = ?", (new, old))
            conn.execute("UPDATE OR IGNORE owned SET file_path = ? WHERE file_path = ?", (new, old))
            conn.execute("DELETE FROM owned WHERE file_path = ?", (old,))

    def track_history(self, file_path: str) -> list[dict[str, Any]]:
        """Every recorded event for one track, oldest first."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT e.*, r.started_at, r.vocab_version, r.features_version, r.models "
                "FROM events e JOIN runs r ON r.id = e.run_id WHERE e.file_path = ? "
                "ORDER BY e.run_id, e.rowid",
                (file_path,),
            )
            return [dict(r) for r in rows]
