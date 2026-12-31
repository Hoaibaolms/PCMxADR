"""Place another program's window inside one of ours."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
from typing import Optional, Tuple

_GWL_STYLE = -16
_GA_PARENT = 1
_WS_CHILD = 0x40000000
_WS_VISIBLE = 0x10000000
_WS_CLIPSIBLINGS = 0x04000000
_WS_POPUP = 0x80000000
_WS_FRAME_BITS = 0x00CF0000  # caption, border, system menu, resize frame, min/max boxes
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
# The other program may be busy for a moment; never make our UI thread wait for it.
_SWP_ASYNCWINDOWPOS = 0x4000

Rect = Tuple[int, int, int, int]

_u32 = ctypes.WinDLL("user32", use_last_error=True)
_u32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
_u32.FindWindowW.restype = wt.HWND
_u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
_u32.GetWindowThreadProcessId.restype = wt.DWORD
_u32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
_u32.GetWindowLongW.restype = ctypes.c_long
_u32.SetWindowLongW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_long]
_u32.SetWindowLongW.restype = ctypes.c_long
_u32.SetParent.argtypes = [wt.HWND, wt.HWND]
_u32.SetParent.restype = wt.HWND
_u32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
_u32.GetAncestor.restype = wt.HWND
_u32.EnableWindow.argtypes = [wt.HWND, wt.BOOL]
_u32.EnableWindow.restype = wt.BOOL
_u32.IsWindow.argtypes = [wt.HWND]
_u32.IsWindow.restype = wt.BOOL
_u32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
_u32.GetWindowRect.restype = wt.BOOL
_u32.MapWindowPoints.argtypes = [wt.HWND, wt.HWND, ctypes.c_void_p, wt.UINT]
_u32.MapWindowPoints.restype = ctypes.c_int
_u32.SetWindowPos.argtypes = [
    wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT,
]
_u32.SetWindowPos.restype = wt.BOOL


def find_window(title: str, pid: int) -> int:
    """Top-level window (hidden ones included) with this exact title, owned by ``pid``."""
    hwnd = _u32.FindWindowW(None, title)
    if not hwnd:
        return 0
    owner = wt.DWORD()
    _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
    return int(hwnd) if owner.value == pid else 0


def adopt_window(hwnd: int, parent: int) -> bool:
    """Make ``hwnd`` a frameless child of ``parent`` that lets every click through to it.

    Call it off the UI thread: it waits for the other program to answer.
    """
    style = _u32.GetWindowLongW(hwnd, _GWL_STYLE) & 0xFFFFFFFF
    style = (style & ~(_WS_POPUP | _WS_FRAME_BITS)) | _WS_CHILD | _WS_CLIPSIBLINGS
    _u32.SetWindowLongW(hwnd, _GWL_STYLE, ctypes.c_long(style).value)
    _u32.SetParent(hwnd, parent)
    _u32.EnableWindow(hwnd, False)
    return int(_u32.GetAncestor(hwnd, _GA_PARENT) or 0) == int(parent)


def is_shown(hwnd: int) -> bool:
    """Whether the window asked to be visible, whatever its parents do."""
    return bool(_u32.IsWindow(hwnd)) and bool(_u32.GetWindowLongW(hwnd, _GWL_STYLE) & _WS_VISIBLE)


def child_rect(hwnd: int, parent: int) -> Optional[Rect]:
    """Where the child sits in its parent, as (x, y, w, h) in physical pixels."""
    rect = wt.RECT()
    if not _u32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    _u32.MapWindowPoints(None, parent, ctypes.byref(rect), 2)
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def place_child(hwnd: int, rect: Rect) -> None:
    _u32.SetWindowPos(hwnd, None, *rect, _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_ASYNCWINDOWPOS)
