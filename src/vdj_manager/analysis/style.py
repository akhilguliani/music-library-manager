"""Style (Phase 6): one tag per track, ``#zouk`` / ``#kizomba`` / ``#fusion``.

Labels come from what the user already wrote (``STYLE_RULES``):

* **strong** — a title / file-name cue ("Zouk Remix", "Kizomba Edit"), an
  explicit Genre (Zouk, Kizomba, Zoukable ...), a hand tag (``#Kiz``) or a
  Labeling-tab answer. A strong label decides the track's tag.
* **weak** — any other Genre (Pop, R&B ... → fusion) or a folder keyword.
  Weak labels only train the classifier; when two weak labels disagree
  (Genre "Pop" in a "ZOUK 2022" folder: original or remix?) the track is
  left out of training.

A ridge classifier on features:v2 (:mod:`.linear_model`) tags every track
without a strong label. The model is stored in the tag history's
calibrations table, keyed by version, features, models and a labels
fingerprint, so new labels (or answers) force a refit.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np

from ..config import STYLE_RULES, STYLE_VERSION, STYLES
from ..core.models import Song
from .audio_features import FEATURES_ANALYSIS_TYPE
from .dance_vocab import TrackTags, Vocabulary
from .elements import user2_words
from .energy_scale import load_inputs
from .linear_model import LinearModel, TrackInput, auc, fit_linear, share_offsets
from .tag_history import TagHistory
from .vocab_tagging import VocabRun, cached_calibration, labeled_model_key, plan_tracks

STYLE_VOCAB = Vocabulary("style", STYLE_VERSION, {"tags": STYLES}, {})


@dataclass(frozen=True)
class StyleLabel:
    style: str | None
    strong: bool = False
    source: str = "none"  # title | hand | genre | path | answer | none


def _compile(rules: dict) -> dict:
    flags = re.IGNORECASE
    return {
        **rules,
        "title": [(re.compile(p, flags), style) for p, style in rules["title"]],
        "path": [(re.compile(p, flags), style) for p, style in rules["path"]],
        "genre_ignore_patterns": [re.compile(p) for p in rules["genre_ignore_patterns"]],
    }


_RULES = _compile(STYLE_RULES)


def _match(patterns: list[tuple[re.Pattern, str]], text: str) -> str | None:
    return next((style for pattern, style in patterns if pattern.search(text)), None)


def _genre(genre: str) -> StyleLabel:
    g = genre.strip().lower()
    if not g or g in _RULES["genre_ignore"]:
        return StyleLabel(None)
    if any(p.search(g) for p in _RULES["genre_ignore_patterns"]):
        return StyleLabel(None)
    for needle, style in _RULES["genre_strong"]:
        if needle in g:
            return StyleLabel(style, strong=style is not None, source="genre")
    return StyleLabel("fusion", source="genre")


def song_label(song: Song) -> StyleLabel:
    """The style the user's own data gives this track (see module doc).
    ``source`` of a weak label is informational only."""
    tags = song.tags
    path = song.file_path.replace("\\", "/")
    folder, _, filename = path.rpartition("/")
    title = f"{(tags.title or '') if tags else ''} {filename.rsplit('.', 1)[0]}"
    if style := _match(_RULES["title"], title):
        return StyleLabel(style, True, "title")
    words = user2_words(song)
    for tag, style in _RULES["hand_tags"].items():
        if tag in words:
            return StyleLabel(style, True, "hand")
    genre = _genre((tags.genre or "") if tags else "")
    if genre.strong:
        return genre
    from_path = _match(_RULES["path"], folder)
    if genre.style and from_path and genre.style != from_path:
        return StyleLabel(None, source="conflict")
    if genre.style:
        return genre
    return StyleLabel(from_path, source="path") if from_path else StyleLabel(None)


def style_labels(
    candidates: list[tuple[Song, str]], answers: dict[str, str] | None = None
) -> dict[str, StyleLabel]:
    """Label per local path; Labeling answers (by database path) are strong
    and override everything."""
    answers = answers or {}
    out = {}
    for song, local in candidates:
        answer = answers.get(song.file_path)
        out[local] = StyleLabel(answer, True, "answer") if answer in STYLES else song_label(song)
    return out


def model_key(models: list[str], labels: dict[str, StyleLabel]) -> tuple[str, str, str]:
    items = ((p, lab.style, lab.strong) for p, lab in labels.items() if lab.style)
    return labeled_model_key(STYLE_VERSION, models, items)


@dataclass
class StyleModel:
    version: str
    features_version: str
    models_fp: str
    linear: dict[str, Any]  # LinearModel.to_dict()
    offsets: list[float]  # per-style bias so predicted shares match the labels
    n_train: int
    n_tracks: int = 0
    cv: dict[str, Any] = field(default_factory=dict)

    def key(self) -> tuple[str, str, str]:
        return (self.version, self.features_version, self.models_fp)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StyleModel:
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})

    def scores(self, inputs: list[TrackInput]) -> np.ndarray:
        """Score per style (n, styles); the argmax is the predicted style."""
        return LinearModel.from_dict(self.linear).scores(inputs) + np.asarray(self.offsets)


def tag_tracks(
    model: StyleModel, inputs: dict[str, TrackInput], labels: dict[str, StyleLabel]
) -> dict[str, TrackTags]:
    """One style per path: a strong label decides, the model tags the rest.
    ``notes`` holds the source ("model" or the label's) and the prediction."""
    paths = list(inputs)
    out = {}
    for path, row in zip(paths, model.scores([inputs[p] for p in paths])):
        predicted = STYLES[int(row.argmax())]
        label = labels.get(path, StyleLabel(None))
        out[path] = TrackTags(
            tags=[label.style if label.strong and label.style else predicted],
            scores={s: round(float(v), 3) for s, v in zip(STYLES, row)},
            notes={"source": label.source if label.strong else "model", "model": predicted},
        )
    return out


def fit_style(
    inputs: dict[str, TrackInput],
    labels: dict[str, StyleLabel],
    models: list[str],
    *,
    n_tracks: int | None = None,
    folds: int = 5,
    seed: int = 0,
) -> StyleModel:
    """Train on every labeled track (strong and weak) with model inputs."""
    code = {s: i for i, s in enumerate(STYLES)}
    found = {p: code.get(labels[p].style or "") for p in inputs if p in labels}
    train_paths = [p for p, c in found.items() if c is not None]
    classes = np.array([found[p] for p in train_paths], dtype=np.int64)
    counts = np.bincount(classes, minlength=len(STYLES))
    if counts.min() < 2 * folds:
        raise ValueError(
            f"Need at least {2 * folds} labeled tracks per style, got "
            f"{dict(zip(STYLES, counts.tolist()))}"
        )
    y = np.eye(len(STYLES))[classes]
    linear, oof, _ = fit_linear([inputs[p] for p in train_paths], y, folds=folds, seed=seed)
    offsets = share_offsets(oof, counts / counts.sum())
    pred = (oof + offsets).argmax(axis=1)
    strong = np.array([labels[p].strong for p in train_paths])
    model = StyleModel(
        version=STYLE_VERSION,
        features_version=FEATURES_ANALYSIS_TYPE,
        models_fp=model_key(models, labels)[2],
        linear=linear.to_dict(),
        offsets=offsets.tolist(),
        n_train=len(train_paths),
        n_tracks=n_tracks or len(inputs),
        cv={
            "accuracy": round(float((pred == classes).mean()), 3),
            "strong_accuracy": round(float((pred[strong] == classes[strong]).mean()), 3),
            "recall": {
                s: round(float((pred[classes == i] == i).mean()), 3) for i, s in enumerate(STYLES)
            },
            "auc": {s: round(auc(oof[:, i], classes == i), 3) for i, s in enumerate(STYLES)},
            "labels": dict(zip(STYLES, counts.tolist())),
            "strong_labels": int(strong.sum()),
            "folds": folds,
        },
    )
    return model


def has_style_tag(song: Song) -> bool:
    words = user2_words(song)
    return any(f"#{s}" in words for s in STYLES)


def current_style_model(
    candidates: list[tuple[Song, str]],
    history: TagHistory,
    cache,
    models: list[str],
    labels: dict[str, StyleLabel],
    *,
    recalibrate: bool = False,
    scope: list[tuple[Song, str]] | None = None,
) -> tuple[StyleModel, int, bool, dict[str, TrackInput]]:
    """``(model, model_id, newly_fitted, inputs of scope or every candidate)``.
    Fitting reads only the labeled tracks."""
    loaded: dict[str, TrackInput] = {}

    def fit() -> StyleModel:
        loaded.update(load_inputs(cache, [p for p, lab in labels.items() if lab.style], False))
        return fit_style(loaded, labels, models, n_tracks=len(candidates))

    model, model_id, newly = cached_calibration(
        history, model_key(models, labels), StyleModel.from_dict, fit, recalibrate=recalibrate
    )
    wanted = [local for _, local in (candidates if scope is None else scope)]
    missing = [p for p in wanted if p not in loaded]
    inputs = {**loaded, **load_inputs(cache, missing, with_mik=False)} if missing else loaded
    return model, model_id, newly, {p: inputs[p] for p in wanted if p in inputs}


def prepare_style(
    candidates: list[tuple[Song, str]],
    scope: list[tuple[Song, str]],
    history: TagHistory,
    cache,
    models: list[str],
    answers: dict[str, str] | None = None,
    *,
    recalibrate: bool = False,
) -> VocabRun:
    """Fit (or reuse) the style model; tag and plan the tracks in ``scope``."""
    labels = style_labels(candidates, answers)
    model, model_id, newly, inputs = current_style_model(
        candidates, history, cache, models, labels, recalibrate=recalibrate, scope=scope
    )
    tagged = tag_tracks(model, inputs, labels)
    plans = plan_tracks(scope, tagged, STYLE_VOCAB.name, history)
    return VocabRun(STYLE_VOCAB, models, 1.0, model, model_id, newly, len(tagged), plans)
