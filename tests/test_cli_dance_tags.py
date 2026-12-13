"""CLI tests for `vdj-manager analyze dance-tags` and `analyze tag-history`."""

import json
import random
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from tests.factories import feature_entry as _entry
from vdj_manager import cli as cli_module
from vdj_manager.core.models import Infos, Song, Tags


@pytest.fixture
def setup(tmp_path):
    rng = random.Random(11)
    (tmp_path / "Main").mkdir()
    songs, cache_rows = [], {}
    for i in range(60):
        f = tmp_path / "Main" / f"{i}.mp3"
        f.write_bytes(b"x")
        user2 = "#ClearBeat #energetic" if i == 0 else "#love"
        songs.append(
            Song(FilePath=f"D:/Main/{i}.mp3", tags=Tags(User2=user2), infos=Infos(SongLength=200))
        )
        cache_rows[str(f)] = json.dumps(_entry(rng))
    db = MagicMock()
    db.songs = {s.file_path: s for s in songs}
    db_file = tmp_path / "database.xml"
    db_file.write_text("<VirtualDJ_Database/>")
    backup = MagicMock()
    with (
        patch.object(cli_module, "MYNVME_VDJ_DB", db_file),
        patch.object(cli_module, "get_database", return_value=db),
        patch("vdj_manager.core.backup.BackupManager", return_value=backup),
        patch("vdj_manager.analysis.track_filter.DEFAULT_PATH_MAPPINGS", {"D:/": f"{tmp_path}/"}),
        patch(
            "vdj_manager.analysis.analysis_cache.AnalysisCache.get_batch", return_value=cache_rows
        ),
        patch("vdj_manager.analysis.tag_history.TAG_HISTORY_DB", tmp_path / "tags.db"),
        patch("vdj_manager.core.database.virtualdj_running", return_value=False),
        patch(
            "vdj_manager.analysis.model_suite.ModelSuite.required_models", return_value=["effnet"]
        ),
    ):
        yield db, backup, tmp_path


def _run(*args):
    return CliRunner().invoke(cli_module.cli, ["analyze", "dance-tags", *args])


def test_preview_never_writes(setup):
    db, backup, _ = setup
    result = _run("--show", "5")
    assert result.exit_code == 0, result.output
    assert "Calibrated on 60 tracks" in result.output
    assert "Preview only" in result.output
    db.update_song_tags.assert_not_called()
    db.save.assert_not_called()
    backup.create_backup.assert_not_called()


def test_apply_writes_backs_up_and_records_history(setup):
    db, backup, tmp_path = setup
    result = _run("--apply", "--show", "0")
    assert result.exit_code == 0, result.output
    backup.create_backup.assert_called_once()
    db.save.assert_called_once()
    writes = {c.args[0]: c.kwargs["User2"] for c in db.update_song_tags.call_args_list}
    first = writes["D:/Main/0.mp3"].split()
    assert first[0] == "#ClearBeat"  # hand tag kept, first
    assert "#energetic" not in first  # legacy tool tag replaced
    assert first[1] in {"#chill", "#groove", "#drive"}

    hist = CliRunner().invoke(
        cli_module.cli, ["analyze", "tag-history", "--track", "D:/Main/0.mp3"]
    )
    assert hist.exit_code == 0, hist.output
    assert "#energetic" in hist.output and "remove" in hist.output and "add" in hist.output
    from vdj_manager.analysis.tag_history import TagHistory

    run = TagHistory(tmp_path / "tags.db").runs()[0]
    assert (run["vocab"], run["vocab_version"], run["features_version"]) == (
        "dance",
        "dance-v1",
        "features:v2",
    )
    listing = CliRunner().invoke(cli_module.cli, ["analyze", "tag-history"])
    assert listing.exit_code == 0 and "Tagging runs" in listing.output


def test_rerun_with_stricter_threshold_only_touches_owned_tags(setup):
    db, _, _ = setup
    _run("--apply", "--show", "0")
    first = {c.args[0]: c.kwargs["User2"] for c in db.update_song_tags.call_args_list}
    for path, user2 in first.items():  # reflect the write in the in-memory songs
        db.songs[path].tags.user2 = user2
    db.update_song_tags.reset_mock()

    result = _run("--apply", "--strictness", "3", "--show", "0")
    assert result.exit_code == 0, result.output
    second = {c.args[0]: c.kwargs["User2"] for c in db.update_song_tags.call_args_list}
    assert second, "stricter thresholds should drop some tool tags"
    for path, user2 in second.items():
        assert set(user2.split()) <= set(first[path].split()) | {"#chill", "#groove", "#drive"}
        if path == "D:/Main/0.mp3":
            assert user2.split()[0] == "#ClearBeat"


def test_stored_calibration_reused_until_recalibrate(setup):
    _run("--show", "0")
    again = _run("--show", "0")
    assert "Calibrated on" not in again.output
    forced = _run("--recalibrate", "--show", "0")
    assert "Calibrated on 60 tracks" in forced.output


def test_no_features_message(setup):
    with patch("vdj_manager.analysis.analysis_cache.AnalysisCache.get_batch", return_value={}):
        result = _run()
    assert "run `vdj-manager analyze features` first" in result.output


def test_models_change_forces_recalibration(setup):
    _run("--show", "0")
    with patch(
        "vdj_manager.analysis.model_suite.ModelSuite.required_models",
        return_value=["effnet", "voice_instrumental"],
    ):
        again = _run("--show", "0")
    assert "Calibrated on 60 tracks" in again.output


def test_legacy_tags_only_stripped_on_first_run(setup):
    db, _, _ = setup
    _run("--apply", "--show", "0")
    first = {c.args[0]: c.kwargs["User2"] for c in db.update_song_tags.call_args_list}
    for path, user2 in first.items():
        db.songs[path].tags.user2 = user2
    # The user hand-types #happy (an MTG class) after the first run.
    db.songs["D:/Main/0.mp3"].tags.user2 += " #happy"
    db.update_song_tags.reset_mock()
    _run("--apply", "--show", "0")
    writes = {c.args[0]: c.kwargs["User2"] for c in db.update_song_tags.call_args_list}
    assert "#happy" in writes.get("D:/Main/0.mp3", db.songs["D:/Main/0.mp3"].tags.user2)


def test_sample_with_stored_calibration_loads_only_scope(setup):
    _run("--show", "0")  # builds and stores calibration
    from vdj_manager.analysis import vocab_tagging

    seen = []
    real = vocab_tagging.load_cached_batch

    def spy(cache, paths, with_models=True):
        seen.append(len(paths))
        return real(cache, paths, with_models)

    with patch.object(vocab_tagging, "load_cached_batch", side_effect=spy):
        _run("--sample", "5", "--show", "0")
    assert seen == [5]


def test_apply_refuses_while_virtualdj_is_running(setup):
    db, backup, _ = setup
    with patch("vdj_manager.core.database.virtualdj_running", return_value=True):
        result = _run("--apply", "--recalibrate")
    assert result.exit_code == 1
    assert "VirtualDJ is running" in result.output
    backup.create_backup.assert_not_called()
    db.save.assert_not_called()
