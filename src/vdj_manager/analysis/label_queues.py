"""Queue builders for labeling tasks: which tracks are worth the user's time.

Every builder returns ``(LabelTask, [QueueItem])`` ready for
:meth:`.labels.LabelStore.create_task`. The task's ``source["kind"]`` tells
consumers how to use the answers:

* ``"elements"``: answers are an element or ``"none"``; the element model
  trains on them (:func:`.elements.training_labels`).
* ``"hashtag"``: yes / no for ``source["tag"]``; measures and later trains
  that tag.
* ``"custom"``: any question over any VirtualDJ list; stored for later use.

Builders are registered in :data:`BUILDERS` with a description and their
parameters, so the GUI can list them generically.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from ..config import STYLES
from ..core.models import Song
from .elements import (
    ELEMENT_NAMES,
    NO_ELEMENT,
    ElementModel,
    cv_predictions,
    read_vdjfolder_paths,
    user2_words,
)
from .labels import LabelStore, LabelTask, QueueItem, make_options, norm_tag
from .linear_model import TrackInput, ridge_oof
from .mik_data import path_key
from .style import StyleModel

Candidates = list[tuple[Song, str]]  # (song, local path)
Built = tuple[LabelTask, list[QueueItem]]


@dataclass
class LabelContext:
    """What builders work from; a builder's ``prepare`` fills ``model``,
    ``inputs`` and ``labels`` when it needs them."""

    candidates: Candidates
    model: ElementModel | StyleModel | None = None
    inputs: dict[str, TrackInput] = field(default_factory=dict)
    labels: dict[str, Any] = field(default_factory=dict)  # local path -> label
    # database path -> hashtags the ``hashtags`` family wrote (not your own)
    tool_hashtags: dict[str, set[str]] = field(default_factory=dict)

    def unlabeled(self) -> Candidates:
        return [
            (s, local)
            for s, local in self.candidates
            if local in self.inputs and path_key(local) not in self.labels
        ]

    def element_model(self) -> ElementModel:
        assert isinstance(self.model, ElementModel), "builder needs the element model"
        return self.model

    def style_model(self) -> StyleModel:
        assert isinstance(self.model, StyleModel), "builder needs the style model"
        return self.model


# -- context loaders (Builder.prepare) -----------------------------------------------


def _cache():
    from .analysis_cache import DEFAULT_ANALYSIS_CACHE_PATH, AnalysisCache

    return AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH)


def _required_models() -> list[str]:
    from .model_suite import ModelSuite

    return ModelSuite().required_models()


def load_element_model(ctx: LabelContext, store: LabelStore) -> None:
    from .elements import current_model, load_seeds, training_labels
    from .tag_history import TagHistory

    ctx.labels = training_labels(load_seeds(), store.answers_by_source("elements"), ctx.candidates)
    ctx.model, _, _, ctx.inputs = current_model(
        ctx.candidates, TagHistory(), _cache(), _required_models(), ctx.labels
    )


def load_style_model(ctx: LabelContext, store: LabelStore) -> None:
    from .style import current_style_model, style_labels
    from .tag_history import TagHistory

    ctx.labels = style_labels(ctx.candidates, store.answers_by_source("style"))
    ctx.model, _, _, ctx.inputs = current_style_model(
        ctx.candidates, TagHistory(), _cache(), _required_models(), ctx.labels
    )


def load_feature_inputs(ctx: LabelContext, store: LabelStore) -> None:
    from .energy_scale import load_inputs

    ctx.inputs = load_inputs(_cache(), [local for _, local in ctx.candidates], with_mik=False)


def load_hashtag_inputs(ctx: LabelContext, store: LabelStore) -> None:
    from .hashtags import FAMILY
    from .tag_history import TagHistory

    load_feature_inputs(ctx, store)
    owned = TagHistory().owned_tags(FAMILY, [song.file_path for song, _ in ctx.candidates])
    ctx.tool_hashtags = {path: {t.lower() for t in tags} for path, tags in owned.items() if tags}


def element_task(name: str, question: str, **source: Any) -> LabelTask:
    return LabelTask(
        name, question, make_options([*ELEMENT_NAMES, NO_ELEMENT]), {"kind": "elements", **source}
    )


def _today() -> str:
    return date.today().isoformat()


# ---------------------------------------------------------------------------
# Elements
# ---------------------------------------------------------------------------


def review_element_labels(ctx: LabelContext, n: int = 200) -> Built:
    """Labeled tracks the model disagrees with (cross-validated): keep, move
    or drop each one. Fixes noise in the seed lists."""
    predicted = cv_predictions(ctx.inputs, ctx.labels, ctx.element_model().alpha)
    items = [
        QueueItem(
            song.file_path,
            f"your label: {ctx.labels[path_key(local)]} · model: {predicted[local]}",
        )
        for song, local in ctx.candidates
        if local in predicted and predicted[local] != ctx.labels[path_key(local)]
    ]
    task = element_task(
        f"Elements: review disagreements {_today()}", "Which element is this track?"
    )
    return task, items[:n]


def element_close_calls(ctx: LabelContext, first: str, second: str, n: int = 50) -> Built:
    """Unlabeled tracks the model can barely split between two elements."""
    pool = ctx.unlabeled()
    scores = ctx.element_model().scores([ctx.inputs[local] for _, local in pool])
    a, b = ELEMENT_NAMES.index(first), ELEMENT_NAMES.index(second)
    top2 = np.argsort(-scores, axis=1)[:, :2]
    picks = sorted(
        (abs(scores[i, a] - scores[i, b]), i)
        for i in range(len(pool))
        if set(top2[i].tolist()) == {a, b}
    )[:n]
    items = [QueueItem(pool[i][0].file_path, f"model: {first} ≈ {second}") for _, i in picks]
    task = element_task(
        f"Elements: {first} or {second}? {_today()}",
        f"{first.title()} or {second.title()}? (or another element / none)",
        first=first,
        second=second,
    )
    return task, items


def element_outliers(ctx: LabelContext, element: str, n: int = 50) -> Built:
    """Tracks the model calls ``element`` that sound least like any labeled
    example: likely wrong (e.g. country in Wind). Answers "none" teach the
    model what the element is not."""
    model = ctx.element_model()
    pool = ctx.unlabeled()
    rows = [ctx.inputs[local] for _, local in pool]
    scores = model.scores(rows)
    familiar = model.familiarity(rows)
    col = ELEMENT_NAMES.index(element)
    mine = sorted(
        (i for i in range(len(pool)) if int(scores[i].argmax()) == col), key=lambda i: familiar[i]
    )
    hint = f"model: {element}, unlike your examples"
    items = [QueueItem(pool[i][0].file_path, hint) for i in mine[:n]]
    task = element_task(
        f"Elements: is it really {element}? {_today()}",
        f"Is this {element.title()}? (pick the right element, or None)",
        element=element,
    )
    return task, items


# ---------------------------------------------------------------------------
# Style
# ---------------------------------------------------------------------------


def review_style(ctx: LabelContext, n: int = 100) -> Built:
    """Tracks where the style model and your labels disagree first, then the
    model's closest calls on unlabeled tracks."""
    from .style import tag_tracks

    by_local = {local: song for song, local in ctx.candidates}
    tagged = tag_tracks(ctx.style_model(), ctx.inputs, ctx.labels)
    disagree, close = [], []
    for local, t in tagged.items():
        path, style, predicted = by_local[local].file_path, t.tags[0], t.notes["model"]
        if t.notes["source"] != "model":
            if predicted != style:
                disagree.append(QueueItem(path, f"your label: {style} · model: {predicted}"))
        else:
            top, second = sorted(t.scores.values(), reverse=True)[:2]
            close.append((top - second, QueueItem(path, f"model: {style} (close call)")))
    items = disagree + [item for _, item in sorted(close, key=lambda c: c[0])]
    task = LabelTask(
        f"Style: review {_today()}",
        "Which style is this track?",
        make_options(list(STYLES)),
        {"kind": "style"},
    )
    return task, items[:n]


