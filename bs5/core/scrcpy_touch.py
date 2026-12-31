"""Multi-touch injection into Android through our own touch server, phone/TouchServer.java.

The picture comes from scrcpy.exe running with --no-control. Mouse and keymap fingers share this one link
and so one pointer list; two servers injecting at once would cut each other's gestures. The touch server
runs in one process with a control-only scrcpy server, which takes the keys, text and screen power.
"""

from __future__ import annotations

import math
import pathlib
import random
import socket
import struct
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from bs5.core.adb import MISSING_TOOLS_TEXT, Adb, AdbError
from bs5.core.diag_log import get_logger, log_error_cause
from bs5.core.paths import get_bundle_root
from bs5.core.tool_process import ToolProcess
from bs5.core.touch_bridge import TouchAction, TouchEvent
from bs5.core.viewer_touch_session import LOOK_ID

_LOG = get_logger("bs5.scrcpy_touch")

# Must match the bundled scrcpy-server exactly: the server refuses any other version string.
SCRCPY_VERSION = "5.2"
# Not scrcpy.exe's own path: each server deletes its jar once started.
REMOTE_JAR = "/data/local/tmp/pcm-bs5-control.jar"
TOUCH_JAR = get_bundle_root() / "assets" / "pcm-bs5-touch.jar"  # made by build/build_touch_server.py
REMOTE_TOUCH_JAR = "/data/local/tmp/pcm-bs5-touch.jar"
MAX_CONTACTS = 10  # MAX_FINGERS in the touch server

KEYCODE_HOME = 3
KEYCODE_BACK = 4
META_SHIFT = 0x41  # with the left key, as a real keyboard says it
META_CTRL = 0x3000

_CONNECT_TIMEOUT_S = 15.0
_CONTROL_HELLO_BYTES = 1 + 64  # scrcpy's dummy byte and the phone's name
_TOUCH_HELLO_BYTES = 1
_RETRY_DELAYS_S = (1.0, 2.0, 4.0)
_STABLE_AFTER_S = 10.0
_SO_SNDTIMEO = 0x1005  # Winsock value; the socket module does not export it on Windows
_SEND_TIMEOUT_MS = 2000

_TYPE_KEYCODE = 0
_TYPE_TEXT = 1
_TYPE_CLIPBOARD = 9
_TYPE_DISPLAY_POWER = 10
_TOUCH = struct.Struct(">B3xiff")
_KEYCODE = struct.Struct(">BBIII")
_TEXT = struct.Struct(">BI")
_CLIPBOARD = struct.Struct(">BQ?I")
_MAX_CLIPBOARD_BYTES = (1 << 18) - _CLIPBOARD.size
_ACTIONS = {"down": 0, "up": 1, "move": 2}
_PING = 3
_PONG_BYTES = 16


@dataclass(frozen=True, slots=True)
class TouchStatus:
    """state: connecting | ready | reconnecting | blocked | failed"""

    state: str
    detail: str = ""


def encode_touch(action: str, pointer_id: int, x: float, y: float) -> bytes:
    return _TOUCH.pack(_ACTIONS[action], pointer_id, x, y)


def encode_key_press(keycode: int, meta: int = 0) -> bytes:
    return b"".join(_KEYCODE.pack(_TYPE_KEYCODE, action, keycode, 0, meta) for action in (0, 1))


def encode_text(text: str) -> bytes:
    data = text.encode("ascii")
    return _TEXT.pack(_TYPE_TEXT, len(data)) + data


def encode_paste(text: str) -> bytes:
    """Put the text on the phone's clipboard and paste it."""
    data = text.encode("utf-8", "ignore")[:_MAX_CLIPBOARD_BYTES].decode("utf-8", "ignore").encode("utf-8")
    return _CLIPBOARD.pack(_TYPE_CLIPBOARD, 0, True, len(data)) + data


def encode_display_power(on: bool) -> bytes:
    return bytes((_TYPE_DISPLAY_POWER, on))


def _read_exactly(sock: socket.socket, size: int) -> bytes:
    """Empty when the other side hangs up first."""
    data = b""
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            return b""
        data += chunk
    return data


