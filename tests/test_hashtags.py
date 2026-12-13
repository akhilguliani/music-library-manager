"""Personal hashtag models (analysis/hashtags.py)."""

from unittest.mock import patch

import numpy as np

from vdj_manager.analysis.hashtags import (
    FAMILY,
    fit_hashtags,
    hashtag_answers,
    hashtag_labels,
    model_key,
    prepare_hashtags,
    tag_tracks,
)
from vdj_manager.analysis.labels import LabelStore, LabelTask, make_options
from vdj_manager.analysis.linear_model import (
    TrackInput,
    auc,
    duplicate_groups,
    fit_linear_per_output,
    ridge_oof,
)
from vdj_manager.analysis.tag_history import TagHistory
from vdj_manager.config import HASHTAG_RULES
from vdj_manager.core.models import Song, Tags


def _library(n=400, seed=0):
    """Tracks 0, 8, 16, ... sound 'tribal' (dimension 0); half carry the
    hand tag #Tribal (spelled as the user does), one is #tribal. Two other
    tags: #noise is random (unlearnable), #rare has too few examples."""
    rng = np.random.default_rng(seed)
    candidates, inputs = [], {}
    for i in range(n):
        tribal = i % 8 == 0
        centre = np.zeros(6)
        centre[0] = 3.0 if tribal else 0.0
        local = f"/m/{i}.mp3"
        words = []
        if tribal and i % 16 == 0:
            words.append("#tribal" if i == 16 else "#Tribal")
        if rng.random() < 0.1:
            words.append("#noise")
        if i in (1, 2):
            words.append("#rare")
        words.append("#sensual")  # a dance tag: never learned here
        song = Song(FilePath=f"D:{local}", tags=Tags(User2=" ".join(words)))
        candidates.append((song, local))
        inputs[local] = TrackInput(
            {"tempo": float(rng.normal())},
            np.asarray(centre + rng.normal(size=6), dtype=np.float32),
            None,
            None,
        )
    return candidates, inputs


def test_labels_use_hand_tags_in_users_spelling(tmp_path):
    candidates, _ = _library()
    labels = hashtag_labels(candidates, TagHistory(tmp_path / "t.db"))
    assert labels.tags == ["#noise", "#Tribal"]  # #rare too few, #sensual is a tool tag
    assert len(labels.positive["#Tribal"]) == 25
    assert labels.counts["#rare"] == 2


def test_tags_this_tool_wrote_are_not_training_examples(tmp_path):
    candidates, _ = _library()
    history = TagHistory(tmp_path / "t.db")
    first = hashtag_labels(candidates, history)
    song, local = next((s, p) for s, p in candidates if "#Tribal" in (s.tags.user2 or ""))
    run = history.start_run(
        vocab=FAMILY,
        vocab_version="v",
        features_version="f",
        models=[],
        calibration_id=None,
        strictness=1.0,
        db_path="db",
    )
    history.record_changes(run, FAMILY, [(song.file_path, ["#Tribal"], {}, [], {})])
    again = hashtag_labels(candidates, history)
    assert local in first.positive["#Tribal"] and local not in again.positive["#Tribal"]


def test_answers_add_positives_and_negatives(tmp_path):
    candidates, _ = _library()
    store = LabelStore()
    task = LabelTask("t", "?", make_options(["yes", "no"]), {"kind": "hashtag", "tag": "Tribal"})
    store.create_task(task, [])
    store.answer("t", "D:/m/3.mp3", "yes")
    store.answer("t", "D:/m/0.mp3", "no")  # hand-tagged, but the answer wins
    answers = hashtag_answers(store)
    assert answers == {"#tribal": {"D:/m/3.mp3": True, "D:/m/0.mp3": False}}
    labels = hashtag_labels(candidates, TagHistory(tmp_path / "t.db"), answers)
    assert "/m/3.mp3" in labels.positive["#Tribal"]
    assert "/m/0.mp3" not in labels.positive["#Tribal"]
    assert labels.negative["#Tribal"] == {"/m/0.mp3"}


def test_fit_writes_only_learnable_tags_and_respects_no(tmp_path):
    candidates, inputs = _library()
    labels = hashtag_labels(candidates, TagHistory(tmp_path / "t.db"))
    labels.negative["#Tribal"].add("/m/8.mp3")
    model = fit_hashtags(inputs, labels, ["m"])
    assert model.written == ["#Tribal"]
    assert model.cv["tags"]["#Tribal"]["auc"] > 0.9
    assert model.cv["tags"]["#noise"]["auc"] < 0.8
    tagged = tag_tracks(model, inputs, labels)
    tribal = {p for p, t in tagged.items() if t.tags == ["Tribal"]}
    assert tribal and len(tribal) <= 0.05 * len(inputs)  # cap: top 3% out of fold
    assert "/m/8.mp3" not in tribal
    assert all(int(p[3:-4]) % 8 == 0 for p in tribal)  # only tribal-sounding tracks


