"""Camera pan the way K7XD Lite 1.0.0 (Android) does it, for whoever picks K7XD in the settings.

Read out of its APK and checked against its own machine code and bytecode. Raw mouse packets are gathered for 4 ms and
then drag the finger in steps of about a millisecond each. The further the finger is from where it touched, the less X
moves it, by the screen's DPI, because Free Fire turns faster the longer the drag; Y stays straight. The finger touches
down up to 5 dp beside the control's center, keeps its fractions of a pixel, may leave the screen and is never lifted
on the way.

Every sum is in single precision and in K7XD's own order. Its steps add up, so rounding differently would drift away.
"""

from __future__ import annotations

import math
import random
from typing import Optional

from bs5.core.spline import PcmPoint, single

GATHER_NS = 4_000_000  # K7XD's "Mouse polling rate", 250 Hz as it comes

_FIRST_PERIOD_NS = 1_000_000  # what a packet counts for until two have come close together
_LONGEST_PERIOD_NS = 10_000_000
_LONGEST_SPAN_NS = 65_535_000
_MOST_STEPS = 32
_GAIN = 30.0 / 80.0  # pixels per count * sensitivity at the start; 80 is K7XD's resistanceRatio
_START_SPREAD_DP = 20  # a quarter of it is the farthest the first touch lands from the center


class K7xdPanCamera:
    """Turns raw mouse packets into the position of the camera finger, as shares of the phone screen."""

    DEFAULT_DPI = 440.0  # for a phone that does not say

    def __init__(
        self,
        center: PcmPoint,
        sensitivity_x: float,
        sensitivity_y: float,
        screen_width: int,
        screen_height: int,
        dpi: float,
    ) -> None:
        self._width, self._height = int(screen_width), int(screen_height)
        self._sensitivity_x, self._sensitivity_y = single(sensitivity_x), single(sensitivity_y)
        self._slowdown = single(978.0 / single(dpi * 300.0))
        spread = max(1, int(_START_SPREAD_DP * single(dpi / 160.0)) // 4)
        angle, radius = random.random() * 2.0 * math.pi, random.random() * spread
        self._x = self._start_x = single(int(center.x * self._width) + single(math.cos(angle) * radius))
        self._y = single(int(center.y * self._height) + single(math.sin(angle) * radius))
        self._dx = self._dy = 0.0
        self._packets = self._span_ns = 0
        self._period_ns = _FIRST_PERIOD_NS
        self._last_packet_ns = self._due_ns = 0

    @property
    def position(self) -> PcmPoint:
        return PcmPoint(self._x / self._width, self._y / self._height)

    def gather(self, dx: float, dy: float, at_ns: int) -> None:
        """Take one relative raw mouse packet (counts, not affected by Windows pointer speed)."""
        if self._last_packet_ns and 0 < at_ns - self._last_packet_ns <= _LONGEST_PERIOD_NS:
            self._period_ns = at_ns - self._last_packet_ns
        self._last_packet_ns = at_ns
        self._dx += dx
        self._dy += dy
        self._packets = min(self._packets + 1, 0xFFFF)
        self._span_ns = min(self._span_ns + self._period_ns, _LONGEST_SPAN_NS)

    def wait_ms(self, now_ns: int) -> Optional[int]:
        """Whole milliseconds until the gathered packets are due; None when there are none."""
        return max(0, -((now_ns - self._due_ns) // 1_000_000)) if self._dx or self._dy else None

    def flush_due(self, now_ns: int) -> bool:
        """flush(), if it is time: at once after a rest, then every 4 ms."""
        if now_ns < self._due_ns or not self.flush():
            return False
        self._due_ns += GATHER_NS
        if self._due_ns < now_ns:
            self._due_ns = now_ns + GATHER_NS
        return True

    def flush(self) -> bool:
        """Drag the finger by what has been gathered; False when that is nothing."""
        dx, dy = self._dx, self._dy
        if not (dx or dy):
            return False
        packets = self._packets & 0xFF or 1
        spent_us = min(max((self._span_ns + 500) // 1000, 1), 0xFFFF)
        self._dx = self._dy = 0.0
        self._packets = self._span_ns = 0
        if dx:
            steps = min(max(packets, (spent_us + 500) // 1000), _MOST_STEPS)
            step = single(single(dx * self._sensitivity_x) / steps)
            half = single(abs(step) * 0.5)
            for _ in range(steps):
                away = single(half + abs(single(self._x - self._start_x)))
                gain = single(_GAIN / single(single(away * self._slowdown) + 1.0))
                self._x = single(single(gain * step) + self._x)
        if dy:
            self._y = single(single(dy * self._sensitivity_y) + self._y)
        return True
