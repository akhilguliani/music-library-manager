"""Read-only access to audio file tag frames (shared by tag readers)."""

from __future__ import annotations

from typing import Any


def open_tags(path: str) -> Any | None:
    """Return the file's tag container (ID3, Vorbis comments, MP4 atoms...).

    ``mutagen.File`` gives up on MP3s whose MPEG stream it cannot parse even
    when the ID3 header is intact, so MP3s fall back to reading ID3 directly.
    Returns None when the file has no readable tags.
    """
    from mutagen import File as MutagenFile

    try:
        audio = MutagenFile(path)
    except Exception:
        audio = None
    tags = getattr(audio, "tags", None)
    if not tags and path.lower().endswith(".mp3"):
        try:
            from mutagen.id3 import ID3

            tags = ID3(path)
        except Exception:
            tags = None
    return tags or None


def frame_text(value: Any) -> str:
    """First text value of a tag frame/field as a stripped string."""
    text = getattr(value, "text", value)
    if isinstance(text, (list, tuple)):
        text = text[0] if text else ""
    return str(text).strip()
