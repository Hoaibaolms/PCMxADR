"""Camera pan the way BATKEY Desktop does it, for whoever picks BATKEY in the settings.

Read out of BatKeyDesktop.exe's machine code and checked against it: this is its shipped Free Fire set-up, Tweaks 16450.
The finger is placed from the total raw mouse travel since it touched. X goes through BlueStacks' 81-point swipe table,
Y stays straight, and both are scaled by screen DPI / 240. Positions are whole pixels (bit 6). The finger may leave the
screen and is never lifted on the way (bit 1). In games other than Free Fire BATKEY keeps X straight too.

Every sum is done in BATKEY's own order, in percent of the screen where it does so: parts of a pixel are cut off, so the
last digit of a number can decide which pixel it is.
"""

from __future__ import annotations

import math
import struct
import winreg
from bisect import bisect_right
from typing import List, Optional, Sequence, Tuple

from bs5.core.spline import PcmPoint, single

TABLE_DPI = 240.0  # BATKEY's "Pixel Density", as it comes
_FAR_OFF = 666_666  # pixels past the screen's edge at which BATKEY stops the finger

# Mouse counts * sensitivity, and how far the finger drags for them in pixels at TABLE_DPI. From the 53rd point on X is
# a hundred times too large; that slip is BlueStacks' own, BATKEY has it too, and no hand gets there.
_TURNS = (
    1, 5.192307692, 10.5885, 16.2857, 22.5, 49.09, 80.4807, 116.5909, 135, 270, 405, 540, 675, 810, 945, 1080,
    1215, 1350, 1485, 1620, 1755, 1890, 2025, 2160, 2295, 2430, 2565, 2700, 2835, 2970, 3105, 3240, 6480, 9720,
    12960, 16200, 19440, 22680, 25920, 29160, 32400, 35640, 38880, 42120, 45360, 48600, 51840, 55080, 58320,
    61560, 64800, 68040, 7128000, 7452000, 7776000, 8100000, 8424000, 8748000, 9072000, 9396000, 9720000,
    10044000, 10368000, 10692000, 11016000, 11340000, 11664000, 11988000, 12312000, 12636000, 12960000,
    13284000, 13608000, 13932000, 14256000, 14580000, 14904000, 15228000, 15552000, 15876000, 16200000,
)
_DRAGS = (
    1, 5, 10, 15, 20, 40, 60, 80, 85.9, 145.9, 189.9, 226.9, 263.9, 295.9, 324.9, 351.9, 377.9, 402.9, 425.9,
    448.9, 469.9, 489.9, 509.9, 529.9, 547.9, 565.9, 583.9, 599.9, 616.9, 633.9, 648.9, 671.3, 987.3, 1234.3,
    1445.3, 1628.3, 1798.3, 1950.3, 2098.3, 2233.3, 2373.3, 2539.3, 2643.2, 2765.2, 2880.2, 2991.2, 3096.2,
    3197.2, 3297.2, 3391.2, 3487.2, 3577.2, 3662.2, 3750.2, 3836.2, 3921.2, 4009.2, 4096.2, 4174.2, 4255.2,
    4339.2, 4419.2, 4492.2, 4575.8, 4654.2, 4727.2, 4795.2, 4864.2, 4929.2, 4993.2, 5076.2, 5121.2, 5190.2,
    5260.2, 5320.2, 5392.2, 5454.2, 5515.2, 5573.2, 5633.2, 5691.2,
)


def _natural_spline(xs: Sequence[float], ys: Sequence[float]) -> List[Tuple[float, float, float]]:
    """The linear, square and cubic factor of each stretch between two points."""
    last = len(xs) - 1
    width = [b - a for a, b in zip(xs, xs[1:])]
    slope = [(b - a) / w for a, b, w in zip(ys, ys[1:], width)]
    mu, z = [0.0], [0.0]
    for i in range(1, last):
        pivot = 2.0 * (xs[i + 1] - xs[i - 1]) - width[i - 1] * mu[-1]
        mu.append(width[i] / pivot)
        z.append((3.0 * (slope[i] - slope[i - 1]) - width[i - 1] * z[-1]) / pivot)
    factors, bend_after = [], 0.0
    for i in range(last - 1, -1, -1):
        bend = z[i] - mu[i] * bend_after
        linear = slope[i] - (bend + bend + bend_after) * width[i] / 3.0
        factors.append((linear, bend, (bend_after - bend) / 3.0 / width[i]))
        bend_after = bend
    return factors[::-1]


_FACTORS = _natural_spline(_TURNS, _DRAGS)


