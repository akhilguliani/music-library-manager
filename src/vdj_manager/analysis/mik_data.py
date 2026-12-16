"""Mixed In Key data from file tags and MIK's own collection database.

Read-only. Two sources:

* **File tags** written by MIK (``TXXX:EnergyLevel`` / ``ENERGYLEVEL``,
  ``TKEY`` / ``INITIALKEY``, ``TBPM``), read from the raw tag frames so MP3,
  FLAC, M4A, WAV and AIFF (ID3 chunks with MIK's ``GEOB`` frames) all work.
* **MIK's collection** (``~/Library/Application Support/Mixedinkey/
  Collection10.mikdb`` merged with ``Collection11.mikdb``, newer entries
  winning): key, energy, tempo and per-segment energy over time. Opened with ``immutable=1`` so
  MIK's database and journal are never touched. Track paths are stored as
  macOS bookmarks; the path is recovered from the bookmark's path-component
  array.

Keys are normalised to Camelot (``8A``), standard (``Am``) and mode.

Only the file-tag reads are cached (``mik-tags:v1``, valid while the audio
file is unchanged); the collection is cheap to read and is merged fresh on
every run, so tracks MIK analyses later (even without rewriting tags) are
picked up. Precedence for downstream phases: MIK key/mode/energy win over
the audio-derived estimates in ``features:v2``.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import struct
import unicodedata
from pathlib import Path
from typing import Any

from ..files.tag_io import frame_text, open_tags

MIK_DIR = Path.home() / "Library/Application Support/Mixedinkey"
# Oldest first: later collections override earlier ones.
MIK_COLLECTIONS = ("Collection10.mikdb", "Collection11.mikdb")
MIK_TAGS_ANALYSIS_TYPE = "mik-tags:v1"

_ENERGY_TAGS = ("ENERGYLEVEL", "ENERGY LEVEL", "MIK_ENERGY", "TRAKTOR4.ENERGY")
_KEY_TAGS = ("TKEY", "INITIALKEY", "KEY", "MIK_KEY", "----:COM.APPLE.ITUNES:INITIALKEY")
_BPM_TAGS = ("TBPM", "BPM", "TMPO")


def path_key(path: str) -> str:
    """Normalised path for matching (bookmarks and VDJ paths may differ in
    Unicode composition)."""
    return unicodedata.normalize("NFC", os.path.normpath(path))


# Camelot number -> (major key, minor key), standard sharps notation.
_CAMELOT = {
    1: ("B", "G#m"),
    2: ("F#", "D#m"),
    3: ("C#", "A#m"),
    4: ("G#", "Fm"),
    5: ("D#", "Cm"),
    6: ("A#", "Gm"),
    7: ("F", "Dm"),
    8: ("C", "Am"),
    9: ("G", "Em"),
    10: ("D", "Bm"),
    11: ("A", "F#m"),
    12: ("E", "C#m"),
}
_STANDARD_TO_CAMELOT = {
    key: f"{n}{'B' if i == 0 else 'A'}"
    for n, pair in _CAMELOT.items()
    for i, key in enumerate(pair)
}
_FLATS = {"Db": "C#", "Eb": "D#", "Gb": "F#", "Ab": "G#", "Bb": "A#"}
_CAMELOT_RE = re.compile(r"^(1[0-2]|0?[1-9])\s*([AB])$", re.IGNORECASE)
_STANDARD_RE = re.compile(r"^([A-G])([#b♯♭]?)\s*(m|min|minor|maj|major)?$", re.IGNORECASE)


def normalize_key(raw: str | None) -> dict[str, str] | None:
    """``"8A"`` / ``"Am"`` / ``"Bbm"`` / ``"A minor"`` -> camelot, standard, mode."""
    if not raw:
        return None
    text = raw.strip()
    m = _CAMELOT_RE.match(text)
    if m:
        num, major = int(m.group(1)), m.group(2).upper() == "B"
        standard = _CAMELOT[num][0 if major else 1]
    else:
        m = _STANDARD_RE.match(text)
        if not m:
            return None
        root = m.group(1).upper() + m.group(2).replace("♯", "#").replace("♭", "b")
        root = _FLATS.get(root, root)
        major = (m.group(3) or "").lower() not in ("m", "min", "minor")
        standard = root if major else f"{root}m"
        if standard not in _STANDARD_TO_CAMELOT:  # e.g. E# / Cb spellings
            return None
    return {
        "camelot": _STANDARD_TO_CAMELOT[standard],
        "standard": standard,
        "mode": "major" if major else "minor",
    }


# ---------------------------------------------------------------------------
# File tags
# ---------------------------------------------------------------------------


def read_mik_tags(path: str) -> dict[str, Any]:
    """MIK energy/key/BPM from a file's tags (empty dict when absent)."""
    tags = open_tags(path)
    if tags is None:
        return {}
    out: dict[str, Any] = {}
    for key, value in tags.items():
        k = str(key).upper()
        if k.startswith(("GEOB", "APIC", "PRIV")) or k == "COVR":
            continue  # binary frames (MIK cue/beatgrid blobs, artwork)
        text = frame_text(value)
        if not text:
            continue
        if any(name in k for name in _ENERGY_TAGS):
            try:
                out.setdefault("energy", int(float(text)))
            except ValueError:
                pass
        elif k in _KEY_TAGS or (k.startswith("TXXX:") and "KEY" in k):
            out.setdefault("key", text)
        elif k in _BPM_TAGS:
            try:
                out.setdefault("bpm", float(text))
            except ValueError:
                pass
    return out


