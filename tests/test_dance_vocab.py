"""Tests for analysis/dance_vocab.py (generic vocabulary scoring)."""

import random

import pytest

from tests.factories import feature_entry
from vdj_manager.analysis.dance_vocab import (
    DANCE,
    Calibration,
    Scorer,
    Vocabulary,
    calibrate,
    flatten,
    models_fingerprint,
)
from vdj_manager.config import DANCE_VOCAB

MODELS = ["effnet", "mood_happy"]


@pytest.fixture(scope="module")
def rows():
    rng = random.Random(7)
    return [flatten(feature_entry(rng)) for _ in range(1000)]


@pytest.fixture(scope="module")
def cal(rows):
    return calibrate(rows, DANCE, "features:v2", MODELS)


def test_flatten_drops_non_numeric_and_embeddings():
    values = flatten(
        {
            "features": {"a": 1, "mode": "minor", "ok": True},
            "models": {"b": 0.5, "embedding": "xx", "mtg_jamendo": {"love": 0.2}},
        }
    )
    assert values == {"a": 1.0, "b": 0.5, "mtg:love": 0.2}


def test_calibration_key_and_roundtrip(cal):
    assert cal.key() == ("dance-v1", "features:v2", models_fingerprint(MODELS))
    assert models_fingerprint(["b", "a"]) == models_fingerprint(["a", "b"])
    again = Calibration.from_dict(cal.to_dict())
    assert again == cal


def test_tag_shares_match_targets(rows, cal):
    scorer = Scorer(DANCE, cal)
    tagged = [scorer.tag(r) for r in rows]
    for tag, spec in DANCE_VOCAB.items():
        share = sum(tag in t.tags for t in tagged) / len(tagged)
        assert share == pytest.approx(spec["share"], abs=0.03), tag


def test_exclusive_axis_split(rows, cal):
    paces = [Scorer(DANCE, cal).tag(r).tags[0] for r in rows]
    assert paces.count("chill") / 1000 == pytest.approx(0.25, abs=0.03)
    assert paces.count("drive") / 1000 == pytest.approx(0.25, abs=0.03)
    assert set(paces) == {"chill", "groove", "drive"}


def test_strictness_scales_tag_counts(rows, cal):
    def total(strictness):
        scorer = Scorer(DANCE, cal, strictness)
        return sum(len(scorer.tag(r).tags) for r in rows)

    assert total(2.0) < total(1.0) < total(0.5)


def test_tag_count_follows_evidence(rows, cal):
    counts = {len(Scorer(DANCE, cal).tag(r).tags) for r in rows}
    assert min(counts) == 1 and max(counts) >= 4  # no fixed cap


def test_strong_signals(cal):
    values = flatten(
        feature_entry(
            random.Random(1),
            mood_relaxed=0.99,
            mood_party=0.0,
            arousal=3.0,
            onset_density_mean=2.0,
            mood_acoustic=0.99,
        )
    )
    tags = Scorer(DANCE, cal).tag(values).tags
    assert tags[0] == "chill" and "acoustic" in tags


def test_vocal_tags_need_vocal_models(cal):
    entry = feature_entry(random.Random(2), voice_instrumental=0.0)
    del entry["models"]["voice_instrumental"], entry["models"]["gender"]
    result = Scorer(DANCE, cal).tag(flatten(entry))
    assert "instrumental" not in result.tags and "instrumental" not in result.scores


def test_scores_recorded(cal):
    result = Scorer(DANCE, cal).tag(flatten(feature_entry(random.Random(3))))
    assert set(DANCE_VOCAB) <= set(result.scores)
    assert result.tags[0] in result.scores  # exclusive axis score stored


def test_other_vocabulary_shape_works(rows):
    vocab = Vocabulary(
        "elements-test",
        "elements-test-v1",
        {
            "tags": ("low", "mid", "high"),
            "low_share": 0.3,
            "high_share": 0.3,
            "signals": {"+mood_party": 1.0},
        },
        {"earthy": {"share": 0.2, "signals": {"+low_ratio_mean": 1.0}}},
    )
    cal = calibrate(rows, vocab, "features:v2", MODELS)
    tagged = [Scorer(vocab, cal).tag(r) for r in rows]
    assert sum("earthy" in t.tags for t in tagged) / len(rows) == pytest.approx(0.2, abs=0.03)
    assert vocab.tags() == {"low", "mid", "high", "earthy"}
