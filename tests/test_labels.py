"""Tests for analysis/labels.py and analysis/label_queues.py (labeling)."""

import numpy as np
import pytest

from vdj_manager.analysis.elements import fit_elements, training_labels
from vdj_manager.analysis.label_queues import BUILDERS, LabelContext, build
from vdj_manager.analysis.labels import SKIP, LabelStore, LabelTask, QueueItem, make_options
from vdj_manager.analysis.linear_model import TrackInput
from vdj_manager.core.models import Song, Tags


def _task(name="t", values=("yes", "no"), kind="hashtag"):
    return LabelTask(name, "Is it?", make_options(list(values)), {"kind": kind})


def test_make_options_keys_and_text():
    opts = make_options(["still-water", "none"])
    assert [(o.value, o.text, o.key) for o in opts] == [
        ("still-water", "Still Water", "1"),
        ("none", "None", "2"),
    ]
    assert "s" not in [o.key for o in make_options([str(i) for i in range(20)])]


def test_store_round_trip_progress_and_answers(tmp_path):
    store = LabelStore(tmp_path / "l.db")
    store.create_task(
        _task(), [QueueItem("D:/a.mp3", "hint a"), QueueItem("D:/b.mp3"), QueueItem("D:/a.mp3")]
    )
    assert [t.name for t in store.tasks()] == ["t"]
    assert store.queue("t") == [QueueItem("D:/a.mp3", "hint a"), QueueItem("D:/b.mp3")]
    store.answer("t", "D:/a.mp3", "yes")
    store.answer("t", "D:/a.mp3", "no")  # replaced
    store.answer("t", "D:/b.mp3", SKIP)
    assert store.progress() == {"t": (2, 2)}
    assert store.answers("t") == {"D:/a.mp3": "no"}
    assert store.answers("t", include_skips=True)["D:/b.mp3"] == SKIP


def test_store_rejects_bad_values_and_duplicates(tmp_path):
    store = LabelStore(tmp_path / "l.db")
    store.create_task(_task(), [])
    with pytest.raises(ValueError, match="already exists"):
        store.create_task(_task(), [])
    with pytest.raises(ValueError, match="not an option"):
        store.answer("t", "D:/a.mp3", "maybe")
    with pytest.raises(ValueError, match="unique"):
        store.create_task(_task("u", ("yes", "yes")), [])
    with pytest.raises(ValueError, match="No label task"):
        store.answer("missing", "D:/a.mp3", "yes")


def test_answers_by_source_newest_task_wins_and_delete(tmp_path):
    store = LabelStore(tmp_path / "l.db")
    vals = ("earth", "wind", "none")
    store.create_task(
        LabelTask("a", "?", make_options(list(vals)), {"kind": "elements"}, "2026-01-01"), []
    )
    store.create_task(
        LabelTask("b", "?", make_options(list(vals)), {"kind": "elements"}, "2026-02-01"), []
    )
    store.answer("a", "D:/x.mp3", "earth")
    store.answer("b", "D:/x.mp3", "wind")
    store.answer("a", "D:/y.mp3", "none")
    assert store.answers_by_source("elements") == {"D:/x.mp3": "wind", "D:/y.mp3": "none"}
    store.delete_task("b")
    assert store.answers_by_source("elements") == {"D:/x.mp3": "earth", "D:/y.mp3": "none"}


def test_remap_follows_renamed_paths(tmp_path):
    store = LabelStore(tmp_path / "l.db")
    store.create_task(_task(), [QueueItem("D:/old.mp3")])
    store.answer("t", "D:/old.mp3", "yes")
    store.remap_path("D:/old.mp3", "E:/new.mp3")
    assert store.queue("t")[0].file_path == "E:/new.mp3"
    assert store.answers("t") == {"E:/new.mp3": "yes"}


