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

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..core.models import Song
from .audio_features import FEATURES_ANALYSIS_TYPE
from .dance_vocab import Calibration, Scorer, TrackTags, Vocabulary, calibrate, flatten
from .feature_store import load_cached_batch
from .tag_history import TagHistory
from .user2_tags import User2Plan, plan_user2

if TYPE_CHECKING:
    from .elements import ElementModel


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
    calibration: Calibration | ElementModel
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
