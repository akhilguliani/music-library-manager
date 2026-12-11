"""Percentile-calibrated tag vocabularies scored from the ``features:v2`` cache.

Raw model scores are small and skewed (MTG-Jamendo ``love`` has a median
near 0.11, ``sexy`` rarely exceeds 0.05), so a single global threshold
cannot work. Every input is converted to its *percentile within the
library*; a tag score is a weighted mean of those percentiles; a tag is
written when its score reaches the level the top ``share`` of the library
reaches. The number of tags per track therefore follows the evidence.

A :class:`Vocabulary` has one *exclusive* axis (exactly one tag per track,
e.g. pace: chill / groove / drive) plus *threshold* tags. The dance mood
vocabulary is :data:`DANCE`; Phase 4 elements will be another instance.

A :class:`Calibration` holds library quantiles of every input and of every
tag score. It is valid only for the vocabulary version, feature version and
model set it was built from (see :meth:`Calibration.key`).
"""

from __future__ import annotations

import hashlib
from bisect import bisect_left
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Any

from ..config import DANCE_PACE, DANCE_VOCAB, DANCE_VOCAB_VERSION

QUANTILES = 200  # points kept per distribution


@dataclass(frozen=True)
class Vocabulary:
    """A tag family: an exclusive axis plus threshold-based tags."""

    name: str  # family, e.g. "dance" (ownership is per family)
    version: str  # e.g. "dance-v1" (bump when mapping/scoring changes)
    exclusive: dict  # {"tags": (low, mid, high), "low_share", "high_share", "mtg", "signals"}
    specs: dict[str, dict]  # tag -> {"share", "mtg"?, "signals", "requires"?}

    def tags(self) -> set[str]:
        return {*self.exclusive["tags"], *self.specs}


DANCE = Vocabulary("dance", DANCE_VOCAB_VERSION, DANCE_PACE, DANCE_VOCAB)


def flatten(entry: dict[str, Any]) -> dict[str, float]:
    """Numeric inputs of a features:v2 entry: signal features, model scalars,
    and ``mtg:<class>`` for every MTG-Jamendo class (embeddings dropped)."""
    out: dict[str, float] = {}
    for section in (entry.get("features") or {}, entry.get("models") or {}):
        for key, value in section.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                out[key] = float(value)
    for cls, score in ((entry.get("models") or {}).get("mtg_jamendo") or {}).items():
        out[f"mtg:{cls}"] = float(score)
    return out


def models_fingerprint(models: list[str]) -> str:
    """Short stable id of a model set (part of the calibration key)."""
    return hashlib.sha1(",".join(sorted(models)).encode()).hexdigest()[:12]


def _quantiles(values: list[float]) -> list[float]:
    xs = sorted(values)
    if len(xs) <= QUANTILES:
        return xs
    step = (len(xs) - 1) / (QUANTILES - 1)
    return [xs[round(i * step)] for i in range(QUANTILES)]


def _percentile(quantiles: list[float], value: float | None) -> float:
    """Fraction of the library at or below ``value`` (0.5 when unknown)."""
    if value is None or not quantiles:
        return 0.5
    return bisect_left(quantiles, value) / max(len(quantiles) - 1, 1)


def _value_at(quantiles: list[float], fraction: float) -> float:
    """Inverse of :func:`_percentile`: the value at ``fraction`` of the library."""
    if not quantiles:
        return float("inf")
    return quantiles[int(round(fraction * (len(quantiles) - 1)))]


def _compile(spec: dict) -> tuple[tuple[str, ...], tuple[tuple[str, bool, float], ...]]:
    """Spec -> (mtg input keys, ((input key, higher_is_more, weight), ...))."""
    mtg = tuple(f"mtg:{c}" for c in spec.get("mtg", []))
    signals = tuple((s[1:], s[0] == "+", float(w)) for s, w in spec.get("signals", {}).items())
    return mtg, signals


def _score(pct: dict[str, float], compiled) -> float:
    """Weighted mean of precomputed input percentiles for one compiled spec."""
    mtg, signals = compiled
    total = weighted = 0.0
    if mtg:
        weighted += sum(pct.get(k, 0.5) for k in mtg) / len(mtg)
        total += 1.0
    for key, higher, weight in signals:
        p = pct.get(key, 0.5)
        weighted += (p if higher else 1.0 - p) * weight
        total += weight
    return weighted / total if total else 0.5


