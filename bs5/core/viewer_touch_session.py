"""Single-writer touch session: orders, paces and merges every finger before it goes to the phone."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import threading
import time
from dataclasses import dataclass, replace
from typing import Any, Callable, Dict, List, Optional, Tuple

from bs5.core.diag_log import get_logger
from bs5.core.raw_input import (
    CREATE_WAITABLE_TIMER_HIGH_RESOLUTION,
    THREAD_PRIORITY_ABOVE_NORMAL,
    TIMER_MODIFY_STATE_SYNCHRONIZE,
    WAIT_OBJECT_0,
    elevate_current_thread_priority,
    kernel32,
)

_LOG = get_logger("bs5.touch_session")

MOUSE_ID = 1
JOYSTICK_ID = 2
LOOK_ID = 3
PCM_ACTION_ID = 4
MAPPED_BUTTON_BASE_ID = 5

MAX_SLOTS = 10  # fingers the scrcpy server tracks at once
PRESS_BACKLOG_LIMIT = 16
MAX_LOOK_STEP = 0.085
JOYSTICK_DOWN_SETTLE_MS = 22.0
JOYSTICK_MOVE_INTERVAL_MS = 8.0
JOYSTICK_FIRST_STEP_U = 0.015
JOYSTICK_STEADY_STEP_U = 0.024

# The camera finger the way BATKEY sends it (set_look_paced): its newest place at most once a millisecond. Three writes
# in a row over 2.5 ms make that every 4 ms, until 120 in a row took under 1.2 ms.
LOOK_INTERVAL_MS = 1.0
SLOW_LINK_LOOK_INTERVAL_MS = 4.0
_LOOK_WATCH_MS = 0.7  # how long before a move is due the writer stops sleeping and watches the clock
_SLOW_WRITE_NS, _SLOW_WRITES = 2_500_000, 3
_FAST_WRITE_NS, _FAST_WRITES = 1_200_000, 120

# A mapped key's finger stays down, and then stays up, for at least one 60 fps frame: the game reads touches
# once per frame and can miss anything shorter (a wheel notch presses and lifts at once). BATKEY waits 12/16 ms.
KEY_FRAME_MS = 20.0
# A quick-tap key lifts by itself after BATKEY's tap time, however long the key is held.
KEY_TAP_MS = 100.0

_INFINITE = 0xFFFFFFFF
_TICKS_PER_MS = 10_000
_LOOK_INTERVAL_NS = int(round(LOOK_INTERVAL_MS * 1_000_000.0))
_KEY_FRAME_NS = int(round(KEY_FRAME_MS * 1_000_000.0))
_KEY_TAP_NS = int(round(KEY_TAP_MS * 1_000_000.0))


def clamp01(value: float) -> float:
    return 0.0 if value <= 0.0 else (1.0 if value >= 1.0 else float(value))


def normalize_point(point: Tuple[float, float]) -> Tuple[float, float]:
    return (round(clamp01(point[0]), 6), round(clamp01(point[1]), 6))


def on_screen(pointer_id: int, point: Tuple[float, float]) -> Tuple[float, float]:
    """Keep a finger on the screen, except the camera's: it drags on past the edge instead of being lifted there."""
    if pointer_id == LOOK_ID:
        return (float(point[0]), float(point[1]))
    return (clamp01(point[0]), clamp01(point[1]))


def step_joystick_move(
    current: Tuple[float, float],
    target: Tuple[float, float],
    moves_since_down: int,
    turns: int,
    aspect: float,
) -> Tuple[Tuple[float, float], bool]:
    asp = max(0.25, aspect if math.isfinite(aspect) else 16.0 / 9.0)
    dx = target[0] - current[0]
    dy = target[1] - current[1]
    if (turns & 1) != 0:
        u_dist = math.hypot(dx / asp, dy)
    else:
        u_dist = math.hypot(dx, dy / asp)
    max_u = JOYSTICK_FIRST_STEP_U if moves_since_down == 0 else JOYSTICK_STEADY_STEP_U
    if u_dist <= max_u + 1e-9:
        return (target, False)
    scale = max_u / u_dist
    nxt = normalize_point((current[0] + dx * scale, current[1] + dy * scale))
    if nxt == current:
        return (target, False)
    return (nxt, True)


@dataclass
class _CompletionWaiter:
    event: threading.Event
    result: bool = False

    def try_set_result(self, ok: bool) -> None:
        self.result = bool(ok)
        self.event.set()


