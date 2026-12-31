"""Runtime implementations of secondary BlueStacks ImapRt* keymapping controls.

Note: Pan (Quan sát), primary Dpad WASD, Tap bindings, and mouse wheel are driven
by the 2ms PCM V9 engine (bs5.core.pcm_engine) + ViewerTouchSession. This module keeps:
- ImapRtFreeLook (mouse & keyboard modes)
- ImapRtDpad (gamepad stick fallback)
- ImapRtTap, ImapRtTapRepeat, ImapRtAutoFamas, ImapRtSwipe, ImapRtZoom, ImapRtTilt, ImapRtMOBADpad,
  ImapRtMOBASkill, ImapRtRotate, ImapRtEdgeScroll, ImapRtScroll, ImapRtMouseZoom,
  ImapRtScript, QuickSelectWheel, SmartScroll, LockCursor.
"""

from __future__ import annotations

from collections import deque
import math
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from bs5.core.cfg_schema import get_auto_famas_speed, get_tap_repeat_count
from bs5.core.expr import eval_condition, eval_expr
from bs5.core.raw_input import key_tokens_match
from bs5.core.touch_bridge import TouchPointerPool, clamp_pct


class ViewportMetrics:
    """Tracks central viewport pixel dimensions and screen-space bounding rectangle."""

    def __init__(self, width: int = 1280, height: int = 720, screen_rect: Tuple[int, int, int, int] = (0, 0, 1280, 720)) -> None:
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        self.screen_rect = screen_rect  # (left, top, right, bottom)
        self.cursor_x_pct: float = 50.0
        self.cursor_y_pct: float = 50.0


def _split_combo(spec: str) -> List[str]:
    if not spec:
        return []
    return [part.strip() for part in spec.split("+") if part.strip()]


def _match_key_event(spec: str, alt_spec: str, key: str, pressed_keys: set[str]) -> bool:
    for candidate in (spec, alt_spec):
        parts = _split_combo(candidate)
        if parts and key_tokens_match(key, parts[-1]):
            if all(any(key_tokens_match(p, mod) for p in pressed_keys) for mod in parts[:-1]):
                return True
    return False


def _match_any_token(spec: str, alt_spec: str, key: str) -> bool:
    for candidate in (spec, alt_spec):
        parts = _split_combo(candidate)
        if parts and key_tokens_match(key, parts[-1]):
            return True
    return False


class ImapControlBase:
    """Common base mirroring ImapRt (condition evaluation, exclusive flag, coordinates)."""

    def __init__(self, cfg: Dict[str, Any], pool: TouchPointerPool, viewport: ViewportMetrics) -> None:
        self.cfg = cfg
        self.pool = pool
        self.viewport = viewport
        self.control_type: str = cfg.get("Type", "")
        self.tweaks: int = int(cfg.get("Tweaks", 0) or 0)
        self.exclusive: bool = bool(cfg.get("Exclusive", False))
        self.exclusive_delay_ms: int = int(cfg.get("ExclusiveDelay", 200) or 200)

    def resolve_xy(self, env: Dict[str, float | bool], x_key: str = "X", y_key: str = "Y") -> Tuple[float, float]:
        x = float(self.cfg.get(x_key, 50.0) or 50.0)
        y = float(self.cfg.get(y_key, 50.0) or 50.0)
        xe = self.cfg.get(f"{x_key}Expr", "")
        ye = self.cfg.get(f"{y_key}Expr", "")
        if xe:
            x = eval_expr(xe, env)
        if ye:
            y = eval_expr(ye, env)
        return x, y

    def is_enabled(self, env: Dict[str, float | bool]) -> bool:
        return eval_condition(self.cfg.get("EnableCondition", ""), env, empty_default=True)

    def can_start(self, env: Dict[str, float | bool]) -> bool:
        return self.is_enabled(env) and eval_condition(self.cfg.get("StartCondition", ""), env, empty_default=True)

    def on_key(self, key: str, is_down: bool, pressed: set[str], env: Dict[str, float | bool], mgr: Any) -> bool:
        return False

    def on_mouse_delta(self, dx: int, dy: int, mgr: Any) -> bool:
        return False

    def on_mouse_wheel(self, delta: int, pressed: set[str], env: Dict[str, float | bool], mgr: Any = None) -> bool:
        return False

    def on_gamepad_stick(self, stick_name: str, sx: float, sy: float) -> bool:
        return False

    def tick(self, dt_ms: float, env: Dict[str, float | bool], mgr: Any) -> None:
        pass

    def stop(self, mgr: Any) -> None:
        pass


class ImapRtTap(ImapControlBase):
    """Single touch spot press/release."""

    def __init__(self, cfg: Dict[str, Any], pool: TouchPointerPool, viewport: ViewportMetrics) -> None:
        super().__init__(cfg, pool, viewport)
        self._pointer_id: int = -1
        self._down_xy: Tuple[float, float] = (0.0, 0.0)

    def on_key(self, key: str, is_down: bool, pressed: set[str], env: Dict[str, float | bool], mgr: Any) -> bool:
        spec = self.cfg.get("Key", "")
        alt = self.cfg.get("Key_alt1", "")
        if is_down:
            if self._pointer_id == -1 and self.can_start(env) and _match_key_event(spec, alt, key, pressed):
                x, y = self.resolve_xy(env)
                self._down_xy = (x, y)
                self._pointer_id = self.pool.touch(-1, x, y, down_or_move=True, source=f"Tap:{key}")
                return True
        else:
            if self._pointer_id != -1 and _match_any_token(spec, alt, key):
                self.pool.release(self._pointer_id, self._down_xy[0], self._down_xy[1], source=f"Tap:{key}")
                self._pointer_id = -1
                return True
        return False

    def stop(self, mgr: Any) -> None:
        if self._pointer_id != -1:
            self.pool.release(self._pointer_id, self._down_xy[0], self._down_xy[1], source="Tap:stop")
            self._pointer_id = -1


def _repeat_phase_delay_s(cfg: Dict[str, Any]) -> float:
    """Seconds each press or release phase lasts for repeating taps."""
    raw_delay = cfg.get("Delay", 20)
    try:
        delay_ms = float(20 if raw_delay is None else raw_delay)
    except (TypeError, ValueError, OverflowError):
        delay_ms = 20.0
    # Zero uses the fast cadence. Explicit delays retain their minimum phase duration.
    return (7.0 if delay_ms == 0.0 else max(10.0, delay_ms)) / 1000.0


