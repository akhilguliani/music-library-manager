"""Tests for analysis/elements.py (Phase 4: Earth / Water / Fire / Wind)."""

import json
from collections import Counter
from unittest.mock import patch

import numpy as np
import pytest

from vdj_manager.analysis.elements import (
    ELEMENT_NAMES,
    ElementModel,
    fit_elements,
    has_element_tag,
    load_seeds,
    model_key,
    prepare_elements,
    read_seed_folder,
    training_labels,
)
from vdj_manager.analysis.linear_model import TrackInput
from vdj_manager.analysis.tag_history import TagHistory
from vdj_manager.config import ELEMENTS
from vdj_manager.core.models import Song, Tags


def _library(n: int = 400, seed: int = 0):
    """Four clusters in embedding space (one per element); energy varies
    inside each cluster. Every 4th track per element is a seed."""
    rng = np.random.default_rng(seed)
    inputs, energies, truth = {}, {}, {}
    seeds: dict[str, list[str]] = {e: [] for e in ELEMENT_NAMES}
    for i in range(n):
        el = i % 4
        path = f"/t/{i}.mp3"
        centre = np.zeros(8)
        centre[el] = 5.0
        inputs[path] = TrackInput(
            features={"arousal": rng.normal(), "noise": rng.normal()},
            embedding=np.asarray(centre + rng.normal(size=8), dtype=np.float32),
            mik=None,
            detail=None,
        )
        energies[path] = int(rng.integers(1, 11))
        truth[path] = ELEMENT_NAMES[el]
        if i % 16 < 4:
            seeds[ELEMENT_NAMES[el]].append(path)
    return inputs, energies, truth, seeds


@pytest.fixture(scope="module")
def fitted():
    inputs, energies, truth, seeds = _library()
    return (
        inputs,
        energies,
        truth,
        fit_elements(inputs, training_labels(seeds), energies, "features:v2", ["m"]),
    )


def test_fit_learns_the_seeded_elements(fitted):
    inputs, energies, truth, model = fitted
    assert model.cv["accuracy"] > 0.9
    assert set(model.cv["recall"]) == set(ELEMENT_NAMES)
    tagged = model.assign(inputs, energies)
    placed = [(truth[p], t.tags[0]) for p, t in tagged.items() if t.tags]
    assert np.mean([a == b for a, b in placed]) > 0.95


def test_weakest_and_unfamiliar_get_no_element(fitted):
    inputs, energies, _, model = fitted
    tagged = model.assign(inputs, energies)
    none = sum(not t.tags for t in tagged.values())
    # none_share 0.15 and unfamiliar_share 0.12 overlap
    assert 0.15 * len(inputs) - 3 <= none <= 0.27 * len(inputs) + 3
    assert all(set(ELEMENT_NAMES) <= set(t.scores) for t in tagged.values())


def test_track_unlike_every_seed_gets_no_element(fitted):
    _, _, _, model = fitted
    # Strongly "earth" by the linear classifier, but in a direction no seed covers.
    far = np.zeros(8, dtype=np.float32)
    far[0], far[7] = 8.0, -40.0
    odd = TrackInput({"arousal": 0.0}, far, None, None)
    near = TrackInput({"arousal": 0.0}, np.eye(8, dtype=np.float32)[0] * 5.0, None, None)
    tagged = model.assign({"/odd.mp3": odd, "/near.mp3": near}, {})
    assert tagged["/odd.mp3"].tags == []
    assert tagged["/odd.mp3"].scores["familiarity"] < model.unfamiliar_cut
    assert tagged["/near.mp3"].tags[0] == "earth"


def test_no_embedding_means_unfamiliar(fitted):
    _, _, _, model = fitted
    tagged = model.assign({"/x.mp3": TrackInput({"arousal": 0.0}, None, None, None)}, {})
    assert tagged["/x.mp3"].tags == []


