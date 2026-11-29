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
* optional cool-down pauses and a macOS thermal-pressure guard.

The job must be a picklable top-level callable returning a dict with at
least ``"file_path"`` and ``"status"`` (``"ok"``/``"cached"``/``"error"``).
"""

from __future__ import annotations

import multiprocessing
import os
import sys
from collections import deque
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from typing import Any

from .run_guards import CooldownScheduler, wait_for_thermals, wait_for_volume

Item = tuple[str, tuple]  # (local path, job args)

RECYCLE_AFTER_TASKS = 500
THERMAL_CHECK_EVERY = 25


@dataclass
class RunGuards:
    """Optional protections for long runs."""

    volume: str | None = None
    cooldown: CooldownScheduler | None = None
    thermal: bool = False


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


def run_isolated(job: Callable[..., dict], items: list[Item]) -> list[dict]:
    """Run items one at a time in a single-worker pool, surviving crashes."""
    results: list[dict] = []
    pool = new_pool(1)
    try:
        for path, args in items:
            try:
                results.append(pool.submit(job, *args).result())
            except BrokenProcessPool:
                results.append(crash_result(path))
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
) -> None:
    """Run ``job(*args)`` for every item, reporting each result via ``on_result``."""
    guards = guards or RunGuards()
    queue: deque[Item] = deque(items)
    args_by_path = dict(items)
    retried: set[str] = set()
    window = max(1, workers) * 2
    submitted = 0
    outages = 0  # incremented whenever the volume is found missing

    def volume_missing() -> bool:
        return guards.volume is not None and not os.path.ismount(guards.volume)

    def guard_before_submit() -> None:
        nonlocal outages
        if wait_for_volume(guards.volume, log):
            outages += 1
        if guards.thermal and submitted % THERMAL_CHECK_EVERY == 0:
            wait_for_thermals(log)

    pool = new_pool(max(1, workers))
    in_flight: dict[Future, tuple[str, int]] = {}  # future -> (path, outages at submit)
    try:
        while queue or in_flight:
            while queue and len(in_flight) < window:
                guard_before_submit()
                path, args = queue.popleft()
                in_flight[pool.submit(job, *args)] = (path, outages)
                submitted += 1
            done, _ = wait(in_flight, return_when=FIRST_COMPLETED)
            broken = False
            for future in done:
                path, epoch = in_flight.pop(future)
                try:
                    res = future.result()
                except BrokenProcessPool:
                    in_flight[future] = (path, epoch)  # handled with the rest below
                    broken = True
                    continue
                if res.get("status") == "error" and volume_missing():
                    outages += 1
                # An error on a track that was running while the volume
                # dropped out is retried once, after the volume is back.
                if res.get("status") == "error" and epoch != outages and path not in retried:
                    retried.add(path)
                    queue.appendleft((path, args_by_path[path]))
                    continue
                on_result(res)
                if guards.cooldown:
                    guards.cooldown.tick(1)
            if broken:
                pool.shutdown(wait=False, cancel_futures=True)
                pool = new_pool(max(1, workers))
                _recover({f: p for f, (p, _) in in_flight.items()}, job, args_by_path, on_result)
                in_flight.clear()
    finally:
        pool.shutdown()


def _recover(
    in_flight: dict[Future, str],
    job: Callable[..., dict],
    args_by_path: dict[str, tuple],
    on_result: Callable[[dict], None],
) -> None:
    """After a pool crash: keep finished results, re-run the rest one by one."""
    unfinished: list[Item] = []
    for future, path in in_flight.items():
        if future.done() and not future.cancelled() and future.exception() is None:
            on_result(future.result())
        else:
            unfinished.append((path, args_by_path[path]))
    in_flight.clear()
    for res in run_isolated(job, unfinished):
        on_result(res)
