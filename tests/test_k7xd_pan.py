"""The camera pan with K7XD chosen in the settings: K7XD Lite's own mouse gathering, numbers and finger."""

from __future__ import annotations

import ctypes.wintypes as wt
import math
import struct
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from bs5.core.k7xd_pan import K7xdPanCamera
from bs5.core.pcm_engine import PcmLookEngine
from bs5.core.raw_input import WM_INPUT, user32
from bs5.core.scrcpy_touch import ScrcpyTouchAdapter
from bs5.core.spline import PcmPoint
from bs5.core.viewer_touch_session import LOOK_ID, MAPPED_BUTTON_BASE_ID, ViewerTouchSession

_PHONE = (2640, 1080, 480)
_CENTER = (0.7652, 0.5492)
_RANDOM = (0.1, 0.9)  # what the phone's random numbers were: the direction and distance of the touch from the center

# Mouse packets as (millisecond, dx, dy), and where K7XD's own ARM64 code and bytecode, run in an emulator, put the
# finger for them and when: (screen, center, sensitivity), the first touch, the moves.
_PACKETS = (
    (0, 3, -2), (1, 5, 0), (2, -1, 4), (3, 2, 2), (4, 1, 0), (7, 120, -30), (8, 300, 5), (9, 0, -7), (500, 1, 1),
    (501, -900, 250), (503, -900, 0), (505, -900, -60), (600, -1, 0), (608, 2, 3), (616, 4000, -1500), (617, 1, -1),
    (620, 0, 1),
)  # fmt: skip
_MEASURED = (
    ((_PHONE, _CENTER, (1.0, 1.0)), (2030.9217529296875, 600.9351196289062), (
        (0, 2032.035400390625, 598.9351196289062), (4, 2034.608642578125, 604.9351196289062),
        (8, 2131.414306640625, 579.9351196289062), (12, 2131.414306640625, 572.9351196289062),
        (500, 2131.63671875, 573.9351196289062), (504, 1933.466552734375, 823.9351196289062),
        (508, 1833.022216796875, 763.9351196289062), (600, 1832.8623046875, 763.9351196289062),
        (608, 1833.18212890625, 766.9351196289062), (616, 2269.9267578125, -733.0648803710938),
        (620, 2270.0693359375, -733.0648803710938))),
    (((2400, 1080, 440), (0.7924, 0.586), (0.53, 0.33)), (1910.4654541015625, 638.8770751953125), (
        (0, 1911.0582275390625, 638.2171020507812), (4, 1912.4334716796875, 640.1970825195312),
        (8, 1972.5994873046875, 631.9470825195312), (12, 1972.5994873046875, 629.6370849609375),
        (500, 1972.7353515625, 629.9671020507812), (504, 1826.83447265625, 712.4671020507812),
        (508, 1758.792236328125, 692.6671142578125), (600, 1758.69873046875, 692.6671142578125),
        (608, 1758.88623046875, 693.6571044921875), (616, 2070.380126953125, 198.65707397460938),
        (620, 2070.470947265625, 198.65707397460938))),
    (((1600, 720, 280), (0.7538, 0.5526), (10.0, 0.01)), (1211.824951171875, 401.2320556640625), (
        (0, 1221.40234375, 401.2120666503906), (4, 1241.5733642578125, 401.2720642089844),
        (8, 1431.630126953125, 401.0220642089844), (12, 1431.630126953125, 400.9520568847656),
        (500, 1432.666748046875, 400.9620666503906), (504, 1254.1282958984375, 403.4620666503906),
        (508, 1131.6260986328125, 402.862060546875), (600, 1129.7210693359375, 402.862060546875),
        (608, 1133.5655517578125, 402.8920593261719), (616, 1604.069091796875, 387.8920593261719),
        (620, 1604.74072265625, 387.8920593261719))),
)  # fmt: skip


