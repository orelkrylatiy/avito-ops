"""Polling cadence for list-only observation; it does not schedule messages."""
from __future__ import annotations

import random
import time
from collections.abc import Callable


class AdaptiveListCadence:
    """Briefly increase read-only checks after a new unread-activity signal."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic,
                 choose: Callable[[int, int], int] = random.randint):
        self.clock = clock
        self.choose = choose
        self._burst_until = 0.0

    def next_delay(self, *, new_signal: bool) -> int:
        if type(new_signal) is not bool:
            raise ValueError('new_signal must be boolean')
        now = self.clock()
        if new_signal:
            self._burst_until = now + 300
        if now < self._burst_until:
            return 60
        return self.choose(420, 600)