class ImapRtTapRepeat(ImapControlBase):
    """Repeated tap burst or continuous repeat while held."""

    HOLD_THRESHOLD_S = 0.15

    def __init__(self, cfg: Dict[str, Any], pool: TouchPointerPool, viewport: ViewportMetrics) -> None:
        super().__init__(cfg, pool, viewport)
        self._active = False
        self._remaining = 0
        self._held_keys: set[str] = set()
        self._held_since = 0.0
        self._phase_delay_s = 0.007
        self._next_phase_at = 0.0
        self._pointer_id = -1
        self._xy = (50.0, 50.0)

    def on_key(self, key: str, is_down: bool, pressed: set[str], env: Dict[str, float | bool], mgr: Any) -> bool:
        spec = self.cfg.get("Key", "")
        alt = self.cfg.get("Key_alt1", "")
        if is_down and _match_key_event(spec, alt, key, pressed) and self._start(env, mgr):
            if not self._held_keys:
                self._held_since = time.perf_counter()
            self._held_keys.add(key)
            return True
        if not is_down and key in self._held_keys:
            self._held_keys.remove(key)
            # A quick press can finish its burst. A held press stops on release.
            if not self._held_keys and (
                bool(self.cfg.get("RepeatUntilKeyUp", False))
                or self._remaining == 0
                or time.perf_counter() - self._held_since >= self.HOLD_THRESHOLD_S
            ):
                self.stop(mgr)
            return True
        return False

    def on_mouse_wheel(self, delta: int, pressed: set[str], env: Dict[str, float | bool], mgr: Any = None) -> bool:
        if not delta:
            return False
        key = "MouseWheelUp" if delta > 0 else "MouseWheelDown"
        spec = self.cfg.get("Key", "")
        alt = self.cfg.get("Key_alt1", "")
        return _match_key_event(spec, alt, key, pressed) and self._start(env, mgr)

    def _start(self, env: Dict[str, float | bool], mgr: Any) -> bool:
        if not self.can_start(env):
            return False
        if not self._active:
            if self.exclusive and mgr is not None:
                mgr.deactivate_other_exclusive(self)
            self._remaining = get_tap_repeat_count(self.cfg)
            self._phase_delay_s = _repeat_phase_delay_s(self.cfg)
            self._active = True
            self._press_touch(env)
        return True

    def _press_touch(self, env: Dict[str, float | bool]) -> None:
        self._xy = self.resolve_xy(env)
        self._pointer_id = self.pool.touch(-1, *self._xy, down_or_move=True, source="TapRepeat")
        self._next_phase_at = time.perf_counter() + self._phase_delay_s

    def tick(self, dt_ms: float, env: Dict[str, float | bool], mgr: Any) -> None:
        if not self._active or time.perf_counter() < self._next_phase_at:
            return
        if self._pointer_id == -1:
            self._press_touch(env)
            return
        self.pool.release(self._pointer_id, *self._xy, source="TapRepeat")
        self._pointer_id = -1
        self._next_phase_at = time.perf_counter() + self._phase_delay_s
        self._remaining = max(0, self._remaining - 1)
        self._active = bool(self._held_keys) or self._remaining > 0

    def stop(self, mgr: Any) -> None:
        self._active = False
        self._held_keys.clear()
        if self._pointer_id != -1:
            self.pool.release(self._pointer_id, self._xy[0], self._xy[1], source="TapRepeat:stop")
            self._pointer_id = -1


# AUTO FAMAS: spot 2's first tap comes this long after spot 1's first tap.
AUTO_FAMAS_FIRST_GAP_S = 0.1


class ImapRtAutoFamas(ImapControlBase):
    """AUTO FAMAS: while the key is held, two spots tap in turn.

    Spot 1 taps first; spot 2 taps AUTO_FAMAS_FIRST_GAP_S later, and from then
    on each spot taps at its own speed (100 % = one tap every two phases, 0 % =
    never). The two spots never touch together: a spot that falls due while
    the other one is down waits for it to lift, and at full speed the lift and
    the next press happen in the same phase. Releasing the key lifts both.
    """

    def __init__(self, cfg: Dict[str, Any], pool: TouchPointerPool, viewport: ViewportMetrics) -> None:
        super().__init__(cfg, pool, viewport)
        self._held_keys: set[str] = set()
        self._spot = 1  # last spot pressed; spot 0 goes first
        self._phase_delay_s = 0.007
        self._periods: List[Optional[float]] = [None, None]
        self._due = [0.0, 0.0]
        self._release_at = 0.0
        self._pointer_id = -1
        self._xy = (50.0, 50.0)

    def on_key(self, key: str, is_down: bool, pressed: set[str], env: Dict[str, float | bool], mgr: Any) -> bool:
        if is_down:
            if not _match_key_event(self.cfg.get("Key", ""), self.cfg.get("Key_alt1", ""), key, pressed):
                return False
            if not self._held_keys:
                if not self.can_start(env):
                    return False
                if self.exclusive and mgr is not None:
                    mgr.deactivate_other_exclusive(self)
                self._phase_delay_s = _repeat_phase_delay_s(self.cfg)
                full_speed_period = 2.0 * self._phase_delay_s
                speeds = (get_auto_famas_speed(self.cfg, 0), get_auto_famas_speed(self.cfg, 1))
                self._periods = [full_speed_period * 100.0 / s if s > 0 else None for s in speeds]
                # The opening gap only applies when both spots tap.
                first_gap = AUTO_FAMAS_FIRST_GAP_S if None not in self._periods else 0.0
                now = time.perf_counter()
                self._due = [now, now + first_gap]
                self._spot = 1
                self._step(env, now)
                self._due[0] = max(self._due[0], self._due[1])  # spot 1 waits for spot 2's first tap
            self._held_keys.add(key)
            return True
        if key not in self._held_keys:
            return False
        self._held_keys.discard(key)
        if not self._held_keys:
            self.stop(mgr)
        return True

    def _step(self, env: Dict[str, float | bool], now: float) -> None:
        if self._pointer_id != -1:
            if now < self._release_at:
                return
            self.pool.release(self._pointer_id, *self._xy, source=f"AutoFamas{self._spot + 1}")
            self._pointer_id = -1
        due = [i for i in (0, 1) if self._periods[i] is not None and self._due[i] <= now]
        if not due:
            return
        # Earliest due first; on a tie the spot that did not tap last goes.
        spot = min(due, key=lambda i: (self._due[i], i == self._spot))
        self._spot = spot
        self._xy = self.resolve_xy(env, "X2", "Y2") if spot else self.resolve_xy(env)
        self._pointer_id = self.pool.touch(-1, *self._xy, down_or_move=True, source=f"AutoFamas{spot + 1}")
        self._release_at = now + self._phase_delay_s
        self._due[spot] = now + self._periods[spot]

    def tick(self, dt_ms: float, env: Dict[str, float | bool], mgr: Any) -> None:
        if self._held_keys:
            self._step(env, time.perf_counter())

    def stop(self, mgr: Any) -> None:
        self._held_keys.clear()
        if self._pointer_id != -1:
            self.pool.release(self._pointer_id, *self._xy, source="AutoFamas:stop")
            self._pointer_id = -1


