"""Set one program's volume in the Windows mixer (scrcpy has no volume option of its own)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import uuid
from typing import Any, Iterator

_CLSCTX_ALL = 23
_COINIT_MULTITHREADED = 0

_CLSID_DEVICE_ENUMERATOR = "BCDE0395-E52F-467C-8E3D-C4579291692E"
_IID_DEVICE_ENUMERATOR = "A95664D2-9614-4F35-A746-DE8DB63617E6"
_IID_SESSION_MANAGER2 = "77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"
_IID_SESSION_CONTROL2 = "BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D"
_IID_SIMPLE_VOLUME = "87CE5498-68D6-44E5-9215-6DA47EF883D8"


def _guid(text: str) -> Any:
    return (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


class _Com:
    """A COM pointer whose methods are called by their position in the interface."""

    def __init__(self, pointer: ctypes.c_void_p) -> None:
        self.pointer = pointer

    def call(self, index: int, *args: Any, types: tuple = ()) -> None:
        table = ctypes.cast(self.pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        method = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *types)(table[index])
        method(self.pointer, *args)  # HRESULT turns a failure into OSError

    def get(self, index: int, *args: Any, types: tuple = ()) -> "_Com":
        out = ctypes.c_void_p()
        self.call(index, *args, ctypes.byref(out), types=(*types, ctypes.c_void_p))
        return _Com(out)

    def query(self, iid: str) -> "_Com":
        return self.get(0, _guid(iid), types=(ctypes.c_void_p,))

    def release(self) -> None:
        table = ctypes.cast(self.pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(wt.ULONG, ctypes.c_void_p)(table[2])(self.pointer)

    def __enter__(self) -> "_Com":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.release()


def _sessions() -> Iterator[_Com]:
    """Audio sessions on the default output, as IAudioSessionControl2."""
    created = ctypes.c_void_p()
    create = ctypes.OleDLL("ole32").CoCreateInstance
    create.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, ctypes.c_void_p]
    create(_guid(_CLSID_DEVICE_ENUMERATOR), None, _CLSCTX_ALL, _guid(_IID_DEVICE_ENUMERATOR), ctypes.byref(created))
    with _Com(created) as enumerator:
        with enumerator.get(4, 0, 1, types=(ctypes.c_int, ctypes.c_int)) as device:  # default eMultimedia output
            manager = device.get(
                3, _guid(_IID_SESSION_MANAGER2), _CLSCTX_ALL, None, types=(ctypes.c_void_p, wt.DWORD, ctypes.c_void_p)
            )
    with manager, manager.get(5) as sessions:
        count = ctypes.c_int()
        sessions.call(3, ctypes.byref(count), types=(ctypes.c_void_p,))
        for index in range(count.value):
            with sessions.get(4, index, types=(ctypes.c_int,)) as control, control.query(_IID_SESSION_CONTROL2) as full:
                yield full


def set_process_volume(pid: int, volume: float) -> bool:
    """Set ``pid``'s mixer volume (0..1). False while the program has not opened an audio stream."""
    level = max(0.0, min(1.0, float(volume)))
    ole32 = ctypes.windll.ole32
    initialized = ole32.CoInitializeEx(None, _COINIT_MULTITHREADED) >= 0
    found = False
    try:
        for session in _sessions():
            owner = wt.DWORD()
            session.call(14, ctypes.byref(owner), types=(ctypes.c_void_p,))
            if owner.value == pid:
                with session.query(_IID_SIMPLE_VOLUME) as simple:
                    simple.call(3, level, None, types=(ctypes.c_float, ctypes.c_void_p))
                found = True
    except OSError:
        return False  # no output device, or the session closed while we were looking
    finally:
        if initialized:
            ole32.CoUninitialize()
    return found
