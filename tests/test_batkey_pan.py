"""The camera pan with BATKEY chosen in the settings: BATKEY Desktop's own numbers, pace and finger."""

from __future__ import annotations

import struct
import time
import unittest
from unittest.mock import MagicMock, patch

from bs5.core.batkey_pan import accelerate, table_drag, uses_table
from bs5.core.pcm_engine import PcmLookEngine
from bs5.core.scrcpy_touch import ScrcpyTouchAdapter
from bs5.core.viewer_touch_session import (
    LOOK_ID,
    LOOK_INTERVAL_MS,
    MAPPED_BUTTON_BASE_ID,
    SLOW_LINK_LOOK_INTERVAL_MS,
    ViewerTouchSession,
)

_PHONE = (2400, 1080, 440)
_CENTER = (0.7845, 0.5354)
_SENS = (1.0, 0.4)  # what BATKEY's Free Fire preset comes with

# Mouse reports, and the pixels BatKeyDesktop.exe's own machine code gave for them in an emulator with that preset.
_REPORTS = ((1, 1), (4, -3), (25, 12), (170, -60), (800, -900), (3000, 2000), (9000, 100), (-20000, -4000), (6990, 2850))
_MEASURED = (
    (_PHONE, _CENTER, _SENS, True, (
        (1884, 578), (1891, 576), (1930, 585), (2089, 541), (2498, -118), (3323, 1348), (4536, 1421), (6, -1511),
        (1865, 578))),
    ((2640, 1080, 480), (0.7652, 0.5492), (0.53, 0.33), True, (
        (2021, 593), (2025, 591), (2049, 599), (2170, 560), (2468, -33), (3068, 1286), (4051, 1352), (526, -1287),
        (2009, 593))),
    ((1600, 720, 280), (0.7538, 0.5526), (2.35, 1.41), True, (
        (1208, 399), (1218, 394), (1268, 414), (1448, 315), (1853, -1164), (2617, 2125), (3877, 2289), (-709, -4290),
        (1181, 397))),
    (_PHONE, _CENTER, _SENS, False, (
        (1884, 578), (1891, 576), (1937, 585), (2249, 541), (3716, -118), (9216, 1348), (25716, 1421), (-10950, -1511),
        (1864, 578))),
)  # fmt: skip


