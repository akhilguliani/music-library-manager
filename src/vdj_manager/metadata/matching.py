"""Track identity queries and fuzzy candidate scoring.

A :class:`TrackQuery` is built from a database song plus the file's own tags
(ISRC / MusicBrainz IDs embedded by download tools). Online search results
are scored against it with :func:`score_candidate`, which combines artist and
title similarity with a duration check, so a candidate is only accepted when
the strings *and* the length agree.

DJ edits are common in this library ("Song (Zouk Remix) [DJ Alexy]"). The
remix marker is stripped for searching but kept on the query (``is_remix``)
so callers know a match describes the *original* recording, not the edit.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import PureWindowsPath

from ..core.models import Song
from .text import clean_artist as _clean_artist
from .text import clean_title as _clean_title

_REMIX_RE = re.compile(
    r"\b(remix|rmx|edit|bootleg|rework|re-work|version|mix|cover|zouk|kizomba|refix|flip)\b",
    re.IGNORECASE,
)
_TRACK_NO_RE = re.compile(r"^\s*(?:\d{1,3}|[A-D]\d)\s*[-._)]\s*")
_JUNK_RE = re.compile(r"\[(?:www\.|https?://)[^\]]*\]|\bwww\.\S+", re.IGNORECASE)
_NON_WORD_RE = re.compile(r"[^\w\s]")
_ISRC_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}\d{7}$")
# " - Zouk Remix", " - Radio Edit", " - A Zouk With Drop" ... (dash suffixes
# that describe the version rather than the song).
_VERSION_SUFFIX_RE = re.compile(
    r"\s+[-–]\s+[^-–]*\b(remix|rmx|edit|mix|version|bootleg|rework|refix|flip|zouk|kizomba|"
    r"instrumental|remaster(?:ed)?|live|acoustic|extended|reloaded)\b.*$",
    re.IGNORECASE,
)
_DJ_ARTIST_RE = re.compile(r"^\s*(dj|deejay)\b", re.IGNORECASE)


def valid_isrc(value: str | None) -> str | None:
    """Return the normalised ISRC if it is well-formed, else None."""
    if not value:
        return None
    isrc = value.replace("-", "").replace(" ", "").upper()
    return isrc if _ISRC_RE.match(isrc) else None


def normalize(text: str) -> str:
    """Lowercase, strip accents and punctuation, collapse whitespace."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = _NON_WORD_RE.sub(" ", text.lower().replace("&", " and "))
    return " ".join(text.split())


def similarity(a: str, b: str) -> float:
    """Token-order-insensitive similarity in [0, 1] of two normalised strings."""
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0.0
    ta, tb = set(na.split()), set(nb.split())
    common = ta & tb
    if common:
        # Token-set ratio: compare the shared tokens against each side.
        base = " ".join(sorted(common))
        sa = " ".join(sorted(common | ta))
        sb = " ".join(sorted(common | tb))
        return max(
            SequenceMatcher(None, base, sa).ratio(),
            SequenceMatcher(None, base, sb).ratio(),
            SequenceMatcher(None, sa, sb).ratio(),
        )
    return SequenceMatcher(None, na, nb).ratio()


@dataclass
class TrackQuery:
    """What we know about a track before looking it up online."""

    artist: str
    title: str
    duration: float | None = None
    isrc: str | None = None
    mbid: str | None = None
    is_remix: bool = False

    @property
    def search_artist(self) -> str:
        return _clean_artist(self.artist) if self.artist else ""

    @property
    def search_title(self) -> str:
        if not self.title:
            return ""
        return _VERSION_SUFFIX_RE.sub("", _clean_title(self.title)).strip() or self.title.strip()

    @property
    def is_dj_artist(self) -> bool:
        """The artist field names a DJ/remixer rather than the original artist."""
        return bool(_DJ_ARTIST_RE.match(self.artist or ""))

    def search_variants(self) -> list[tuple[str, str, bool]]:
        """Ordered ``(artist, title, artist_known)`` searches to try.

        1. tag artist + cleaned title;
        2. ``"Original Artist - Song"`` embedded in the title (DJ edits);
        3. title only, when the artist looks like a remixer/DJ or the track
           is a remix (``artist_known=False``: such matches are review-only).
        """
        variants: list[tuple[str, str, bool]] = []
        if self.search_artist and self.search_title:
            variants.append((self.search_artist, self.search_title, True))
        title = self.search_title
        if " - " in title:
            first, rest = (p.strip() for p in title.split(" - ", 1))
            if first and rest:
                variants.append((_clean_artist(first), rest, True))
                # Swapped tags: artist field holds the song, title starts
                # with the original artist ("Doin' Time" / "Lana Del Rey - ...").
                if self.search_artist and not self.is_dj_artist:
                    variants.append((_clean_artist(first), self.search_artist, True))
        if self.is_remix and self.search_artist and " - " not in title and not self.is_dj_artist:
            # DJ-edit tags are often swapped: artist field = song name,
            # title = "Original Artist - <version>".
            variants.append((_clean_artist(title), self.search_artist, True))
        if self.is_remix or not self.search_artist or self.is_dj_artist:
            variants.append(("", title.split(" - ")[-1].strip(), False))
        seen, unique = set(), []
        for v in variants:
            if v[:2] not in seen and v[1]:
                seen.add(v[:2])
                unique.append(v)
        return unique


