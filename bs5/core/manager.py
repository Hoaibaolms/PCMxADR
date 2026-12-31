"""Central ImapManager orchestrating active scheme controls, input dispatch, schemes, and mouse capture."""

from __future__ import annotations

import json
import pathlib
import threading
from dataclasses import asdict
from typing import Any, Callable, Collection, Dict, List, Optional, Tuple

from bs5.core.batkey_pan import uses_table
from bs5.core.cfg_schema import (
    PAN_DEFAULT_SX,
    PAN_DEFAULT_SY,
    ConfigRepository,
    get_pan_look_params,
    get_pan_xy_sensitivity,
    set_pan_xy_sensitivity,
)
from bs5.core.controls_runtime import (
    ImapControlBase,
    ViewportMetrics,
    _match_key_event,
    build_runtime_control,
)
from bs5.core.display import DisplaySettings
from bs5.core.graphics import GraphicsSettings
from bs5.core.performance import PerformanceSettings
from bs5.core.raw_input import key_tokens_match
from bs5.core.touch_bridge import TouchAdapter, TouchPointerPool


class ImapManager:
    """High-level BlueStacks keymapping coordinator integrating PCM V9 look & secondary controls."""

    def __init__(
        self,
        repo: Optional[ConfigRepository] = None,
        bridge: Optional[TouchAdapter] = None,
        *,
        enable_os_cursor_lock: bool = True,
        ui_dispatch: Optional[Callable[[Callable[[], None]], None]] = None,
        on_capture_changed: Optional[Callable[[bool], None]] = None,
    ) -> None:
        self._runtime_lock = threading.RLock()
        self.repo = repo or ConfigRepository()
        self.pool = TouchPointerPool(adapter=bridge)
        self.viewport = ViewportMetrics()
        self.enable_os_cursor_lock = enable_os_cursor_lock
        self._ui_dispatch = ui_dispatch
        self._on_capture_changed = on_capture_changed
        self.pcm_engine: Optional[Any] = None

        self.game_controls_enabled: bool = True
        self.overlay_opacity: float = 0.5
        self.controls_for: str = "keyboard"  # "keyboard" | "gamepad"
        self.audio_to_pc: bool = True  # True = play phone audio on the PC; False = keep it on the phone
        self.audio_volume: int = 100  # 0..100 PC audio output volume
        self._audio_volume_dirty: bool = False
        self.force_landscape: bool = False  # True = hold the phone sideways while it is mirrored
        self.window_size: tuple[int, int] = (1023, 588)  # the app's size, kept from its last close
        self.window_maximized: bool = False
        self.performance = PerformanceSettings()
        self.display = DisplaySettings()
        self.graphics = GraphicsSettings()
        self._session_ready: bool = True

        self.is_mouse_captured: bool = False
        self.state_tags: Dict[str, float | bool] = {}
        self.pressed_keys: set[str] = set()
        self.runtimes: List[ImapControlBase] = []
        self._tick_runtimes: List[ImapControlBase] = []
        self._listeners: List[Callable[[], None]] = []
        self._crosshair_listeners: List[Callable[[bool, Optional[Dict[str, Any]]], None]] = []

        self.load_preferences()
        self.reload_active_scheme()

    def set_pcm_engine(self, engine: Optional[Any]) -> None:
        with self._runtime_lock:
            self.pcm_engine = engine
            if engine is not None:
                engine.update_scheme(self.repo.active_scheme)
                self._send_pan_curve()

    def _send_pan_curve(self) -> None:
        if self.pcm_engine is not None:
            self.pcm_engine.set_pan_curve(self.performance.pan_curve, uses_table(self.repo.game))

    def _run_on_ui(self, fn: Callable[[], None]) -> None:
        if self._ui_dispatch is not None and threading.current_thread() is not threading.main_thread():
            self._ui_dispatch(fn)
        else:
            fn()

    @property
    def preferences_path(self) -> pathlib.Path:
        return self.repo.user_cfg_path.with_name("keymap_state.json")

    def load_preferences(self) -> None:
        p = self.preferences_path
        if not p.exists():
            return
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception:
            return
        if "game_controls_enabled" in data:
            self.game_controls_enabled = bool(data["game_controls_enabled"])
        if "overlay_opacity" in data:
            try:
                self.overlay_opacity = max(0.0, min(1.0, float(data["overlay_opacity"])))
            except (TypeError, ValueError):
                pass
        if data.get("controls_for") in ("keyboard", "gamepad"):
            self.controls_for = str(data["controls_for"])
        if "audio_to_pc" in data:
            self.audio_to_pc = bool(data["audio_to_pc"])
        elif "audio_mode" in data:
            self.audio_to_pc = str(data["audio_mode"] or "").strip().lower() != "phone"
        if "audio_volume" in data:
            try:
                self.audio_volume = max(0, min(100, int(round(float(data["audio_volume"])))))
            except (TypeError, ValueError):
                pass
        self.force_landscape = data.get("force_landscape") is True
        try:
            w, h = data["window_size"]
            self.window_size = (int(w), int(h))
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
        self.window_maximized = data.get("window_maximized") is True
        performance, graphics = data.get("performance"), data.get("graphics")
        self.performance = PerformanceSettings.from_json(performance)
        self.display = DisplaySettings.from_json(data.get("display"))
        if isinstance(performance, dict) and isinstance(graphics, dict):
            graphics = {**performance, **graphics}  # where the phone's screen options were saved until 2026-12-28
        self.graphics = GraphicsSettings.from_json(graphics)

    def save_preferences(self) -> None:
        p = self.preferences_path
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "game_controls_enabled": bool(self.game_controls_enabled),
                "overlay_opacity": round(float(self.overlay_opacity), 4),
                "controls_for": self.controls_for,
                "audio_to_pc": bool(self.audio_to_pc),
                "audio_volume": int(self.audio_volume),
                "force_landscape": self.force_landscape,
                "window_size": list(self.window_size),
                "window_maximized": self.window_maximized,
                "performance": asdict(self.performance),
                "display": asdict(self.display),
                "graphics": asdict(self.graphics),
            }
            p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            self._audio_volume_dirty = False
        except OSError:
            pass

    def set_window_state(self, size: tuple[int, int], maximized: bool) -> None:
        if (size, maximized) != (self.window_size, self.window_maximized):
            self.window_size, self.window_maximized = size, maximized
            self.save_preferences()

    @property
    def mirror_settings(self) -> Tuple[PerformanceSettings, DisplaySettings, GraphicsSettings]:
        return self.performance, self.display, self.graphics

    def set_mirror_settings(
        self, performance: PerformanceSettings, display: DisplaySettings, graphics: GraphicsSettings
    ) -> None:
        self.performance, self.display, self.graphics = performance, display, graphics
        self._send_pan_curve()
        self.save_preferences()

    @property
    def has_keymap(self) -> bool:
        """False on the phone's home screen and in every app the user made no keys for."""
        scheme = self.repo.active_scheme
        return bool(scheme and scheme.get("GameControls"))

    @property
    def effective_controls_enabled(self) -> bool:
        return bool(self.game_controls_enabled and self._session_ready and self.has_keymap)

    def set_session_ready(self, ready: bool) -> None:
        """Gate live keymapping without mutating the user's saved Game controls preference."""
        with self._runtime_lock:
            ready_b = bool(ready)
            if ready_b == self._session_ready:
                return
            self._session_ready = ready_b
            if not ready_b:
                self.release_all_active()
            if self.pcm_engine is not None:
                self.pcm_engine.update_geometry(
                    can_capture_look=self.effective_controls_enabled,
                    can_play_keys=self.effective_controls_enabled,
                )
        self.notify_changed()

    def set_game_controls_enabled(self, enabled: bool) -> None:
        with self._runtime_lock:
            self.game_controls_enabled = bool(enabled)
            if not self.game_controls_enabled:
                self.release_all_active()
            if self.pcm_engine is not None:
                self.pcm_engine.update_geometry(
                    can_capture_look=self.effective_controls_enabled,
                    can_play_keys=self.effective_controls_enabled,
                )
            self.save_preferences()
        self.notify_changed()

    def set_overlay_opacity(self, opacity: float) -> None:
        self.overlay_opacity = max(0.0, min(1.0, float(opacity)))
        self.save_preferences()
        self.notify_changed()

    def set_audio_to_pc(self, enabled: bool) -> None:
        enabled_b = bool(enabled)
        with self._runtime_lock:
            if enabled_b == self.audio_to_pc:
                return
            self.audio_to_pc = enabled_b
            self.save_preferences()
        self.notify_changed()

    def set_audio_volume(self, volume: int, *, save: bool = True) -> None:
        vol = max(0, min(100, int(round(volume))))
        changed = False
        with self._runtime_lock:
            if vol != self.audio_volume:
                self.audio_volume = vol
                self._audio_volume_dirty = True
                changed = True
            if save and (changed or self._audio_volume_dirty):
                self.save_preferences()
        if changed:
            self.notify_changed()

    def set_force_landscape(self, on: bool) -> None:
        self.force_landscape = on
        self.save_preferences()

    def set_controls_for(self, mode: str) -> None:
        if mode in ("keyboard", "gamepad"):
            self.controls_for = mode
            self.save_preferences()
            self.notify_changed()

    def set_bridge_adapter(self, adapter: Optional[TouchAdapter]) -> None:
        """Attach or swap the live touch adapter without resetting scheme state."""
        from bs5.core.touch_bridge import NullTouchAdapter

        with self._runtime_lock:
            self.pool.clear_all()
            self.pool.set_adapter(adapter or NullTouchAdapter())

    def add_change_listener(self, cb: Callable[[], None]) -> None:
        if cb not in self._listeners:
            self._listeners.append(cb)

    def notify_changed(self) -> None:
        def _dispatch() -> None:
            for cb in list(self._listeners):
                cb()

        self._run_on_ui(_dispatch)

    def add_crosshair_listener(self, cb: Callable[[bool, Optional[Dict[str, Any]]], None]) -> None:
        if cb not in self._crosshair_listeners:
            self._crosshair_listeners.append(cb)

    def _on_pan_crosshair(self, visible: bool) -> None:
        pan = self.primary_pan_cfg

        def _dispatch() -> None:
            for cb in list(self._crosshair_listeners):
                cb(visible, pan)

        self._run_on_ui(_dispatch)

    def open_game(self, package: str) -> bool:
        """Put this phone app's own keymap in force; False when it already is."""
        with self._runtime_lock:
            if package == self.repo.game:
                return False
            self.repo.open_game(package)
            self._send_pan_curve()
        self.reload_active_scheme()
        return True

    def reload_active_scheme(self) -> None:
        with self._runtime_lock:
            self.release_all_active()
            self.runtimes.clear()
            self._tick_runtimes.clear()
            scheme = self.repo.active_scheme
            if scheme:
                for ctrl in scheme.get("GameControls", []):
                    rt = build_runtime_control(ctrl, self.pool, self.viewport)
                    if rt is not None:
                        self.runtimes.append(rt)
                        if type(rt).tick is not ImapControlBase.tick:
                            self._tick_runtimes.append(rt)
            if self.pcm_engine is not None:
                self.pcm_engine.update_scheme(scheme)
        self.notify_changed()

    @property
    def primary_pan_cfg(self) -> Optional[Dict[str, Any]]:
        scheme = self.repo.active_scheme
        if not scheme:
            return None
        for ctrl in scheme.get("GameControls", []):
            if ctrl.get("Type") == "Pan":
                return ctrl
        return None

    def get_pan_sensitivity(self) -> tuple[float, float]:
        """Return displayed (X_sens, Y_sens) for the Quan sát settings block."""
        pan = self.primary_pan_cfg
        if not pan:
            return PAN_DEFAULT_SX, PAN_DEFAULT_SY
        sx, sy = get_pan_xy_sensitivity(pan)
        return round(sx, 2), round(sy, 2)

    def set_pan_sensitivity(
        self,
        sx: Optional[float] = None,
        sy: Optional[float] = None,
        *,
        mouse_sensitivity_pct: Optional[int] = None,
        save: bool = True,
    ) -> None:
        pan = self.primary_pan_cfg
        if not pan:
            return
        if sx is not None or sy is not None:
            set_pan_xy_sensitivity(pan, sx=sx, sy=sy)
        if mouse_sensitivity_pct is not None:
            pan["MouseSensitivityPct"] = max(0, min(100, mouse_sensitivity_pct))
        if save:
            self.repo.save()
        if self.pcm_engine is not None:
            self.pcm_engine.update_scheme(self.repo.active_scheme)
        self.notify_changed()

    def deactivate_other_exclusive(self, active_ctrl: ImapControlBase) -> None:
        """Deactivate other active controls when an Exclusive control starts."""
        for rt in self.runtimes:
            if rt is not active_ctrl:
                rt.stop(self)

    def set_viewport_geometry(self, width: int, height: int, screen_rect: tuple[int, int, int, int]) -> None:
        self.viewport.width = max(1, width)
        self.viewport.height = max(1, height)
        self.viewport.screen_rect = screen_rect

    def capture_mouse(self, enable: bool) -> None:
        enable_b = bool(enable)
        prev = self.is_mouse_captured
        self.is_mouse_captured = enable_b
        if self.pcm_engine is not None and self.enable_os_cursor_lock:
            self.pcm_engine.set_pcm_cursor_hidden(enable_b)
            self.is_mouse_captured = bool(self.pcm_engine.is_cursor_hidden)
        if self._on_capture_changed is not None and self.is_mouse_captured != prev:
            self._on_capture_changed(self.is_mouse_captured)

    def stabilize_mouse_capture(self) -> None:
        """No-op hook retained for callers; PCM V9 runs cursor parking on PcmLook2ms thread."""
        return None

    def release_all_active(self) -> None:
        with self._runtime_lock:
            self.pressed_keys.clear()
            for rt in self.runtimes:
                rt.stop(self)
            if self.pcm_engine is not None:
                self.pcm_engine.set_pcm_cursor_hidden(False)
                self.pcm_engine.clear_all_inputs()
            self.capture_mouse(False)
            self.pool.clear_all()

    def on_key_event(self, key: str, is_down: bool, *, only_control_types: Optional[Collection[str]] = None) -> bool:
        if not key:
            return False
        with self._runtime_lock:
            if not self.effective_controls_enabled:
                if not is_down:
                    self.pressed_keys.discard(key)
                return False
            if is_down:
                if key in self.pressed_keys:
                    return False
                self.pressed_keys.add(key)
            else:
                self.pressed_keys.discard(key)

            handled = False
            skip_pcm_types = ("Dpad", "Tap") if self.pcm_engine is not None else ()
            for rt in self.runtimes:
                ctype = rt.control_type
                if ctype in skip_pcm_types or (only_control_types is not None and ctype not in only_control_types):
                    continue
                if rt.on_key(key, is_down, self.pressed_keys, self.state_tags, self):
                    handled = True
            if only_control_types is not None and is_down and not handled:
                self.pressed_keys.discard(key)
            return handled

    _CONTROL_KEY_PAIRS: Dict[str, tuple[tuple[str, str], ...]] = {
        "Tap": (("Key", "Key_alt1"),),
        "TapRepeat": (("Key", "Key_alt1"),),
        "AutoFamas": (("Key", "Key_alt1"),),
        "Script": (("Key", "Key_alt1"),),
        "QuickSelectWheel": (("Key", "Key_alt1"),),
        "State": (("Key", "Key_alt1"),),
        "Swipe": (("Key", "Key_alt1"),),
        "LockCursor": (("Key", "Key_alt1"),),
        "SmartScroll": (("KeyQuickSwitch", "KeyQuickSwitch_alt1"),),
        "Zoom": (("KeyIn", "KeyIn_alt1"), ("KeyOut", "KeyOut_alt1")),
        "MouseZoom": (("KeyIn", "KeyIn_alt1"), ("KeyOut", "KeyOut_alt1")),
        "Rotate": (("KeyClock", "KeyClock_alt1"), ("KeyAntiClock", "KeyAntiClock_alt1")),
        "Tilt": (("KeyUp", "KeyUp_alt1"), ("KeyDown", "KeyDown_alt1"), ("KeyLeft", "KeyLeft_alt1"), ("KeyRight", "KeyRight_alt1")),
        "MOBASkill": (("KeyActivate", "KeyActivate_alt1"), ("KeyCancel", "KeyCancel_alt1"), ("KeyAutocastToggle", "KeyAutocastToggle_alt1")),
    }

    def is_key_mapped(self, key: str) -> bool:
        """Return True when ``key`` matches any enabled control binding in the active scheme."""
        tok = str(key or "").strip()
        if not tok:
            return False
        with self._runtime_lock:
            scheme = self.repo.active_scheme
            if not scheme:
                return False
            pressed = self.pressed_keys | {tok}
            for ctrl in scheme.get("GameControls", []):
                if not isinstance(ctrl, dict) or not bool(ctrl.get("EnableMapping", True)):
                    continue
                ctype = str(ctrl.get("Type") or "")
                if ctype == "Pan":
                    toggle = get_pan_look_params(ctrl)["toggle"]
                    if _match_key_event(toggle, str(ctrl.get("KeyStartStop_alt1") or ""), tok, pressed):
                        return True
                elif ctype == "Dpad":
                    for field, default in (("KeyUp", "W"), ("KeyDown", "S"), ("KeyLeft", "A"), ("KeyRight", "D")):
                        spec = str(ctrl.get(field) or default).strip() or default
                        if _match_key_event(spec, str(ctrl.get(f"{field}_alt1") or ""), tok, pressed):
                            return True
                elif ctype == "FreeLook":
                    pairs = (
                        (("Key", "Key_alt1"),)
                        if int(ctrl.get("DeviceType", 1) or 0) == 1
                        else (("KeyUp", "KeyUp_alt1"), ("KeyDown", "KeyDown_alt1"), ("KeyLeft", "KeyLeft_alt1"), ("KeyRight", "KeyRight_alt1"))
                    )
                    if any(_match_key_event(str(ctrl.get(k1) or ""), str(ctrl.get(k2) or ""), tok, pressed) for k1, k2 in pairs):
                        return True
                elif ctype == "MOBADpad":
                    if _match_key_event(str(ctrl.get("KeyMove") or "MouseRButton"), "", tok, pressed):
                        return True
                else:
                    for k1, k2 in self._CONTROL_KEY_PAIRS.get(ctype, ()):
                        if _match_key_event(str(ctrl.get(k1) or ""), str(ctrl.get(k2) or ""), tok, pressed):
                            return True
        return False

    def on_mouse_move_raw(self, dx: int, dy: int, *, apply_os_curve: bool = False) -> bool:
        with self._runtime_lock:
            if not self.effective_controls_enabled:
                return False
            handled = False
            for rt in self.runtimes:
                if rt.on_mouse_delta(dx, dy, self):
                    handled = True
            return handled

    def on_mouse_wheel(self, delta: int) -> bool:
        with self._runtime_lock:
            if not self.effective_controls_enabled:
                return False
            if self.pcm_engine is not None and self.pcm_engine.handle_wheel(delta):
                return True
            handled = False
            for rt in self.runtimes:
                if rt.on_mouse_wheel(delta, self.pressed_keys, self.state_tags, self):
                    handled = True
            return handled

    def on_gamepad_button(self, token: str, is_down: bool) -> bool:
        with self._runtime_lock:
            if not self.effective_controls_enabled:
                return False
            if is_down:
                if token in self.pressed_keys:
                    return False
                self.pressed_keys.add(token)
            else:
                self.pressed_keys.discard(token)
            handled = False
            for rt in self.runtimes:
                if rt.on_key(token, is_down, self.pressed_keys, self.state_tags, self):
                    handled = True
            return handled

    def on_gamepad_stick(self, stick_name: str, sx: float, sy: float) -> bool:
        with self._runtime_lock:
            if not self.effective_controls_enabled:
                return False
            handled = False
            for rt in self.runtimes:
                if rt.on_gamepad_stick(stick_name, sx, sy):
                    handled = True
            return handled

    def tick(self, dt_ms: float = 16.0) -> None:
        with self._runtime_lock:
            if not self.effective_controls_enabled:
                return
            for rt in self._tick_runtimes:
                rt.tick(dt_ms, self.state_tags, self)
