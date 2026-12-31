"""Win32 Raw Input, key token helpers, and XInput gamepad poller.

Matches PCM MainWindow.Pcm.cs, NativePreviewHost.cs, and
RawMouseDeltaTracker.cs (MsgWaitForMultipleObjectsEx + WM_INPUT raw pan loop,
1x1 ClipCursor anchor parking, HWND client geometry).
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt


user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
try:
    _winmm = ctypes.windll.winmm
except Exception:
    _winmm = None
try:
    _imm32 = ctypes.windll.imm32
    _imm32.ImmAssociateContextEx.argtypes = [wt.HWND, wt.HANDLE, wt.DWORD]
    _imm32.ImmAssociateContextEx.restype = wt.BOOL
except Exception:
    _imm32 = None

_IACE_DEFAULT = 0x0010

_HIGH_RES_TIMER_LOCK = threading.Lock()
_HIGH_RES_TIMER_REF = 0


def acquire_high_res_timer() -> None:
    """Request 1ms Windows multimedia timer resolution while active (refcounted)."""
    global _HIGH_RES_TIMER_REF
    if _winmm is None:
        return
    with _HIGH_RES_TIMER_LOCK:
        if _HIGH_RES_TIMER_REF == 0:
            try:
                _winmm.timeBeginPeriod(1)
            except Exception:
                return
        _HIGH_RES_TIMER_REF += 1


def release_high_res_timer() -> None:
    """Release a prior 1ms Windows multimedia timer request."""
    global _HIGH_RES_TIMER_REF
    if _winmm is None:
        return
    with _HIGH_RES_TIMER_LOCK:
        if _HIGH_RES_TIMER_REF <= 0:
            return
        _HIGH_RES_TIMER_REF -= 1
        if _HIGH_RES_TIMER_REF == 0:
            try:
                _winmm.timeEndPeriod(1)
            except Exception:
                pass


ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002


def set_stream_execution_state(active: bool) -> None:
    """Keep system, display, and USB host controllers awake on the GUI thread while streaming."""
    if kernel32 is None:
        return
    flags = (ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED) if active else ES_CONTINUOUS
    try:
        kernel32.SetThreadExecutionState(wt.DWORD(flags))
    except Exception:
        pass


def set_window_ime_enabled(hwnd: int, enabled: bool) -> bool:
    """Enable or disable Windows IME composition on hwnd (mirrors WPF InputMethod.SetIsInputMethodEnabled)."""
    if _imm32 is None or not hwnd:
        return False
    try:
        return bool(
            _imm32.ImmAssociateContextEx(
                wt.HWND(int(hwnd)),
                None,
                wt.DWORD(_IACE_DEFAULT if enabled else 0),
            )
        )
    except Exception:
        return False

WM_INPUT = 0x00FF
WM_QUIT = 0x0012
WM_SETCURSOR = 0x0020
HTCLIENT = 1
WM_MOUSEWHEEL = 0x020A
WM_APP_CAPTURE = 0x8001
RIM_INPUT = 0
RIM_TYPEMOUSE = 0
RIM_TYPEKEYBOARD = 1
RID_INPUT = 0x10000003
RIDEV_REMOVE = 0x00000001
RIDEV_INPUTSINK = 0x00000100

MOUSE_MOVE_RELATIVE = 0x0000
MOUSE_MOVE_ABSOLUTE = 0x0001
MOUSE_VIRTUAL_DESKTOP = 0x0002

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
HWND_MESSAGE = -3
PM_REMOVE = 0x0001
THREAD_PRIORITY_ABOVE_NORMAL = 1
THREAD_PRIORITY_HIGHEST = 2
CREATE_WAITABLE_TIMER_HIGH_RESOLUTION = 0x00000002
TIMER_ALL_ACCESS = 0x001F0003
TIMER_MODIFY_STATE_SYNCHRONIZE = 0x00100002
WAIT_OBJECT_0 = 0x00000000
QS_ALLINPUT = 0x04FF
MWMO_INPUTAVAILABLE = 0x0004
IDC_ARROW = 32512
GA_ROOTOWNER = 3

RI_MOUSE_LEFT_BUTTON_DOWN = 0x0001
RI_MOUSE_LEFT_BUTTON_UP = 0x0002
RI_MOUSE_RIGHT_BUTTON_DOWN = 0x0004
RI_MOUSE_RIGHT_BUTTON_UP = 0x0008
RI_MOUSE_MIDDLE_BUTTON_DOWN = 0x0010
RI_MOUSE_MIDDLE_BUTTON_UP = 0x0020
RI_MOUSE_BUTTON_4_DOWN = 0x0040
RI_MOUSE_BUTTON_4_UP = 0x0080
RI_MOUSE_BUTTON_5_DOWN = 0x0100
RI_MOUSE_BUTTON_5_UP = 0x0200
RI_MOUSE_WHEEL = 0x0400

RI_KEY_MAKE = 0x0000
RI_KEY_BREAK = 0x0001
RI_KEY_E0 = 0x0002
RI_KEY_E1 = 0x0004
KEYBOARD_OVERRUN_MAKE_CODE = 0x00FF


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [
        ("usUsagePage", wt.USHORT),
        ("usUsage", wt.USHORT),
        ("dwFlags", wt.DWORD),
        ("hwndTarget", wt.HWND),
    ]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [
        ("dwType", wt.DWORD),
        ("dwSize", wt.DWORD),
        ("hDevice", wt.HANDLE),
        ("wParam", wt.WPARAM),
    ]


class _RAWMOUSE_BUTTONS(ctypes.Structure):
    _fields_ = [
        ("usButtonFlags", wt.USHORT),
        ("usButtonData", wt.USHORT),
    ]


class _RAWMOUSE_UNION(ctypes.Union):
    _anonymous_ = ("buttons",)
    _fields_ = [
        ("ulButtons", wt.ULONG),
        ("buttons", _RAWMOUSE_BUTTONS),
    ]


class RAWMOUSE(ctypes.Structure):
    _anonymous_ = ("_u",)
    _fields_ = [
        ("usFlags", wt.USHORT),
        ("usPadding", wt.USHORT),
        ("_u", _RAWMOUSE_UNION),
        ("ulRawButtons", wt.ULONG),
        ("lLastX", wt.LONG),
        ("lLastY", wt.LONG),
        ("ulExtraInformation", wt.ULONG),
    ]


class RAWKEYBOARD(ctypes.Structure):
    _fields_ = [
        ("MakeCode", wt.USHORT),
        ("Flags", wt.USHORT),
        ("Reserved", wt.USHORT),
        ("VKey", wt.USHORT),
        ("Message", wt.UINT),
        ("ExtraInformation", wt.ULONG),
    ]


class _RAWINPUT_DATA(ctypes.Union):
    _fields_ = [
        ("mouse", RAWMOUSE),
        ("keyboard", RAWKEYBOARD),
    ]


class RAWINPUT(ctypes.Structure):
    _fields_ = [
        ("header", RAWINPUTHEADER),
        ("data", _RAWINPUT_DATA),
    ]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wt.HWND),
        ("message", wt.UINT),
        ("wParam", wt.WPARAM),
        ("lParam", wt.LPARAM),
        ("time", wt.DWORD),
        ("pt", wt.POINT),
    ]


user32.GetRawInputData.argtypes = [wt.HANDLE, wt.UINT, ctypes.c_void_p, ctypes.POINTER(wt.UINT), wt.UINT]
user32.GetRawInputData.restype = wt.UINT
user32.GetRawInputBuffer.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.UINT), wt.UINT]
user32.GetRawInputBuffer.restype = wt.UINT
user32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), wt.UINT, wt.UINT]
user32.RegisterRawInputDevices.restype = wt.BOOL
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.SetCursorPos.restype = wt.BOOL
user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
user32.GetCursorPos.restype = wt.BOOL
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wt.HWND
user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
user32.GetAncestor.restype = wt.HWND
user32.ClipCursor.argtypes = [ctypes.POINTER(wt.RECT)]
user32.ClipCursor.restype = wt.BOOL
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD
kernel32.GetCurrentProcessId.argtypes = []
kernel32.GetCurrentProcessId.restype = wt.DWORD
user32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
user32.ClientToScreen.restype = wt.BOOL
user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.GetClientRect.restype = wt.BOOL
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.MapVirtualKeyW.argtypes = [wt.UINT, wt.UINT]
user32.MapVirtualKeyW.restype = wt.UINT
user32.SetCursor.argtypes = [wt.HANDLE]
user32.SetCursor.restype = wt.HANDLE
user32.GetCursor.argtypes = []
user32.GetCursor.restype = wt.HANDLE
user32.LoadCursorW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
user32.LoadCursorW.restype = wt.HANDLE
user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
user32.CreateWindowExW.restype = wt.HWND
user32.DestroyWindow.argtypes = [wt.HWND]
user32.DestroyWindow.restype = wt.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), wt.HWND, wt.UINT, wt.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.PeekMessageW.argtypes = [ctypes.POINTER(MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
user32.PeekMessageW.restype = wt.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
user32.TranslateMessage.restype = wt.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
user32.DispatchMessageW.restype = ctypes.c_ssize_t
user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostMessageW.restype = wt.BOOL
user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostThreadMessageW.restype = wt.BOOL
user32.MsgWaitForMultipleObjectsEx.argtypes = [wt.DWORD, ctypes.POINTER(wt.HANDLE), wt.DWORD, wt.DWORD, wt.DWORD]
user32.MsgWaitForMultipleObjectsEx.restype = wt.DWORD
kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wt.DWORD
kernel32.GetCurrentThread.argtypes = []
kernel32.GetCurrentThread.restype = wt.HANDLE
kernel32.SetThreadPriority.argtypes = [wt.HANDLE, ctypes.c_int]
kernel32.SetThreadPriority.restype = wt.BOOL
kernel32.CreateWaitableTimerExW.argtypes = [ctypes.c_void_p, wt.LPCWSTR, wt.DWORD, wt.DWORD]
kernel32.CreateWaitableTimerExW.restype = wt.HANDLE
kernel32.SetWaitableTimer.argtypes = [
    wt.HANDLE, ctypes.POINTER(ctypes.c_longlong), wt.LONG, ctypes.c_void_p, ctypes.c_void_p, wt.BOOL
]
kernel32.SetWaitableTimer.restype = wt.BOOL
kernel32.CancelWaitableTimer.argtypes = [wt.HANDLE]
kernel32.CancelWaitableTimer.restype = wt.BOOL
kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR]
kernel32.CreateEventW.restype = wt.HANDLE
kernel32.SetEvent.argtypes = [wt.HANDLE]
kernel32.SetEvent.restype = wt.BOOL
kernel32.ResetEvent.argtypes = [wt.HANDLE]
kernel32.ResetEvent.restype = wt.BOOL
kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
kernel32.WaitForSingleObject.restype = wt.DWORD
kernel32.WaitForMultipleObjects.argtypes = [wt.DWORD, ctypes.POINTER(wt.HANDLE), wt.BOOL, wt.DWORD]
kernel32.WaitForMultipleObjects.restype = wt.DWORD
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.CloseHandle.restype = wt.BOOL


# Canonical Win32 VK -> BlueStacks key token map (mirrors 0x1405d0e15..0x1405d11e3 & KmmUtils)
VK_TO_BS_KEY: Dict[int, str] = {
    0x08: "Backspace",
    0x09: "Tab",
    0x0D: "Enter",
    0x10: "Shift",
    0xA0: "Shift",
    0xA1: "Shift",
    0x11: "Ctrl",
    0xA2: "Ctrl",
    0xA3: "Ctrl",
    0x12: "Alt",
    0xA4: "Alt",
    0xA5: "Alt",
    0x14: "CapsLock",
    0x1B: "Escape",
    0x20: "Space",
    0x21: "PageUp",
    0x22: "PageDown",
    0x23: "End",
    0x24: "Home",
    0x25: "Left",
    0x26: "Up",
    0x27: "Right",
    0x28: "Down",
    0x2D: "Insert",
    0x2E: "Delete",
    0xBA: "Semicolon",
    0xBB: "Equal",
    0xBC: "Comma",
    0xBD: "Minus",
    0xBE: "Period",
    0xBF: "Slash",
    0xC0: "Oem3",
    0xDB: "BracketLeft",
    0xDC: "Backslash",
    0xDD: "BracketRight",
    0xDE: "Apostrophe",
}
for _c in range(0x30, 0x3A):
    VK_TO_BS_KEY[_c] = chr(_c)
for _c in range(0x41, 0x5B):
    VK_TO_BS_KEY[_c] = chr(_c)
for _i in range(1, 13):
    VK_TO_BS_KEY[0x6F + _i] = f"F{_i}"
for _i in range(0, 10):
    VK_TO_BS_KEY[0x60 + _i] = f"NUM{_i}"


QT_KEY_TO_BS_KEY: Dict[int, str] = {
    Qt.Key.Key_Backspace: "Backspace",
    Qt.Key.Key_Tab: "Tab",
    Qt.Key.Key_Backtab: "Tab",
    Qt.Key.Key_Return: "Enter",
    Qt.Key.Key_Enter: "Enter",
    Qt.Key.Key_Shift: "Shift",
    Qt.Key.Key_Control: "Ctrl",
    Qt.Key.Key_Alt: "Alt",
    Qt.Key.Key_AltGr: "Alt",
    Qt.Key.Key_Escape: "Escape",
    Qt.Key.Key_Space: "Space",
    Qt.Key.Key_PageUp: "PageUp",
    Qt.Key.Key_PageDown: "PageDown",
    Qt.Key.Key_End: "End",
    Qt.Key.Key_Home: "Home",
    Qt.Key.Key_Left: "Left",
    Qt.Key.Key_Up: "Up",
    Qt.Key.Key_Right: "Right",
    Qt.Key.Key_Down: "Down",
    Qt.Key.Key_Insert: "Insert",
    Qt.Key.Key_Delete: "Delete",
    Qt.Key.Key_QuoteLeft: "Oem3",
    Qt.Key.Key_AsciiTilde: "Oem3",
    Qt.Key.Key_Minus: "Minus",
    Qt.Key.Key_Equal: "Equal",
    Qt.Key.Key_BracketLeft: "BracketLeft",
    Qt.Key.Key_BracketRight: "BracketRight",
    Qt.Key.Key_Backslash: "Backslash",
    Qt.Key.Key_Semicolon: "Semicolon",
    Qt.Key.Key_Apostrophe: "Apostrophe",
    Qt.Key.Key_Comma: "Comma",
    Qt.Key.Key_Period: "Period",
    Qt.Key.Key_Slash: "Slash",
}
for _i in range(1, 13):
    QT_KEY_TO_BS_KEY[int(Qt.Key.Key_F1) + _i - 1] = f"F{_i}"
for _c in range(ord("0"), ord("9") + 1):
    QT_KEY_TO_BS_KEY[_c] = chr(_c)
for _c in range(ord("A"), ord("Z") + 1):
    QT_KEY_TO_BS_KEY[_c] = chr(_c)


DISPLAY_KEY_ALIASES: Dict[str, str] = {
    "MouseLButton": "Left Click",
    "MouseRButton": "Right click",
    "MouseMButton": "Middle Click",
    "MouseXButton1": "X button1",
    "MouseXButton2": "X button2",
    "MouseWheelUp": "Wheel Up",
    "MouseWheelDown": "Wheel Down",
    "LeftStick": "L-Stick",
    "RightStick": "R-Stick",
    "GamepadLeftThumb": "L3",
    "GamepadRightThumb": "R3",
    "GamepadLeftShoulder": "LB",
    "GamepadRightShoulder": "RB",
    "GamepadLTrigger": "LT",
    "GamepadRTrigger": "RT",
    "GamepadA": "A",
    "GamepadB": "B",
    "GamepadX": "X",
    "GamepadY": "Y",
    "GamepadDpadUp": "D-Up",
    "GamepadDpadDown": "D-Down",
    "GamepadDpadLeft": "D-Left",
    "GamepadDpadRight": "D-Right",
    "Oem3": "~",
}


def vk_to_bs_key(vk: int) -> str:
    return VK_TO_BS_KEY.get(vk, "")


def scancode_to_vk(scan_code: int) -> int:
    """Resolve hardware scan code to Win32 virtual key (bypasses Unikey/IME VK_PROCESSKEY)."""
    sc = int(scan_code or 0) & 0xFFFF
    if sc <= 0:
        return 0
    try:
        vk = int(user32.MapVirtualKeyW(sc if sc <= 0xFF else (0xE000 | (sc & 0xFF)), 3) or 0)
        if not vk and sc > 0xFF:
            vk = int(user32.MapVirtualKeyW(sc & 0xFF, 3) or 0)
        return vk
    except Exception:
        return 0


def resolve_qt_key_token(
    key: int,
    text: str = "",
    native_vk: int = 0,
    native_scan_code: int = 0,
) -> str:
    """Resolve Qt key events reliably across Vietnamese/IME (Unikey), Shift, and Numpad."""
    vk = int(native_vk or 0)
    sc = int(native_scan_code or 0)
    qt_token = QT_KEY_TO_BS_KEY.get(key, "")
    if qt_token in MODIFIER_KEYS:
        return qt_token
    if vk and vk not in (0xE5, 0xE7):
        tok = VK_TO_BS_KEY.get(vk, "")
        if tok:
            return tok
    if sc:
        mapped_vk = scancode_to_vk(sc)
        if mapped_vk:
            tok = VK_TO_BS_KEY.get(mapped_vk, "")
            if tok:
                return tok
    return qt_key_to_bs_key(key, text)


def qt_key_to_bs_key(key: int, text: str = "") -> str:
    if key in QT_KEY_TO_BS_KEY:
        return QT_KEY_TO_BS_KEY[key]
    up = (text or "").upper()
    if len(up) == 1 and ("A" <= up <= "Z" or "0" <= up <= "9"):
        return up
    return ""


MODIFIER_KEYS = ("Ctrl", "Shift", "Alt")
_MODIFIER_ALIASES = {
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "leftctrl": "Ctrl",
    "rightctrl": "Ctrl",
    "lcontrolkey": "Ctrl",
    "rcontrolkey": "Ctrl",
    "shift": "Shift",
    "leftshift": "Shift",
    "rightshift": "Shift",
    "lshiftkey": "Shift",
    "rshiftkey": "Shift",
    "alt": "Alt",
    "altgr": "Alt",
    "leftalt": "Alt",
    "rightalt": "Alt",
    "lmenu": "Alt",
    "rmenu": "Alt",
}
_MOUSE_TOKEN_ALIASES = {
    "mouseleft": "mouselbutton",
    "mouselbutton": "mouselbutton",
    "mouseright": "mouserbutton",
    "mouserbutton": "mouserbutton",
    "mousemiddle": "mousembutton",
    "mousembutton": "mousembutton",
    "mousex1": "mousexbutton1",
    "mousexbutton1": "mousexbutton1",
    "mousex2": "mousexbutton2",
    "mousexbutton2": "mousexbutton2",
    "wheelup": "mousewheelup",
    "mousewheelup": "mousewheelup",
    "wheeldown": "mousewheeldown",
    "mousewheeldown": "mousewheeldown",
}


def normalize_bs_key(name: str) -> str:
    token = (name or "").strip()
    return _MODIFIER_ALIASES.get(token.lower(), token)


def canonical_key_token(token: str) -> str:
    """Normalize key and mouse tokens into a case-folded lookup key."""
    norm = normalize_bs_key(token).lower()
    if not norm:
        return ""
    norm = _MOUSE_TOKEN_ALIASES.get(norm, norm)
    if norm in ("oem3", "backquote", "oemtilde", "~"):
        return "oem3"
    return norm


def key_tokens_match(event_token: str, configured_token: str) -> bool:
    a = canonical_key_token(event_token)
    return bool(a and a == canonical_key_token(configured_token))


def format_key_display(key_name: str) -> str:
    if not key_name:
        return ""
    if "+" in key_name:
        parts = [format_key_display(p.strip()) for p in key_name.split("+") if p.strip()]
        return " + ".join(parts)
    key_name = normalize_bs_key(key_name)
    return DISPLAY_KEY_ALIASES.get(key_name, key_name)


@dataclass(slots=True)
class RawMouseDelta:
    dx: int
    dy: int
    wheel_delta: int
    button_flags: int
    is_relative: bool
    h_device: int = 0
    us_flags: int = 0


@dataclass(slots=True)
class RawKeyboardEvent:
    make_code: int
    flags: int
    vkey: int
    message: int
    h_device: int
    is_down: bool
    is_e0: bool
    token: str
    phys_id: Tuple[str, int]


def resolve_raw_keyboard_token(vkey: int, make_code: int, flags: int) -> str:
    """Resolve a Win32 RAWKEYBOARD event into a canonical BS5 key token."""
    vk = int(vkey or 0) & 0xFFFF
    mc = int(make_code or 0) & 0xFFFF
    fl = int(flags or 0) & 0xFFFF
    if vk == 0xFF or mc == KEYBOARD_OVERRUN_MAKE_CODE or (fl & RI_KEY_E1):
        return ""
    tok = VK_TO_BS_KEY.get(vk, "")
    if tok:
        return tok
    if mc > 0:
        is_e0 = (fl & RI_KEY_E0) != 0
        sc = (0xE000 | (mc & 0xFF)) if is_e0 else (mc & 0xFF)
        mapped_vk = scancode_to_vk(sc)
        if mapped_vk:
            return VK_TO_BS_KEY.get(mapped_vk, "")
    return ""


def decode_raw_keyboard(
    make_code: int,
    flags: int,
    vkey: int,
    message: int,
    h_device: int,
) -> Optional[RawKeyboardEvent]:
    """Decode a RAWKEYBOARD packet, filtering out synthetic SendInput packets (hDevice == 0)."""
    dev = int(h_device or 0)
    if not dev:
        return None
    token = resolve_raw_keyboard_token(vkey, make_code, flags)
    if not token:
        return None
    mc = int(make_code or 0) & 0xFFFF
    fl = int(flags or 0) & 0xFFFF
    vk = int(vkey or 0) & 0xFFFF
    is_down = (fl & RI_KEY_BREAK) == 0
    is_e0 = (fl & RI_KEY_E0) != 0
    phys_id: Tuple[str, int] = (
        ("raw", (0xE000 | (mc & 0xFF)) if is_e0 else (mc & 0xFF))
        if mc > 0
        else ("raw_vk", vk)
    )
    return RawKeyboardEvent(
        make_code=mc,
        flags=fl,
        vkey=vk,
        message=int(message or 0),
        h_device=dev,
        is_down=is_down,
        is_e0=is_e0,
        token=token,
        phys_id=phys_id,
    )


def register_raw_keyboard(hwnd: int, enabled: bool) -> bool:
    """Register or unregister foreground-only Win32 Raw Input keyboard delivery for hwnd."""
    if user32 is None:
        return False
    if enabled:
        target = int(hwnd or 0)
        if not target:
            return False
        rid = RAWINPUTDEVICE(1, 6, 0, wt.HWND(target))
    else:
        rid = RAWINPUTDEVICE(1, 6, RIDEV_REMOVE, None)
    try:
        return bool(user32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(RAWINPUTDEVICE)))
    except Exception:
        return False


class RawMouseDeltaTracker:
    """Exact port of PCM RawMouseDeltaTracker.cs (relative counts or float pixel deltas)."""

    def __init__(self) -> None:
        self._absolute: Optional[Tuple[int, bool, int, int, int, int]] = None

    def reset(self) -> None:
        self._absolute = None

    def translate_raw(
        self,
        h_device: int,
        us_flags: int,
        x: int,
        y: int,
        screen_width: Optional[int] = None,
        screen_height: Optional[int] = None,
    ) -> Tuple[float, float]:
        flags = int(us_flags)
        if (flags & MOUSE_MOVE_ABSOLUTE) == 0:
            self.reset()
            return float(x), float(y)
        virtual = (flags & MOUSE_VIRTUAL_DESKTOP) != 0
        width = (
            int(screen_width)
            if screen_width is not None
            else int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN if virtual else SM_CXSCREEN))
        )
        height = (
            int(screen_height)
            if screen_height is not None
            else int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN if virtual else SM_CYSCREEN))
        )
        dev = int(h_device or 0)
        ix = int(x)
        iy = int(y)
        prev = self._absolute
        self._absolute = (dev, virtual, width, height, ix, iy)
        if ix < 0 or ix > 65535 or iy < 0 or iy > 65535 or width <= 1 or height <= 1:
            self.reset()
            return 0.0, 0.0
        if prev is None or prev[:4] != (dev, virtual, width, height):
            return 0.0, 0.0
        return (
            (ix - prev[4]) * (width - 1.0) / 65535.0,
            (iy - prev[5]) * (height - 1.0) / 65535.0,
        )

    def translate(self, raw_or_device, us_flags: Optional[int] = None, x: Optional[int] = None, y: Optional[int] = None) -> Tuple[float, float]:
        if isinstance(raw_or_device, RawMouseDelta):
            return self.translate_raw(raw_or_device.h_device, raw_or_device.us_flags, raw_or_device.dx, raw_or_device.dy)
        return self.translate_raw(int(raw_or_device or 0), int(us_flags or 0), int(x or 0), int(y or 0))


def client_point_to_screen(hwnd: int, lx: int = 0, ly: int = 0) -> Optional[Tuple[int, int]]:
    """Convert HWND client coordinates into physical Win32 screen coordinates."""
    if not hwnd:
        return None
    pt = wt.POINT(int(lx), int(ly))
    if user32.ClientToScreen(wt.HWND(int(hwnd)), ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return None


def get_client_size(hwnd: int) -> Tuple[int, int]:
    """Return Win32 physical pixel (width, height) of an HWND's client area."""
    if not hwnd:
        return 0, 0
    rc = wt.RECT()
    if user32.GetClientRect(wt.HWND(int(hwnd)), ctypes.byref(rc)):
        return max(0, int(rc.right - rc.left)), max(0, int(rc.bottom - rc.top))
    return 0, 0