@dataclass
class Calibration:
    """Library distributions needed to score and threshold one vocabulary."""

    vocab_version: str
    features_version: str
    models_fp: str
    n_tracks: int = 0
    inputs: dict[str, list[float]] = field(default_factory=dict)
    tag_scores: dict[str, list[float]] = field(default_factory=dict)
    exclusive_scores: list[float] = field(default_factory=list)

    def key(self) -> tuple[str, str, str]:
        return (self.vocab_version, self.features_version, self.models_fp)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Calibration:
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})


class Scorer:
    """Scores tracks for one vocabulary against one calibration.

    Specs are compiled and thresholds resolved once (per strictness); each
    track's input percentiles are computed once and shared by all tags.
    """

    def __init__(self, vocab: Vocabulary, cal: Calibration, strictness: float = 1.0):
        self.vocab = vocab
        self.cal = cal
        self.compiled = {tag: _compile(spec) for tag, spec in vocab.specs.items()}
        self.compiled_exclusive = _compile(vocab.exclusive)
        self.needed = sorted(
            {k for m, s in [*self.compiled.values(), self.compiled_exclusive] for k in m}
            | {k for m, s in [*self.compiled.values(), self.compiled_exclusive] for k, _, _ in s}
        )
        factor = max(strictness, 1e-6)
        self.thresholds = {
            tag: _value_at(cal.tag_scores.get(tag, []), 1.0 - min(spec["share"] / factor, 1.0))
            for tag, spec in vocab.specs.items()
        }
        ex = vocab.exclusive
        self.cuts = (
            _value_at(cal.exclusive_scores, ex["low_share"]),
            _value_at(cal.exclusive_scores, 1.0 - ex["high_share"]),
        )

    def percentiles(self, values: dict[str, float]) -> dict[str, float]:
        return {
            k: _percentile(self.cal.inputs.get(k, []), values.get(k))
            for k in self.needed
            if k in values
        }

    def raw_scores(self, values: dict[str, float]) -> tuple[float, dict[str, float]]:
        """(exclusive score, {tag: score}) for tags whose required inputs exist."""
        pct = self.percentiles(values)
        tag_scores = {
            tag: _score(pct, self.compiled[tag])
            for tag, spec in self.vocab.specs.items()
            if all(r in values for r in spec.get("requires", []))
        }
        return _score(pct, self.compiled_exclusive), tag_scores

    def tag(self, values: dict[str, float]) -> TrackTags:
        exclusive, tag_scores = self.raw_scores(values)
        low, mid, high = self.vocab.exclusive["tags"]
        axis = low if exclusive <= self.cuts[0] else high if exclusive >= self.cuts[1] else mid
        chosen = sorted(
            ((s - self.thresholds[t], t) for t, s in tag_scores.items() if s >= self.thresholds[t]),
            reverse=True,
        )
        scores = {t: round(s, 4) for t, s in tag_scores.items()}
        scores[axis] = round(exclusive, 4)
        return TrackTags(tags=[axis] + [t for _, t in chosen], scores=scores)


@dataclass
class TrackTags:
    """Scored tags for one track (no leading ``#``)."""

    tags: list[str]  # exclusive tag first, then threshold tags by margin
    scores: dict[str, float]  # score per tag (exclusive tag holds the axis score)
    notes: dict[str, str] = field(default_factory=dict)  # e.g. where a style came from


def calibrate(
    rows: Iterable[dict[str, float]],
    vocab: Vocabulary,
    features_version: str,
    models: list[str],
) -> Calibration:
    """Build a calibration from flattened feature vectors (with model outputs)."""
    rows = list(rows)
    cal = Calibration(vocab.version, features_version, models_fingerprint(models), len(rows))
    probe = Scorer(vocab, cal)  # only for its compiled input list
    cal.inputs = {
        k: _quantiles([r[k] for r in rows if k in r])
        for k in probe.needed
        if any(k in r for r in rows)
    }
    scorer = Scorer(vocab, cal)
    raw = [scorer.raw_scores(r) for r in rows]
    cal.tag_scores = {
        tag: _quantiles([scores[tag] for _, scores in raw if tag in scores]) for tag in vocab.specs
    }
    cal.exclusive_scores = _quantiles([ex for ex, _ in raw])
    return cal
