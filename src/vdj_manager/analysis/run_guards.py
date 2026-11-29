"""Guards for long analysis runs: cool-down pauses, thermal pressure, drive.

Long full-library runs keep the CPU and an external drive busy for hours.
These helpers let a run:

* pause on a schedule so the machine and drive enclosure can cool
  (:class:`CooldownScheduler`);
* wait while macOS reports thermal pressure (:func:`thermal_pressure`,
  parsed from ``pmset -g therm``, which needs no admin rights);
* wait while the external volume holding the music is unmounted instead
  of failing every track (:func:`volume_root`, :func:`wait_for_volume`).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from collections.abc import Callable

_PMSET_LEVEL_RE = re.compile(r"(thermal|performance) warning level.*?(\d+)", re.IGNORECASE)
_SPEED_LIMIT_RE = re.compile(r"CPU_Speed_Limit\s*=\s*(\d+)")


def thermal_pressure(pmset_output: str | None = None) -> str | None:
    """Return a description of current thermal pressure, or None if normal.

    Reads ``pmset -g therm`` (macOS). Returns None on other platforms or if
    the command is unavailable.
    """
    if pmset_output is None:
        if sys.platform != "darwin":
            return None
        try:
            pmset_output = subprocess.run(
                ["pmset", "-g", "therm"], capture_output=True, text=True, timeout=10
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return None
    reasons = []
    for kind, level in _PMSET_LEVEL_RE.findall(pmset_output):
        if int(level) > 0:
            reasons.append(f"{kind.lower()} warning level {level}")
    speed = _SPEED_LIMIT_RE.search(pmset_output)
    if speed and int(speed.group(1)) < 100:
        reasons.append(f"CPU speed limited to {speed.group(1)}%")
    return "; ".join(reasons) or None


def volume_root(path: str) -> str | None:
    """Return ``/Volumes/<name>`` for paths on an external macOS volume."""
    parts = path.split("/")
    if len(parts) > 2 and parts[1] == "Volumes" and parts[2]:
        return f"/Volumes/{parts[2]}"
    return None


def wait_for_volume(
    root: str | None,
    log: Callable[[str], None],
    poll_seconds: float = 30.0,
    is_mounted: Callable[[str], bool] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> float:
    """Block until ``root`` is mounted. Returns seconds spent waiting."""
    is_mounted = is_mounted or os.path.ismount
    sleep = sleep or time.sleep
    if root is None or is_mounted(root):
        return 0.0
    log(f"{root} is not mounted; waiting for it to come back...")
    waited = 0.0
    while not is_mounted(root):
        sleep(poll_seconds)
        waited += poll_seconds
    log(f"{root} is back after {waited:.0f}s; resuming")
    return waited


def wait_for_thermals(
    log: Callable[[str], None],
    poll_seconds: float = 60.0,
    max_wait_seconds: float = 900.0,
    check: Callable[[], str | None] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> float:
    """Pause while thermal pressure is reported (up to ``max_wait_seconds``)."""
    check = check or thermal_pressure
    sleep = sleep or time.sleep
    reason = check()
    if not reason:
        return 0.0
    log(f"Thermal pressure ({reason}); pausing...")
    waited = 0.0
    while reason and waited < max_wait_seconds:
        sleep(poll_seconds)
        waited += poll_seconds
        reason = check()
    log("Thermals normal; resuming" if not reason else "Still hot after max wait; resuming")
    return waited


class CooldownScheduler:
    """Pause for ``seconds`` after every ``every`` processed tracks."""

    def __init__(
        self,
        every: int,
        seconds: float,
        log: Callable[[str], None],
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.every = max(0, every)
        self.seconds = max(0.0, seconds)
        self.log = log
        self.sleep = sleep or time.sleep
        self._since_pause = 0
        self.pauses = 0

    def tick(self, processed: int) -> bool:
        """Record ``processed`` tracks; pause if the threshold is reached."""
        if not self.every or not self.seconds:
            return False
        self._since_pause += processed
        if self._since_pause < self.every:
            return False
        self._since_pause = 0
        self.pauses += 1
        self.log(f"Cool-down pause #{self.pauses}: {self.seconds:.0f}s")
        self.sleep(self.seconds)
        return True