def table_drag(turn: float) -> float:
    """How far the finger drags, in pixels at TABLE_DPI, for that many counts * sensitivity."""
    if turn < _TURNS[0]:
        return _DRAGS[0] / _TURNS[0] * turn
    i = min(bisect_right(_TURNS, turn), len(_FACTORS)) - 1
    linear, square, cubic = _FACTORS[i]
    t = turn - _TURNS[i]
    return linear * t + _DRAGS[i] + square * t * t + cubic * t * t * t


def uses_table(package: str) -> bool:
    """Whether BATKEY takes this app for Free Fire."""
    return "com.dts.freefire" in package or package == "com.garena.ffvn"


# Windows' own mouse curve: SmoothMouseXCurve and SmoothMouseYCurve, as they come.
_Curves = Tuple[Tuple[float, ...], Tuple[float, ...]]
_WINDOWS_CURVES: _Curves = (
    (0.0, 0x6E15 / 65536, 1.25, 0x3DC29 / 65536, 40.0),
    (0.0, 0x111FD / 65536, 4.140625, 18.984375, 443.75),
)


def _windows_curves() -> _Curves:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Mouse") as key:
            xs, ys = (
                tuple(v / 65536 for v in struct.unpack("<10i", winreg.QueryValueEx(key, name)[0])[::2])
                for name in ("SmoothMouseXCurve", "SmoothMouseYCurve")
            )
    except (OSError, TypeError, struct.error):
        return _WINDOWS_CURVES
    return (xs, ys) if all(a < b for a, b in zip(xs, xs[1:])) else _WINDOWS_CURVES


def accelerate(count: float, curves: _Curves = _WINDOWS_CURVES) -> float:
    """One axis of one mouse report with the Pan control's MouseAcceleration on (off unless its keymap says so)."""
    xs, ys = curves
    speed = abs(count) / 3.5
    i = next((i for i in range(1, 5) if xs[i - 1] < speed <= xs[i]), 4)
    slope = (ys[i] - ys[i - 1]) / (xs[i] - xs[i - 1])
    return math.copysign(math.ceil((slope * speed + (ys[i] - slope * xs[i])) * 0.64), count) if count else 0.0


class BatkeyPanCamera:
    """Turns raw mouse travel into the position of the camera finger, as shares of the phone screen."""

    DEFAULT_DPI = 160.0  # for a phone that does not say

    def __init__(
        self,
        origin: PcmPoint,
        sensitivity_x: float,
        sensitivity_y: float,
        screen_width: int,
        screen_height: int,
        dpi: float,
        *,
        free_fire: bool = True,
        acceleration: bool = False,
    ) -> None:
        self._width, self._height = int(screen_width), int(screen_height)
        self._center_x, self._center_y = single(origin.x) * 100.0, single(origin.y) * 100.0
        self._sensitivity = single(sensitivity_x)
        self._ratio_y = single(sensitivity_y / sensitivity_x)
        self._scale = float(dpi) / TABLE_DPI
        self._drag = table_drag if free_fire else float
        self._curves: Optional[_Curves] = _windows_curves() if acceleration else None
        # BATKEY touches down between two pixels, but scrcpy takes whole ones: the nearest.
        self._origin = self._share(
            round(self._center_x / 100.0 * self._width), round(self._center_y / 100.0 * self._height)
        )
        self.reanchor()

    def _share(self, x: int, y: int) -> PcmPoint:
        return PcmPoint(x / self._width, y / self._height)

    @property
    def position(self) -> PcmPoint:
        return self._position

    def move(self, dx: float, dy: float) -> PcmPoint:
        """Apply one relative raw mouse report (counts, not affected by Windows pointer speed)."""
        if self._curves is not None:
            dx, dy = accelerate(dx, self._curves), accelerate(dy, self._curves)
        self._travel_x += dx
        self._travel_y += dy
        turn = self._travel_x * self._sensitivity
        drag_x = math.copysign(self._drag(abs(turn)), turn) * self._scale / self._width * 100.0
        drag_y = self._travel_y / self._height * self._sensitivity * self._ratio_y * self._scale * 100.0
        x = int((drag_x + self._center_x) / 100.0 * self._width)
        y = int((self._center_y + drag_y) / 100.0 * self._height)
        self._position = self._share(
            min(max(x, -_FAR_OFF), self._width + _FAR_OFF), min(max(y, -_FAR_OFF), self._height + _FAR_OFF)
        )
        return self._position

    def reanchor(self) -> None:
        """Start over at the origin: the pan finger was lifted elsewhere and touches down again."""
        self._travel_x = self._travel_y = 0.0
        self._position = self._origin