def test_tiers_follow_energy_within_element(fitted):
    inputs, energies, _, model = fitted
    tagged = model.assign(inputs, energies)
    for e in ELEMENT_NAMES:
        tiers = ELEMENTS[e]["tiers"]
        by_tier = {t: [] for t in tiers}
        for path, t in tagged.items():
            if t.tags[:1] == [e]:
                by_tier[t.tags[1]].append(energies[path])
        counts = [len(v) for v in by_tier.values()]
        assert min(counts) > 0.2 * sum(counts)  # roughly thirds
        medians = [np.median(by_tier[t]) for t in tiers]
        assert medians == sorted(medians)


def test_secondary_only_when_close_and_strong(fitted):
    inputs, energies, _, model = fitted
    for t in model.assign(inputs, energies).values():
        if len(t.tags) == 3:
            primary, second = t.tags[0], t.tags[2]
            assert primary != second
            assert t.scores[primary] - t.scores[second] <= model.margin + 1e-3
            assert t.scores[second] >= model.none_cut - 1e-3


def test_missing_energy_uses_neutral_tier(fitted):
    inputs, _, _, model = fitted
    tagged = model.assign(inputs, {})
    assert any(t.tags for t in tagged.values())
    assert all(
        t.scores["tier_value"] == pytest.approx(5.5, abs=0.5) for t in tagged.values() if t.tags
    )


def test_model_round_trips_through_json(fitted):
    inputs, energies, _, model = fitted
    restored = ElementModel.from_dict(json.loads(json.dumps(model.to_dict())))
    assert restored.assign(inputs, energies) == model.assign(inputs, energies)


def test_too_few_seeds_raises():
    inputs, energies, _, seeds = _library()
    seeds["wind"] = seeds["wind"][:3]
    with pytest.raises(ValueError, match="seed tracks per element"):
        fit_elements(inputs, training_labels(seeds), energies, "features:v2", ["m"])


def test_model_key_changes_with_labels_and_models():
    a = {"/a": "earth"}
    assert model_key(["m"], a) != model_key(["m"], {"/a": "water"})
    assert model_key(["m"], a) != model_key(["m"], {**a, "/b": "none"})
    assert model_key(["m"], a) != model_key(["n"], a)
    assert model_key(["m"], a) == model_key(["m"], dict(a))


def test_training_labels_answers_override_seeds():
    seeds = {"earth": ["/m/a.mp3", "/m/b.mp3"], "water": [], "fire": [], "wind": []}
    candidates = [(_song(1), "/m/a.mp3"), (_song(2), "/m/b.mp3"), (_song(3), "/m/c.mp3")]
    answers = {"D:/m/1.mp3": "wind", "D:/m/2.mp3": "none", "D:/m/3.mp3": "fire", "D:/x.mp3": "fire"}
    assert training_labels(seeds, answers, candidates) == {
        "/m/a.mp3": "wind",
        "/m/b.mp3": "none",
        "/m/c.mp3": "fire",
    }
    assert training_labels(seeds, {"D:/m/1.mp3": "maybe"}, candidates)["/m/a.mp3"] == "earth"


def test_none_labels_are_negatives(fitted):
    inputs, energies, truth, seeds = _library()
    labels = training_labels(seeds)
    wind = [p for p in inputs if truth[p] == "wind" and p not in labels][:40]
    with_negatives = {**labels, **{p: "none" for p in wind}}
    model = fit_elements(inputs, with_negatives, energies, "features:v2", ["m"])
    base = fitted[3]
    rows = [inputs[p] for p in wind]
    wind_col = list(ELEMENT_NAMES).index("wind")
    assert model.cv["negatives"] == 40
    assert model._classifier(rows)[:, wind_col].mean() < base._classifier(rows)[:, wind_col].mean()


# -- seeds -------------------------------------------------------------------


def _write_list(path, songs):
    body = "".join(f'\t<song path="{s}" idx="{i}" />\n' for i, s in enumerate(songs))
    path.write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>\n<VirtualFolder>\n{body}</VirtualFolder>\n'
    )


