"""Tests for analysis/run_guards.py (cool-downs, thermals, drive waits)."""

from vdj_manager.analysis.run_guards import (
    CooldownScheduler,
    thermal_pressure,
    wait_for_thermals,
    wait_for_volume,
)
from vdj_manager.files.validator import volume_root

NORMAL = """Note: No thermal warning level has been recorded
Note: No performance warning level has been recorded
Note: No CPU power status has been recorded
"""
HOT = """Thermal warning level set to 2.
CPU Power notify
\tCPU_Scheduler_Limit \t= 100
\tCPU_Available_CPUs \t= 10
\tCPU_Speed_Limit \t= 70
"""


class TestThermalPressure:
    def test_normal(self):
        assert thermal_pressure(NORMAL) is None

    def test_hot(self):
        reason = thermal_pressure(HOT)
        assert "thermal warning level 2" in reason
        assert "CPU speed limited to 70%" in reason

    def test_full_speed_is_normal(self):
        assert thermal_pressure("CPU_Speed_Limit = 100") is None


class TestVolumeRoot:
    def test_external(self):
        assert volume_root("/Volumes/MyNVMe/Main/a.mp3") == "/Volumes/MyNVMe"

    def test_internal(self):
        assert volume_root("/Users/me/Music/a.mp3") is None


class TestWaitForVolume:
    def test_mounted_returns_immediately(self):
        sleeps = []
        assert (
            wait_for_volume("/Volumes/X", print, is_mounted=lambda r: True, sleep=sleeps.append)
            == 0
        )
        assert sleeps == []

    def test_waits_until_back(self):
        states = iter([False, False, False, True])
        logs, sleeps = [], []
        waited = wait_for_volume(
            "/Volumes/X", logs.append, 30, is_mounted=lambda r: next(states), sleep=sleeps.append
        )
        assert waited == 60 and sleeps == [30, 30]
        assert "not mounted" in logs[0] and "back" in logs[-1]

    def test_no_volume(self):
        assert wait_for_volume(None, print) == 0


class TestWaitForThermals:
    def test_pauses_until_cool(self):
        readings = iter(["hot", "hot", None])
        sleeps = []
        waited = wait_for_thermals(print, 60, check=lambda: next(readings), sleep=sleeps.append)
        assert waited == 120 and sleeps == [60, 60]

    def test_gives_up_after_max_wait(self):
        logs = []
        waited = wait_for_thermals(logs.append, 60, 120, check=lambda: "hot", sleep=lambda s: None)
        assert waited == 120
        assert "Still hot" in logs[-1]

    def test_normal_no_pause(self):
        assert wait_for_thermals(print, check=lambda: None) == 0


class TestCooldownScheduler:
    def test_pauses_every_n(self):
        sleeps = []
        sched = CooldownScheduler(50, 180, print, sleep=sleeps.append)
        results = [sched.tick(25) for _ in range(5)]
        assert results == [False, True, False, True, False]
        assert sleeps == [180, 180] and sched.pauses == 2

    def test_disabled(self):
        sleeps = []
        sched = CooldownScheduler(0, 180, print, sleep=sleeps.append)
        assert not any(sched.tick(1000) for _ in range(3))
        assert sleeps == []
