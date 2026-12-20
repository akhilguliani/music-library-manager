"""Shared track selection for analysis commands.

Applies the library-wide skip rules (excluded folders, duration bounds) and
resolves database paths (which may be Windows-style, e.g. ``D:/Main/x.mp3``)
to local files that can be decoded. Database paths are never changed; the
resolved local path is what analysis caches are keyed on (it is the path
that exists on disk, so the cache can validate mtime/size).
"""

from __future__ import annotations

import os
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import PureWindowsPath

from ..config import (
    ANALYSIS_MAX_DURATION_S,
    ANALYSIS_MIN_DURATION_S,
    ANALYSIS_PATH_FALLBACKS,
    ANALYSIS_SKIP_FOLDERS,
    AUDIO_EXTENSIONS,
    DEFAULT_PATH_MAPPINGS,
)
from ..core.models import Song
from ..files.path_remapper import PathRemapper

_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def path_folders(file_path: str) -> list[str]:
    """Return the directory components of a track path (no drive, no filename).

    Handles both POSIX paths and Windows paths with either separator.
    """
    if _DRIVE_RE.match(file_path) or "\\" in file_path:
        parts = list(PureWindowsPath(file_path).parts)
        if parts and _DRIVE_RE.match(parts[0]):
            parts = parts[1:]
    else:
        parts = [p for p in file_path.split("/") if p]
    return parts[:-1]


def top_level_folder(file_path: str) -> str:
    """Return the first folder under the drive/volume root, e.g. ``Main``.

    For macOS ``/Volumes/<name>/...`` paths the volume itself is skipped.
    """
    folders = path_folders(file_path)
    if len(folders) >= 2 and folders[0] == "Volumes":
        folders = folders[2:]
    return folders[0] if folders else "(root)"


def skip_reason(
    song: Song,
    skip_folders: Iterable[str] = ANALYSIS_SKIP_FOLDERS,
    min_duration: float = ANALYSIS_MIN_DURATION_S,
    max_duration: float = ANALYSIS_MAX_DURATION_S,
) -> str | None:
    """Return why ``song`` is excluded from analysis, or None to include it."""
    if song.is_netsearch:
        return "netsearch"
    if song.extension not in AUDIO_EXTENSIONS:
        return "not audio"
    excluded = {f.lower() for f in skip_folders}
    for folder in path_folders(song.file_path):
        if folder.lower() in excluded:
            return f"folder: {folder}"
    length = song.infos.song_length if song.infos else None
    if length is None:
        return "no duration"
    if length < min_duration:
        return "under min duration"
    if length > max_duration:
        return "over max duration"
    return None


class TrackResolver:
    """Map database paths to readable local files."""

    def __init__(self, mappings: dict[str, str] | None = None) -> None:
        if mappings is None:
            mappings = {**ANALYSIS_PATH_FALLBACKS, **DEFAULT_PATH_MAPPINGS}
        self._remapper = PathRemapper(mappings)

    def candidate_path(self, file_path: str) -> str:
        """Where ``file_path`` would be on this machine (it may not exist)."""
        return self._remapper.remap_path(file_path) or file_path

    def local_path(self, file_path: str) -> str | None:
        """Return a local path for ``file_path`` if the file exists, else None."""
        candidate = self.candidate_path(file_path)
        return candidate if os.path.exists(candidate) else None


def select_tracks(
    songs: Iterable[Song],
    resolver: TrackResolver | None = None,
) -> Iterator[tuple[Song, str | None, str | None]]:
    """Yield ``(song, local_path, skip_reason)`` for every song.

    ``skip_reason`` is None for tracks to analyze; ``local_path`` is None when
    the track is skipped or its file cannot be found (reason ``"file missing"``).
    """
    resolver = resolver or TrackResolver()
    for song in songs:
        reason = skip_reason(song)
        if reason:
            yield song, None, reason
            continue
        local = resolver.local_path(song.file_path)
        yield song, local, None if local else "file missing"


def skip_category(reason: str) -> str:
    """Collapse a skip reason to a summary category (``folder: X`` -> folder)."""
    return "folder (excluded)" if reason.startswith("folder:") else reason


def choose_tracks(
    songs: Iterable[Song], resolver: TrackResolver | None = None
) -> tuple[list[tuple[Song, str]], Counter[str]]:
    """Apply the skip rules.

    Returns ``([(song, local_path), ...], skipped_counts_by_category)``.
    """
    candidates: list[tuple[Song, str]] = []
    skipped: Counter[str] = Counter()
    for song, local, reason in select_tracks(songs, resolver):
        if reason or local is None:
            skipped[skip_category(reason or "file missing")] += 1
        else:
            candidates.append((song, local))
    return candidates, skipped


def narrow_tracks(
    candidates: list[tuple[Song, str]],
    sample: int | None = None,
    seed: int = 0,
    limit: int | None = None,
) -> list[tuple[Song, str]]:
    """Optional stratified ``sample`` (across top-level folders), then ``limit``."""
    if sample:
        candidates = stratified_sample(
            candidates, key=lambda c: top_level_folder(c[0].file_path), n=sample, seed=seed
        )
    return candidates[:limit] if limit else candidates


def stratified_sample(items: list, key, n: int, seed: int = 0, min_per_group: int = 2) -> list:
    """Sample ``n`` items spread across groups (e.g. top-level folders).

    Every group gets ``min(min_per_group, group size)`` items first; the rest
    of the budget is allocated in proportion to group size. Deterministic for
    a given ``seed``. Returns all items when ``n >= len(items)``.
    """
    import random

    if n >= len(items):
        return list(items)
    rng = random.Random(seed)
    groups: dict[str, list] = {}
    for item in items:
        groups.setdefault(key(item), []).append(item)
    for members in groups.values():
        rng.shuffle(members)

    take = {g: min(min_per_group, len(m)) for g, m in groups.items()}
    remaining = n - sum(take.values())
    if remaining < 0:  # more groups than budget: largest groups first
        ordered = sorted(groups, key=lambda g: len(groups[g]), reverse=True)
        return [groups[g][0] for g in ordered[:n]]
    spare = {g: len(m) - take[g] for g, m in groups.items()}
    total_spare = sum(spare.values())
    for g in sorted(groups, key=lambda g: spare[g], reverse=True):
        if remaining <= 0 or not total_spare:
            break
        extra = min(spare[g], round(remaining * spare[g] / total_spare))
        take[g] += extra
        remaining -= extra
        total_spare -= spare[g]
    sample = [item for g, members in groups.items() for item in members[: take[g]]]
    return sample[:n]