def test_read_seed_folder_uses_tier_lists_only(tmp_path):
    earth = tmp_path / "1 Earth.subfolders"
    wind = tmp_path / "4 Wind.subfolders"
    earth.mkdir()
    wind.mkdir()
    _write_list(earth / "1 Soil - slow.vdjfolder", ["/m/a.mp3", "/m/shared.mp3"])
    _write_list(earth / "4 Named for Earth.vdjfolder", ["/m/named.mp3"])  # not a tier list
    _write_list(earth / "._1 Soil - slow.vdjfolder", ["/m/apple.mp3"])  # AppleDouble
    (earth / "2 Broken.vdjfolder").write_text("<VirtualFolder><song")  # unreadable
    _write_list(wind / "3 Gale.vdjfolder", ["/m/w.mp3", "/m/shared.mp3"])
    seeds = read_seed_folder(tmp_path)
    assert seeds == {"earth": ["/m/a.mp3"], "water": [], "fire": [], "wind": ["/m/w.mp3"]}


def test_load_seeds_snapshots_and_reuses(tmp_path):
    folder = tmp_path / "Elements.subfolders"
    (folder / "2 Water.subfolders").mkdir(parents=True)
    _write_list(folder / "2 Water.subfolders" / "1 Still.vdjfolder", ["/m/x.mp3"])
    snap = tmp_path / "seeds.json"
    assert load_seeds(folder, snap)["water"] == ["/m/x.mp3"]
    # The folder changes (e.g. rebuilt from our output): the snapshot wins.
    _write_list(folder / "2 Water.subfolders" / "1 Still.vdjfolder", ["/m/y.mp3"])
    assert load_seeds(folder, snap)["water"] == ["/m/x.mp3"]
    assert load_seeds(folder, snap, reseed=True)["water"] == ["/m/y.mp3"]
    assert json.loads(snap.read_text())["source"] == str(folder)


def test_load_seeds_empty_folder_raises(tmp_path):
    with pytest.raises(ValueError, match="No element seed lists"):
        load_seeds(tmp_path, tmp_path / "seeds.json")


# -- workflow ------------------------------------------------------------------


def _song(i: int, user2: str | None = None, energy: str | None = "5") -> Song:
    return Song(FilePath=f"D:/m/{i}.mp3", tags=Tags(User2=user2, Grouping=energy))


def test_has_element_tag_any_case():
    assert has_element_tag(_song(0, "#groove #Water"))
    assert not has_element_tag(_song(0, "#groove #waterfall"))
    assert not has_element_tag(Song(FilePath="D:/x.mp3"))


def test_prepare_reuses_model_and_keeps_hand_tags(tmp_path):
    inputs, energies, _, seeds = _library()
    paths = list(inputs)
    candidates = [(_song(i, "#groove #Kiz", str(energies[p])), p) for i, p in enumerate(paths)]
    history = TagHistory(tmp_path / "tags.db")
    with patch(
        "vdj_manager.analysis.elements.load_inputs",
        side_effect=lambda c, ps, **k: {p: inputs[p] for p in ps},
    ):
        first = prepare_elements(
            candidates, candidates, history, None, ["m"], training_labels(seeds)
        )
        again = prepare_elements(
            candidates, candidates[:10], history, None, ["m"], training_labels(seeds)
        )
    assert first.newly_calibrated and not again.newly_calibrated
    assert again.calibration_id == first.calibration_id
    assert first.vocab.name == "elements"
    tags = Counter(t for p in first.plans for t in p.tags.tags)
    assert set(ELEMENT_NAMES) <= set(tags)
    for p in first.plans:
        assert p.plan.after.split()[:2] == ["#groove", "#Kiz"]  # hand tags untouched
        assert p.plan.after.split()[2:] == [f"#{t}" for t in p.tags.tags]