def test_remap_onto_a_path_that_already_has_an_answer(tmp_path):
    store = LabelStore(tmp_path / "l.db")
    store.create_task(_task(), [QueueItem("D:/old.mp3"), QueueItem("D:/new.flac")])
    store.answer("t", "D:/old.mp3", "yes")
    store.answer("t", "D:/new.flac", "no")
    store.remap_path("D:/old.mp3", "D:/new.flac")
    assert store.answers("t") == {"D:/new.flac": "no"}


def test_default_store_is_isolated_in_tests(tmp_path):
    # conftest redirects LABELS_DB; the real ~/.vdj_manager/labels.db is untouched
    assert str(LabelStore().db_path).startswith(str(tmp_path))


# -- queue builders ----------------------------------------------------------------

ELEMENTS = ("earth", "water", "fire", "wind")


def _library(n=200, seed=0):
    rng = np.random.default_rng(seed)
    cands, inputs, seeds = [], {}, {e: [] for e in ELEMENTS}
    for i in range(n):
        el = i % 4
        centre = np.zeros(8)
        centre[el] = 5.0
        local = f"/m/{i}.mp3"
        user2 = (
            "#groove" + (" #sensual" if i % 3 == 0 else "") + (" #HighEnergy" if i % 8 == 2 else "")
        )
        song = Song(FilePath=f"D:/m/{i}.mp3", tags=Tags(User2=user2, Grouping="5"))
        cands.append((song, local))
        inputs[local] = TrackInput(
            {"arousal": float(rng.normal())},
            np.asarray(centre + rng.normal(size=8), dtype=np.float32),
            None,
            None,
        )
        if i % 8 < 4:
            seeds[ELEMENTS[el]].append(local)
    return cands, inputs, seeds


@pytest.fixture(scope="module")
def lib():
    cands, inputs, seeds = _library()
    seeds["earth"][0:3], seeds["water"][0:3] = (
        seeds["water"][0:3],
        seeds["earth"][0:3],
    )  # noisy lists
    labels = training_labels(seeds)
    model = fit_elements(inputs, labels, {}, "features:v2", ["m"])
    return cands, inputs, labels, model


def test_review_finds_mislabeled_seeds(lib):
    cands, inputs, labels, model = lib
    task, queue = build(
        "review_element_labels", LabelContext(cands, model, inputs, labels), {"n": 50}
    )
    assert task.source["kind"] == "elements" and task.option_values()[-1] == "none"
    flagged = {q.file_path for q in queue}
    assert len(flagged) >= 4
    assert all("your label:" in q.hint for q in queue)


def test_close_calls_and_outliers_skip_labeled_tracks(lib):
    cands, inputs, labels, model = lib
    labeled_db = {s.file_path for s, local in cands if local in labels}
    for name, params in [
        ("element_close_calls", {"first": "water", "second": "wind", "n": 10}),
        ("element_outliers", {"element": "wind", "n": 10}),
    ]:
        task, queue = build(name, LabelContext(cands, model, inputs, labels), params)
        assert 0 < len(queue) <= 10
        assert not {q.file_path for q in queue} & labeled_db


def test_hashtag_check_is_balanced_and_hides_tags(lib):
    cands = lib[0]
    task, queue = build("hashtag_check", LabelContext(cands), {"tag": "#Sensual", "n": 20})
    assert task.source == {
        "kind": "hashtag",
        "tag": "sensual",
        "builder": "hashtag_check",
        "hide_tags": True,
    }
    tagged = {s.file_path for s, _ in cands if "#sensual" in s.tags.user2}
    assert sum(q.file_path in tagged for q in queue) == 10 and len(queue) == 20


def test_hashtag_suggestions_returns_untagged_lookalikes(lib):
    cands, inputs = lib[0], lib[1]
    task, queue = build(
        "hashtag_suggestions", LabelContext(cands, inputs=inputs), {"tag": "HighEnergy", "n": 10}
    )
    tagged = {s.file_path for s, _ in cands if "#HighEnergy" in s.tags.user2}
    assert len(queue) == 10 and not {q.file_path for q in queue} & tagged
    # HighEnergy sits on element index 2 (fire): suggestions should mostly be fire-like
    fire = {s.file_path for i, (s, _) in enumerate(cands) if i % 4 == 2}
    assert sum(q.file_path in fire for q in queue) >= 7
    with pytest.raises(ValueError, match="at least 5"):
        build("hashtag_suggestions", LabelContext(cands, inputs=inputs), {"tag": "nobody", "n": 5})


