"""VirtualDJ's per-track level (``Scan/@Volume``) from measured loudness.

VirtualDJ stores how loud a track *is* (a linear factor: louder track,
larger value) and its auto-gain compensates for it. The value is not a gain
to apply: in a 15,000-track library it rises with integrated LUFS
(correlation 0.93, 2026-12-15), and a level of 1.0 corresponds to about
-11.5 LUFS. Writing "gain to reach the target" there, as this tool once did,
turns quiet tracks down further.

``plan_levels`` corrects the level only where VirtualDJ's own analysis is
clearly off, and leaves alone what it cannot judge:

- tracks VirtualDJ has not scanned (no ``Scan`` element): it sets the level
  itself when it scans, together with BPM and beat grid;
- tracks with a hand-set gain (``Infos/@Gain``): the DJ's trim wins;
- tracks whose loudness reading is not backed by a second, independent one
  (``second_opinion``): a single meter can be wrong about a damaged file.
"""

from __future__ import annotations

import math
import statistics
from collections import Counter
from dataclasses import dataclass, field

from ..config import VDJ_LEVEL
from ..core.models import Song


def level_db(volume: float) -> float:
    """VirtualDJ's level factor in dB."""
    return 20.0 * math.log10(volume)


def volume_for(lufs: float, reference: float) -> float:
    """The level VirtualDJ would store for a track of this loudness."""
    return round(10.0 ** ((lufs - reference) / 20.0), 6)


def reference_lufs(tracks: list[tuple[Song, str]], lufs: dict[str, float]) -> tuple[float, int]:
    """LUFS that corresponds to level 1.0 in this database: the median of
    (LUFS - level) over scanned, measured tracks. Falls back to the
    configured value when too few tracks have both. Returns (value, tracks used)."""
    offsets = [
        lufs[local] - level_db(song.scan.volume)
        for song, local in tracks
        if local in lufs and song.scan and song.scan.volume and song.scan.volume > 0
    ]
    if len(offsets) < VDJ_LEVEL["min_reference_tracks"]:
        return VDJ_LEVEL["reference_lufs"], len(offsets)
    return round(statistics.median(offsets), 2), len(offsets)


def second_opinion(
    lufs: dict[str, float], mik: dict[str, float], sampled: dict[str, float]
) -> dict[str, float]:
    """An independent loudness reading per path: Mixed In Key's LUFS where it
    has one, else the sampled loudness of the feature layer shifted by its
    median distance from ``lufs`` (it reads a few short windows, about 0.6 dB
    low)."""
    offsets = [lufs[path] - value for path, value in sampled.items() if path in lufs]
    shift = statistics.median(offsets) if offsets else 0.0
    return {path: value + shift for path, value in sampled.items()} | mik


@dataclass
class LevelChange:
    db_path: str
    lufs: float
    current: float | None  # VirtualDJ's level now
    new: float
    off_db: float | None  # how far VirtualDJ's level is from the loudness (+ = it plays too loud)


@dataclass
class LevelPlan:
    reference: float
    reference_tracks: int
    changes: list[LevelChange] = field(default_factory=list)
    kept: Counter[str] = field(default_factory=Counter)
    # Would-be changes whose two loudness readings disagree: (path, LUFS, second reading)
    doubtful: list[tuple[str, float, float]] = field(default_factory=list)


def plan_levels(
    tracks: list[tuple[Song, str]],
    lufs: dict[str, float],
    tolerance: float = VDJ_LEVEL["tolerance_db"],
    second: dict[str, float] | None = None,
) -> LevelPlan:
    """Levels to write: missing ones, and those more than ``tolerance`` dB
    away from the measured loudness. With ``second`` (see ``second_opinion``),
    a level is written only when that reading is within ``agree_db`` of the
    measured one."""
    reference, used = reference_lufs(tracks, lufs)
    plan = LevelPlan(reference, used)
    for song, local in tracks:
        loudness = lufs.get(local)
        if loudness is None or not math.isfinite(loudness) or loudness > 0:
            plan.kept["not measured"] += 1  # includes impossible readings from broken files
        elif song.scan is None:
            plan.kept["not scanned by VirtualDJ yet"] += 1
        elif song.infos and song.infos.gain:
            plan.kept["hand-set gain"] += 1
        else:
            current = song.scan.volume if song.scan.volume and song.scan.volume > 0 else None
            # A level below the loudness means auto-gain boosts the track too much.
            off = (loudness - reference) - level_db(current) if current else None
            other = second.get(local) if second is not None else loudness
            if off is not None and abs(off) <= tolerance:
                plan.kept["within tolerance"] += 1
            elif other is None:
                plan.kept["no second measurement"] += 1
            elif abs(other - loudness) > VDJ_LEVEL["agree_db"]:
                plan.kept["measurements disagree"] += 1
                plan.doubtful.append((song.file_path, loudness, other))
            else:
                plan.changes.append(
                    LevelChange(
                        song.file_path, loudness, current, volume_for(loudness, reference), off
                    )
                )
    return plan
