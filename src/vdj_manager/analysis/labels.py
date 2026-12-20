"""User labels for fine-tuning models (``~/.vdj_manager/labels.db``).

Generic: a :class:`LabelTask` is a question with a fixed set of answer
options (e.g. "Which element?" -> earth / water / fire / wind / none, or
"Is this #sensual?" -> yes / no) and an ordered queue of tracks. Answers
are the user's ground truth, so they live in their own database (never
cleared with the caches) and are keyed by the VirtualDJ database path,
like the tag history.

Consumers read answers by task: e.g. the element model uses them as seeds
and negatives. Queues are built by :mod:`.label_queues`.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..config import LABELS_DB
from .tag_history import _now, open_store, sqlite_connection

SKIP = "skip"  # answer value meaning "seen, can't tell"; ignored by consumers

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    name TEXT PRIMARY KEY,
    question TEXT NOT NULL,
    options TEXT NOT NULL,
    source TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS queue (
    task TEXT NOT NULL,
    pos INTEGER NOT NULL,
    file_path TEXT NOT NULL,
    hint TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (task, pos)
);
CREATE TABLE IF NOT EXISTS answers (
    task TEXT NOT NULL,
    file_path TEXT NOT NULL,
    value TEXT NOT NULL,
    answered_at TEXT NOT NULL,
    PRIMARY KEY (task, file_path)
);
"""


@dataclass(frozen=True)
class LabelOption:
    value: str  # stored answer, e.g. "water"
    text: str  # button text, e.g. "Water"
    key: str  # keyboard shortcut, e.g. "2"


@dataclass(frozen=True)
class QueueItem:
    file_path: str  # VirtualDJ database path
    hint: str = ""  # context shown while labeling (e.g. "your list: Gale; model: water")


@dataclass
class LabelTask:
    name: str
    question: str
    options: list[LabelOption]
    source: dict[str, Any] = field(default_factory=dict)  # how the queue was built
    created_at: str = ""

    def option_values(self) -> list[str]:
        return [o.value for o in self.options]


def make_options(values: list[str]) -> list[LabelOption]:
    """Options with number keys 1..9 then letters; text from the value."""
    keys = "123456789abcdefghijklmnopqrtuvwxyz"  # 's' is reserved for skip
    if len(values) > len(keys):
        raise ValueError(f"At most {len(keys)} options")
    return [
        LabelOption(v, v.replace("-", " ").replace("_", " ").title(), keys[i])
        for i, v in enumerate(values)
    ]


def norm_tag(tag: str) -> str:
    """``"Tribal"`` / ``"#Tribal"`` -> ``"#tribal"`` (how tags are compared)."""
    return f"#{tag.lstrip('#').lower()}"


