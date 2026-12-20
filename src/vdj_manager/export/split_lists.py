"""Split lists: one group of tracks, divided into static VirtualDJ lists.

Each entry of ``config.SPLIT_LISTS`` selects tracks (``select``) and names
the lists they are divided into (``lists``), each under its own root folder:

- by hashtag (``R&B by Mood``): a track joins every list whose hashtags it
  carries, so a sensual and romantic song is in both;
- by Genre (``Zouk by Genre``): a track joins the first list whose pattern
  matches its Genre, or, where the Genre says nothing, its title;
- by theme (``Christmas & Nutcracker``): tracks picked by words in their
  artist, title or file name (``text``), with a list of everything
  (``all``) and lists by words or by felt tempo (``tempo``).

Tracks that fit no list go to the ``rest`` list. Copies of a song are
reduced to the one played most and every list is put in play order. Built
from database fields only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..analysis.audio_features import estimate_felt_tempo
from ..analysis.elements import user2_words
from ..config import SPLIT_LISTS
from ..core.models import Song
from .artist_lists import _folder, fold, folder_prefixes, ordered_list
from .vdj_folders import FolderNode

# Genre values that say nothing about the music.
_NO_GENRE = re.compile(r"^(|other|unknown.*|none|genre|desconhecido|g[eê]nero desconhecido)$")


def _genre(song: Song) -> str:
    genre = fold(song.tags.genre if song.tags else None).strip()
    return "" if _NO_GENRE.match(genre) else genre


@dataclass(frozen=True)
class _Rule:
    """The ``select`` of a split, or one of its ``lists`` (same keys)."""

    name: str
    hashtags: frozenset[str]
    genre: re.Pattern[str] | None
    folder: re.Pattern[str] | None
    title: re.Pattern[str] | None
    not_folders: tuple[str, ...]
    text: re.Pattern[str] | None = None  # artist, title or file name
    not_text: re.Pattern[str] | None = None  # veto on the same text
    not_genre: re.Pattern[str] | None = None  # veto, whatever else matches
    tempo: tuple[float, float] | None = None  # felt BPM range (lists only)
    everything: bool = False  # a list of the whole selection

    @classmethod
    def from_config(cls, spec: dict) -> _Rule:
        def pattern(key: str) -> re.Pattern[str] | None:
            return re.compile(spec[key]) if spec.get(key) else None

        return cls(
            name=spec.get("name", ""),
            hashtags=frozenset(tag.lower() for tag in spec.get("hashtags", ())),
            genre=pattern("genre"),
            folder=pattern("folder"),
            title=pattern("title"),
            not_folders=folder_prefixes(spec.get("not_folders", ())),
            text=pattern("text"),
            not_text=pattern("not_text"),
            not_genre=pattern("not_genre"),
            tempo=tuple(spec["tempo"]) if spec.get("tempo") else None,
            everything=bool(spec.get("all", False)),
        )

    def selects(self, song: Song) -> bool:
        """Any of genre / folder / hashtag / text, unless the track is in ``not_folders``."""
        folder = _folder(song.file_path).rsplit("/", 1)[0] + "/"
        if self.not_folders and folder.startswith(self.not_folders):
            return False
        if self.not_text and self.not_text.search(_text(song)):
            return False
        return bool(
            (self.genre and self.genre.search(_genre(song)))
            or (self.folder and self.folder.search(folder))
            or (self.hashtags & user2_words(song))
            or (self.text and self.text.search(_text(song)))
        )

    def lists(
        self, song: Song, tags: frozenset[str] | set[str], genre: str, bpm: float | None
    ) -> bool:
        """Whether this list takes ``song``: any of its keys, unless ``not_genre``."""
        if self.not_genre and self.not_genre.search(genre):
            return False
        return bool(
            self.everything
            or (self.hashtags & tags)
            or (self.genre and genre and self.genre.search(genre))
            or (self.text and self.text.search(_text(song)))
            or (self.tempo and bpm and self.tempo[0] <= bpm <= self.tempo[1])
        )


def _text(song: Song) -> str:
    """Artist, title and file name, folded, for ``text`` patterns. Not the
    album: "Christmas Extra" and "New Year's Eve Party Mix" hold ordinary songs."""
    tags = song.tags
    parts = [tags.author, tags.title] if tags else []
    name = song.file_path.replace("\\", "/").rsplit("/", 1)[-1]
    return fold(" | ".join([*(p or "" for p in parts), name]))


def _memberships(
    song: Song, lists: list[_Rule], every: bool, bpm: float | None = None
) -> list[int]:
    """Indexes of the lists ``song`` belongs to (at most one unless ``every``).
    ``bpm`` stands in where VirtualDJ has no tempo yet."""
    tags, genre = user2_words(song), _genre(song)
    felt = estimate_felt_tempo(None, song.actual_bpm or bpm)[0]
    found = [i for i, rule in enumerate(lists) if rule.lists(song, tags, genre, felt)]
    if not found and not genre:  # the Genre field says nothing: read the title
        title = fold(song.tags.title if song.tags else None) or fold(
            song.file_path.rsplit("/", 1)[-1]
        )
        found = [i for i, rule in enumerate(lists) if rule.title and rule.title.search(title)]
    return found if every else found[:1]


def build_split(
    tracks: list[tuple[Song, str]], spec: dict, bpms: dict[str, float] | None = None
) -> list[FolderNode]:
    """The lists of one split, in config order, then the ``rest`` list."""
    selection = _Rule.from_config(spec.get("select", {}))
    lists = [_Rule.from_config(s) for s in spec["lists"]]
    every = bool(spec.get("every", False))
    bpms = bpms or {}
    members: list[list[tuple[Song, str]]] = [[] for _ in range(len(lists) + 1)]
    for song, local in tracks:
        if selection.selects(song):
            for i in _memberships(song, lists, every, bpms.get(local)) or [len(lists)]:
                members[i].append((song, local))
    names = [rule.name for rule in lists] + [spec.get("rest", "Other")]
    return [
        ordered_list(name, found, bpms)
        for name, found in zip(names, members, strict=True)
        if name  # "rest": None = no list for the remainder
    ]


def build_splits(
    tracks: list[tuple[Song, str]],
    specs: list[dict] | None = None,
    bpms: dict[str, float] | None = None,
) -> dict[str, list[FolderNode]]:
    """``{root folder name: its lists}`` for every configured split."""
    specs = SPLIT_LISTS if specs is None else specs
    return {spec["root"]: build_split(tracks, spec, bpms) for spec in specs}