# ---------------------------------------------------------------------------
# Hashtags (any User 2 tag: ours or the user's own)
# ---------------------------------------------------------------------------


def _yes_no_task(name: str, tag: str) -> LabelTask:
    return LabelTask(
        name,
        f"Is this #{tag}?",
        make_options(["yes", "no"]),
        {"kind": "hashtag", "tag": tag, "hide_tags": True},
    )


def hashtag_check(ctx: LabelContext, tag: str, n: int = 50, seed: int = 0) -> Built:
    """Half tracks that carry ``#tag`` now, half that don't, shuffled; the
    current tags are hidden while labeling. Measures precision and recall."""
    tag = norm_tag(tag)[1:]
    rng = random.Random(seed)
    have: list[Song] = []
    lack: list[Song] = []
    for song, _ in ctx.candidates:
        (have if f"#{tag}" in user2_words(song) else lack).append(song)
    picks = rng.sample(have, min(n // 2, len(have)))
    picks += rng.sample(lack, min(n - len(picks), len(lack)))
    rng.shuffle(picks)
    return _yes_no_task(f"#{tag}: check {_today()}", tag), [QueueItem(s.file_path) for s in picks]


def hashtag_suggestions(ctx: LabelContext, tag: str, n: int = 50) -> Built:
    """Tracks that sound most like the ones *you* tagged ``#tag`` (ridge on
    the embedding). Grows a personal tag quickly.

    Tags this tool wrote are not examples: learning from them would only
    confirm the model's own guesses, and those tracks are the ones worth
    asking about.
    """
    tag = norm_tag(tag)[1:]
    pool, vectors = [], []
    for song, local in ctx.candidates:
        vector = ctx.inputs[local].embedding if local in ctx.inputs else None
        if vector is not None:
            pool.append(song)
            vectors.append(vector)
    y = np.array(
        [
            f"#{tag}" in user2_words(s) and f"#{tag}" not in ctx.tool_hashtags.get(s.file_path, ())
            for s in pool
        ],
        dtype=float,
    )
    if y.sum() < 5:
        raise ValueError(f"Need at least 5 tracks tagged #{tag} to suggest more")
    emb = np.stack(vectors).astype(np.float64)
    emb = (emb - emb.mean(axis=0)) / (emb.std(axis=0) + 1e-9)
    # Folds are not grouped on purpose: an untagged copy of a track you
    # tagged should score high and be suggested.
    score = ridge_oof(emb, y, emb.T @ emb, [3000.0], 5, 0)[0]
    order = [i for i in np.argsort(-score).tolist() if not y[i]][:n]
    task = _yes_no_task(f"#{tag}: suggestions {_today()}", tag)
    return task, [QueueItem(pool[i].file_path, f"sounds like your #{tag}") for i in order]


# ---------------------------------------------------------------------------
# Any VirtualDJ list
# ---------------------------------------------------------------------------


def from_vdj_list(
    ctx: LabelContext, list_file: str, options: str = "yes,no", question: str = "Does this fit?"
) -> Built:
    """Label the tracks of any ``.vdjfolder`` list with custom options
    (``options`` comma-separated)."""
    by_db = {song.file_path: song for song, _ in ctx.candidates}
    by_local = {path_key(local): song for song, local in ctx.candidates}
    items = []
    for path in read_vdjfolder_paths(Path(list_file)):
        song = by_db.get(path) or by_local.get(path_key(path))
        if song is not None:
            items.append(QueueItem(song.file_path))
    values = [o.strip() for o in options.split(",") if o.strip()]
    task = LabelTask(
        f"{Path(list_file).stem} {_today()}",
        question,
        make_options(values),
        {"kind": "custom", "list": list_file},
    )
    return task, items


# ---------------------------------------------------------------------------
# Registry (for the GUI)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Builder:
    title: str
    description: str
    fn: Callable[..., Built]
    params: dict[str, Any] = field(default_factory=dict)  # name -> default (type from default)
    choices: dict[str, tuple[str, ...]] = field(default_factory=dict)  # name -> allowed values
    prepare: Callable[[LabelContext, LabelStore], None] | None = None  # loads ctx


_ELEMENT_CHOICE = tuple(ELEMENT_NAMES)

BUILDERS: dict[str, Builder] = {
    "review_element_labels": Builder(
        "Elements: review disagreements",
        "Tracks in your Elements lists (or earlier answers) the model disagrees with.",
        review_element_labels,
        {"n": 200},
        prepare=load_element_model,
    ),
    "element_close_calls": Builder(
        "Elements: close calls",
        "Tracks the model can barely split between two elements.",
        element_close_calls,
        {"first": "water", "second": "wind", "n": 50},
        {"first": _ELEMENT_CHOICE, "second": _ELEMENT_CHOICE},
        prepare=load_element_model,
    ),
    "element_outliers": Builder(
        "Elements: is it really …?",
        "Tracks given an element that sound unlike every example of it.",
        element_outliers,
        {"element": "wind", "n": 50},
        {"element": _ELEMENT_CHOICE},
        prepare=load_element_model,
    ),
    "review_style": Builder(
        "Style: review",
        "Tracks where the style model disagrees with your labels, then its closest calls.",
        review_style,
        {"n": 100},
        prepare=load_style_model,
    ),
    "hashtag_check": Builder(
        "Hashtag: yes / no check",
        "Half tagged, half untagged tracks (tags hidden): measures any User 2 tag.",
        hashtag_check,
        {"tag": "sensual", "n": 50},
    ),
    "hashtag_suggestions": Builder(
        "Hashtag: suggest more",
        "Tracks that sound like the ones you tagged yourself: grow a personal tag.",
        hashtag_suggestions,
        {"tag": "HighEnergy", "n": 50},
        prepare=load_hashtag_inputs,
    ),
    "from_vdj_list": Builder(
        "Any VirtualDJ list",
        "Label the tracks of a .vdjfolder list with your own answers.",
        from_vdj_list,
        {"list_file": "", "options": "yes,no", "question": "Does this fit?"},
    ),
}


def build(builder: str, ctx: LabelContext, params: dict[str, Any]) -> Built:
    """Run a registered builder; the task's source records which one."""
    task, items = BUILDERS[builder].fn(ctx, **params)
    return replace(task, source={**task.source, "builder": builder}), items
