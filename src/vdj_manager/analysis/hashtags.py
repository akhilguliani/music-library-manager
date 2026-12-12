"""Personal hashtags (Phase 7): learn the User 2 tags you write by hand.

Positives are the tracks you tagged yourself (``#ClearBeat`` in User 2 and
not written by this tool) plus "yes" answers from the Labeling tab's
hashtag queues; "no" answers are never tagged. Every other track counts as
a negative while training (positive-unlabeled data), so the cross-validated
AUC says how well the model separates your tracks from the rest.

One multi-output ridge (``linear_model.fit_linear_per_output``) covers
every tag. A tag is written only when its AUC, averaged over ``cv_repeats``
fold assignments, clears ``HASHTAG_RULES["min_auc"]``. Each written tag goes
to the top-scoring ``share`` of the library: the share of tracks that reach
the score your own examples reach at ``recall`` out of fold, at most
``max_share`` and at most ``max_per_example`` tracks per hand-tagged track. Hand tags are never removed (family ``hashtags`` owns only
what it wrote) and are written in your spelling.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np

from ..config import (
    DANCE_PACE,
    DANCE_VOCAB,
    ELEMENTS,
    HASHTAG_RULES,
    HASHTAGS_VERSION,
    STYLES,
)
from ..core.models import Song
from .audio_features import FEATURES_ANALYSIS_TYPE
from .dance_vocab import TrackTags, Vocabulary
from .labels import LabelStore, norm_tag
from .linear_model import ALPHAS, LinearModel, TrackInput, fit_linear_per_output
from .mood_backend import MOOD_TOOL_HASHTAGS
from .tag_history import TagHistory
from .vocab_tagging import VocabRun, cached_model_with_inputs, labeled_model_key, plan_tracks

FAMILY = "hashtags"
_ALPHAS = (*ALPHAS, 30000.0, 100000.0)  # few positives: strong shrinkage often wins
HASHTAG_VOCAB = Vocabulary(FAMILY, HASHTAGS_VERSION, {}, {})


def tool_words() -> frozenset[str]:
    """Lower-case ``#tags`` other vocabularies write (never learned here)."""
    words = {*DANCE_VOCAB, *DANCE_PACE["tags"], *STYLES}
    for element, spec in ELEMENTS.items():
        words |= {element, *spec["tiers"]}
    return frozenset(
        {f"#{w}" for w in words}
        | {t.lower() for t in MOOD_TOOL_HASHTAGS}
        | {t.lower() for t in HASHTAG_RULES["exclude"]}
    )


def hashtag_answers(store: LabelStore) -> dict[str, dict[str, bool]]:
    """``{"#tag": {database path: yes?}}`` from hashtag Labeling tasks."""
    return {
        tag: {path: value == "yes" for path, value in by_path.items()}
        for tag, by_path in store.answers_by_tag("hashtag").items()
    }


@dataclass
class HashtagLabels:
    tags: list[str]  # learnable tags, in your spelling ("#ClearBeat")
    positive: dict[str, set[str]]  # tag -> local paths
    negative: dict[str, set[str]]  # tag -> local paths answered "no"
    counts: Counter  # every hand tag (lower case) -> tracks, for the report

    def items(self) -> list[tuple[str, str, int]]:
        """Sortable label tuples (for the model key)."""
        rows = [(p, t, 1) for t in self.tags for p in self.positive[t]]
        return rows + [(p, t, 0) for t in self.tags for p in self.negative[t]]


def hashtag_labels(
    candidates: list[tuple[Song, str]],
    history: TagHistory,
    answers: dict[str, dict[str, bool]] | None = None,
    only: list[str] | None = None,
) -> HashtagLabels:
    """Hand tags per track (tags this tool owns don't count), plus answers."""
    answers = answers or {}
    owned = history.owned_tags(FAMILY, [song.file_path for song, _ in candidates])
    skip = tool_words()
    spelling: dict[str, Counter] = {}
    positive: dict[str, set[str]] = {}
    for song, local in candidates:
        mine = owned[song.file_path]
        for word in (song.tags.user2 or "").split() if song.tags else ():
            low = word.lower()
            if word in mine or low in skip or len(low) < 2:
                continue
            spelling.setdefault(low, Counter())[word] += 1
            positive.setdefault(low, set()).add(local)
    local_of = {song.file_path: local for song, local in candidates}
    negative: dict[str, set[str]] = {}
    for low, by_path in answers.items():
        for path, yes in by_path.items():
            answered = local_of.get(path)
            if answered is None:
                continue
            if yes:
                positive.setdefault(low, set()).add(answered)
            else:
                negative.setdefault(low, set()).add(answered)
                positive.get(low, set()).discard(answered)
    wanted = {norm_tag(t) for t in only} if only else None
    learnable = sorted(
        low
        for low, paths in positive.items()
        if len(paths) >= HASHTAG_RULES["min_positives"] and (wanted is None or low in wanted)
    )
    names = {
        low: spelling[low].most_common(1)[0][0] if low in spelling else low for low in learnable
    }
    return HashtagLabels(
        tags=[names[low] for low in learnable],
        positive={names[low]: positive[low] for low in learnable},
        negative={names[low]: negative.get(low, set()) for low in learnable},
        counts=Counter({low: len(paths) for low, paths in positive.items()}),
    )


