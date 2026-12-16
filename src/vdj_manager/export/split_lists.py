"""Split lists: one group of tracks, divided into static VirtualDJ lists.

Each entry of ``config.SPLIT_LISTS`` selects tracks (``select``) and names
the lists they are divided into (``lists``), each under its own root folder:

- by hashtag (``R&B by Mood``): a track joins every list whose hashtags it
  carries, so a sensual and romantic song is in both;
- by Genre (``Zouk by Genre``): a track joins the first list whose pattern
  matches its Genre, or, where the Genre says nothing, its title.

Tracks that fit no list go to the ``rest`` list. Copies of a song are
reduced to the one played most and every list is put in play order. Built
from database fields only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..config import SPLIT_LISTS
from ..core.models import Song
from .artist_lists import _drop_copies, _folder, fold
from .play_paths import PathTrack, order_path
from .vdj_folders import FolderNode

# Genre values that say nothing about the music.
_NO_GENRE = re.compile(r"^(|other|unknown.*|none|genre|desconhecido|g[eê]nero desconhecido)$")


def _pattern(text: str | None) -> re.Pattern[str] | None:
    return re.compile(text) if text else None


def _hashtags(song: Song) -> set[str]:
    return set(fold(song.tags.user2 if song.tags else None).split())


def _genre(song: Song) -> str:
    genre = fold(song.tags.genre if song.tags else None).strip()
    return "" if _NO_GENRE.match(genre) else genre


@dataclass(frozen=True)
class Selection:
    """Which tracks a split covers: any of genre / folder / hashtag, minus ``not_folders``."""

    genre: re.Pattern[str] | None
    folder: re.Pattern[str] | None
    hashtags: frozenset[str]
    not_folders: tuple[str, ...]

    @classmethod
    def from_config(cls, spec: dict) -> Selection:
        return cls(
            genre=_pattern(spec.get("genre")),
            folder=_pattern(spec.get("folder")),
            hashtags=frozenset(fold(tag) for tag in spec.get("hashtags", ())),
            not_folders=tuple(_folder(f).rstrip("/") + "/" for f in spec.get("not_folders", ())),
        )

    def matches(self, song: Song) -> bool:
        folder = _folder(song.file_path).rsplit("/", 1)[0] + "/"
        if self.not_folders and folder.startswith(self.not_folders):
            return False
        return bool(
            (self.genre and self.genre.search(_genre(song)))
            or (self.folder and self.folder.search(folder))
            or (self.hashtags & _hashtags(song))
        )


@dataclass(frozen=True)
class SplitList:
    """One list of a split: hashtags (any of them) or Genre / title patterns."""

    name: str
    hashtags: frozenset[str]
    genre: re.Pattern[str] | None
    title: re.Pattern[str] | None

    @classmethod
    def from_config(cls, spec: dict) -> SplitList:
        return cls(
            name=spec["name"],
            hashtags=frozenset(fold(tag) for tag in spec.get("hashtags", ())),
            genre=_pattern(spec.get("genre")),
            title=_pattern(spec.get("title")),
        )


def _memberships(song: Song, lists: list[SplitList], every: bool) -> list[int]:
    """Indexes of the lists ``song`` belongs to (at most one unless ``every``)."""
    tags, genre = _hashtags(song), _genre(song)
    title = fold(song.tags.title if song.tags else None) or fold(song.file_path.rsplit("/", 1)[-1])
    found = [
        i
        for i, rule in enumerate(lists)
        if (rule.hashtags & tags) or (rule.genre and genre and rule.genre.search(genre))
    ]
    if not found and not genre:  # the Genre field says nothing: read the title
        found = [i for i, rule in enumerate(lists) if rule.title and rule.title.search(title)]
    return found if every else found[:1]


def build_split(
    tracks: list[tuple[Song, str]], spec: dict, bpms: dict[str, float] | None = None
) -> list[FolderNode]:
    """The lists of one split, in config order, then the ``rest`` list."""
    bpms = bpms or {}
    selection = Selection.from_config(spec.get("select", {}))
    lists = [SplitList.from_config(s) for s in spec["lists"]]
    members: list[list[tuple[Song, str]]] = [[] for _ in range(len(lists) + 1)]
    for song, local in tracks:
        if selection.matches(song):
            found = _memberships(song, lists, bool(spec.get("every", False)))
            for i in found or [len(lists)]:
                members[i].append((song, local))
    names = [rule.name for rule in lists] + [spec.get("rest", "Other")]
    return [
        FolderNode(
            name,
            songs=order_path(
                [PathTrack.from_song(s, loc, bpms.get(loc)) for s, loc in _drop_copies(found)]
            ),
        )
        for name, found in zip(names, members, strict=True)
    ]


def build_splits(
    tracks: list[tuple[Song, str]],
    specs: list[dict] | None = None,
    bpms: dict[str, float] | None = None,
) -> dict[str, list[FolderNode]]:
    """``{root folder name: its lists}`` for every configured split."""
    specs = SPLIT_LISTS if specs is None else specs
    return {spec["root"]: build_split(tracks, spec, bpms) for spec in specs}
