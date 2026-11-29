"""Tests for analysis/batch_runner.py using in-process fake pools."""

from concurrent.futures import Future
from concurrent.futures.process import BrokenProcessPool
from unittest.mock import patch

from vdj_manager.analysis import batch_runner
from vdj_manager.analysis.batch_runner import RunGuards, run_isolated, run_tracks
from vdj_manager.analysis.run_guards import CooldownScheduler


class InlinePool:
    """Synchronous pool; paths in ``crash_on`` raise BrokenProcessPool."""

    crash_on: set = set()

    def __init__(self, *a, **kw):
        self.submitted = []

    def submit(self, fn, *args):
        fut: Future = Future()
        self.submitted.append(args[0])
        if args[0] in self.crash_on:
            fut.set_exception(BrokenProcessPool("worker died"))
        else:
            fut.set_result(fn(*args))
        return fut

    def shutdown(self, wait=True, cancel_futures=False):
        pass


def ok_job(path):
    return {"file_path": path, "status": "ok"}


def _run(items, pool_cls=InlinePool, **kw):
    results, logs = [], []
    with patch.object(batch_runner, "new_pool", side_effect=lambda n: pool_cls()):
        run_tracks(
            ok_job if "job" not in kw else kw.pop("job"),
            items,
            workers=2,
            on_result=results.append,
            log=logs.append,
            **kw,
        )
    return results, logs


def test_runs_every_item():
    results, _ = _run([(p, (p,)) for p in ("a", "b", "c")])
    assert sorted(r["file_path"] for r in results) == ["a", "b", "c"]


def test_crash_isolates_culprit_only():
    class Crashy(InlinePool):
        crash_on = {"b"}

    with patch.object(
        batch_runner,
        "run_isolated",
        side_effect=lambda job, items: [
            batch_runner.crash_result(p) if p == "b" else job(*a) for p, a in items
        ],
    ) as isolated:
        results, _ = _run([(p, (p,)) for p in ("a", "b", "c", "d")], pool_cls=Crashy)
    status = {r["file_path"]: r["status"] for r in results}
    assert status == {"a": "ok", "b": "error", "c": "ok", "d": "ok"}
    assert isolated.called


def test_run_isolated_survives_repeated_crashes():
    class Crashy(InlinePool):
        crash_on = {"x", "y"}

    with patch.object(batch_runner, "new_pool", side_effect=lambda n: Crashy()):
        results = run_isolated(ok_job, [("x", ("x",)), ("ok", ("ok",)), ("y", ("y",))])
    assert [r["status"] for r in results] == ["error", "ok", "error"]


def test_dropout_requeues_until_volume_returns():
    drive = {"gone": False, "dropped": False}

    def flaky(path):
        if not drive["dropped"]:
            drive.update(gone=True, dropped=True)
        return {"file_path": path, "status": "error" if drive["gone"] else "ok"}

    with (
        patch("os.path.ismount", side_effect=lambda r: not drive["gone"]),
        patch("os.path.exists", side_effect=lambda p: not drive["gone"]),
        patch(
            "vdj_manager.analysis.run_guards.time.sleep",
            side_effect=lambda s: drive.update(gone=False),
        ),
    ):
        results, logs = _run(
            [("a", ("a",)), ("b", ("b",))], job=flaky, guards=RunGuards(volume="/Volumes/Fake")
        )
    assert [r["status"] for r in results] == ["ok", "ok"]
    assert any("not mounted" in m for m in logs)


def test_error_with_volume_present_is_recorded():
    def bad(path):
        return {"file_path": path, "status": "error", "error": "corrupt"}

    with patch("os.path.ismount", return_value=True):
        results, _ = _run([("a", ("a",))], job=bad, guards=RunGuards(volume="/Volumes/X"))
    assert results[0]["status"] == "error"


def test_cooldown_ticks_per_result():
    sleeps = []
    sched = CooldownScheduler(2, 9, lambda m: None, sleep=sleeps.append)
    _run([(p, (p,)) for p in "abcd"], guards=RunGuards(cooldown=sched))
    assert sleeps == [9, 9]


def test_thermal_guard_checked():
    with patch.object(batch_runner, "wait_for_thermals") as thermals:
        _run([("a", ("a",))], guards=RunGuards(thermal=True))
    thermals.assert_called()