@dataclass
class HashtagModel:
    version: str
    features_version: str
    models_fp: str  # models + labels fingerprint (third part of the key)
    tags: list[str]  # "#ClearBeat", ...
    linear: dict[str, Any]  # LinearModel.to_dict(), one output per tag
    thresholds: list[float]
    # {"tags": {tag: auc, positives, recall, share, alpha}, "rules": fit_rules() as fitted}
    cv: dict[str, Any]
    n_tracks: int

    def key(self) -> tuple[str, str, str]:
        return (self.version, self.features_version, self.models_fp)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HashtagModel:
        return cls(**{k: data[k] for k in cls.__dataclass_fields__})

    @property
    def written(self) -> list[str]:
        """Tags good enough to write (cross-validated AUC >= ``min_auc``; the
        rules are part of the model key, so a loaded model matches them)."""
        return [t for t in self.tags if self.cv["tags"][t]["auc"] >= HASHTAG_RULES["min_auc"]]

    def scores(self, inputs: list[TrackInput]) -> np.ndarray:
        return LinearModel.from_dict(self.linear).scores(inputs)


def fit_rules() -> dict[str, Any]:
    """The rule values a fitted model depends on."""
    return {
        k: HASHTAG_RULES[k]
        for k in ("min_auc", "cv_repeats", "recall", "max_share", "max_per_example")
    }


def model_key(models: list[str], labels: HashtagLabels) -> tuple[str, str, str]:
    """A model, label or rule change forces a refit."""
    return labeled_model_key(HASHTAGS_VERSION, models, labels.items(), fit_rules())


def fit_hashtags(
    inputs: dict[str, TrackInput], labels: HashtagLabels, models: list[str]
) -> HashtagModel:
    """Fit one ridge over every learnable tag.

    The share of the library a tag may reach comes from the out-of-fold
    scores, capped by ``max_share`` and by ``max_per_example`` tracks per
    hand-tagged track; the threshold is then read off the *final* model's scores, the
    ones tagging uses. (In-sample scores spread wider than out-of-fold ones,
    so an out-of-fold threshold applied to them broke the ``max_share`` cap.)
    """
    if not labels.tags:
        raise ValueError(
            f"No hand tag has {HASHTAG_RULES['min_positives']}+ tracks with feature vectors"
        )
    paths = list(inputs)
    y = np.array([[p in labels.positive[t] for t in labels.tags] for p in paths], dtype=float)
    rules = fit_rules()
    train = [inputs[p] for p in paths]
    linear, oof, aucs, alphas = fit_linear_per_output(
        train, y, alphas=_ALPHAS, repeats=rules["cv_repeats"]
    )
    final = linear.scores(train)
    thresholds, stats = [], {}
    for j, tag in enumerate(labels.tags):
        pos = y[:, j].astype(bool)
        cut = float(np.quantile(oof[pos, j], 1 - rules["recall"]))
        share = min(
            float((oof[:, j] >= cut).mean()),
            rules["max_share"],
            rules["max_per_example"] * pos.sum() / len(paths),
        )
        oof_threshold = float(np.quantile(oof[:, j], 1 - share))
        thresholds.append(float(np.quantile(final[:, j], 1 - share)))
        stats[tag] = {
            "auc": round(aucs[j], 3),
            "positives": int(pos.sum()),
            "recall": round(float((oof[pos, j] >= oof_threshold).mean()), 3),
            "share": round(share, 4),
            "alpha": alphas[j],
        }
    return HashtagModel(
        HASHTAGS_VERSION,
        FEATURES_ANALYSIS_TYPE,
        model_key(models, labels)[2],
        labels.tags,
        linear.to_dict(),
        thresholds,
        {"tags": stats, "rules": rules},
        len(paths),
    )


def tag_tracks(
    model: HashtagModel, inputs: dict[str, TrackInput], labels: HashtagLabels
) -> dict[str, TrackTags]:
    """Tags (without ``#``) per path: written tags the model is sure of,
    except where you answered "no"."""
    paths = list(inputs)
    scores = model.scores([inputs[p] for p in paths])
    written = set(model.written)
    out = {}
    for path, row in zip(paths, scores):
        tags = [
            tag.lstrip("#")
            for tag, value, cut in zip(model.tags, row, model.thresholds)
            if tag in written and value >= cut and path not in labels.negative.get(tag, ())
        ]
        out[path] = TrackTags(
            tags=tags, scores={t: round(float(v), 3) for t, v in zip(model.tags, row)}
        )
    return out


def prepare_hashtags(
    candidates: list[tuple[Song, str]],
    scope: list[tuple[Song, str]],
    history: TagHistory,
    cache,
    models: list[str],
    answers: dict[str, dict[str, bool]] | None = None,
    *,
    only: list[str] | None = None,
    recalibrate: bool = False,
) -> tuple[VocabRun, HashtagLabels]:
    """Fit (or reuse) the hashtag model; tag and plan the tracks in ``scope``."""
    labels = hashtag_labels(candidates, history, answers, only)
    model, model_id, newly, inputs = cached_model_with_inputs(
        history,
        model_key(models, labels),
        HashtagModel.from_dict,
        lambda loaded: fit_hashtags(loaded, labels, models),
        cache,
        [local for _, local in candidates],
        [local for _, local in scope],
        recalibrate=recalibrate,
    )
    tagged = tag_tracks(model, inputs, labels)
    plans = plan_tracks(scope, tagged, FAMILY, history)
    run = VocabRun(HASHTAG_VOCAB, models, 1.0, model, model_id, newly, len(tagged), plans)
    return run, labels
