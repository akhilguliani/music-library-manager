"""Run a per-track job over many files in worker processes, robustly.

Shared by analysis commands so every long run gets the same behaviour:

* a sliding window of in-flight tracks (no batch barrier leaving workers
  idle), with spawned workers recycled periodically (Python 3.11+) to bound
  native memory growth;
* a worker crash (``BrokenProcessPool``, e.g. a decoder segfault on a bad
  file) re-runs the unfinished tracks one at a time in a fresh single-worker
  pool, so only the real culprit is reported as failed;
* tracks that fail because the music volume dropped out are retried once it
  is mounted again, instead of being recorded as failures;
* optional cool-down pauses and a macOS thermal-pressure guard;
* optional pause and cancel (:class:`RunControl`, used by the GUI workers).

The job must be a picklable top-level callable returning a dict with at
least ``"file_path"`` and ``"status"`` (``"ok"``/``"cached"``/``"error"``;
callers with other status words pass ``is_error``).
"""

from __future__ import annotations

import multiprocessing
import os
import sys
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from typing import Any

from .run_guards import CooldownScheduler, wait_for_thermals, wait_for_volume

Item = tuple[str, tuple]  # (local path, job args)

RECYCLE_AFTER_TASKS = 500
THERMAL_CHECK_SECONDS = 30.0
POLL_SECONDS = 1.0


@dataclass
class RunGuards:
    """Optional protections for long runs."""

    volume: str | None = None
    cooldown: CooldownScheduler | None = None
    thermal: bool = False


@dataclass
class RunControl:
    """How a caller pauses or stops a run.

    While ``paused()`` no new track is submitted, but tracks already running
    are still reported; ``wait_if_paused`` blocks once nothing is running.
    ``cancelled`` ends the run. ``sleep`` (default ``time.sleep``) is used for
    guard waits and should return early on cancel.
    """

    paused: Callable[[], bool] = lambda: False
    wait_if_paused: Callable[[], Any] = lambda: None
    cancelled: Callable[[], bool] = lambda: False
    sleep: Callable[[float], None] | None = None


def cpu_workers() -> int:
    """Default worker processes for CPU-bound jobs: every core but one."""
    return max(1, (os.cpu_count() or 2) - 1)


def tensorflow_workers() -> int:
    """Worker processes for TensorFlow jobs: inference already spreads over
    every core, so beyond ~4 workers throughput stays flat while memory
    grows (~1-1.7 GB each)."""
    return min(4, max(1, (os.cpu_count() or 4) - 2))


def _status_error(result: dict) -> bool:
    return result.get("status") == "error"


def new_pool(max_workers: int) -> ProcessPoolExecutor:
    """Spawn-context pool; workers recycled after many tasks on 3.11+."""
    kwargs: dict[str, Any] = {"mp_context": multiprocessing.get_context("spawn")}
    if sys.version_info >= (3, 11):
        kwargs["max_tasks_per_child"] = RECYCLE_AFTER_TASKS
    return ProcessPoolExecutor(max_workers=max_workers, **kwargs)


def crash_result(path: str) -> dict[str, Any]:
    return {
        "file_path": path,
        "status": "error",
        "timing": {},
        "error": "worker process crashed while processing this file",
    }


def run_isolated(
    job: Callable[..., dict],
    items: list[Item],
    crashed: Callable[[str], dict] = crash_result,
    cancelled: Callable[[], bool] = lambda: False,
) -> list[dict]:
    """Run items one at a time in a single-worker pool, surviving crashes."""
    results: list[dict] = []
    pool = new_pool(1)
    try:
        for path, args in items:
            if cancelled():
                break
            try:
                results.append(pool.submit(job, *args).result())
            except BrokenProcessPool:
                results.append(crashed(path))
                pool.shutdown(wait=False, cancel_futures=True)
                pool = new_pool(1)
    finally:
        pool.shutdown()
    return results


def run_tracks(
    job: Callable[..., dict],
    items: list[Item],
    *,
    workers: int,
    on_result: Callable[[dict], None],
    log: Callable[[str], None],
    guards: RunGuards | None = None,
    control: RunControl | None = None,
    is_error: Callable[[dict], bool] = _status_error,
    crashed: Callable[[str], dict] = crash_result,
) -> None:
    """Run ``job(*args)`` for every item, reporting each result via ``on_result``.

    ``is_error`` says which results are retried after a drive dropout;
    ``crashed(path)`` builds the result of a track whose worker process died.
    Returns early, without waiting for tracks still in flight, once
    ``control.cancelled()`` is true.
    """
    guards = guards or RunGuards()
    control = control or RunControl()
    queue: deque[Item] = deque(items)
    args_by_path = dict(items)
    retried: set[str] = set()
    window = max(1, workers) * 2
    outages = 0  # incremented whenever the volume is found missing
    next_thermal_check = 0.0

    def volume_missing() -> bool:
        return guards.volume is not None and not os.path.ismount(guards.volume)

    def guard_before_submit() -> None:
        nonlocal outages, next_thermal_check
        if wait_for_volume(guards.volume, log, sleep=control.sleep, cancelled=control.cancelled):
            outages += 1
        if guards.thermal and time.monotonic() >= next_thermal_check:
            wait_for_thermals(log, sleep=control.sleep, cancelled=control.cancelled)
            next_thermal_check = time.monotonic() + THERMAL_CHECK_SECONDS

    pool = new_pool(max(1, workers))
    in_flight: dict[Future, tuple[str, int]] = {}  # future -> (path, outages at submit)
    try:
        while (queue or in_flight) and not control.cancelled():
            if control.paused() and not in_flight:
                control.wait_if_paused()
                continue
            while queue and len(in_flight) < window and not control.paused():
                guard_before_submit()
                if control.cancelled():
                    break
                path, args = queue.popleft()
                in_flight[pool.submit(job, *args)] = (path, outages)
            if control.cancelled():
                break
            # The timeout bounds how long a pause or cancel goes unnoticed.
            done, _ = wait(in_flight, timeout=POLL_SECONDS, return_when=FIRST_COMPLETED)
            broken = False
            for future in done:
                path, epoch = in_flight.pop(future)
                try:
                    res = future.result()
                except BrokenProcessPool:
                    in_flight[future] = (path, epoch)  # handled with the rest below
                    broken = True
                    continue
                failed = is_error(res)
                if failed and volume_missing():
                    outages += 1
                # An error on a track that was running while the volume
                # dropped out is retried once, after the volume is back.
                if failed and epoch != outages and path not in retried:
                    retried.add(path)
                    queue.appendleft((path, args_by_path[path]))
                    continue
                on_result(res)
                if guards.cooldown:
                    guards.cooldown.tick(1)
            if broken:
                pool.shutdown(wait=False, cancel_futures=True)
                pool = new_pool(max(1, workers))
                unfinished: list[Item] = []
                for future, (path, _) in in_flight.items():
                    if future.done() and not future.cancelled() and future.exception() is None:
                        on_result(future.result())
                    else:
                        unfinished.append((path, args_by_path[path]))
                in_flight.clear()
                # Re-run the rest one by one so only the culprit fails.
                for res in run_isolated(job, unfinished, crashed, control.cancelled):
                    on_result(res)
    finally:
        stop = control.cancelled()
        pool.shutdown(wait=not stop, cancel_futures=stop)