def test_prepare_stores_reuses_and_keeps_hand_tags(tmp_path):
    candidates, inputs = _library()
    history = TagHistory(tmp_path / "t.db")

    def fake_load(cache, paths, with_mik=True):
        loads.append(len(paths))
        return {p: inputs[p] for p in paths if p in inputs}

    loads: list[int] = []
    with patch("vdj_manager.analysis.energy_scale.load_inputs", side_effect=fake_load):
        first, _ = prepare_hashtags(candidates, candidates, history, None, ["m"])
        again, _ = prepare_hashtags(candidates, candidates[:10], history, None, ["m"])
    assert first.newly_calibrated and not again.newly_calibrated
    assert loads[-1] == 10
    for p in first.plans:
        before = p.plan.before.split()
        assert set(before) <= set(p.plan.after.split())  # nothing of yours removed
        assert "#tribal" not in [w.lower() for w in p.plan.added] or "#Tribal" not in before


def test_fit_linear_per_output_picks_alpha_per_column():
    rng = np.random.default_rng(1)
    train = [
        TrackInput({"x": float(v), "z": float(rng.normal())}, None, None, None)
        for v in rng.normal(size=300)
    ]
    x = np.array([t.features["x"] for t in train])
    y = np.stack([x > 0.5, rng.random(300) < 0.2], axis=1).astype(float)
    model, oof, aucs, alphas = fit_linear_per_output(train, y, alphas=(1.0, 1e6))
    assert aucs[0] > 0.95 and abs(aucs[0] - auc(oof[:, 0], y[:, 0])) < 1e-9
    assert alphas[0] == 1.0 and model.alpha == max(alphas)
    assert model.scores(train).shape == (300, 2)


# --- audit fixes: cap, gate, rules, grouped folds ---------------------------


def test_written_tag_never_exceeds_max_share_of_the_library(tmp_path):
    """The cap is read off the final model's scores (the ones tagging uses);
    an out-of-fold threshold applied to them let tags overshoot it."""
    candidates, inputs = _library(n=800)
    labels = hashtag_labels(candidates, TagHistory(tmp_path / "t.db"))
    model = fit_hashtags(inputs, labels, [])
    tagged = tag_tracks(model, inputs, labels)
    limit = int(np.ceil(HASHTAG_RULES["max_share"] * len(inputs)))
    for tag in model.written:
        count = sum(tag.lstrip("#") in t.tags for t in tagged.values())
        assert 0 < count <= limit, (tag, count, limit)


def test_small_tag_spreads_at_most_max_per_example_times_its_examples(tmp_path):
    candidates, inputs = _library(n=800)
    labels = hashtag_labels(candidates, TagHistory(tmp_path / "t.db"))
    with patch.dict(HASHTAG_RULES, {"max_per_example": 1.5, "max_share": 1.0}):
        model = fit_hashtags(inputs, labels, [])
        tagged = tag_tracks(model, inputs, labels)
    assert model.written
    for tag in model.written:
        count = sum(tag.lstrip("#") in t.tags for t in tagged.values())
        assert 0 < count <= np.ceil(1.5 * len(labels.positive[tag])), (tag, count)


def test_rule_change_forces_a_refit(tmp_path):
    candidates, inputs = _library()
    labels = hashtag_labels(candidates, TagHistory(tmp_path / "t.db"))
    model = fit_hashtags(inputs, labels, [])
    assert model.cv["rules"]["min_auc"] == HASHTAG_RULES["min_auc"]
    before = model_key([], labels)
    with patch.dict(HASHTAG_RULES, {"min_auc": 0.99999}):
        assert model_key([], labels) != before
    assert model_key([], labels) == before


def test_gate_auc_is_averaged_over_fold_assignments():
    """One assignment decides little for a 10-track tag; the reported AUC is
    the mean over ``repeats`` assignments."""
    rng = np.random.default_rng(1)
    n = 300
    train = [TrackInput({}, rng.normal(size=8).astype(np.float32), None, None) for _ in range(n)]
    y = np.zeros((n, 1))
    y[rng.choice(n, 10, replace=False), 0] = 1.0
    single = [fit_linear_per_output(train, y, alphas=(1000.0,), seed=s)[2][0] for s in range(5)]
    averaged = fit_linear_per_output(train, y, alphas=(1000.0,), seed=0, repeats=5)[2][0]
    assert abs(averaged - np.mean(single)) < 1e-9
    assert max(single) - min(single) > 0.01  # seeds disagree; the mean does not move


def test_duplicate_groups_finds_copies_of_a_recording():
    rng = np.random.default_rng(0)
    base = rng.normal(size=(4, 16))
    embeddings = [base[0], base[1], base[0] * 1.0001, None, base[2], base[1] + 1e-5, np.zeros(16)]
    groups = duplicate_groups(embeddings)
    assert groups[0] == groups[2] and groups[1] == groups[5]
    assert len({groups[0], groups[1], groups[3], groups[4], groups[6]}) == 5


def test_grouped_folds_stop_duplicates_from_leaking():
    """Every recording twice, random labels: with the copies in different
    folds the model 'predicts' the held-out copy; grouped, it cannot."""
    rng = np.random.default_rng(0)
    half = 150
    x = rng.normal(size=(half, 120))
    labels = (rng.random(half) < 0.5).astype(float)
    z = np.vstack([x, x])
    y = np.concatenate([labels, labels])
    gram = z.T @ z
    leaky = ridge_oof(z, y, gram, [1.0], 5, 0)[0]
    grouped = ridge_oof(z, y, gram, [1.0], 5, 0, duplicate_groups(list(z)))[0]
    assert auc(leaky, y) > 0.8
    assert auc(grouped, y) < 0.65
