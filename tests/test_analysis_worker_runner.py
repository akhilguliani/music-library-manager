"""GUI analysis workers run through analysis.batch_runner.run_tracks:
crash isolation, drive-dropout wait, cancel, worker caps."""

from concurrent.futures import ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QApplication

from tests.test_batch_runner import InlinePool
from vdj_manager.analysis import batch_runner
from vdj_manager.core.models import Song, Tags
from vdj_manager.files.validator import music_volume
from vdj_manager.ui.workers import analysis_workers
from vdj_manager.ui.workers.analysis_workers import (
    EnergyWorker,
    MoodWorker,
)


@pytest.fixture(scope="module")
def qapp():
    yield QApplication.instance() or QApplication([])


def _songs(*paths):
    return [Song(file_path=p, tags=Tags()) for p in paths]


def _energy_ok(path, cache=None):
    return {"file_path": path, "format": ".mp3", "energy": 5, "status": "ok"}


def test_crashing_track_fails_alone(qapp):
    """A decoder crash (BrokenProcessPool) used to surface as an error on
    every track still in the pool; now only the culprit fails."""

    class Crashy(InlinePool):
        crash_on = {"/m/b.mp3"}

    def isolated(job, items, crashed, cancelled):
        out = []
        for path, args in items:
            try:
                out.append(Crashy().submit(job, *args).result())
            except BrokenProcessPool:
                out.append(crashed(path))
        return out

    with (
        patch.object(batch_runner, "new_pool", side_effect=lambda n: Crashy()),
        patch.object(batch_runner, "run_isolated", side_effect=isolated),
        patch.object(analysis_workers, "_analyze_energy_single", _energy_ok),
    ):
        summary = EnergyWorker(_songs("/m/a.mp3", "/m/b.mp3", "/m/c.mp3"), max_workers=2).do_work()

    by_path = {r["file_path"]: r for r in summary["results"]}
    assert summary["analyzed"] == 2 and summary["failed"] == 1
    crashed = by_path["/m/b.mp3"]
    assert crashed["status"].startswith("error: worker process crashed")
    assert crashed["energy"] is None and crashed["format"] == ".mp3"
    assert "tag_updates" not in crashed


def test_cancel_returns_the_results_so_far(qapp):
    worker = EnergyWorker(_songs(*[f"/m/{i}.mp3" for i in range(40)]), max_workers=2)
    worker.result_ready.connect(lambda r: worker.cancel())
    with (
        patch.object(batch_runner, "new_pool", side_effect=lambda n: InlinePool()),
        patch.object(analysis_workers, "_analyze_energy_single", _energy_ok),
    ):
        summary = worker.do_work()
    assert 0 < len(summary["results"]) < 40
    assert summary["analyzed"] == len(summary["results"])


def test_unmounted_drive_pauses_the_run_and_says_so(qapp):
    mounted = {"now": False}
    worker = EnergyWorker(_songs("/Volumes/Fake/a.mp3", "/Volumes/Fake/b.mp3"), max_workers=1)
    notices = []
    worker.notice.connect(notices.append)
    with (
        patch.object(batch_runner, "new_pool", side_effect=ThreadPoolExecutor),
        patch.object(analysis_workers, "_analyze_energy_single", _energy_ok),
        patch("os.path.ismount", side_effect=lambda root: mounted["now"]),
        patch.object(worker, "_sleep", side_effect=lambda s: mounted.update(now=True)),
    ):
        summary = worker.do_work()
    assert summary["analyzed"] == 2
    assert any("/Volumes/Fake is not mounted" in n for n in notices)


def test_cancel_wakes_a_guard_sleep(qapp):
    worker = EnergyWorker([], max_workers=1)
    worker.cancel()
    worker._sleep(60)  # returns at once; a hang here fails the suite's timeout


def test_tensorflow_mood_is_capped_like_the_cli(qapp):
    cap = batch_runner.tensorflow_workers()
    assert MoodWorker([], max_workers=16, model_name="mtg-jamendo")._worker_count() == cap
    assert MoodWorker([], max_workers=16, model_name="heuristic")._worker_count() == 16
    assert MoodWorker([], max_workers=16, enable_online=True)._worker_count() == 1


def test_music_volume_is_the_most_common_root():
    paths = ["/Volumes/A/x.mp3", "/Volumes/B/y.mp3", "/Volumes/B/z.mp3", "/Users/me/q.mp3"]
    assert music_volume(paths) == "/Volumes/B"
    assert music_volume(["/Users/me/q.mp3", "D:/Music/x.mp3"]) is None


def test_track_hit_by_a_dropout_is_run_again(qapp):
    """Mood never reports an error (it answers 'unknown'); a track that was
    running while the drive dropped out must still be retried."""
    drive = {"gone": False, "calls": 0}

    def mood(path, cache, artist, title, **kw):
        drive["calls"] += 1
        if drive["calls"] == 1:
            drive["gone"] = True
            return {
                "file_path": path,
                "format": ".mp3",
                "mood": "unknown",
                "mood_tags": ["unknown"],
                "status": "ok (unknown)",
            }
        return {
            "file_path": path,
            "format": ".mp3",
            "mood": "happy",
            "mood_tags": ["happy"],
            "status": "ok (local:heuristic)",
        }

    worker = MoodWorker(_songs("/Volumes/Fake/a.mp3"), max_workers=1, enable_online=True)
    with (
        patch.object(batch_runner, "new_pool", side_effect=lambda n: InlinePool()),
        patch.object(analysis_workers, "_analyze_mood_single", mood),
        patch("os.path.ismount", side_effect=lambda root: not drive["gone"]),
        patch.object(worker, "_sleep", side_effect=lambda s: drive.update(gone=False)),
    ):
        summary = worker.do_work()
    assert drive["calls"] == 2
    assert [r["mood"] for r in summary["results"]] == ["happy"]


def test_database_path_is_resolved_for_the_job_and_restored_in_results(qapp):
    """The job reads the local file; results name the database path, so the
    panel finds the song (D:/ tracks used to fail: the file was never found)."""
    seen = []

    def energy(path, cache=None):
        seen.append(path)
        return {"file_path": path, "format": ".mp3", "energy": 6, "status": "ok"}

    local = {"D:/Music/a.mp3": "/Volumes/Fake/Music/a.mp3"}
    with (
        patch.object(batch_runner, "new_pool", side_effect=lambda n: InlinePool()),
        patch.object(analysis_workers, "_analyze_energy_single", energy),
        patch.object(analysis_workers, "media_path", side_effect=lambda p: local.get(p, p)),
        patch("os.path.ismount", return_value=True),
    ):
        summary = EnergyWorker(
            _songs("D:/Music/a.mp3", "/Volumes/Fake/Music/a.mp3", "/m/b.mp3"), max_workers=1
        ).do_work()

    assert seen == ["/Volumes/Fake/Music/a.mp3", "/m/b.mp3"]  # one file, analysed once
    assert sorted(r["file_path"] for r in summary["results"]) == [
        "/Volumes/Fake/Music/a.mp3",
        "/m/b.mp3",
        "D:/Music/a.mp3",
    ]
    assert summary["analyzed"] == 3
