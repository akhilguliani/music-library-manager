"""Serialize player cue points to exportable formats (CSV, JSON, text).

Pure Python with ZERO Qt dependencies -- easily testable and reusable by a
future web/API frontend, mirroring the rest of the player layer.

A "cue" is a plain dict as produced by :class:`CueTableWidget` /
``TrackInfo.cue_points``::

    {"pos": float, "name": str, "num": int | None}

Track metadata (optional, used by JSON/text formats) is a plain dict, e.g.::

    {"file_path": str, "title": str, "artist": str, "bpm": float, "key": str}
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path, PureWindowsPath

# Single source of truth for export formats: (dialog label, extension).
# The first entry is the default when no supported extension is given.
_FORMATS = (("CSV Files", ".csv"), ("JSON Files", ".json"), ("Text Files", ".txt"))

FILE_DIALOG_FILTER = ";;".join(f"{label} (*{ext})" for label, ext in _FORMATS)
SUPPORTED_EXTENSIONS = frozenset(ext for _, ext in _FORMATS)
_TRACK_META_KEYS = ("file_path", "title", "artist", "album", "bpm", "key", "duration_s")


def format_cue_position(seconds: float) -> str:
    """Format a position in seconds as ``M:SS.mmm``.

    Shared with :class:`CueTableWidget` so exported positions line up exactly
    with what the user sees in the cue table.
    """
    total_ms = int(round(seconds * 1000))
    minutes = total_ms // 60000
    remainder_ms = total_ms % 60000
    secs = remainder_ms // 1000
    ms = remainder_ms % 1000
    return f"{minutes}:{secs:02d}.{ms:03d}"


def _cue_pos(cue: dict) -> float:
    """Return a cue's position as a float, treating missing/None as 0.0."""
    pos = cue.get("pos")
    return float(pos) if pos is not None else 0.0


def _cue_rows(cues: list[dict]) -> list[dict]:
    """Normalize cues into ordered, position-sorted export rows.

    Each cue's number comes from its ``num``. Un-numbered cues (``num`` is
    None -- e.g. VDJ's default/main cue) are assigned the smallest positive
    integer not already claimed by a numbered cue, so the exported cue
    identifiers never collide.
    """
    ordered = sorted(cues, key=_cue_pos)
    used = {int(c["num"]) for c in ordered if c.get("num") is not None}
    rows = []
    next_ordinal = 1
    for cue in ordered:
        num = cue.get("num")
        if num is not None:
            cue_num = int(num)
        else:
            while next_ordinal in used:
                next_ordinal += 1
            cue_num = next_ordinal
            used.add(cue_num)
            next_ordinal += 1
        pos = _cue_pos(cue)
        rows.append(
            {
                "num": cue_num,
                "name": cue.get("name") or "",
                "position": format_cue_position(pos),
                "seconds": round(pos, 3),
            }
        )
    return rows


def track_filename_stem(file_path: str) -> str:
    """Return the bare filename stem of a track path.

    Track paths in the VDJ database may be Windows-style (``D:\\Music\\x.mp3``)
    even on macOS/Linux. ``PureWindowsPath`` treats both ``\\`` and ``/`` as
    separators, so this yields the correct stem for both path styles.
    """
    return PureWindowsPath(file_path).stem


def _track_summary(track: dict) -> dict:
    """Pick known, non-empty track metadata keys for inclusion in exports."""
    return {k: track[k] for k in _TRACK_META_KEYS if track.get(k) not in (None, "")}


def _track_heading(track: dict) -> str:
    """Build a human-readable heading like ``Artist - Title`` for text export."""
    artist = track.get("artist") or ""
    title = track.get("title") or ""
    if artist and title:
        return f"{artist} - {title}"
    if title:
        return title
    file_path = track.get("file_path")
    return track_filename_stem(file_path) if file_path else "Untitled"


def cues_to_csv(cues: list[dict], track: dict | None = None) -> str:
    """Serialize cues to CSV text (columns: Cue, Name, Position, Seconds).

    ``track`` is accepted for a uniform serializer signature but unused: CSV
    holds only cue rows.
    """
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Cue", "Name", "Position", "Seconds"])
    for row in _cue_rows(cues):
        writer.writerow([row["num"], row["name"], row["position"], f"{row['seconds']:.3f}"])
    return output.getvalue()


def cues_to_json(cues: list[dict], track: dict | None = None) -> str:
    """Serialize cues to pretty-printed JSON, optionally with track metadata."""
    payload: dict = {}
    if track:
        payload["track"] = _track_summary(track)
    payload["cues"] = _cue_rows(cues)
    return json.dumps(payload, indent=2)


def cues_to_text(cues: list[dict], track: dict | None = None) -> str:
    """Serialize cues to a human-readable text listing."""
    lines: list[str] = []
    if track:
        lines.append(f"# Cue points — {_track_heading(track)}")
        if track.get("file_path"):
            lines.append(f"# File: {track['file_path']}")
        meta_bits = []
        if track.get("bpm"):
            meta_bits.append(f"BPM: {float(track['bpm']):.0f}")
        if track.get("key"):
            meta_bits.append(f"Key: {track['key']}")
        if meta_bits:
            lines.append("# " + "  ".join(meta_bits))
        lines.append("")
    for row in _cue_rows(cues):
        lines.append(f"{row['num']:>2}  {row['position']:>10}  {row['name']}")
    return "\n".join(lines) + "\n"


def ensure_extension(file_path: str, selected_filter: str = "") -> str:
    """Append the extension for ``selected_filter`` unless one is already supported.

    An extension the user typed explicitly is respected; otherwise the
    extension is taken from the chosen dialog filter (default: CSV).
    """
    if Path(file_path).suffix.lower() in SUPPORTED_EXTENSIONS:
        return file_path
    ext = next((e for label, e in _FORMATS if selected_filter.startswith(label)), _FORMATS[0][1])
    return file_path + ext


_SERIALIZERS = {".csv": cues_to_csv, ".json": cues_to_json, ".txt": cues_to_text}


def export_cues(file_path: str | Path, cues: list[dict], track: dict | None = None) -> int:
    """Write cues to ``file_path`` and return the number of cues exported.

    The format is inferred from the file extension (``.csv``/``.json``/
    ``.txt``); unknown extensions default to CSV.

    Raises:
        OSError: If the file cannot be written.
    """
    serialize = _SERIALIZERS.get(Path(file_path).suffix.lower(), cues_to_csv)
    content = serialize(cues, track)
    with open(file_path, "w", newline="", encoding="utf-8") as f:
        f.write(content)
    return len(cues)
