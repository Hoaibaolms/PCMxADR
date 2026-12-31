"""Normalized multi-touch output pipeline and touch adapter interface.

Coordinates from ImapRt* runtime controls operate in normalized percentage space [0.0, 100.0]
and are quantized onto BlueStacks' [0, 32767] touch plane with a 16-slot pointer pool (0..15),
matching Imap::touchAndroid (0x140470710 / 0x140470a00) in HD-Player.exe.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Callable, Dict, List, Optional, Protocol


MAX_TOUCH_SLOTS = 16
TOUCH_FIXED_MAX = 32767


class TouchAction(IntEnum):
    DOWN = 0
    MOVE = 1
    UP = 2


@dataclass(slots=True)
class TouchEvent:
    """Single normalized multi-touch contact event."""

    pointer_id: int
    action: TouchAction
    x_pct: float
    y_pct: float
    fixed_x: int
    fixed_y: int
    source: str = ""
    timestamp_ns: int = field(default_factory=time.perf_counter_ns)


class TouchAdapter(Protocol):
    """Contract for sending keymap touches to the phone."""

    def send_touch(self, event: TouchEvent, active_contacts: Dict[int, tuple[float, float]]) -> None:
        ...

    def release_all(self) -> None:
        ...


class NullTouchAdapter:
    """Default local adapter used while no phone is connected."""

    def __init__(self, history_limit: int = 512) -> None:
        self.events: List[TouchEvent] = []
        self._history_limit = history_limit

    def send_touch(self, event: TouchEvent, active_contacts: Dict[int, tuple[float, float]]) -> None:
        self.events.append(event)
        if len(self.events) > self._history_limit:
            del self.events[: len(self.events) - self._history_limit]

    def release_all(self) -> None:
        pass


def transform_orientation(x_pct: float, y_pct: float, orientation: int = 0) -> tuple[float, float]:
    """Apply BlueStacks display orientation rotation (0..3) in 0..100 space (from 0x14047078e)."""
    if orientation == 1:
        return 100.0 - y_pct, x_pct
    if orientation == 2:
        return 100.0 - x_pct, 100.0 - y_pct
    if orientation == 3:
        return y_pct, 100.0 - x_pct
    return x_pct, y_pct


def clamp_pct(val: float) -> float:
    return 0.0 if val < 0.0 else (100.0 if val > 100.0 else float(val))


def to_fixed_coord(pct: float) -> int:
    scaled = int((clamp_pct(pct) * TOUCH_FIXED_MAX) / 100.0)
    return 0 if scaled < 0 else (TOUCH_FIXED_MAX if scaled > TOUCH_FIXED_MAX else scaled)


class TouchPointerPool:
    """16-slot touch contact allocator and dispatcher compatible with Imap::touchAndroid."""

    def __init__(self, adapter: Optional[TouchAdapter] = None) -> None:
        self._lock = threading.RLock()
        self._slots: List[bool] = [False] * MAX_TOUCH_SLOTS
        self._contacts: Dict[int, tuple[float, float]] = {}
        self._fixed_contacts: Dict[int, tuple[int, int]] = {}
        self._adapter: TouchAdapter = adapter or NullTouchAdapter()
        self._listeners: List[Callable[[TouchEvent, Dict[int, tuple[float, float]]], None]] = []
        self.orientation: int = 0

    def set_adapter(self, adapter: TouchAdapter) -> None:
        with self._lock:
            self._adapter = adapter

    def add_listener(self, cb: Callable[[TouchEvent, Dict[int, tuple[float, float]]], None]) -> None:
        with self._lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def remove_listener(self, cb: Callable[[TouchEvent, Dict[int, tuple[float, float]]], None]) -> None:
        with self._lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    @property
    def active_contacts(self) -> Dict[int, tuple[float, float]]:
        with self._lock:
            return dict(self._contacts)

    def touch(self, pointer_id: int, x_pct: float, y_pct: float, *, down_or_move: bool = True, source: str = "") -> int:
        """Allocate (if pointer_id == -1) or update/release a touch pointer.

        Mirrors HD-Player.exe 0x140470710 + 0x1404708c0:
        - Pass pointer_id = -1 with down_or_move=True to acquire a free slot (0..15) and emit DOWN.
        - Pass existing pointer_id >= 0 with down_or_move=True to emit MOVE.
        - Pass existing pointer_id >= 0 with down_or_move=False to emit UP and free the slot.
        Returns the pointer_id used, or -1 if exhausted/invalid.
        """
        with self._lock:
            if not down_or_move:
                if pointer_id < 0 or pointer_id >= MAX_TOUCH_SLOTS or not self._slots[pointer_id]:
                    return -1
                rx, ry = transform_orientation(clamp_pct(x_pct), clamp_pct(y_pct), self.orientation)
                fx, fy = to_fixed_coord(rx), to_fixed_coord(ry)
                self._slots[pointer_id] = False
                self._contacts.pop(pointer_id, None)
                self._fixed_contacts.pop(pointer_id, None)
                evt = TouchEvent(pointer_id, TouchAction.UP, x_pct, y_pct, fx, fy, source=source)
                self._emit(evt)
                return pointer_id

            if pointer_id == -1:
                slot = -1
                for i in range(MAX_TOUCH_SLOTS):
                    if not self._slots[i]:
                        slot = i
                        break
                if slot == -1:
                    return -1
                self._slots[slot] = True
                action = TouchAction.DOWN
                pid = slot
            else:
                if pointer_id >= MAX_TOUCH_SLOTS:
                    return -1
                action = TouchAction.MOVE if self._slots[pointer_id] else TouchAction.DOWN
                self._slots[pointer_id] = True
                pid = pointer_id

            cx, cy = clamp_pct(x_pct), clamp_pct(y_pct)
            rx, ry = transform_orientation(cx, cy, self.orientation)
            fx, fy = to_fixed_coord(rx), to_fixed_coord(ry)
            self._contacts[pid] = (cx, cy)
            self._fixed_contacts[pid] = (fx, fy)
            evt = TouchEvent(pid, action, cx, cy, fx, fy, source=source)
            self._emit(evt)
            return pid

    def release(self, pointer_id: int, x_pct: Optional[float] = None, y_pct: Optional[float] = None, source: str = "") -> None:
        with self._lock:
            if pointer_id < 0 or pointer_id >= MAX_TOUCH_SLOTS or not self._slots[pointer_id]:
                return
            last = self._contacts.get(pointer_id, (50.0, 50.0))
            self.touch(
                pointer_id,
                last[0] if x_pct is None else x_pct,
                last[1] if y_pct is None else y_pct,
                down_or_move=False,
                source=source,
            )

    def clear_all(self) -> None:
        """Release every active touch point (mirrors imapClearTouchEvents 0x1404695d0)."""
        with self._lock:
            for pid in list(self._contacts.keys()):
                self.release(pid, source="clear_all")
            self._adapter.release_all()

    def _emit(self, evt: TouchEvent) -> None:
        snapshot = dict(self._contacts)
        self._adapter.send_touch(evt, snapshot)
        for cb in list(self._listeners):
            cb(evt, snapshot)
