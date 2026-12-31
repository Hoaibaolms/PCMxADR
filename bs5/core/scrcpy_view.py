"""The phone picture and sound: the official scrcpy.exe, shown inside the app window."""

from __future__ import annotations

import itertools
import os
import pathlib
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

from bs5.core.adb import MISSING_TOOLS_TEXT, Adb, AdbError, AndroidDevice
from bs5.core.diag_log import get_logger
from bs5.core.display import DisplaySettings
from bs5.core.graphics import GraphicsSettings
from bs5.core.performance import PerformanceSettings
from bs5.core.phone_load import LOAD_SCRIPT, LoadParser
from bs5.core.phone_rotation import LANDSCAPE_SCRIPT
from bs5.core.process_volume import set_process_volume
from bs5.core.tool_process import ToolProcess
from bs5.core.win32_child import adopt_window, find_window, is_shown

_LOG = get_logger("bs5.scrcpy_view")

EXIT_DISCONNECTED = 2  # SCRCPY_EXIT_DISCONNECTED
FIRST_PICTURE_TIMEOUT_S = 15.0

_FPS_LINE = re.compile(r"(\d+) fps\b")
_LOG_LINE = re.compile(r"^(?:\[server\] )?(ERROR|WARN|INFO|DEBUG|VERBOSE): (.*)$")
# What scrcpy 5.2 says the moment it happens; check the wording again when the bundled scrcpy changes.
_PICTURE_MESSAGE = re.compile(r"^Texture(?: \(\w+\))?: (\d+)x(\d+)$")  # first frame of a new size
_UNPLUGGED_MESSAGE = "Device disconnected"
_DISPLAY_ID = re.compile(r"\bmDisplayId=(\d+)")
_CURRENT_SIZE = re.compile(r"\bcur=(\d+)x(\d+)")
# "init=1080x2400 420dpi [base=1080x2400 480dpi] cur=...": the last one is in force, base being the user's own choice.
_DENSITY = re.compile(r"\b(\d+)dpi\b")

# "ActivityRecord{1a2b3c u0 com.dts.freefireth/.FFMainActivity t12}". Unlike the focused window, it stays the game
# while the notification shade or a game tool floats above it.
_FOCUSED_APP = re.compile(r"\bmFocusedApp=(?:.*\bu\d+ ([\w.]+)/)?")

# Prints the screen size, as it is turned now, density and the app in front once a second. The shell's own echo
# fails and ends the loop once the PC side is gone. Before Android 10 (29) the app stands in another list.
# In between it says whether a text box has the on-screen keyboard open: three times a second, or once before
# Android 12 (31), where the short CRITICAL list is not known and asking also bothers the game itself.
_SCREEN_SCRIPT = (
    "sdk=$(getprop ro.build.version.sdk); looks='1 2 3'; nap=0.3; [ $sdk -lt 31 ] && looks=1 && nap=1; "
    "while echo --; do dumpsys window displays | grep -E 'mDisplayId=|cur=|mFocusedApp='; "
    "[ $sdk -lt 29 ] && dumpsys window windows | grep mFocusedApp=; "
    "for look in $looks; do case $(dumpsys input_method --dump-priority CRITICAL | grep mInputShown=) in "
    "*mInputShown=true*) echo keyboard=open;; *) echo keyboard=closed;; esac; sleep $nap; done; done"
)

_window_numbers = itertools.count(1)


@dataclass(frozen=True, slots=True)
class ViewEvent:
    """kind: window (value = hwnd) | shown (the first picture is up) | size (value = (w, h, dpi)) | fps (value)
    | app (value = package in front) | keyboard (value = the phone's own is open) | load (value = PhoneLoad)
    | ended (value = exit code, None when no picture came) | no_audio
    """

    kind: str
    value: object = None
    text: str = ""


class ScreenParser:
    """Reads what ``_SCREEN_SCRIPT`` prints: the main screen's current (width, height, dpi), its app and the keyboard."""

    def __init__(self) -> None:
        self.app = ""  # package in front, as last seen
        self.keyboard_open = False  # the phone's own, for a text box
        self._app_read = False
        self._display = 0

    def feed(self, line: str) -> Optional[Tuple[int, int, int]]:
        if line == "--":
            self._display = 0
            self._app_read = False
            return None
        if line.startswith("keyboard="):
            self.keyboard_open = line == "keyboard=open"
            return None
        app = _FOCUSED_APP.search(line)
        if app is not None:
            # Some versions print it again further down, where it may lag behind.
            if self._display == 0 and not self._app_read:
                self._app_read = True
                self.app = app.group(1) or self.app  # "null" while one app gives way to the next
            return None
        found_id = _DISPLAY_ID.search(line)
        if found_id is not None:
            self._display = int(found_id.group(1))
        size = _CURRENT_SIZE.search(line)
        if size is None or self._display != 0:
            return None
        width, height = int(size.group(1)), int(size.group(2))
        densities = _DENSITY.findall(line[: size.start()])
        return (width, height, int(densities[-1]) if densities else 0) if width > 0 and height > 0 else None


