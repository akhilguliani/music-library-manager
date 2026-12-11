"""Tests for analysis/energy_scale.py (Phase 2: energy learned from MIK)."""

import json
from collections import Counter
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from vdj_manager.analysis.energy_scale import (
    EnergyModel,
    EnergyRun,
    EnergyScore,
    TrackInput,
    apply_energy,
    fit_energy,
    plan_energy,
    segment_mean,
)
from vdj_manager.analysis.tag_history import TagHistory
from vdj_manager.config import ENERGY_SCALE_VERSION
from vdj_manager.core.models import Song, Tags


def _library(n: int = 400, with_mik: float = 0.9, seed: int = 0) -> dict[str, TrackInput]:
    """Synthetic tracks whose MIK energy follows 'loudness' plus noise."""
    rng = np.random.default_rng(seed)
    out = {}
    for i in range(n):
        loud = rng.normal()
        energy = int(np.clip(round(5.5 + 1.2 * loud + rng.normal(0, 0.3)), 1, 10))
        has_mik = rng.random() < with_mik
        out[f"/t/{i}.mp3"] = TrackInput(
            features={"loudness": loud, "noise": rng.normal()},
            embedding=np.asarray(rng.normal(size=4) + loud, dtype=np.float32),
            mik=energy if has_mik else None,
            detail=energy + rng.uniform(-0.6, 0.6) if has_mik and i % 2 else None,
        )
    return out


@pytest.fixture(scope="module")
def fitted():
    inputs = _library()
    return inputs, fit_energy(inputs, "features:v2", ["effnet"])


def test_segment_mean_is_length_weighted():
    assert segment_mean([[0, 30, 4], [30, 10, 8]]) == pytest.approx(5.0)
    assert segment_mean([]) is None
    assert segment_mean([[0, 0, 5]]) is None


def test_fit_learns_mik_scale(fitted):
    _, model = fitted
    assert model.cv["spearman"] > 0.8
    assert model.cv["within1"] > 0.9
    assert model.n_train == pytest.approx(360, abs=30)


def test_too_few_mik_tracks_raises():
    with pytest.raises(ValueError, match="MIK energy"):
        fit_energy(_library(n=8), "features:v2", ["effnet"])


def test_spread_uses_every_level_evenly(fitted):
    inputs, model = fitted
    counts = Counter(s.spread for s in model.score(inputs).values())
    assert set(counts) == set(range(1, 11))
    assert max(counts.values()) - min(counts.values()) <= 0.03 * len(inputs)


def test_mik_tracks_keep_their_level(fitted):
    inputs, model = fitted
    for path, score in model.score(inputs).items():
        mik = inputs[path].mik
        if mik is not None:
            assert score.source == "mik" and score.mik_scale == mik
            assert abs(score.combined - mik) < 0.5  # MIK order is never changed
        else:
            assert score.source == "model" and 1 <= score.mik_scale <= 10


def test_spread_is_monotonic_in_mik(fitted):
    inputs, model = fitted
    scores = model.score(inputs)
    by_mik: dict[int, list[int]] = {}
    for path, s in scores.items():
        if inputs[path].mik is not None:
            by_mik.setdefault(inputs[path].mik, []).append(s.spread)
    levels = sorted(by_mik)
    for lo, hi in zip(levels, levels[1:]):
        assert max(by_mik[lo]) <= min(by_mik[hi])


def test_model_round_trips_through_dict(fitted):
    inputs, model = fitted
    clone = EnergyModel.from_dict(model.to_dict())
    assert clone.score(inputs) == model.score(inputs)


def test_missing_features_use_the_centre(fitted):
    _, model = fitted
    bare = {"x": TrackInput(features={}, embedding=None, mik=None, detail=None)}
    score = model.score(bare)["x"]
    assert 1 <= score.spread <= 10 and np.isfinite(score.predicted)


# ---------------------------------------------------------------------------
# plan / apply
# ---------------------------------------------------------------------------


