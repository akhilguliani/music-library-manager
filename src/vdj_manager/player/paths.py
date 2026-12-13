"""Readable local files for database paths (shared by the whole player)."""

from functools import lru_cache
from typing import Any


@lru_cache(maxsize=1)
def _resolver() -> Any:
    from vdj_manager.analysis.track_filter import TrackResolver

    return TrackResolver()


def media_path(file_path: str) -> str:
    """The local file for a database path (``D:/...`` on the external drive),
    or the path unchanged when it can't be resolved. Callers keep the database
    path for anything that looks the song up (play counts, ratings, cues)."""
    return _resolver().local_path(file_path) or file_path