def hide_win32_cursor() -> None:
    user32.SetCursor(None)


def is_app_pointer_lost() -> bool:
    """Whether Windows shows its own arrow, or no pointer at all, instead of the one Qt set."""
    shown = user32.GetCursor()
    return not shown or shown == user32.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW))


def clip_cursor_rect(left: int, top: int, right: int, bottom: int) -> bool:
    """Confine OS cursor inside a physical screen rectangle while mouse look is active."""
    if user32 is None or right <= left or bottom <= top:
        return False
    try:
        rc = wt.RECT(int(left), int(top), int(right), int(bottom))
        return bool(user32.ClipCursor(ctypes.byref(rc)))
    except Exception:
        return False


def release_cursor_clip() -> None:
    """Release any prior Win32 ClipCursor confinement."""
    if user32 is None:
        return
    try:
        user32.ClipCursor(None)
    except Exception:
        pass


def is_foreground_for_window(main_hwnd: int) -> bool:
    """Return True if main_hwnd (or a child/owned window rooted at main_hwnd) is foreground."""
    if user32 is None or main_hwnd == 0:
        return True
    try:
        fg = int(user32.GetForegroundWindow() or 0)
        if fg == 0:
            return False
        if fg == main_hwnd:
            return True
        root = int(user32.GetAncestor(wt.HWND(fg), GA_ROOTOWNER) or 0)
        return root == main_hwnd
    except Exception:
        return False


