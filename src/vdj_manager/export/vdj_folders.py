"""VirtualDJ filter-folder export (Phase 5): browse the library by our tags.

Builds a tree of VirtualDJ *filter folders* (``<FilterFolder filter=...
scope="database" />``) that query ``User 2`` hashtags live, so they cover
the whole library and follow every later tag run without re-exporting:

* **Elements**: each element (incl. tracks where it is secondary) and its
  tiers.
* **Feelings** / **Pace**: the dance vocabulary.
* **Combos**: curated tag pairs from ``config.VDJ_FOLDER_COMBOS``.

Format follows VirtualDJ's own files: CRLF, a container is
``Name.vdjfolder`` (``<VirtualFolder />``) plus ``Name.subfolders/``, and
display order comes from an ``order`` file (names, CRLF). The field is
spelled ``User 2`` (checked in VirtualDJ 2026-12-10).

Ownership: everything lives under one root the tool created. A manifest
(``.vdj_manager.json`` inside the root's subfolders) lists the files it
wrote; a re-export replaces or removes only those. A root that exists
without a manifest is refused, and files the user added inside are never
touched.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from ..analysis.elements import user2_words
from ..config import DANCE_PACE, DANCE_VOCAB, ELEMENTS, STYLES, VDJ_FOLDER_COMBOS
from ..core.models import Song
from .play_paths import PathTrack, order_path

MANIFEST = ".vdj_manager.json"
_HEADER = '<?xml version="1.0" encoding="UTF-8"?>\r\n'
_CONTAINER = _HEADER + "<VirtualFolder />\r\n"
_ATTR = {'"': "&quot;", "'": "&apos;"}  # VirtualDJ escapes both in attributes


@dataclass
class FolderNode:
    """A filter folder (``tags``), a static ordered list (``songs``) or a
    container (``children``)."""

    name: str
    tags: tuple[str, ...] = ()  # all must be present (without '#')
    children: list[FolderNode] = field(default_factory=list)
    songs: list[PathTrack] | None = None  # static list, in play order


def filter_expr(tags: tuple[str, ...]) -> str:
    """VirtualDJ filter: existing files whose User 2 holds every tag."""
    return " and ".join(["exists = 1", *(f'user 2 contains "#{t}"' for t in tags)])


def _title(tag: str) -> str:
    return tag.replace("-", " ").title()


def _style_nodes() -> list[FolderNode]:
    """Styles/<Style>/: all, per element and per feeling (live filters)."""
    return [
        FolderNode(
            _title(style),
            children=[
                FolderNode(f"All {_title(style)}", (style,)),
                FolderNode(
                    "Elements", children=[FolderNode(_title(e), (style, e)) for e in ELEMENTS]
                ),
                FolderNode(
                    "Feelings", children=[FolderNode(_title(t), (style, t)) for t in DANCE_VOCAB]
                ),
            ],
        )
        for style in STYLES
    ]


def play_paths_tree(
    tracks: list[tuple[Song, str]], bpms: dict[str, float] | None = None
) -> list[FolderNode]:
    """``[Play Paths]`` with, per style, a warm-up → peak list and one per
    element from the tags in the database now; ``[]`` when no track has a
    style tag. ``bpms`` (local path -> BPM) fills in for unscanned tracks."""
    bpms = bpms or {}
    pool = [
        (PathTrack.from_song(song, local, bpms.get(local)), user2_words(song))
        for song, local in tracks
    ]

    def ordered(name: str, *tags: str) -> FolderNode | None:
        found = [t for t, words in pool if all(f"#{tag}" in words for tag in tags)]
        return FolderNode(name, songs=order_path(found)) if found else None

    styles = []
    for style in STYLES:
        lists = [ordered(f"{_title(style)} - warm-up to peak", style)]
        lists += [ordered(f"{_title(style)} {_title(e)}", style, e) for e in ELEMENTS]
        if found := [node for node in lists if node is not None]:
            styles.append(FolderNode(_title(style), children=found))
    return [FolderNode("Play Paths", children=styles)] if styles else []


def build_tree() -> list[FolderNode]:
    """The filter-folder tree from the element, dance and style vocabularies."""
    elements = [
        FolderNode(
            _title(e),
            children=[FolderNode(f"All {_title(e)}", (e,))]
            + [FolderNode(_title(t), (t,)) for t in spec["tiers"]],
        )
        for e, spec in ELEMENTS.items()
    ]
    return [
        FolderNode("Elements", children=elements),
        FolderNode("Feelings", children=[FolderNode(_title(t), (t,)) for t in DANCE_VOCAB]),
        FolderNode("Pace", children=[FolderNode(_title(t), (t,)) for t in DANCE_PACE["tags"]]),
        FolderNode(
            "Combos", children=[FolderNode(name, tuple(tags)) for name, tags in VDJ_FOLDER_COMBOS]
        ),
        FolderNode("Styles", children=_style_nodes()),
    ]


def render_list(tracks: list[PathTrack]) -> str:
    """A static list in VirtualDJ's own format (CRLF, tab-indented songs)."""
    lines = [_HEADER + "<VirtualFolder>"]
    for idx, t in enumerate(tracks):
        attrs = [f'path="{escape(t.path, _ATTR)}"']
        if t.length:
            attrs.append(f'songlength="{t.length:.1f}"')
        if t.artist:
            attrs.append(f'artist="{escape(t.artist, _ATTR)}"')
        if t.title:
            attrs.append(f'title="{escape(t.title, _ATTR)}"')
        lines.append(f"\t<song {' '.join(attrs)} idx=\"{idx}\" />")
    return "\r\n".join([*lines, "</VirtualFolder>"]) + "\r\n"


