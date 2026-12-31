"""Holds the scrcpy window inside the app and turns mouse input over it into phone touches."""

from __future__ import annotations

import ctypes
import os
from typing import Callable, Optional, Tuple

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QWidget

from bs5.core.raw_input import (
    WM_SETCURSOR,
    client_point_to_screen,
    get_client_size,
    hide_win32_cursor,
)
from bs5.core.touch_geometry import TouchGeometry, compute_content_rect, map_direct_touch_pixel
from bs5.core.win32_child import child_rect, place_child

_GWL_STYLE = -16
_WS_CLIPCHILDREN = 0x02000000
_WM_CANCELMODE = 0x001F
_WM_CAPTURECHANGED = 0x0215


def _ensure_clip_children(widget: Optional[QWidget]) -> None:
    if os.name != "nt" or QApplication.platformName() == "offscreen":
        return
    u32 = ctypes.windll.user32
    cur = widget
    while cur is not None:
        try:
            if cur.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
                hwnd = int(cur.winId())
                if hwnd:
                    style = int(u32.GetWindowLongW(ctypes.c_void_p(hwnd), _GWL_STYLE))
                    if (style & _WS_CLIPCHILDREN) == 0:
                        u32.SetWindowLongW(ctypes.c_void_p(hwnd), _GWL_STYLE, style | _WS_CLIPCHILDREN)
        except Exception:
            pass
        cur = cur.parentWidget()