class ImapRtDpad(ImapControlBase):
    """WASD + SpeedModifiers + Gamepad LeftStick smooth joystick (0x140dac4c0..0x140dadf00)."""

    IDLE = 0
    WAIT_DELAY = 1
    ACTIVATION = 2
    RUNNING = 3
    AT_TARGET = 4
    WAIT_EXCLUSIVE = 5

    def __init__(self, cfg: Dict[str, Any], pool: TouchPointerPool, viewport: ViewportMetrics) -> None:
        super().__init__(cfg, pool, viewport)
        self.state: int = self.IDLE
        self._pointer_id: int = -1
        self._cur_x: float = float(cfg.get("X", 16.77) or 16.77)
        self._cur_y: float = float(cfg.get("Y", 75.51) or 75.51)
        self._target_x: float = self._cur_x
        self._target_y: float = self._cur_y
        self._keys_held: set[str] = set()
        self._stick_vec: Tuple[float, float] = (0.0, 0.0)
        self._release_delay_ms: float = 0.0
        self._phase_elapsed_ms: float = 0.0
        self._exclusive_wait_ms: float = 0.0
        self._last_dx_dir: int = 0
        self._last_dy_dir: int = 0
        self._last_sent_xy: Optional[Tuple[float, float]] = None

    def _compute_target(self, env: Dict[str, float | bool]) -> Optional[Tuple[float, float]]:
        ox, oy = self.resolve_xy(env)
        dx = 0.0
        dy = 0.0
        analog_type = int(self.cfg.get("AnalogType", 0) or 0)
        deadzone = float(self.cfg.get("Deadzone", 0.05) or 0.05)
        if self._stick_vec != (0.0, 0.0):
            sx, sy = self._stick_vec
            mag = math.hypot(sx, sy)
            if mag < deadzone:
                return None
            if analog_type == 1:
                # Linear/radial analog stick proportional scaling
                clamped = min(1.0, mag) / mag
                dx, dy = sx * clamped, sy * clamped
            else:
                dx, dy = sx / mag, sy / mag
        else:
            if "up" in self._keys_held:
                dy -= 1.0
            if "down" in self._keys_held:
                dy += 1.0
            if "left" in self._keys_held:
                dx -= 1.0
            if "right" in self._keys_held:
                dx += 1.0
            if dx == 0.0 and dy == 0.0:
                return None
            if dx != 0.0 and dy != 0.0:
                inv_sqrt2 = 1.0 / math.sqrt(2.0)
                dx *= inv_sqrt2
                dy *= inv_sqrt2

        rad = float(self.cfg.get("XRadius", 8.0) or 8.0)
        if "mod1" in self._keys_held and float(self.cfg.get("XRadius1", 0.0) or 0.0) > 0.0:
            rad = float(self.cfg["XRadius1"])
        elif "mod2" in self._keys_held and float(self.cfg.get("XRadius2", 0.0) or 0.0) > 0.0:
            rad = float(self.cfg["XRadius2"])

        aspect = self.viewport.width / max(1, self.viewport.height)
        return clamp_pct(ox + dx * rad), clamp_pct(oy + dy * rad * aspect)

    def _dir_signs(self) -> Tuple[int, int]:
        sx = (1 if "right" in self._keys_held else 0) - (1 if "left" in self._keys_held else 0)
        sy = (1 if "down" in self._keys_held else 0) - (1 if "up" in self._keys_held else 0)
        return sx, sy

    def _begin_touch(self, env: Dict[str, float | bool]) -> None:
        ox, oy = self.resolve_xy(env)
        sx, sy = self._dir_signs()
        if (self.tweaks & 0x0002) and (sx != self._last_dx_dir or sy != self._last_dy_dir):
            # Subtle center nudge (0x140dad674: -0.029 / -0.028) when Tweaks & 0x2 is enabled
            if sx != 0 and sy == 0:
                oy = clamp_pct(oy - 0.028)
            elif sy != 0 and sx == 0:
                ox = clamp_pct(ox - 0.029)
        self._last_dx_dir, self._last_dy_dir = sx, sy
        self._cur_x, self._cur_y = ox, oy
        self._pointer_id = self.pool.touch(-1, ox, oy, down_or_move=True, source="Dpad")
        self._last_sent_xy = (ox, oy) if self._pointer_id != -1 else None
        act_ms = float(self.cfg.get("ActivationTime", 0) or 0)
        self._phase_elapsed_ms = 0.0
        self.state = self.ACTIVATION if act_ms > 0.0 else self.RUNNING

    def _refresh(self, env: Dict[str, float | bool], mgr: Optional[Any] = None) -> None:
        tgt = self._compute_target(env)
        if tgt is None:
            if self._pointer_id != -1 or self.state == self.WAIT_EXCLUSIVE:
                expiry = self.cfg.get("DpadExpiryTime")
                if expiry is None:
                    expiry = self.cfg.get("ActivationTime", 50)
                self._release_delay_ms = float(expiry or 50)
                if self.state == self.WAIT_EXCLUSIVE:
                    self.state = self.IDLE
            return
        self._release_delay_ms = 0.0
        self._target_x, self._target_y = tgt
        if self._pointer_id == -1 and self.state != self.WAIT_EXCLUSIVE:
            if self.exclusive and mgr is not None:
                mgr.deactivate_other_exclusive(self)
                if self.exclusive_delay_ms > 0:
                    self.state = self.WAIT_EXCLUSIVE
                    self._exclusive_wait_ms = float(self.exclusive_delay_ms)
                    return
            self._begin_touch(env)
        elif (self.tweaks & 0x0002) and self._pointer_id != -1:
            sx, sy = self._dir_signs()
            if sx != self._last_dx_dir or sy != self._last_dy_dir:
                ox, oy = self.resolve_xy(env)
                if sx != 0 and sy == 0:
                    oy = clamp_pct(oy - 0.028)
                elif sy != 0 and sx == 0:
                    ox = clamp_pct(ox - 0.029)
                self._last_dx_dir, self._last_dy_dir = sx, sy
                self._cur_x, self._cur_y = ox, oy
                self._last_sent_xy = (ox, oy)
                self.pool.touch(self._pointer_id, ox, oy, down_or_move=True, source="Dpad")

    def on_key(self, key: str, is_down: bool, pressed: set[str], env: Dict[str, float | bool], mgr: Any) -> bool:
        bindings = [
            ("up", "KeyUp", "KeyUp_alt1"),
            ("down", "KeyDown", "KeyDown_alt1"),
            ("left", "KeyLeft", "KeyLeft_alt1"),
            ("right", "KeyRight", "KeyRight_alt1"),
            ("mod1", "KeySpeedModifier1", "KeySpeedModifier1_alt1"),
            ("mod2", "KeySpeedModifier2", "KeySpeedModifier2_alt1"),
        ]
        matched = False
        for tag, k1, k2 in bindings:
            spec, alt = self.cfg.get(k1, ""), self.cfg.get(k2, "")
            if is_down and _match_key_event(spec, alt, key, pressed) and self.can_start(env):
                self._keys_held.add(tag)
                matched = True
            elif not is_down and _match_any_token(spec, alt, key):
                self._keys_held.discard(tag)
                matched = True
        if matched:
            self._refresh(env, mgr)
        return matched

    def on_gamepad_stick(self, stick_name: str, sx: float, sy: float) -> bool:
        if stick_name != (self.cfg.get("GamepadStick", "LeftStick") or "LeftStick"):
            return False
        self._stick_vec = (sx, sy)
        self._refresh({})
        return True

    def tick(self, dt_ms: float, env: Dict[str, float | bool], mgr: Any) -> None:
        if self.state == self.WAIT_EXCLUSIVE:
            self._exclusive_wait_ms -= dt_ms
            if self._exclusive_wait_ms <= 0.0:
                if self._compute_target(env) is not None:
                    self._begin_touch(env)
                else:
                    self.state = self.IDLE
            return

        if self._pointer_id == -1:
            return
        tgt = self._compute_target(env)
        if tgt is None:
            self._release_delay_ms -= dt_ms
            if self._release_delay_ms <= 0.0:
                self.pool.release(self._pointer_id, self._cur_x, self._cur_y, source="Dpad")
                self._pointer_id = -1
                self.state = self.IDLE
                self._last_sent_xy = None
            return

        self._target_x, self._target_y = tgt
        act_ms = float(self.cfg.get("ActivationTime", 0) or 0)
        if self.state == self.ACTIVATION:
            self._phase_elapsed_ms += dt_ms
            if self._phase_elapsed_ms >= act_ms:
                self.state = self.RUNNING

        if self.state == self.ACTIVATION:
            speed = float(self.cfg.get("ActivationSpeed", self.cfg.get("Speed", 200.0)) or 200.0)
        else:
            speed = float(self.cfg.get("Speed", 200.0) or 200.0)

        if speed <= 0.0:
            self._cur_x, self._cur_y = self._target_x, self._target_y
            self.state = self.AT_TARGET
        else:
            step = speed * (dt_ms / 1000.0)
            vx = self._target_x - self._cur_x
            vy = self._target_y - self._cur_y
            dist = math.hypot(vx, vy)
            if dist <= 0.01 or dist <= step:
                self._cur_x, self._cur_y = self._target_x, self._target_y
                self.state = self.AT_TARGET
            else:
                self._cur_x += (vx / dist) * step
                self._cur_y += (vy / dist) * step
        cur_xy = (self._cur_x, self._cur_y)
        if cur_xy != self._last_sent_xy:
            self._last_sent_xy = cur_xy
            self.pool.touch(self._pointer_id, self._cur_x, self._cur_y, down_or_move=True, source="Dpad")

    def stop(self, mgr: Any) -> None:
        self._keys_held.clear()
        self._stick_vec = (0.0, 0.0)
        self.state = self.IDLE
        self._last_dx_dir = 0
        self._last_dy_dir = 0
        self._last_sent_xy = None
        if self._pointer_id != -1:
            self.pool.release(self._pointer_id, self._cur_x, self._cur_y, source="Dpad:stop")
            self._pointer_id = -1