def render(nodes: list[FolderNode], base: Path) -> dict[Path, str]:
    """Every file (path -> content) for ``nodes`` placed inside ``base``."""
    files: dict[Path, str] = {base / "order": "".join(f"{n.name}\r\n" for n in nodes)}
    for node in nodes:
        if node.songs is not None:
            files[base / f"{node.name}.vdjfolder"] = render_list(node.songs)
        elif node.children:
            files[base / f"{node.name}.vdjfolder"] = _CONTAINER
            files.update(render(node.children, base / f"{node.name}.subfolders"))
        else:
            expr = escape(filter_expr(node.tags), _ATTR)
            files[base / f"{node.name}.vdjfolder"] = (
                f'{_HEADER}<FilterFolder filter="{expr}" scope="database" />\r\n'
            )
    return files


class FolderOwnershipError(RuntimeError):
    """The export root exists but was not created by vdj-manager."""


@dataclass
class ExportPlan:
    folders_dir: Path
    root_dir: Path
    files: dict[Path, str]  # relative to folders_dir
    write: list[Path]  # new or changed
    unchanged: list[Path]
    remove: list[Path]  # written by an earlier export, no longer in the tree
    blocked: list[Path]  # exists, not ours: left alone

    @property
    def changed(self) -> bool:
        return bool(self.write or self.remove)

    def owned(self) -> list[str]:
        """Files the manifest records after this export."""
        blocked = set(self.blocked)
        return sorted(str(r) for r in self.files if r not in blocked)


def plan_export(folders_dir: Path, root: str, nodes: list[FolderNode]) -> ExportPlan:
    """What an export would write, keep, remove or refuse (no changes)."""
    root_file, root_dir = folders_dir / f"{root}.vdjfolder", folders_dir / f"{root}.subfolders"
    manifest = root_dir / MANIFEST
    if manifest.exists():
        owned = set(json.loads(manifest.read_text())["files"])
    elif root_file.exists() or root_dir.exists():
        raise FolderOwnershipError(
            f"{root_file.name} already exists and was not created by vdj-manager; "
            "choose another --root"
        )
    else:
        owned = set()
    files = {Path(f"{root}.vdjfolder"): _CONTAINER}
    files.update({p.relative_to(folders_dir): c for p, c in render(nodes, root_dir).items()})
    write, unchanged, blocked = [], [], []
    for rel, content in files.items():
        try:
            current = (folders_dir / rel).read_bytes()
        except FileNotFoundError:
            write.append(rel)
            continue
        if str(rel) not in owned:
            blocked.append(rel)
        elif current == content.encode("utf-8"):
            unchanged.append(rel)
        else:
            write.append(rel)
    remove = [Path(r) for r in sorted(owned) if Path(r) not in files and (folders_dir / r).exists()]
    return ExportPlan(folders_dir, root_dir, files, write, unchanged, remove, blocked)


def count_matches(nodes: list[FolderNode], user2_values: list[str]) -> dict[str, int]:
    """Tracks each filter folder would show now, keyed by folder path
    (``Elements/Earth/Soil``), with the filter's case-insensitive match."""
    index: dict[str, set[int]] = {}
    for i, text in enumerate(user2_values):
        for word in text.lower().split():
            index.setdefault(word, set()).add(i)
    counts: dict[str, int] = {}

    def walk(level: list[FolderNode], prefix: str) -> None:
        for node in level:
            path = f"{prefix}{node.name}"
            if node.songs is not None:
                counts[path] = len(node.songs)
            elif node.children:
                walk(node.children, f"{path}/")
            else:
                sets = [index.get(f"#{t}", set()) for t in node.tags]
                counts[path] = len(set.intersection(*sets)) if sets else 0

    walk(nodes, "")
    return counts


def backup_folders(folders_dir: Path, backup_dir: Path, label: str) -> Path:
    """Copy the whole Folders directory (VirtualDJ lists are small)."""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = backup_dir / f"folders_{label}_{stamp}"
    copy = 1
    while target.exists():  # a second export within the same second
        copy += 1
        target = backup_dir / f"folders_{label}_{stamp}_{copy}"
    shutil.copytree(folders_dir, target, ignore=shutil.ignore_patterns("._*"))
    return target


def apply_export(plan: ExportPlan) -> None:
    """Write the plan (caller backs up and checks VirtualDJ is closed)."""
    for rel in plan.write:
        target = plan.folders_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(plan.files[rel].encode("utf-8"))
    for rel in plan.remove:
        (plan.folders_dir / rel).unlink()
    plan.root_dir.mkdir(parents=True, exist_ok=True)
    (plan.root_dir / MANIFEST).write_text(
        json.dumps(
            {"written_at": datetime.now().isoformat(timespec="seconds"), "files": plan.owned()},
            indent=1,
        )
    )
