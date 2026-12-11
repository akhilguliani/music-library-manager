"""Tests for analysis/style.py and analysis/linear_model.py (Phase 6 style)."""

from collections import Counter
from unittest.mock import patch

import numpy as np
import pytest

from vdj_manager.analysis.linear_model import LinearModel, TrackInput, auc, fit_linear, mean_auc
from vdj_manager.analysis.style import (
    StyleLabel,
    StyleModel,
    fit_style,
    has_style_tag,
    model_key,
    prepare_style,
    song_label,
    style_labels,
    tag_tracks,
)
from vdj_manager.analysis.tag_history import TagHistory
from vdj_manager.config import STYLES
from vdj_manager.core.models import Song, Tags


def _song(path="D:/Main/a.mp3", title="", genre="", user2=""):
    return Song(FilePath=path, tags=Tags(Title=title, Genre=genre, User2=user2))


# -- labels ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        (
            {"title": "Waves - Zouk Remix (DJ Alexy)", "genre": "Pop"},
            StyleLabel("zouk", True, "title"),
        ),
        ({"title": "Despacito Kizomba Remix"}, StyleLabel("kizomba", True, "title")),
        ({"path": "D:/x/Urbankiz/DjLy - Kiz Love.mp3"}, StyleLabel("kizomba", True, "title")),
        ({"user2": "#groove #Kiz"}, StyleLabel("kizomba", True, "hand")),
        ({"genre": "Zouk Remix"}, StyleLabel("zouk", True, "genre")),
        ({"genre": "Kizomba"}, StyleLabel("kizomba", True, "genre")),
        ({"genre": "Zoukable Chill"}, StyleLabel("fusion", True, "genre")),
        ({"genre": "Pop"}, StyleLabel("fusion", False, "genre")),
        ({"genre": "Zouk/Kizomba"}, StyleLabel(None)),
        (
            {"genre": "Zouk/Kizomba", "path": "D:/Classic Zouk/a.mp3"},
            StyleLabel("zouk", False, "path"),
        ),
        (
            {"genre": "www.songs.pk", "path": "D:/ZOUK 2022/a.mp3"},
            StyleLabel("zouk", False, "path"),
        ),
        ({"genre": "Pop", "path": "D:/ZOUK 2022/a.mp3"}, StyleLabel(None, False, "conflict")),
        ({"genre": "Pop", "path": "D:/Zoukable songs/a.mp3"}, StyleLabel("fusion", False, "genre")),
        (
            {"genre": "African Music", "path": "D:/Urban Kiz _ Tarraxo/a.mp3"},
            StyleLabel("kizomba", False, "path"),
        ),
        ({"genre": "Other"}, StyleLabel(None)),
        ({"title": "Zoukable Vibes"}, StyleLabel(None)),  # "zoukable" is no zouk title cue
    ],
)
def test_song_label_rules(kwargs, expected):
    assert song_label(_song(**kwargs)) == expected


def test_answers_override_everything():
    songs = [(_song("D:/a.mp3", title="Zouk Remix"), "/a.mp3"), (_song("D:/b.mp3"), "/b.mp3")]
    labels = style_labels(songs, {"D:/a.mp3": "fusion", "D:/b.mp3": "maybe"})
    assert labels["/a.mp3"] == StyleLabel("fusion", True, "answer")
    assert labels["/b.mp3"] == StyleLabel(None)


def test_has_style_tag_and_model_key():
    assert has_style_tag(_song(user2="#groove #Zouk"))
    assert not has_style_tag(_song(user2="#Kiz"))
    a = {"/a": StyleLabel("zouk", True)}
    assert model_key(["m"], a) != model_key(["m"], {"/a": StyleLabel("zouk", False)})
    assert model_key(["m"], a) == model_key(["m"], {**a, "/b": StyleLabel(None)})


# -- linear model --------------------------------------------------------------------


def test_auc_values():
    assert auc(np.array([0.1, 0.4, 0.35, 0.8]), np.array([0, 0, 1, 1])) == 0.75
    assert auc(np.array([1.0, 1.0]), np.array([0, 1])) == 0.5
    assert np.isnan(auc(np.array([1.0]), np.array([1])))