def _score(spread: int, mik_scale: int | None = None) -> EnergyScore:
    return EnergyScore(
        predicted=5.0,
        combined=5.0,
        spread=spread,
        mik_scale=mik_scale or spread,
        source="mik",
    )


def _song(path: str, grouping: str | None) -> Song:
    return Song(FilePath=path, tags=Tags(Grouping=grouping))


CASES = [
    ("empty", None, 8),
    ("same", "8", 8),
    ("differs", "5", 8),
    ("legacy_same", "Energy 8", 8),
    ("legacy_differs", "Energy 4", 8),
    ("text", "Wedding", 8),
]


def _plan(overwrite: bool, scale: str = "spread"):
    scope = [(_song(f"D:/{name}.mp3", g), f"/l/{name}") for name, g, _ in CASES]
    scores = {f"/l/{name}": _score(level, mik_scale=3) for name, _, level in CASES}
    scope.append((_song("D:/nofeat.mp3", None), "/l/nofeat"))
    changes, stats = plan_energy(scope, scores, scale, overwrite)
    return {c.song.file_path.split("/")[-1][:-4]: c for c in changes}, stats


def test_plan_fill_only_keeps_values_but_normalises_format():
    changes, stats = _plan(overwrite=False)
    assert changes["empty"].new == 8
    assert changes["legacy_same"].new == 8  # "Energy 8" -> "8"
    assert changes["legacy_differs"].new == 4  # value kept, format fixed
    assert {"same", "differs", "text"}.isdisjoint(changes)
    assert stats["fill empty"] == 1
    assert stats["kept (has energy; --overwrite to replace)"] == 1
    assert stats["normalise 'Energy N' to N"] == 2
    assert stats["kept (not an energy value)"] == 1
    assert stats["unchanged"] == 1 and stats["no features"] == 1


def test_plan_overwrite_replaces_values_never_text():
    changes, stats = _plan(overwrite=True)
    assert changes["differs"].new == 8 and changes["legacy_differs"].new == 8
    assert "text" not in changes and "same" not in changes
    assert stats["replace"] == 2


def test_plan_mik_scale():
    changes, _ = _plan(overwrite=False, scale="mik")
    assert changes["empty"].new == 3


def test_apply_writes_grouping_and_history(tmp_path, fitted):
    _, model = fitted
    changes, _ = _plan(overwrite=True)
    db = MagicMock()
    history = TagHistory(tmp_path / "tags.db")
    run = EnergyRun(model, 7, True, {})
    with (
        patch("vdj_manager.core.backup.BackupManager") as backup,
        patch("vdj_manager.core.database.virtualdj_running", return_value=False),
    ):
        run_id = apply_energy(
            db, tmp_path / "db.xml", run, list(changes.values()), "spread", history, ["effnet"]
        )
    backup.return_value.create_backup.assert_called_once()
    db.update_song_tags.assert_any_call("D:/empty.mp3", Grouping="8")
    db.update_song_tags.assert_any_call("D:/legacy_same.mp3", Grouping="8")
    db.save.assert_called_once()
    events = history.track_history("D:/legacy_differs.mp3")
    assert {(e["tag"], e["action"], e["reason"]) for e in events} == {
        ("8", "add", None),
        ("Energy 4", "remove", "replaced"),
    }
    assert history.runs()[0]["id"] == run_id
    assert history.runs()[0]["vocab_version"] == ENERGY_SCALE_VERSION
    assert json.loads(history.runs()[0]["params"]) == {"scale": "spread"}


def test_apply_refuses_while_virtualdj_runs(tmp_path, fitted):
    _, model = fitted
    db = MagicMock()
    with (
        patch("vdj_manager.core.backup.BackupManager") as backup,
        patch("vdj_manager.core.database.virtualdj_running", return_value=True),
    ):
        with pytest.raises(RuntimeError, match="VirtualDJ is running"):
            apply_energy(
                db,
                tmp_path / "db.xml",
                EnergyRun(model, 1, True, {}),
                [],
                "spread",
                TagHistory(tmp_path / "tags.db"),
                [],
            )
    backup.return_value.create_backup.assert_not_called()
    db.save.assert_not_called()