class ImapRtFreeLook(ImapControlBase):
    """FreeLook runtime (DeviceType 1 = Mouse, DeviceType 0 = Keyboard 4-way continuous pan)."""

    def __init__(self, cfg: Dict[str, Any], pool: TouchPointerPool, viewport: ViewportMetrics) -> None:
        super().__init__(cfg, pool, viewport)
        self._pointer_id: int = -1
        self._active = False
        self._cur_x = float(cfg.get("X", 50.0) or 50.0)
        self._cur_y = float(cfg.get("Y", 50.0) or 50.0)
        self._start_x = self._cur_x
        self._start_y = self._cur_y
        self._keys_held: set[str] = set()
        self._edge_pause_ms: float = 0.0

    def _start(self, env: Dict[str, float | bool], mgr: Any) -> None:
        ox, oy = self.resolve_xy(env)
        self._start_x, self._start_y = clamp_pct(ox), clamp_pct(oy)
        self._cur_x, self._cur_y = self._start_x, self._start_y
        self._active = True
        self._edge_pause_ms = 0.0
        self._pointer_id = self.pool.touch(-1, self._cur_x, self._cur_y, down_or_move=True, source="FreeLook")
        if int(self.cfg.get("DeviceType", 1) or 0) == 1:
            mgr.capture_mouse(True)

    def _reset_touch(self, env: Dict[str, float | bool]) -> None:
        if self._pointer_id != -1:
            self.pool.release(self._pointer_id, self._cur_x, self._cur_y, source="FreeLook:wrap")
        ox, oy = self.resolve_xy(env)
        self._start_x, self._start_y = clamp_pct(ox), clamp_pct(oy)
        self._cur_x, self._cur_y = self._start_x, self._start_y
        self._pointer_id = self.pool.touch(-1, self._cur_x, self._cur_y, down_or_move=True, source="FreeLook")

    def on_key(self, key: str, is_down: bool, pressed: set[str], env: Dict[str, float | bool], mgr: Any) -> bool:
        dev = int(self.cfg.get("DeviceType", 1) or 0)
        if dev == 1:
            if is_down and not self._active and _match_key_event(self.cfg.get("Key", ""), self.cfg.get("Key_alt1", ""), key, pressed) and self.can_start(env):
                self._start(env, mgr)
                return True
            if not is_down and self._active and _match_any_token(self.cfg.get("Key", ""), self.cfg.get("Key_alt1", ""), key):
                self.stop(mgr)
                return True
            return False

        matched = False
        for tag, k1, k2 in [("up", "KeyUp", "KeyUp_alt1"), ("down", "KeyDown", "KeyDown_alt1"), ("left", "KeyLeft", "KeyLeft_alt1"), ("right", "KeyRight", "KeyRight_alt1")]:
            s1, s2 = self.cfg.get(k1, ""), self.cfg.get(k2, "")
            if is_down and _match_key_event(s1, s2, key, pressed) and self.can_start(env):
                self._keys_held.add(tag)
                matched = True
            elif not is_down and _match_any_token(s1, s2, key):
                self._keys_held.discard(tag)
                matched = True
        if matched:
            if self._keys_held and not self._active:
                self._start(env, mgr)
            elif not self._keys_held and self._active:
                self.stop(mgr)
        return matched

    def on_mouse_delta(self, dx: int, dy: int, mgr: Any) -> bool:
        if not self._active or int(self.cfg.get("DeviceType", 1) or 0) != 1:
            return False
        if self._edge_pause_ms > 0.0:
            return True
        sens = float(self.cfg.get("Sensitivity", 1.0) or 1.0)
        gl_w = float(max(1, self.viewport.width))
        gl_h = float(max(1, self.viewport.height))
        nx = self._cur_x + (dx * sens / gl_w) * 100.0
        ny = self._cur_y + (dy * sens / gl_h) * 100.0
        if nx <= 0.2 or nx >= 99.8 or ny <= 0.2 or ny >= 99.8:
            delay = float(self.cfg.get("Delay", 200) or 0)
            if delay > 0.0:
                if self._pointer_id != -1:
                    self.pool.release(self._pointer_id, self._cur_x, self._cur_y, source="FreeLook:wrap")
                    self._pointer_id = -1
                self._edge_pause_ms = delay
            else:
                self._reset_touch(mgr.state_tags)
            return True
        self._cur_x, self._cur_y = nx, ny
        self.pool.touch(self._pointer_id, nx, ny, down_or_move=True, source="FreeLook")
        return True

    def tick(self, dt_ms: float, env: Dict[str, float | bool], mgr: Any) -> None:
        if not self._active:
            return
        if self._edge_pause_ms > 0.0:
            self._edge_pause_ms -= dt_ms
            if self._edge_pause_ms <= 0.0:
                self._reset_touch(env)
            return
        if int(self.cfg.get("DeviceType", 1) or 0) == 0 and self._keys_held:
            dx = (1.0 if "right" in self._keys_held else 0.0) - (1.0 if "left" in self._keys_held else 0.0)
            dy = (1.0 if "down" in self._keys_held else 0.0) - (1.0 if "up" in self._keys_held else 0.0)
            if dx == 0.0 and dy == 0.0:
                return
            speed = float(self.cfg.get("Speed", 10.0) or 10.0)
            aspect = self.viewport.width / max(1, self.viewport.height)
            nx = self._cur_x + dx * speed * (dt_ms / 1000.0) * 10.0
            ny = self._cur_y + dy * speed * (dt_ms / 1000.0) * 10.0 * aspect
            if nx <= 0.2 or nx >= 99.8 or ny <= 0.2 or ny >= 99.8:
                self._reset_touch(env)
            else:
                self._cur_x, self._cur_y = nx, ny
                self.pool.touch(self._pointer_id, nx, ny, down_or_move=True, source="FreeLook")

    def stop(self, mgr: Any) -> None:
        self._active = False
        self._keys_held.clear()
        if int(self.cfg.get("DeviceType", 1) or 0) == 1:
            mgr.capture_mouse(False)
        if self._pointer_id != -1:
            self.pool.release(self._pointer_id, self._cur_x, self._cur_y, source="FreeLook:stop")
            self._pointer_id = -1


