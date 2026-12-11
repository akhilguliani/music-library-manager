"""Elements (Phase 4): Earth / Water / Fire / Wind, three tiers each.

Each track gets at most one *primary* element, a *tier* inside it and, when
the runner-up is close, a *secondary* element:

* **Classifier**: ridge one-vs-rest over the cached ``features:v2`` vector
  (named features + EffNet embedding), trained on the user's hand-built
  Elements tier lists (snapshotted, see :func:`load_seeds`). Its scores are
  standardised over the whole library so the four elements are comparable.
* **Axes**: the stated definitions (Earth = rhythm/grounding, Fire =
  heat/peak, Water = vocal emotion, Wind = space OR lightness) scored like the
  dance vocabulary, as library percentiles. They get a small weight
  (``ELEMENT_RULES["axes_weight"]``) next to the classifier.
* **No clear element**: the weakest ``none_share`` of best scores get no
  element tag. **Secondary**: the runner-up is tagged too when it is within
  the margin that the closest ``second_share`` of tracks reach.
* **Unfamiliar**: tracks whose embedding is far from every seed (mean
  cosine similarity to the 5 nearest seeds in the lowest
  ``unfamiliar_share``) get no element either: the linear classifier
  extrapolates badly into genres the seeds never covered (country and rock
  landed in Wind's top tier).
* **Tier**: energy (Grouping) plus an arousal tie-break, cut into thirds
  among the library tracks of that element (Embers = the calmest Fire).

The fitted model is stored in the tag history's calibrations table, keyed by
(elements version, features version, model-set + seeds fingerprint).
Writing goes through the shared ``User2`` workflow
(:func:`.vocab_tagging.plan_tracks` / :func:`.vocab_tagging.apply_run`),
family ``elements``.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from ..config import (
    ELEMENT_RULES,
    ELEMENT_SEED_FOLDER,
    ELEMENT_SEEDS_FILE,
    ELEMENTS,
    ELEMENTS_VERSION,
)
from ..core.models import Song
from .audio_features import FEATURES_ANALYSIS_TYPE
from .dance_vocab import (
    TrackTags,
    Vocabulary,
    _compile,
    _quantiles,
    models_fingerprint,
)
from .energy_scale import (
    TrackInput,
    _design,
    _ridge,
    load_inputs,
    ridge_oof,
    standardised_design,
)
from .mik_data import path_key
from .model_suite import decode_embedding, encode_embedding
from .tag_history import TagHistory
from .vocab_tagging import VocabRun, plan_tracks

logger = logging.getLogger(__name__)

ELEMENT_NAMES: tuple[str, ...] = tuple(ELEMENTS)
# Family identity for the shared User2 workflow (scoring is this module's own).
ELEMENTS_VOCAB = Vocabulary(
    "elements",
    ELEMENTS_VERSION,
    {"tags": (*ELEMENT_NAMES, *(t for e in ELEMENT_NAMES for t in ELEMENTS[e]["tiers"]))},
    {},
)

_ALPHAS = (100.0, 300.0, 1000.0, 3000.0, 10000.0)
_UNIFORM_STD = (1.0 / 12.0) ** 0.5  # std of a library percentile
_CHUNK = 2000  # rows per design-matrix block when scoring the library
_NEUTRAL_ENERGY = 5.5
_NEIGHBOURS = 5  # seeds averaged for familiarity


# ---------------------------------------------------------------------------
# Seeds
# ---------------------------------------------------------------------------


def read_vdjfolder_paths(list_file: Path) -> list[str]:
    """Song paths of a VirtualDJ ``.vdjfolder`` list ([] if unreadable)."""
    from lxml import etree

    try:
        root = etree.parse(str(list_file)).getroot()
    except (OSError, etree.XMLSyntaxError) as e:
        logger.warning("Skipping unreadable list %s: %s", list_file, e)
        return []
    return [p for p in (s.get("path") for s in root.iter("song")) if p]


def user2_words(song: Song) -> set[str]:
    """Lower-cased User2 words (hashtags) of a song."""
    return {w.lower() for w in ((song.tags.user2 or "") if song.tags else "").split()}


def read_seed_folder(
    folder: Path, lists: tuple[str, ...] = ELEMENT_RULES["seed_lists"]
) -> dict[str, list[str]]:
    """Seed paths per element from ``<n> <Element>.subfolders/<list>.vdjfolder``.

    Only lists whose file name starts with one of ``lists`` count. A path
    seeded for more than one element is dropped (ambiguous).
    """
    found: dict[str, set[str]] = {e: set() for e in ELEMENT_NAMES}
    for sub in sorted(folder.glob("*.subfolders")):
        element = next((e for e in ELEMENT_NAMES if e in sub.name.lower()), None)
        if element is None or not sub.is_dir():
            continue
        for list_file in sorted(sub.glob("*.vdjfolder")):
            if not list_file.name.startswith(lists):
                continue
            found[element].update(path_key(p) for p in read_vdjfolder_paths(list_file))
    shared = {p for e in found for p in found[e] if sum(p in found[o] for o in found) > 1}
    return {e: sorted(paths - shared) for e, paths in found.items()}


def load_seeds(
    folder: Path = ELEMENT_SEED_FOLDER,
    snapshot: Path = ELEMENT_SEEDS_FILE,
    reseed: bool = False,
) -> dict[str, list[str]]:
    """Seed paths per element, from the snapshot (or the folder on first use).

    The snapshot keeps training independent of the folder once Phase 4 starts
    rebuilding it from its own output; ``reseed`` re-reads the folder.
    """
    if snapshot.exists() and not reseed:
        data: dict[str, list[str]] = json.loads(snapshot.read_text())["seeds"]
        return data
    seeds = read_seed_folder(folder)
    if not any(seeds.values()):
        raise ValueError(f"No element seed lists found in {folder}")
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    snapshot.write_text(
        json.dumps(
            {
                "source": str(folder),
                "lists": list(ELEMENT_RULES["seed_lists"]),
                "read_at": datetime.now().isoformat(timespec="seconds"),
                "seeds": seeds,
            },
            ensure_ascii=False,
            indent=1,
        )
    )
    return seeds


NO_ELEMENT = "none"  # label: the track has no element (a negative example)


def training_labels(
    seeds: dict[str, list[str]],
    answers: dict[str, str] | None = None,
    candidates: list[tuple[Song, str]] | None = None,
) -> dict[str, str]:
    """``path_key(local path) -> element or "none"`` from the seed lists,
    overridden by labeling answers (keyed by database path)."""
    labels = {p: e for e, paths in seeds.items() for p in paths}
    if answers and candidates:
        local_of = {song.file_path: local for song, local in candidates}
        for db_path, value in answers.items():
            if db_path in local_of and (value in ELEMENT_NAMES or value == NO_ELEMENT):
                labels[path_key(local_of[db_path])] = value
    return labels


def labels_fingerprint(labels: dict[str, str]) -> str:
    blob = json.dumps(sorted(labels.items()))
    return hashlib.sha1(blob.encode()).hexdigest()[:12]


def model_key(models: list[str], labels: dict[str, str]) -> tuple[str, str, str]:
    """Calibration key: a model, seed or label change forces a refit."""
    return (
        ELEMENTS_VERSION,
        FEATURES_ANALYSIS_TYPE,
        f"{models_fingerprint(models)}:{labels_fingerprint(labels)}",
    )


# ---------------------------------------------------------------------------
# Axes (stated definitions)
# ---------------------------------------------------------------------------

_AXES = [[_compile(spec) for spec in ELEMENTS[e]["axes"]] for e in ELEMENT_NAMES]
_AXIS_KEYS = sorted(
    {k for specs in _AXES for mtg, sig in specs for k in (*mtg, *(s for s, _, _ in sig))}
)


def _percentiles(quantiles: list[float], values: np.ndarray) -> np.ndarray:
    """Vectorised :func:`.dance_vocab._percentile` (NaN or no quantiles -> 0.5)."""
    if not quantiles:
        return np.full(values.shape, 0.5)
    q = np.asarray(quantiles)
    pct = np.searchsorted(q, values, side="left") / max(len(q) - 1, 1)
    return np.where(np.isnan(values), 0.5, pct)


def _column(inputs: list[TrackInput], key: str) -> np.ndarray:
    return np.array([inp.features.get(key, np.nan) for inp in inputs], dtype=np.float64)


def _spec_score(pct: dict[str, np.ndarray], compiled, n: int) -> np.ndarray:
    """Vectorised :func:`.dance_vocab._score` over percentile columns."""
    mtg, signals = compiled
    half = np.full(n, 0.5)
    total, weighted = 0.0, np.zeros(n)
    if mtg:
        weighted += np.mean([pct.get(k, half) for k in mtg], axis=0)
        total += 1.0
    for key, higher, weight in signals:
        p = pct.get(key, half)
        weighted += (p if higher else 1.0 - p) * weight
        total += weight
    return weighted / total if total else half


def _embedding(inp: TrackInput, dim: int) -> np.ndarray | None:
    """The track's embedding when it has the model's size, else None."""
    emb = inp.embedding
    return emb if emb is not None and len(emb) == dim else None


def _unit(m: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    result: np.ndarray = m / np.where(norms > 0, norms, 1.0)
    return result


def _tier_values(
    inputs: list[TrackInput], energies: list[int | None], arousal_q: list[float]
) -> np.ndarray:
    """Energy plus an arousal tie-break within ±0.5 (feel inside a level)."""
    base = np.array([_NEUTRAL_ENERGY if e is None else float(e) for e in energies])
    return base + _percentiles(arousal_q, _column(inputs, "arousal")) - 0.5


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------


@dataclass
class ElementModel:
    version: str
    features_version: str
    models_fp: str  # "<models fingerprint>:<seeds fingerprint>"
    keys: list[str]
    emb_dim: int
    center: list[float]
    scale: list[float]
    coef: list[list[float]]  # (features, elements), on standardised inputs
    intercept: list[float]
    alpha: float
    n_train: int
    axes_weight: float
    n_tracks: int = 0  # library tracks the score distributions came from
    seed_embeddings: list[str] = field(default_factory=list)  # unit vectors, base64 f16
    unfamiliar_cut: float = float("-inf")
    clf_mean: list[float] = field(default_factory=list)
    clf_std: list[float] = field(default_factory=list)
    axis_inputs: dict[str, list[float]] = field(default_factory=dict)
    axis_quantiles: list[list[float]] = field(default_factory=list)
    none_cut: float = float("-inf")
    margin: float = 0.0
    tier_cuts: dict[str, list[float]] = field(default_factory=dict)
    cv: dict[str, Any] = field(default_factory=dict)

    def key(self) -> tuple[str, str, str]:
        return (self.version, self.features_version, self.models_fp)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ElementModel:
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})

    # -- scoring -------------------------------------------------------------

    def _classifier(self, inputs: list[TrackInput]) -> np.ndarray:
        """Raw one-vs-rest scores (n, elements), scored in blocks."""
        center = np.asarray(self.center)
        w = np.asarray(self.coef) / np.asarray(self.scale)[:, None]
        b = np.asarray(self.intercept) - center @ w
        out = np.empty((len(inputs), len(ELEMENT_NAMES)))
        for i in range(0, len(inputs), _CHUNK):
            block = inputs[i : i + _CHUNK]
            out[i : i + len(block)] = _design(block, self.keys, self.emb_dim, center) @ w + b
        return out

    def _axes(self, inputs: list[TrackInput]) -> np.ndarray:
        """Best axis score per element (weighted mean of input percentiles)."""
        n = len(inputs)
        pct = {k: _percentiles(q, _column(inputs, k)) for k, q in self.axis_inputs.items()}
        cols = [np.max([_spec_score(pct, c, n) for c in specs], axis=0) for specs in _AXES]
        return np.stack(cols, axis=1).reshape(n, len(ELEMENT_NAMES))

    def _blend(self, clf: np.ndarray, axes: np.ndarray) -> np.ndarray:
        z = (clf - np.asarray(self.clf_mean)) / np.asarray(self.clf_std)
        pct = np.stack(
            [_percentiles(q, axes[:, j]) for j, q in enumerate(self.axis_quantiles)], axis=1
        ).reshape(axes.shape)
        za = (pct - 0.5) / _UNIFORM_STD
        result: np.ndarray = (1.0 - self.axes_weight) * z + self.axes_weight * za
        return result

    def familiarity(self, inputs: list[TrackInput]) -> np.ndarray:
        """Mean cosine similarity to the nearest seeds (-1 without embedding)."""
        out = np.full(len(inputs), -1.0)
        if not self.seed_embeddings:
            return out
        seeds = np.stack([decode_embedding(e) for e in self.seed_embeddings])
        k = min(_NEIGHBOURS, len(seeds))
        found = [(i, _embedding(inp, seeds.shape[1])) for i, inp in enumerate(inputs)]
        rows = [(i, e) for i, e in found if e is not None]
        for start in range(0, len(rows), _CHUNK):
            block = rows[start : start + _CHUNK]
            idx = [i for i, _ in block]
            emb = _unit(np.stack([e for _, e in block]))
            sims = emb @ seeds.T
            out[idx] = np.partition(sims, -k, axis=1)[:, -k:].mean(axis=1)
        return out

    def scores(self, inputs: list[TrackInput]) -> np.ndarray:
        """Combined, library-standardised score per element (n, elements)."""
        return self._blend(self._classifier(inputs), self._axes(inputs))

    def assign(
        self, inputs: dict[str, TrackInput], energies: dict[str, int | None]
    ) -> dict[str, TrackTags]:
        """Element tags per path: ``[element, tier, secondary?]`` or none."""
        paths = list(inputs)
        listed = [inputs[p] for p in paths]
        combined = self.scores(listed)
        familiar = self.familiarity(listed)
        ranks = np.argsort(-combined, axis=1)[:, :2]
        values = _tier_values(
            listed, [energies.get(p) for p in paths], self.axis_inputs.get("arousal", [])
        )
        out = {}
        for path, row, (top, second), value, fam in zip(
            paths, combined, ranks.tolist(), values, familiar
        ):
            scores = {e: round(float(v), 3) for e, v in zip(ELEMENT_NAMES, row)}
            scores["familiarity"] = round(float(fam), 3)
            if row[top] < self.none_cut or fam < self.unfamiliar_cut:
                out[path] = TrackTags(tags=[], scores=scores)
                continue
            element = ELEMENT_NAMES[top]
            tier = sum(value > c for c in self.tier_cuts.get(element, []))
            tags = [element, ELEMENTS[element]["tiers"][tier]]
            if row[top] - row[second] <= self.margin and row[second] >= self.none_cut:
                tags.append(ELEMENT_NAMES[second])
            scores["tier_value"] = round(float(value), 3)
            out[path] = TrackTags(tags=tags, scores=scores)
        return out


def fit_elements(
    inputs: dict[str, TrackInput],
    labels: dict[str, str],
    energies: dict[str, int | None],
    features_version: str,
    models: list[str],
    *,
    rules: dict = ELEMENT_RULES,
    folds: int = 5,
    seed: int = 0,
) -> ElementModel:
    """Train on labeled tracks (``path_key -> element | "none"``; a "none"
    row is a negative for every element); calibrate on all tracks."""
    code = {e: i for i, e in enumerate(ELEMENT_NAMES)} | {NO_ELEMENT: -1}
    found = {p: code.get(labels.get(path_key(p), ""), None) for p in inputs}
    train_paths = [p for p, c in found.items() if c is not None]
    classes = np.array([found[p] for p in train_paths], dtype=int)
    counts = np.bincount(classes[classes >= 0], minlength=len(ELEMENT_NAMES))
    if counts.min() < 2 * folds:
        have = dict(zip(ELEMENT_NAMES, counts.tolist()))
        raise ValueError(f"Need at least {2 * folds} seed tracks per element, got {have}")

    train = [inputs[p] for p in train_paths]
    keys, emb_dim, z, center, scale = standardised_design(train)
    y = np.zeros((len(classes), len(ELEMENT_NAMES)))
    has_element = classes >= 0
    y[has_element, classes[has_element]] = 1.0

    # Alpha by k-fold CV accuracy on the element-labeled rows.
    gram = z.T @ z
    oof = ridge_oof(z, y, gram, _ALPHAS, folds, seed)[:, has_element]
    element_classes = classes[has_element]
    accuracy = (oof.argmax(axis=2) == element_classes).mean(axis=1)
    best = int(np.argmax(accuracy))
    pred_cv = oof[best].argmax(axis=1)

    mu = y.mean(axis=0)
    coef = _ridge(gram, z.T @ (y - mu), [_ALPHAS[best]])[0]
    del z, gram
    model = ElementModel(
        version=ELEMENTS_VERSION,
        features_version=features_version,
        models_fp=model_key(models, labels)[2],
        keys=keys,
        emb_dim=emb_dim,
        center=[float(v) for v in center],
        scale=[float(v) for v in scale],
        coef=coef.tolist(),
        intercept=[float(v) for v in mu],
        alpha=_ALPHAS[best],
        n_train=len(train),
        axes_weight=float(rules["axes_weight"]),
        cv={
            "accuracy": round(float(accuracy[best]), 3),
            "recall": {
                e: round(float(np.mean(pred_cv[element_classes == i] == i)), 3)
                for i, e in enumerate(ELEMENT_NAMES)
            },
            "seeds": dict(zip(ELEMENT_NAMES, counts.tolist())),
            "negatives": int((~has_element).sum()),
            "folds": folds,
        },
    )

    # Library calibration: classifier and axis distributions, then the
    # none / unfamiliar / secondary cuts and per-element tier thirds.
    paths = list(inputs)
    everyone = [inputs[p] for p in paths]
    model.n_tracks = len(everyone)
    seed_vectors = [
        e
        for e in (_embedding(inp, emb_dim) for inp, ok in zip(train, has_element) if ok)
        if e is not None
    ]
    model.seed_embeddings = [encode_embedding(v) for v in _unit(np.stack(seed_vectors))]
    familiar = model.familiarity(everyone)
    model.unfamiliar_cut = float(np.quantile(familiar, rules["unfamiliar_share"]))
    clf = model._classifier(everyone)
    model.clf_mean = clf.mean(axis=0).tolist()
    std = clf.std(axis=0)
    model.clf_std = np.where(std > 1e-9, std, 1.0).tolist()
    for k in _AXIS_KEYS:
        observed = [inp.features[k] for inp in everyone if k in inp.features]
        if observed:
            model.axis_inputs[k] = _quantiles(observed)
    axes = model._axes(everyone)
    model.axis_quantiles = [_quantiles(axes[:, j].tolist()) for j in range(len(ELEMENT_NAMES))]
    combined = model._blend(clf, axes)
    ranked = np.sort(combined, axis=1)
    top, runner_up = ranked[:, -1], ranked[:, -2]
    model.none_cut = float(np.quantile(top, rules["none_share"]))
    model.margin = float(np.quantile(top - runner_up, rules["second_share"]))
    primary = combined.argmax(axis=1)
    values = _tier_values(
        everyone, [energies.get(p) for p in paths], model.axis_inputs.get("arousal", [])
    )
    assigned = (top >= model.none_cut) & (familiar >= model.unfamiliar_cut)
    for i, e in enumerate(ELEMENT_NAMES):
        mine = values[assigned & (primary == i)]
        if len(mine):
            model.tier_cuts[e] = [float(v) for v in np.quantile(mine, [1 / 3, 2 / 3])]
    return model


# ---------------------------------------------------------------------------
# Preview / apply (the shared User2 workflow)
# ---------------------------------------------------------------------------


def has_element_tag(song: Song) -> bool:
    """True when User2 already holds any element hashtag (any case)."""
    words = user2_words(song)
    return any(f"#{e}" in words for e in ELEMENT_NAMES)


def current_model(
    candidates: list[tuple[Song, str]],
    history: TagHistory,
    cache,
    models: list[str],
    labels: dict[str, str],
    *,
    recalibrate: bool = False,
) -> tuple[ElementModel, int, bool, dict[str, TrackInput]]:
    """``(model, model_id, newly_fitted, inputs of every candidate)``: the
    stored model for these labels, fitted and stored if missing."""
    inputs = load_inputs(cache, [local for _, local in candidates], with_mik=False)
    stored = None if recalibrate else history.latest_calibration(model_key(models, labels))
    if stored:
        return ElementModel.from_dict(stored[1]), stored[0], False, inputs
    energies = {local: song.energy for song, local in candidates}
    model = fit_elements(inputs, labels, energies, FEATURES_ANALYSIS_TYPE, models)
    model_id = history.save_calibration(model.key(), model.n_tracks, model.to_dict())
    return model, model_id, True, inputs


def prepare_elements(
    candidates: list[tuple[Song, str]],
    scope: list[tuple[Song, str]],
    history: TagHistory,
    cache,
    models: list[str],
    labels: dict[str, str],
    *,
    recalibrate: bool = False,
) -> VocabRun:
    """Reuse the stored model for this key or fit one on every candidate;
    tag and plan the tracks in ``scope``. ``labels`` from :func:`training_labels`."""
    model, model_id, newly, all_inputs = current_model(
        candidates, history, cache, models, labels, recalibrate=recalibrate
    )
    in_scope = {local for _, local in scope}
    inputs = {p: v for p, v in all_inputs.items() if p in in_scope}
    tagged = model.assign(inputs, {local: song.energy for song, local in candidates})
    plans = plan_tracks(scope, tagged, ELEMENTS_VOCAB.name, history)
    return VocabRun(ELEMENTS_VOCAB, models, 1.0, model, model_id, newly, len(inputs), plans)


def cv_predictions(
    inputs: dict[str, TrackInput], labels: dict[str, str], alpha: float, folds: int = 5
) -> dict[str, str]:
    """Cross-validated element for every element-labeled input path (what the
    model says about each labeled track when it did not train on it)."""
    paths = [p for p in inputs if labels.get(path_key(p)) in ELEMENT_NAMES]
    if len(paths) < folds:
        return {}
    classes = np.array([ELEMENT_NAMES.index(labels[path_key(p)]) for p in paths])
    _, _, z, _, _ = standardised_design([inputs[p] for p in paths])
    y = np.eye(len(ELEMENT_NAMES))[classes]
    oof = ridge_oof(z, y, z.T @ z, [alpha], folds, 0)[0]
    return {p: ELEMENT_NAMES[i] for p, i in zip(paths, oof.argmax(axis=1).tolist())}
