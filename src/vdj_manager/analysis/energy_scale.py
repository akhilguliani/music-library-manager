"""Energy 1-10 learned from Mixed In Key (Phase 2).

MIK's energy is trusted but clusters at 4-7. A ridge regression over the
cached ``features:v2`` vector (signal features, model scalars, MTG classes
and the EffNet embedding) learns MIK's scale, so tracks MIK never analysed
get an estimate too. Each track then gets a *combined* score:

* MIK tracks: the MIK level, nudged within ±0.49 by MIK's own energy
  segments (length-weighted mean; the model without segments), plus a small
  model term that breaks ties. The MIK order between levels is never
  changed.
* Other tracks: the model prediction.

Two calibrations are offered:

``spread``
    Library deciles of the combined score: 10% of tracks per level, so
    1-3 and 8-10 are actually used.
``mik``
    MIK's own scale: MIK tracks keep their value; the rest are mapped onto
    MIK's distribution by percentile (removes regression shrinkage).

The fitted model is stored in the tag history's calibrations table keyed
by (energy version, features version, model-set fingerprint).
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from ..config import ENERGY_SCALE_VERSION
from ..core.models import Song
from .audio_features import FEATURES_ANALYSIS_TYPE
from .dance_vocab import _percentile, _quantiles, _value_at, flatten, models_fingerprint
from .feature_store import load_cached_batch
from .mik_data import load_mik_records
from .model_suite import decode_embedding
from .tag_history import TagHistory

_ALPHAS = (1.0, 10.0, 100.0, 300.0, 1000.0, 3000.0, 10000.0)
# Nudge weights sum below 0.5 so every MIK track stays inside its MIK level.
_DETAIL_WEIGHT, _TIE_WEIGHT = 0.4, 0.09


@dataclass
class TrackInput:
    features: dict[str, float]
    embedding: np.ndarray | None
    mik: int | None
    detail: float | None  # length-weighted mean of MIK energy segments


@dataclass
class EnergyScore:
    predicted: float
    combined: float
    spread: int
    mik_scale: int
    source: str  # "mik" or "model"

    def level(self, scale: str) -> int:
        return self.spread if scale == "spread" else self.mik_scale


def segment_mean(segments: list[list[float]]) -> float | None:
    """Length-weighted mean of MIK ``[start, length, energy]`` segments."""
    total = sum(length for _, length, _ in segments)
    if total <= 0:
        return None
    return sum(length * energy for _, length, energy in segments) / total


def load_inputs(cache, paths: list[str], with_mik: bool = True) -> dict[str, TrackInput]:
    """Model inputs for every track with cached model outputs."""
    entries = load_cached_batch(cache, paths)
    mik = load_mik_records(cache, list(entries)) if with_mik else {}
    out = {}
    for path, entry in entries.items():
        emb = (entry.get("models") or {}).get("embedding")
        rec = mik.get(path) or {}
        energy = rec.get("energy")
        out[path] = TrackInput(
            features=flatten(entry),
            embedding=decode_embedding(emb) if emb else None,
            mik=int(energy) if energy is not None else None,
            detail=segment_mean(rec.get("segments") or []) if energy is not None else None,
        )
    return out


def model_key(models: list[str]) -> tuple[str, str, str]:
    """Calibration key of the energy model for the current model set."""
    return (ENERGY_SCALE_VERSION, FEATURES_ANALYSIS_TYPE, models_fingerprint(models))


def _ridge(gram: np.ndarray, zy: np.ndarray, alphas) -> list[np.ndarray]:
    """Ridge coefficients for each alpha from Z'Z and Z'y (Z standardised)."""
    eye = np.eye(gram.shape[0])
    return [np.linalg.solve(gram + a * eye, zy) for a in alphas]


def ridge_oof(
    z: np.ndarray, y: np.ndarray, gram: np.ndarray, alphas, folds: int, seed: int
) -> np.ndarray:
    """Out-of-fold ridge predictions, shape ``(len(alphas), *y.shape)``.

    ``y`` may be a vector or a one-hot matrix; each fold's Gram is the full
    ``gram`` (Z'Z) minus its held-out rows.
    """
    order = np.random.default_rng(seed).permutation(len(y))
    fold_of = np.empty(len(y), dtype=int)
    fold_of[order] = np.arange(len(y)) % folds
    oof = np.zeros((len(alphas), *y.shape))
    for f in range(folds):
        tr, te = fold_of != f, fold_of == f
        mu = y[tr].mean(axis=0)
        z_te = z[te]
        coefs = _ridge(gram - z_te.T @ z_te, z[tr].T @ (y[tr] - mu), alphas)
        for a, coef in enumerate(coefs):
            oof[a, te] = z_te @ coef + mu
    return oof


def _spearman(a: np.ndarray, b: np.ndarray) -> float:
    ra, rb = np.argsort(np.argsort(a)), np.argsort(np.argsort(b))
    return float(np.corrcoef(ra, rb)[0, 1])


@dataclass
class EnergyModel:
    version: str
    features_version: str
    models_fp: str
    keys: list[str]
    emb_dim: int
    center: list[float]
    scale: list[float]
    coef: list[float]
    intercept: float
    alpha: float
    n_train: int
    cv: dict[str, float] = field(default_factory=dict)
    pred_quantiles: list[float] = field(default_factory=list)
    mik_quantiles: list[float] = field(default_factory=list)
    spread_cuts: list[float] = field(default_factory=list)

    def key(self) -> tuple[str, str, str]:
        return (self.version, self.features_version, self.models_fp)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EnergyModel:
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})

    # -- inference -----------------------------------------------------------

    def predict(self, inputs: list[TrackInput]) -> np.ndarray:
        # Standardisation folded into the weights (no full-size temporaries).
        center = np.asarray(self.center)
        w = np.asarray(self.coef) / np.asarray(self.scale)
        x = _design(inputs, self.keys, self.emb_dim, center)
        return x @ w + (self.intercept - center @ w)

    def score(self, inputs: dict[str, TrackInput]) -> dict[str, EnergyScore]:
        paths = list(inputs)
        preds = self.predict([inputs[p] for p in paths])
        out = {}
        for path, pred in zip(paths, preds):
            inp = inputs[path]
            combined = _combined(inp, float(pred))
            if inp.mik is not None:
                mik_scale, source = inp.mik, "mik"
            else:
                pct = _percentile(self.pred_quantiles, float(pred))
                mik_scale, source = round(_value_at(self.mik_quantiles, pct)), "model"
            out[path] = EnergyScore(
                predicted=round(float(pred), 3),
                combined=round(combined, 3),
                spread=1 + bisect_right(self.spread_cuts, combined),  # 9 cuts -> 1..10
                mik_scale=min(max(mik_scale, 1), 10),
                source=source,
            )
        return out


def _design(
    inputs: list[TrackInput], keys: list[str], emb_dim: int, fill: np.ndarray
) -> np.ndarray:
    """Design matrix (named features then embedding); gaps take ``fill``."""
    nan = math.nan
    named = np.array([[inp.features.get(k, nan) for k in keys] for inp in inputs], dtype=np.float64)
    named = named.reshape(len(inputs), len(keys))
    emb = np.full((len(inputs), emb_dim), nan)
    for i, inp in enumerate(inputs):
        if inp.embedding is not None and len(inp.embedding) == emb_dim:
            emb[i] = inp.embedding
    x = np.hstack([named, emb])
    return np.where(np.isfinite(x), x, fill)


def standardised_design(
    train: list[TrackInput],
) -> tuple[list[str], int, np.ndarray, np.ndarray, np.ndarray]:
    """(keys, embedding size, standardised design, centre, scale) for ``train``.

    Centre = median of observed values (also the fill for missing ones).
    """
    keys = sorted({k for inp in train for k in inp.features})
    emb_dim = max((len(inp.embedding) for inp in train if inp.embedding is not None), default=0)
    z = _design(train, keys, emb_dim, np.full(len(keys) + emb_dim, np.nan))
    center = np.nanmedian(z, axis=0)
    center = np.where(np.isfinite(center), center, 0.0)
    np.copyto(z, center, where=np.isnan(z))
    scale = z.std(axis=0)
    scale = np.where(scale > 1e-9, scale, 1.0)
    z -= center  # standardised in place
    z /= scale
    return keys, emb_dim, z, center, scale


def _combined(inp: TrackInput, pred: float) -> float:
    if inp.mik is None:
        return pred
    # Smooth, bounded nudges: segments (or the model, without segments) move
    # a track within its MIK level; a small model term breaks the many exact
    # ties (segments equal to the track value) so deciles split evenly.
    detail = inp.detail if inp.detail is not None else pred
    nudge = _DETAIL_WEIGHT * np.tanh(detail - inp.mik) + _TIE_WEIGHT * np.tanh(pred - inp.mik)
    return inp.mik + float(nudge)


def fit_energy(
    inputs: dict[str, TrackInput],
    features_version: str,
    models: list[str],
    *,
    folds: int = 5,
    seed: int = 0,
) -> EnergyModel:
    """Fit on tracks with MIK energy; calibrate both scales on all tracks."""
    train = [inp for inp in inputs.values() if inp.mik is not None]
    if len(train) < 2 * folds:
        raise ValueError(f"Need at least {2 * folds} tracks with MIK energy, got {len(train)}")
    keys, emb_dim, z, center, scale = standardised_design(train)
    y = np.array([inp.mik for inp in train], dtype=np.float64)

    # Choose alpha by k-fold CV (out-of-fold predictions also give the report).
    gram = z.T @ z
    oof = ridge_oof(z, y, gram, _ALPHAS, folds, seed)
    errors = np.abs(oof - y).mean(axis=1)
    best = int(np.argmin(errors))
    pred_cv = oof[best]

    mu = y.mean()
    coef = _ridge(gram, z.T @ (y - mu), [_ALPHAS[best]])[0]
    model = EnergyModel(
        version=ENERGY_SCALE_VERSION,
        features_version=features_version,
        models_fp=models_fingerprint(models),
        keys=keys,
        emb_dim=emb_dim,
        center=[float(v) for v in center],
        scale=[float(v) for v in scale],
        coef=[float(v) for v in coef],
        intercept=float(mu),
        alpha=_ALPHAS[best],
        n_train=len(train),
        cv={
            "spearman": round(_spearman(pred_cv, y), 3),
            "mae": round(float(np.abs(pred_cv - y).mean()), 3),
            "exact": round(float(np.mean(np.round(pred_cv) == y)), 3),
            "within1": round(float(np.mean(np.abs(np.round(pred_cv) - y) <= 1)), 3),
        },
    )
    everyone = list(inputs.values())
    preds = model.predict(everyone)
    combined = np.array([_combined(inp, float(p)) for inp, p in zip(everyone, preds)])
    model.pred_quantiles = _quantiles(preds.tolist())
    model.mik_quantiles = _quantiles(y.tolist())
    model.spread_cuts = [round(float(v), 4) for v in np.quantile(combined, np.arange(1, 10) / 10)]
    return model


# ---------------------------------------------------------------------------
# Preview / apply
# ---------------------------------------------------------------------------


@dataclass
class EnergyRun:
    model: EnergyModel
    model_id: int
    newly_fitted: bool
    scores: dict[str, EnergyScore]  # by local path


def prepare_energy(
    candidates: list[tuple[Song, str]],
    history: TagHistory,
    cache,
    models: list[str],
    *,
    recalibrate: bool = False,
) -> EnergyRun:
    """Reuse the stored model for this (version, features, models) key, or
    fit one on every candidate; score every candidate."""
    inputs = load_inputs(cache, [local for _, local in candidates])
    stored = None if recalibrate else history.latest_calibration(model_key(models))
    if stored:
        model_id, model, newly = stored[0], EnergyModel.from_dict(stored[1]), False
    else:
        model = fit_energy(inputs, FEATURES_ANALYSIS_TYPE, models)
        model_id = history.save_calibration(model.key(), model.n_train, model.to_dict())
        newly = True
    return EnergyRun(model, model_id, newly, model.score(inputs))


@dataclass
class EnergyChange:
    song: Song
    current: int | None
    new: int
    score: EnergyScore
    raw: str  # Grouping text before the change (e.g. "Energy 5")


def plan_energy(
    scope: list[tuple[Song, str]],
    scores: dict[str, EnergyScore],
    scale: str,
    overwrite: bool = False,
) -> tuple[list[EnergyChange], Counter[str]]:
    """Grouping changes for ``scale``.

    Empty Grouping is filled; an existing energy value is replaced only with
    ``overwrite``; Grouping holding anything other than an energy value is
    never touched. Legacy ``Energy N`` text is always rewritten as plain
    ``N`` (same value), even when the value itself is kept. Returns the
    changes and a count per outcome.
    """
    changes: list[EnergyChange] = []
    stats: Counter[str] = Counter()
    for song, local in scope:
        score = scores.get(local)
        if score is None:
            stats["no features"] += 1
            continue
        raw = ((song.tags.grouping if song.tags else None) or "").strip()
        current = song.energy
        new = score.level(scale)
        if raw and current is None:
            stats["kept (not an energy value)"] += 1
            continue
        if current is None:
            outcome = "fill empty"
        elif overwrite and current != new:
            outcome = "replace"
        else:
            outcome = "unchanged" if current == new else "kept (has energy; --overwrite to replace)"
            new = current
            if raw != str(new):
                outcome = "normalise 'Energy N' to N"
        if raw != str(new):
            changes.append(EnergyChange(song, current, new, score, raw))
        stats[outcome] += 1
    return changes, stats


def apply_energy(
    db,
    db_path: Path,
    run: EnergyRun,
    changes: list[EnergyChange],
    scale: str,
    history: TagHistory,
    models: list[str],
) -> int:
    """Back up, record history (family ``energy``), write Grouping, save."""
    from ..core.database import prepare_write

    prepare_write(db_path, label="pre_energy")
    run_id = history.start_run(
        vocab="energy",
        vocab_version=ENERGY_SCALE_VERSION,
        features_version=FEATURES_ANALYSIS_TYPE,
        models=models,
        calibration_id=run.model_id,
        strictness=1.0,
        db_path=str(db_path),
        params={"scale": scale},
    )
    history.record_changes(
        run_id,
        "energy",
        [
            (
                c.song.file_path,
                [str(c.new)],
                {c.raw: "replaced" if c.current != c.new else "format"} if c.raw else {},
                [],
                {str(c.new): c.score.combined},
            )
            for c in changes
        ],
    )
    for c in changes:
        db.update_song_tags(c.song.file_path, Grouping=str(c.new))
    db.save()
    return run_id
