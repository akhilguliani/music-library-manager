"""Ridge models on features:v2 (named features + EffNet embedding).

The shared ridge code: model inputs (:class:`TrackInput`), the design
matrix, ridge solves and out-of-fold predictions (energy scale, elements),
plus :class:`LinearModel` for the label-trained classifiers.

Shared by the label-trained models (style, personal hashtags): fit with the
alpha chosen by k-fold cross-validation, store as plain lists (JSON in the
tag history's calibrations table), score the library in blocks.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np


@dataclass
class TrackInput:
    features: dict[str, float]
    embedding: np.ndarray | None
    mik: int | None
    detail: float | None  # length-weighted mean of MIK energy segments


def ridge_coefs(gram: np.ndarray, zy: np.ndarray, alphas) -> list[np.ndarray]:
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
        coefs = ridge_coefs(gram - z_te.T @ z_te, z[tr].T @ (y[tr] - mu), alphas)
        for a, coef in enumerate(coefs):
            oof[a, te] = z_te @ coef + mu
    return oof


def design_matrix(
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
    z = design_matrix(train, keys, emb_dim, np.full(len(keys) + emb_dim, np.nan))
    center = np.nanmedian(z, axis=0)
    center = np.where(np.isfinite(center), center, 0.0)
    np.copyto(z, center, where=np.isnan(z))
    scale = z.std(axis=0)
    scale = np.where(scale > 1e-9, scale, 1.0)
    z -= center  # standardised in place
    z /= scale
    return keys, emb_dim, z, center, scale


ALPHAS = (100.0, 300.0, 1000.0, 3000.0, 10000.0)
_CHUNK = 2000  # rows per design-matrix block when scoring


def auc(scores: np.ndarray, positive: np.ndarray) -> float:
    """Area under the ROC curve (rank formulation; ties count half)."""
    from scipy.stats import rankdata

    pos = np.asarray(positive, dtype=bool)
    n_pos, n_neg = int(pos.sum()), int((~pos).sum())
    if not n_pos or not n_neg:
        return float("nan")
    ranks = rankdata(scores)
    return float((ranks[pos].sum() - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg))


def accuracy(oof: np.ndarray, y: np.ndarray) -> float:
    """Share of rows whose top-scoring column is their class."""
    return float((oof.argmax(axis=1) == y.argmax(axis=1)).mean())


def mean_auc(oof: np.ndarray, y: np.ndarray) -> float:
    """Mean one-vs-rest AUC over the columns."""
    return float(np.nanmean([auc(oof[:, j], y[:, j]) for j in range(y.shape[1])]))


@dataclass
class LinearModel:
    keys: list[str]  # named features, then ``emb_dim`` embedding values
    emb_dim: int
    center: list[float]
    scale: list[float]
    coef: list[list[float]]  # (features, outputs) on standardised inputs
    intercept: list[float]
    alpha: float  # fit_linear_per_output: the largest; per-output alphas are returned

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LinearModel:
        return cls(**{k: data[k] for k in cls.__dataclass_fields__})

    def scores(self, inputs: list[TrackInput]) -> np.ndarray:
        """Raw scores (n, outputs), computed in blocks."""
        center = np.asarray(self.center)
        w = np.asarray(self.coef) / np.asarray(self.scale)[:, None]
        b = np.asarray(self.intercept) - center @ w
        out = np.empty((len(inputs), w.shape[1]))
        for i in range(0, len(inputs), _CHUNK):
            block = inputs[i : i + _CHUNK]
            out[i : i + len(block)] = design_matrix(block, self.keys, self.emb_dim, center) @ w + b
        return out


def _cv_design(train: list[TrackInput], y: np.ndarray, alphas, folds: int, seed: int):
    """Standardised design, its gram matrix and out-of-fold scores per alpha."""
    keys, emb_dim, z, center, scale = standardised_design(train)
    gram = z.T @ z
    return keys, emb_dim, z, center, scale, gram, ridge_oof(z, y, gram, alphas, folds, seed)


def _linear_model(keys, emb_dim, center, scale, coef, mu, alpha: float) -> LinearModel:
    return LinearModel(
        keys=keys,
        emb_dim=emb_dim,
        center=[float(v) for v in center],
        scale=[float(v) for v in scale],
        coef=coef.tolist(),
        intercept=[float(v) for v in mu],
        alpha=alpha,
    )


def fit_linear(
    train: list[TrackInput],
    y: np.ndarray,
    metric: Callable[[np.ndarray, np.ndarray], float] = accuracy,
    *,
    alphas: tuple[float, ...] = ALPHAS,
    folds: int = 5,
    seed: int = 0,
) -> tuple[LinearModel, np.ndarray, float]:
    """Fit ridge on ``train`` against ``y`` (n, outputs); alpha by the best
    cross-validated ``metric``. Returns (model, out-of-fold scores, metric)."""
    keys, emb_dim, z, center, scale, gram, oof = _cv_design(train, y, alphas, folds, seed)
    results = [metric(o, y) for o in oof]
    best = int(np.nanargmax(results))
    mu = y.mean(axis=0)
    coef = ridge_coefs(gram, z.T @ (y - mu), [alphas[best]])[0]
    model = _linear_model(keys, emb_dim, center, scale, coef, mu, alphas[best])
    return model, oof[best], results[best]


def fit_linear_per_output(
    train: list[TrackInput],
    y: np.ndarray,
    *,
    alphas: tuple[float, ...] = ALPHAS,
    folds: int = 5,
    seed: int = 0,
) -> tuple[LinearModel, np.ndarray, list[float], list[float]]:
    """Like ``fit_linear`` with binary outputs, but each output gets its own
    alpha (best cross-validated AUC). Returns (model, oof scores, AUCs, alphas)."""
    keys, emb_dim, z, center, scale, gram, oof = _cv_design(train, y, alphas, folds, seed)
    aucs = np.array([[auc(o[:, j], y[:, j]) for j in range(y.shape[1])] for o in oof])
    best = np.nanargmax(np.nan_to_num(aucs, nan=-1.0), axis=0)
    mu = y.mean(axis=0)
    rhs = z.T @ (y - mu)
    coef = np.empty((z.shape[1], y.shape[1]))
    for a in np.unique(best):
        cols = np.flatnonzero(best == a)
        coef[:, cols] = ridge_coefs(gram, rhs[:, cols], [alphas[a]])[0]
    chosen = [alphas[a] for a in best]
    model = _linear_model(keys, emb_dim, center, scale, coef, mu, max(chosen))
    best_oof = np.stack([oof[a][:, j] for j, a in enumerate(best)], axis=1)
    return model, best_oof, [float(aucs[a, j]) for j, a in enumerate(best)], chosen


def share_offsets(
    scores: np.ndarray, target: np.ndarray, steps: int = 100, tol: float = 0.002
) -> np.ndarray:
    """Per-class offsets so the argmax shares of ``scores + offsets`` match
    ``target`` (ridge on one-hot targets under-predicts small classes).
    Fitted on out-of-fold scores; stops once every share is within ``tol``."""
    offsets = np.zeros(scores.shape[1])
    step = 0.5 * float(scores.std())
    for _ in range(steps):
        counts = np.bincount((scores + offsets).argmax(axis=1), minlength=len(target))
        gap = target - counts / len(scores)
        if np.abs(gap).max() <= tol:
            break
        offsets += step * gap
    return offsets
