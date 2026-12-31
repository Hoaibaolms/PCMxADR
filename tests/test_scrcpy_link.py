"""adb parsing, the touch wire format and link, and hosting the scrcpy window."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import hashlib
import pathlib
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
import zipfile
from unittest.mock import patch

from bs5.core.adb import Adb, AdbError, AndroidDevice, parse_devices, phone_on_usb
from bs5.core.scrcpy_touch import (
    KEYCODE_BACK,
    MAX_CONTACTS,
    META_SHIFT,
    REMOTE_JAR,
    REMOTE_TOUCH_JAR,
    SCRCPY_VERSION,
    TOUCH_JAR,
    ScrcpyTouchAdapter,
    encode_key_press,
    encode_paste,
    encode_text,
    encode_touch,
)
from bs5.core.display import DisplaySettings
from bs5.core.graphics import VIDEO_BUFFERS, GraphicsSettings
from bs5.core.performance import PerformanceSettings
from bs5.core.phone_load import LOAD_SCRIPT, PhoneLoad
from bs5.core.phone_rotation import LANDSCAPE_SCRIPT
from bs5.core.scrcpy_view import _SCREEN_SCRIPT, EXIT_DISCONNECTED, ScreenParser, ScrcpyClient
from bs5.core.tool_process import ToolProcess
from bs5.core.touch_bridge import TouchAction, TouchEvent
from bs5.core.viewer_touch_session import LOOK_ID
from bs5.core.win32_child import child_rect, place_child


# A venv's python.exe only launches the real one, so its pid would not own the window.
_PYTHON = getattr(sys, "_base_executable", sys.executable)
_SH = shutil.which("sh")
_user32 = ctypes.WinDLL("user32")  # our own copy: ctypes.windll shares argtypes with the app


def _wait_until(condition, timeout: float = 5.0, pump: bool = False) -> bool:
    deadline = time.monotonic() + timeout
    msg = wt.MSG()
    while time.monotonic() < deadline:
        if condition():
            return True
        while pump and _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            _user32.DispatchMessageW(ctypes.byref(msg))
        time.sleep(0.005)
    return bool(condition())


DEFAULTS = (PerformanceSettings(), DisplaySettings(), GraphicsSettings())


class DeviceListTests(unittest.TestCase):
    def test_states_and_names(self) -> None:
        out = (
            "* daemon started successfully\r\nList of devices attached\r\n"
            "R58N123ABC             device product:a52q model:SM_A525F device:a52q transport_id:1\r\n"
            "emulator-5554          offline transport_id:2\r\n"
            "0123456789             unauthorized transport_id:3\r\n\r\n"
        )
        self.assertEqual(
            parse_devices(out),
            [
                AndroidDevice("R58N123ABC", "device", "SM A525F"),
                AndroidDevice("emulator-5554", "offline", "emulator-5554"),
                AndroidDevice("0123456789", "unauthorized", "0123456789"),
            ],
        )

    def test_missing_adb_is_reported_in_plain_words(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(AdbError, "Thiếu bộ scrcpy"):
            Adb(pathlib.Path(tmp)).devices()


class _ScriptedAdb(Adb):
    """An adb whose server lists ``listed`` until it is started again, then ``after_restart``."""

    def __init__(self, listed: str, after_restart: str = "SER1 device model:Galaxy\n", market_name: str = "null\n") -> None:
        super().__init__(pathlib.Path("unused"))
        self.listed = listed
        self.after_restart = after_restart
        self.restarts = 0
        self.market_name = market_name  # what the phone answers; empty: it does not answer yet
        self.asked: list[str] = []

    def start_server(self) -> None:
        pass

    def run(self, *args: str, serial: str = "", timeout: float = 15.0) -> str:
        if args == ("kill-server",):
            self.restarts += 1
            self.listed = self.after_restart
        if args[0] == "shell":
            self.asked.append(serial)
            if not self.market_name:
                raise AdbError("cmd: Can't find service: settings")
            return self.market_name
        return self.listed


class PhoneNameTests(unittest.TestCase):
    """The list says what the phone is sold as, with its model code behind it."""

    def _names(self, adb: Adb) -> list[str]:
        return [d.name for d in adb.devices()]

    def test_the_market_name_comes_before_the_code(self) -> None:
        for model, answer, name in (
            ("SM_F711B", "\n\n\n\nGalaxy Z Flip3 5G\n", "Z Flip3 (SM F711B)"),
            ("2311DRK48G", "POCO X6 Pro 5G\r\n\r\n\r\n\r\nnull\r\n", "POCO X6 Pro (2311DRK48G)"),
            ("Pixel_8", "\n\n\n\nnull\n", "Pixel 8"),
            ("Pixel_8", "\n\n\n\nPixel 8\n", "Pixel 8"),
        ):
            self.assertEqual(self._names(_ScriptedAdb(f"S1 device model:{model}\n", market_name=answer)), [name])

    def test_two_phones_of_one_model_stay_distinguishable(self) -> None:
        adb = _ScriptedAdb("a1 device model:SM_F711B\nb2 device model:SM_F711B\n", market_name="Galaxy Z Flip3 5G\n")
        self.assertEqual(self._names(adb), ["Z Flip3 (SM F711B) (a1)", "Z Flip3 (SM F711B) (b2)"])

    def test_only_a_phone_that_answers_is_asked_and_only_until_it_did(self) -> None:
        adb = _ScriptedAdb("a1 device model:SM_F711B\nb2 unauthorized\n", market_name="")
        self.assertEqual(self._names(adb), ["SM F711B", "b2"], "still usable without the name")
        adb.market_name = "Galaxy Z Flip3 5G\n"
        for _ in range(3):
            self.assertEqual(self._names(adb), ["Z Flip3 (SM F711B)", "b2"])
        self.assertEqual(adb.asked, ["a1", "a1"])


class PhonePluggedInBeforeTheAppTests(unittest.TestCase):
    """adb's server can go blind to a phone that stays on the cable; only a new server finds it."""

    def setUp(self) -> None:
        self.on_usb = True
        self.now = 1000.0
        for target, value in (
            ("bs5.core.adb.phone_on_usb", lambda: self.on_usb),
            ("bs5.core.adb.time.monotonic", lambda: self.now),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _scan(self, adb: Adb, seconds: float) -> list[str]:
        """Scan every 1.5 s like the window does; the states seen by the last scan."""
        states: list[str] = []
        for _ in range(int(seconds / 1.5) + 1):
            states = [d.state for d in adb.devices()]
            self.now += 1.5
        return states

    def test_the_second_scan_finds_it(self) -> None:
        adb = _ScriptedAdb("")
        self.assertEqual(self._scan(adb, 0), [])
        self.assertEqual(adb.restarts, 0)
        self.assertEqual(self._scan(adb, 0), ["device"])
        self.assertEqual(adb.restarts, 1)

    def test_the_server_is_left_alone_without_a_phone_or_while_one_answers(self) -> None:
        self.on_usb = False
        adb = _ScriptedAdb("")
        self._scan(adb, 60)
        self.assertEqual(adb.restarts, 0)
        self.on_usb = True
        for listed in ("SER1 device\n", "SER1 unauthorized\n", "SER1 authorizing\n", "SER1 offline\nSER2 device\n"):
            adb = _ScriptedAdb(listed)
            self._scan(adb, 60)
            self.assertEqual(adb.restarts, 0, listed)

    def test_a_phone_that_is_still_answering_gets_time(self) -> None:
        adb = _ScriptedAdb("SER1 offline\n")
        self._scan(adb, 6)
        self.assertEqual(adb.restarts, 0)
        self.assertEqual(self._scan(adb, 3), ["device"])
        self.assertEqual(adb.restarts, 1)

    def test_a_phone_plugged_in_between_two_scans_is_not_a_missed_one(self) -> None:
        adb = _ScriptedAdb("")
        self._scan(adb, 0)  # Windows was faster than adb
        self.on_usb = False
        self._scan(adb, 0)
        self.on_usb = True
        self._scan(adb, 0)
        self.assertEqual(adb.restarts, 0)

    def test_a_restart_that_does_not_help_is_not_repeated_every_scan(self) -> None:
        adb = _ScriptedAdb("", after_restart="")
        self._scan(adb, 27)
        self.assertEqual(adb.restarts, 1)
        self._scan(adb, 9)
        self.assertEqual(adb.restarts, 2)


class PhoneOnUsbTests(unittest.TestCase):
    def test_asks_windows_for_present_devices(self) -> None:
        usb_hubs = uuid.UUID("f18a0e88-c30c-11d0-8815-00a0c906bed8")
        for interface, present in ((usb_hubs, True), (uuid.uuid4(), False)):
            with patch("bs5.core.adb._ADB_INTERFACE", interface):
                self.assertIs(phone_on_usb(), present)


class ScreenSizeTests(unittest.TestCase):
    def test_reads_the_main_screen_only(self) -> None:
        parser = ScreenParser()
        lines = [
            "--",
            "Display: mDisplayId=7 (organized)",
            "init=720x720 160dpi cur=720x720 app=720x720 rng=720x720-720x720",
            "Display: mDisplayId=0 (organized)",
            "init=1080x2400 420dpi cur=2400x1080 app=2274x1080 rng=1080x1017-2337x2274",
        ]
        self.assertEqual([parser.feed(line) for line in lines], [None, None, None, None, (2400, 1080, 420)])
        # Old Android versions print no id line for the only screen.
        self.assertIsNone(parser.feed("--"))
        self.assertEqual(parser.feed("init=1080x1920 480dpi cur=1080x1920 app=1080x1920"), (1080, 1920, 480))
        # The user picked another resolution or density: "base" is what games see.
        self.assertEqual(
            parser.feed("init=1440x3200 640dpi base=1080x2400 540dpi cur=2400x1080 app=2274x1080"), (2400, 1080, 540)
        )
        self.assertEqual(parser.feed("cur=1080x1920 app=1080x1920 999dpi"), (1080, 1920, 0))

    def test_reads_which_app_is_in_front(self) -> None:
        parser = ScreenParser()

        def phone_says(*lines: str) -> str:
            for line in ("--", *lines):
                self.assertIsNone(parser.feed(line))
            return parser.app

        self.assertEqual(phone_says("Display: mDisplayId=0 (organized)"), "")
        self.assertEqual(
            phone_says(
                "Display: mDisplayId=0 (organized)",
                "mFocusedApp=ActivityRecord{232b5e6 u0 com.dts.freefireth/.FFMainActivity t12}",
                "mFocusedApp=ActivityRecord{91aa0c4 u0 com.sec.android.app.launcher/.activities.LauncherActivity t2}",
                "Display: mDisplayId=1 (organized)",
                "mFocusedApp=ActivityRecord{71aa0c4 u0 com.android.systemui/.Cover t3}",
            ),
            "com.dts.freefireth",
            "the main screen's, and only its first word on it",
        )
        # Between two apps there is none for a moment.
        self.assertEqual(phone_says("Display: mDisplayId=0", "mFocusedApp=null"), "com.dts.freefireth")
        # Android 9 and older; u95 is a second copy of an app.
        old = "mFocusedApp=AppWindowToken{8d3c5b1 token=Token{4c0a958 ActivityRecord{1a2b3c u95 com.garena.game.kgvn/com.x.Main t7}}}"
        self.assertEqual(phone_says(old), "com.garena.game.kgvn")

    @unittest.skipUnless(_SH, "needs a POSIX shell")
    def test_what_the_phone_runs_tells_an_open_keyboard_on_old_and_new_android(self) -> None:
        # The lines as Android 9 and 15 print them.
        old = "mShowRequested=true mShowExplicitlyRequested=false mShowForced=false mInputShown={}"
        new = "mRequestedShowExplicitly=false mShowForced=false\nmInputShown={}\nmInFullscreenMode=false"
        for sdk, state in ((28, old), (35, new)):
            for shown in ("true", "false"):
                stubs = (
                    f"getprop() {{ echo {sdk}; }}\n"
                    "sleep() { [ $again ] && exit; again=1; }\n"
                    'dumpsys() { case "$*" in *displays) echo mDisplayId=0; echo cur=2400x1080;;'
                    f" input_method*) printf '%s\\n' '{state.format(shown)}';; esac; }}\n"
                )
                done = subprocess.run([_SH, "-c", stubs + _SCREEN_SCRIPT], capture_output=True, text=True, timeout=20)
                parser = ScreenParser()
                sizes = [parser.feed(line) for line in done.stdout.splitlines()]
                self.assertIn((2400, 1080, 0), sizes, done.stderr)
                self.assertEqual(parser.keyboard_open, shown == "true", (sdk, done.stdout))
                self.assertIn("keyboard=", done.stdout)


class WireFormatTests(unittest.TestCase):
    """Expected bytes follow scrcpy's own app/tests/test_control_msg_serialize.c layout."""

    def test_touch_message(self) -> None:
        self.assertEqual(
            encode_touch("down", 0x1234, 100, -0.375), bytes.fromhex("00 000000 00001234 42c80000 bec00000")
        )
        self.assertEqual([encode_touch(action, 1, 0, 0)[0] for action in ("down", "up", "move")], [0, 1, 2])

    def test_key_press_is_down_then_up(self) -> None:
        self.assertEqual(
            encode_key_press(KEYCODE_BACK),
            bytes.fromhex("00 00 00000004 00000000 00000000  00 01 00000004 00000000 00000000"),
        )
        self.assertEqual(encode_key_press(66, META_SHIFT)[14:], bytes.fromhex("00 01 00000042 00000000 00000041"))

    def test_text_and_paste(self) -> None:
        self.assertEqual(encode_text("hello, world!"), bytes.fromhex("01 0000000d") + b"hello, world!")
        self.assertEqual(encode_paste("ế"), bytes.fromhex("09 0000000000000000 01 00000003 e1babf"))
        for char in ("a", "ế"):  # cut at the server's limit, never inside a letter
            message = encode_paste(char * 300_000)
            self.assertLessEqual(len(message), 1 << 18)
            self.assertGreater(len(message), (1 << 18) - 3)
            self.assertEqual(int.from_bytes(message[10:14], "big"), len(message[14:]))
            self.assertEqual(set(message[14:].decode("utf-8")), {char})


class _FakeAdb:
    """Stands in for adb.exe: ``forward`` leads to a local server that plays the phone's part."""

    def __init__(self, folder: pathlib.Path, *, hang_ups: int = 0) -> None:
        self.exe = folder / "adb.exe"
        (folder / "scrcpy-server").write_bytes(b"jar")
        self.calls: list[tuple[str, ...]] = []
        self.received = bytearray()  # on the control link
        self.touched = bytearray()  # on the touch link, without the pings
        self.connections: list[socket.socket] = []
        self._hang_ups = hang_ups
        self._listeners = {name: socket.create_server(("127.0.0.1", 0)) for name in ("scrcpy", "pcm_touch")}
        for name, serve in (("scrcpy", self._serve_control), ("pcm_touch", self._serve_touch)):
            threading.Thread(target=self._accept, args=(self._listeners[name], serve), daemon=True).start()

    def command(self, *args: str, serial: str = "") -> list[str]:
        self.calls.append((*args, serial))
        return [sys.executable, "-c", "import time; time.sleep(60)"]

    def run(self, *args: str, serial: str = "", timeout: float = 0.0) -> str:
        self.calls.append((*args, serial))
        if args[:2] != ("forward", "tcp:0"):
            return ""
        return f"{self._listeners[args[2].removeprefix('localabstract:').rpartition('_')[0]].getsockname()[1]}\n"

    def _accept(self, listener: socket.socket, serve) -> None:
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            if self._hang_ups:
                self._hang_ups -= 1
                conn.close()
                continue
            self.connections.append(conn)
            threading.Thread(target=self._until_closed, args=(serve, conn), daemon=True).start()

    @staticmethod
    def _until_closed(serve, conn: socket.socket) -> None:
        try:
            serve(conn)
        except OSError:
            pass

    def _serve_control(self, conn: socket.socket) -> None:
        conn.sendall(b"\0" + b"Pixel 8".ljust(64, b"\0"))
        while data := conn.recv(4096):
            self.received += data

    def _serve_touch(self, conn: socket.socket) -> None:
        conn.sendall(b"\0")
        while message := conn.recv(16, socket.MSG_WAITALL):
            if message[0] == 3:
                conn.sendall(message[4:8] + bytes(12))
            else:
                self.touched += message

    def touches(self) -> list[tuple[int, int, float, float]]:
        """(action, pointer id, x, y) of every touch received."""
        return list(struct.iter_unpack(">B3xiff", self.touched))

    def close(self) -> None:
        for listener in self._listeners.values():
            listener.close()
        for conn in self.connections:
            conn.close()


def _point(pid: int, action: str, x: float = 0.5, y: float = 0.5) -> dict:
    return {"pointerId": pid, "action": action, "normalizedX": x, "normalizedY": y}


class TouchLinkTests(unittest.TestCase):
    def _link(self, **kwargs) -> tuple[ScrcpyTouchAdapter, _FakeAdb, list[str]]:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        adb = _FakeAdb(pathlib.Path(folder.name), **kwargs)
        self.addCleanup(adb.close)
        states: list[str] = []
        adapter = ScrcpyTouchAdapter(adb, on_status=lambda s: states.append(s.state))
        self.addCleanup(adapter.stop)
        return adapter, adb, states

    def test_letters_are_typed_and_vietnamese_is_pasted(self) -> None:
        adapter, adb, states = self._link()
        self.assertFalse(adapter.send_text("a"), "no phone yet")
        adapter.start("SER1")
        self.assertTrue(_wait_until(lambda: "ready" in states))
        for text, paste in (("a", False), ("ế", False), ("a", True)):
            self.assertTrue(adapter.send_text(text, paste=paste))
        expected = encode_text("a") + encode_paste("ế") + encode_paste("a")
        self.assertTrue(_wait_until(lambda: len(adb.received) >= len(expected)))
        self.assertEqual(bytes(adb.received), expected)

    def test_connects_through_early_hang_ups_and_sends_screen_pixels(self) -> None:
        adapter, adb, states = self._link(hang_ups=2)
        adapter.start("SER1")
        self.assertTrue(_wait_until(lambda: "ready" in states))
        self.assertEqual(states, ["connecting", "ready"])
        self.assertFalse(adapter.is_ready, "touches need the screen size too")
        adapter.set_screen_size(2400, 1080)
        self.assertTrue(adapter.is_ready)

        self.assertIn(("push", str(adb.exe.with_name("scrcpy-server")), REMOTE_JAR, "SER1"), adb.calls)
        self.assertIn(("push", str(TOUCH_JAR), REMOTE_TOUCH_JAR, "SER1"), adb.calls)
        shell = next(c for c in adb.calls if c[0] == "shell")[1]
        self.assertRegex(
            shell,
            f"^CLASSPATH={REMOTE_JAR}:{REMOTE_TOUCH_JAR} app_process / pcm.bs5.TouchServer"
            rf" pcm_touch_(\w{{8}}) {SCRCPY_VERSION} scid=\1 ",
        )
        self.assertIn("video=false audio=false control=true tunnel_forward=true", shell)
        self.assertNotIn("awake", shell, "the phone locks as usual unless asked otherwise")
        self.assertTrue(_wait_until(lambda: sum(c[:2] == ("forward", "--remove") for c in adb.calls) == 2))

        self.assertTrue(adapter.send_touch_frames([_point(3, "down", 0.5, 0.25), _point(4, "down", 1.0, 1.0)]))
        self.assertTrue(
            adapter.send_touch_frames(
                [_point(3, "move", 0.75, 0.25)], lead_in=[_point(3, "up", 0.5, 0.25), _point(3, "down", 0.6, 0.25)]
            )
        )
        adapter.release_all()
        expected = [
            (0, 3, 1200, 270), (0, 4, 2399, 1079),
            (1, 3, 1200, 270), (0, 3, 1440, 270), (2, 3, 1800, 270),
            (1, 4, 2399, 1079), (1, 3, 1800, 270),
        ]  # fmt: skip
        self.assertTrue(_wait_until(lambda: len(adb.touched) >= 16 * len(expected)))
        self.assertEqual(adb.touches(), expected)

    def test_only_the_camera_finger_may_leave_the_screen_and_sit_between_pixels(self) -> None:
        adapter, adb, states = self._link()
        adapter.start("SER1")
        self.assertTrue(_wait_until(lambda: "ready" in states))
        adapter.set_screen_size(2400, 1080)
        for x, y in ((0.75, 0.5), (1.5, -0.25), (-0.00015625, 1.25)):
            action = "down" if x == 0.75 else "move"
            self.assertTrue(adapter.send_touch_frames([_point(LOOK_ID, action, x, y), _point(4, action, x, y)]))
        adapter.release_all()
        expected = [
            (0, LOOK_ID, 1800, 540), (0, 4, 1800, 540),
            (2, LOOK_ID, 3600, -270), (2, 4, 2399, 0),
            (2, LOOK_ID, -0.375, 1350), (2, 4, 0, 1079),
            (1, LOOK_ID, -0.375, 1350), (1, 4, 0, 1079),
        ]  # fmt: skip
        self.assertTrue(_wait_until(lambda: len(adb.touched) >= 16 * len(expected)))
        self.assertEqual(adb.touches(), expected)

    def test_the_phones_own_screen_stays_awake_or_goes_black_on_request(self) -> None:
        adapter, adb, states = self._link()
        adapter.set_screen_off(True)  # chosen before there is a link
        with patch("bs5.core.scrcpy_touch._RETRY_DELAYS_S", (0.01, 0.01)):
            adapter.start("SER1", stay_awake=True)
            self.assertTrue(_wait_until(lambda: bytes(adb.received) == b"\x0a\0"))
            adb.connections[0].close()
            self.assertTrue(_wait_until(lambda: bytes(adb.received) == b"\x0a\0" * 2), "a new link starts with a lit screen")
        self.assertTrue(_wait_until(lambda: states.count("ready") == 2))
        shells = [c[1] for c in adb.calls if c[0] == "shell"]
        self.assertEqual([" stay_awake=true keep_active=true" in s for s in shells], [True, True])
        adb.received.clear()
        adapter.set_screen_off(True)  # nothing new to say
        adapter.set_screen_off(False)
        self.assertTrue(_wait_until(lambda: bytes(adb.received) == b"\x0a\x01"), "lit again at once")

    def test_stray_and_extra_fingers_never_reach_the_phone(self) -> None:
        adapter, adb, states = self._link()
        adapter.start("SER1")
        self.assertTrue(_wait_until(lambda: "ready" in states))
        adapter.set_screen_size(100, 100)
        self.assertTrue(adapter.send_touch_frames([_point(9, "move"), _point(9, "up")]))
        self.assertTrue(adapter.send_touch_frames([_point(100 + i, "down") for i in range(MAX_CONTACTS + 1)]))
        self.assertTrue(_wait_until(lambda: len(adb.touched) >= 16 * MAX_CONTACTS))
        self.assertEqual([t[1] for t in adb.touches()], [100 + i for i in range(MAX_CONTACTS)])
        self.assertFalse(adapter.send_touch_frames([_point(1, "down")], can_send=lambda: False))
        self.assertFalse(
            adapter.send_touch_frames([_point(100, "move")], expected_generation=adapter.input_generation + 1)
        )

    def test_a_dropped_link_reconnects_with_a_new_generation(self) -> None:
        adapter, adb, states = self._link()
        with patch("bs5.core.scrcpy_touch._RETRY_DELAYS_S", (0.01, 0.01, 0.01)):
            adapter.start("SER1")
            self.assertTrue(_wait_until(lambda: "ready" in states))
            adapter.set_screen_size(100, 100)
            first = adapter.input_generation
            adapter.send_touch_frames([_point(1, "down")])
            adb.connections[0].close()
            self.assertTrue(_wait_until(lambda: states.count("ready") == 2))
        self.assertEqual(states, ["connecting", "ready", "reconnecting", "ready"])
        self.assertEqual(adapter.input_generation, first + 1)
        self.assertEqual(adapter._contacts, {}, "the new server knows no finger from before")
        self.assertTrue(adapter.is_ready)

    def test_gives_up_after_the_retries_and_names_the_cause(self) -> None:
        adapter, adb, states = self._link()
        details: list[str] = []
        adapter._on_status = lambda s: (states.append(s.state), details.append(s.detail))
        (adb.exe.with_name("scrcpy-server")).unlink()
        with patch("bs5.core.scrcpy_touch._RETRY_DELAYS_S", (0.01, 0.01)):
            adapter.start("SER1")
            self.assertTrue(_wait_until(lambda: "failed" in states))
        self.assertEqual(states, ["connecting", "reconnecting", "reconnecting", "failed"])
        self.assertIn("Thiếu bộ scrcpy", details[-1])

    def test_a_lost_touch_link_reconnects_although_the_control_link_is_fine(self) -> None:
        adapter, adb, states = self._link()
        with patch("bs5.core.scrcpy_touch._RETRY_DELAYS_S", (0.01, 0.01, 0.01)):
            adapter.start("SER1")
            self.assertTrue(_wait_until(lambda: "ready" in states))
            adapter.set_screen_size(100, 100)
            adb.connections[1].close()
            self.assertTrue(
                _wait_until(lambda: adapter.send_touch_frames([_point(1, "down")]) and states.count("ready") == 2)
            )
        self.assertEqual(states, ["connecting", "ready", "reconnecting", "ready"])

    def test_the_jar_for_the_phone_is_made_from_the_present_source(self) -> None:
        source = pathlib.Path(__file__).resolve().parent.parent / "phone" / "TouchServer.java"
        with zipfile.ZipFile(TOUCH_JAR) as jar:
            self.assertEqual(
                jar.read("source.sha256").decode(),
                hashlib.sha256(source.read_text(encoding="utf-8").encode()).hexdigest(),
                "run build/build_touch_server.py",
            )

    def test_a_phone_that_forbids_control_is_reported_once(self) -> None:
        adapter, _adb, states = self._link()
        for _ in range(2):
            adapter._on_server_line(
                "java.lang.SecurityException: Injecting input events requires the caller to have the "
                "INJECT_EVENTS permission."
            )
        self.assertEqual(states, ["blocked"])

    def test_secondary_controls_use_their_own_finger_ids(self) -> None:
        adapter, _adb, _states = self._link()
        sent: list[tuple] = []

        class _Session:
            def send_contact(self, pid, action, point, wait_for_receipt=True):
                sent.append((pid, action, point, wait_for_receipt))

        adapter.attach_viewer_session(_Session())
        adapter.send_touch(TouchEvent(2, TouchAction.DOWN, 25.0, 75.0, 0, 0), {})
        self.assertEqual(sent, [(102, "down", (0.25, 0.75), False)])

    def test_stop_during_the_handshake_returns_quickly(self) -> None:
        adapter, _adb, states = self._link(hang_ups=10_000)
        adapter.start("SER1")
        self.assertTrue(_wait_until(lambda: bool(states)))
        started = time.monotonic()
        adapter.stop()
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertNotIn("failed", states)


class ToolProcessTests(unittest.TestCase):
    def test_lines_exit_code_and_silent_stop(self) -> None:
        lines: list[str] = []
        codes: list[int] = []
        ToolProcess([sys.executable, "-c", "print('a'); print(); print('b'); raise SystemExit(2)"],
                    on_line=lines.append, on_exit=codes.append)
        self.assertTrue(_wait_until(lambda: codes == [2]))
        self.assertEqual(lines, ["a", "b"])

        proc = ToolProcess([sys.executable, "-c", "import time; time.sleep(60)"],
                           on_line=lines.append, on_exit=codes.append)
        proc.stop()
        self.assertFalse(proc.is_running)
        self.assertEqual(codes, [2], "a requested stop is not an unexpected exit")

    def test_input_reaches_the_tool_and_is_dropped_once_it_is_gone(self) -> None:
        lines: list[str] = []
        code = "import sys\nfor line in sys.stdin.buffer: print(line, flush=True)"
        proc = ToolProcess([sys.executable, "-c", code], on_line=lines.append, takes_input=True)
        proc.send("on")
        self.assertTrue(_wait_until(lambda: lines == [r"b'on\n'"]))  # the phone's shell would take a \r as part of the word
        proc.stop()
        proc.send("off")
        self.assertEqual(len(lines), 1)

    def test_stop_also_ends_what_the_tool_started(self) -> None:
        child = "import subprocess,sys; p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); print(p.pid, flush=True); p.wait()"
        lines: list[str] = []
        proc = ToolProcess([sys.executable, "-c", child], on_line=lines.append)
        self.assertTrue(_wait_until(lambda: bool(lines)))
        k32 = ctypes.windll.kernel32
        k32.OpenProcess.restype = wt.HANDLE
        handle = wt.HANDLE(k32.OpenProcess(0x00100000, False, int(lines[0])))  # SYNCHRONIZE
        self.addCleanup(k32.CloseHandle, handle)
        proc.stop()
        self.assertEqual(k32.WaitForSingleObject(handle, 3000), 0)


# Behaves like scrcpy.exe towards its window: created hidden, shown just before the first frame, then moved
# and resized by the program itself. A second argument is the exit code, or "blank" for a phone that never
# sends a picture.
_FAKE_SCRCPY = r"""
import ctypes, ctypes.wintypes as wt, sys, time
u = ctypes.windll.user32
u.CreateWindowExW.restype = wt.HWND
u.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD] + [ctypes.c_int] * 4 + [wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p]
u.SetWindowPos.argtypes = [wt.HWND, wt.HWND] + [ctypes.c_int] * 4 + [wt.UINT]
print("INFO: Renderer: direct3d11", flush=True)
hwnd = u.CreateWindowExW(0, "STATIC", sys.argv[1], 0x80000000, -32000, -32000, 300, 200, None, None, None, None)
msg = wt.MSG()
start = time.monotonic(); step = 0
while True:
    while u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
        u.DispatchMessageW(ctypes.byref(msg))
    if step == 0 and time.monotonic() - start > 0.4:
        u.SetWindowPos(hwnd, None, -32000, -32000, 640, 360, 0x0014)
        u.ShowWindow(hwnd, 5); step = 1
        if "blank" not in sys.argv:
            print("INFO: Texture (D3D11VA): 640x368", flush=True)
            print("INFO: 60 fps (+2 frames skipped)", flush=True)
    if step == 1 and time.monotonic() - start > 0.8 and len(sys.argv) > 2 and "blank" not in sys.argv:
        print("ERROR: something broke", flush=True); raise SystemExit(int(sys.argv[2]))
    time.sleep(0.005)
"""


class ViewWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)
        (self.folder / "fake.py").write_text(_FAKE_SCRCPY, encoding="utf-8")
        (self.folder / "scrcpy.exe").write_bytes(b"")
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.user32.CreateWindowExW.restype = wt.HWND
        self.user32.CreateWindowExW.argtypes = [
            wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, *[ctypes.c_int] * 4,
            wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p,
        ]  # fmt: skip
        self.user32.DestroyWindow.argtypes = [wt.HWND]
        self.parent = self.user32.CreateWindowExW(
            0, "STATIC", "host", 0x80000000, -30000, -30000, 800, 600, None, None, None, None
        )
        self.addCleanup(self.user32.DestroyWindow, self.parent)

    def _client(self, *extra: str) -> ScrcpyClient:
        client = ScrcpyClient(self.folder)
        client.view_command = lambda serial, title, performance, display, graphics: [_PYTHON, str(self.folder / "fake.py"), title, *extra]
        client.adb.start_server = lambda: None
        size_lines = "print('--'); print('Display: mDisplayId=0'); print('init=1080x2400 420dpi cur=2400x1080 app=1x1', flush=True); import time; time.sleep(60)"
        client.adb.command = lambda *args, serial="": [sys.executable, "-c", size_lines]
        return client

    def test_the_window_is_adopted_before_it_shows_and_can_be_put_back(self) -> None:
        events = []
        view = self._client().open_view("SER1", self.parent, events.append, *DEFAULTS)
        self.addCleanup(view.stop)
        kinds = lambda: [e.kind for e in events]
        self.assertTrue(_wait_until(lambda: {"window", "shown", "size", "fps"} <= set(kinds()), pump=True), kinds())
        self.assertLess(kinds().index("window"), kinds().index("shown"))
        by_kind = {e.kind: e.value for e in events}
        self.assertEqual((by_kind["size"], by_kind["fps"]), ((2400, 1080, 420), 60.0))

        hwnd = by_kind["window"]
        self.user32.GetAncestor.restype = wt.HWND
        self.assertEqual(self.user32.GetAncestor(wt.HWND(hwnd), 1), self.parent)
        self.assertFalse(self.user32.IsWindowEnabled(wt.HWND(hwnd)), "clicks must fall through to the app")
        self.assertEqual(child_rect(hwnd, self.parent), (-32000, -32000, 640, 360))
        place_child(hwnd, (10, 20, 400, 180))
        self.assertTrue(_wait_until(lambda: child_rect(hwnd, self.parent) == (10, 20, 400, 180), pump=True))

        view.stop()
        self.assertTrue(_wait_until(lambda: not self.user32.IsWindow(wt.HWND(hwnd)), pump=True))
        self.assertNotIn("ended", kinds())

    def test_an_unexpected_end_carries_the_exit_code_and_last_error(self) -> None:
        events = []
        view = self._client("2").open_view("SER1", self.parent, events.append, *DEFAULTS)
        self.addCleanup(view.stop)
        self.assertTrue(_wait_until(lambda: any(e.kind == "ended" for e in events), pump=True))
        ended = next(e for e in events if e.kind == "ended")
        self.assertEqual((ended.value, ended.text), (2, "something broke"))

    def test_a_phone_that_sends_no_picture_is_given_up_on(self) -> None:
        events = []
        with patch("bs5.core.scrcpy_view.FIRST_PICTURE_TIMEOUT_S", 1.5):
            view = self._client("blank").open_view("SER1", self.parent, events.append, *DEFAULTS)
            self.addCleanup(view.stop)
            self.assertTrue(_wait_until(lambda: any(e.kind == "ended" for e in events), pump=True))
        self.assertIsNone(events[-1].value)
        self.assertIn("no picture", events[-1].text)
        self.assertNotIn("shown", [e.kind for e in events], "a window without a picture is not a mirror")

    def _silent_view(self, events: list):
        """A view whose programs never run: the test speaks for them."""
        with patch("bs5.core.scrcpy_view.ToolProcess"), patch("threading.Thread"):
            return self._client().open_view("SER1", self.parent, events.append, *DEFAULTS)

    def test_turning_the_phone_follows_the_picture_at_once(self) -> None:
        events = []
        view = self._silent_view(events)

        def phone_says(width: int, height: int) -> None:
            for line in ("--", "Display: mDisplayId=0", f"init=1080x2400 420dpi cur={width}x{height} app=1x1"):
                view._on_screen_line(line)

        phone_says(1080, 2400)
        view._on_line("INFO: Texture (D3D11VA): 1088x2400")
        view._on_line("INFO: Texture (D3D11VA): 2400x1088")
        self.assertEqual([e.value for e in events], [(1080, 2400, 420), (2400, 1080, 420)], "in the phone's own pixels")
        phone_says(1080, 2400)  # asked just before it turned, answered just after
        phone_says(2400, 1080)
        self.assertEqual(len(events), 2, "a late answer must not turn it back")
        phone_says(1080, 2400)  # this time the phone is heard before its picture arrives
        view._on_line("INFO: Texture: 1080x2400")
        self.assertEqual([e.value for e in events[2:]], [(1080, 2400, 420)])
        self.assertEqual({e.kind for e in events}, {"size"})

    def test_another_app_in_front_is_reported_once(self) -> None:
        events = []
        view = self._silent_view(events)
        for app in ("com.a/.M", "com.a/.Other", "com.b/.M", "com.b/.M"):
            for line in ("--", "Display: mDisplayId=0", f"mFocusedApp=ActivityRecord{{1a u0 {app} t1}}"):
                view._on_screen_line(line)
        self.assertEqual([(e.kind, e.value) for e in events], [("app", "com.a"), ("app", "com.b")])

    def test_the_phones_keyboard_is_reported_as_it_opens_and_closes(self) -> None:
        events = []
        view = self._silent_view(events)
        for line in ("--", "keyboard=closed", "keyboard=open", "--", "keyboard=open", "keyboard=closed", "keyboard=closed"):
            view._on_screen_line(line)
        self.assertEqual([(e.kind, e.value) for e in events], [("keyboard", True), ("keyboard", False)])

    def test_the_phones_load_is_reported_and_no_script_outlives_the_view(self) -> None:
        client = self._client()
        asked = []
        lines = "import time; print('cpu  0 0 0 0 0|||'); print('cpu  1 0 0 3 0|9 %| 51000|', flush=True); time.sleep(60)"
        client.adb.command = lambda *args, serial="": asked.append(args) or [sys.executable, "-c", lines]
        events = []
        view = client.open_view("SER1", self.parent, events.append, *DEFAULTS)
        self.addCleanup(view.stop)
        self.assertTrue(_wait_until(lambda: any(e.kind == "load" for e in events), pump=True))
        self.assertEqual(next(e.value for e in events if e.kind == "load"), PhoneLoad(25, 9, 51))
        self.assertEqual(asked, [("shell", script) for script in (_SCREEN_SCRIPT, LOAD_SCRIPT, LANDSCAPE_SCRIPT)])
        view.stop()
        self.assertFalse(any(script.is_running for script in view._phone_scripts))

    def test_the_phone_is_held_sideways_on_request(self) -> None:
        view = self._silent_view([])
        view.set_landscape(True)
        view.set_landscape(False)
        self.assertEqual([c.args for c in view._rotation.send.call_args_list], [("on",), ("off",)])

    def test_unplugging_ends_at_once_and_only_once(self) -> None:
        events = []
        view = self._silent_view(events)
        view._on_line("WARN: Device disconnected")
        view._on_audio_failed("exit 1")
        view._end(EXIT_DISCONNECTED, "")
        self.assertEqual([(e.kind, e.value) for e in events], [("ended", EXIT_DISCONNECTED)])

    def test_sound_that_ends_with_the_phone_is_not_a_sound_problem(self) -> None:
        client = self._client()
        client.audio_command = lambda serial: [sys.executable, "-c", f"raise SystemExit({EXIT_DISCONNECTED})"]
        events = []
        view = client.open_view("SER1", self.parent, events.append, *DEFAULTS)
        self.addCleanup(view.stop)
        view.set_audio(True, 1.0)
        audio = view._audio
        self.assertTrue(_wait_until(lambda: audio._stopped, pump=True))
        audio._process._reader.join(2.0)
        self.assertNotIn("no_audio", [e.kind for e in events])

    def test_sound_runs_beside_the_picture_and_takes_the_volume(self) -> None:
        client = self._client()
        client.audio_command = lambda serial: [sys.executable, "-c", "import time; time.sleep(60)"]
        volumes = []
        with patch("bs5.core.scrcpy_view.set_process_volume", side_effect=lambda pid, v: volumes.append((pid, v)) or len(volumes) > 2):
            view = client.open_view("SER1", self.parent, lambda e: None, *DEFAULTS)
            self.addCleanup(view.stop)
            view.set_audio(True, 0.4)
            pid = view._audio._process.pid
            self.assertNotEqual(pid, view._process.pid)
            self.assertTrue(_wait_until(lambda: len(volumes) == 3, pump=True), "keeps trying until the mixer has it")
            view.set_volume(0.9)
            self.assertTrue(_wait_until(lambda: volumes[-1] == (pid, 0.9), pump=True))
            view.set_audio(False, 0.9)
        self.assertIsNone(view._audio)
        self.assertTrue(view._process.is_running)

    def test_failed_sound_is_reported(self) -> None:
        client = self._client()
        client.audio_command = lambda serial: [
            sys.executable, "-c", "print('[server] ERROR: Audio disabled: it is not supported before Android 11'); raise SystemExit(1)"
        ]  # fmt: skip
        events = []
        view = client.open_view("SER1", self.parent, events.append, *DEFAULTS)
        self.addCleanup(view.stop)
        view.set_audio(True, 1.0)
        self.assertTrue(_wait_until(lambda: any(e.kind == "no_audio" for e in events), pump=True))
        self.assertIn("before Android 11", next(e for e in events if e.kind == "no_audio").text)

    def test_the_picture_never_controls_the_phone_or_plays_sound(self) -> None:
        client = ScrcpyClient(self.folder)
        view = client.view_command("SER1", "T", *DEFAULTS)
        self.assertTrue({"--serial=SER1", "--no-control", "--no-audio", "--window-title=T"} <= set(view))
        self.assertIn("--background-color=#000", view, "no grey frame inside the black app")
        self.assertTrue({"--serial=SER1", "--no-control", "--no-video"} <= set(client.audio_command("SER1")))
        self.assertEqual(client.env["ADB"], str(self.folder / "adb.exe"))

    def test_missing_scrcpy_is_reported_in_plain_words(self) -> None:
        with tempfile.TemporaryDirectory() as empty, self.assertRaisesRegex(AdbError, "Thiếu bộ scrcpy"):
            ScrcpyClient(pathlib.Path(empty)).open_view(
                "SER1", self.parent, lambda e: None, *DEFAULTS
            )

    def test_performance_settings_reach_scrcpy(self) -> None:
        client = ScrcpyClient(self.folder)
        chosen = lambda **changes: [
            arg for arg in client.view_command("SER1", "T", PerformanceSettings(**changes), DisplaySettings(), GraphicsSettings())
            if arg.startswith(("--video-bit-rate", "--video-codec", "--max-fps"))
        ]  # fmt: skip
        self.assertEqual(chosen(), ["--max-fps=60"])
        self.assertEqual(
            chosen(auto_bit_rate=False, bit_rate=20, codec="h265", max_fps=90),
            ["--video-bit-rate=20M", "--video-codec=h265", "--max-fps=90"],
        )
        self.assertEqual(chosen(auto_bit_rate=True, bit_rate=20, codec="h264", max_fps=0), [])
        self.assertEqual(chosen(auto_bit_rate=False, bit_rate=0, max_fps=0), [], "scrcpy refuses a rate of nothing")

        client = self._client()
        for vsync, value in ((True, "1"), (False, "0")):
            with patch("bs5.core.scrcpy_view.ToolProcess") as process, patch("threading.Thread"):
                client.open_view(
                    "SER1", self.parent, lambda e: None, PerformanceSettings(vsync=vsync), DisplaySettings(), GraphicsSettings()
                )
            env = process.call_args_list[0].kwargs["env"]
            self.assertEqual(env, {**client.env, "SDL_RENDER_VSYNC": value})

    def test_resolution_reaches_scrcpy(self) -> None:
        client = ScrcpyClient(self.folder)
        for display, wanted in (
            (DisplaySettings(), []),
            (DisplaySettings(chosen=720), ["--max-size=720"]),
            (DisplaySettings((1280,), 1080), ["--max-size=1080"]),
            (DisplaySettings((1280,)), []),
            (DisplaySettings((1280,), 1280), ["--max-size=1280"]),
        ):
            command = client.view_command("SER1", "T", PerformanceSettings(), display, GraphicsSettings())
            self.assertEqual([a for a in command if a.startswith("--max-size")], wanted)

    def test_the_buffer_reaches_scrcpy(self) -> None:
        client = ScrcpyClient(self.folder)
        for processor in ("auto", "cpu"):
            for ms in VIDEO_BUFFERS:
                command = client.view_command("SER1", "T", *DEFAULTS[:2], GraphicsSettings(processor, video_buffer=ms))
                wanted = [f"--video-buffer={ms}"] if ms else []
                self.assertEqual([a for a in command if a.startswith("--video-buffer")], wanted, "0 is scrcpy's own")

    def test_processor_choice_reaches_scrcpy(self) -> None:
        client = ScrcpyClient(self.folder)
        for processor, wanted in (
            ("auto", []),
            ("cpu", ["--hwdec=disabled", "--render-driver=software"]),
            ("gpu", ["--hwdec=auto", "--render-driver=direct3d11,direct3d12,direct3d,opengl"]),
        ):
            command = client.view_command(
                "SER1", "T", *DEFAULTS[:2], GraphicsSettings(processor)
            )
            self.assertEqual([a for a in command if a.startswith(("--hwdec", "--render"))], wanted)


if __name__ == "__main__":
    unittest.main()