def _from_filename(file_path: str) -> tuple[str, str]:
    """Guess ``(artist, title)`` from ``"01 - Artist - Title [junk].mp3"``."""
    stem = _JUNK_RE.sub("", PureWindowsPath(file_path).stem)
    stem = _TRACK_NO_RE.sub("", stem).strip()
    if " - " in stem:
        artist, title = stem.split(" - ", 1)
        return artist.strip(), title.strip()
    return "", stem


def read_file_ids(local_path: str) -> dict[str, str]:
    """Read ISRC and MusicBrainz recording ID from file tags (read-only)."""
    ids: dict[str, str] = {}
    tags = None
    try:
        from mutagen import File as MutagenFile

        audio = MutagenFile(local_path)
        tags = audio.tags if audio is not None else None
    except Exception:
        tags = None
    if not tags and local_path.lower().endswith(".mp3"):
        # mutagen.File gives up when it cannot parse the MPEG stream even if
        # the ID3 header is intact; read the tags directly.
        try:
            from mutagen.id3 import ID3

            tags = ID3(local_path)
        except Exception:
            tags = None
    if not tags:
        return ids
    for key, value in tags.items():
        k = str(key).upper()
        text = value.text[0] if hasattr(value, "text") and value.text else value
        if isinstance(text, list):
            text = text[0] if text else ""
        text = str(text).strip()
        if not text:
            continue
        if (k in ("TSRC", "ISRC") or k.endswith(":ISRC")) and valid_isrc(text):
            ids.setdefault("isrc", valid_isrc(text))  # type: ignore[arg-type]
        elif "MUSICBRAINZ_TRACKID" in k or "MUSICBRAINZ TRACK ID" in k:
            ids.setdefault("mbid", text)
        elif k.startswith("UFID") and hasattr(value, "data") and "musicbrainz" in k.lower():
            ids.setdefault("mbid", value.data.decode("ascii", "ignore"))
    return ids


def query_from_song(song: Song, local_path: str | None = None) -> TrackQuery:
    """Build a lookup query from database tags, file tags and the filename."""
    tags = song.tags
    artist = (tags.author or "").strip() if tags else ""
    title = (tags.title or "").strip() if tags else ""
    if not artist or not title:
        f_artist, f_title = _from_filename(song.file_path)
        artist, title = artist or f_artist, title or f_title
    remix_field = (tags.remix or "") if tags else ""
    ids = read_file_ids(local_path) if local_path else {}
    return TrackQuery(
        artist=artist,
        title=title,
        duration=song.infos.song_length if song.infos else None,
        isrc=ids.get("isrc"),
        mbid=ids.get("mbid"),
        is_remix=bool(_REMIX_RE.search(f"{title} {remix_field}")),
    )


def score_candidate(
    query: TrackQuery,
    artist: str,
    title: str,
    duration: float | None,
    duration_tolerance: float = 6.0,
    query_artist: str | None = None,
) -> float:
    """Score a search result against a query in [0, 1].

    Weighted artist (0.4) and title (0.6) similarity, multiplied by a
    duration factor: 1.0 within ``duration_tolerance`` seconds, decaying to 0
    at four times the tolerance. Remixes are allowed a looser duration
    because DJ edits are often extended. ``query_artist`` overrides the
    query's artist (used for search variants); an empty artist scores a
    neutral 0.5, which keeps title-only matches below the accept threshold.
    """
    q_artist = query.search_artist if query_artist is None else query_artist
    artist_sim = similarity(q_artist, artist) if q_artist else 0.5
    title_sim = max(similarity(query.search_title, title), similarity(query.title, title))
    text = 0.4 * artist_sim + 0.6 * title_sim
    if query.duration is None or duration is None:
        return text * 0.9
    tol = duration_tolerance * (3 if query.is_remix else 1)
    gap = abs(query.duration - duration)
    if gap <= tol:
        factor = 1.0
    else:
        factor = max(0.0, 1.0 - (gap - tol) / (3 * tol))
    if query.is_remix:
        factor = max(factor, 0.75)  # extended edits: length says little
    return round(text * factor, 4)