class ImapRtSwipe(ImapControlBase):
    """Directional or point-to-point swipe runtime."""

    def __init__(self, cfg: Dict[str, Any], pool: TouchPointerPool, viewport: ViewportMetrics) -> None:
        super().__init__(cfg, pool, viewport)
        self._pointer_id: int = -1
        self._active = False
        self._holding = False
        self._t = 0.0
        self._p1 = (50.0, 50.0)
        self._p2 = (60.0, 50.0)
        self._active_key = ""

    def _trigger(self, p1: Tuple[float, float], p2: Tuple[float, float], key: str) -> None:
        self._p1 = p1
        self._p2 = p2
        self._t = 0.0
        self._active = True
        self._holding = False
        self._active_key = key
        self._pointer_id = self.pool.touch(-1, p1[0], p1[1], down_or_move=True, source="Swipe")

    def on_key(self, key: str, is_down: bool, pressed: set[str], env: Dict[str, float | bool], mgr: Any) -> bool:
        x1 = float(self.cfg.get("X1", self.cfg.get("X", 50.0)) or 50.0)
        y1 = float(self.cfg.get("Y1", self.cfg.get("Y", 50.0)) or 50.0)
        rad = float(self.cfg.get("Radius", 8.0) or 8.0)
        aspect = self.viewport.width / max(1, self.viewport.height)
        dirs = [
            ("Key", "Key_alt1", (float(self.cfg.get("X2", x1 + rad) or x1 + rad), float(self.cfg.get("Y2", y1) or y1))),
            ("KeyUp", "KeyUp_alt1", (x1, clamp_pct(y1 - rad * aspect))),
            ("KeyDown", "KeyDown_alt1", (x1, clamp_pct(y1 + rad * aspect))),
            ("KeyLeft", "KeyLeft_alt1", (clamp_pct(x1 - rad), y1)),
            ("KeyRight", "KeyRight_alt1", (clamp_pct(x1 + rad), y1)),
        ]
        if is_down and not self._active and self.can_start(env):
            for k1, k2, dest in dirs:
                if _match_key_event(self.cfg.get(k1, ""), self.cfg.get(k2, ""), key, pressed):
                    self._trigger((x1, y1), dest, key)
                    return True
        elif not is_down and self._active and key.lower() == self._active_key.lower():
            if bool(self.cfg.get("Hold", False)) or bool(self.cfg.get("KeyUpStop", False)):
                self.stop(mgr)
                return True
        return False

    def tick(self, dt_ms: float, env: Dict[str, float | bool], mgr: Any) -> None:
        if not self._active or self._holding:
            return
        dist = math.hypot(self._p2[0] - self._p1[0], self._p2[1] - self._p1[1])
        speed = max(10.0, float(self.cfg.get("Speed", 200.0) or 200.0))
        dur_ms = max(16.0, (dist / speed) * 1000.0)
        self._t = min(1.0, self._t + dt_ms / dur_ms)
        cx = self._p1[0] + (self._p2[0] - self._p1[0]) * self._t
        cy = self._p1[1] + (self._p2[1] - self._p1[1]) * self._t
        self.pool.touch(self._pointer_id, cx, cy, down_or_move=True, source="Swipe")
        if self._t >= 1.0:
            if bool(self.cfg.get("Hold", False)):
                self._holding = True
            else:
                self.stop(mgr)

    def stop(self, mgr: Any) -> None:
        self._active = False
        self._holding = False
        if self._pointer_id != -1:
            last = self._p2 if self._t >= 1.0 else self._p1
            self.pool.release(self._pointer_id, last[0], last[1], source="Swipe")
            self._pointer_id = -1


class ImapRtZoom(ImapControlBase):
    """Two-finger pinch Zoom (keys or MouseWheel)."""

    def __init__(self, cfg: Dict[str, Any], pool: TouchPointerPool, viewport: ViewportMetrics) -> None:
        super().__init__(cfg, pool, viewport)
        self._p1 = -1
        self._p2 = -1
        self._offset = 0.0
        self._dir = 0
        self._idle_ms = 0.0

    def _update_pinch(self, env: Dict[str, float | bool]) -> None:
        ox, oy = self.resolve_xy(env)
        base_d = 4.0 + self._offset
        x1, y1 = clamp_pct(ox - base_d), clamp_pct(oy - base_d * 0.5)
        x2, y2 = clamp_pct(ox + base_d), clamp_pct(oy + base_d * 0.5)
        self._p1 = self.pool.touch(self._p1, x1, y1, down_or_move=True, source="Zoom1")
        self._p2 = self.pool.touch(self._p2, x2, y2, down_or_move=True, source="Zoom2")

    def on_key(self, key: str, is_down: bool, pressed: set[str], env: Dict[str, float | bool], mgr: Any) -> bool:
        k_in, k_in_alt = self.cfg.get("KeyIn", ""), self.cfg.get("KeyIn_alt1", "")
        k_out, k_out_alt = self.cfg.get("KeyOut", ""), self.cfg.get("KeyOut_alt1", "")
        if is_down and self.can_start(env):
            if _match_key_event(k_in, k_in_alt, key, pressed):
                self._dir = 1
                self._idle_ms = float(self.cfg.get("ResetDelay", 500) or 500)
                self._update_pinch(env)
                return True
            if _match_key_event(k_out, k_out_alt, key, pressed):
                self._dir = -1
                self._idle_ms = float(self.cfg.get("ResetDelay", 500) or 500)
                self._update_pinch(env)
                return True
        elif not is_down and (_match_any_token(k_in, k_in_alt, key) or _match_any_token(k_out, k_out_alt, key)):
            self._dir = 0
            return True
        return False

    def on_mouse_wheel(self, delta: int, pressed: set[str], env: Dict[str, float | bool], mgr: Any = None) -> bool:
        mod = (self.cfg.get("KeyModifier", "") or "").strip()
        if mod and not any(key_tokens_match(p, mod) for p in pressed):
            return False
        if not self.can_start(env):
            return False
        amp = float(self.cfg.get("Amplitude", self.cfg.get("Speed", 2.0)) or 2.0)
        self._offset = max(-3.0, min(25.0, self._offset + (amp if delta > 0 else -amp)))
        self._idle_ms = float(self.cfg.get("ResetDelay", 500) or 500)
        self._update_pinch(env)
        return True

    def tick(self, dt_ms: float, env: Dict[str, float | bool], mgr: Any) -> None:
        if self._dir != 0:
            speed = float(self.cfg.get("Speed", 1.0) or 1.0)
            self._offset = max(-3.0, min(25.0, self._offset + self._dir * speed * (dt_ms / 16.0) * 0.4))
            self._update_pinch(env)
            return
        if self._p1 != -1:
            self._idle_ms -= dt_ms
            if self._idle_ms <= 0.0:
                self.stop(mgr)

    def stop(self, mgr: Any) -> None:
        self._dir = 0
        self._offset = 0.0
        if self._p1 != -1:
            self.pool.release(self._p1, source="Zoom1")
            self._p1 = -1
        if self._p2 != -1:
            self.pool.release(self._p2, source="Zoom2")
            self._p2 = -1