_THREAD_LOCAL_RAW_BUF = threading.local()


def elevate_current_thread_priority(priority: int = THREAD_PRIORITY_ABOVE_NORMAL) -> None:
    """Best-effort thread priority elevation for latency-sensitive input/touch loops."""
    try:
        kernel32.SetThreadPriority(kernel32.GetCurrentThread(), int(priority))
    except Exception:
        pass


def _get_raw_input_buf():
    buf = getattr(_THREAD_LOCAL_RAW_BUF, "buf", None)
    if buf is None:
        raw_size = ctypes.sizeof(RAWINPUT)
        buf = (ctypes.c_uint64 * max(32, (raw_size + 7) // 8))()
        _THREAD_LOCAL_RAW_BUF.buf = buf
    return buf


def parse_wm_input_lparam(lparam: int) -> Optional[RawMouseDelta]:
    """Decode a Win32 WM_INPUT LPARAM into RawMouseDelta via GetRawInputData."""
    header_size = ctypes.sizeof(RAWINPUTHEADER)
    buf = _get_raw_input_buf()
    buf_bytes = ctypes.sizeof(buf)
    size = wt.UINT(buf_bytes)
    handle = ctypes.c_void_p(int(lparam) & 0xFFFFFFFFFFFFFFFF)
    written = user32.GetRawInputData(handle, RID_INPUT, buf, ctypes.byref(size), header_size)
    if written == 0xFFFFFFFF or written < header_size:
        return None
    raw = ctypes.cast(buf, ctypes.POINTER(RAWINPUT)).contents
    if raw.header.dwType != RIM_TYPEMOUSE:
        return None
    m = raw.data.mouse
    wheel = 0
    if m.usButtonFlags & RI_MOUSE_WHEEL:
        raw_w = m.usButtonData
        wheel = raw_w - 65536 if raw_w >= 32768 else raw_w
    return RawMouseDelta(
        dx=int(m.lLastX),
        dy=int(m.lLastY),
        wheel_delta=wheel,
        button_flags=int(m.usButtonFlags),
        is_relative=(m.usFlags & MOUSE_MOVE_ABSOLUTE) == 0,
        h_device=int(raw.header.hDevice or 0),
        us_flags=int(m.usFlags),
    )


def parse_wm_input_keyboard_lparam(lparam: int) -> Optional[RawKeyboardEvent]:
    """Decode a Win32 WM_INPUT LPARAM into RawKeyboardEvent via GetRawInputData."""
    header_size = ctypes.sizeof(RAWINPUTHEADER)
    buf = _get_raw_input_buf()
    buf_bytes = ctypes.sizeof(buf)
    size = wt.UINT(buf_bytes)
    handle = ctypes.c_void_p(int(lparam) & 0xFFFFFFFFFFFFFFFF)
    written = user32.GetRawInputData(handle, RID_INPUT, buf, ctypes.byref(size), header_size)
    if written == 0xFFFFFFFF or written < header_size:
        return None
    raw = ctypes.cast(buf, ctypes.POINTER(RAWINPUT)).contents
    if raw.header.dwType != RIM_TYPEKEYBOARD:
        return None
    kb = raw.data.keyboard
    return decode_raw_keyboard(
        kb.MakeCode,
        kb.Flags,
        kb.VKey,
        kb.Message,
        int(raw.header.hDevice or 0),
    )


def drain_raw_mouse_buffer(
    callback: Callable[[int, int, int, int, int], None],
    *,
    foreground_only: bool = True,
) -> None:
    """Drain buffered mouse Raw Input packets (mirrors MainWindow.Pcm.cs GetRawInputBuffer loop).

    Calls ``callback(h_device, us_flags, button_flags, lLastX, lLastY)`` per mouse packet.
    """
    header_size = ctypes.sizeof(RAWINPUTHEADER)
    raw_stride = ctypes.sizeof(RAWINPUT)
    buf = (RAWINPUT * 16)()
    buf_bytes = ctypes.sizeof(buf)
    base_addr = ctypes.addressof(buf)
    while True:
        size = wt.UINT(buf_bytes)
        count = int(user32.GetRawInputBuffer(buf, ctypes.byref(size), header_size))
        if count <= 0 or count == 0xFFFFFFFF:
            break
        offset = 0
        for _ in range(count):
            if offset + header_size > buf_bytes:
                break
            ptr = ctypes.c_void_p(base_addr + offset)
            pkt = ctypes.cast(ptr, ctypes.POINTER(RAWINPUT)).contents
            pkt_size = int(pkt.header.dwSize)
            if pkt_size < header_size or offset + pkt_size > buf_bytes:
                break
            if (
                pkt.header.dwType == RIM_TYPEMOUSE
                and offset + raw_stride <= buf_bytes
                and (not foreground_only or (int(pkt.header.wParam) & 0xFF) == RIM_INPUT)
            ):
                m = pkt.data.mouse
                callback(
                    int(pkt.header.hDevice or 0),
                    int(m.usFlags),
                    int(m.usButtonFlags),
                    int(m.lLastX),
                    int(m.lLastY),
                )
            offset += (pkt_size + 7) & ~7


# ---- XInput Gamepad Poller ----
class _XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", wt.WORD),
        ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX", wt.SHORT),
        ("sThumbLY", wt.SHORT),
        ("sThumbRX", wt.SHORT),
        ("sThumbRY", wt.SHORT),
    ]


class _XINPUT_STATE(ctypes.Structure):
    _fields_ = [
        ("dwPacketNumber", wt.DWORD),
        ("Gamepad", _XINPUT_GAMEPAD),
    ]


_XINPUT_BUTTON_MAP: List[Tuple[int, str]] = [
    (0x0001, "GamepadDpadUp"),
    (0x0002, "GamepadDpadDown"),
    (0x0004, "GamepadDpadLeft"),
    (0x0008, "GamepadDpadRight"),
    (0x0010, "GamepadStart"),
    (0x0020, "GamepadBack"),
    (0x0040, "GamepadLeftThumb"),
    (0x0080, "GamepadRightThumb"),
    (0x0100, "GamepadLeftShoulder"),
    (0x0200, "GamepadRightShoulder"),
    (0x1000, "GamepadA"),
    (0x2000, "GamepadB"),
    (0x4000, "GamepadX"),
    (0x8000, "GamepadY"),
]


class XInputPoller:
    """Background 125Hz XInput controller poller yielding BlueStacks Gamepad* tokens & Left/RightStick axes."""

    def __init__(
        self,
        on_button: Callable[[str, bool], None],
        on_stick: Callable[[str, float, float], None],
    ) -> None:
        self._on_button = on_button
        self._on_stick = on_stick
        self._dll = self._load_xinput()
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._prev_buttons: int = 0
        self._prev_lt: bool = False
        self._prev_rt: bool = False
        self._prev_lx: float = 0.0
        self._prev_ly: float = 0.0
        self._prev_rx: float = 0.0
        self._prev_ry: float = 0.0

    @staticmethod
    def _load_xinput():
        for name in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
            try:
                dll = ctypes.WinDLL(name)
                dll.XInputGetState.argtypes = [wt.DWORD, ctypes.POINTER(_XINPUT_STATE)]
                dll.XInputGetState.restype = wt.DWORD
                return dll
            except OSError:
                continue
        return None

    def start(self) -> None:
        if self._dll is None or self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="BS5-XInputPoller", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def _loop(self) -> None:
        state = _XINPUT_STATE()
        while self._running:
            res = self._dll.XInputGetState(0, ctypes.byref(state))
            if res == 0:
                gp = state.Gamepad
                btns = int(gp.wButtons)
                diff = btns ^ self._prev_buttons
                if diff:
                    for mask, tok in _XINPUT_BUTTON_MAP:
                        if diff & mask:
                            self._on_button(tok, bool(btns & mask))
                    self._prev_buttons = btns
                lt = gp.bLeftTrigger > 60
                if lt != self._prev_lt:
                    self._prev_lt = lt
                    self._on_button("GamepadLTrigger", lt)
                rt = gp.bRightTrigger > 60
                if rt != self._prev_rt:
                    self._prev_rt = rt
                    self._on_button("GamepadRTrigger", rt)

                lx, ly = self._norm_stick(gp.sThumbLX, gp.sThumbLY, 7849)
                if (lx, ly) != (self._prev_lx, self._prev_ly):
                    self._prev_lx, self._prev_ly = lx, ly
                    self._on_stick("LeftStick", lx, -ly)  # Up on Y is negative screen Y
                rx, ry = self._norm_stick(gp.sThumbRX, gp.sThumbRY, 8689)
                if (rx, ry) != (self._prev_rx, self._prev_ry):
                    self._prev_rx, self._prev_ry = rx, ry
                    self._on_stick("RightStick", rx, -ry)
            time.sleep(0.008)

    @staticmethod
    def _norm_stick(x: int, y: int, deadzone: int) -> Tuple[float, float]:
        mag = (x * x + y * y) ** 0.5
        if mag <= deadzone or mag == 0.0:
            return 0.0, 0.0
        scale = min(1.0, (mag - deadzone) / (32767.0 - deadzone))
        return (x / mag) * scale, (y / mag) * scale
