"""Blue 3D arrow and pointing-hand pointers shown inside every PCM BS5 window.

Qt only applies a window's cursor while the pointer is over that window, so Windows keeps the
user's normal pointer everywhere outside the app. Inside it every arrow, hand and text pointer is one
of these two; only the resize arrows stay Windows' own, since they show which way an edge moves.
"""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QCursor, QGuiApplication, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from bs5.core.paths import get_bundle_root
from bs5.core.raw_input import is_app_pointer_lost

CURSOR_FILE = "app_cursor.png"
CURSOR_HEIGHT = 26  # logical px; the Windows arrow is ~19 px tall in its 32 px cell
_HOTSPOT = (0.0859, 0.0295)  # arrow tip as a fraction of app_cursor.png width / height

HAND_CURSOR_FILE = "app_hand_cursor.png"
HAND_CURSOR_HEIGHT = 28  # logical px; matches visual presence of the 26 px arrow pointer
_HAND_HOTSPOT = (0.4021, 0.0313)  # index fingertip as a fraction of app_hand_cursor.png width / height

_SHOW = QEvent.Type.Show
_CURSOR_CHANGE = QEvent.Type.CursorChange
_WA_SET_CURSOR = Qt.WidgetAttribute.WA_SetCursor
_POINTING_HAND = Qt.CursorShape.PointingHandCursor
_BITMAP_CURSOR = Qt.CursorShape.BitmapCursor
_HAND_SHAPES = (_POINTING_HAND, Qt.CursorShape.OpenHandCursor, Qt.CursorShape.ClosedHandCursor)
_ARROW_SHAPES = (Qt.CursorShape.ArrowCursor, Qt.CursorShape.IBeamCursor)


def sharpest_screen_dpr() -> float:
    """Scale of the sharpest monitor; pixmaps rendered at it are only ever scaled down, never up."""
    return max([s.devicePixelRatio() for s in QGuiApplication.screens()] or [1.0])


def _build_cursor(
    filename: str,
    logical_height: int,
    hotspot: tuple[float, float],
    fallback_shape: Qt.CursorShape,
) -> QCursor:
    src = QPixmap(str(get_bundle_root() / "assets" / filename))
    if src.isNull():
        return QCursor(fallback_shape)
    dpr = sharpest_screen_dpr()
    pm = src.scaledToHeight(max(1, round(logical_height * dpr)), Qt.TransformationMode.SmoothTransformation)
    pm.setDevicePixelRatio(dpr)
    width = pm.width() / dpr
    # Hot spot is in logical pixels (Qt multiplies it by each screen's scale factor).
    return QCursor(pm, round(hotspot[0] * width), round(hotspot[1] * logical_height))


@lru_cache(maxsize=1)
def app_cursor() -> QCursor:
    """The app arrow pointer; falls back to the system arrow if the asset is missing."""
    return _build_cursor(CURSOR_FILE, CURSOR_HEIGHT, _HOTSPOT, Qt.CursorShape.ArrowCursor)


@lru_cache(maxsize=1)
def app_hand_cursor() -> QCursor:
    """The app pointing-hand pointer; falls back to the system hand if the asset is missing."""
    return _build_cursor(HAND_CURSOR_FILE, HAND_CURSOR_HEIGHT, _HAND_HOTSPOT, _POINTING_HAND)


def keep_app_cursor(hwnd: int) -> None:
    """Call when Windows asks window ``hwnd`` for its pointer: put the app's back if it was replaced.

    Qt sets a pointer only when it changes, so without this a foreign one stays until the mouse leaves the window.
    """
    if not is_app_pointer_lost():
        return
    widget = QWidget.find(hwnd)
    window = widget.windowHandle() if widget is not None else None
    if window is None:
        return
    cursor = window.cursor()
    if cursor.shape() == Qt.CursorShape.ArrowCursor:  # it has none of its own
        cursor = app_cursor()
    if cursor.shape() in (Qt.CursorShape.ArrowCursor, Qt.CursorShape.BlankCursor):
        return
    window.setCursor(Qt.CursorShape.BlankCursor)
    window.setCursor(cursor)


class _WindowCursorFilter(QObject):
    """Applies the app arrow to windows and replaces the system arrow, hands and I-beam set by widgets."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._updating: set[int] = set()

    def _replace_system_cursor(self, obj: QObject) -> None:
        if not obj.testAttribute(_WA_SET_CURSOR):
            return
        shape = obj.cursor().shape()
        if shape in _HAND_SHAPES:
            cursor = app_hand_cursor()
        elif shape in _ARROW_SHAPES:
            cursor = app_cursor()
        else:
            return
        if cursor.shape() != _BITMAP_CURSOR:
            return
        key = id(obj)
        if key in self._updating:
            return
        self._updating.add(key)
        try:
            obj.setCursor(cursor)
        finally:
            self._updating.discard(key)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        etype = event.type()
        if etype == _CURSOR_CHANGE:
            if obj.isWidgetType():
                self._replace_system_cursor(obj)
        elif etype == _SHOW and obj.isWidgetType():
            if obj.testAttribute(_WA_SET_CURSOR):
                self._replace_system_cursor(obj)
            elif obj.isWindow():
                obj.setCursor(app_cursor())
        return False


def install_app_cursor(app: QApplication) -> QObject:
    """Apply the synchronized app cursors to every window and clickable control."""
    flt = _WindowCursorFilter(app)
    app.installEventFilter(flt)
    return flt
