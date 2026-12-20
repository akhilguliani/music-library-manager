"""Replaced files: a track's file was swapped for another one (mp3 -> flac).

VirtualDJ adds the new file as a new entry and keeps the old entry, now
pointing at a file that is gone, with everything the track had collected:
hashtags, energy, play history. ``find_replacements`` pairs the two and
``carry_over`` moves what the old entry holds to the new one; the caller
then removes the old entry and renames the path in the tag history and the
labels. Nothing here touches a file.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import PureWindowsPath

from ..core.database import VDJDatabase
from ..core.models import Song

# The same recording in another format differs by encoder padding only.
MAX_LENGTH_DIFF_S = 2.0
_TRACK_NUMBER = re.compile(r"^\d{1,4}\s*[-.]\s*")
# Tags the old entry may hold that VirtualDJ does not read from the new file.
_TAGS = (("User2", "user2"), ("Grouping", "grouping"), ("Rating", "rating"), ("Color", "color"))


@dataclass(frozen=True)
class Replacement:
    old: Song  # its file is gone
    new: Song  # the file that took its place


def _name(file_path: str) -> str:
    """File name without extension and leading track number, for comparing."""
    stem = unicodedata.normalize("NFC", PureWindowsPath(file_path).stem)
    return _TRACK_NUMBER.sub("", stem).casefold().strip()


def _folder(file_path: str) -> str:
    return str(PureWindowsPath(file_path).parent).casefold()


def _length(song: Song) -> float | None:
    return song.infos.song_length if song.infos else None


def find_replacements(
    songs: Iterable[Song], local_path: Callable[[str], str | None]
) -> tuple[list[Replacement], list[Song]]:
    """``(replacements, unresolved)``.

    An entry whose file is gone is replaced by the one entry in the same
    folder with the same name (track number and extension aside) whose file
    exists, provided the lengths agree where both are known. ``unresolved``
    are gone files with a different length or several candidates (of several,
    the only one in another format is taken): left alone.
    ``local_path(database path)`` returns the readable file or None; entries
    on a drive that is not mounted must not be passed in.
    """
    present: dict[tuple[str, str], list[Song]] = defaultdict(list)
    gone: list[Song] = []
    for song in songs:
        if song.is_netsearch:
            continue
        if local_path(song.file_path):
            present[(_folder(song.file_path), _name(song.file_path))].append(song)
        else:
            gone.append(song)
    found, unresolved = [], []
    for old in gone:
        candidates = present.get((_folder(old.file_path), _name(old.file_path)), [])
        if not candidates:
            continue  # simply missing: not this module's business
        if len(candidates) > 1:
            # A renamed copy next to the new format: the new format is the replacement.
            candidates = [c for c in candidates if c.extension != old.extension]
        a, b = _length(old), _length(candidates[0]) if candidates else None
        same_length = a is None or b is None or abs(a - b) <= MAX_LENGTH_DIFF_S
        if len(candidates) == 1 and same_length:
            found.append(Replacement(old, candidates[0]))
        else:
            unresolved.append(old)
    return found, unresolved


def carry_over(db: VDJDatabase, pair: Replacement) -> list[str]:
    """Give the new entry what only the old one holds; returns what moved.

    Tags the new entry already has are kept (VirtualDJ or the user set them
    after the swap). Play counts add up; the earlier ``FirstSeen`` wins.
    """
    old, new = pair.old, pair.new
    moved: list[str] = []
    tags = {
        attr: getattr(old.tags, field)
        for attr, field in _TAGS
        if old.tags and getattr(old.tags, field) and not (new.tags and getattr(new.tags, field))
    }
    if tags:
        db.update_song_tags(new.file_path, **tags)
        moved += tags
    old_infos = db.raw_attributes(old.file_path, "Infos")
    new_infos = db.raw_attributes(new.file_path, "Infos")
    infos: dict[str, str] = {}
    plays = int(old_infos.get("PlayCount") or 0)
    if plays:
        infos["PlayCount"] = str(plays + int(new_infos.get("PlayCount") or 0))
        for attr, pick in (("FirstPlay", min), ("LastPlay", max)):
            stamps = [int(i[attr]) for i in (old_infos, new_infos) if i.get(attr, "").isdigit()]
            if stamps:
                infos[attr] = str(pick(stamps))
    seen = [int(i["FirstSeen"]) for i in (old_infos, new_infos) if i.get("FirstSeen", "").isdigit()]
    if seen and str(min(seen)) != new_infos.get("FirstSeen"):
        infos["FirstSeen"] = str(min(seen))
    if infos:
        db.update_song_infos(new.file_path, **infos)
        moved += [attr for attr in infos if attr == "PlayCount"]
    return moved