class ImapRtRotate(ImapControlBase):
    """Two-finger circular Rotate control."""

    def __init__(self, cfg: Dict[str, Any], pool: TouchPointerPool, viewport: ViewportMetrics) -> None:
        super().__init__(cfg, pool, viewport)
        self._p1 = -1
        self._p2 = -1
        self._dir = 0
        self._angle = math.radians(float(cfg.get("StartingAngle", 0.0) or 0.0))

    def _emit_pair(self, env: Dict[str, float | bool]) -> None:
        ox, oy = self.resolve_xy(env)
        r = float(self.cfg.get("XRadius", 8.0) or 8.0)
        aspect = self.viewport.width / max(1, self.viewport.height)
        dx = math.cos(self._angle) * r
        dy = math.sin(self._angle) * r * aspect
        self._p1 = self.pool.touch(self._p1, ox + dx, oy + dy, down_or_move=True, source="Rotate1")
        self._p2 = self.pool.touch(self._p2, ox - dx, oy - dy, down_or_move=True, source="Rotate2")

    def on_key(self, key: str, is_down: bool, pressed: set[str], env: Dict[str, float | bool], mgr: Any) -> bool:
        kc, kca = self.cfg.get("KeyClock", ""), self.cfg.get("KeyClock_alt1", "")
        ka, kaa = self.cfg.get("KeyAntiClock", ""), self.cfg.get("KeyAntiClock_alt1", "")
        if is_down and self.can_start(env):
            if _match_key_event(kc, kca, key, pressed):
                self._dir = 1
                self._emit_pair(env)
                return True
            if _match_key_event(ka, kaa, key, pressed):
                self._dir = -1
                self._emit_pair(env)
                return True
        elif not is_down and (_match_any_token(kc, kca, key) or _match_any_token(ka, kaa, key)):
            self.stop(mgr)
            return True
        return False

    def tick(self, dt_ms: float, env: Dict[str, float | bool], mgr: Any) -> None:
        if self._dir != 0:
            speed = float(self.cfg.get("Speed", 50) or 50)
            self._angle += self._dir * math.radians(speed) * (dt_ms / 1000.0)
            self._emit_pair(env)

    def stop(self, mgr: Any) -> None:
        self._dir = 0
        self._angle = math.radians(float(self.cfg.get("StartingAngle", 0.0) or 0.0))
        if self._p1 != -1:
            self.pool.release(self._p1, source="Rotate1")
            self._p1 = -1
        if self._p2 != -1:
            self.pool.release(self._p2, source="Rotate2")
            self._p2 = -1


class ImapRtTilt(ImapControlBase):
    """4-directional tilt drag with max radius and AutoReset."""

    def __init__(self, cfg: Dict[str, Any], pool: TouchPointerPool, viewport: ViewportMetrics) -> None:
        super().__init__(cfg, pool, viewport)
        self._pointer_id = -1
        self._held: set[str] = set()

    def _update(self, env: Dict[str, float | bool]) -> None:
        ox, oy = self.resolve_xy(env)
        r = float(self.cfg.get("Radius", 8.0) or 8.0)
        dx = (1.0 if "right" in self._held else 0.0) - (1.0 if "left" in self._held else 0.0)
        dy = (1.0 if "down" in self._held else 0.0) - (1.0 if "up" in self._held else 0.0)
        self._pointer_id = self.pool.touch(self._pointer_id, ox + dx * r, oy + dy * r, down_or_move=True, source="Tilt")

    def on_key(self, key: str, is_down: bool, pressed: set[str], env: Dict[str, float | bool], mgr: Any) -> bool:
        matched = False
        for tag, k1, k2 in [("up", "KeyUp", "KeyUp_alt1"), ("down", "KeyDown", "KeyDown_alt1"), ("left", "KeyLeft", "KeyLeft_alt1"), ("right", "KeyRight", "KeyRight_alt1")]:
            s1, s2 = self.cfg.get(k1, ""), self.cfg.get(k2, "")
            if is_down and _match_key_event(s1, s2, key, pressed) and self.can_start(env):
                self._held.add(tag)
                matched = True
            elif not is_down and _match_any_token(s1, s2, key):
                self._held.discard(tag)
                matched = True
        if matched:
            if self._held:
                self._update(env)
            elif bool(self.cfg.get("AutoReset", True)):
                self.stop(mgr)
        return matched

    def stop(self, mgr: Any) -> None:
        self._held.clear()
        if self._pointer_id != -1:
            self.pool.release(self._pointer_id, source="Tilt")
            self._pointer_id = -1


class ImapRtMOBADpad(ImapControlBase):
    """MOBA click-to-move joystick steering around (X, Y) toward cursor relative to (OriginX, OriginY)."""

    def __init__(self, cfg: Dict[str, Any], pool: TouchPointerPool, viewport: ViewportMetrics) -> None:
        super().__init__(cfg, pool, viewport)
        self._pointer_id = -1
        self._moving = False

    def _steer(self, env: Dict[str, float | bool]) -> None:
        ox, oy = self.resolve_xy(env)
        hero_x = float(self.cfg.get("OriginX", 50.0) or 50.0)
        hero_y = float(self.cfg.get("OriginY", 50.0) or 50.0)
        dx = self.viewport.cursor_x_pct - hero_x
        dy = self.viewport.cursor_y_pct - hero_y
        dist = math.hypot(dx, dy)
        r = float(self.cfg.get("XRadius", 8.0) or 8.0)
        if dist > 0.01:
            tx = ox + (dx / dist) * r
            ty = oy + (dy / dist) * r * (self.viewport.width / max(1, self.viewport.height))
        else:
            tx, ty = ox, oy
        self._pointer_id = self.pool.touch(self._pointer_id, tx, ty, down_or_move=True, source="MOBADpad")

    def on_key(self, key: str, is_down: bool, pressed: set[str], env: Dict[str, float | bool], mgr: Any) -> bool:
        km = self.cfg.get("KeyMove", "MouseRButton")
        if is_down and _match_key_event(km, "", key, pressed) and self.can_start(env):
            self._moving = True
            self._steer(env)
            return True
        if not is_down and _match_any_token(km, "", key):
            self.stop(mgr)
            return True
        return False

    def tick(self, dt_ms: float, env: Dict[str, float | bool], mgr: Any) -> None:
        if self._moving:
            self._steer(env)

    def stop(self, mgr: Any) -> None:
        self._moving = False
        if self._pointer_id != -1:
            self.pool.release(self._pointer_id, source="MOBADpad")
            self._pointer_id = -1