@dataclass(frozen=True)
class _Sample:
    id: int
    action: str
    point: Tuple[float, float]
    epoch: int
    queued_at_ns: int
    lead_in: Optional[Tuple[dict, ...]] = None
    starts_group: bool = False
    done: Optional[_CompletionWaiter] = None

    def to_touch_point(self) -> dict:
        x, y = on_screen(self.id, self.point)
        if self.id != LOOK_ID:  # K7XD's camera counts on every fraction of a pixel
            x, y = round(x, 6), round(y, 6)
        return {"pointerId": self.id, "action": self.action, "normalizedX": x, "normalizedY": y}


class ViewerTouchSession:
    """Single writer between the keymap/mouse and the touch adapter."""

    def __init__(
        self,
        bridge: Any,
        *,
        can_send: Optional[Callable[[], bool]] = None,
        on_ewma_updated: Optional[Callable[[float], None]] = None,
        start_writer: bool = True,
    ) -> None:
        self._bridge = bridge
        self._can_send = can_send
        self._on_ewma_updated = on_ewma_updated
        self._gate = threading.Lock()
        self._pending: List[_Sample] = []
        self._held: set[int] = set()
        # Key presses and lifts whose time has not come, soonest first; queued_at_ns is when each is due.
        self._later: List[_Sample] = []
        self._key_down_at_ns: Dict[int, int] = {}
        self._key_up_at_ns: Dict[int, int] = {}
        self._slot_drop_logged_ns: int = -(1 << 62)
        self._active: Dict[int, Tuple[float, float]] = {}
        self._releasing: set[int] = set()
        self._generation: int = 0
        self._epoch: int = 0
        self._closed: bool = False
        self._send_busy: bool = False
        self._send_ewma_ms: float = 0.0
        self._joy_down_at_ns: int = 0
        self._joy_last_move_at_ns: int = 0
        self._joy_moves_since_down: int = 0
        self._joy_turns: int = 0
        self._joy_aspect: float = 16.0 / 9.0
        self._sample_delays_ms: List[float] = []

        self._look_due_at_ns: int = 0
        self._look_paced: bool = False
        self._slow_writes: int = 0
        self._fast_writes: int = 0
        self._link_slow: bool = False

        self._wake_fallback = threading.Event()
        self._wake_event_handle: Optional[int] = None
        if kernel32 is not None:
            try:
                h = kernel32.CreateEventW(None, True, False, None)
                if h:
                    self._wake_event_handle = int(h)
            except Exception:
                self._wake_event_handle = None

        attach_fn = getattr(bridge, "attach_viewer_session", None)
        if callable(attach_fn):
            attach_fn(self)

        self._writer_thread: Optional[threading.Thread] = None
        if start_writer:
            self._writer_thread = threading.Thread(
                target=self._writer_loop,
                name="ViewerTouchSessionWriter",
                daemon=True,
            )
            self._writer_thread.start()

    @property
    def is_ready(self) -> bool:
        return bool(getattr(self._bridge, "is_ready", False))

    @property
    def input_generation(self) -> int:
        gen = getattr(self._bridge, "input_generation", None)
        if gen is None:
            gen = getattr(self._bridge, "generation", 0)
        return int(gen or 0)

    @property
    def is_send_busy(self) -> bool:
        return self._send_busy

    @property
    def send_ewma_ms(self) -> float:
        return self._send_ewma_ms

    @property
    def is_stopped(self) -> bool:
        return self._closed

    def reset_send_ewma(self) -> None:
        self._send_ewma_ms = 0.0

    def set_can_send(self, can_send: Optional[Callable[[], bool]]) -> None:
        self._can_send = can_send

    def set_ewma_callback(self, callback: Optional[Callable[[float], None]]) -> None:
        self._on_ewma_updated = callback

    def set_display_metrics(self, *, turns: int, aspect: float) -> None:
        with self._gate:
            self._joy_turns = int(turns) & 3
            self._joy_aspect = max(0.25, float(aspect) if math.isfinite(float(aspect)) else 16.0 / 9.0)

    def set_look_paced(self, paced: bool) -> None:
        """Whether the camera finger keeps BATKEY's pace; if not, its places go out as they come."""
        with self._gate:
            self._look_paced = bool(paced)

    def has_contact(self, pointer_id: int) -> bool:
        with self._gate:
            pid = int(pointer_id)
            if pid in self._held:
                return True
            return pid in self._active and not any(s.id == pid and s.action == "up" for s in self._pending)

    def _reset_joystick_timing_locked(self) -> None:
        self._joy_down_at_ns = 0
        self._joy_last_move_at_ns = 0
        self._joy_moves_since_down = 0

    def _drop_unsent_look_touch_locked(self) -> bool:
        """Forget a camera touch still waiting to go out; sending it just to lift it would tap the game."""
        for start in range(len(self._pending) - 1, -1, -1):
            newest = self._pending[start]
            if newest.id == LOOK_ID and newest.action != "move":
                break
        else:
            return False
        if newest.action != "down":
            return False
        for sample in self._pending[start:]:
            if sample.id == LOOK_ID and sample.done is not None:
                sample.done.try_set_result(False)
        self._pending[start:] = [s for s in self._pending[start:] if s.id != LOOK_ID]
        return True

    def _wake_writer(self) -> None:
        h = self._wake_event_handle
        if h and kernel32 is not None:
            try:
                kernel32.SetEvent(wt.HANDLE(h))
            except Exception:
                pass
        self._wake_fallback.set()

    def _reset_wake(self) -> None:
        h = self._wake_event_handle
        if h and kernel32 is not None:
            try:
                kernel32.ResetEvent(wt.HANDLE(h))
            except Exception:
                pass
        self._wake_fallback.clear()

    def _fail_pending_locked(self) -> None:
        for item in self._pending:
            if item.done is not None:
                item.done.try_set_result(False)
        self._pending.clear()
        self._later.clear()
        self._key_down_at_ns.clear()
        self._key_up_at_ns.clear()

    def _sync_generation_locked(self, generation: int) -> None:
        if self._generation == generation:
            return
        self._generation = generation
        self._epoch += 1
        self._fail_pending_locked()
        self._held.clear()
        self._active.clear()
        self._releasing.clear()
        self._reset_joystick_timing_locked()
        self._look_due_at_ns = 0
        self._slow_writes = self._fast_writes = 0
        self._link_slow = False

    def _can_queue_locked(self, generation: int) -> bool:
        if self._closed or not self.is_ready or generation != self.input_generation:
            return False
        self._sync_generation_locked(generation)
        return True

    def _queue_locked(self, sample: _Sample) -> None:
        if sample.action == "move" and sample.lead_in is None:
            for i in range(len(self._pending) - 1, -1, -1):
                cur = self._pending[i]
                if cur.id != sample.id:
                    continue
                if cur.action != "move" or cur.lead_in is not None:
                    break
                if cur.done is not None:
                    cur.done.try_set_result(True)
                self._pending[i] = replace(
                    cur,
                    point=sample.point,
                    queued_at_ns=sample.queued_at_ns,
                    done=sample.done,
                )
                return
        self._pending.append(sample)
        self._wake_writer()

    def _try_enqueue(
        self,
        pointer_id: int,
        action: str,
        point: Tuple[float, float],
        generation: Optional[int],
        done: Optional[_CompletionWaiter],
    ) -> bool:
        pid = int(pointer_id)
        act = str(action)
        if act not in ("down", "move", "up"):
            return False
        pt = on_screen(pid, point)
        gen = self.input_generation if generation is None else int(generation)
        with self._gate:
            if not self._can_queue_locked(gen):
                return False
            if pid == JOYSTICK_ID:
                pt = normalize_point(pt)
            if act == "down":
                if len(self._held) >= MAX_SLOTS or len(self._pending) >= PRESS_BACKLOG_LIMIT or pid in self._held:
                    return False
                self._held.add(pid)
            elif act == "up":
                if pid not in self._held:
                    return False
                self._held.discard(pid)
                if pid == LOOK_ID and self._drop_unsent_look_touch_locked():
                    if done is not None:
                        done.try_set_result(True)
                    return True
                if pid == JOYSTICK_ID:
                    for i in range(len(self._pending) - 1, -1, -1):
                        cur = self._pending[i]
                        if cur.id != JOYSTICK_ID:
                            continue
                        if cur.action == "move" and cur.lead_in is None:
                            if cur.done is not None:
                                cur.done.try_set_result(False)
                            self._pending.pop(i)
                        else:
                            break
            elif act == "move":
                if pid not in self._held:
                    return False

            self._queue_locked(
                _Sample(
                    id=pid,
                    action=act,
                    point=pt,
                    epoch=self._epoch,
                    queued_at_ns=time.perf_counter_ns(),
                    done=done,
                )
            )
            return True

    def enqueue(
        self,
        pointer_id: int,
        action: str,
        point: Tuple[float, float],
        generation: Optional[int] = None,
    ) -> bool:
        return self._try_enqueue(pointer_id, action, point, generation, done=None)

    def send_contact(
        self,
        pointer_id: int,
        phase: str,
        point: Tuple[float, float],
        *,
        wait_for_receipt: bool = False,
        timeout_s: float = 4.0,
        expected_generation: Optional[int] = None,
    ) -> bool:
        if not wait_for_receipt:
            return self._try_enqueue(pointer_id, phase, point, expected_generation, done=None)
        waiter = _CompletionWaiter(event=threading.Event())
        if not self._try_enqueue(pointer_id, phase, point, expected_generation, done=waiter):
            return False
        signaled = waiter.event.wait(timeout=max(0.05, float(timeout_s)))
        return bool(signaled and waiter.result)

    def enqueue_mapped_buttons(
        self,
        points: List[Tuple[int, Tuple[float, float]]],
        down: bool,
        generation: Optional[int] = None,
        *,
        tap: bool = False,
    ) -> None:
        """Press or lift every spot of one key. A ``tap`` press lifts by itself; its key's release does nothing."""
        if not points:
            return
        gen = self.input_generation if generation is None else int(generation)
        dropped = 0
        with self._gate:
            if not self._can_queue_locked(gen):
                return
            # One key is one group: the backlog guard admits all of its spots or none of them,
            # so a full queue can never press only half of a multi-spot key.
            if down and len(self._pending) >= PRESS_BACKLOG_LIMIT:
                return
            now_ns = time.perf_counter_ns()
            waiting_presses = {s.id for s in self._later if s.action == "down"}
            spots: List[Tuple[int, Tuple[float, float]]] = []
            for raw_id, raw_pt in points:
                pid = int(raw_id)
                # A spot whose press still waits takes no second one, so a fast wheel cannot pile presses up.
                if (pid in self._held or pid in waiting_presses) if down else (pid not in self._held):
                    continue
                spots.append((pid, (clamp01(float(raw_pt[0])), clamp01(float(raw_pt[1])))))
            if not spots:
                return
            if down:
                due_ns = self._key_press_due_locked([pid for pid, _ in spots], now_ns)
                in_use = self._held | {s.id for s in self._later if s.action == "up" and s.queued_at_ns > due_ns}
                free = max(0, MAX_SLOTS - len(in_use))
                dropped = max(0, len(spots) - free)
                spots = spots[:free]
                self._held.update(pid for pid, _ in spots)
                self._queue_key_locked("down", spots, due_ns, now_ns)
                if tap:
                    self._held.difference_update(pid for pid, _ in spots)
                    self._queue_key_locked("up", spots, due_ns + _KEY_TAP_NS, now_ns)
            else:
                self._held.difference_update(pid for pid, _ in spots)
                down_at = max(self._key_down_at_ns.get(pid, 0) for pid, _ in spots)
                self._queue_key_locked("up", spots, max(now_ns, down_at + _KEY_FRAME_NS), now_ns)
            held_now = len(self._held)
        if dropped:
            # Camera, joystick and every held spot each use one finger.
            now_ns = time.perf_counter_ns()
            if now_ns - self._slot_drop_logged_ns >= 1_000_000_000:
                self._slot_drop_logged_ns = now_ns
                _LOG.warning(
                    "mapped key pressed %d of %d spots: all %d touch slots are in use",
                    len(points) - dropped,
                    len(points),
                    held_now,
                )

    def _key_press_due_locked(self, pids: List[int], now_ns: int) -> int:
        """When these fingers may touch again. A tap still running ends early instead of holding the new press up."""
        for i, sample in enumerate(self._later):
            if sample.action == "up" and sample.id in pids:
                lift_at = max(now_ns, self._key_down_at_ns.get(sample.id, 0) + _KEY_FRAME_NS)
                self._later[i] = replace(sample, queued_at_ns=lift_at)
                self._key_up_at_ns[sample.id] = lift_at
        self._later.sort(key=lambda s: s.queued_at_ns)
        return max([now_ns] + [self._key_up_at_ns[pid] + _KEY_FRAME_NS for pid in pids if pid in self._key_up_at_ns])

    def _queue_key_locked(
        self, action: str, spots: List[Tuple[int, Tuple[float, float]]], due_ns: int, now_ns: int
    ) -> None:
        planned = self._key_down_at_ns if action == "down" else self._key_up_at_ns
        for i, (pid, pt) in enumerate(spots):
            planned[pid] = due_ns
            sample = _Sample(
                id=pid, action=action, point=pt, epoch=self._epoch, queued_at_ns=due_ns, starts_group=i == 0
            )
            if due_ns <= now_ns:
                self._queue_locked(sample)
            else:
                self._later.append(sample)
        if due_ns > now_ns:
            self._later.sort(key=lambda s: s.queued_at_ns)
            self._wake_writer()  # it has to set its timer for this one

    def cancel_pointer(self, pointer_id: Optional[int] = None) -> None:
        if pointer_id is not None:
            self.enqueue(pointer_id, "up", (0.5, 0.5))
            return
        with self._gate:
            self._sync_generation_locked(self.input_generation)
            self._epoch += 1
            self._fail_pending_locked()
            self._held.clear()
            self._reset_joystick_timing_locked()
            self._look_due_at_ns = 0
            if not self.is_ready:
                self._active.clear()
                self._releasing.clear()
                return
            now_ns = time.perf_counter_ns()
            for pid, pt in self._active.items():
                if pid not in self._releasing:
                    self._pending.append(_Sample(id=pid, action="up", point=pt, epoch=self._epoch, queued_at_ns=now_ns))
            if self._pending:
                self._wake_writer()

    def cancel_all(self) -> None:
        with self._gate:
            self._epoch += 1
            self._fail_pending_locked()
            self._held.clear()
            self._active.clear()
            self._releasing.clear()
            self._reset_joystick_timing_locked()
            self._look_due_at_ns = 0

        release_fn = getattr(self._bridge, "release_all", None)
        if callable(release_fn):
            try:
                release_fn()
            except Exception:
                pass

    def _try_step_move_locked(self, sample: _Sample) -> Tuple[Optional[dict], bool]:
        """The joystick finger's next step, and whether more follow; every other move goes out whole."""
        if sample.id != JOYSTICK_ID or sample.action != "move" or JOYSTICK_ID not in self._active:
            return None, False
        nxt, more = step_joystick_move(
            self._active[JOYSTICK_ID], sample.point, self._joy_moves_since_down, self._joy_turns, self._joy_aspect
        )
        return {"pointerId": JOYSTICK_ID, "action": "move", "normalizedX": nxt[0], "normalizedY": nxt[1]}, more

    def _compute_joy_wait_ms_locked(self, now_ns: int) -> float:
        if JOYSTICK_ID not in self._active:
            return 0.0
        wait_ms = 0.0
        if self._joy_down_at_ns != 0:
            rem_settle = JOYSTICK_DOWN_SETTLE_MS - (now_ns - self._joy_down_at_ns) / 1_000_000.0
            if rem_settle > wait_ms:
                wait_ms = rem_settle
        if self._joy_last_move_at_ns != 0:
            rem_move = JOYSTICK_MOVE_INTERVAL_MS - (now_ns - self._joy_last_move_at_ns) / 1_000_000.0
            if rem_move > wait_ms:
                wait_ms = rem_move
        return wait_ms

    def _compute_look_wait_ms_locked(self, now_ns: int) -> float:
        if self._look_due_at_ns == 0:
            return 0.0
        wait_ms = (self._look_due_at_ns - now_ns) / 1_000_000.0
        if self._link_slow and all(s.action == "move" for s in self._pending):
            wait_ms += SLOW_LINK_LOOK_INTERVAL_MS - LOOK_INTERVAL_MS  # a key takes the camera along at once
        return max(0.0, wait_ms)

    def _try_dequeue_unblocked_releases_locked(
        self,
        batch: List[dict],
        completions: List[_CompletionWaiter],
    ) -> Optional[_Sample]:
        first_release: Optional[_Sample] = None
        seen_before: set[int] = set()
        index = 0
        while index < len(self._pending) and len(batch) < MAX_SLOTS:
            nxt = self._pending[index]
            if nxt.lead_in is not None:
                break
            if nxt.action != "up":
                seen_before.add(nxt.id)
                index += 1
                continue
            if nxt.id in seen_before or any(p["pointerId"] == nxt.id for p in batch):
                if nxt.starts_group:
                    break
                seen_before.add(nxt.id)
                index += 1
                continue
            if nxt.starts_group and batch:
                break
            send = nxt
            if nxt.id in (LOOK_ID, JOYSTICK_ID) and nxt.id in self._active:
                send = replace(nxt, point=self._active[nxt.id])
            if not batch:
                first_release = send
            batch.append(send.to_touch_point())
            if send.done is not None:
                completions.append(send.done)
            self._pending.pop(index)
        return first_release

    def _try_dequeue(self, now_ns: Optional[int] = None) -> Tuple[bool, List[dict], List[_CompletionWaiter], Optional[_Sample], int, float]:
        with self._gate:
            ts = time.perf_counter_ns() if now_ns is None else int(now_ns)
            while self._later and self._later[0].queued_at_ns <= ts:
                self._queue_locked(self._later.pop(0))
            result = self._dequeue_locked(ts)
            if result[0] or not self._later:
                return result
            key_wait = (self._later[0].queued_at_ns - ts) / 1_000_000.0
            return (*result[:5], min(result[5], key_wait) if result[5] > 0.0 else key_wait)

    def _dequeue_locked(self, ts: int) -> Tuple[bool, List[dict], List[_CompletionWaiter], Optional[_Sample], int, float]:
        batch: List[dict] = []
        completions: List[_CompletionWaiter] = []
        generation = self._generation
        if not self.is_ready or generation != self.input_generation or not self._pending:
            return (False, batch, completions, None, generation, 0.0)

        first = self._pending[0]
        if first.lead_in is not None:
            batch.append(first.to_touch_point())
            if first.done is not None:
                completions.append(first.done)
            self._pending.pop(0)
            return (True, batch, completions, first, generation, 0.0)

        joy_wait = self._compute_joy_wait_ms_locked(ts)
        allow_joy_move = joy_wait <= 0.0
        look_wait = self._compute_look_wait_ms_locked(ts)
        allow_look_move = look_wait <= 0.0

        # Prioritize pending finger releases while the joystick still has steps to go.
        if allow_joy_move and self._try_step_move_locked(first)[1]:
            release_first = self._try_dequeue_unblocked_releases_locked(batch, completions)
            if release_first is not None:
                return (True, batch, completions, release_first, generation, 0.0)

        target_action_is_up = first.action == "up"
        blocked_ids: set[int] = set()
        index = 0
        while index < len(self._pending) and len(batch) < MAX_SLOTS:
            nxt = self._pending[index]
            if (
                nxt.lead_in is not None
                or (nxt.starts_group and batch)
                or ((nxt.action == "up") != target_action_is_up)
            ):
                break

            if nxt.id == JOYSTICK_ID and nxt.action == "move" and JOYSTICK_ID in self._active and not allow_joy_move:
                blocked_ids.add(JOYSTICK_ID)
                index += 1
                continue

            # The camera target keeps coalescing until its beat; other fingers go now.
            if nxt.id == LOOK_ID and nxt.action == "move" and not allow_look_move:
                blocked_ids.add(LOOK_ID)
                index += 1
                continue

            if nxt.id in blocked_ids or any(p["pointerId"] == nxt.id for p in batch):
                blocked_ids.add(nxt.id)
                index += 1
                continue

            if nxt.id == JOYSTICK_ID and nxt.action == "move" and JOYSTICK_ID not in self._active:
                if nxt.done is not None:
                    nxt.done.try_set_result(False)
                self._pending.pop(index)
                continue

            stepped, has_more = self._try_step_move_locked(nxt)
            if stepped is not None:
                if (stepped["normalizedX"], stepped["normalizedY"]) == self._active[JOYSTICK_ID] and not has_more:
                    if nxt.done is not None:
                        completions.append(nxt.done)
                    self._pending.pop(index)
                    continue
                batch.append(stepped)
                if not has_more:
                    if nxt.done is not None:
                        completions.append(nxt.done)
                    self._pending.pop(index)
                else:
                    index += 1
                continue

            send = nxt
            if nxt.id in (LOOK_ID, JOYSTICK_ID) and nxt.action == "up" and nxt.id in self._active:
                send = replace(nxt, point=self._active[nxt.id])
            touch = send.to_touch_point()
            if send.id == LOOK_ID and send.action == "move":
                if self._active.get(LOOK_ID) == (touch["normalizedX"], touch["normalizedY"]):
                    if send.done is not None:
                        send.done.try_set_result(True)  # already there
                    self._pending.pop(index)
                    continue
            batch.append(touch)
            if send.done is not None:
                completions.append(send.done)
            self._pending.pop(index)

        if batch:
            return (True, batch, completions, first, generation, 0.0)

        release_first = self._try_dequeue_unblocked_releases_locked(batch, completions)
        if release_first is not None:
            return (True, batch, completions, release_first, generation, 0.0)

        wait_out = 0.0
        if not allow_joy_move and any(s.id == JOYSTICK_ID and s.action == "move" for s in self._pending):
            wait_out = joy_wait
        if not allow_look_move and any(
            s.id == LOOK_ID and s.action == "move" and s.lead_in is None for s in self._pending
        ):
            wait_out = min(wait_out, look_wait) if wait_out > 0.0 else look_wait
        return (False, batch, completions, None, generation, wait_out)

    def _is_current_locked(self, sample: _Sample, generation: int) -> bool:
        return sample.epoch == self._epoch and generation == self.input_generation

    def _is_current(self, sample: _Sample, generation: int) -> bool:
        with self._gate:
            return self._is_current_locked(sample, generation)

    def _send_batch(self, batch: List[dict], first: _Sample, generation: int) -> bool:
        lead_in: Optional[List[dict]] = None
        fallback_down: Optional[dict] = None
        sent_actions: Dict[int, str] = {}
        with self._gate:
            if not self._is_current_locked(first, generation):
                return False
            if first.lead_in is not None:
                requested = first.lead_in
                restart_pt = requested[1] if len(requested) > 1 else requested[0]
                target = batch[0]
                dx = float(target["normalizedX"]) - float(restart_pt["normalizedX"])
                dy = float(target["normalizedY"]) - float(restart_pt["normalizedY"])
                distance = max(abs(dx), abs(dy))
                if distance > MAX_LOOK_STEP:
                    scale = MAX_LOOK_STEP / distance
                    batch[0] = {
                        "pointerId": LOOK_ID,
                        "action": "move",
                        "normalizedX": round(clamp01(float(restart_pt["normalizedX"]) + dx * scale), 6),
                        "normalizedY": round(clamp01(float(restart_pt["normalizedY"]) + dy * scale), 6),
                    }
                    if (
                        not self._pending
                        or self._pending[0].id != LOOK_ID
                        or self._pending[0].action != "move"
                        or self._pending[0].lead_in is not None
                    ):
                        self._pending.insert(
                            0,
                            _Sample(
                                id=LOOK_ID,
                                action="move",
                                point=(float(target["normalizedX"]), float(target["normalizedY"])),
                                epoch=self._epoch,
                                queued_at_ns=time.perf_counter_ns(),
                            ),
                        )
                sent_actions[LOOK_ID] = "move"
                if LOOK_ID in self._active:
                    active_pos = self._active[LOOK_ID]
                    lead_in = [
                        {
                            "pointerId": LOOK_ID,
                            "action": "up",
                            "normalizedX": active_pos[0],
                            "normalizedY": active_pos[1],
                        },
                        requested[1],
                    ]
                else:
                    fallback_down = requested[1]
                self._active[LOOK_ID] = (float(batch[0]["normalizedX"]), float(batch[0]["normalizedY"]))
            else:
                batch[:] = [
                    p
                    for p in batch
                    if not (p["action"] == "up" and int(p["pointerId"]) not in self._active)
                ]
                if not batch:
                    return True
                for p in batch:
                    pid = int(p["pointerId"])
                    act = str(p["action"])
                    sent_actions[pid] = act
                    if act == "up":
                        self._releasing.add(pid)
                    else:
                        self._active[pid] = (float(p["normalizedX"]), float(p["normalizedY"]))

        def _can_send_now() -> bool:
            if self._can_send is not None and not self._can_send():
                return False
            return self._is_current(first, generation)

        self._send_busy = True
        send_started_ns = time.perf_counter_ns()
        ok = False
        try:
            if fallback_down is not None:
                self._bridge.send_touch_frames(
                    [fallback_down],
                    wait_for_receipt=True,
                    can_send=_can_send_now,
                    expected_generation=generation,
                )
            ok = bool(
                self._bridge.send_touch_frames(
                    batch,
                    lead_in=lead_in,
                    wait_for_receipt=True,
                    can_send=_can_send_now,
                    expected_generation=generation,
                )
            )
        finally:
            send_elapsed_ms = (time.perf_counter_ns() - send_started_ns) / 1_000_000.0
            cur = self._send_ewma_ms
            new_ewma = send_elapsed_ms if cur == 0.0 else 0.8 * cur + 0.2 * send_elapsed_ms
            self._send_ewma_ms = new_ewma
            self._send_busy = False
            cb = self._on_ewma_updated
            if cb is not None:
                try:
                    cb(new_ewma)
                except Exception:
                    pass

        send_finished_ns = time.perf_counter_ns()
        delay_ms = max(0.0, (send_finished_ns - first.queued_at_ns) / 1_000_000.0)
        with self._gate:
            if not ok:
                # A press can reach the phone even when the send reports failure. Keep _held and _active
                # intact until release, generation change, cancel_pointer, or stop.
                if self._generation == generation:
                    for pid, act in sent_actions.items():
                        if act == "up":
                            self._releasing.discard(pid)
                return False

            self._note_write_time_locked(send_finished_ns - send_started_ns)
            if self._generation == generation and batch[0]["action"] == "up":
                for p in batch:
                    pid = int(p["pointerId"])
                    self._releasing.discard(pid)
                    self._active.pop(pid, None)
            if not self._is_current_locked(first, generation):
                return False
            for p in batch:
                pid = int(p["pointerId"])
                act = p["action"]
                if pid == LOOK_ID:
                    paced = self._look_paced and act != "up"
                    self._look_due_at_ns = send_started_ns + _LOOK_INTERVAL_NS if paced else 0
                    continue
                if pid != JOYSTICK_ID:
                    continue
                if act == "down":
                    self._joy_down_at_ns = send_finished_ns
                    self._joy_last_move_at_ns = 0
                    self._joy_moves_since_down = 0
                elif act == "move":
                    self._joy_last_move_at_ns = send_started_ns
                    self._joy_moves_since_down += 1
                elif act == "up":
                    self._reset_joystick_timing_locked()
            self._sample_delays_ms.append(delay_ms)
            if len(self._sample_delays_ms) > 256:
                del self._sample_delays_ms[:-256]
        return ok

    def _note_write_time_locked(self, spent_ns: int) -> None:
        """See SLOW_LINK_LOOK_INTERVAL_MS; a write in between the two limits starts both counts over."""
        self._slow_writes = self._slow_writes + 1 if spent_ns > _SLOW_WRITE_NS else 0
        self._fast_writes = self._fast_writes + 1 if spent_ns < _FAST_WRITE_NS else 0
        if self._slow_writes >= _SLOW_WRITES:
            self._link_slow = True
        elif self._fast_writes >= _FAST_WRITES:
            self._link_slow = False

    def _can_exit_writer(self) -> bool:
        with self._gate:
            return self._closed and (
                not self._pending
                or not self.is_ready
                or self._generation != self.input_generation
            )

    def _watch_until(self, due_ns: int) -> None:
        """Wait to the exact moment, as BATKEY does: Windows timers may come half a millisecond late.

        Each look at the wake event lets the other Python threads run.
        """
        wake = wt.HANDLE(self._wake_event_handle)
        while time.perf_counter_ns() < due_ns and kernel32.WaitForSingleObject(wake, 0) != WAIT_OBJECT_0:
            pass

    def _writer_loop(self) -> None:
        elevate_current_thread_priority(THREAD_PRIORITY_ABOVE_NORMAL)
        wait_timer = None
        if kernel32 is not None:
            try:
                h = kernel32.CreateWaitableTimerExW(
                    None,
                    None,
                    CREATE_WAITABLE_TIMER_HIGH_RESOLUTION,
                    TIMER_MODIFY_STATE_SYNCHRONIZE,
                )
                if h:
                    wait_timer = int(h)
            except Exception:
                wait_timer = None

        handles_2 = (wt.HANDLE * 2)()
        handles_1 = (wt.HANDLE * 1)()
        try:
            while True:
                self._reset_wake()
                wait_ms = 0.0
                while True:
                    dequeued, batch, completions, first, generation, wait_ms = self._try_dequeue()
                    if not dequeued or first is None:
                        break
                    ok = False
                    try:
                        ok = self._send_batch(batch, first, generation)
                    except Exception:
                        _LOG.exception("ViewerTouchSession writer send error")
                    for c in completions:
                        c.try_set_result(ok)

                if self._can_exit_writer():
                    break

                if self._wake_event_handle and kernel32 is not None:
                    if self._look_paced and wait_ms > 0.0:
                        due_ns = time.perf_counter_ns() + int(wait_ms * 1_000_000)
                        wait_ms -= _LOOK_WATCH_MS
                        if wait_ms <= 0.0:
                            self._watch_until(due_ns)
                            continue
                    if wait_ms > 0.0 and wait_timer:
                        due = ctypes.c_longlong(-max(1, int(math.ceil(wait_ms * _TICKS_PER_MS))))
                        if kernel32.SetWaitableTimer(wt.HANDLE(wait_timer), ctypes.byref(due), 0, None, None, False):
                            handles_2[0] = wt.HANDLE(self._wake_event_handle)
                            handles_2[1] = wt.HANDLE(wait_timer)
                            kernel32.WaitForMultipleObjects(2, handles_2, False, _INFINITE)
                            try:
                                kernel32.CancelWaitableTimer(wt.HANDLE(wait_timer))
                            except Exception:
                                pass
                            continue
                    handles_1[0] = wt.HANDLE(self._wake_event_handle)
                    kernel32.WaitForMultipleObjects(1, handles_1, False, _INFINITE)
                else:
                    timeout_s = max(0.0005, wait_ms / 1000.0) if wait_ms > 0.0 else None
                    self._wake_fallback.wait(timeout=timeout_s)
        finally:
            if wait_timer and kernel32 is not None:
                try:
                    kernel32.CloseHandle(wt.HANDLE(wait_timer))
                except Exception:
                    pass

    def stop(self) -> None:
        with self._gate:
            if self._closed:
                return
            self._closed = True
            self._epoch += 1
            self._fail_pending_locked()
            self._held.clear()
            self._active.clear()
            self._releasing.clear()
            self._reset_joystick_timing_locked()
            self._look_due_at_ns = 0
        self._wake_writer()

        t = self._writer_thread
        if t is not None and t.is_alive() and threading.current_thread() is not t:
            t.join(timeout=2.0)
        self._writer_thread = None

        if self._wake_event_handle and kernel32 is not None:
            try:
                kernel32.CloseHandle(wt.HANDLE(self._wake_event_handle))
            except Exception:
                pass
            self._wake_event_handle = None
