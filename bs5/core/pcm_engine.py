"""PCM camera pan, raw-input parking, WASD joystick, and mapped buttons (1:1 port of MainWindow.Pcm.cs + PcmMotion.cs)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple, Union

from bs5.core.batkey_pan import BatkeyPanCamera
from bs5.core.cfg_schema import get_pan_mouse_sensitivity_pct, is_quick_tap
from bs5.core.diag_log import get_logger
from bs5.core.k7xd_pan import K7xdPanCamera
from bs5.core.raw_input import (
    HWND_MESSAGE,
    MSG,
    MWMO_INPUTAVAILABLE,
    PM_REMOVE,
    QS_ALLINPUT,
    RAWINPUTDEVICE,
    RIDEV_INPUTSINK,
    RIDEV_REMOVE,
    THREAD_PRIORITY_HIGHEST,
    WAIT_OBJECT_0,
    WM_INPUT,
    RawMouseDeltaTracker,
    canonical_key_token,
    clip_cursor_rect,
    elevate_current_thread_priority,
    hide_win32_cursor,
    is_foreground_for_window,
    kernel32,
    key_tokens_match,
    parse_wm_input_lparam,
    release_cursor_clip,
    user32,
)
from bs5.core.spline import PcmPoint
from bs5.core.touch_geometry import compute_content_rect, map_normalized_point
from bs5.core.viewer_touch_session import (
    JOYSTICK_ID,
    LOOK_ID,
    MAPPED_BUTTON_BASE_ID,
    ViewerTouchSession,
)

# Exact constants from PcmProfiles.cs & MainWindow.Pcm.cs
MIN_RADIUS = 0.035
MAX_RADIUS = 0.4
DEFAULT_LOOK_CENTER = PcmPoint(0.7538, 0.5526)
DEFAULT_SENSITIVITY_X = 0.71
DEFAULT_SENSITIVITY_Y = 0.57
MIN_SENSITIVITY = 0.01
MAX_SENSITIVITY = 10.0
SENSITIVITY_STEP = 0.01
PCM_WHEEL_STEP = 120

_LOOK_IDLE_WAIT_MS = 250
_USUAL_SCREEN = (2400, 1080)  # for a phone that does not say

_MOUSE_BUTTON_TOKENS = frozenset(
    {
        "MouseLeft",
        "MouseLButton",
        "MouseRight",
        "MouseRButton",
        "MouseMiddle",
        "MouseMButton",
        "MouseX1",
        "MouseXButton1",
        "MouseX2",
        "MouseXButton2",
        "WheelUp",
        "MouseWheelUp",
        "WheelDown",
        "MouseWheelDown",
    }
)

_LOG = get_logger("bs5.look")


def clamp01(v: float) -> float:
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else float(v))


@dataclass
class PcmLookConfig:
    enabled: bool = True
    toggle: str = "LeftCtrl"
    center_x: float = DEFAULT_LOOK_CENTER.x
    center_y: float = DEFAULT_LOOK_CENTER.y
    sensitivity_x: float = DEFAULT_SENSITIVITY_X
    sensitivity_y: float = DEFAULT_SENSITIVITY_Y
    sensitivity_scale: float = 1.0
    acceleration: bool = False  # only BATKEY's camera knows it

    @property
    def center(self) -> PcmPoint:
        return PcmPoint(self.center_x, self.center_y)


@dataclass
class PcmJoystickConfig:
    enabled: bool = False
    center_x: float = 0.15
    center_y: float = 0.74
    radius: float = 0.14
    key_up: str = "W"
    key_down: str = "S"
    key_left: str = "A"
    key_right: str = "D"
    x_radius_pct: Optional[float] = None


@dataclass(frozen=True, slots=True)
class PcmButtonBinding:
    id: int
    key: str
    key_alt: str
    x: float
    y: float
    tap: bool = False

    def matches(self, token: str) -> bool:
        return key_tokens_match(token, self.key) or key_tokens_match(token, self.key_alt)


def can_bind_key(key: str) -> bool:
    k = (key or "").strip()
    if not k:
        return False
    return k not in ("System", "Escape")


def is_look_center(center: PcmPoint) -> bool:
    return 0.0 < float(center.x) < 1.0 and 0.0 < float(center.y) < 1.0


def _normalize_sensitivity(value: float, fallback: float) -> float:
    if not math.isfinite(value) or value <= 0.0:
        return fallback
    return round(max(MIN_SENSITIVITY, min(MAX_SENSITIVITY, float(value))), 2)


def validate_pcm_look(look: PcmLookConfig) -> Optional[str]:
    """Validate Look bounds against PcmProfiles.Validate; returns error message or None."""
    cx = float(look.center_x)
    cy = float(look.center_y)
    sx = float(look.sensitivity_x)
    sy = float(look.sensitivity_y)
    if not (math.isfinite(cx) and math.isfinite(cy) and 0.0 < cx < 1.0 and 0.0 < cy < 1.0):
        return "Đặt nút xoay màn hình trong hình chiếu."
    if (
        not math.isfinite(sx)
        or not math.isfinite(sy)
        or sx < MIN_SENSITIVITY - 1e-6
        or sx > MAX_SENSITIVITY + 1e-6
        or sy < MIN_SENSITIVITY - 1e-6
        or sy > MAX_SENSITIVITY + 1e-6
    ):
        return "Độ nhạy X và Y phải nằm trong khoảng 0,01 đến 10."
    return None


def pcm_motion_joystick(
    center_x: float,
    center_y: float,
    radius: float,
    aspect: float,
    x: int,
    y: int,
) -> Tuple[float, float]:
    """Exact port of PcmMotion.Joystick(center, radius, aspect, x, y)."""
    asp = float(aspect) if aspect > 1e-6 else 1.0
    scale = (float(radius) / math.sqrt(2.0)) if (x != 0 and y != 0) else float(radius)
    return (clamp01(float(center_x) + x * scale / asp), clamp01(float(center_y) + y * scale))


def look_from_pan_cfg(pan_cfg: Optional[Dict]) -> PcmLookConfig:
    """Build PcmLookConfig from a BS5 Pan control dict."""
    if not isinstance(pan_cfg, dict):
        return PcmLookConfig(enabled=False)
    toggle = str(pan_cfg.get("KeyStartStop") or "LeftCtrl").strip() or "LeftCtrl"
    try:
        cx = float(pan_cfg.get("X", DEFAULT_LOOK_CENTER.x * 100.0)) / 100.0
        cy = float(pan_cfg.get("Y", DEFAULT_LOOK_CENTER.y * 100.0)) / 100.0
    except (TypeError, ValueError):
        cx, cy = DEFAULT_LOOK_CENTER.x, DEFAULT_LOOK_CENTER.y
    if not (math.isfinite(cx) and math.isfinite(cy) and 0.0 < cx < 1.0 and 0.0 < cy < 1.0):
        cx, cy = DEFAULT_LOOK_CENTER.x, DEFAULT_LOOK_CENTER.y

    try:
        raw_sx = float(pan_cfg.get("Sensitivity", DEFAULT_SENSITIVITY_X) or DEFAULT_SENSITIVITY_X)
    except (TypeError, ValueError):
        raw_sx = DEFAULT_SENSITIVITY_X
    sx = _normalize_sensitivity(raw_sx, DEFAULT_SENSITIVITY_X)

    if pan_cfg.get("SensitivityY") is not None:
        try:
            raw_sy = float(pan_cfg["SensitivityY"])
        except (TypeError, ValueError):
            raw_sy = DEFAULT_SENSITIVITY_Y
    else:
        try:
            ratio_y = float(pan_cfg.get("SensitivityRatioY", 1.0) or 1.0)
        except (TypeError, ValueError):
            ratio_y = 1.0
        raw_sy = raw_sx * ratio_y
    sy = _normalize_sensitivity(raw_sy, DEFAULT_SENSITIVITY_Y)

    return PcmLookConfig(
        enabled=True,
        toggle=toggle,
        center_x=cx,
        center_y=cy,
        sensitivity_x=sx,
        sensitivity_y=sy,
        sensitivity_scale=get_pan_mouse_sensitivity_pct(pan_cfg) / 100.0,
        acceleration=bool(pan_cfg.get("MouseAcceleration")),
    )


def joystick_and_buttons_from_scheme(
    scheme: Optional[Dict],
    aspect: float = 16.0 / 9.0,
) -> Tuple[PcmJoystickConfig, List[PcmButtonBinding]]:
    """Extract primary Dpad joystick and mapped Tap bindings from an active BS5 scheme."""
    joy = PcmJoystickConfig(enabled=False)
    buttons: List[PcmButtonBinding] = []
    if not isinstance(scheme, dict):
        return joy, buttons

    asp = float(aspect) if aspect > 1e-6 else (16.0 / 9.0)
    next_id = MAPPED_BUTTON_BASE_ID
    for ctrl in scheme.get("GameControls", []):
        if not isinstance(ctrl, dict):
            continue
        if not bool(ctrl.get("EnableMapping", True)):
            continue
        ctype = str(ctrl.get("Type") or "")
        if ctype == "Dpad" and not joy.enabled:
            xr_pct = float(ctrl.get("XRadius", 8.0) or 8.0)
            radius = max(MIN_RADIUS, min(MAX_RADIUS, (xr_pct / 100.0) * asp))
            joy = PcmJoystickConfig(
                enabled=True,
                center_x=clamp01(float(ctrl.get("X", 15.0) or 15.0) / 100.0),
                center_y=clamp01(float(ctrl.get("Y", 74.0) or 74.0) / 100.0),
                radius=radius,
                key_up=str(ctrl.get("KeyUp") or "W").strip() or "W",
                key_down=str(ctrl.get("KeyDown") or "S").strip() or "S",
                key_left=str(ctrl.get("KeyLeft") or "A").strip() or "A",
                key_right=str(ctrl.get("KeyRight") or "D").strip() or "D",
                x_radius_pct=xr_pct,
            )
        elif ctype == "Tap":
            key = str(ctrl.get("Key") or "").strip()
            alt = str(ctrl.get("Key_alt1") or "").strip()
            if not key and not alt:
                continue
            buttons.append(
                PcmButtonBinding(
                    id=next_id,
                    key=key,
                    key_alt=alt,
                    x=clamp01(float(ctrl.get("X", 50.0) or 50.0) / 100.0),
                    y=clamp01(float(ctrl.get("Y", 50.0) or 50.0) / 100.0),
                    tap=is_quick_tap(ctrl),
                )
            )
            next_id += 1
    return joy, buttons


@dataclass
class PcmRuntimeGeometry:
    main_hwnd: int = 0
    preview_hwnd: int = 0
    preview_origin_x: int = 0
    preview_origin_y: int = 0
    preview_width: int = 0
    preview_height: int = 0
    video_width: int = 0
    video_height: int = 0
    turns: int = 0
    density_dpi: int = 0
    can_capture_look: bool = False
    can_play_keys: bool = False
    stream_handle: int = 0


def _get_cursor_pos() -> Optional[Tuple[int, int]]:
    if user32 is None:
        return None
    pt = wt.POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        return (int(pt.x), int(pt.y))
    return None


def _set_cursor_pos(x: int, y: int) -> bool:
    if user32 is None:
        return False
    return bool(user32.SetCursorPos(int(x), int(y)))


def _park_pcm_cursor(anchor: Tuple[int, int]) -> bool:
    return clip_cursor_rect(anchor[0], anchor[1], anchor[0] + 1, anchor[1] + 1)


class _Win32StopSignal:
    """Ref-counted manual-reset Win32 event shared cleanly between stopper and raw-input thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._refs = 1
        self.handle: int = 0
        if kernel32 is not None:
            try:
                self.handle = int(kernel32.CreateEventW(None, True, False, None) or 0)
            except Exception:
                self.handle = 0

    def add_worker_ref(self) -> None:
        with self._lock:
            self._refs += 1

    def set(self) -> None:
        with self._lock:
            h = self.handle
        if h and kernel32 is not None:
            try:
                kernel32.SetEvent(wt.HANDLE(h))
            except Exception:
                pass

    def release(self) -> None:
        close_handle = 0
        with self._lock:
            self._refs -= 1
            if self._refs <= 0 and self.handle:
                close_handle = self.handle
                self.handle = 0
        if close_handle and kernel32 is not None:
            try:
                kernel32.CloseHandle(wt.HANDLE(close_handle))
            except Exception:
                pass


