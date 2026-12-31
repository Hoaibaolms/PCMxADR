"""AUTO FAMAS: two spots, one shared key, taps alternate and never overlap."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from bs5.core import controls_runtime
from bs5.core.cfg_schema import make_default_control
from bs5.core.controls_runtime import ViewportMetrics, build_runtime_control
from bs5.core.touch_bridge import TouchAction, TouchPointerPool


class _Recorder:
    def __init__(self, clock: list[float]) -> None:
        self.clock = clock
        self.events: list[tuple[TouchAction, float, float, int, float]] = []

    def send_touch(self, evt, contacts) -> None:
        self.events.append((evt.action, round(evt.x_pct, 2), round(evt.y_pct, 2), len(contacts), self.clock[0] - 100.0))

    def release_all(self) -> None:
        pass


class AutoFamasTests(unittest.TestCase):
    def _hold(self, ctrl: dict, ticks: int) -> tuple[list, TouchPointerPool]:
        """Hold the key for `ticks` 8 ms ticks; return (action, x, y, contacts, t) events and the pool."""
        clock = [100.0]
        rec = _Recorder(clock)
        pool = TouchPointerPool(adapter=rec)
        ctrl["Key"] = "MouseLButton"
        rt = build_runtime_control(ctrl, pool, ViewportMetrics())
        with patch.object(controls_runtime.time, "perf_counter", lambda: clock[0]):
            self.assertFalse(rt.on_key("F", True, {"F"}, {}, None))
            self.assertTrue(rt.on_key("MouseLButton", True, {"MouseLButton"}, {}, None))
            for _ in range(ticks):
                rt.tick(8, {}, None)  # phase not due: nothing changes
                clock[0] += 0.008
                rt.tick(8, {}, None)
            self.assertTrue(rt.on_key("MouseLButton", False, set(), {}, None))
        self.assertTrue(all(n <= 1 for *_, n in rec.events), rec.events)
        self.assertEqual(rec.events[-1][0], TouchAction.UP)
        self.assertEqual(pool.active_contacts, {})
        return rec.events, pool

    def test_default_spots_share_one_key(self) -> None:
        ctrl = make_default_control("AutoFamas", 70, 60)
        self.assertEqual((ctrl["X"], ctrl["Y"], ctrl["X2"], ctrl["Y2"]), (70, 60, 76, 60))
        self.assertEqual(ctrl["Key"], "")
        self.assertEqual((ctrl["TapSpeed1"], ctrl["TapSpeed2"]), (100, 100))
        self.assertNotIn("Count", ctrl)
        self.assertEqual(make_default_control("AutoFamas", 97, 50)["X2"], 91)

    @staticmethod
    def _downs(events: list) -> list[tuple[float, float, float]]:
        return [(x, y, t) for action, x, y, _, t in events if action == TouchAction.DOWN]

    def test_red_taps_first_then_blue_after_gap_then_alternates(self) -> None:
        events, _ = self._hold(make_default_control("AutoFamas", 40, 50), 40)
        downs = self._downs(events)
        self.assertEqual(downs[0], (40.0, 50.0, 0.0))
        self.assertEqual(downs[1][:2], (46.0, 50.0))
        self.assertGreaterEqual(downs[1][2], controls_runtime.AUTO_FAMAS_FIRST_GAP_S - 1e-9)
        self.assertLess(downs[1][2], controls_runtime.AUTO_FAMAS_FIRST_GAP_S + 0.017)
        self.assertEqual(events[2][0], TouchAction.DOWN)  # nothing between red's first release and blue
        self.assertEqual([d[:2] for d in downs], [((40.0, 50.0), (46.0, 50.0))[i % 2] for i in range(len(downs))])
        self.assertGreaterEqual(len(downs), 10)
        # At full speed each press comes right after the other spot lifts.
        for i, (action, x, y, _, _) in enumerate(events[1:], start=1):
            if action == TouchAction.DOWN:
                prev = events[i - 1]
                self.assertEqual((prev[0], prev[3]), (TouchAction.UP, 0))
                self.assertNotEqual(prev[1:3], (x, y))

    def test_gap_applies_whatever_the_speeds(self) -> None:
        ctrl = make_default_control("AutoFamas", 40, 50)
        ctrl["TapSpeed1"], ctrl["TapSpeed2"] = 30, 70
        downs = self._downs(self._hold(ctrl, 40)[0])
        self.assertEqual(downs[0][:2], (40.0, 50.0))
        self.assertEqual(downs[1][:2], (46.0, 50.0))
        self.assertGreaterEqual(downs[1][2], controls_runtime.AUTO_FAMAS_FIRST_GAP_S - 1e-9)

    def test_slower_spot_taps_less_and_never_with_the_other(self) -> None:
        ctrl = make_default_control("AutoFamas", 40, 50)
        ctrl["TapSpeed1"] = 50
        downs = self._downs(self._hold(ctrl, 100)[0])[1:]  # after the opening tap
        slow, fast = sum(d[:2] == (40.0, 50.0) for d in downs), sum(d[:2] == (46.0, 50.0) for d in downs)
        self.assertGreaterEqual(slow, 8)
        self.assertAlmostEqual(fast / slow, 2.0, delta=0.25)  # the 100 % spot keeps its full rate

    def test_zero_speed_spot_never_taps_and_skips_the_gap(self) -> None:
        for off, on_xy in (("TapSpeed2", (40.0, 50.0)), ("TapSpeed1", (46.0, 50.0))):
            ctrl = make_default_control("AutoFamas", 40, 50)
            ctrl[off] = 0
            downs = self._downs(self._hold(ctrl, 20)[0])
            self.assertEqual({d[:2] for d in downs}, {on_xy})
            self.assertEqual(downs[0][2], 0.0)
            self.assertGreaterEqual(len(downs), 10)

if __name__ == "__main__":
    unittest.main()