class ScrcpyTouchAdapter:
    """Touch output used by ViewerTouchSession and the secondary keymap controls."""

    def __init__(self, adb: Adb, *, on_status: Optional[Callable[[TouchStatus], None]] = None) -> None:
        self._adb = adb
        self._on_status = on_status
        self._write_lock = threading.Lock()
        self._sock: Optional[socket.socket] = None  # touches
        self._control: Optional[socket.socket] = None  # keys, text, screen power
        self._generation = 0
        self._contacts: Dict[int, Tuple[float, float]] = {}
        self._screen: Tuple[int, int] = (0, 0)
        self._screen_off = False
        self._viewer_session: Any = None
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._server_error = ""
        self._blocked_reported = False

    # ---- state ----
    @property
    def is_ready(self) -> bool:
        return self._sock is not None and self._screen[0] > 0

    @property
    def input_generation(self) -> int:
        return self._generation

    def attach_viewer_session(self, session: Any) -> None:
        self._viewer_session = session

    def set_screen_size(self, width: int, height: int) -> None:
        """Size of the phone screen as it is turned right now; touches use its pixels."""
        self._screen = (max(0, int(width)), max(0, int(height)))

    def set_screen_off(self, off: bool) -> None:
        """Black out the phone's own screen, its picture goes on; the server lights it again when the link ends."""
        with self._write_lock:
            if off != self._screen_off:
                self._screen_off = off
                self._send(self._control, encode_display_power(not off))

    # ---- lifecycle ----
    def start(self, serial: str, *, stay_awake: bool = False) -> None:
        self.stop()
        self._stop_event = threading.Event()
        self._blocked_reported = False
        self._thread = threading.Thread(
            target=self._run, args=(serial, stay_awake, self._stop_event), name="scrcpy-touch", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self.release_all()
        self._stop_event.set()
        self._close_sockets()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5.0)
        self._screen = (0, 0)

    def _emit(self, state: str, detail: str = "") -> None:
        if self._on_status is not None:
            self._on_status(TouchStatus(state, detail))

    def _close_sockets(self) -> None:
        links = (self._sock, self._control)
        self._sock = self._control = None
        for sock in links:
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)  # wakes the reader blocked in recv()
                except OSError:
                    pass
                sock.close()

    def _run(self, serial: str, stay_awake: bool, stop: threading.Event) -> None:
        failures = 0
        while not stop.is_set():
            self._emit("reconnecting" if failures else "connecting")
            self._server_error = ""
            server: Optional[ToolProcess] = None
            ready_at = 0.0
            error = ""
            try:
                server, sock, control = self._connect(serial, stay_awake, stop)
                with self._write_lock:
                    self._contacts.clear()
                    self._generation += 1
                    self._sock, self._control = sock, control
                    if self._screen_off:
                        self._send(control, encode_display_power(False))
                if stop.is_set():
                    break
                ready_at = time.monotonic()
                self._emit("ready")
                while control.recv(4096):  # device messages are not used; an empty read means the server is gone
                    pass
            except (AdbError, OSError) as exc:
                error = str(exc)
            finally:
                self._close_sockets()
                if server is not None:
                    server.stop()
            if stop.is_set():
                break
            if ready_at and time.monotonic() - ready_at >= _STABLE_AFTER_S:
                failures = 0
            detail = self._server_error or error or "điện thoại đóng kết nối"
            log_error_cause(_LOG, "Touch link lost", cause=detail, serial=serial, failures=failures)
            if failures >= len(_RETRY_DELAYS_S):
                self._emit("failed", detail)
                return
            stop.wait(_RETRY_DELAYS_S[failures])
            failures += 1

    def _connect(
        self, serial: str, stay_awake: bool, stop: threading.Event
    ) -> Tuple[ToolProcess, socket.socket, socket.socket]:
        """Start the phone side; returns its process, the touch link and the control link."""
        scrcpy_jar = pathlib.Path(self._adb.exe).with_name("scrcpy-server")
        if not scrcpy_jar.is_file() or not TOUCH_JAR.is_file():
            raise AdbError(MISSING_TOOLS_TEXT)
        self._adb.run("push", str(scrcpy_jar), REMOTE_JAR, serial=serial)
        self._adb.run("push", str(TOUCH_JAR), REMOTE_TOUCH_JAR, serial=serial)
        scid = f"{random.getrandbits(31):08x}"
        ports: List[int] = []
        server: Optional[ToolProcess] = None
        links: List[socket.socket] = []
        try:
            for name in (f"scrcpy_{scid}", f"pcm_touch_{scid}"):
                ports.append(int(self._adb.run("forward", "tcp:0", f"localabstract:{name}", serial=serial).strip()))
            server = ToolProcess(
                self._adb.command(
                    "shell",
                    f"CLASSPATH={REMOTE_JAR}:{REMOTE_TOUCH_JAR} app_process / pcm.bs5.TouchServer pcm_touch_{scid}"
                    f" {SCRCPY_VERSION} scid={scid} log_level=info video=false audio=false control=true"
                    " tunnel_forward=true clipboard_autosync=false"
                    # The first needs a charging phone that lets its settings be changed, the second needs neither.
                    + (" stay_awake=true keep_active=true" if stay_awake else ""),
                    serial=serial,
                ),
                on_line=self._on_server_line,
            )
            for port, hello_bytes in zip(ports, (_CONTROL_HELLO_BYTES, _TOUCH_HELLO_BYTES)):
                links.append(self._open_socket(port, hello_bytes, server, stop))
            control, touch = links
            self._log_round_trip(touch)
            return server, touch, control
        except BaseException:
            for sock in links:
                sock.close()
            if server is not None:
                server.stop()
            raise
        finally:
            for port in ports:
                try:
                    self._adb.run("forward", "--remove", f"tcp:{port}", serial=serial)
                except AdbError:
                    pass  # unplugged: adb already dropped the forward

    def _open_socket(self, port: int, hello_bytes: int, server: ToolProcess, stop: threading.Event) -> socket.socket:
        """adb accepts at once but hangs up until the phone side listens, so knock until its hello arrives."""
        deadline = time.monotonic() + _CONNECT_TIMEOUT_S
        while not stop.is_set() and time.monotonic() < deadline:
            if not server.is_running:
                raise AdbError(self._server_error or "bộ cảm ứng trên điện thoại không chạy được")
            sock = socket.create_connection(("127.0.0.1", port), timeout=3.0)
            try:
                if _read_exactly(sock, hello_bytes):
                    sock.settimeout(None)
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    # A wedged USB link must fail the write instead of holding the lock that stop() needs.
                    sock.setsockopt(socket.SOL_SOCKET, _SO_SNDTIMEO, _SEND_TIMEOUT_MS)
                    return sock
            except OSError:
                pass
            sock.close()
            stop.wait(0.1)
        raise AdbError(self._server_error or "điện thoại không trả lời")

    @staticmethod
    def _log_round_trip(sock: socket.socket) -> None:
        """How soon the phone answers over this cable, for the log of somebody who reports lag."""
        times: List[float] = []
        sock.settimeout(3.0)
        for number in range(10):
            started = time.perf_counter()
            sock.sendall(_TOUCH.pack(_PING, number, 0, 0))
            if not _read_exactly(sock, _PONG_BYTES):
                raise AdbError("bộ cảm ứng trên điện thoại không trả lời")
            times.append((time.perf_counter() - started) * 1000.0)
        sock.settimeout(None)
        _LOG.info("touch round trip: median %.1f ms, longest %.1f ms", sorted(times)[len(times) // 2], max(times))

    def _on_server_line(self, line: str) -> None:
        _LOG.info("server: %s", line)
        if "INJECT_EVENTS" in line and not self._blocked_reported:
            self._blocked_reported = True
            self._emit("blocked")
        if "ERROR" in line or "Exception" in line:
            self._server_error = line

    # ---- output ----
    def _send(self, sock: Optional[socket.socket], payload: bytes) -> bool:
        """Write under the lock; a failed write drops both links so the reader thread reconnects."""
        if sock is None:
            return False
        try:
            sock.sendall(payload)
            return True
        except OSError:
            self._close_sockets()
            return False

    def send_touch_frames(
        self,
        points: List[dict],
        *,
        lead_in: Optional[List[dict]] = None,
        wait_for_receipt: bool = True,
        can_send: Optional[Callable[[], bool]] = None,
        expected_generation: Optional[int] = None,
    ) -> bool:
        """Send touches in order, ``lead_in`` first. There are no receipts: True means written."""
        steps = [*(lead_in or ()), *points]
        if not points:
            return False
        only_lifts = all(p["action"] == "up" for p in steps)
        with self._write_lock:
            if not only_lifts and can_send is not None and not can_send():
                return False
            width, height = self._screen
            if self._sock is None or width <= 0 or height <= 0:
                return False
            if expected_generation is not None and expected_generation != self._generation:
                return False
            contacts = dict(self._contacts)
            frames: List[bytes] = []
            for p in steps:
                pid, action = int(p["pointerId"]), str(p["action"])
                if action == "down":
                    if pid not in contacts and len(contacts) >= MAX_CONTACTS:
                        continue
                    action = "move" if pid in contacts else "down"
                elif pid not in contacts:
                    continue
                x, y = float(p["normalizedX"]) * width, float(p["normalizedY"]) * height
                if pid != LOOK_ID:
                    # The camera finger keeps its fractions of a pixel and drags on off-screen, as its pan says.
                    x, y = min(width - 1, max(0, math.floor(x))), min(height - 1, max(0, math.floor(y)))
                if action == "up":
                    del contacts[pid]
                else:
                    contacts[pid] = (x, y)
                frames.append(encode_touch(action, pid, x, y))
            if frames and not self._send(self._sock, b"".join(frames)):
                return False
            self._contacts = contacts
            return True

    def send_touch(self, event: TouchEvent, active_contacts: Dict[int, tuple[float, float]]) -> None:
        """TouchPointerPool output for secondary keymap controls."""
        session = self._viewer_session
        if session is None:
            return
        action = {TouchAction.UP: "up", TouchAction.DOWN: "down"}.get(event.action, "move")
        point = (event.x_pct / 100.0, event.y_pct / 100.0)
        session.send_contact(100 + int(event.pointer_id), action, point, wait_for_receipt=False)

    def send_key(self, keycode: int, meta: int = 0) -> bool:
        with self._write_lock:
            return self._send(self._control, encode_key_press(keycode, meta))

    def send_text(self, text: str, *, paste: bool = False) -> bool:
        """Android has no keys for Vietnamese letters, so the server skips them when typed: they are pasted."""
        with self._write_lock:
            message = encode_paste(text) if paste or not text.isascii() else encode_text(text)
            return self._send(self._control, message)

    def release_all(self) -> None:
        """Lift every finger where it is."""
        with self._write_lock:
            frames = [encode_touch("up", pid, x, y) for pid, (x, y) in self._contacts.items()]
            self._contacts = {}
            if frames:
                self._send(self._sock, b"".join(frames))
