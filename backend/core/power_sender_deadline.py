"""Absolute power-send budget, captured in the parent and shared across spawn."""
from dataclasses import dataclass
import sys
import time


def _suspend_time():
    if hasattr(time, 'CLOCK_BOOTTIME'):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    if sys.platform == 'darwin':
        # Darwin clock_gettime(3): CLOCK_MONOTONIC counts sleep, unlike
        # Python's time.monotonic() which uses mach_absolute_time().
        return time.clock_gettime(time.CLOCK_MONOTONIC)
    return None


@dataclass(frozen=True)
class SenderDeadline:
    monotonic_end: float
    wall_end: float
    boot_end: float | None

    @classmethod
    def capture(cls, deadline):
        # Sample the suspend-aware clocks first. A pause while sampling may
        # shorten the budget but must never extend it.
        wall = time.time()
        boot = _suspend_time()
        remaining = deadline - time.monotonic()
        return cls(deadline, wall + remaining, None if boot is None else boot + remaining)

    def remaining(self):
        remaining = self.monotonic_end - time.monotonic()
        # Wall drift also catches a VM that stops both elapsed clocks.
        if self.boot_end is not None:
            remaining = min(remaining, self.boot_end - _suspend_time())
        wall_remaining = self.wall_end - time.time()
        if abs(wall_remaining - remaining) > 5:
            return 0
        return min(remaining, wall_remaining)
