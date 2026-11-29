"""Normalising artist/title text for online lookups."""

from __future__ import annotations

import re

_FEAT_SPLIT_RE = re.compile(
    r"\s+feat\.?\s+|\s+ft\.?\s+|\s+featuring\s+",
    re.IGNORECASE,
)

_ARTIST_SPLIT_RE = re.compile(
    r",\s*|\s+&\s+|\s*/\s*",
)


def clean_artist(author: str) -> str:
    """Extract primary artist name for online lookup.

    Strips featured artists and takes the first from comma/&/slash-separated
    lists.  E.g. ``'Jason Derulo feat. Nicki Minaj & Ty Dolla $ign'``
    becomes ``'Jason Derulo'``.
    """
    # Remove feat/ft portions first
    parts = _FEAT_SPLIT_RE.split(author, maxsplit=1)
    name = parts[0]
    # Then take first artist from comma / & / slash list
    name = _ARTIST_SPLIT_RE.split(name, maxsplit=1)[0]
    cleaned = name.strip()
    return cleaned or author.strip()


def clean_title(title: str) -> str:
    """Remove noise from title for better online matching.

    Strips parenthetical info ``(Remix)``, bracket info ``[Remix]``,
    ``- feat./ft.`` suffixes, and handles ``'Album - Title'`` duplication
    like ``'Samjho Na - Samjho Na'``.
    """
    t = title
    # Remove (...) and [...] content
    t = re.sub(r"\s*\([^)]*\)", "", t)
    t = re.sub(r"\s*\[[^\]]*\]", "", t)
    # Remove '- feat./ft. ...' suffixes
    t = re.sub(r"\s*[-–]\s*(?:feat\.?|ft\.?).*$", "", t, flags=re.IGNORECASE)
    # Handle 'Album - Title' duplication: take last dash-separated part
    if " - " in t:
        parts = [p.strip() for p in t.split(" - ")]
        # If two identical parts, use just one
        if len(parts) == 2 and parts[0].lower() == parts[1].lower():
            t = parts[0]
    cleaned = t.strip()
    return cleaned or title.strip()