class ScrcpyAudio:
    """Phone sound on the PC, in its own scrcpy.exe so turning it on or off never touches the picture."""

    def __init__(self, command: List[str], env: dict, volume: float, on_failed: Callable[[str], None]) -> None:
        self._volume = volume
        self._wake = threading.Event()
        self._stopped = False
        self._on_failed = on_failed
        self._last_error = ""
        self._process = ToolProcess(command, env=env, on_line=self._on_line, on_exit=self._on_exit)
        threading.Thread(target=self._volume_loop, name="scrcpy-volume", daemon=True).start()

    def set_volume(self, volume: float) -> None:
        self._volume = volume
        self._wake.set()

    def stop(self) -> None:
        self._stopped = True
        self._wake.set()
        self._process.stop()

    def _on_line(self, line: str) -> None:
        _LOG.info("audio: %s", line)
        match = _LOG_LINE.match(line)
        if match is not None and match.group(1) == "ERROR":
            self._last_error = match.group(2)

    def _on_exit(self, code: int) -> None:
        self._stopped = True
        self._wake.set()
        if code == EXIT_DISCONNECTED:
            _LOG.info("sound ended: the phone is gone")  # the picture's scrcpy reports that
            return
        self._on_failed(self._last_error or f"exit {code}")

    def _volume_loop(self) -> None:
        """The mixer entry only appears once sound starts, so keep trying until it takes the volume."""
        applied: Optional[float] = None
        while not self._stopped:
            wanted = self._volume
            if wanted != applied and set_process_volume(self._process.pid, wanted):
                applied = wanted
            self._wake.wait(None if applied == self._volume else 0.25)
            self._wake.clear()


class ScrcpyView:
    """One running mirror. Events arrive on worker threads."""

    def __init__(
        self,
        client: "ScrcpyClient",
        serial: str,
        parent_hwnd: int,
        on_event: Callable[[ViewEvent], None],
        performance: PerformanceSettings,
        display: DisplaySettings,
        graphics: GraphicsSettings,
    ) -> None:
        self._client = client
        self._serial = serial
        self._parent_hwnd = parent_hwnd
        self._on_event = on_event
        self._stopped = threading.Event()
        self._last_error = ""
        self._size_lock = threading.Lock()
        self._size: Tuple[int, int, int] = (0, 0, 0)  # as last reported
        self._phone_size: Tuple[int, int, int] = (0, 0, 0)  # as the phone last said
        self._picture_is_wide: Optional[bool] = None
        self._has_picture = threading.Event()
        self._screen_parser = ScreenParser()
        self._load_parser = LoadParser()
        self._app = ""  # as last reported
        self._keyboard_open = False  # as last reported
        self._audio: Optional[ScrcpyAudio] = None
        self._audio_lock = threading.Lock()
        self._title = f"PCM_BS5_view_{os.getpid()}_{next(_window_numbers)}"
        self._process = ToolProcess(
            client.view_command(serial, self._title, performance, display, graphics),
            env={**client.env, **performance.scrcpy_env()},
            on_line=self._on_line,
            on_exit=lambda code: self._end(code, self._last_error),
        )
        self._phone_scripts: List[ToolProcess] = []
        try:
            for script, on_line in ((_SCREEN_SCRIPT, self._on_screen_line), (LOAD_SCRIPT, self._on_load_line)):
                self._phone_scripts.append(ToolProcess(client.adb.command("shell", script, serial=serial), on_line=on_line))
            self._rotation = ToolProcess(
                client.adb.command("shell", LANDSCAPE_SCRIPT, serial=serial),
                on_line=lambda line: _LOG.info("rotation: %s", line),
                takes_input=True,
            )
            self._phone_scripts.append(self._rotation)
        except OSError:
            self.stop()
            raise
        threading.Thread(target=self._adopt_when_created, name="scrcpy-window", daemon=True).start()

    def _emit(self, event: ViewEvent) -> None:
        if not self._stopped.is_set():
            self._on_event(event)

    def _end(self, code: Optional[int], reason: str) -> None:
        """Report the end; nothing is reported after it."""
        self._emit(ViewEvent("ended", code, reason))
        self._stopped.set()

    def _on_line(self, line: str) -> None:
        fps = _FPS_LINE.search(line)
        if fps is not None:
            self._emit(ViewEvent("fps", float(fps.group(1))))
            return
        _LOG.info("scrcpy: %s", line)
        match = _LOG_LINE.match(line)
        if match is None:
            return
        level, message = match.groups()
        picture = _PICTURE_MESSAGE.match(message)
        if level == "ERROR":
            self._last_error = message
        elif message == _UNPLUGGED_MESSAGE:
            # Left alone, scrcpy shows its own "disconnected" picture for 2 seconds before it ends.
            self._end(EXIT_DISCONNECTED, message)
        elif picture is not None:
            width, height = int(picture.group(1)), int(picture.group(2))
            with self._size_lock:
                self._picture_is_wide = None if width == height else width > height
                self._report_size()
            self._has_picture.set()

    def _on_screen_line(self, line: str) -> None:
        size = self._screen_parser.feed(line)
        if size is not None:
            with self._size_lock:
                self._phone_size = size
                self._report_size()
        if self._screen_parser.app != self._app:
            self._app = self._screen_parser.app
            self._emit(ViewEvent("app", self._app))
        if self._screen_parser.keyboard_open != self._keyboard_open:
            self._keyboard_open = self._screen_parser.keyboard_open
            self._emit(ViewEvent("keyboard", self._keyboard_open))

    def _on_load_line(self, line: str) -> None:
        load = self._load_parser.feed(line)
        if load is not None:
            self._emit(ViewEvent("load", load))

    def _report_size(self) -> None:
        """The phone knows its exact size but is asked only once a second; the picture shows at once which way it is turned."""
        width, height, dpi = self._phone_size
        if self._picture_is_wide is not None and (width > height) != self._picture_is_wide:
            width, height = height, width
        if width > 0 and (width, height, dpi) != self._size:
            self._size = (width, height, dpi)
            self._emit(ViewEvent("size", self._size))

    def _adopt_when_created(self) -> None:
        """scrcpy creates its window hidden and shows it before the first frame; take it over in between."""
        deadline = time.monotonic() + FIRST_PICTURE_TIMEOUT_S
        hwnd = 0
        while not self._stopped.is_set() and self._process.is_running:
            if not hwnd:
                hwnd = find_window(self._title, self._process.pid)
                if hwnd:
                    if not adopt_window(hwnd, self._parent_hwnd):
                        _LOG.error("could not place the scrcpy window inside the app")
                    self._emit(ViewEvent("window", hwnd))
            elif self._has_picture.is_set() and is_shown(hwnd):
                self._emit(ViewEvent("shown"))
                return
            if time.monotonic() > deadline:
                self._end(None, f"no picture after {FIRST_PICTURE_TIMEOUT_S:.0f} seconds")
                return
            self._stopped.wait(0.005)

    def set_landscape(self, on: bool) -> None:
        """Hold the phone sideways; its own script puts it back once this view or the cable is gone."""
        self._rotation.send("on" if on else "off")

    # ---- sound ----
    def set_audio(self, enabled: bool, volume: float) -> None:
        """Start only after ``shown``: every scrcpy.exe start replaces the same server file on the phone."""
        with self._audio_lock:
            if enabled == (self._audio is not None) or (enabled and self._stopped.is_set()):
                return
            if enabled:
                self._audio = ScrcpyAudio(
                    self._client.audio_command(self._serial), self._client.env, volume, self._on_audio_failed
                )
            else:
                audio, self._audio = self._audio, None
                assert audio is not None
                audio.stop()

    def set_volume(self, volume: float) -> None:
        audio = self._audio
        if audio is not None:
            audio.set_volume(volume)

    def _on_audio_failed(self, reason: str) -> None:
        _LOG.warning("sound stopped: %s", reason)
        self._emit(ViewEvent("no_audio", None, reason))

    # ---- end ----
    def stop(self) -> None:
        self._stopped.set()
        self.set_audio(False, 0.0)
        self._process.stop()
        for script in self._phone_scripts:
            script.stop()