class PcmLookEngine:
    """Port 1:1 of PCM MainWindow.Pcm.cs camera pan & input engine."""

    def __init__(
        self,
        session: Optional[ViewerTouchSession] = None,
        *,
        on_cursor_hidden_changed: Optional[Callable[[bool], None]] = None,
        start_threads: bool = True,
    ) -> None:
        self._session = session
        self._on_cursor_hidden_changed = on_cursor_hidden_changed
        self._start_threads = bool(start_threads)

        self._cfg_lock = threading.RLock()
        self._look = PcmLookConfig(enabled=False)
        self._pan_curve = "k7xd"
        self._free_fire = True
        self._joystick = PcmJoystickConfig(enabled=False)
        self._buttons: List[PcmButtonBinding] = []
        self._bindings: Dict[str, List[Tuple[int, Tuple[float, float]]]] = {}
        self._tap_ids: frozenset[int] = frozenset()
        self._geometry = PcmRuntimeGeometry()

        self._motion_gate = threading.Lock()
        self._raw_tracker = RawMouseDeltaTracker()
        self._pan: Union[K7xdPanCamera, BatkeyPanCamera, None] = None
        self._pan_turns: int = 0
        self._pan_generation: int = 0
        self._pan_label: str = ""
        self._pan_started: float = 0.0
        self._pan_retouches: int = 0
        self._pcm_anchor_px: Optional[Tuple[int, int]] = None

        self._pcm_cursor_hidden: bool = False
        self._pcm_look_session_gen: int = 0
        self._look_stop: Optional[_Win32StopSignal] = None
        self._look_thread: Optional[threading.Thread] = None

        self._input_lock = threading.Lock()
        self._pcm_generation: int = -1
        self._held_keys: set[str] = set()
        self._held_button_ids: Dict[str, List[int]] = {}
        self._joystick_down: bool = False
        self._joystick_gen: int = 0
        self._joystick_pos: Tuple[float, float] = (0.0, 0.0)
        self._wheel_remainder: int = 0

    def _rebuild_bindings_locked(self) -> None:
        turns = int(self._geometry.turns)
        bindings: Dict[str, List[Tuple[int, Tuple[float, float]]]] = {}
        for btn in self._buttons:
            pt = map_normalized_point(clamp01(btn.x), clamp01(btn.y), turns)
            seen_toks: set[str] = set()
            for raw_tok in (btn.key, btn.key_alt):
                canon = canonical_key_token(raw_tok)
                if not canon or canon in seen_toks:
                    continue
                seen_toks.add(canon)
                bucket = bindings.setdefault(canon, [])
                pair = (btn.id, pt)
                if pair not in bucket:
                    bucket.append(pair)
        self._bindings = bindings
        self._tap_ids = frozenset(b.id for b in self._buttons if b.tap)

    def _lookup_bindings_locked(self, token: str) -> List[Tuple[int, Tuple[float, float]]]:
        canon = canonical_key_token(token)
        if not canon:
            return []
        return list(self._bindings.get(canon, ()))

    def _sync_input_generation_locked(self, generation: int) -> None:
        if self._pcm_generation == generation:
            return
        self._pcm_generation = generation
        self._wheel_remainder = 0
        self._held_keys.clear()
        self._held_button_ids.clear()
        self._joystick_down = False
        self._joystick_gen = 0
        self._joystick_pos = (0.0, 0.0)

    @property
    def is_cursor_hidden(self) -> bool:
        return self._pcm_cursor_hidden

    @property
    def look_config(self) -> PcmLookConfig:
        with self._cfg_lock:
            return self._look

    @property
    def joystick_config(self) -> PcmJoystickConfig:
        with self._cfg_lock:
            return self._joystick

    def attach_session(self, session: Optional[ViewerTouchSession]) -> None:
        self._session = session

    def start(self) -> None:
        """Retained for lifecycle callers; raw-input thread starts only while cursor is hidden."""
        return None

    def stop(self) -> None:
        self.set_pcm_cursor_hidden(False)
        self.clear_all_inputs()

    def update_scheme(self, scheme: Optional[Dict]) -> None:
        with self._cfg_lock:
            vw = self._geometry.video_width
            vh = self._geometry.video_height
            aspect = (float(vw) / float(vh)) if (vw > 0 and vh > 0) else (16.0 / 9.0)
            pan_cfg = None
            if isinstance(scheme, dict):
                for ctrl in scheme.get("GameControls", []):
                    if isinstance(ctrl, dict) and str(ctrl.get("Type") or "") == "Pan" and bool(ctrl.get("EnableMapping", True)):
                        pan_cfg = ctrl
                        break
            self._look = look_from_pan_cfg(pan_cfg)
            self._joystick, self._buttons = joystick_and_buttons_from_scheme(scheme, aspect=aspect)
            self._rebuild_bindings_locked()
            disable_cursor = not self._look.enabled
        if disable_cursor and self._pcm_cursor_hidden:
            self.set_pcm_cursor_hidden(False)

    def update_look_config(self, look: PcmLookConfig) -> None:
        with self._cfg_lock:
            self._look = look
            self._rebuild_bindings_locked()
            disable_cursor = not look.enabled
        if disable_cursor and self._pcm_cursor_hidden:
            self.set_pcm_cursor_hidden(False)

    def update_geometry(
        self,
        *,
        main_hwnd: Optional[int] = None,
        preview_hwnd: Optional[int] = None,
        preview_origin_x: Optional[int] = None,
        preview_origin_y: Optional[int] = None,
        preview_width: Optional[int] = None,
        preview_height: Optional[int] = None,
        video_width: Optional[int] = None,
        video_height: Optional[int] = None,
        turns: Optional[int] = None,
        density_dpi: Optional[int] = None,
        can_capture_look: Optional[bool] = None,
        can_play_keys: Optional[bool] = None,
        stream_handle: Optional[int] = None,
    ) -> None:
        disable_cursor = False
        with self._cfg_lock:
            g = self._geometry
            prev_turns = int(g.turns)
            if main_hwnd is not None:
                g.main_hwnd = int(main_hwnd)
            if preview_hwnd is not None:
                g.preview_hwnd = int(preview_hwnd)
            if preview_origin_x is not None:
                g.preview_origin_x = int(preview_origin_x)
            if preview_origin_y is not None:
                g.preview_origin_y = int(preview_origin_y)
            if preview_width is not None:
                g.preview_width = int(preview_width)
            if preview_height is not None:
                g.preview_height = int(preview_height)
            if video_width is not None:
                g.video_width = int(video_width)
            if video_height is not None:
                g.video_height = int(video_height)
            if turns is not None:
                g.turns = int(turns) % 4
                if int(g.turns) != prev_turns:
                    self._rebuild_bindings_locked()
            if density_dpi is not None:
                g.density_dpi = int(density_dpi)
            if can_capture_look is not None:
                g.can_capture_look = bool(can_capture_look)
            if can_play_keys is not None:
                g.can_play_keys = bool(can_play_keys)
            if stream_handle is not None:
                g.stream_handle = int(stream_handle)
            if not g.can_capture_look or g.preview_width <= 0 or g.preview_height <= 0:
                disable_cursor = True
            turns_cur = g.turns
            vw, vh = g.video_width, g.video_height
            aspect = (float(vw) / float(vh)) if (vw > 0 and vh > 0) else (16.0 / 9.0)
        if self._session is not None:
            self._session.set_display_metrics(turns=turns_cur, aspect=aspect)
        if disable_cursor and self._pcm_cursor_hidden:
            self.set_pcm_cursor_hidden(False)

    def set_pan_curve(self, curve: str, free_fire: bool = True) -> None:
        """One of spline.PAN_CURVES, and whether the game is Free Fire; both count from the next time the mouse locks."""
        with self._cfg_lock:
            self._pan_curve = curve
            self._free_fire = free_fire

    def refresh_preview_metrics_from_hwnd(self, hwnd: int) -> None:
        if user32 is None or not hwnd:
            return
        try:
            rc = wt.RECT()
            if not user32.GetClientRect(wt.HWND(int(hwnd)), ctypes.byref(rc)):
                return
            pt = wt.POINT(0, 0)
            if not user32.ClientToScreen(wt.HWND(int(hwnd)), ctypes.byref(pt)):
                return
            self.update_geometry(
                preview_hwnd=int(hwnd),
                preview_origin_x=int(pt.x),
                preview_origin_y=int(pt.y),
                preview_width=max(0, int(rc.right - rc.left)),
                preview_height=max(0, int(rc.bottom - rc.top)),
            )
        except Exception:
            pass

    def map_point(self, nx: float, ny: float) -> Tuple[float, float]:
        with self._cfg_lock:
            turns = self._geometry.turns
        return map_normalized_point(clamp01(nx), clamp01(ny), turns)

    def _compute_anchor_px(self) -> Optional[Tuple[int, int]]:
        with self._cfg_lock:
            g = self._geometry
            ox, oy = int(g.preview_origin_x), int(g.preview_origin_y)
            pw, ph = int(g.preview_width), int(g.preview_height)
            vw, vh = int(g.video_width), int(g.video_height)
        if pw <= 0 or ph <= 0:
            return None
        vx, vy, cw, ch = compute_content_rect(pw, ph, vw, vh)
        if cw <= 0 or ch <= 0:
            return None
        left = int(math.floor(vx))
        top = int(math.floor(vy))
        bw = max(1, int(math.ceil(vx + cw)) - left)
        bh = max(1, int(math.ceil(vy + ch)) - top)
        return (ox + int(round(left + bw / 2.0)), oy + int(round(top + bh / 2.0)))

    def _emit_cursor_hidden_changed(self, hidden: bool) -> None:
        cb = self._on_cursor_hidden_changed
        if cb is not None:
            try:
                cb(bool(hidden))
            except Exception:
                pass

    def _stop_pcm_pan(self) -> None:
        with self._motion_gate:
            pan = self._pan
            turns = self._pan_turns
            generation = self._pan_generation
            self._pan = None
            self._pcm_anchor_px = None
            self._raw_tracker.reset()
        if pan is not None:
            _LOG.info(
                "PCM look ended after %.0f s | %s retouches=%d",
                time.monotonic() - self._pan_started,
                self._pan_label,
                self._pan_retouches,
            )
        if pan is not None and self._session is not None:
            self._session.enqueue(
                LOOK_ID, "up", map_normalized_point(pan.position.x, pan.position.y, turns), generation
            )

    def _release_mapped_mouse_buttons(self) -> None:
        for tok in ("MouseLButton", "MouseLeft", "MouseRButton", "MouseRight"):
            self.handle_mouse_button(tok, False)

    def _stop_look_thread(self) -> None:
        stop_signal = self._look_stop
        thread = self._look_thread
        self._look_stop = None
        self._look_thread = None
        if stop_signal is not None:
            stop_signal.set()
            if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
                thread.join(timeout=0.5)
            stop_signal.release()

    def set_pcm_cursor_hidden(self, hidden: bool, *, skip_cursor_ops: bool = False) -> bool:
        """Lock or free the mouse for the round pan control (1:1 port of SetPcmCursorHidden)."""
        with self._cfg_lock:
            look = self._look
            look_ok = look.enabled
            geom_ok = (
                self._geometry.can_capture_look
                and self._geometry.preview_width > 0
                and self._geometry.preview_height > 0
            )
            main_hwnd = int(self._geometry.main_hwnd)
            turns = int(self._geometry.turns)
            screen_w, screen_h = self._geometry.video_width, self._geometry.video_height
            dpi = self._geometry.density_dpi
            curve = self._pan_curve
            free_fire = self._free_fire
        if turns % 2 == 1:
            screen_w, screen_h = screen_h, screen_w
        session = self._session

        if not hidden or not look_ok or not geom_ok:
            was_hidden = self._pcm_cursor_hidden
            self._pcm_look_session_gen += 1
            self._pcm_cursor_hidden = False
            self._stop_look_thread()
            if not skip_cursor_ops:
                release_cursor_clip()
            self._release_mapped_mouse_buttons()
            self._stop_pcm_pan()
            # The window puts its own pointer back. This also runs whenever the keys are let go, so never set one here.
            if was_hidden:
                self._emit_cursor_hidden_changed(False)
            return False

        if self._pcm_cursor_hidden:
            return True
        if session is None or not session.is_ready:
            return False
        anchor = self._compute_anchor_px()
        if anchor is None:
            return False

        if not skip_cursor_ops:
            if not _set_cursor_pos(anchor[0], anchor[1]):
                self.set_pcm_cursor_hidden(False, skip_cursor_ops=skip_cursor_ops)
                return False
            hide_win32_cursor()
            settled = _get_cursor_pos()
            if settled is not None and abs(settled[0] - anchor[0]) <= 4 and abs(settled[1] - anchor[1]) <= 4:
                anchor = settled
            _park_pcm_cursor(anchor)

        eff_sx = float(look.sensitivity_x) * float(look.sensitivity_scale)
        eff_sy = float(look.sensitivity_y) * float(look.sensitivity_scale)
        screen = (screen_w or _USUAL_SCREEN[0], screen_h or _USUAL_SCREEN[1])
        batkey = curve == "batkey"
        pan: Union[K7xdPanCamera, BatkeyPanCamera]
        if batkey:
            pan = BatkeyPanCamera(
                look.center, eff_sx, eff_sy, *screen, dpi or BatkeyPanCamera.DEFAULT_DPI,
                free_fire=free_fire, acceleration=look.acceleration,
            )  # fmt: skip
        else:
            pan = K7xdPanCamera(look.center, eff_sx, eff_sy, *screen, dpi or K7xdPanCamera.DEFAULT_DPI)
        session.set_look_paced(batkey)
        generation = session.input_generation
        with self._motion_gate:
            self._raw_tracker.reset()
            self._pan = pan
            self._pan_label = f"{curve} screen={screen_w}x{screen_h} dpi={dpi} sens={eff_sx:.3f}/{eff_sy:.3f}"
            self._pan_started = time.monotonic()
            self._pan_retouches = 0
            self._pan_turns = turns
            self._pan_generation = generation
            self._pcm_anchor_px = anchor

        # ImapRtPan::start: the pan finger touches the control's center as soon as the mouse locks.
        session.enqueue(LOOK_ID, "down", map_normalized_point(pan.position.x, pan.position.y, turns), generation)

        self._pcm_look_session_gen += 1
        session_gen = self._pcm_look_session_gen
        self._pcm_cursor_hidden = True
        if self._start_threads:
            stop_signal = _Win32StopSignal()
            stop_signal.add_worker_ref()
            self._look_stop = stop_signal
            thread = threading.Thread(
                target=self._run_pcm_look_loop,
                args=(main_hwnd, session, session_gen, anchor, stop_signal),
                name="PcmPanRawInput",
                daemon=True,
            )
            self._look_thread = thread
            thread.start()
        self._emit_cursor_hidden_changed(True)
        return True

    def feed_pcm_mouse(self, dx: float, dy: float) -> bool:
        """Feed one relative mouse report to the active pan, as the raw input thread does."""
        session, gen = self._session, self._pcm_look_session_gen
        return session is not None and self._move_pcm_pan(session, gen, dx, dy) and self._flush_pcm_pan(session, gen)

    def _move_pcm_pan(self, touch: ViewerTouchSession, session_gen: int, dx: float, dy: float) -> bool:
        """Take one raw mouse packet; False once the touch link is gone. K7XD's camera first gathers some."""
        with self._motion_gate:
            pan = self._pan
            if pan is None or session_gen != self._pcm_look_session_gen:
                return True
            if isinstance(pan, K7xdPanCamera):
                pan.gather(dx, dy, time.perf_counter_ns())
                return True
            pan.move(dx, dy)
            return self._send_pan_locked(touch, pan)

    def _flush_pcm_pan(self, touch: ViewerTouchSession, session_gen: int, *, at_once: bool = False) -> bool:
        """Move K7XD's camera by the packets it gathered, if their time has come; False once the touch link is gone."""
        with self._motion_gate:
            pan = self._pan
            if not isinstance(pan, K7xdPanCamera) or session_gen != self._pcm_look_session_gen:
                return True
            moved = pan.flush() if at_once else pan.flush_due(time.perf_counter_ns())
            return self._send_pan_locked(touch, pan) if moved else True

    def _send_pan_locked(self, touch: ViewerTouchSession, pan: Union[K7xdPanCamera, BatkeyPanCamera]) -> bool:
        turns, generation = self._pan_turns, self._pan_generation
        if not touch.is_ready or touch.input_generation != generation:
            return False
        if not touch.enqueue(LOOK_ID, "move", map_normalized_point(pan.position.x, pan.position.y, turns), generation):
            # The pan finger was not down (all contacts busy at lock, or released elsewhere): touch again. K7XD does so
            # where the finger would be by now, BATKEY at the center.
            if isinstance(pan, BatkeyPanCamera):
                pan.reanchor()
            if touch.enqueue(LOOK_ID, "down", map_normalized_point(pan.position.x, pan.position.y, turns), generation):
                self._pan_retouches += 1
        return True

    def _look_wait_ms(self) -> int:
        with self._motion_gate:
            due = self._pan.wait_ms(time.perf_counter_ns()) if isinstance(self._pan, K7xdPanCamera) else None
        return _LOOK_IDLE_WAIT_MS if due is None else due

    def _run_pcm_look_loop(
        self,
        main_hwnd: int,
        touch: ViewerTouchSession,
        session_gen: int,
        anchor: Tuple[int, int],
        stop_signal: _Win32StopSignal,
    ) -> None:
        elevate_current_thread_priority(THREAD_PRIORITY_HIGHEST)
        msg_hwnd = 0
        raw_registered = False
        try:
            if user32 is not None:
                try:
                    msg_hwnd = int(
                        user32.CreateWindowExW(0, "STATIC", "", 0, 0, 0, 0, 0, wt.HWND(HWND_MESSAGE), 0, 0, 0) or 0
                    )
                    if msg_hwnd:
                        rid = RAWINPUTDEVICE(1, 2, RIDEV_INPUTSINK, wt.HWND(msg_hwnd))
                        raw_registered = bool(
                            user32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(RAWINPUTDEVICE))
                        )
                except Exception:
                    raw_registered = False

            if not raw_registered or not stop_signal.handle or user32 is None:
                _LOG.warning("PCM raw input unavailable (msg_hwnd=%s registered=%s)", bool(msg_hwnd), raw_registered)
                if self._pcm_cursor_hidden and session_gen == self._pcm_look_session_gen:
                    self.set_pcm_cursor_hidden(False)
                return

            handles = (wt.HANDLE * 1)(wt.HANDLE(stop_signal.handle))
            next_park_check = 0.0
            msg = MSG()
            while session_gen == self._pcm_look_session_gen:
                rc = user32.MsgWaitForMultipleObjectsEx(
                    1, handles, self._look_wait_ms(), QS_ALLINPUT, MWMO_INPUTAVAILABLE
                )
                if rc == WAIT_OBJECT_0:
                    break
                linked = True
                while linked and user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    if (
                        msg.message == WM_INPUT
                        and int(msg.hwnd or 0) == msg_hwnd
                        and is_foreground_for_window(main_hwnd)
                    ):
                        sample = parse_wm_input_lparam(msg.lParam)
                        if sample is not None:
                            with self._motion_gate:
                                dx, dy = self._raw_tracker.translate_raw(
                                    sample.h_device, sample.us_flags, sample.dx, sample.dy
                                )
                            if dx != 0.0 or dy != 0.0:
                                linked = self._move_pcm_pan(touch, session_gen, dx, dy)
                    user32.DispatchMessageW(ctypes.byref(msg))
                if not linked or not self._flush_pcm_pan(touch, session_gen):
                    if self._pcm_cursor_hidden and session_gen == self._pcm_look_session_gen:
                        self.set_pcm_cursor_hidden(False)
                    return

                now = time.monotonic()
                # Windows may drop the clip (a dialog, a desktop switch); park the pointer at the center again.
                if now >= next_park_check and is_foreground_for_window(main_hwnd):
                    next_park_check = now + 0.05
                    parked = _get_cursor_pos()
                    if parked is not None and (
                        abs(parked[0] - anchor[0]) > 1 or abs(parked[1] - anchor[1]) > 1
                    ):
                        _set_cursor_pos(anchor[0], anchor[1])
                        _park_pcm_cursor(anchor)
        finally:
            if raw_registered and user32 is not None:
                try:
                    rid = RAWINPUTDEVICE(1, 2, RIDEV_REMOVE, None)
                    user32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(RAWINPUTDEVICE))
                except Exception:
                    pass
            if msg_hwnd and user32 is not None:
                try:
                    user32.DestroyWindow(wt.HWND(msg_hwnd))
                except Exception:
                    pass
            stop_signal.release()

    def _update_pcm_joystick(self, session: ViewerTouchSession, joy: PcmJoystickConfig, aspect: float, x: int, y: int) -> None:
        gen = session.input_generation
        if gen != self._joystick_gen:
            self._joystick_gen = gen
            self._joystick_down = False
        elif self._joystick_down and not session.has_contact(JOYSTICK_ID):
            self._joystick_down = False

        if x == 0 and y == 0:
            if self._joystick_down:
                session.enqueue(JOYSTICK_ID, "up", self._joystick_pos, gen)
                self._joystick_down = False
            return

        with self._cfg_lock:
            turns = self._geometry.turns
        session.set_display_metrics(turns=turns, aspect=aspect)

        if not self._joystick_down:
            center = self.map_point(joy.center_x, joy.center_y)
            if not session.enqueue(JOYSTICK_ID, "down", center, gen):
                return
            self._joystick_down = True
            self._joystick_pos = center

        raw_tx, raw_ty = pcm_motion_joystick(joy.center_x, joy.center_y, joy.radius, aspect, x, y)
        target = self.map_point(raw_tx, raw_ty)
        if target != self._joystick_pos and session.enqueue(JOYSTICK_ID, "move", target, gen):
            self._joystick_pos = target

    def play_pcm_input(self, key_token: str, is_down: bool, *, is_repeat: bool = False) -> bool:
        token = str(key_token or "").strip()
        if not token:
            return False
        is_mouse = token in _MOUSE_BUTTON_TOKENS
        if is_down and not self._pcm_cursor_hidden and token in ("MouseLeft", "MouseLButton", "MouseRight", "MouseRButton"):
            return False
        if token == "Escape" and is_down:
            if not is_repeat and self._pcm_cursor_hidden:
                self.set_pcm_cursor_hidden(False)
                return True
            return False

        with self._cfg_lock:
            look = self._look
            joy = self._joystick
            g = self._geometry
            can_play = g.can_play_keys
            vw, vh = g.video_width, g.video_height
            aspect = (float(vw) / float(vh)) if (vw > 0 and vh > 0) else (16.0 / 9.0)
            matched_points = self._lookup_bindings_locked(token)

        is_toggle = (not is_mouse) and look.enabled and key_tokens_match(token, look.toggle)
        is_dir = joy.enabled and (
            key_tokens_match(token, joy.key_up)
            or key_tokens_match(token, joy.key_down)
            or key_tokens_match(token, joy.key_left)
            or key_tokens_match(token, joy.key_right)
        )
        if not is_toggle and not is_dir and not matched_points:
            return False

        session = self._session
        if not can_play or session is None or not session.is_ready:
            return True

        gen = session.input_generation
        norm_key = canonical_key_token(token) or token.lower()
        with self._input_lock:
            self._sync_input_generation_locked(gen)
            if not is_mouse:
                if is_down:
                    if is_repeat or norm_key in self._held_keys:
                        return True
                    self._held_keys.add(norm_key)
                else:
                    if norm_key not in self._held_keys:
                        return True
                    self._held_keys.discard(norm_key)

            if is_toggle:
                toggle_now = bool(is_down)
                cur_hidden = self._pcm_cursor_hidden
            else:
                toggle_now = False
                cur_hidden = False

            if is_dir:
                def _held(k: str) -> bool:
                    return any(key_tokens_match(held, k) for held in self._held_keys)

                jx = (1 if _held(joy.key_right) else 0) - (1 if _held(joy.key_left) else 0)
                jy = (1 if _held(joy.key_down) else 0) - (1 if _held(joy.key_up) else 0)
            else:
                jx = jy = 0

        if is_toggle:
            if toggle_now:
                self.set_pcm_cursor_hidden(not cur_hidden)
            return True

        if is_dir:
            with self._input_lock:
                self._update_pcm_joystick(session, joy, aspect, jx, jy)
            return True

        if matched_points:
            for tap in (False, True):
                spots = [spot for spot in matched_points if (spot[0] in self._tap_ids) == tap]
                session.enqueue_mapped_buttons(spots, is_down, gen, tap=tap)
            with self._input_lock:
                if is_down:
                    self._held_button_ids[norm_key] = [pid for pid, _ in matched_points]
                else:
                    self._held_button_ids.pop(norm_key, None)
            return True
        return False

    def handle_mouse_button(self, button_token: str, is_down: bool) -> bool:
        if self._pcm_cursor_hidden and self._session is not None:
            # As in K7XD, the camera is where the mouse is before a shot goes off.
            self._flush_pcm_pan(self._session, self._pcm_look_session_gen, at_once=True)
        return self.play_pcm_input(button_token, is_down, is_repeat=False)

    def handle_wheel(self, delta: int) -> bool:
        if delta == 0:
            return False
        probe_token = "WheelUp" if delta > 0 else "WheelDown"
        with self._cfg_lock:
            has_wheel_binding = bool(self._lookup_bindings_locked(probe_token))
        if not has_wheel_binding:
            with self._input_lock:
                self._wheel_remainder = 0
            return False
        with self._input_lock:
            self._wheel_remainder += int(delta)
            pending_notches: List[str] = []
            while abs(self._wheel_remainder) >= PCM_WHEEL_STEP:
                token = "WheelUp" if self._wheel_remainder > 0 else "WheelDown"
                self._wheel_remainder -= PCM_WHEEL_STEP if self._wheel_remainder > 0 else -PCM_WHEEL_STEP
                pending_notches.append(token)
        handled = False
        for token in pending_notches:
            if self.play_pcm_input(token, True) and self.play_pcm_input(token, False):
                handled = True
        return handled

    def clear_all_inputs(self) -> None:
        self.set_pcm_cursor_hidden(False)
        session = self._session
        with self._input_lock:
            self._wheel_remainder = 0
            self._held_keys.clear()
            self._joystick_down = False
            self._joystick_gen = 0
            self._joystick_pos = (0.0, 0.0)
            self._held_button_ids.clear()
        if session is not None:
            session.cancel_pointer()