def test_hashtag_suggestions_do_not_learn_from_tool_written_tags(lib):
    """Tags the hashtags family wrote are guesses, not examples: they don't
    train the ranker and stay eligible for review."""
    cands, inputs = lib[0], lib[1]
    tagged = [s.file_path for s, _ in cands if "#HighEnergy" in s.tags.user2]
    by_tool = {path: {"#highenergy"} for path in tagged[5:]}
    ctx = LabelContext(cands, inputs=inputs, tool_hashtags=by_tool)

    _, queue = build("hashtag_suggestions", ctx, {"tag": "HighEnergy", "n": len(cands)})
    queued = {q.file_path for q in queue}

    assert set(by_tool) <= queued  # the tool's own guesses are asked about
    assert not queued & set(tagged[:5])  # your own tags are not

    all_tool = LabelContext(
        cands, inputs=inputs, tool_hashtags={path: {"#highenergy"} for path in tagged[1:]}
    )
    with pytest.raises(ValueError, match="at least 5"):
        build("hashtag_suggestions", all_tool, {"tag": "HighEnergy", "n": 5})


def test_from_vdj_list_matches_db_or_local_paths(tmp_path, lib):
    cands = lib[0]
    lst = tmp_path / "Pick.vdjfolder"
    lst.write_text(
        '<VirtualFolder><song path="/m/1.mp3" idx="0" /><song path="D:/m/2.mp3" idx="1" />'
        '<song path="/elsewhere.mp3" idx="2" /></VirtualFolder>'
    )
    task, queue = build(
        "from_vdj_list",
        LabelContext(cands),
        {"list_file": str(lst), "options": "keep, drop", "question": "Keep?"},
    )
    assert [q.file_path for q in queue] == ["D:/m/1.mp3", "D:/m/2.mp3"]
    assert task.option_values() == ["keep", "drop"] and task.source["kind"] == "custom"
    lst.write_text("<VirtualFolder><song")  # unreadable list: empty queue, no crash
    assert build("from_vdj_list", LabelContext(cands), {"list_file": str(lst)})[1] == []


def test_every_builder_is_registered_with_defaults():
    for name, spec in BUILDERS.items():
        assert spec.title and spec.description and isinstance(spec.params, dict), name
        assert set(spec.choices) <= set(spec.params), name
        assert spec.prepare is None or callable(spec.prepare), name


def test_review_style_lists_disagreements_first():
    from vdj_manager.analysis.style import StyleLabel, fit_style

    rng = np.random.default_rng(1)
    cands, inputs, labels = [], {}, {}
    for i in range(120):
        cls = i % 3
        centre = np.zeros(4)
        centre[cls] = 4.0
        local = f"/s/{i}.mp3"
        cands.append((Song(FilePath=f"D:/s/{i}.mp3", tags=Tags()), local))
        inputs[local] = TrackInput(
            {}, np.asarray(centre + rng.normal(size=4), np.float32), None, None
        )
        if i % 2 == 0:
            labels[local] = StyleLabel(("zouk", "kizomba", "fusion")[cls], True, "genre")
    model = fit_style(inputs, labels, ["m"])
    labels["/s/0.mp3"] = StyleLabel("fusion", True, "answer")  # really zouk
    ctx = LabelContext(cands, model=model, inputs=inputs, labels=labels)
    task, queue = build("review_style", ctx, {"n": 10})
    assert task.source == {"kind": "style", "builder": "review_style"}
    assert queue[0] == QueueItem("D:/s/0.mp3", "your label: fusion · model: zouk")
    assert len(queue) == 10 and all("close call" in q.hint for q in queue[1:])
