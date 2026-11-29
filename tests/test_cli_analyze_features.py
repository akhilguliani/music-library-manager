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


def _fake_worker(local_path, vdj_bpm, cache_db_path, with_models, force, config=None):
    return {
        "file_path": local_path,
        "status": "ok",
        "entry": {"features": {"tempo_vdj": vdj_bpm}, "models": {} if with_models else None},
        "timing": {"decode": 0.1, "features": 0.2, "models": 0.3},
    }


class _InlineExecutor:
    """Synchronous stand-in for ProcessPoolExecutor (mocks stay visible)."""

    def __init__(self, *a, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    crash_on: set[str] = set()

    def submit(self, fn, *args):
        from concurrent.futures import Future
        from concurrent.futures.process import BrokenProcessPool

        fut: Future = Future()
        if args[0] in self.crash_on:
            fut.set_exception(BrokenProcessPool("worker died"))
        else:
            fut.set_result(fn(*args))
        return fut

    def shutdown(self, wait=True, cancel_futures=False):
        pass


def test_models_downloaded_once_before_workers(library):
    calls = []

    class Suite:
        is_available = True

        def required_models(self):
            return ["effnet", "mood_happy"]

    with (
        patch("vdj_manager.analysis.feature_store.analyze_features_single", _fake_worker),
        patch("concurrent.futures.ProcessPoolExecutor", _InlineExecutor),
        patch("vdj_manager.analysis.model_suite.ModelSuite", Suite),
        patch(
            "vdj_manager.analysis.model_downloader.ensure_models",
            side_effect=lambda names: calls.append(names),
        ),
    ):
        result = CliRunner().invoke(cli_module.cli, ["analyze", "features", "--workers", "1"])
    assert result.exit_code == 0, result.output
    assert calls == [["effnet", "mood_happy"]]


def test_dry_run_reports_eligible_and_skips(library):
    result = CliRunner().invoke(cli_module.cli, ["analyze", "features", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "Eligible: 2 tracks" in result.output
    assert "file missing" in result.output
    assert "folder (excluded)" in result.output
    assert "Dry run" in result.output


def test_run_writes_report_and_never_saves_db(library, tmp_path):
    _, db = library
    report = tmp_path / "report.json"
    with (
        patch("vdj_manager.analysis.feature_store.analyze_features_single", _fake_worker),
        patch("concurrent.futures.ProcessPoolExecutor", _InlineExecutor),
    ):
        result = CliRunner().invoke(
            cli_module.cli,
            ["analyze", "features", "--no-models", "--workers", "1", "--report", str(report)],
        )
    assert result.exit_code == 0, result.output
    assert "2 computed, 0 cached, 0 failed" in result.output
    data = json.loads(report.read_text())
    by_db = {r["db_path"]: r for r in data["results"]}
    assert set(by_db) == {"D:/Main/a.mp3", "D:/NewMusic/a.mp3"}
    # VirtualDJ's stored BPM (0.5 s/beat = 120 BPM) is passed to the worker.
    assert by_db["D:/Main/a.mp3"]["entry"]["features"]["tempo_vdj"] == pytest.approx(120.0)
    assert by_db["D:/Main/a.mp3"]["folder"] == "Main"
    db.save.assert_not_called()


def test_sample_limits_track_count(library):
    with (
        patch("vdj_manager.analysis.feature_store.analyze_features_single", _fake_worker),
        patch("concurrent.futures.ProcessPoolExecutor", _InlineExecutor),
    ):
        result = CliRunner().invoke(
            cli_module.cli,
            ["analyze", "features", "--sample", "1", "--no-models", "--workers", "1"],
        )
    assert result.exit_code == 0, result.output
    assert "Analyzing 1 tracks" in result.output


def test_worker_crash_isolates_culprit_and_continues(library, tmp_path):
    lib_dir, _ = library
    culprit = f"{lib_dir}/Main/a.mp3"
    report = tmp_path / "report.json"
    isolated = []

    def fake_isolated(fn, args):
        isolated.append(args[0])
        if args[0] == culprit:
            return {"file_path": args[0], "status": "error", "timing": {}, "error": "crashed"}
        return fn(*args)

    class Crashy(_InlineExecutor):
        crash_on = {culprit}

    with (
        patch("vdj_manager.analysis.feature_store.analyze_features_single", _fake_worker),
        patch("concurrent.futures.ProcessPoolExecutor", Crashy),
        patch.object(cli_module, "_run_isolated", side_effect=fake_isolated),
    ):
        result = CliRunner().invoke(
            cli_module.cli,
            ["analyze", "features", "--no-models", "--workers", "1", "--report", str(report)],
        )
    assert result.exit_code == 0, result.output
    assert culprit in isolated
    statuses = {r["db_path"]: r["status"] for r in json.loads(report.read_text())["results"]}
    assert statuses == {"D:/Main/a.mp3": "error", "D:/NewMusic/a.mp3": "ok"}
    assert "1 computed, 0 cached, 1 failed" in result.output


def test_run_isolated_reports_crash():
    from concurrent.futures.process import BrokenProcessPool

    class Dies:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def submit(self, fn, *args):
            raise BrokenProcessPool("boom")

    with patch("concurrent.futures.ProcessPoolExecutor", Dies):
        res = cli_module._run_isolated(lambda *a: None, ("/x.mp3", None))
    assert res["status"] == "error"
    assert res["file_path"] == "/x.mp3"
