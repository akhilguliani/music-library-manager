"""Preview and apply a tag vocabulary to ``Tags/@User2`` (shared workflow).

Used by ``analyze dance-tags`` and ``analyze elements`` (which scores with
its own model and reuses :func:`plan_tracks` / :func:`apply_run`). The
caller only renders the preview and progress.

``prepare_run`` loads cached feature vectors, reuses or builds the
calibration for the current (vocabulary, features, models) key, scores the
tracks in scope and plans each track's ``User2`` change. ``apply_run`` backs
up the database, records the changes in the tag history, writes and saves.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from ..core.models import Song
from .audio_features import FEATURES_ANALYSIS_TYPE
from .dance_vocab import (
    Calibration,
    Scorer,
    TrackTags,
    Vocabulary,
    calibrate,
    flatten,
    models_fingerprint,
)
from .feature_store import load_cached_batch
from .linear_model import TrackInput
from .tag_history import TagHistory
from .user2_tags import User2Plan, plan_user2


class Calibrated(Protocol):
    """What a stored model needs (dance Calibration, ElementModel, ...)."""

    n_tracks: int

    def key(self) -> tuple[str, str, str]: ...

    def to_dict(self) -> dict[str, Any]: ...


@dataclass
class TrackPlan:
    song: Song
    tags: TrackTags
    plan: User2Plan


@dataclass
class VocabRun:
    vocab: Vocabulary
    models: list[str]
    strictness: float
    calibration: Calibrated  # commands narrow with isinstance
    calibration_id: int
    newly_calibrated: bool
    with_features: int  # tracks in scope that have model outputs
    plans: list[TrackPlan]

    @property
    def changed(self) -> list[TrackPlan]:
        return [p for p in self.plans if p.plan.changed]


def _flattened(cache, paths: list[str]) -> dict[str, dict[str, float]]:
    # Flatten immediately so the large raw entries (embeddings) are dropped.
    return {p: flatten(e) for p, e in load_cached_batch(cache, paths).items()}


def prepare_run(
    candidates: list[tuple[Song, str]],
    scope: list[tuple[Song, str]],
    vocab: Vocabulary,
    history: TagHistory,
    cache,
    models: list[str],
    *,
    strictness: float = 1.0,
    recalibrate: bool = False,
    legacy: frozenset[str] = frozenset(),
) -> VocabRun:
    """Score ``scope`` (calibrating on all ``candidates`` when needed).

    ``legacy`` tags are removed only on tracks with no earlier run for this
    vocabulary family, so tags typed by hand later are never removed.
    """
    from .dance_vocab import models_fingerprint

    key = (vocab.version, FEATURES_ANALYSIS_TYPE, models_fingerprint(models))
    stored = None if recalibrate else history.latest_calibration(key)
    if stored:
        cal_id, cal = stored[0], Calibration.from_dict(stored[1])
        values = _flattened(cache, [local for _, local in scope])
        newly = False
    else:
        all_values = _flattened(cache, [local for _, local in candidates])
        cal = calibrate(all_values.values(), vocab, FEATURES_ANALYSIS_TYPE, models)
        cal_id = history.save_calibration(cal.key(), cal.n_tracks, cal.to_dict())
        scope_paths = {local for _, local in scope}
        values = {p: v for p, v in all_values.items() if p in scope_paths}
        newly = True

    scorer = Scorer(vocab, cal, strictness)
    tagged = {local: scorer.tag(v) for local, v in values.items()}
    plans = plan_tracks(scope, tagged, vocab.name, history, legacy)
    return VocabRun(vocab, models, strictness, cal, cal_id, newly, len(values), plans)


def labeled_model_key(
    version: str, models: list[str], label_items: Iterable, params: dict | None = None
) -> tuple[str, str, str]:
    """Calibration key of a label-trained model: a model, label or fit
    parameter change forces a refit (``label_items`` = sortable, JSON-able
    tuples; ``params`` = the rule values the fit depends on)."""
    payload = json.dumps(sorted(label_items))
    if params:
        payload += json.dumps(params, sort_keys=True)
    labels_fp = hashlib.sha1(payload.encode()).hexdigest()[:12]
    return (version, FEATURES_ANALYSIS_TYPE, f"{models_fingerprint(models)}:{labels_fp}")


def cached_calibration(
    history: TagHistory,
    key: tuple[str, str, str],
    from_dict: Callable[[dict], Any],
    fit: Callable[[], Any],
    *,
    recalibrate: bool = False,
) -> tuple[Any, int, bool]:
    """``(model, model_id, newly_fitted)``: the stored model for ``key``, or
    ``fit()`` stored under its own key."""
    stored = None if recalibrate else history.latest_calibration(key)
    if stored:
        return from_dict(stored[1]), stored[0], False
    model = fit()
    return model, history.save_calibration(model.key(), model.n_tracks, model.to_dict()), True


def cached_model_with_inputs(
    history: TagHistory,
    key: tuple[str, str, str],
    from_dict: Callable[[dict], Any],
    fit: Callable[[dict[str, TrackInput]], Any],
    cache,
    fit_paths: list[str],
    scope_paths: list[str],
    *,
    recalibrate: bool = False,
) -> tuple[Any, int, bool, dict[str, TrackInput]]:
    """``cached_calibration`` for models fitted on features:v2 inputs:
    ``fit(inputs of fit_paths)`` runs only when no model is stored; returns
    ``(model, model_id, newly_fitted, inputs of scope_paths)`` reading each
    vector once."""
    from .energy_scale import load_inputs

    loaded: dict[str, TrackInput] = {}

    def fit_loaded() -> Any:
        loaded.update(load_inputs(cache, fit_paths, with_mik=False))
        return fit(loaded)

    model, model_id, newly = cached_calibration(
        history, key, from_dict, fit_loaded, recalibrate=recalibrate
    )
    missing = [p for p in scope_paths if p not in loaded]
    if missing:
        loaded.update(load_inputs(cache, missing, with_mik=False))
    return model, model_id, newly, {p: loaded[p] for p in scope_paths if p in loaded}


def plan_tracks(
    scope: list[tuple[Song, str]],
    tagged: dict[str, TrackTags],
    family: str,
    history: TagHistory,
    legacy: frozenset[str] = frozenset(),
) -> list[TrackPlan]:
    """Plan each scored track's ``User2`` change (tracks without scores are
    skipped). ``legacy`` tags are removed only on a track's first run for
    ``family``."""
    db_paths = [song.file_path for song, local in scope if local in tagged]
    owned = history.owned_tags(family, db_paths)
    seen = history.tracks_with_history(family, db_paths)
    plans = []
    for song, local in scope:
        if local not in tagged:
            continue
        current = (song.tags.user2 or "") if song.tags else ""
        first_run_legacy = legacy if song.file_path not in seen else frozenset()
        plans.append(
            TrackPlan(
                song,
                tagged[local],
                plan_user2(current, tagged[local].tags, owned[song.file_path], first_run_legacy),
            )
        )
    return plans


def apply_run(db, db_path: Path, run: VocabRun, history: TagHistory) -> int:
    """Back up, record history, write the changed tracks and save. Returns run id."""
    from ..core.database import prepare_write

    prepare_write(db_path, label=f"pre_{run.vocab.name}_tags")
    run_id = history.start_run(
        vocab=run.vocab.name,
        vocab_version=run.vocab.version,
        features_version=FEATURES_ANALYSIS_TYPE,
        models=run.models,
        calibration_id=run.calibration_id,
        strictness=run.strictness,
        db_path=str(db_path),
    )
    changed = run.changed
    # History first: if saving fails, a later run only removes owned tags it
    # actually finds in User2, so stale ownership rows are harmless.
    history.record_changes(
        run_id,
        run.vocab.name,
        [
            (p.song.file_path, p.plan.added, p.plan.removed, p.plan.kept_owned, p.tags.scores)
            for p in changed
        ],
    )
    for p in changed:
        db.update_song_tags(p.song.file_path, User2=p.plan.after)
    db.save()
    return run_id