class LabelStore:
    """SQLite-backed label tasks, queues and answers."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else LABELS_DB
        open_store(self.db_path, _SCHEMA)

    def _connect(self):
        return sqlite_connection(self.db_path)

    # -- tasks ---------------------------------------------------------------

    def create_task(self, task: LabelTask, queue: list[QueueItem]) -> None:
        """Create a task with its queue (fails if the name exists)."""
        values = task.option_values()
        if len(set(values)) != len(values) or SKIP in values:
            raise ValueError(f"Option values must be unique and not {SKIP!r}")
        with self._connect() as conn:
            if conn.execute("SELECT 1 FROM tasks WHERE name = ?", (task.name,)).fetchone():
                raise ValueError(f"Label task {task.name!r} already exists")
            conn.execute(
                "INSERT INTO tasks (name, question, options, source, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    task.name,
                    task.question,
                    json.dumps([asdict(o) for o in task.options]),
                    json.dumps(task.source),
                    task.created_at or _now(),
                ),
            )
            self._write_queue(conn, task.name, queue)

    @staticmethod
    def _write_queue(conn, name: str, items: list[QueueItem]) -> None:
        seen: set[str] = set()
        rows: list[tuple[str, int, str, str]] = []
        for item in items:
            if item.file_path in seen:
                continue
            seen.add(item.file_path)
            rows.append((name, len(rows), item.file_path, item.hint))
        conn.executemany("INSERT INTO queue (task, pos, file_path, hint) VALUES (?, ?, ?, ?)", rows)

    def tasks(self) -> list[LabelTask]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM tasks ORDER BY created_at, name").fetchall()
        return [self._task(r) for r in rows]

    def task(self, name: str) -> LabelTask | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE name = ?", (name,)).fetchone()
        return self._task(row) if row else None

    @staticmethod
    def _task(row) -> LabelTask:
        return LabelTask(
            row["name"],
            row["question"],
            [LabelOption(**o) for o in json.loads(row["options"])],
            json.loads(row["source"]),
            row["created_at"],
        )

    def delete_task(self, name: str) -> None:
        with self._connect() as conn:
            for table, column in (("tasks", "name"), ("queue", "task"), ("answers", "task")):
                conn.execute(f"DELETE FROM {table} WHERE {column} = ?", (name,))

    # -- queue and answers -----------------------------------------------------

    def queue(self, name: str) -> list[QueueItem]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT file_path, hint FROM queue WHERE task = ? ORDER BY pos", (name,)
            ).fetchall()
        return [QueueItem(r["file_path"], r["hint"]) for r in rows]

    def answer(self, name: str, file_path: str, value: str) -> None:
        """Record (or replace) the answer for one track."""
        with self._connect() as conn:
            row = conn.execute("SELECT options FROM tasks WHERE name = ?", (name,)).fetchone()
            if row is None:
                raise ValueError(f"No label task {name!r}")
            if value != SKIP and value not in {o["value"] for o in json.loads(row["options"])}:
                raise ValueError(f"{value!r} is not an option of {name!r}")
            conn.execute(
                "INSERT INTO answers (task, file_path, value, answered_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(task, file_path) DO UPDATE SET value = excluded.value, "
                "answered_at = excluded.answered_at",
                (name, file_path, value, _now()),
            )

    def answers(self, name: str, include_skips: bool = False) -> dict[str, str]:
        """file_path -> answer value for one task."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT file_path, value FROM answers WHERE task = ?", (name,)
            ).fetchall()
        return {r[0]: r[1] for r in rows if include_skips or r[1] != SKIP}

    def answers_by_source(self, kind: str) -> dict[str, str]:
        """Answers of every task whose source kind is ``kind`` (newest task wins)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT a.file_path, a.value FROM answers a JOIN tasks t ON t.name = a.task "
                "WHERE json_extract(t.source, '$.kind') = ? AND a.value != ? "
                "ORDER BY t.created_at, t.name",
                (kind, SKIP),
            ).fetchall()
        return {r["file_path"]: r["value"] for r in rows}  # later tasks override

    def answers_by_tag(self, kind: str = "hashtag") -> dict[str, dict[str, str]]:
        """``{"#tag": {file_path: answer}}`` over tasks of ``kind`` whose source
        names a ``tag`` (newest task wins), in one query."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT json_extract(t.source, '$.tag') AS tag, a.file_path, a.value "
                "FROM answers a JOIN tasks t ON t.name = a.task "
                "WHERE json_extract(t.source, '$.kind') = ? AND a.value != ? "
                "AND json_extract(t.source, '$.tag') IS NOT NULL ORDER BY t.created_at, t.name",
                (kind, SKIP),
            ).fetchall()
        out: dict[str, dict[str, str]] = {}
        for r in rows:
            out.setdefault(norm_tag(r["tag"]), {})[r["file_path"]] = r["value"]
        return out

    def progress(self) -> dict[str, tuple[int, int]]:
        """``{task: (answered incl. skips, queued)}`` for every task."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT q.task, COUNT(a.file_path), COUNT(*) FROM queue q LEFT JOIN answers a "
                "ON a.task = q.task AND a.file_path = q.file_path GROUP BY q.task"
            ).fetchall()
        return {r[0]: (r[1], r[2]) for r in rows}

    def remap_path(self, old: str, new: str) -> None:
        """Follow a database path rename (``files remap``)."""
        with self._connect() as conn:
            conn.execute("UPDATE queue SET file_path = ? WHERE file_path = ?", (new, old))
            # An answer already given for ``new`` stays; the old one goes.
            conn.execute(
                "UPDATE OR IGNORE answers SET file_path = ? WHERE file_path = ?", (new, old)
            )
            conn.execute("DELETE FROM answers WHERE file_path = ?", (old,))
