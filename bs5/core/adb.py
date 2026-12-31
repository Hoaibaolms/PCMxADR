"""Finding and talking to Android phones through the adb.exe that ships with scrcpy."""

from __future__ import annotations

import ctypes
import pathlib
import re
import subprocess
import time
import uuid
from dataclasses import dataclass, replace
from typing import Dict, List, Optional, Tuple

from bs5.core.diag_log import get_logger

_LOG = get_logger("bs5.adb")

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DEVICE_LINE = re.compile(r"^(\S+)\s+(device|unauthorized|offline|authorizing|connecting|recovery|sideload|no permissions)\b(.*)$")

# Every phone with USB debugging on registers this interface in Windows, whichever driver it uses.
_ADB_INTERFACE = uuid.UUID("f72fe0d4-cbcb-407d-8814-9ed673d0dd6b")
# How long adb may miss a plugged-in phone before its server is started again. An "offline" phone gets
# longer: it is listed that way while it is still answering.
_UNLISTED_GRACE_S = 0.5  # shorter than the pause between two scans, so the second one acts
_OFFLINE_GRACE_S = 8.0
_RESTART_PAUSE_S = 30.0  # a phone needs a few seconds to come back, and a restart that did not help rarely will

# The name a phone is sold under is not in "adb devices"; every maker keeps it somewhere else. In order: Xiaomi,
# OPPO/realme/OnePlus, vivo, Huawei/Honor and Samsung. Not "device_name": that is what the owner calls the phone.
_MARKET_NAME_SCRIPT = (
    "for key in ro.product.marketname ro.vendor.oplus.market.name ro.vivo.market.name ro.config.marketing_name; "
    "do getprop $key; done; settings get global default_device_name"
)

MISSING_TOOLS_TEXT = "Thiếu bộ scrcpy đi kèm app. Hãy cài lại PCM BS5."


class AdbError(RuntimeError):
    """adb could not do what was asked; the message is what adb printed."""


@dataclass(frozen=True, slots=True)
class AndroidDevice:
    serial: str
    state: str
    name: str

    @property
    def is_ready(self) -> bool:
        return self.state == "device"


def parse_devices(text: str) -> List[AndroidDevice]:
    """Read the output of ``adb devices -l``; a phone's name is its model code, or its serial without one."""
    found: List[AndroidDevice] = []
    for line in text.splitlines():
        match = _DEVICE_LINE.match(line.strip())
        if match is None:
            continue
        serial, state, extra = match.groups()
        model = re.search(r"\bmodel:(\S+)", extra)
        found.append(AndroidDevice(serial, state, model.group(1).replace("_", " ") if model else serial))
    return found


def full_name(market_name: str, model: str) -> str:
    """Put them together: Galaxy Z Flip3 5G + SM F711B = Z Flip3 (SM F711B). The code already tells 4G from 5G."""
    short = market_name.removeprefix("Galaxy ").removesuffix(" 5G").strip()
    return f"{short} ({model})" if short and short.casefold() != model.casefold() else model


def phone_on_usb() -> bool:
    """Whether Windows itself sees a phone with USB debugging, no matter what adb says."""
    try:
        config = ctypes.WinDLL("cfgmgr32")
        interface = (ctypes.c_ubyte * 16).from_buffer_copy(_ADB_INTERFACE.bytes_le)
        length = ctypes.c_ulong()
        # Flag 0 asks for present devices only. An empty list is one closing zero long.
        failed = config.CM_Get_Device_Interface_List_SizeW(ctypes.byref(length), interface, None, 0)
    except (AttributeError, OSError):
        return False
    return not failed and length.value > 1


class Adb:
    def __init__(self, tools_dir: pathlib.Path) -> None:
        self.exe = pathlib.Path(tools_dir) / "adb.exe"
        self._missing_since: Optional[float] = None
        self._next_restart = 0.0
        self._market_names: Dict[Tuple[str, str], str] = {}  # by serial and model: asked once per phone

    def command(self, *args: str, serial: str = "") -> List[str]:
        return [str(self.exe), *(("-s", serial) if serial else ()), *args]

    def run(self, *args: str, serial: str = "", timeout: float = 15.0) -> str:
        """Run one short adb command and return its output."""
        try:
            done = subprocess.run(
                self.command(*args, serial=serial),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=_NO_WINDOW,
            )
        except FileNotFoundError as exc:
            raise AdbError(MISSING_TOOLS_TEXT) from exc
        except subprocess.TimeoutExpired as exc:
            raise AdbError(f"adb {args[0]}: quá {timeout:.0f} giây không trả lời") from exc
        if done.returncode != 0:
            raise AdbError((done.stderr or done.stdout or "").strip() or f"adb {args[0]}: exit {done.returncode}")
        return done.stdout

    def start_server(self) -> None:
        """Start the adb background server, without letting it hold on to our output pipes."""
        try:
            subprocess.run(
                self.command("start-server"),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20.0,
                creationflags=_NO_WINDOW,
            )
        except FileNotFoundError as exc:
            raise AdbError(MISSING_TOOLS_TEXT) from exc
        except subprocess.TimeoutExpired as exc:
            raise AdbError("adb start-server: quá 20 giây không trả lời") from exc

    def devices(self) -> List[AndroidDevice]:
        self.start_server()
        found = parse_devices(self.run("devices", "-l"))
        if self._misses_a_phone(found):
            # adb 37 looks at the USB ports once, when its server starts, then only waits for Windows to say
            # "plugged in". After a dropped link or sleep it never sees a phone that stayed on the cable,
            # and the server outlives the app. kill-server lets go of USB cleanly; ending the process does not.
            _LOG.warning("adb misses a plugged-in phone (%s), restarting its server", found or "none listed")
            self.run("kill-server")
            self.start_server()
            found = parse_devices(self.run("devices", "-l"))
        named = [replace(d, name=full_name(self._market_name(d), d.name)) if d.is_ready else d for d in found]
        names = [d.name for d in named]
        return [replace(d, name=f"{d.name} ({d.serial})") if names.count(d.name) > 1 else d for d in named]

    def _market_name(self, device: AndroidDevice) -> str:
        """What the phone is sold as, "" when it does not tell."""
        key = (device.serial, device.name)
        if key not in self._market_names:
            try:
                answer = self.run("shell", _MARKET_NAME_SCRIPT, serial=device.serial, timeout=3.0)
            except AdbError:
                return ""  # still starting up, perhaps: the next scan asks again
            lines = (line.strip() for line in answer.splitlines())
            self._market_names[key] = next((line for line in lines if line and line != "null"), "")
        return self._market_names[key]

    def _misses_a_phone(self, found: List[AndroidDevice]) -> bool:
        """True when it is time to restart the server; never while adb has any phone that answers."""
        now = time.monotonic()
        if any(d.state != "offline" for d in found) or not phone_on_usb():
            self._missing_since = None
            return False
        if self._missing_since is None:
            self._missing_since = now
        grace = _OFFLINE_GRACE_S if found else _UNLISTED_GRACE_S
        if now - self._missing_since < grace or now < self._next_restart:
            return False
        self._missing_since = None
        self._next_restart = now + _RESTART_PAUSE_S
        return True