class ImapRtMOBASkill(ImapControlBase):
    """MOBA Skill pad (ImapUtils::getSkillCoords 0x140485130 + Autocast + Cancel)."""

    def __init__(self, cfg: Dict[str, Any], pool: TouchPointerPool, viewport: ViewportMetrics) -> None:
        super().__init__(cfg, pool, viewport)
        self._pointer_id = -1
        self._aiming = False
        self._autocast = bool(cfg.get("Autocast", False))
        self._last_xy = (50.0, 50.0)

    def _compute_skill_coords(self, env: Dict[str, float | bool]) -> Tuple[float, float]:
        sx, sy = self.resolve_xy(env)
        if self._autocast:
            return clamp_pct(sx), clamp_pct(sy)
        hx = float(self.cfg.get("OriginX", 50.0) or 50.0)
        hy = float(self.cfg.get("OriginY", 50.0) or 50.0)
        dx = self.viewport.cursor_x_pct - hx
        dy = self.viewport.cursor_y_pct - hy
        rad = float(self.cfg.get("XRadius", 12.0) or 12.0)
        y_ratio = float(self.cfg.get("YAxisRatio", 1.0) or 1.0)
        stop_on_range = bool(self.cfg.get("StopOnRange", True))
        range_pct = float(self.cfg.get("Range", 35.0) or 35.0)
        mag = math.hypot(dx, dy)
        if mag > 0.01:
            if stop_on_range and mag > range_pct:
                scale = rad
            else:
                scale = (mag / max(1.0, range_pct)) * rad
            tx = sx + (dx / mag) * scale
            ty = sy + (dy / mag) * scale * y_ratio
        else:
            tx, ty = sx, sy
        return clamp_pct(tx), clamp_pct(ty)

    def _aim(self, env: Dict[str, float | bool]) -> None:
        self._last_xy = self._compute_skill_coords(env)
        self._pointer_id = self.pool.touch(self._pointer_id, self._last_xy[0], self._last_xy[1], down_or_move=True, source="MOBASkill")

    def on_key(self, key: str, is_down: bool, pressed: set[str], env: Dict[str, float | bool], mgr: Any) -> bool:
        ka, kaa = self.cfg.get("KeyActivate", ""), self.cfg.get("KeyActivate_alt1", "")
        kc, kca = self.cfg.get("KeyCancel", ""), self.cfg.get("KeyCancel_alt1", "")
        kt, kta = self.cfg.get("KeyAutocastToggle", ""), self.cfg.get("KeyAutocastToggle_alt1", "")
        if is_down and kt and _match_key_event(kt, kta, key, pressed):
            self._autocast = not self._autocast
            return True
        if self._aiming and is_down and _match_key_event(kc, kca, key, pressed):
            cx = float(self.cfg.get("CancelX", 88.0) or 88.0)
            cy = float(self.cfg.get("CancelY", 16.0) or 16.0)
            self._pointer_id = self.pool.touch(self._pointer_id, cx, cy, down_or_move=True, source="MOBASkill:cancel")
            self.pool.release(self._pointer_id, cx, cy, source="MOBASkill:cancel")
            self._pointer_id = -1
            self._aiming = False
            return True
        if is_down and _match_key_event(ka, kaa, key, pressed) and self.can_start(env):
            if self.exclusive:
                mgr.deactivate_other_exclusive(self)
            self._aiming = True
            self._aim(env)
            return True
        if not is_down and self._aiming and _match_any_token(ka, kaa, key):
            self.stop(mgr)
            return True
        return False

    def tick(self, dt_ms: float, env: Dict[str, float | bool], mgr: Any) -> None:
        if self._aiming:
            self._aim(env)

    def stop(self, mgr: Any) -> None:
        self._aiming = False
        if self._pointer_id != -1:
            self.pool.release(self._pointer_id, self._last_xy[0], self._last_xy[1], source="MOBASkill")
            self._pointer_id = -1


class ImapRtScroll(ImapControlBase):
    """Mouse wheel vertical/horizontal scroll swipe."""

    def __init__(self, cfg: Dict[str, Any], pool: TouchPointerPool, viewport: ViewportMetrics) -> None:
        super().__init__(cfg, pool, viewport)
        self._p = -1
        self._idle = 0.0

    def on_mouse_wheel(self, delta: int, pressed: set[str], env: Dict[str, float | bool], mgr: Any = None) -> bool:
        if not self.can_start(env):
            return False
        ox, oy = self.resolve_xy(env)
        amp = float(self.cfg.get("Amplitude", 5.0) or 5.0)
        dy = -amp if delta > 0 else amp
        self._p = self.pool.touch(-1, ox, oy, down_or_move=True, source="Scroll")
        self.pool.touch(self._p, ox, clamp_pct(oy + dy), down_or_move=True, source="Scroll")
        self.pool.release(self._p, ox, clamp_pct(oy + dy), source="Scroll")
        self._p = -1
        return True


class ImapRtEdgeScroll(ImapControlBase):
    """Screen edge panning when cursor rests near viewport margins."""

    def __init__(self, cfg: Dict[str, Any], pool: TouchPointerPool, viewport: ViewportMetrics) -> None:
        super().__init__(cfg, pool, viewport)
        self._p = -1
        self._cur = (50.0, 50.0)

    def tick(self, dt_ms: float, env: Dict[str, float | bool], mgr: Any) -> None:
        if not bool(self.cfg.get("EdgeScrollEnabled", True)) or mgr.is_mouse_captured:
            self.stop(mgr)
            return
        xm = float(self.cfg.get("XActiveMargin", 2.0) or 2.0)
        ym = float(self.cfg.get("YActiveMargin", 2.0) or 2.0)
        cx, cy = self.viewport.cursor_x_pct, self.viewport.cursor_y_pct
        vx = (-1.0 if cx <= xm else (1.0 if cx >= 100.0 - xm else 0.0)) * float(self.cfg.get("XVelocity", 1.0) or 1.0)
        vy = (-1.0 if cy <= ym else (1.0 if cy >= 100.0 - ym else 0.0)) * float(self.cfg.get("YVelocity", 1.0) or 1.0)
        if vx == 0.0 and vy == 0.0:
            self.stop(mgr)
            return
        ox, oy = self.resolve_xy(env)
        if self._p == -1:
            self._cur = (ox, oy)
            self._p = self.pool.touch(-1, ox, oy, down_or_move=True, source="EdgeScroll")
        nx = self._cur[0] + vx * (dt_ms / 16.0)
        ny = self._cur[1] + vy * (dt_ms / 16.0)
        if nx <= 1.0 or nx >= 99.0 or ny <= 1.0 or ny >= 99.0:
            self.stop(mgr)
            return
        self._cur = (nx, ny)
        self.pool.touch(self._p, nx, ny, down_or_move=True, source="EdgeScroll")

    def stop(self, mgr: Any) -> None:
        if self._p != -1:
            self.pool.release(self._p, self._cur[0], self._cur[1], source="EdgeScroll")
            self._p = -1


