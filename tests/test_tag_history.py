"""Tests for analysis/tag_history.py."""

import pytest

from vdj_manager.analysis.tag_history import TagHistory

KEY = ("dance-v1", "features:v2", "abc123")


@pytest.fixture
def history(tmp_path):
    return TagHistory(tmp_path / "tags.db")


def _run(history, vocab="dance", version="dance-v1"):
    return history.start_run(
        vocab=vocab,
        vocab_version=version,
        features_version="features:v2",
        models=["effnet"],
        calibration_id=None,
        strictness=1.0,
        db_path="/db.xml",
    )


def test_calibration_lookup_requires_exact_key(history):
    assert history.latest_calibration(KEY) is None
    history.save_calibration(KEY, 10, {"a": 1})
    newest = history.save_calibration(KEY, 20, {"a": 2})
    history.save_calibration(("dance-v1", "features:v2", "other-models"), 5, {"a": 3})
    assert history.latest_calibration(KEY) == (newest, {"a": 2})
    assert history.latest_calibration(("dance-v1", "features:v3", "abc123")) is None


def test_ownership_events_and_families(history):
    run1 = _run(history)
    history.record_changes(
        run1,
        "dance",
        [
            (
                "D:/a.mp3",
                ["#chill", "#sensual"],
                {"#energetic": "legacy"},
                [],
                {"chill": 0.9, "sensual": 0.8},
            ),
        ],
    )
    run2 = _run(history, "elements", "elements-v1")
    history.record_changes(run2, "elements", [("D:/a.mp3", ["#earth"], {}, [], {"earth": 0.7})])
    assert history.owned_tags("dance", ["D:/a.mp3"])["D:/a.mp3"] == {"#chill", "#sensual"}
    assert history.owned_tags("elements", ["D:/a.mp3", "D:/b.mp3"]) == {
        "D:/a.mp3": {"#earth"},
        "D:/b.mp3": set(),
    }
    assert history.tracks_with_history("dance", ["D:/a.mp3", "D:/b.mp3"]) == {"D:/a.mp3"}

    run3 = _run(history, version="dance-v2")
    history.record_changes(
        run3,
        "dance",
        [
            (
                "D:/a.mp3",
                ["#groove"],
                {"#chill": "owned"},
                ["#sensual"],
                {"groove": 0.5, "sensual": 0.7},
            ),
        ],
    )
    assert history.owned_tags("dance", ["D:/a.mp3"])["D:/a.mp3"] == {"#sensual", "#groove"}
    events = [
        (e["vocab_version"], e["action"], e["tag"]) for e in history.track_history("D:/a.mp3")
    ]
    assert events == [
        ("dance-v1", "remove", "#energetic"),
        ("dance-v1", "add", "#chill"),
        ("dance-v1", "add", "#sensual"),
        ("elements-v1", "add", "#earth"),
        ("dance-v2", "remove", "#chill"),
        ("dance-v2", "add", "#groove"),
    ]


def test_remap_path_moves_history(history):
    run = _run(history)
    history.record_changes(run, "dance", [("D:/old.mp3", ["#chill"], {}, [], {})])
    history.remap_path("D:/old.mp3", "/Volumes/X/new.mp3")
    assert history.owned_tags("dance", ["/Volumes/X/new.mp3"])["/Volumes/X/new.mp3"] == {"#chill"}
    assert history.track_history("D:/old.mp3") == []


def test_remap_path_onto_a_track_that_owns_the_same_tag(history):
    """Both entries were tagged before the old one was folded into the new (2026-12-20)."""
    run = _run(history)
    history.record_changes(
        run,
        "dance",
        [("D:/old.mp3", ["#chill", "#slow"], {}, [], {}), ("D:/new.flac", ["#chill"], {}, [], {})],
    )
    history.remap_path("D:/old.mp3", "D:/new.flac")
    assert history.owned_tags("dance", ["D:/new.flac"])["D:/new.flac"] == {"#chill", "#slow"}
    assert history.owned_tags("dance", ["D:/old.mp3"]).get("D:/old.mp3", set()) == set()


def test_many_paths(history):
    run = _run(history)
    paths = [f"D:/{i}.mp3" for i in range(1200)]
    history.record_changes(run, "dance", [(p, ["#x"], {}, [], {}) for p in paths])
    assert all(v == {"#x"} for v in history.owned_tags("dance", paths).values())
    assert len(history.tracks_with_history("dance", paths)) == 1200
    assert history.runs()[0]["vocab"] == "dance"


def test_old_database_gains_params_column(tmp_path):
    import sqlite3

    db = tmp_path / "tags.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL, "
        "vocab TEXT NOT NULL, vocab_version TEXT NOT NULL, features_version TEXT NOT NULL, "
        "models TEXT NOT NULL, calibration_id INTEGER, strictness REAL NOT NULL, db_path TEXT)"
    )
    conn.commit()
    conn.close()
    history = TagHistory(db)
    history.start_run(
        vocab="energy",
        vocab_version="energy-v1",
        features_version="features:v2",
        models=[],
        calibration_id=None,
        strictness=1.0,
        db_path=None,
        params={"scale": "mik"},
    )
    assert history.runs()[0]["params"] == '{"scale": "mik"}'