def test_fit_linear_round_trip():
    rng = np.random.default_rng(0)
    train = [TrackInput({"x": float(v)}, None, None, None) for v in rng.normal(size=200)]
    y = np.array([[inp.features["x"] > 0] for inp in train], dtype=float)
    model, oof, score = fit_linear(train, y, mean_auc)
    assert score > 0.95 and oof.shape == (200, 1)
    again = LinearModel.from_dict(model.to_dict())
    assert np.allclose(again.scores(train), model.scores(train))


# -- fit / assign --------------------------------------------------------------------


def _library(n=300, seed=0):
    """Three clusters (zouk, kizomba, fusion); kizomba is the small class."""
    rng = np.random.default_rng(seed)
    inputs, labels, truth = {}, {}, {}
    for i in range(n):
        cls = 1 if i % 10 == 0 else (0 if i % 3 == 0 else 2)
        centre = np.zeros(6)
        centre[cls] = 4.0
        path = f"/m/{i}.mp3"
        inputs[path] = TrackInput(
            {"tempo": float(rng.normal())},
            np.asarray(centre + rng.normal(size=6), dtype=np.float32),
            None,
            None,
        )
        truth[path] = STYLES[cls]
        if i % 2 == 0:
            labels[path] = StyleLabel(STYLES[cls], strong=i % 4 == 0, source="genre")
    return inputs, labels, truth


def test_fit_and_assign_strong_labels_win():
    inputs, labels, truth = _library()
    model = fit_style(inputs, labels, ["m"])
    assert model.cv["accuracy"] > 0.9 and model.cv["recall"]["kizomba"] > 0.8
    assert set(model.cv) >= {"auc", "labels", "strong_labels", "strong_accuracy"}
    # a strong label that contradicts the sound still decides; weak ones don't
    path = "/m/4.mp3"
    wrong = {**labels, path: StyleLabel("kizomba", True, "answer")}
    tagged = tag_tracks(StyleModel.from_dict(model.to_dict()), inputs, wrong)
    assert tagged[path].tags == ["kizomba"]
    assert tagged[path].notes == {"source": "answer", "model": truth[path]}
    unlabeled = [p for p in inputs if p not in labels]
    assert np.mean([tagged[p].tags[0] == truth[p] for p in unlabeled]) > 0.9
    assert all(tagged[p].notes["source"] == "model" for p in unlabeled)
    assert all(set(t.scores) == set(STYLES) for t in tagged.values())


def test_fit_needs_labels_for_every_style():
    inputs, labels, _ = _library()
    only_two = {p: lab for p, lab in labels.items() if lab.style != "kizomba"}
    with pytest.raises(ValueError, match="per style"):
        fit_style(inputs, only_two, ["m"])


def test_prepare_style_stores_and_reuses_model(tmp_path):
    inputs, _, truth = _library()
    candidates = [
        (
            _song(
                f"D:{p}",
                genre=(
                    "Zouk"
                    if truth[p] == "zouk" and i % 2 == 0
                    else "Kizomba" if truth[p] == "kizomba" else "Pop"
                ),
            ),
            p,
        )
        for i, p in enumerate(inputs)
    ]
    history = TagHistory(tmp_path / "tags.db")

    def fake_load(cache, paths, with_mik=True):
        loads.append(len(paths))
        return {p: inputs[p] for p in paths if p in inputs}

    loads = []
    with patch("vdj_manager.analysis.energy_scale.load_inputs", side_effect=fake_load):
        first = prepare_style(candidates, candidates, history, None, ["m"])
        again = prepare_style(candidates, candidates[:20], history, None, ["m"])
    assert first.newly_calibrated and not again.newly_calibrated
    assert loads[-1] == 20  # a stored model reads only the tracks in scope
    assert first.calibration_id == again.calibration_id
    assert len(again.plans) == 20
    counts = Counter(p.tags.tags[0] for p in first.plans)
    assert set(counts) == set(STYLES)
    assert all(p.plan.after.split()[-1].lstrip("#") in STYLES for p in first.plans)


def test_share_offsets_match_target_shares():
    from vdj_manager.analysis.linear_model import share_offsets

    rng = np.random.default_rng(0)
    scores = rng.normal(size=(2000, 3)) + np.array([0.0, -1.0, 0.5])
    target = np.array([0.3, 0.2, 0.5])
    offsets = share_offsets(scores, target)
    shares = np.bincount((scores + offsets).argmax(axis=1), minlength=3) / len(scores)
    assert np.abs(shares - target).max() < 0.01