class NativePreviewWidget(QWidget):
    """Black surface that hosts scrcpy's own window.

    The scrcpy window is a disabled child, so Windows sends every mouse event to this widget.
    """

    _MAPPED_MOUSE_BTNS = {
        Qt.MouseButton.LeftButton: "MouseLButton",
        Qt.MouseButton.RightButton: "MouseRButton",
        Qt.MouseButton.MiddleButton: "MouseMButton",
        Qt.MouseButton.BackButton: "MouseXButton1",
        Qt.MouseButton.ForwardButton: "MouseXButton2",
    }

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        can_direct_touch: Optional[Callable[[], bool]] = None,
        on_direct_touch: Optional[Callable[[str, float, float], bool]] = None,
        on_mapped_mouse_button: Optional[Callable[[str, bool], bool]] = None,
    ) -> None:
        super().__init__(parent)
        self._can_direct_touch = can_direct_touch
        self._on_direct_touch = on_direct_touch
        self._on_mapped_mouse_button = on_mapped_mouse_button
        self._hide_pointer = False
        self._mapped_buttons_down: set[Qt.MouseButton] = set()
        self._geometry = TouchGeometry()
        self._pointer_down = False
        self._last_norm: Optional[Tuple[float, float]] = None
        self._view_hwnd = 0

        self.setObjectName("NativePreviewWidget")
        self.setStyleSheet("QWidget#NativePreviewWidget { background-color: #000000; border: none; }")
        self.setMouseTracking(True)

    def hwnd(self) -> int:
        """Native handle the scrcpy window is placed in."""
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        handle = int(self.winId())
        _ensure_clip_children(self)
        return handle

    def attach_view(self, hwnd: int) -> None:
        self._view_hwnd = int(hwnd)
        self.sync_view_layout()

    def detach_view(self) -> None:
        self._view_hwnd = 0

    def _view_target_rect(self) -> Tuple[int, int, int, int]:
        """Where the picture belongs, in physical pixels of this widget."""
        w, h = max(1, self.width()), max(1, self.height())
        lx, ty, cw, ch = compute_content_rect(float(w), float(h), self._geometry.video_width, self._geometry.video_height)
        if cw < 1.0 or ch < 1.0:
            lx, ty, cw, ch = 0.0, 0.0, float(w), float(h)
        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
        return round(lx * dpr), round(ty * dpr), max(1, round(cw * dpr)), max(1, round(ch * dpr))

    def sync_view_layout(self) -> None:
        """Put the scrcpy window back in place; scrcpy moves and resizes itself when the phone turns."""
        if not self._view_hwnd:
            return
        target = self._view_target_rect()
        if child_rect(self._view_hwnd, int(self.winId())) != target:
            place_child(self._view_hwnd, target)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        _ensure_clip_children(self)
        self.sync_view_layout()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.sync_view_layout()

    def set_touch_geometry(self, geometry: TouchGeometry) -> None:
        if geometry == self._geometry:
            return
        self._geometry = geometry
        self.sync_view_layout()

    @property
    def hide_pointer(self) -> bool:
        return self._hide_pointer

    def set_hide_pointer(self, enabled: bool) -> None:
        flag = bool(enabled)
        if flag == self._hide_pointer:
            return
        self._hide_pointer = flag
        if not flag:
            self._release_mapped_button(Qt.MouseButton.LeftButton)
            self._release_mapped_button(Qt.MouseButton.RightButton)
            self.unsetCursor()  # back to the window's app pointer
        else:
            self.release_direct_pointer()
            self.setCursor(Qt.CursorShape.BlankCursor)
            if os.name == "nt" and QApplication.platformName() != "offscreen":
                hide_win32_cursor()

    def physical_client_size(self) -> Tuple[int, int]:
        hwnd = int(self.winId()) if self.testAttribute(Qt.WidgetAttribute.WA_WState_Created) else 0
        if hwnd and os.name == "nt" and QApplication.platformName() != "offscreen":
            cw, ch = get_client_size(hwnd)
            if cw > 0 and ch > 0:
                return cw, ch
        dpr = float(self.devicePixelRatioF() or 1.0)
        return max(0, int(round(self.width() * dpr))), max(0, int(round(self.height() * dpr)))

    def physical_screen_origin(self) -> Optional[Tuple[int, int]]:
        hwnd = int(self.winId()) if self.testAttribute(Qt.WidgetAttribute.WA_WState_Created) else 0
        if hwnd and os.name == "nt" and QApplication.platformName() != "offscreen":
            return client_point_to_screen(hwnd, 0, 0)
        return None

    def event(self, event: QEvent) -> bool:
        if event.type() in (QEvent.Type.UngrabMouse, QEvent.Type.Hide):
            self._cancel_mapped_buttons()
        return super().event(event)

    def nativeEvent(self, eventType, message):
        if (self._hide_pointer or self._mapped_buttons_down) and eventType in (
            b"windows_generic_MSG", b"windows_dispatcher_MSG"
        ):
            import ctypes.wintypes as wt

            msg = ctypes.cast(int(message), ctypes.POINTER(wt.MSG)).contents
            if self._hide_pointer and msg.message == WM_SETCURSOR:
                hide_win32_cursor()
                return True, 1
            if msg.message == _WM_CANCELMODE or (msg.message == _WM_CAPTURECHANGED and msg.lParam != msg.hWnd):
                self._cancel_mapped_buttons()
        return super().nativeEvent(eventType, message)

    @property
    def has_active_pointer(self) -> bool:
        return self._pointer_down

    def release_direct_pointer(self) -> None:
        if self._pointer_down:
            self._pointer_down = False
            if self._last_norm is not None and self._on_direct_touch is not None:
                self._on_direct_touch("up", self._last_norm[0], self._last_norm[1])
            self._last_norm = None

    def _release_mapped_button(self, button: Qt.MouseButton) -> bool:
        if button not in self._mapped_buttons_down:
            return False
        self._mapped_buttons_down.remove(button)
        if self._on_mapped_mouse_button is not None:
            self._on_mapped_mouse_button(self._MAPPED_MOUSE_BTNS[button], False)
        return True

    def _cancel_mapped_buttons(self) -> None:
        for button in tuple(self._mapped_buttons_down):
            self._release_mapped_button(button)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self.parentWidget() is not None:
            self.parentWidget().setFocus(Qt.FocusReason.MouseFocusReason)
        btn = event.button()
        if btn == Qt.MouseButton.LeftButton and not self._hide_pointer:
            pos = event.position()
            mapped = map_direct_touch_pixel(
                pos.x(), pos.y(), self.width(), self.height(), self._geometry, clamp_outside=False
            )
            if self._can_direct_touch and not self._can_direct_touch():
                super().mousePressEvent(event)
                return
            if mapped is not None and self._geometry.can_map and self._on_direct_touch is not None:
                if self._on_direct_touch("down", mapped[0], mapped[1]):
                    self._pointer_down = True
                    self._last_norm = mapped
                    event.accept()
                    return
        elif btn in self._MAPPED_MOUSE_BTNS and self._on_mapped_mouse_button is not None:
            if btn in self._mapped_buttons_down or self._on_mapped_mouse_button(self._MAPPED_MOUSE_BTNS[btn], True):
                self._mapped_buttons_down.add(btn)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._pointer_down:
            if self._can_direct_touch and not self._can_direct_touch():
                self.release_direct_pointer()
                return
            pos = event.position()
            mapped = map_direct_touch_pixel(
                pos.x(), pos.y(), self.width(), self.height(), self._geometry, clamp_outside=True
            )
            if mapped is not None and self._on_direct_touch is not None and mapped != self._last_norm:
                self._on_direct_touch("move", mapped[0], mapped[1])
                self._last_norm = mapped
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        btn = event.button()
        if self._release_mapped_button(btn):
            event.accept()
            return
        if btn == Qt.MouseButton.LeftButton and self._pointer_down:
            pos = event.position()
            mapped = (
                map_direct_touch_pixel(
                    pos.x(), pos.y(), self.width(), self.height(), self._geometry, clamp_outside=True
                )
                or self._last_norm
            )
            self._pointer_down = False
            self._last_norm = None
            if mapped is not None and self._on_direct_touch is not None:
                self._on_direct_touch("up", mapped[0], mapped[1])
            event.accept()
            return
        if btn != Qt.MouseButton.LeftButton and btn in self._MAPPED_MOUSE_BTNS and self._on_mapped_mouse_button is not None:
            if self._on_mapped_mouse_button(self._MAPPED_MOUSE_BTNS[btn], False):
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        self.mousePressEvent(event)