class ImapRtScript(ImapControlBase):
    """Non-blocking macro script runner mirroring ImapScript.cpp (0x140478d60..0x14047b7a0).

    Supports: tap, swipe, touch, mousedown, mousemove, mouseup, mousewheel,
    wait, loop [count], loopend, onrelease, keydown, keyup, keyup2,
    entershoot, exitshoot, toggleshoot, abort.
    """

    def __init__(self, cfg: Dict[str, Any], pool: TouchPointerPool, viewport: ViewportMetrics) -> None:
        super().__init__(cfg, pool, viewport)
        self._active = False
        self._running = False
        self._cmds: List[str] = []
        self._pc: int = 0
        self._wait_ms: float = 0.0
        self._loop_stack: List[Tuple[int, int]] = []  # (start_pc, remaining_iterations; -1=inf)
        self._on_release_cmds: List[str] = []
        self._held_mouse_pid: int = -1
        self._held_mouse_xy: Tuple[float, float] = (50.0, 50.0)
        self._synthetic_keys: List[str] = []

    def _find_matching_loop_end(self, start_pc: int) -> int:
        depth = 1
        i = start_pc
        while i < len(self._cmds):
            op = self._cmds[i].strip().split()[0].lower() if self._cmds[i].strip() else ""
            if op == "loop":
                depth += 1
            elif op == "loopend":
                depth -= 1
                if depth == 0:
                    return i
            i += 1
        return len(self._cmds)

    def _exec_single(self, line: str, mgr: Any, *, allow_wait: bool = True) -> bool:
        """Execute one line; returns False if paused on `wait` or aborted."""
        parts = line.strip().split()
        if not parts:
            return True
        op = parts[0].lower()
        if op == "wait" and len(parts) >= 2:
            ms = max(0.0, float(parts[1]))
            if allow_wait and ms > 0.0:
                self._wait_ms = ms
                return False
            return True
        if op == "tap" and len(parts) >= 3:
            tx, ty = float(parts[1]), float(parts[2])
            pid = self.pool.touch(-1, tx, ty, down_or_move=True, source="Script:tap")
            self.pool.release(pid, tx, ty, source="Script:tap")
        elif op == "swipe" and len(parts) >= 5:
            x1, y1, x2, y2 = float(parts[1]), float(parts[2]), float(parts[3]), float(parts[4])
            pid = self.pool.touch(-1, x1, y1, down_or_move=True, source="Script:swipe")
            self.pool.touch(pid, (x1 + x2) * 0.5, (y1 + y2) * 0.5, down_or_move=True, source="Script:swipe")
            self.pool.touch(pid, x2, y2, down_or_move=True, source="Script:swipe")
            self.pool.release(pid, x2, y2, source="Script:swipe")
        elif op in ("touch", "mousedown") and len(parts) >= 3:
            x1, y1 = float(parts[1]), float(parts[2])
            self._held_mouse_xy = (x1, y1)
            self._held_mouse_pid = self.pool.touch(self._held_mouse_pid, x1, y1, down_or_move=True, source=f"Script:{op}")
            if op == "touch":
                self.pool.release(self._held_mouse_pid, x1, y1, source="Script:touch")
                self._held_mouse_pid = -1
        elif op == "mousemove" and len(parts) >= 3:
            x1, y1 = float(parts[1]), float(parts[2])
            self._held_mouse_xy = (x1, y1)
            if self._held_mouse_pid != -1:
                self.pool.touch(self._held_mouse_pid, x1, y1, down_or_move=True, source="Script:mousemove")
        elif op == "mouseup":
            if self._held_mouse_pid != -1:
                self.pool.release(self._held_mouse_pid, self._held_mouse_xy[0], self._held_mouse_xy[1], source="Script:mouseup")
                self._held_mouse_pid = -1
        elif op == "mousewheel" and len(parts) >= 2:
            mgr.on_mouse_wheel(int(float(parts[1])))
        elif op == "keydown" and len(parts) >= 2:
            tok = parts[1]
            if tok not in self._synthetic_keys:
                self._synthetic_keys.append(tok)
            mgr.on_key_event(tok, True)
        elif op in ("keyup", "keyup2") and len(parts) >= 2:
            tok = parts[1]
            if tok in self._synthetic_keys:
                self._synthetic_keys.remove(tok)
            mgr.on_key_event(tok, False)
        elif op in ("entershoot", "exitshoot", "toggleshoot"):
            want = True if op == "entershoot" else (False if op == "exitshoot" else not mgr.is_mouse_captured)
            mgr.capture_mouse(want)
        elif op == "abort":
            self.stop(mgr)
            return False
        return True

    def _pump(self, mgr: Any) -> None:
        while self._running and self._pc < len(self._cmds) and self._wait_ms <= 0.0:
            line = self._cmds[self._pc].strip()
            self._pc += 1
            if not line:
                continue
            parts = line.split()
            op = parts[0].lower()
            if op == "loop":
                iters = int(parts[1]) if len(parts) >= 2 else -1
                if iters == 0:
                    self._pc = self._find_matching_loop_end(self._pc) + 1
                else:
                    self._loop_stack.append((self._pc, iters))
                continue
            if op == "loopend":
                if self._loop_stack:
                    start_pc, rem = self._loop_stack[-1]
                    if rem == -1:
                        self._pc = start_pc
                        break  # yield one frame per infinite loop iteration
                    rem -= 1
                    if rem > 0:
                        self._loop_stack[-1] = (start_pc, rem)
                        self._pc = start_pc
                    else:
                        self._loop_stack.pop()
                continue
            if not self._exec_single(line, mgr, allow_wait=True):
                return
        if self._pc >= len(self._cmds) and self._wait_ms <= 0.0:
            self._running = False

    def on_key(self, key: str, is_down: bool, pressed: set[str], env: Dict[str, float | bool], mgr: Any) -> bool:
        s1, s2 = self.cfg.get("Key", ""), self.cfg.get("Key_alt1", "")
        cmds = list(self.cfg.get("Commands", []) or [])
        if is_down and not self._active and _match_key_event(s1, s2, key, pressed) and self.can_start(env):
            if self.exclusive:
                mgr.deactivate_other_exclusive(self)
            self._active = True
            on_rel_idx = next((i for i, c in enumerate(cmds) if c.strip().lower() == "onrelease"), len(cmds))
            self._cmds = cmds[:on_rel_idx]
            self._on_release_cmds = cmds[on_rel_idx + 1:] if on_rel_idx < len(cmds) else []
            self._pc = 0
            self._wait_ms = 0.0
            self._loop_stack.clear()
            self._running = True
            self._pump(mgr)
            return True
        if not is_down and self._active and _match_any_token(s1, s2, key):
            self._active = False
            self._running = False
            self._wait_ms = 0.0
            self._loop_stack.clear()
            rel = list(self._on_release_cmds)
            self._on_release_cmds = []
            for line in rel:
                self._exec_single(line, mgr, allow_wait=False)
            return True
        return False

    def tick(self, dt_ms: float, env: Dict[str, float | bool], mgr: Any) -> None:
        if not self._running:
            return
        if self._wait_ms > 0.0:
            self._wait_ms -= dt_ms
            if self._wait_ms > 0.0:
                return
            self._wait_ms = 0.0
        self._pump(mgr)

    def stop(self, mgr: Any) -> None:
        self._active = False
        self._running = False
        self._wait_ms = 0.0
        self._loop_stack.clear()
        if self._held_mouse_pid != -1:
            self.pool.release(self._held_mouse_pid, self._held_mouse_xy[0], self._held_mouse_xy[1], source="Script:stop")
            self._held_mouse_pid = -1
        for tok in list(self._synthetic_keys):
            mgr.on_key_event(tok, False)
        self._synthetic_keys.clear()


class ImapRtLockCursor(ImapControlBase):
    """Toggle/hold cursor confinement inside viewport."""

    def on_key(self, key: str, is_down: bool, pressed: set[str], env: Dict[str, float | bool], mgr: Any) -> bool:
        if is_down and _match_key_event(self.cfg.get("Key", ""), self.cfg.get("Key_alt1", ""), key, pressed):
            mgr.capture_mouse(not mgr.is_mouse_captured)
            return True
        return False


CONTROL_RUNTIME_CLASSES = {
    "Tap": ImapRtTap,
    "TapRepeat": ImapRtTapRepeat,
    "AutoFamas": ImapRtAutoFamas,
    "Dpad": ImapRtDpad,
    "FreeLook": ImapRtFreeLook,
    "Swipe": ImapRtSwipe,
    "Zoom": ImapRtZoom,
    "MouseZoom": ImapRtZoom,
    "Rotate": ImapRtRotate,
    "Tilt": ImapRtTilt,
    "MOBADpad": ImapRtMOBADpad,
    "MOBASkill": ImapRtMOBASkill,
    "Scroll": ImapRtScroll,
    "EdgeScroll": ImapRtEdgeScroll,
    "Script": ImapRtScript,
    "LockCursor": ImapRtLockCursor,
    # Smart scheme fallback handlers
    "QuickSelectWheel": ImapRtTap,
    "SmartScroll": ImapRtTap,
}


def build_runtime_control(cfg: Dict[str, Any], pool: TouchPointerPool, viewport: ViewportMetrics) -> Optional[ImapControlBase]:
    cls = CONTROL_RUNTIME_CLASSES.get(cfg.get("Type", ""))
    if cls is None:
        return None
    return cls(cfg, pool, viewport)
