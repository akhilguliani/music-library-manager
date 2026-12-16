"""Ordered play paths: static VirtualDJ lists whose order flows.

A path walks the energy levels (``Grouping`` 1-10) upwards, so a list reads
as a warm-up → peak arc a DJ can play down or dip into. Inside a level each
next track is the one closest in *felt* tempo (VirtualDJ's BPM folded into
the dance range) and harmonically compatible (Camelot wheel steps on
``Tags/@Key``, +1 for a major/minor change; unknown keys count as 2), with a
small preference for not slowing down.

Everything comes from the database itself (what VirtualDJ shows), so no
feature cache is needed. Rendering lives in ``vdj_folders``.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..analysis.audio_features import estimate_felt_tempo
from ..analysis.mik_data import normalize_key
from ..config import PLAY_PATH_WEIGHTS
from ..core.models import Song


@dataclass(frozen=True)
class PathTrack:
    """One list entry: the local file plus what the order is built from."""

    path: str  # local path (as VirtualDJ writes it in lists)
    title: str
    artist: str
    length: float
    bpm: float | None  # felt tempo
    camelot: tuple[int, int] | None  # (1-12, 0 = A minor / 1 = B major)
    energy: int | None

    @classmethod
    def from_song(cls, song: Song, local_path: str, bpm: float | None = None) -> PathTrack:
        """``bpm`` (e.g. Mixed In Key's) is used when VirtualDJ has no BPM yet."""
        key = normalize_key(song.tags.key if song.tags else None)
        camelot = None
        if key:
            code = key["camelot"]
            camelot = (int(code[:-1]), 1 if code[-1] == "B" else 0)
        return cls(
            path=local_path,
            title=(song.tags.title or "") if song.tags else "",
            artist=(song.tags.author or "") if song.tags else "",
            length=(song.infos.song_length or 0.0) if song.infos else 0.0,
            bpm=estimate_felt_tempo(None, song.actual_bpm or bpm)[0],
            camelot=camelot,
            energy=song.energy,
        )


def order_path(tracks: list[PathTrack]) -> list[PathTrack]:
    """Warm-up → peak: energy levels in rising order (unknown = 5); inside a
    level, each next track is the closest in felt BPM and key to the one
    before (greedy, vectorised; the chain carries across levels)."""
    if not tracks:
        return []
    w = PLAY_PATH_WEIGHTS
    bpm = np.array([t.bpm if t.bpm is not None else np.nan for t in tracks])
    bpm = np.where(np.isnan(bpm), np.nanmedian(bpm) if np.isfinite(bpm).any() else 0.0, bpm)
    energy = np.array([t.energy if t.energy is not None else 5 for t in tracks])
    num = np.array([t.camelot[0] if t.camelot else np.nan for t in tracks])
    mode = np.array([t.camelot[1] if t.camelot else 0 for t in tracks])

    order: list[int] = []
    for level in np.unique(energy):
        pool = np.flatnonzero(energy == level)
        free = np.ones(len(pool), dtype=bool)
        if not order:  # start from the slowest track of the calmest level
            first = int(np.argmin(bpm[pool]))
            order.append(int(pool[first]))
            free[first] = False
        p_bpm, p_num, p_mode = bpm[pool], num[pool], mode[pool]
        for _ in range(int(free.sum())):
            cur = order[-1]
            step = np.abs(p_num - num[cur]) % 12
            key_cost = np.nan_to_num(np.minimum(step, 12 - step) + (p_mode != mode[cur]), nan=2.0)
            cost = (
                w["bpm"] * np.abs(p_bpm - bpm[cur])
                + w["key"] * key_cost
                + w["bpm_drop"] * np.maximum(0.0, bpm[cur] - p_bpm)
            )
            cost[~free] = np.inf
            pick = int(np.argmin(cost))
            free[pick] = False
            order.append(int(pool[pick]))
    return [tracks[i] for i in order]
