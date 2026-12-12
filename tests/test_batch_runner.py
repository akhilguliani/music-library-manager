"""Tests for analysis/batch_runner.py using in-process fake pools."""

from concurrent.futures import Future
from concurrent.futures.process import BrokenProcessPool
from unittest.mock import patch

from vdj_manager.analysis import batch_runner
from vdj_manager.analysis.batch_runner import RunControl, RunGuards, run_isolated, run_tracks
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
        side_effect=lambda job, items, *rest: [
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


# --- pause / cancel (RunControl) and custom error words ----------------------


def test_cancel_stops_submitting_and_does_not_wait_for_the_pool():
    pools, results = [], []

    class Recording(InlinePool):
        def __init__(self):
            super().__init__()
            pools.append(self)

        def shutdown(self, wait=True, cancel_futures=False):
            self.shutdown_args = (wait, cancel_futures)

    control = RunControl(cancelled=lambda: bool(results))
    with patch.object(batch_runner, "new_pool", side_effect=lambda n: Recording()):
        run_tracks(
            ok_job,
            [(str(i), (str(i),)) for i in range(20)],
            workers=2,
            on_result=results.append,
            log=lambda m: None,
            control=control,
        )
    assert len(results) == 4  # the first window only
    assert pools[0].shutdown_args == (False, True)


def test_paused_run_reports_running_tracks_but_submits_nothing_new():
    """Pause must not hold back results of tracks already running, and must
    block (not spin) once nothing is running."""
    state = {"paused": False, "blocked": 0}
    results = []

    def on_result(res):
        results.append(res)
        state["paused"] = len(results) == 4  # pause after the first window

    def wait_if_paused():
        state["blocked"] += 1
        assert len(results) == 4  # the window was delivered before blocking
        state["paused"] = False

    control = RunControl(paused=lambda: state["paused"], wait_if_paused=wait_if_paused)
    with patch.object(batch_runner, "new_pool", side_effect=lambda n: InlinePool()):
        run_tracks(
            ok_job,
            [(str(i), (str(i),)) for i in range(8)],
            workers=2,
            on_result=on_result,
            log=lambda m: None,
            control=control,
        )
    assert len(results) == 8 and state["blocked"] == 1


def test_recovery_after_a_crash_stops_on_cancel():
    with patch.object(batch_runner, "new_pool", side_effect=lambda n: InlinePool()):
        results = run_isolated(ok_job, [(p, (p,)) for p in "abc"], cancelled=lambda: True)
    assert results == []


def test_crashed_hook_builds_the_result():
    class Crashy(InlinePool):
        crash_on = {"b"}

    with patch.object(batch_runner, "new_pool", side_effect=lambda n: Crashy()):
        results = run_isolated(
            ok_job, [("b", ("b",))], crashed=lambda p: {"file_path": p, "status": "boom"}
        )
    assert results == [{"file_path": "b", "status": "boom"}]


def test_custom_error_words_are_retried_after_a_dropout():
    drive = {"gone": False, "dropped": False}

    def flaky(path):
        if not drive["dropped"]:
            drive.update(gone=True, dropped=True)
        return {"file_path": path, "status": "failed" if drive["gone"] else "ok"}

    with (
        patch("os.path.ismount", side_effect=lambda r: not drive["gone"]),
        patch(
            "vdj_manager.analysis.run_guards.time.sleep",
            side_effect=lambda s: drive.update(gone=False),
        ),
    ):
        results, _ = _run(
            [("a", ("a",))],
            job=flaky,
            guards=RunGuards(volume="/Volumes/Fake"),
            is_error=lambda r: r["status"] == "failed",
        )
    assert [r["status"] for r in results] == ["ok"]


def test_volume_wait_ends_on_cancel():
    from vdj_manager.analysis.run_guards import wait_for_volume

    sleeps = []
    waited = wait_for_volume(
        "/Volumes/Gone",
        lambda m: None,
        is_mounted=lambda r: False,
        sleep=sleeps.append,
        cancelled=lambda: len(sleeps) >= 2,
    )
    assert waited == 60.0
