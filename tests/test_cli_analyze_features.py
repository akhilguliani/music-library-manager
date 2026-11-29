"""CLI tests for `vdj-manager analyze features`."""

import json
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from vdj_manager import cli as cli_module
from vdj_manager.core.models import Infos, Scan, Song


@pytest.fixture
def library(tmp_path):
    """Two analyzable tracks, one excluded folder, one missing file."""
    for folder in ("Main", "NewMusic"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "a.mp3").write_bytes(b"x")
    songs = [
        Song(FilePath="D:/Main/a.mp3", infos=Infos(SongLength=200), scan=Scan(Bpm=0.5)),
        Song(FilePath="D:/NewMusic/a.mp3", infos=Infos(SongLength=200)),
        Song(FilePath="D:/Samples/kick.wav", infos=Infos(SongLength=200)),
        Song(FilePath="D:/Main/missing.mp3", infos=Infos(SongLength=200)),
    ]
    db = MagicMock()
    db.songs = {s.file_path: s for s in songs}
    db_file = tmp_path / "database.xml"
    db_file.write_text("<VirtualDJ_Database/>")
    mappings = {"D:/": f"{tmp_path}/"}
    with (
        patch.object(cli_module, "MYNVME_VDJ_DB", db_file),
        patch.object(cli_module, "get_database", return_value=db),
        patch("vdj_manager.analysis.track_filter.DEFAULT_PATH_MAPPINGS", mappings),
    ):
        yield tmp_path, db


def _fake_worker(local_path, vdj_bpm, cache_db_path, with_models, force):
    return {
        "file_path": local_path,
        "status": "ok",
        "entry": {"features": {"tempo_vdj": vdj_bpm}, "models": {} if with_models else None},
        "timing": {"decode": 0.1, "features": 0.2, "models": 0.3},
    }


class _InlinePool:
    """Synchronous stand-in for the worker pool (mocks stay visible)."""

    def __init__(self, *a, **kw):
        pass

    def submit(self, fn, *args):
        from concurrent.futures import Future

        fut: Future = Future()
        fut.set_result(fn(*args))
        return fut

    def shutdown(self, wait=True, cancel_futures=False):
        pass


@pytest.fixture
def inline_run():
    """Run analyze features in-process with a fake worker and no real waits."""
    with (
        patch("vdj_manager.analysis.feature_store.analyze_features_single", _fake_worker),
        patch("vdj_manager.analysis.batch_runner.new_pool", side_effect=lambda n: _InlinePool()),
        patch("vdj_manager.analysis.run_guards.thermal_pressure", return_value=None),
        patch(
            "vdj_manager.analysis.feature_store.find_uncached",
            side_effect=lambda cache, paths, with_models: list(paths),
        ),
    ):
        yield


def test_models_downloaded_once_before_workers(library, inline_run):
    calls = []

    class Suite:
        is_available = True

        def required_models(self):
            return ["effnet", "mood_happy"]

    with (
        patch("vdj_manager.analysis.model_suite.ModelSuite", Suite),
        patch(
            "vdj_manager.analysis.model_downloader.ensure_models",
            side_effect=lambda names: calls.append(names),
        ),
    ):
        result = CliRunner().invoke(cli_module.cli, ["analyze", "features", "--workers", "1"])
    assert result.exit_code == 0, result.output
    assert calls == [["effnet", "mood_happy"]]


def test_unavailable_models_not_requested_from_workers(library, inline_run, tmp_path):
    class Suite:
        is_available = False

    report = tmp_path / "r.json"
    with patch("vdj_manager.analysis.model_suite.ModelSuite", Suite):
        result = CliRunner().invoke(
            cli_module.cli, ["analyze", "features", "--workers", "1", "--report", str(report)]
        )
    assert result.exit_code == 0, result.output
    assert "signal features only" in result.output
    entries = [r["entry"] for r in json.loads(report.read_text())["results"]]
    assert all(e["models"] is None for e in entries)  # with_models=False passed down


def test_dry_run_reports_eligible_and_skips(library):
    result = CliRunner().invoke(cli_module.cli, ["analyze", "features", "--dry-run", "--no-models"])
    assert result.exit_code == 0, result.output
    assert "Eligible: 2 tracks" in result.output
    assert "file missing" in result.output
    assert "folder (excluded)" in result.output
    assert "Dry run" in result.output


def test_cached_tracks_filtered_before_workers(library, tmp_path):
    lib_dir, _ = library
    seen = []

    def worker(local_path, vdj_bpm, cache_db_path, with_models, force):
        seen.append(local_path)
        return _fake_worker(local_path, vdj_bpm, cache_db_path, with_models, force)

    with (
        patch("vdj_manager.analysis.feature_store.analyze_features_single", worker),
        patch("vdj_manager.analysis.batch_runner.new_pool", side_effect=lambda n: _InlinePool()),
        patch(
            "vdj_manager.analysis.feature_store.find_uncached",
            side_effect=lambda cache, paths, with_models: [p for p in paths if "NewMusic" in p],
        ),
    ):
        result = CliRunner().invoke(
            cli_module.cli, ["analyze", "features", "--no-models", "--workers", "1"]
        )
    assert result.exit_code == 0, result.output
    assert seen == [f"{lib_dir}/NewMusic/a.mp3"]
    assert "1 computed, 1 cached, 0 failed" in result.output


def test_run_writes_report_and_never_saves_db(library, inline_run, tmp_path):
    _, db = library
    report = tmp_path / "report.json"
    result = CliRunner().invoke(
        cli_module.cli,
        ["analyze", "features", "--no-models", "--workers", "1", "--report", str(report)],
    )
    assert result.exit_code == 0, result.output
    assert "2 computed, 0 cached, 0 failed" in result.output
    by_db = {r["db_path"]: r for r in json.loads(report.read_text())["results"]}
    assert set(by_db) == {"D:/Main/a.mp3", "D:/NewMusic/a.mp3"}
    # VirtualDJ's stored BPM (0.5 s/beat = 120 BPM) is passed to the worker.
    assert by_db["D:/Main/a.mp3"]["entry"]["features"]["tempo_vdj"] == pytest.approx(120.0)
    assert by_db["D:/Main/a.mp3"]["folder"] == "Main"
    db.save.assert_not_called()


def test_sample_limits_track_count(library, inline_run):
    result = CliRunner().invoke(
        cli_module.cli, ["analyze", "features", "--sample", "1", "--no-models", "--workers", "1"]
    )
    assert result.exit_code == 0, result.output
    assert "Analyzing 1 tracks" in result.output


def test_cooldown_pauses_between_tracks(library, inline_run):
    sleeps = []
    with patch("vdj_manager.analysis.run_guards.time.sleep", side_effect=sleeps.append):
        result = CliRunner().invoke(
            cli_module.cli,
            [
                "analyze",
                "features",
                "--no-models",
                "--workers",
                "1",
                "--cooldown-every",
                "1",
                "--cooldown-seconds",
                "7",
            ],
        )
    assert result.exit_code == 0, result.output
    assert 7 in sleeps
    assert "Cool-down pause #1" in result.output
