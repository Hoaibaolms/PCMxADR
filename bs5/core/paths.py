"""Resource and writable UserData paths for source and packaged builds."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import pathlib
import shutil
import sys


_KERNEL32_PATHS = ctypes.WinDLL("kernel32", use_last_error=True) if os.name == "nt" else None
if _KERNEL32_PATHS is not None:
    _KERNEL32_PATHS.GetModuleFileNameW.argtypes = [wt.HMODULE, wt.LPWSTR, wt.DWORD]
    _KERNEL32_PATHS.GetModuleFileNameW.restype = wt.DWORD
    _KERNEL32_PATHS.GetLongPathNameW.argtypes = [wt.LPCWSTR, wt.LPWSTR, wt.DWORD]
    _KERNEL32_PATHS.GetLongPathNameW.restype = wt.DWORD


def resolve_long_path(path: pathlib.Path) -> pathlib.Path:
    """Resolve Windows 8.3 short names (e.g. PCM_BS~1.EXE) to canonical long paths."""
    if os.name != "nt" or _KERNEL32_PATHS is None:
        return path
    raw = str(path)
    try:
        buf = ctypes.create_unicode_buffer(32768)
        length = _KERNEL32_PATHS.GetLongPathNameW(raw, buf, 32768)
        if 0 < length < 32768 and buf.value:
            return pathlib.Path(buf.value)
    except Exception:
        pass
    return path


def get_packaged_executable_path() -> pathlib.Path:
    """Return canonical host executable path via Win32 GetModuleFileNameW when packaged."""
    if os.name == "nt" and _KERNEL32_PATHS is not None and is_packaged():
        try:
            buf = ctypes.create_unicode_buffer(32768)
            length = _KERNEL32_PATHS.GetModuleFileNameW(None, buf, 32768)
            if 0 < length < 32768 and buf.value:
                return resolve_long_path(pathlib.Path(buf.value))
        except Exception:
            pass
    return resolve_long_path(pathlib.Path(sys.executable))


def is_packaged() -> bool:
    return getattr(sys, "frozen", False) or "__compiled__" in globals()


def _local_app_data() -> pathlib.Path:
    return pathlib.Path(os.environ.get("LOCALAPPDATA") or pathlib.Path.home() / "AppData" / "Local")


def get_bundle_root() -> pathlib.Path:
    """Return read-only bundle root containing `assets/` and `presets/`."""
    if is_packaged():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return resolve_long_path(pathlib.Path(meipass))
        return get_packaged_executable_path().resolve().parent
    return pathlib.Path(__file__).resolve().parent.parent.parent


def get_user_data_dir() -> pathlib.Path:
    """Return writable InputMapper directory (AppData when installed, repo UserData in dev)."""
    if is_packaged():
        base_local = _local_app_data()
        target = base_local / "PCM_BS5" / "UserData" / "InputMapper"
        legacy = base_local / "keymapIOS" / "UserData" / "InputMapper"
        if not target.exists() and legacy.exists():
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(legacy, target)
            except Exception:
                pass
        return target
    return get_bundle_root() / "UserData" / "InputMapper"


def get_log_dir() -> pathlib.Path:
    """Return writable log directory (AppData\\Local\\PCM_BS5\\logs when packaged)."""
    if is_packaged():
        return _local_app_data() / "PCM_BS5" / "logs"
    return get_bundle_root() / "UserData" / "logs"


def get_log_file_path() -> pathlib.Path:
    return get_log_dir() / "pcm-bs5.log"


def get_scrcpy_dir() -> pathlib.Path:
    """Folder with scrcpy.exe, adb.exe and scrcpy-server, as unpacked from the official release."""
    if is_packaged():
        return get_packaged_executable_path().resolve().parent / "scrcpy"
    return get_bundle_root() / "vendor" / "scrcpy"
