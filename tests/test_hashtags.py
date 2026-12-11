"""Personal hashtag models (analysis/hashtags.py)."""

from unittest.mock import patch

import numpy as np

from vdj_manager.analysis.hashtags import (
    FAMILY,
    fit_hashtags,
    hashtag_answers,
    hashtag_labels,
    prepare_hashtags,
    tag_tracks,
)
from vdj_manager.analysis.labels import LabelStore, LabelTask, make_options
from vdj_manager.analysis.linear_model import TrackInput, auc, fit_linear_per_output
from vdj_manager.analysis.tag_history import TagHistory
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
