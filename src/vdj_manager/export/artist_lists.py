"""Curated artist playlists: static VirtualDJ lists built from artist names.

Each list in ``config.ARTIST_LISTS`` names artists (and optionally Genre
values and database folders). A track goes into the first list it matches,
copies of a song are reduced to the one played most, and every list is put
in play order (:func:`play_paths.order_path`). Built from database fields
only; nothing is read from the audio files.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PureWindowsPath

from ..config import ARTIST_LISTS
from ..core.models import Song
from ..metadata.matching import query_from_song
from .play_paths import PathTrack, order_path
from .vdj_folders import FolderNode

_JOINERS = r"['\- ]?"  # between the parts of a name


def fold(text: str | None) -> str:
    """Lower case without accents (``Joé Dwèt Filé`` -> ``joe dwet file``)."""
    decomposed = unicodedata.normalize("NFD", text or "")
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn").lower()


@dataclass(frozen=True)
class ArtistList:
    """One playlist rule (see ``config.ARTIST_LISTS`` for the fields)."""

    name: str
    artists: re.Pattern[str] | None
    in_title: bool
    genres: frozenset[str]
    folders: tuple[str, ...]

    @classmethod
    def from_config(cls, spec: dict) -> ArtistList:
        names = sorted({fold(a) for a in spec.get("artists", ())}, key=len, reverse=True)
        # Whole names only: "rema" must not match "Kremal" or "Rema2".
        pattern = (
            re.compile(r"(?<![a-z0-9])(?:" + "|".join(map(_name_pattern, names)) + r")(?![a-z0-9])")
            if names
            else None
        )
        return cls(
            name=spec["name"],
            artists=pattern,
            in_title=bool(spec.get("in_title", False)),
            genres=frozenset(fold(g) for g in spec.get("genres", ())),
            folders=folder_prefixes(spec.get("folders", ())),
        )

    def matches(self, song: Song) -> bool:
        tags = song.tags
        artist = fold(tags.author if tags else None)
        # Untagged files usually carry "Artist - Title" in the file name.
        credit = artist or fold(PureWindowsPath(song.file_path).stem)
        if self.artists:
            text = f"{credit} | {fold(tags.title)}" if self.in_title and tags else credit
            if self.artists.search(text):
                return True
        if self.genres and tags and fold(tags.genre).strip() in self.genres:
            return True
        return bool(self.folders) and _folder(song.file_path).startswith(self.folders)


def _name_pattern(name: str) -> str:
    """One spelling covers the others: ``P-Square`` also finds ``P Square``,
    ``PSquare``; ``Shy'm`` also finds ``Shym``."""
    return _JOINERS.join(re.escape(part) for part in re.split(r"['\- ]+", name) if part)


def _folder(path: str) -> str:
    return fold(path.replace("\\", "/"))


def _song_key(song: Song) -> tuple[str, str]:
    """Artist + title, read from the file name where a tag is missing, so an
    untagged "Tayc - Lova.mp3" is the same song as its tagged copy."""
    query = query_from_song(song)
    return fold(query.artist), re.sub(r"[^a-z0-9]", "", fold(query.title))


def _drop_copies(tracks: list[tuple[Song, str]]) -> list[tuple[Song, str]]:
    """One entry per artist + title: the copy played most, then with most cues."""
    best: dict[tuple[str, str], tuple[tuple[int, int], Song, str]] = {}
    for song, local in tracks:
        plays = (song.infos.play_count or 0) if song.infos else 0
        rank = (plays, len(song.pois))
        key = _song_key(song)
        if key not in best or rank > best[key][0]:
            best[key] = (rank, song, local)
    return [(song, local) for _, song, local in best.values()]


def build_lists(
    tracks: list[tuple[Song, str]],
    specs: list[dict] | None = None,
    bpms: dict[str, float] | None = None,
) -> list[FolderNode]:
    """One static, ordered list per rule; a track joins the first rule it
    matches. ``bpms`` (local path -> BPM) fills in for unscanned tracks."""
    bpms = bpms or {}
    rules = [ArtistList.from_config(s) for s in (ARTIST_LISTS if specs is None else specs)]
    members: list[list[tuple[Song, str]]] = [[] for _ in rules]
    for song, local in tracks:
        first = next((i for i, rule in enumerate(rules) if rule.matches(song)), None)
        if first is not None:
            members[first].append((song, local))
    return [
        ordered_list(rule.name, found, bpms) for rule, found in zip(rules, members, strict=True)
    ]


def folder_prefixes(folders: Iterable[str]) -> tuple[str, ...]:
    """Configured folders as ``startswith`` prefixes of a ``_folder()``ed path."""
    return tuple(_folder(f).rstrip("/") + "/" for f in folders)


def ordered_list(name: str, tracks: list[tuple[Song, str]], bpms: dict[str, float]) -> FolderNode:
    """A static list of ``tracks``: copies reduced to one, in play order."""
    return FolderNode(
        name,
        songs=order_path(
            [PathTrack.from_song(s, loc, bpms.get(loc)) for s, loc in _drop_copies(tracks)]
        ),
    )