class BatkeyPanTests(unittest.TestCase):
    def _start(self, screen=_PHONE, center=_CENTER, sens=_SENS, free_fire: bool = True, **pan_cfg) -> None:
        """The whole way from mouse counts to the bytes for the phone, without its background threads."""
        width, height, dpi = screen
        self.sock = MagicMock()
        adapter = ScrcpyTouchAdapter(MagicMock())
        adapter._sock = self.sock
        adapter.set_screen_size(width, height)
        self.session = ViewerTouchSession(adapter, start_writer=False)
        self.addCleanup(self.session.stop)
        self.engine = PcmLookEngine(self.session, start_threads=False)
        self.engine.update_geometry(
            preview_width=1600, preview_height=900, video_width=width, video_height=height, turns=0, density_dpi=dpi,
            can_capture_look=True, can_play_keys=True,
        )  # fmt: skip
        pan = {"X": center[0] * 100, "Y": center[1] * 100, "Sensitivity": sens[0], "SensitivityY": sens[1], **pan_cfg}
        key = {"Type": "Tap", "X": 90.0, "Y": 40.0, "Key": "E"}
        self.engine.update_scheme({"GameControls": [{"Type": "Pan", **pan}, key]})
        self.engine.set_pan_curve("batkey", free_fire)
        self._lock()

    def _lock(self, on: bool = True) -> None:
        self.assertEqual(self.engine.set_pcm_cursor_hidden(on, skip_cursor_ops=True), on)

    def _sent(self, within_ms: float = 1000.0) -> list[tuple[str, int, float, float]]:
        """(action, finger, x, y) of everything that goes out up to that long from now."""
        now = time.perf_counter_ns() + int(within_ms * 1e6)
        while (step := self.session._try_dequeue(now))[0]:
            self.assertTrue(self.session._send_batch(step[1], step[3], step[4]))
        data = b"".join(call.args[0] for call in self.sock.sendall.call_args_list)
        self.sock.sendall.reset_mock()
        return [(("down", "up", "move")[a], p, x, y) for a, p, x, y in struct.iter_unpack(">B3xiff", data)]

    def test_the_phone_gets_batkeys_own_pixels_and_never_a_lift(self) -> None:
        for screen, center, sens, free_fire, pixels in _MEASURED:
            with self.subTest(screen=screen, free_fire=free_fire):
                self._start(screen, center, sens, free_fire)
                middle = (round(center[0] * screen[0]), round(center[1] * screen[1]))
                self.assertEqual(self._sent(), [("down", LOOK_ID, *middle)])
                for (dx, dy), pixel in zip(_REPORTS, pixels, strict=True):
                    self.assertTrue(self.engine.feed_pcm_mouse(dx, dy))
                    self.assertEqual(self._sent(), [("move", LOOK_ID, *pixel)], "in one go, however far")
                self._lock(False)
                self.assertEqual(self._sent(), [("up", LOOK_ID, *pixels[-1])])

    def test_a_resting_mouse_changes_nothing_even_after_a_key_beside_the_camera(self) -> None:
        self._start()
        self.engine.feed_pcm_mouse(500, 100)
        for down in (True, False):
            self.engine.play_pcm_input("E", down)
        self.assertEqual(
            [touch[:2] for touch in self._sent()],
            [("down", LOOK_ID), ("move", LOOK_ID), ("down", MAPPED_BUTTON_BASE_ID), ("up", MAPPED_BUTTON_BASE_ID)],
        )
        for dx in (1, -1):
            self.engine.feed_pcm_mouse(dx, 0)
        self.assertEqual(self._sent(), [], "a place that has not changed is not sent again")

    def _wait_ms(self) -> float:
        """How long a camera move that comes right behind the last one has to wait."""
        self.engine.feed_pcm_mouse(50, 0)
        last_sent = self.session._look_due_at_ns - int(LOOK_INTERVAL_MS * 1e6)
        found, *_, wait = self.session._try_dequeue(last_sent)
        self.assertFalse(found)
        return wait

    def _writes(self, *runs: tuple[int, float]) -> None:
        for count, ms in runs:
            for _ in range(count):
                self.session._note_write_time_locked(int(ms * 1e6))

    def test_moves_are_a_millisecond_apart_and_four_on_a_slow_link(self) -> None:
        self._start()
        self.assertEqual(len(self._sent(0.0)), 1)
        self.assertAlmostEqual(self._wait_ms(), LOOK_INTERVAL_MS)
        # The first 2.0 clears the count: the real write above is slow too when Python tidies its memory during it.
        self._writes((1, 2.0), (2, 2.6), (1, 2.0), (2, 2.6))
        self.assertAlmostEqual(self._wait_ms(), LOOK_INTERVAL_MS)
        self._writes((1, 2.6))
        self.assertAlmostEqual(self._wait_ms(), SLOW_LINK_LOOK_INTERVAL_MS)
        self._writes((119, 1.0), (1, 1.5), (119, 1.0))
        self.assertAlmostEqual(self._wait_ms(), SLOW_LINK_LOOK_INTERVAL_MS)
        self.engine.play_pcm_input("E", True)
        self.assertEqual([touch[0] for touch in self._sent(1.0)], ["move", "down"], "a key takes the camera along")
        self._writes((120, 1.0))
        self.assertAlmostEqual(self._wait_ms(), LOOK_INTERVAL_MS)

    def test_the_writer_waits_to_the_exact_moment_unless_something_new_comes(self) -> None:
        self._start()
        self.session._reset_wake()
        due = time.perf_counter_ns() + 500_000
        self.session._watch_until(due)
        self.assertGreaterEqual(time.perf_counter_ns(), due)
        self.engine.feed_pcm_mouse(50, 0)
        due = time.perf_counter_ns() + 5_000_000_000
        self.session._watch_until(due)
        self.assertLess(time.perf_counter_ns(), due)

    def test_locking_again_touches_at_once(self) -> None:
        self._start()
        self._sent()
        self._lock(False)
        self._lock()
        self.assertEqual([touch[0] for touch in self._sent(0.0)], ["up", "down"])

    def test_parts_of_a_pixel_are_cut_off_as_in_batkeys_own_sums(self) -> None:
        # On paper this is pixel 1808 to the last digit; BATKEY's sums end up a hair below it.
        self._start((1600, 720, 320), (0.603, 0.3569), (1.7, 3.74), free_fire=False)
        self.engine.feed_pcm_mouse(372, 0)
        self.assertEqual(self._sent()[-1], ("move", LOOK_ID, 1807, 256))

    def test_near_the_center_one_count_is_one_pixel_as_with_k7xd(self) -> None:
        self.assertEqual((table_drag(0.5), table_drag(1.0)), (0.5, 1.0))

    def test_the_keymaps_mouse_acceleration_is_windows_own_curve(self) -> None:
        self.assertEqual([accelerate(count) for count in (0, 1, -1, 5, 20, 100, -100)], [0, 1, -1, 4, 27, 199, -199])
        for on, pixel in ((False, (1300, 535)), (True, (1399, 535))):
            with patch("bs5.core.batkey_pan.winreg.OpenKey", side_effect=OSError):
                self._start((2400, 1080, 240), (0.5, 0.5), (1.0, 1.0), free_fire=False, MouseAcceleration=on)
            self.engine.feed_pcm_mouse(100, -5)
            self.assertEqual(self._sent()[-1], ("move", LOOK_ID, *pixel))

    def test_which_games_get_the_table(self) -> None:
        for package in ("com.dts.freefireth", "com.dts.freefiremax", "com.garena.ffvn"):
            self.assertTrue(uses_table(package), package)
        for package in ("com.garena.game.kgvn", ""):
            self.assertFalse(uses_table(package), package)

    def test_a_phone_that_does_not_say_its_density_counts_as_160_dpi(self) -> None:
        self._start((2400, 1080, 0), (0.5, 0.5), (1.0, 1.0))
        self.engine.feed_pcm_mouse(0, 300)
        self.assertEqual(self._sent()[-1], ("move", LOOK_ID, 1200, 740))


if __name__ == "__main__":
    unittest.main()