# ---------------------------------------------------------------------------
# MIK collection database
# ---------------------------------------------------------------------------


def _string_array(blob: bytes, header: int, offset: int) -> list[str]:
    """Strings of a bookmark array item (offsets are relative to ``header``)."""
    length, _ = struct.unpack_from("<II", blob, header + offset)
    parts = []
    for j in range(length // 4):
        item = struct.unpack_from("<I", blob, header + offset + 8 + 4 * j)[0]
        size, kind = struct.unpack_from("<II", blob, header + item)
        if kind == 0x0101:  # UTF-8 string
            start = header + item + 8
            parts.append(blob[start : start + size].decode("utf-8"))
    return parts


def bookmark_path(blob: bytes) -> str | None:
    """POSIX path from a macOS bookmark (TOC key 0x1004 = path components)."""
    try:
        if blob[:4] != b"book":
            return None
        header = struct.unpack_from("<I", blob, 12)[0]
        toc = struct.unpack_from("<I", blob, header)[0] + header
        while toc:
            _size, _magic, _ident, nxt, count = struct.unpack_from("<IIIII", blob, toc)
            for i in range(count):
                key, off, _ = struct.unpack_from("<III", blob, toc + 20 + 12 * i)
                if key == 0x1004:
                    return "/" + "/".join(_string_array(blob, header, off))
            toc = nxt + header if nxt else 0
    except (struct.error, UnicodeDecodeError):
        return None
    return None


def read_collection(db_file: Path) -> dict[str, dict[str, Any]]:
    """``{path_key: {key, energy, tempo, segments}}`` from one MIK collection."""
    if not db_file.exists():
        return {}
    conn = sqlite3.connect(f"file:{db_file}?mode=ro&immutable=1", uri=True)
    try:
        segments: dict[int, list[list[float]]] = {}
        for song, start, length, energy in conn.execute(
            "SELECT ZSONG, ZSTARTTIME, ZLENGTH, ZENERGY FROM ZENERGYSEGMENT ORDER BY ZSONG, ZSTARTTIME"
        ):
            if song is not None and energy is not None:
                segments.setdefault(song, []).append(
                    [round(start or 0.0, 2), round(length or 0.0, 2), float(energy)]
                )
        out = {}
        for pk, bookmark, key, energy, tempo in conn.execute(
            "SELECT Z_PK, ZBOOKMARKDATA, ZKEY, ZENERGY, ZTEMPO FROM ZSONG"
        ):
            path = bookmark_path(bookmark) if bookmark else None
            if path:
                out[path_key(path)] = {
                    "key": key,
                    "energy": int(round(energy)) if energy else None,
                    "tempo": round(tempo, 2) if tempo else None,
                    "segments": segments.get(pk, []),
                }
        return out
    finally:
        conn.close()


def load_collections(mik_dir: Path = MIK_DIR) -> dict[str, dict[str, Any]]:
    """Merge MIK collections (later collections override earlier ones)."""
    merged: dict[str, dict[str, Any]] = {}
    for name in MIK_COLLECTIONS:
        merged.update(read_collection(mik_dir / name))
    return merged


def combine(tags: dict[str, Any], collection: dict[str, Any] | None) -> dict[str, Any] | None:
    """One MIK record from file tags and the collection (tags win).

    Returns None when neither source has MIK energy or key.
    """
    collection = collection or {}
    energy = tags.get("energy", collection.get("energy"))
    key = normalize_key(tags.get("key")) or normalize_key(collection.get("key"))
    if energy is None and key is None:
        return None
    return {
        "energy": energy,
        "energy_from": (
            "tags" if "energy" in tags else ("collection" if energy is not None else None)
        ),
        "key": key,
        "bpm": tags.get("bpm") or collection.get("tempo"),
        "segments": collection.get("segments") or [],
    }


def load_mik_records(
    cache, local_paths: list[str], collection: dict[str, dict[str, Any]] | None = None
) -> dict[str, dict[str, Any] | None]:
    """MIK records for tracks whose tag reads are cached (``None`` = no MIK
    data), merged with the collection loaded now (or passed in)."""
    collection = load_collections() if collection is None else collection
    out: dict[str, dict[str, Any] | None] = {}
    for path, raw in cache.get_batch(local_paths, MIK_TAGS_ANALYSIS_TYPE).items():
        try:
            tags = json.loads(raw)
        except ValueError:
            continue  # corrupt row: treated as not read yet
        out[path] = combine(tags if isinstance(tags, dict) else {}, collection.get(path_key(path)))
    return out


def mik_bpms(cache, local_paths: list[str]) -> dict[str, float]:
    """Mixed In Key's whole-track BPM per local path, for tracks whose tags
    are cached (``analyze mik``). Stands in where VirtualDJ has not scanned a
    track yet, so new music does not depend on a VirtualDJ batch analysis."""
    if not local_paths:
        return {}
    records = load_mik_records(cache, local_paths)
    return {path: float(rec["bpm"]) for path, rec in records.items() if rec and rec.get("bpm")}


def mik_lufs(local_paths: list[str], mik_dir: Path = MIK_DIR) -> dict[str, float]:
    """Mixed In Key 11's integrated loudness (LUFS) per local path, straight
    from its collection. Agrees with ffmpeg's loudnorm to 0.1 dB (6,500
    tracks, 2026-12-16); tracks analysed by MIK 10 only have none."""
    wanted = {path_key(path): path for path in local_paths}
    out: dict[str, float] = {}
    for name in MIK_COLLECTIONS:
        db_file = mik_dir / name
        if not wanted or not db_file.exists():
            continue
        conn = sqlite3.connect(f"file:{db_file}?mode=ro&immutable=1", uri=True)
        try:
            if "ZVOLUMELUFS" not in {row[1] for row in conn.execute("PRAGMA table_info(ZSONG)")}:
                continue
            # 0.0 = not measured
            for bookmark, lufs in conn.execute(
                "SELECT ZBOOKMARKDATA, ZVOLUMELUFS FROM ZSONG "
                "WHERE ZVOLUMELUFS != 0 AND ZBOOKMARKDATA IS NOT NULL"
            ):
                path = wanted.get(path_key(bookmark_path(bookmark) or ""))
                if path:
                    out[path] = round(lufs, 2)
        finally:
            conn.close()
    return out


def _camelot(key: str) -> str | None:
    return (normalize_key(key) or {}).get("camelot")


def plan_keys(
    tracks: list[tuple[Any, str]],
    records: dict[str, dict[str, Any] | None],
    overwrite: bool = False,
) -> list[tuple[str, str | None, str]]:
    """``[(database path, current Key, MIK key)]`` for tracks whose database
    Key is empty (or, with ``overwrite``, differs from MIK's). Keys are in the
    notation VirtualDJ shows (``Am``, ``Eb``)."""
    changes = []
    for song, local in tracks:
        key = ((records.get(local) or {}).get("key") or {}).get("standard")
        current = (song.tags.key or None) if song.tags else None
        if not key or current == key:
            continue
        if not current or (overwrite and _camelot(current) != _camelot(key)):
            changes.append((song.file_path, current, key))
    return changes