class K7xdPanTests(unittest.TestCase):
    def setUp(self) -> None:
        clock = patch("bs5.core.pcm_engine.time.perf_counter_ns", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.now = self.began = 10**12

    def _start(self, screen=_PHONE, center=_CENTER, sens=(1.0, 1.0)) -> None:
        """The whole way from mouse packets to the bytes for the phone, without its background threads."""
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
        pan = {"X": center[0] * 100, "Y": center[1] * 100, "Sensitivity": sens[0], "SensitivityY": sens[1]}
        keys = [{"Type": "Tap", "X": 90.0, "Y": 40.0, "Key": key} for key in ("E", "MouseLButton")]
        self.engine.update_scheme({"GameControls": [{"Type": "Pan", **pan}, *keys]})
        with patch("bs5.core.k7xd_pan.random.random", side_effect=_RANDOM):
            self.assertTrue(self.engine.set_pcm_cursor_hidden(True, skip_cursor_ops=True))

    def _sent(self) -> list[tuple[str, int, float, float]]:
        """(action, finger, x, y) of everything that goes out right now."""
        while (step := self.session._try_dequeue())[0]:
            self.assertTrue(self.session._send_batch(step[1], step[3], step[4]))
        data = b"".join(call.args[0] for call in self.sock.sendall.call_args_list)
        self.sock.sendall.reset_mock()
        return [(("down", "up", "move")[a], p, x, y) for a, p, x, y in struct.iter_unpack(">B3xiff", data)]

    def _play(self, packets) -> list[tuple[int, float, float]]:
        """Let the packets come in, waking up when the raw input thread would: (millisecond, x, y) of every move."""
        moves, packets = [], list(packets)
        while packets or self.engine._pan.wait_ms(self.now) is not None:
            wake = self.now + self.engine._look_wait_ms() * 1_000_000
            if packets:
                wake = min(wake, self.began + packets[0][0] * 1_000_000)
            self.now = max(self.now, wake)
            session_gen = self.engine._pcm_look_session_gen
            while packets and self.began + packets[0][0] * 1_000_000 <= self.now:
                self.assertTrue(self.engine._move_pcm_pan(self.session, session_gen, *packets.pop(0)[1:]))
            self.assertTrue(self.engine._flush_pcm_pan(self.session, session_gen))
            for action, finger, x, y in self._sent():
                self.assertEqual((action, finger), ("move", LOOK_ID), "one finger that is never lifted")
                moves.append(((self.now - self.began) // 1_000_000, x, y))
        return moves

    def test_the_phone_gets_k7xds_own_places_at_its_own_times(self) -> None:
        for setup, touch, moves in _MEASURED:
            with self.subTest(setup=setup):
                self.now = self.began
                self._start(*setup)
                self.assertEqual(self._sent(), [("down", LOOK_ID, *touch)])
                self.assertEqual(self._play(_PACKETS), list(moves), "to the last bit")
                self.engine.set_pcm_cursor_hidden(False, skip_cursor_ops=True)
                self.assertEqual(self._sent(), [("up", LOOK_ID, *moves[-1][1:])])

    def test_the_finger_touches_at_most_5_dp_beside_the_center(self) -> None:
        for dpi, reach in ((480, 15), (440, 13), (160, 5), (20, 1)):
            spots = set()
            for _ in range(200):
                spot = K7xdPanCamera(PcmPoint(0.5, 0.5), 1.0, 1.0, 2000, 1000, dpi).position
                spots.add((spot.x, spot.y))
                self.assertLessEqual(math.hypot(spot.x * 2000 - 1000, spot.y * 1000 - 500), reach + 1e-3)
            self.assertGreater(len(spots), 190, "somewhere else each time")

    def test_a_mouse_button_takes_the_waiting_motion_along_but_a_key_does_not(self) -> None:
        self._start()
        self._sent()
        self.engine.feed_pcm_mouse(10, 0)
        self.assertEqual(len(self._sent()), 1, "the first packet after a rest goes out at once")
        self.engine.feed_pcm_mouse(10, 0)
        self.assertEqual(self._sent(), [], "the next one waits for its 4 ms")
        self.engine.play_pcm_input("E", True)
        self.assertEqual([touch[:2] for touch in self._sent()], [("down", MAPPED_BUTTON_BASE_ID)])
        self.engine.handle_mouse_button("MouseLButton", True)
        self.assertEqual(
            [touch[:2] for touch in self._sent()], [("move", LOOK_ID), ("down", MAPPED_BUTTON_BASE_ID + 1)]
        )

    def test_a_lost_finger_touches_again_where_it_would_be_by_now(self) -> None:
        self._start()
        self._sent()
        self.engine.feed_pcm_mouse(500, 100)
        ((_, _, x, y),) = self._sent()
        self.session.cancel_pointer(LOOK_ID)
        self._sent()
        self.now += 10_000_000
        self.engine.feed_pcm_mouse(1, 1)
        ((action, _, new_x, new_y),) = self._sent()
        self.assertEqual((action, new_y), ("down", y + 1))
        self.assertTrue(x < new_x < x + 0.375, "a fraction of a pixel further")

    def test_the_raw_input_thread_hands_packets_on_every_4_ms(self) -> None:
        self._start()
        self.engine.set_pcm_cursor_hidden(False, skip_cursor_ops=True)
        self.engine._start_threads = True
        real_clock = time.perf_counter  # not the one that stands still here
        moves: list[float] = []

        def flushed(camera: K7xdPanCamera, flush=K7xdPanCamera.flush) -> bool:
            moved = flush(camera)
            moves.extend([real_clock()] * moved)
            return moved

        def parsed(lparam: int):
            return SimpleNamespace(h_device=1, us_flags=0, dx=1, dy=0) if lparam == 7 else None  # not the real mouse's

        with (
            patch("bs5.core.pcm_engine.time.perf_counter_ns", side_effect=lambda: int(real_clock() * 1e9)),
            patch("bs5.core.pcm_engine.is_foreground_for_window", return_value=True),
            patch("bs5.core.pcm_engine._get_cursor_pos", return_value=None),
            patch("bs5.core.pcm_engine.parse_wm_input_lparam", side_effect=parsed),
            patch.object(K7xdPanCamera, "flush", flushed),
        ):
            self.assertTrue(self.engine.set_pcm_cursor_hidden(True, skip_cursor_ops=True))
            self.addCleanup(self.engine.stop)
            hwnd = self._raw_input_window()
            started = real_clock()
            for _ in range(100):
                user32.PostMessageW(wt.HWND(hwnd), WM_INPUT, wt.WPARAM(0), wt.LPARAM(7))
                time.sleep(0.001)
            spent = real_clock() - started
            time.sleep(0.05)
            self.assertIsNone(self.engine._pan.wait_ms(int(real_clock() * 1e9)), "the last packets went out by themselves")
        self.assertLessEqual(len(moves), spent / 0.004 + 3)
        self.assertGreaterEqual(len(moves), spent / 0.004 * 0.4)

    def _raw_input_window(self) -> int:
        """The message window of the engine's own thread."""
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            hwnd = 0
            while hwnd := user32.FindWindowExW(wt.HWND(-3), wt.HWND(hwnd), "STATIC", None):
                if user32.GetWindowThreadProcessId(wt.HWND(hwnd), None) == self.engine._look_thread.native_id:
                    return hwnd
            time.sleep(0.005)
        raise AssertionError("the raw input thread made no window")


if __name__ == "__main__":
    unittest.main()