class ScrcpyClient:
    """The bundled scrcpy folder: lists phones and opens mirrors."""

    def __init__(self, tools_dir: pathlib.Path) -> None:
        self.tools_dir = pathlib.Path(tools_dir)
        self.adb = Adb(self.tools_dir)
        self._exe = self.tools_dir / "scrcpy.exe"
        self.env = {"ADB": str(self.adb.exe), "SCRCPY_SERVER_PATH": str(self.tools_dir / "scrcpy-server")}

    def list_devices(self) -> List[AndroidDevice]:
        return self.adb.devices()

    def view_command(
        self,
        serial: str,
        title: str,
        performance: PerformanceSettings,
        display: DisplaySettings,
        graphics: GraphicsSettings,
    ) -> List[str]:
        return [
            str(self._exe),
            f"--serial={serial}",
            "--no-control",
            "--no-audio",
            "--print-fps",
            *performance.scrcpy_args(),
            *display.scrcpy_args(),
            *graphics.scrcpy_args(),
            "--window-borderless",
            "--no-window-aspect-ratio-lock",
            "--background-color=#000",  # like the app around it; scrcpy's own is grey
            f"--window-title={title}",
            # Off-screen until it is inside the app window.
            "--window-x=-32000",
            "--window-y=-32000",
        ]

    def audio_command(self, serial: str) -> List[str]:
        return [str(self._exe), f"--serial={serial}", "--no-control", "--no-video", "--no-window"]

    def open_view(
        self,
        serial: str,
        parent_hwnd: int,
        on_event: Callable[[ViewEvent], None],
        performance: PerformanceSettings,
        display: DisplaySettings,
        graphics: GraphicsSettings,
    ) -> ScrcpyView:
        if not self._exe.is_file():
            raise AdbError(MISSING_TOOLS_TEXT)
        self.adb.start_server()
        _LOG.info("picture: %s %s %s", performance, display, graphics)
        return ScrcpyView(self, serial, parent_hwnd, on_event, performance, display, graphics)
