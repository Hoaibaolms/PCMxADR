"""Exact BlueStacks 5 Controls editor canvas & 260px side panel (Screenshots 2 & 3).

Supports BlueStacks controls with drag-and-drop & click-to-place, draggable round Pan
control with inline sensitivity steppers (X 0.71 (Ctrl) 0.57 Y), live key binding,
Control scheme toolbar (Import/Export/Folder/Edit/Copy/Delete/Create), and Reset/Save actions.
"""

from __future__ import annotations

import copy
import os
import pathlib
import subprocess
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QEvent, QLocale, QMimeData, QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QDrag, QFocusEvent, QIntValidator, QKeyEvent, QMouseEvent, QPainter, QPen, QWheelEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from bs5.core.cfg_schema import (
    AUTO_FAMAS_SPEED_FIELDS,
    PAN_DEFAULT_SX,
    PAN_DEFAULT_SY,
    PAN_DEFAULT_X,
    PAN_DEFAULT_Y,
    USER_DATA_DIR,
    get_auto_famas_speed,
    get_pan_look_params,
    get_pan_mouse_sensitivity_pct,
    get_pan_xy_sensitivity,
    get_tap_repeat_count,
    make_default_control,
    set_pan_look_params,
)
from bs5.core.manager import ImapManager
from bs5.core.raw_input import format_key_display, resolve_qt_key_token
from bs5.ui.app_cursor import app_cursor, app_hand_cursor
from bs5.ui.control_settings_dialog import ControlSettingsDialog
from bs5.ui.settings_widgets import PageBox, solid_button, tab_label, text_box
from bs5.ui.theme import MouseSensitivitySlider, SvgIconButton, UiColors, load_pixmap, paint_key_circle, ui_font


EDITOR_CONTROL_TILES: List[Tuple[str, str, str]] = [
    ("AWSD", "EditorD-Pad", "Dpad"),
    ("Tạo phím", "EditorLargeCircle", "Tap"),
    ("Quan sát", "EditorPan", "Pan"),
    ("spam keo", "Repeat", "TapRepeat"),
    ("AUTO FAMAS", "EditorAutoFamas", "AutoFamas"),
]

# The AUTO FAMAS second spot; its key is the control's shared "Key".
AUTO_FAMAS_SPOT2_ROLE = "famas_2"
# Gear badge under AUTO FAMAS spot N (0 or 1), opening that spot's tap speed panel.
AUTO_FAMAS_GEAR_ROLE = "famas_gear_"

SINGLETON_CONTROL_TYPES = frozenset({"Dpad", "Pan"})


class ControlTileButton(QFrame):
    """76x84 dark tile in the Controls editor panel supporting click and drag-drop placement."""

    clickedType = Signal(str)

    def __init__(self, title: str, asset: str, ctrl_type: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.ctrl_type = ctrl_type
        self._drag_start: Optional[QPoint] = None
        self.setFixedSize(76, 84)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setObjectName("TileBtn")
        self.setStyleSheet(
            f"""
            QFrame#TileBtn {{
                background: {UiColors.PRIMARY_70};
                border: 1px solid {UiColors.PRIMARY_60};
                border-radius: 4px;
            }}
            QFrame#TileBtn:hover {{
                background: {UiColors.PRIMARY_60};
                border: 1px solid {UiColors.ACCENT_NORMAL};
            }}
            QFrame#TileBtn:disabled {{
                background: {UiColors.PRIMARY_80};
                border: 1px solid {UiColors.PRIMARY_70};
            }}
            """
        )

        self._opacity = QGraphicsOpacityEffect(self)
        self._opacity.setOpacity(1.0)
        self.setGraphicsEffect(self._opacity)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 10, 4, 6)
        lay.setSpacing(6)
        ico = QLabel()
        ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ico.setPixmap(load_pixmap(asset, 26, 26))
        ico.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lbl = QLabel(title)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setWordWrap(True)
        lbl.setFont(ui_font(10))
        lbl.setStyleSheet(f"color: {UiColors.PRIMARY_20}; border: none; background: transparent;")
        lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(ico)
        lay.addWidget(lbl, 1)

    def set_tile_enabled(self, enabled: bool) -> None:
        self.setEnabled(enabled)
        self._opacity.setOpacity(1.0 if enabled else 0.35)
        if enabled:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.unsetCursor()  # inherit the app pointer
        if not enabled:
            self._drag_start = None

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self.isEnabled():
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self.isEnabled():
            return
        if self._drag_start and (event.position().toPoint() - self._drag_start).manhattanLength() > 8:
            drag = QDrag(self)
            mime = QMimeData()
            mime.setText(f"bs5-control:{self.ctrl_type}")
            drag.setMimeData(mime)
            drag.exec(Qt.DropAction.CopyAction)
            self._drag_start = None
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if not self.isEnabled():
            self._drag_start = None
            return
        if self._drag_start and event.button() == Qt.MouseButton.LeftButton:
            if (event.position().toPoint() - self._drag_start).manhattanLength() <= 8:
                self.clickedType.emit(self.ctrl_type)
        self._drag_start = None
        super().mouseReleaseEvent(event)


class _RepeatCountEdit(QLineEdit):
    def focusOutEvent(self, event: QFocusEvent) -> None:
        super().focusOutEvent(event)
        self.deleteLater()


class _TapSpeedPanel(QFrame):
    """Small panel of one AUTO FAMAS spot: only its "Tốc độ bấm" 0-100 % slider."""

    closed = Signal()

    def __init__(self, ctrl: Dict[str, Any], spot: int, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setObjectName("TapSpeedPanel")
        self.setFixedWidth(200)
        self.setStyleSheet(
            f"QFrame#TapSpeedPanel {{ background: {UiColors.PRIMARY_80}; "
            f"border: 1px solid {UiColors.PRIMARY_50}; border-radius: 6px; }}"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 10)
        self.slider = MouseSensitivitySlider("Tốc độ bấm", self)
        self.slider.set_value(get_auto_famas_speed(ctrl, spot))
        lay.addWidget(self.slider)
        self.adjustSize()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        self.closed.emit()
        super().closeEvent(event)


class ControlsEditorCanvas(QWidget):
    """Interactive blueprint editor overlay positioned directly over the central viewport."""

    selectionChanged = Signal()
    modified = Signal()

    def __init__(self, manager: ImapManager, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.manager = manager
        self.gamepad_tab: bool = False
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setStyleSheet("background: transparent;")

        self._selected_ctrl: Optional[Dict[str, Any]] = None
        self._selected_role: str = "main"
        self._hovered_ctrl: Optional[Dict[str, Any]] = None
        self._editing_key: Optional[Tuple[Dict[str, Any], str]] = None
        self._dragging: Optional[Tuple[Dict[str, Any], str]] = None
        self._drag_grab: QPointF = QPointF()  # pointer minus the dragged point, kept for the whole drag
        self._settings_dlg: Optional[QWidget] = None  # ControlSettingsDialog or _TapSpeedPanel
        self._hit_boxes: List[Tuple[QRectF, Dict[str, Any], str]] = []
        self._floating_mode: bool = False

    def set_floating_mode(self, floating: bool, owner_window: Optional[QWidget] = None) -> None:
        """Toggle top-level layered Tool window so blueprint markers float over native D3D11 HWND."""
        if floating == self._floating_mode:
            return
        was_visible = self.isVisible()
        self._floating_mode = floating
        if floating:
            if owner_window is not None:
                self.setParent(owner_window)
            self.setWindowFlags(
                Qt.WindowType.Tool
                | Qt.WindowType.FramelessWindowHint
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        else:
            if owner_window is not None:
                self.setParent(owner_window)
            self.setWindowFlags(Qt.WindowType.Widget)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        if was_visible:
            self.show()

    def close_settings_dialog(self) -> None:
        if self._settings_dlg is not None:
            self._settings_dlg.close()
            self._settings_dlg = None

    def clear_selection(self) -> None:
        """Let go of every control: the keymap shown may be another game's from now on."""
        self.close_settings_dialog()
        self._selected_ctrl = self._hovered_ctrl = self._editing_key = self._dragging = None
        self.update()

    def set_gamepad_tab(self, gp: bool) -> None:
        self.gamepad_tab = gp
        self.close_settings_dialog()
        self.update()

    def _controls(self) -> List[Dict[str, Any]]:
        s = self.manager.repo.active_scheme
        return s.get("GameControls", []) if s else []

    def _px(self, pct_x: float, pct_y: float) -> Tuple[float, float]:
        return (pct_x / 100.0) * max(1, self.width()), (pct_y / 100.0) * max(1, self.height())

    def _pct(self, px_x: float, px_y: float) -> Tuple[float, float]:
        w, h = max(1, self.width()), max(1, self.height())
        return round(max(1.0, min(99.0, (px_x / w) * 100.0)), 2), round(max(1.0, min(99.0, (px_y / h) * 100.0)), 2)

    def _dpad_circle(self, ctrl: Dict[str, Any]) -> Tuple[float, float, float]:
        """Centre x, centre y and radius of the joystick ring, in canvas pixels."""
        cx, cy = self._px(float(ctrl.get("X", 16.77) or 16.77), float(ctrl.get("Y", 75.51) or 75.51))
        return cx, cy, max(24.0, (float(ctrl.get("XRadius", 8.11) or 8.11) / 100.0) * self.width())

    def _drag_point(self, ctrl: Dict[str, Any], role: str) -> QPointF:
        """Where the point that dragging `role` moves is now: a control's spot, or the joystick's resize corner."""
        ctype = ctrl.get("Type")
        if ctype == "Dpad":
            cx, cy, rad = self._dpad_circle(ctrl)
            return QPointF(cx + rad, cy + rad) if role == "scale" else QPointF(cx, cy)
        if ctype == "Pan":
            params = get_pan_look_params(ctrl)
            return QPointF(*self._px(params["x"], params["y"]))
        if role == AUTO_FAMAS_SPOT2_ROLE:
            return QPointF(*self._px(float(ctrl.get("X2", 56) or 56), float(ctrl.get("Y2", 50) or 50)))
        xf, yf = ("X1", "Y1") if ctype == "Swipe" else ("X", "Y")
        return QPointF(*self._px(float(ctrl.get(xf, 50) or 50), float(ctrl.get(yf, 50) or 50)))

    def _key_label(self, ctrl: Dict[str, Any], field: str) -> str:
        val = ctrl.get(f"{field}_alt1" if (self.gamepad_tab and field != "GamepadStick") else field, "")
        if not val and not self.gamepad_tab:
            return ""
        return format_key_display(val)

    def paintEvent(self, event) -> None:
        w, h = self.width(), self.height()
        if w <= 4 or h <= 4:
            return
        self._hit_boxes.clear()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        # Clear previous frame cleanly so alpha never accumulates over D3D11 video
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        bg_alpha = 28 if self._floating_mode else 115
        painter.fillRect(0, 0, w, h, QColor(14, 18, 38, bg_alpha))
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        pan_controls = []
        for ctrl in self._controls():
            pan_params = self._paint_control(painter, ctrl, w, h)
            if pan_params is not None:
                pan_controls.append((ctrl, pan_params))
        for ctrl, params in pan_controls:
            self._paint_pan_controls(painter, ctrl, params)
        painter.end()

    def _is_editing(self, ctrl: Dict[str, Any], field: str) -> bool:
        return self._editing_key is not None and self._editing_key[0] is ctrl and self._editing_key[1] == field

    def _paint_pill(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        text: str,
        selected: bool = False,
        editing: bool = False,
        fill: Optional[str] = None,
    ) -> QRectF:
        display_txt = text or ("..." if editing else "")
        if fill:
            border_col = QColor("#38BDF8" if editing else UiColors.WARNING if selected else "#F7FAFF")
            border_w = 2.2 if editing else 1.8 if selected else 1.2
            bg_col = QColor(fill)
            txt_col = QColor("#FFFFFF")
        elif editing:
            border_col = QColor("#38BDF8")
            border_w = 2.2
            bg_col = QColor("#0B1024")
            txt_col = QColor("#FFFFFF")
        else:
            border_col = QColor(UiColors.WARNING if selected else "#1A90FF")
            border_w = 1.8 if selected else 1.2
            bg_col = QColor("#F7FAFF")
            txt_col = QColor("#111328")
        return paint_key_circle(
            painter,
            cx,
            cy,
            display_txt,
            diameter=26.0,
            bg_color=bg_col,
            border_color=border_col,
            border_width=border_w,
            text_color=txt_col,
            max_font_px=12,
        )

    def _paint_badge(self, painter: QPainter, rect: QRectF, asset: str, ctrl: Dict[str, Any], role: str) -> None:
        painter.setPen(QPen(QColor(UiColors.PRIMARY_50), 1))
        painter.setBrush(QColor(UiColors.PRIMARY_80))
        painter.drawEllipse(rect)
        painter.drawPixmap(int(rect.left() + 3), int(rect.top() + 3), load_pixmap(asset, 10, 10))
        self._hit_boxes.append((rect, ctrl, role))

    def _paint_badge_actions(self, painter: QPainter, rect: QRectF, ctrl: Dict[str, Any]) -> None:
        # Small delete circle (top-right) & gear circle (bottom-right) on selected/hovered
        if ctrl not in (self._selected_ctrl, self._hovered_ctrl):
            return
        self._paint_badge(painter, QRectF(rect.right() - 6, rect.top() - 8, 16, 16), "CloseSmall", ctrl, "delete")
        self._paint_badge(painter, QRectF(rect.right() - 6, rect.bottom() - 8, 16, 16), "SidebarSettings", ctrl, "settings")

    def _paint_repeat_count(self, painter: QPainter, key_rect: QRectF, ctrl: Dict[str, Any]) -> None:
        text = f"×{get_tap_repeat_count(ctrl)}"
        painter.setFont(ui_font(11, bold=True))
        width = max(30, painter.fontMetrics().horizontalAdvance(text) + 12)
        x = key_rect.left() - width - 4
        if x < 0:
            x = key_rect.right() + 12
        y = max(0, min(self.height() - 20, key_rect.center().y() - 10))
        rect = QRectF(x, y, width, 20)
        painter.setPen(QPen(QColor(UiColors.PRIMARY_50), 1.0))
        painter.setBrush(QColor(UiColors.PRIMARY_90))
        painter.drawRoundedRect(rect, 4.0, 4.0)
        painter.setPen(QColor(UiColors.PRIMARY_10))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        self._hit_boxes.append((rect, ctrl, "repeat_count"))

    def _paint_pan_controls(
        self, painter: QPainter, ctrl: Dict[str, Any], params: Dict[str, Any],
    ) -> None:
        selected = ctrl is self._selected_ctrl and self._selected_role == "main"
        editing = self._is_editing(ctrl, "KeyStartStop")
        key = "..." if editing else self._key_label(ctrl, "KeyStartStop") or format_key_display(params["toggle"])
        scale = max(0.55, min(1.0, self.width() / 148.0, self.height() / 92.0))
        cx, cy = self._px(params["x"], params["y"])

        painter.save()
        painter.translate(cx, cy)
        painter.scale(scale, scale)
        transform = painter.worldTransform()

        painter.drawPixmap(-25, -25, load_pixmap("EditorPan", 50, 50, dpr=self.devicePixelRatioF()))
        paint_key_circle(
            painter, 0, 0, key,
            diameter=26,
            bg_color=QColor(UiColors.PRIMARY_90 if editing else UiColors.PRIMARY_10),
            border_color=QColor(UiColors.WARNING if selected and not editing else UiColors.ACCENT_NORMAL),
            text_color=QColor(UiColors.PRIMARY_10 if editing else UiColors.PRIMARY_100),
            max_font_px=11,
        )
        self._hit_boxes.append((transform.mapRect(QRectF(-25, -25, 50, 50)), ctrl, "main"))

        painter.setFont(ui_font(12, bold=True))
        for axis, offset in (("x", -43), ("y", 43)):
            painter.setPen(QColor(UiColors.PRIMARY_10))
            value = params[f"s{axis}"]
            painter.drawText(QRectF(offset - 18, -8, 36, 16), Qt.AlignmentFlag.AlignCenter, f"{value:.2f}")
            painter.setPen(QColor(UiColors.PRIMARY_20))
            label_x = -67 if axis == "x" else 67
            painter.drawText(QRectF(label_x - 7, -8, 14, 16), Qt.AlignmentFlag.AlignCenter, axis.upper())
            for direction, top, asset in (("up", -26, "UpArrow"), ("down", 8, "DownArrow")):
                arrow_rect = QRectF(offset - 18, top, 36, 18)
                painter.drawPixmap(offset - 6, top + 3, load_pixmap(asset, 12, 12, dpr=self.devicePixelRatioF()))
                self._hit_boxes.append((transform.mapRect(arrow_rect), ctrl, f"sens_{axis}_{direction}"))

        painter.setPen(QPen(QColor(UiColors.PRIMARY_50), 1.0))
        painter.setBrush(QColor(UiColors.PRIMARY_80))
        rect = QRectF(-8, 28, 16, 16)
        painter.drawEllipse(rect)
        painter.drawPixmap(-5, 31, load_pixmap("CloseSmall", 10, 10, dpr=self.devicePixelRatioF()))
        self._hit_boxes.append((transform.mapRect(rect), ctrl, "delete"))
        painter.restore()

    def _paint_control(
        self, painter: QPainter, ctrl: Dict[str, Any], w: int, h: int,
    ) -> Optional[Dict[str, Any]]:
        ctype = ctrl.get("Type", "")
        sel = ctrl is self._selected_ctrl

        if ctype == "Pan":
            return get_pan_look_params(ctrl)

        if ctype == "Dpad":
            cx, cy, rad = self._dpad_circle(ctrl)
            painter.setPen(QPen(QColor(UiColors.WARNING if sel else UiColors.ACCENT_NORMAL), 2.0))
            painter.setBrush(QColor(26, 144, 255, 30))
            painter.drawEllipse(QPointF(cx, cy), rad, rad)
            box = QRectF(cx - rad, cy - rad, rad * 2, rad * 2)
            self._hit_boxes.append((box, ctrl, "main"))
            off = rad * 0.56
            if self.gamepad_tab:
                self._paint_pill(painter, cx, cy, format_key_display(ctrl.get("GamepadStick", "LeftStick")), sel)
            else:
                r_up = self._paint_pill(painter, cx, cy - off, self._key_label(ctrl, "KeyUp") or "W", sel and self._selected_role == "dpad_up", editing=self._is_editing(ctrl, "KeyUp"))
                r_dn = self._paint_pill(painter, cx, cy + off, self._key_label(ctrl, "KeyDown") or "S", sel and self._selected_role == "dpad_down", editing=self._is_editing(ctrl, "KeyDown"))
                r_lt = self._paint_pill(painter, cx - off, cy, self._key_label(ctrl, "KeyLeft") or "A", sel and self._selected_role == "dpad_left", editing=self._is_editing(ctrl, "KeyLeft"))
                r_rt = self._paint_pill(painter, cx + off, cy, self._key_label(ctrl, "KeyRight") or "D", sel and self._selected_role == "dpad_right", editing=self._is_editing(ctrl, "KeyRight"))
                self._hit_boxes.extend([
                    (r_up, ctrl, "dpad_up"),
                    (r_dn, ctrl, "dpad_down"),
                    (r_lt, ctrl, "dpad_left"),
                    (r_rt, ctrl, "dpad_right"),
                ])
            # Bottom-right resize handle (matches KmmEditorDpad.qml iScaleBtn)
            scale_r = QRectF(cx + rad - 10, cy + rad - 10, 18, 18)
            painter.setPen(QPen(QColor(UiColors.ACCENT_NORMAL), 1.4))
            painter.setBrush(QColor(UiColors.PRIMARY_80))
            painter.drawRoundedRect(scale_r, 4.0, 4.0)
            scale_pm = load_pixmap("ScaleIcon", 12, 12)
            if not scale_pm.isNull():
                painter.drawPixmap(int(scale_r.left() + 3), int(scale_r.top() + 3), scale_pm)
            else:
                painter.setPen(QPen(QColor("#F7FAFF"), 1.5))
                painter.drawLine(int(scale_r.left() + 4), int(scale_r.top() + 4), int(scale_r.right() - 4), int(scale_r.bottom() - 4))
            self._hit_boxes.append((scale_r.adjusted(-3, -3, 3, 3), ctrl, "scale"))
            self._paint_badge_actions(painter, QRectF(cx + rad * 0.3, cy - rad * 0.85, 30, 30), ctrl)
            return

        if ctype == "Swipe":
            x1, y1 = self._px(float(ctrl.get("X1", 50) or 50), float(ctrl.get("Y1", 50) or 50))
            x2, y2 = self._px(float(ctrl.get("X2", 58) or 58), float(ctrl.get("Y2", 50) or 50))
            painter.setPen(QPen(QColor(UiColors.ACCENT_NORMAL), 2.0, Qt.PenStyle.DashLine))
            painter.drawLine(int(x1), int(y1), int(x2), int(y2))
            r = self._paint_pill(painter, x1, y1, self._key_label(ctrl, "Key") or "Swipe", sel, editing=self._is_editing(ctrl, "Key"))
            self._hit_boxes.append((r, ctrl, "main"))
            self._paint_badge_actions(painter, r, ctrl)
            return

        if ctype == "AutoFamas":
            x1, y1 = self._px(float(ctrl.get("X", 50) or 50), float(ctrl.get("Y", 50) or 50))
            x2, y2 = self._px(float(ctrl.get("X2", 56) or 56), float(ctrl.get("Y2", 50) or 50))
            painter.setPen(QPen(QColor(UiColors.ACCENT_NORMAL), 1.4, Qt.PenStyle.DashLine))
            painter.drawLine(int(x1), int(y1), int(x2), int(y2))
            lbl = self._key_label(ctrl, "Key")
            editing = self._is_editing(ctrl, "Key")
            red, blue = UiColors.AUTO_FAMAS_SPOTS
            r1 = self._paint_pill(painter, x1, y1, lbl, sel, editing=editing, fill=red)
            r2 = self._paint_pill(painter, x2, y2, lbl, sel, editing=editing, fill=blue)
            self._hit_boxes.append((r1, ctrl, "main"))
            self._hit_boxes.append((r2, ctrl, AUTO_FAMAS_SPOT2_ROLE))
            if ctrl in (self._selected_ctrl, self._hovered_ctrl):
                # Each spot: delete (top-right) removes the whole control; its gear (bottom-left) sets its speed.
                for spot, r in enumerate((r1, r2)):
                    self._paint_badge(painter, QRectF(r.right() - 6, r.top() - 8, 16, 16), "CloseSmall", ctrl, "delete")
                    self._paint_badge(
                        painter, QRectF(r.left() - 10, r.bottom() - 8, 16, 16), "SidebarSettings",
                        ctrl, f"{AUTO_FAMAS_GEAR_ROLE}{spot}",
                    )
            return

        # Tap, FreeLook, Script, MOBADpad, MOBASkill, Zoom, Tilt, Rotate, EdgeScroll, Scroll, MouseZoom, etc.
        cx, cy = self._px(float(ctrl.get("X", 50) or 50), float(ctrl.get("Y", 50) or 50))
        key_field = (
            "KeyActivate" if ctype == "MOBASkill" else
            "KeyMove" if ctype == "MOBADpad" else
            "KeyIn" if ctype == "Zoom" else
            "KeyClock" if ctype == "Rotate" else
            "KeyQuickSwitch" if ctype == "SmartScroll" else
            "Key"
        )
        lbl = self._key_label(ctrl, key_field)
        if not lbl and ctype not in ("Tap", "TapRepeat"):
            lbl = ctype
        r = self._paint_pill(painter, cx, cy, lbl, sel, editing=self._is_editing(ctrl, key_field))
        self._hit_boxes.append((r, ctrl, "main"))
        if ctype == "TapRepeat":
            self._paint_repeat_count(painter, r, ctrl)
        self._paint_badge_actions(painter, r, ctrl)
        return None

    def _hit_test(self, pos: QPoint) -> Optional[Tuple[Dict[str, Any], str]]:
        # Check action buttons/arrows first (reverse draw order = top-most first)
        for rect, ctrl, role in reversed(self._hit_boxes):
            if rect.contains(pos):
                return ctrl, role
        return None

    def _resolve_key_field(self, ctrl: Dict[str, Any], role: str) -> Optional[str]:
        ctype = ctrl.get("Type", "")
        if ctype == "Dpad":
            if role == "dpad_up":
                return "KeyUp"
            if role == "dpad_down":
                return "KeyDown"
            if role == "dpad_left":
                return "KeyLeft"
            if role == "dpad_right":
                return "KeyRight"
            return None
        if (
            role in ("delete", "settings", "scale", "repeat_count")
            or role.startswith("sens_")
            or role.startswith(AUTO_FAMAS_GEAR_ROLE)
        ):
            return None
        return (
            "KeyStartStop" if ctype == "Pan" else
            "KeyActivate" if ctype == "MOBASkill" else
            "KeyMove" if ctype == "MOBADpad" else
            "KeyIn" if ctype == "Zoom" else
            "KeyClock" if ctype == "Rotate" else
            "KeyQuickSwitch" if ctype == "SmartScroll" else
            "Key"
        )

    def _activate_editor_focus(self) -> None:
        if self._floating_mode:
            self.activateWindow()
        self.setFocus(Qt.FocusReason.MouseFocusReason)

    def focusNextPrevChild(self, next: bool) -> bool:  # type: ignore[override]
        # Keep Tab / Shift+Tab available as keymap bindings while editing
        if self._editing_key is not None or self._selected_ctrl is not None:
            return False
        return super().focusNextPrevChild(next)

    def event(self, ev: QEvent) -> bool:
        if (
            ev.type() == QEvent.Type.ShortcutOverride
            and (self._editing_key is not None or self._selected_ctrl is not None)
        ):
            ev.accept()
            return True
        return super().event(ev)

    _MOUSE_BTN_MAP = {
        Qt.MouseButton.LeftButton: "MouseLButton",
        Qt.MouseButton.RightButton: "MouseRButton",
        Qt.MouseButton.MiddleButton: "MouseMButton",
        Qt.MouseButton.BackButton: "MouseXButton1",
        Qt.MouseButton.ForwardButton: "MouseXButton2",
    }

    def _commit_token(self, ctrl: Dict[str, Any], field: str, tok: str) -> None:
        target = f"{field}_alt1" if self.gamepad_tab else field
        ctrl[target] = tok
        self._editing_key = None
        self.modified.emit()
        self.update()

    def _edit_repeat_count(self, ctrl: Dict[str, Any]) -> None:
        rect = next(rect for rect, item, role in self._hit_boxes if item is ctrl and role == "repeat_count")
        editor = _RepeatCountEdit(self)
        editor.setAccessibleName("Số lần chạm khi bấm nhanh")
        validator = QIntValidator(1, 2_147_483_647, editor)
        locale = QLocale.c()
        locale.setNumberOptions(QLocale.NumberOption.RejectGroupSeparator)
        validator.setLocale(locale)
        editor.setValidator(validator)
        editor.setText(str(min(validator.top(), get_tap_repeat_count(ctrl))))
        editor.setAlignment(Qt.AlignmentFlag.AlignCenter)
        editor.setFont(ui_font(11, bold=True))
        editor.setStyleSheet(
            f"QLineEdit {{ background: {UiColors.PRIMARY_90}; color: {UiColors.PRIMARY_10}; "
            f"border: 1px solid {UiColors.ACCENT_NORMAL}; border-radius: 4px; }}"
        )
        width = max(76, int(rect.width()))
        key_x, _ = self._px(float(ctrl.get("X", 50) or 50), 0.0)
        left = rect.right() - width if rect.center().x() < key_x else rect.left()
        x = max(0, min(self.width() - width, round(left)))
        y = max(0, min(self.height() - 24, round(rect.center().y() - 12)))
        editor.setGeometry(x, y, width, 24)

        def apply_count(text: str) -> None:
            if not editor.hasAcceptableInput():
                return
            ctrl["Count"] = int(text)
            self.modified.emit()
            self.update()

        editor.textEdited.connect(apply_count)
        editor.returnPressed.connect(editor.deleteLater)
        editor.show()
        editor.setFocus(Qt.FocusReason.MouseFocusReason)
        editor.selectAll()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._activate_editor_focus()
        # A click anywhere else on the canvas closes an open tap speed panel.
        if isinstance(self._settings_dlg, _TapSpeedPanel):
            self.close_settings_dialog()
        btn = event.button()
        pos = event.position().toPoint()
        hit = self._hit_test(pos)

        # If inline "bê đen" edit mode is active: Left click INSIDE that pill maps MouseLButton;
        # Right/Middle/XButton anywhere while editing maps that mouse button directly.
        if self._editing_key is not None:
            e_ctrl, e_field = self._editing_key
            if btn in (
                Qt.MouseButton.RightButton,
                Qt.MouseButton.MiddleButton,
                Qt.MouseButton.BackButton,
                Qt.MouseButton.ForwardButton,
            ):
                self._commit_token(e_ctrl, e_field, self._MOUSE_BTN_MAP[btn])
                event.accept()
                return
            if btn == Qt.MouseButton.LeftButton and hit is not None:
                h_ctrl, h_role = hit
                if h_ctrl is e_ctrl and self._resolve_key_field(h_ctrl, h_role) == e_field:
                    self._commit_token(e_ctrl, e_field, "MouseLButton")
                    event.accept()
                    return

        # Direct hover shortcut: hovering any keymap pill and clicking Middle / Side buttons maps immediately
        if btn in (Qt.MouseButton.MiddleButton, Qt.MouseButton.BackButton, Qt.MouseButton.ForwardButton) and hit is not None:
            ctrl, role = hit
            field = self._resolve_key_field(ctrl, role)
            if field is not None:
                self._selected_ctrl = ctrl
                self._selected_role = role
                self._commit_token(ctrl, field, self._MOUSE_BTN_MAP[btn])
                event.accept()
                return

        if btn == Qt.MouseButton.RightButton:
            self._editing_key = None
            if hit:
                self._selected_ctrl = hit[0]
                self._selected_role = hit[1]
                if hit[0].get("Type") == "AutoFamas":
                    self._open_tap_speed(hit[0], self._famas_spot(hit[1]))
                else:
                    self._open_settings(hit[0])
                self.update()
            return

        if btn != Qt.MouseButton.LeftButton:
            return
        self._editing_key = None
        if hit:
            ctrl, role = hit
            if role.startswith("sens_"):
                self._selected_ctrl = ctrl
                self._selected_role = role
                self._dragging = None
                _, axis, direction = role.split("_")
                sx, sy = get_pan_xy_sensitivity(ctrl)
                step = 0.10 if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier) else 0.01
                delta = step if direction == "up" else -step
                if axis == "x":
                    set_pan_look_params(ctrl, sx=sx + delta)
                else:
                    set_pan_look_params(ctrl, sy=sy + delta)
                self.modified.emit()
                self.update()
                event.accept()
                return
            if role == "delete":
                self._delete_control(ctrl)
                return
            if role.startswith(AUTO_FAMAS_GEAR_ROLE):
                self._selected_ctrl = ctrl
                self._selected_role = role
                self._dragging = None
                self._open_tap_speed(ctrl, self._famas_spot(role))
                self.update()
                event.accept()
                return
            if role == "settings":
                self._selected_ctrl = ctrl
                self._selected_role = role
                self._open_settings(ctrl)
                self.update()
                return
            self._selected_ctrl = ctrl
            self._selected_role = role
            if role == "repeat_count":
                self._dragging = None
                self._edit_repeat_count(ctrl)
                self.selectionChanged.emit()
                self.update()
                event.accept()
                return
            drag_role = "main" if role.startswith("dpad_") else role
            self._dragging = (ctrl, drag_role)
            self._drag_grab = event.position() - self._drag_point(ctrl, drag_role)
            self.selectionChanged.emit()
            self.update()
            return

        # Single left-click on empty canvas only clears selection (requires double-click to create new Tap spot)
        if self._selected_ctrl is not None:
            self._selected_ctrl = None
            self.selectionChanged.emit()
        self.update()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._activate_editor_focus()
            pos = event.position().toPoint()
            hit = self._hit_test(pos)
            if hit:
                ctrl, role = hit
                if role == "repeat_count" or role.startswith("sens_"):
                    self.mousePressEvent(event)
                    return
                field = self._resolve_key_field(ctrl, role)
                if field is not None:
                    self._selected_ctrl = ctrl
                    self._selected_role = role
                    self._editing_key = (ctrl, field)
                    self._dragging = None
                    self.selectionChanged.emit()
                    self.update()
                    event.accept()
                    return
            else:
                # Double-click on empty canvas creates a new Tap spot and enters "bê đen" key-capture mode
                px, py = self._pct(pos.x(), pos.y())
                new_tap = make_default_control("Tap", px, py)
                self._controls().append(new_tap)
                self._selected_ctrl = new_tap
                self._selected_role = "main"
                self._editing_key = (new_tap, "Key")
                self._dragging = None
                self.selectionChanged.emit()
                self.modified.emit()
                self.update()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self._editing_key is not None and not self.gamepad_tab:
            ctrl, field = self._editing_key
            tok = "MouseWheelUp" if event.angleDelta().y() > 0 else "MouseWheelDown"
            self._commit_token(ctrl, field, tok)
            event.accept()
            return
        super().wheelEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint()
        if self._dragging is not None:
            ctrl, role = self._dragging
            # Move by as much as the pointer moved, wherever the control was grabbed.
            target = event.position() - self._drag_grab
            px, py = self._pct(target.x(), target.y())
            if role == "scale":
                cx, cy, _rad = self._dpad_circle(ctrl)
                dist_px = max(24.0, ((target.x() - cx) ** 2 + (target.y() - cy) ** 2) ** 0.5 / 1.4142)
                new_rad = round(max(2.5, min(40.0, (dist_px / max(1, self.width())) * 100.0)), 2)
                ctrl["XRadius"] = new_rad
                self.modified.emit()
                self.update()
                return
            if ctrl.get("Type") == "Swipe":
                dx = px - float(ctrl.get("X1", 50) or 50)
                dy = py - float(ctrl.get("Y1", 50) or 50)
                ctrl["X1"], ctrl["Y1"] = px, py
                ctrl["X2"] = round(float(ctrl.get("X2", 58) or 58) + dx, 2)
                ctrl["Y2"] = round(float(ctrl.get("Y2", 50) or 50) + dy, 2)
            elif role == AUTO_FAMAS_SPOT2_ROLE:
                ctrl["X2"], ctrl["Y2"] = px, py
            else:
                ctrl["X"], ctrl["Y"] = px, py
            self.modified.emit()
            self.update()
            return

        hit = self._hit_test(pos)
        new_hover = hit[0] if hit else None
        hover_role = hit[1] if hit else ""
        if hover_role == "scale":
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif hover_role == "repeat_count" or hover_role.startswith("sens_"):
            self.setCursor(app_hand_cursor())
        else:
            # Canvas may float as its own Tool window, which does not inherit the main window's pointer.
            self.setCursor(app_cursor())
        if new_hover is not self._hovered_ctrl:
            self._hovered_ctrl = new_hover
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging is not None:
            self._dragging = None
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.isAutoRepeat():
            super().keyPressEvent(event)
            return
        if self._editing_key is not None:
            ctrl, field = self._editing_key
            if event.key() == Qt.Key.Key_Escape:
                self._editing_key = None
                self.update()
                event.accept()
                return
            if event.key() == Qt.Key.Key_Backspace:
                target = f"{field}_alt1" if self.gamepad_tab else field
                ctrl[target] = ""
                self._editing_key = None
                self.modified.emit()
                self.update()
                event.accept()
                return
            tok = resolve_qt_key_token(
                event.key(),
                event.text(),
                event.nativeVirtualKey(),
                event.nativeScanCode(),
            )
            if tok:
                target = f"{field}_alt1" if self.gamepad_tab else field
                ctrl[target] = tok
                self._editing_key = None
                self.modified.emit()
                self.update()
                event.accept()
            return

        if not self._selected_ctrl:
            super().keyPressEvent(event)
            return
        if event.key() == Qt.Key.Key_Delete:
            self._delete_control(self._selected_ctrl)
            return
        c = self._selected_ctrl
        field = self._resolve_key_field(c, self._selected_role)
        if not field:
            return
        tok = resolve_qt_key_token(
            event.key(),
            event.text(),
            event.nativeVirtualKey(),
            event.nativeScanCode(),
        )
        if not tok:
            return
        target = f"{field}_alt1" if self.gamepad_tab else field
        c[target] = "" if event.key() == Qt.Key.Key_Backspace else tok
        self.modified.emit()
        self.update()

    def has_control_type(self, ctype: str) -> bool:
        return any(ctrl.get("Type") == ctype for ctrl in self._controls())

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasText() and event.mimeData().text().startswith("bs5-control:"):
            ctype = event.mimeData().text().split(":", 1)[1]
            if ctype in SINGLETON_CONTROL_TYPES and self.has_control_type(ctype):
                event.ignore()
                return
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        txt = event.mimeData().text()
        if txt.startswith("bs5-control:"):
            ctype = txt.split(":", 1)[1]
            if ctype in SINGLETON_CONTROL_TYPES and self.has_control_type(ctype):
                event.ignore()
                return
            pos = event.position().toPoint()
            px, py = self._pct(pos.x(), pos.y())
            self.spawn_control(ctype, px, py)
            event.acceptProposedAction()

    def spawn_control(self, ctype: str, px: Optional[float] = None, py: Optional[float] = None) -> None:
        if ctype in SINGLETON_CONTROL_TYPES and self.has_control_type(ctype):
            return
        if px is None:
            px = PAN_DEFAULT_X if ctype == "Pan" else 50.0
        if py is None:
            py = PAN_DEFAULT_Y if ctype == "Pan" else 50.0
        ctrl = make_default_control(ctype, px, py)
        self._controls().append(ctrl)
        self._selected_ctrl = ctrl
        self._selected_role = "main"
        self._editing_key = (ctrl, "Key") if ctype in ("Tap", "TapRepeat", "AutoFamas") else None
        self._activate_editor_focus()
        self.selectionChanged.emit()
        self.modified.emit()
        self.update()

    def _delete_control(self, ctrl: Dict[str, Any]) -> None:
        ctrls = self._controls()
        if ctrl in ctrls:
            ctrls.remove(ctrl)
        if self._editing_key is not None and self._editing_key[0] is ctrl:
            self._editing_key = None
        if self._selected_ctrl is ctrl:
            self._selected_ctrl = None
        if self._hovered_ctrl is ctrl:
            self._hovered_ctrl = None
        self.close_settings_dialog()
        self.modified.emit()
        self.update()

    @staticmethod
    def _famas_spot(role: str) -> int:
        """AUTO FAMAS spot (0 or 1) a hit role belongs to."""
        if role == AUTO_FAMAS_SPOT2_ROLE or role == f"{AUTO_FAMAS_GEAR_ROLE}1":
            return 1
        return 0

    def _open_tap_speed(self, ctrl: Dict[str, Any], spot: int) -> None:
        self.close_settings_dialog()
        panel = _TapSpeedPanel(ctrl, spot, self)
        field = AUTO_FAMAS_SPEED_FIELDS[spot]

        def apply_speed(value: int) -> None:
            ctrl[field] = int(value)
            self.modified.emit()

        def forget_panel() -> None:
            if self._settings_dlg is panel:
                self._settings_dlg = None

        panel.slider.valueChanged.connect(apply_speed)
        panel.closed.connect(forget_panel)
        xf, yf = ("X2", "Y2") if spot else ("X", "Y")
        cx, cy = self._px(float(ctrl.get(xf, 50) or 50), float(ctrl.get(yf, 50) or 50))
        x = max(8, min(self.width() - panel.width() - 8, round(cx - panel.width() / 2)))
        y = round(cy + 28)
        if y + panel.height() > self.height() - 8:
            y = round(cy - 28 - panel.height())
        panel.move(x, max(8, y))
        panel.show()
        panel.raise_()
        panel.slider.slider.setFocus(Qt.FocusReason.PopupFocusReason)
        self._settings_dlg = panel

    def _open_settings(self, ctrl: Dict[str, Any]) -> None:
        self.close_settings_dialog()
        dlg = ControlSettingsDialog(ctrl, gamepad_tab=self.gamepad_tab, parent=self)
        cx, cy = self._px(float(ctrl.get("X", 50) or 50), float(ctrl.get("Y", 50) or 50))
        # Place left of the control if on the right half so we don't cover Pan/Fire badges
        if cx > self.width() * 0.52:
            x = int(max(12, min(self.width() - dlg.width() - 12, cx - dlg.width() - 36)))
        else:
            x = int(max(12, min(self.width() - dlg.width() - 12, cx + 36)))
        y = int(max(12, min(self.height() - dlg.height() - 12, cy - 120)))
        dlg.move(x, y)
        dlg.changed.connect(lambda: (self.modified.emit(), self.update()))
        dlg.deleteRequested.connect(self._delete_control)
        dlg.closed.connect(lambda: setattr(self, "_settings_dlg", None))
        dlg.show()
        self._settings_dlg = dlg


class _PcmNumericStepper(QWidget):
    """Numeric sensitivity input paired with stacked up/down buttons matching Quan sat screenshot."""

    valueChanged = Signal(float)
    textInvalid = Signal()

    def __init__(
        self,
        value: float = 1.0,
        minimum: float = 0.1,
        maximum: float = 5.0,
        step: float = 0.05,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._min = float(minimum)
        self._max = float(maximum)
        self._step = float(step)
        self._value = max(self._min, min(self._max, float(value)))
        self._syncing = False
        self.setFixedHeight(26)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)

        self.setMinimumWidth(0)
        self.edit = QLineEdit(f"{self._value:.2f}", self)
        self.edit.setMinimumWidth(0)
        self.edit.setFixedHeight(26)
        self.edit.setFont(ui_font(11))
        self.edit.setStyleSheet(
            "QLineEdit { background: #F8FAFC; color: #0F172A; border: 1px solid #94A3B8; "
            "border-radius: 3px; padding: 0px 6px; }"
            "QLineEdit:disabled { background: #334155; color: #94A3B8; border-color: #475569; }"
        )
        self.edit.editingFinished.connect(self._on_editing_finished)
        lay.addWidget(self.edit, 1)

        btn_col = QWidget(self)
        btn_col.setFixedWidth(22)
        btn_lay = QVBoxLayout(btn_col)
        btn_lay.setContentsMargins(0, 0, 0, 0)
        btn_lay.setSpacing(1)
        btn_style = (
            "QPushButton { background: #E2E8F0; color: #0F172A; border: 1px solid #94A3B8; "
            "border-radius: 2px; font-size: 9px; padding: 0px; }"
            "QPushButton:hover { background: #FFFFFF; }"
            "QPushButton:pressed { background: #CBD5E1; }"
            "QPushButton:disabled { background: #334155; color: #64748B; border-color: #475569; }"
        )
        self.btn_up = QPushButton("▲", btn_col)
        self.btn_dn = QPushButton("▼", btn_col)
        for b in (self.btn_up, self.btn_dn):
            b.setFixedSize(22, 12)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(app_hand_cursor())
            b.setStyleSheet(btn_style)
        self.btn_up.clicked.connect(lambda: self._step_by(self._step))
        self.btn_dn.clicked.connect(lambda: self._step_by(-self._step))
        btn_lay.addWidget(self.btn_up)
        btn_lay.addWidget(self.btn_dn)
        lay.addWidget(btn_col)

    def value(self) -> float:
        return self._value

    def set_value(self, val: float, *, emit: bool = False) -> None:
        clamped = round(max(self._min, min(self._max, float(val))), 2)
        self._value = clamped
        self._syncing = True
        try:
            self.edit.setText(f"{clamped:.2f}")
        finally:
            self._syncing = False
        if emit:
            self.valueChanged.emit(clamped)

    def _step_by(self, delta: float) -> None:
        self.set_value(round(self._value + delta, 2), emit=True)

    def _on_editing_finished(self) -> None:
        if self._syncing:
            return
        raw = self.edit.text().strip().replace(",", ".")
        try:
            v = float(raw)
        except ValueError:
            self.textInvalid.emit()
            self.set_value(self._value, emit=False)
            return
        if v < self._min or v > self._max:
            self.textInvalid.emit()
            return
        self.set_value(v, emit=True)


def _prompt_text(text: str) -> QLabel:
    """The words of a box without a title: they stay clear of the X beside their first line."""
    label = tab_label(text)
    label.setWordWrap(True)
    label.setContentsMargins(0, 3, 32, 0)
    return label


class _EditorPrompt(QDialog):
    """A question over the dimmed app window; X and Esc answer no.

    A window of its own: with a phone picture the map floats above everything inside the app window.
    """

    def __init__(
        self,
        window: QWidget,
        title: str,
        content: QWidget,
        yes: QPushButton,
        no: Optional[QPushButton] = None,
        other: Optional[QPushButton] = None,
        *,
        show_title: bool = True,
    ) -> None:
        super().__init__(window, Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setWindowTitle(title)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        page = PageBox(self, title if show_title else "", content, yes, no, other)
        self.btn_x = page.btn_x
        yes.setDefault(True)  # Enter
        yes.clicked.connect(self.accept)
        if no is not None:
            no.clicked.connect(self.reject)
        self.btn_x.clicked.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(page)
        page.show()
        self.setGeometry(window.geometry())

    def answer(self) -> int:
        """Ask once and wait for the answer."""
        result = self.exec()
        self.deleteLater()
        return result


class SavePrompt(_EditorPrompt):
    """Asks what to do with unsaved map changes."""

    DISCARDED = 2  # next to QDialog's Accepted (save) and Rejected (keep editing: X, Esc)

    def __init__(self, window: QWidget) -> None:
        self.btn_save = solid_button("Lưu thay đổi", UiColors.ACCENT_NORMAL, UiColors.ACCENT_HOVER, UiColors.ACCENT_CLICK)
        self.btn_discard = solid_button("Không lưu", UiColors.DANGER_NORMAL, UiColors.DANGER_HOVER, UiColors.DANGER_CLICK)
        self.btn_stay = solid_button("Ở lại", UiColors.PRIMARY_50, UiColors.PRIMARY_40, UiColors.PRIMARY_60)
        text = tab_label("Bạn có muốn lưu thay đổi map phím trước khi đóng không?")
        super().__init__(window, "Lưu thay đổi", text, self.btn_save, self.btn_stay, self.btn_discard)
        self.btn_discard.clicked.connect(lambda: self.done(self.DISCARDED))


class NamePrompt(_EditorPrompt):
    """Asks for a keymap's name; without one it cannot be answered yes."""

    def __init__(self, window: QWidget, title: str, yes: str, name: str) -> None:
        label = tab_label("Tên keymap")
        label.setFixedHeight(24)  # as high as the X on the same line
        self.edit = text_box(label.text())
        self.edit.setText(name)
        self.edit.selectAll()
        self.btn_ok = solid_button(yes, UiColors.ACCENT_NORMAL, UiColors.ACCENT_HOVER, UiColors.ACCENT_CLICK)
        self.btn_cancel = solid_button("Hủy", UiColors.PRIMARY_50, UiColors.PRIMARY_40, UiColors.PRIMARY_60)
        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(label)
        lay.addWidget(self.edit)
        super().__init__(window, title, content, self.btn_ok, self.btn_cancel, show_title=False)
        self.edit.textChanged.connect(lambda text: self.btn_ok.setEnabled(bool(text.strip())))
        self.edit.setFocus()

    @classmethod
    def ask(cls, window: QWidget, title: str, yes: str, name: str) -> Optional[str]:
        """The name that was typed; None when the user backed out."""
        prompt = cls(window, title, yes, name)
        return prompt.edit.text().strip() if prompt.answer() == QDialog.DialogCode.Accepted else None


class ResetPrompt(_EditorPrompt):
    """Asks before the selected keymap's keys are thrown away; Enter keeps them."""

    def __init__(self, window: QWidget, text: str) -> None:
        self.btn_reset = solid_button("Reset", UiColors.DANGER_NORMAL, UiColors.DANGER_HOVER, UiColors.DANGER_CLICK)
        self.btn_cancel = solid_button("Hủy", UiColors.PRIMARY_50, UiColors.PRIMARY_40, UiColors.PRIMARY_60)
        super().__init__(window, "Reset keymap", _prompt_text(text), self.btn_reset, self.btn_cancel, show_title=False)
        self.btn_cancel.setDefault(True)


class NoticePrompt(_EditorPrompt):
    """Says something; there is nothing to choose."""

    def __init__(self, window: QWidget, title: str, text: str) -> None:
        self.btn_ok = solid_button("Đã hiểu", UiColors.ACCENT_NORMAL, UiColors.ACCENT_HOVER, UiColors.ACCENT_CLICK)
        super().__init__(window, title, _prompt_text(text), self.btn_ok, show_title=False)


class ControlsEditorPanel(QFrame):
    """Exact 260px right side panel for Controls editor + Quan sat PCM settings card."""

    closeRequested = Signal()

    def __init__(self, manager: ImapManager, canvas: ControlsEditorCanvas, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.manager = manager
        self.canvas = canvas
        self._dirty = False
        self._syncing_pcm = False
        self._recording_toggle_key = False
        self._backup_data: Optional[Dict[str, Any]] = None

        self.setObjectName("ControlsEditorPanel")
        self.setFixedWidth(280)
        self.setStyleSheet(
            f"""
            QFrame#ControlsEditorPanel {{
                background: {UiColors.PRIMARY_80};
                border-left: 1px solid {UiColors.PRIMARY_60};
            }}
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 10)
        root.setSpacing(8)

        # Header
        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        lbl_title = QLabel("Controls editor")
        lbl_title.setFont(ui_font(14, bold=True))
        self.btn_help = SvgIconButton("TitlebarHelp", btn_size=26, icon_size=18, tooltip="Trợ giúp")
        self.btn_help.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self.btn_close = QPushButton("✕")
        self.btn_close.setFixedSize(28, 28)
        self.btn_close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_close.setCursor(app_hand_cursor())
        self.btn_close.setToolTip("Đóng bảng map phím")
        self.btn_close.setFont(ui_font(15, bold=True))
        self.btn_close.setStyleSheet(
            f"""
            QPushButton {{
                background: {UiColors.PRIMARY_70};
                color: #FFFFFF;
                border: 1px solid {UiColors.PRIMARY_50};
                border-radius: 4px;
                padding: 0px;
            }}
            QPushButton:hover {{
                background: #E81123;
                border-color: #FF4D5A;
                color: #FFFFFF;
            }}
            QPushButton:pressed {{
                background: #C50F1F;
            }}
            """
        )
        self.btn_help.clicked.connect(self._on_help_clicked)
        self.btn_close.clicked.connect(self._on_close_clicked)
        hdr.addWidget(lbl_title)
        hdr.addStretch(1)
        hdr.addWidget(self.btn_help)
        hdr.addWidget(self.btn_close)
        root.addLayout(hdr)

        # Control scheme toolbar + icons
        cs_row = QHBoxLayout()
        cs_row.setSpacing(4)
        lbl_cs = QLabel("Control scheme")
        lbl_cs.setFont(ui_font(12, bold=True))
        btn_cloud = SvgIconButton("CloudUpdate", btn_size=22, icon_size=16, tooltip="Reload preset schemes")
        btn_import = SvgIconButton("Import", btn_size=22, icon_size=16, tooltip="Import scheme (.cfg)")
        btn_export = SvgIconButton("Export", btn_size=22, icon_size=16, tooltip="Export scheme (.cfg)")
        btn_folder = SvgIconButton("OpenFolder", btn_size=22, icon_size=16, tooltip="Open UserData folder")
        btn_cloud.clicked.connect(self._on_reset_clicked)
        btn_import.clicked.connect(self._on_import)
        btn_export.clicked.connect(self._on_export)
        btn_folder.clicked.connect(self._on_open_folder)
        cs_row.addWidget(lbl_cs)
        cs_row.addStretch(1)
        cs_row.addWidget(btn_cloud)
        cs_row.addWidget(btn_import)
        cs_row.addWidget(btn_export)
        cs_row.addWidget(btn_folder)
        root.addLayout(cs_row)

        # Scheme combobox + small profile management actions
        sch_row = QHBoxLayout()
        sch_row.setSpacing(4)
        self.cmb_scheme = QComboBox()
        self.cmb_scheme.setFont(ui_font(12))
        self.cmb_scheme.currentIndexChanged.connect(self._on_scheme_changed)
        self.btn_rename = SvgIconButton("EditIcon", btn_size=22, icon_size=14, tooltip="Đổi tên keymap đang chọn")
        self.btn_copy = SvgIconButton("Copy", btn_size=22, icon_size=14, tooltip="Sao chép keymap đang chọn")
        self.btn_del = SvgIconButton("DeleteSmall", btn_size=22, icon_size=14, tooltip="Xóa keymap đang chọn")
        self.btn_rename.clicked.connect(self._on_rename_scheme)
        self.btn_copy.clicked.connect(self._on_duplicate_scheme)
        self.btn_del.clicked.connect(self._on_delete_scheme)
        sch_row.addWidget(self.cmb_scheme, 1)
        sch_row.addWidget(self.btn_rename)
        sch_row.addWidget(self.btn_copy)
        sch_row.addWidget(self.btn_del)
        root.addLayout(sch_row)

        # Scroll area holding the control tiles and Quan sat settings card
        self._scroll = QScrollArea()
        scroll = self._scroll
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("background: transparent; border: none;")
        scroll_body = QWidget()
        scroll_body.setMinimumWidth(0)
        scroll_body.setStyleSheet("background: transparent;")
        scroll_lay = QVBoxLayout(scroll_body)
        scroll_lay.setContentsMargins(0, 0, 0, 16)
        scroll_lay.setSpacing(10)

        grid_wrap = QWidget()
        grid_wrap.setMinimumWidth(0)
        grid_wrap.setStyleSheet("background: transparent;")
        grid = QGridLayout(grid_wrap)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(6)
        self._tiles: Dict[str, ControlTileButton] = {}
        for idx, (title, asset, ctype) in enumerate(EDITOR_CONTROL_TILES):
            tile = ControlTileButton(title, asset, ctype)
            tile.clickedType.connect(lambda ct=ctype: self.canvas.spawn_control(ct))
            self._tiles[ctype] = tile
            grid.addWidget(tile, idx // 3, idx % 3)
        scroll_lay.addWidget(grid_wrap)

        # Quan sat (PCM V9) settings card matching screenshot layout
        self.pcm_card = QFrame()
        self.pcm_card.setObjectName("QuanSatCard")
        self.pcm_card.setMinimumWidth(0)
        self.pcm_card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.pcm_card.setStyleSheet(
            f"""
            QFrame#QuanSatCard {{
                background: #1B1E34;
                border: 1px solid {UiColors.PRIMARY_50};
                border-radius: 6px;
            }}
            """
        )
        card = QVBoxLayout(self.pcm_card)
        card.setContentsMargins(8, 16, 8, 8)
        card.setSpacing(7)

        field_label_font = ui_font(13)
        key_row = QHBoxLayout()
        key_row.setSpacing(6)
        lbl_toggle = QLabel("Phím ẩn/hiện chuột")
        lbl_toggle.setMinimumWidth(0)
        lbl_toggle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl_toggle.setFont(field_label_font)
        lbl_toggle.setStyleSheet("color: #E2E8F0; background: transparent; border: none;")
        self.btn_pcm_toggle = QPushButton("Ctrl")
        self.btn_pcm_toggle.setFixedSize(104, 32)
        self.btn_pcm_toggle.setCursor(app_hand_cursor())
        self.btn_pcm_toggle.setFont(ui_font(13, bold=True))
        self.btn_pcm_toggle.setStyleSheet(
            "QPushButton { background: #E2E8F0; color: #0F172A; border: 1px solid #94A3B8; border-radius: 3px; }"
            "QPushButton:hover { background: #FFFFFF; }"
            "QPushButton:disabled { background: #334155; color: #94A3B8; border-color: #475569; }"
        )
        self.btn_pcm_toggle.clicked.connect(self._start_toggle_key_capture)
        key_row.addWidget(lbl_toggle, 1)
        key_row.addWidget(self.btn_pcm_toggle)
        card.addLayout(key_row)

        self.mouse_sensitivity = MouseSensitivitySlider()
        self.mouse_sensitivity.valueChanged.connect(self._on_mouse_sensitivity_changed)
        card.addWidget(self.mouse_sensitivity)

        # Row: Sensitivity X | Sensitivity Y
        sens_grid = QGridLayout()
        sens_grid.setContentsMargins(0, 0, 0, 0)
        sens_grid.setHorizontalSpacing(8)
        sens_grid.setVerticalSpacing(2)
        sens_grid.setColumnStretch(0, 1)
        sens_grid.setColumnStretch(1, 1)
        lbl_style = "color: #CBD5E1; background: transparent; border: none;"
        lbl_sx = QLabel("Sensitivity X")
        lbl_sy = QLabel("Sensitivity Y")
        for lbl in (lbl_sx, lbl_sy):
            lbl.setMinimumWidth(0)
            lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lbl.setFont(field_label_font)
            lbl.setStyleSheet(lbl_style)
        self.step_sens_x = _PcmNumericStepper(PAN_DEFAULT_SX, 0.01, 10.0, 0.01)
        self.step_sens_y = _PcmNumericStepper(PAN_DEFAULT_SY, 0.01, 10.0, 0.01)
        self.step_sens_x.valueChanged.connect(lambda v: self._on_pcm_sens_changed(sx=v))
        self.step_sens_y.valueChanged.connect(lambda v: self._on_pcm_sens_changed(sy=v))
        self.step_sens_x.textInvalid.connect(self._show_pcm_validation_error)
        self.step_sens_y.textInvalid.connect(self._show_pcm_validation_error)
        sens_grid.addWidget(lbl_sx, 0, 0)
        sens_grid.addWidget(lbl_sy, 0, 1)
        sens_grid.addWidget(self.step_sens_x, 1, 0)
        sens_grid.addWidget(self.step_sens_y, 1, 1)
        card.addLayout(sens_grid)

        # Row: Latency profile (adaptive)
        lbl_lat = QLabel("Latency profile (adaptive)")
        lbl_lat.setMinimumWidth(0)
        lbl_lat.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl_lat.setFont(ui_font(9))
        lbl_lat.setStyleSheet(lbl_style)
        card.addWidget(lbl_lat)
        lbl_lat.hide()
        self.cmb_latency = QComboBox()
        self.cmb_latency.setMinimumWidth(0)
        self.cmb_latency.setFixedHeight(25)
        self.cmb_latency.setFont(ui_font(10))
        self.cmb_latency.addItem("PRO MAX (2 ms)")
        self.cmb_latency.setEnabled(False)
        self.cmb_latency.setStyleSheet(
            "QComboBox { background: #E2E8F0; color: #0F172A; border: 1px solid #94A3B8; "
            "border-radius: 3px; padding: 0px 6px; }"
        )
        card.addWidget(self.cmb_latency)
        self.cmb_latency.hide()

        # Telemetry + validation notice
        self.lbl_usb_avg = QLabel("Last USB handler average: -- ms (not display latency)")
        self.lbl_usb_avg.setMinimumWidth(0)
        self.lbl_usb_avg.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_usb_avg.setWordWrap(True)
        self.lbl_usb_avg.setFont(ui_font(9))
        self.lbl_usb_avg.setStyleSheet("color: #94A3B8; background: transparent; border: none;")
        card.addWidget(self.lbl_usb_avg)
        self.lbl_usb_avg.hide()

        self.lbl_pcm_err = QLabel("")
        self.lbl_pcm_err.setMinimumWidth(0)
        self.lbl_pcm_err.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_pcm_err.setWordWrap(True)
        self.lbl_pcm_err.setFont(ui_font(9))
        self.lbl_pcm_err.setStyleSheet("color: #F87171; background: transparent; border: none;")
        self.lbl_pcm_err.hide()
        card.addWidget(self.lbl_pcm_err)

        # Leave room for more editor controls above the settings card.
        scroll_lay.addSpacing(40)
        scroll_lay.addStretch(1)
        scroll_lay.addWidget(self.pcm_card)

        scroll.setWidget(scroll_body)
        root.addWidget(scroll, 1)

        # Footer Reset / Save
        lbl_act = QLabel("Current configuration actions")
        lbl_act.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_act.setFont(ui_font(10))
        lbl_act.setStyleSheet(f"color: {UiColors.PRIMARY_20};")
        root.addWidget(lbl_act)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.btn_reset = QPushButton("Reset")
        self.btn_save = QPushButton("Save")
        for b in (self.btn_reset, self.btn_save):
            b.setFixedHeight(28)
            b.setCursor(app_hand_cursor())
            b.setFont(ui_font(12, bold=True))
        self.btn_reset.setStyleSheet(
            f"QPushButton {{ background: {UiColors.DANGER_NORMAL}; border: none; border-radius: 4px; color: #FFFFFF; }}"
            f"QPushButton:hover {{ background: {UiColors.DANGER_HOVER}; }}"
        )
        self.btn_save.setStyleSheet(
            f"QPushButton {{ background: {UiColors.ACCENT_NORMAL}; border: none; border-radius: 4px; color: #FFFFFF; }}"
            f"QPushButton:hover {{ background: {UiColors.ACCENT_HOVER}; }}"
            f"QPushButton:disabled {{ background: {UiColors.PRIMARY_60}; color: {UiColors.PRIMARY_30}; }}"
        )
        self.btn_reset.clicked.connect(self._on_reset_clicked)
        self.btn_save.clicked.connect(self._on_save_clicked)
        foot.addWidget(self.btn_reset, 1)
        foot.addWidget(self.btn_save, 1)
        root.addLayout(foot)

        self.canvas.modified.connect(self._on_canvas_modified)
        self.manager.add_change_listener(self.sync_schemes)
        self._sync_tile_states()
        self.sync_pcm_form()

    @property
    def has_changes(self) -> bool:
        return self._dirty

    def begin_session(self) -> None:
        self.canvas.clear_selection()
        self._backup_data = copy.deepcopy(self.manager.repo.data)
        self._dirty = False
        self._recording_toggle_key = False
        self.btn_save.setEnabled(False)
        self.sync_schemes()
        self.sync_pcm_form()

    def set_usb_handler_average(self, ewma_ms: float) -> None:
        if ewma_ms > 0.0:
            self.lbl_usb_avg.setText(f"Last USB handler average: {ewma_ms:.1f} ms (not display latency)")
        else:
            self.lbl_usb_avg.setText("Last USB handler average: -- ms (not display latency)")

    def _on_canvas_modified(self) -> None:
        self._mark_dirty()
        self._sync_tile_states()
        self.sync_pcm_form()
        if self.manager.pcm_engine is not None:
            self.manager.pcm_engine.update_scheme(self.manager.repo.active_scheme)

    def _start_toggle_key_capture(self) -> None:
        pan = self.manager.primary_pan_cfg
        if pan is None:
            return
        self._recording_toggle_key = True
        self.btn_pcm_toggle.setText("Nhấn phím...")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFocus()

    def focusNextPrevChild(self, next: bool) -> bool:  # type: ignore[override]
        if self._recording_toggle_key:
            return False
        return super().focusNextPrevChild(next)

    def event(self, ev: QEvent) -> bool:
        if ev.type() == QEvent.Type.ShortcutOverride and self._recording_toggle_key:
            ev.accept()
            return True
        return super().event(ev)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._recording_toggle_key:
            btn = event.button()
            if btn in (
                Qt.MouseButton.MiddleButton,
                Qt.MouseButton.BackButton,
                Qt.MouseButton.ForwardButton,
            ):
                tok = ControlsEditorCanvas._MOUSE_BTN_MAP.get(btn, "")
                self._recording_toggle_key = False
                pan = self.manager.primary_pan_cfg
                if tok and pan is not None:
                    set_pan_look_params(pan, toggle=tok)
                    self._apply_pcm_edit()
                else:
                    self.sync_pcm_form()
                event.accept()
                return
            self._recording_toggle_key = False
            self.sync_pcm_form()
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._recording_toggle_key:
            event.accept()
            if event.isAutoRepeat():
                return
            self._recording_toggle_key = False
            if event.key() == Qt.Key.Key_Escape:
                self.sync_pcm_form()
                return
            tok = resolve_qt_key_token(
                event.key(),
                event.text(),
                event.nativeVirtualKey(),
                event.nativeScanCode(),
            )
            pan = self.manager.primary_pan_cfg
            if tok and pan is not None:
                set_pan_look_params(pan, toggle=tok)
                self._apply_pcm_edit()
            else:
                self.sync_pcm_form()
            return
        super().keyPressEvent(event)

    def _show_pcm_validation_error(self) -> None:
        self.lbl_pcm_err.setText("Độ nhạy X và Y phải nằm trong khoảng 0,01 đến 10.")
        self.lbl_pcm_err.show()

    def _clear_pcm_validation_error(self) -> None:
        self.lbl_pcm_err.clear()
        self.lbl_pcm_err.hide()

    def _on_pcm_sens_changed(self, *, sx: Optional[float] = None, sy: Optional[float] = None) -> None:
        if self._syncing_pcm:
            return
        pan = self.manager.primary_pan_cfg
        if pan is None:
            return
        self._clear_pcm_validation_error()
        set_pan_look_params(pan, sx=sx, sy=sy)
        self._apply_pcm_edit()

    def _on_mouse_sensitivity_changed(self, value: int) -> None:
        self.manager.set_pan_sensitivity(mouse_sensitivity_pct=value, save=False)
        self._mark_dirty()

    def _apply_pcm_edit(self) -> None:
        self._mark_dirty()
        if self.manager.pcm_engine is not None:
            self.manager.pcm_engine.update_scheme(self.manager.repo.active_scheme)
        self.canvas.update()
        self.manager.notify_changed()

    def sync_pcm_form(self) -> None:
        pan = self.manager.primary_pan_cfg
        has_pan = pan is not None
        self._syncing_pcm = True
        try:
            for w in (
                self.btn_pcm_toggle,
                self.mouse_sensitivity,
                self.step_sens_x,
                self.step_sens_y,
            ):
                w.setEnabled(has_pan)
            self.mouse_sensitivity.set_value(get_pan_mouse_sensitivity_pct(pan))
            if not has_pan:
                self.btn_pcm_toggle.setText("--")
                self._clear_pcm_validation_error()
                return
            params = get_pan_look_params(pan)
            if not self._recording_toggle_key:
                self.btn_pcm_toggle.setText(format_key_display(params["toggle"]))
            self.step_sens_x.set_value(params["sx"], emit=False)
            self.step_sens_y.set_value(params["sy"], emit=False)
            self._clear_pcm_validation_error()
        finally:
            self._syncing_pcm = False

    def _sync_tile_states(self) -> None:
        for ctype, tile in self._tiles.items():
            blocked = ctype in SINGLETON_CONTROL_TYPES and self.canvas.has_control_type(ctype)
            tile.set_tile_enabled(not blocked)

    def _mark_dirty(self) -> None:
        self._dirty = True
        self.btn_save.setEnabled(True)

    def sync_schemes(self) -> None:
        self.cmb_scheme.blockSignals(True)
        self.cmb_scheme.clear()
        for i, s in enumerate(self.manager.repo.schemes):
            self.cmb_scheme.addItem(s.get("Name", f"Scheme {i+1}"))
        idx = self.manager.repo.active_scheme_index
        if idx >= 0:
            self.cmb_scheme.setCurrentIndex(idx)
        self.cmb_scheme.blockSignals(False)
        self._sync_tile_states()
        self.sync_pcm_form()

    def _on_scheme_changed(self, idx: int) -> None:
        if idx >= 0:
            self.manager.repo.select_scheme(idx)
            self.manager.reload_active_scheme()
            self.canvas.close_settings_dialog()
            self.canvas.update()

    def _on_save_clicked(self) -> None:
        self.manager.repo.save()
        self.manager.reload_active_scheme()
        self._backup_data = copy.deepcopy(self.manager.repo.data)
        self._dirty = False
        self.btn_save.setEnabled(False)

    def _on_help_clicked(self) -> None:
        NoticePrompt(
            self.window(),
            "Trợ giúp",
            "Kéo một ô bên phải vào màn hình để thêm phím, hoặc nhấp đúp vào chỗ trống để thêm nút bấm."
            " Kéo tâm Quan sát để đổi chỗ chạm khi xoay màn.",
        ).answer()

    def _on_reset_clicked(self) -> None:
        scheme = self.manager.repo.active_scheme
        prompt = ResetPrompt(
            self.window(),
            "Keymap đang chọn sẽ về phím mặc định của Free Fire.\nMọi thay đổi của bạn sẽ mất."
            if self.manager.repo.is_free_fire
            else "Keymap đang chọn sẽ bị xóa hết phím.\nMọi thay đổi của bạn sẽ mất.",
        )
        # The phone may have opened another game, with its own keymap, while the question was up.
        if prompt.answer() == QDialog.DialogCode.Accepted and scheme is self.manager.repo.active_scheme:
            self.canvas.close_settings_dialog()
            self.manager.repo.reset_to_default()
            self.manager.reload_active_scheme()
            self._dirty = False
            self.btn_save.setEnabled(False)
            self.canvas.update()

    def _on_rename_scheme(self) -> None:
        scheme = self.manager.repo.active_scheme
        if scheme is None:
            return
        old = scheme.get("Name", "")
        name = NamePrompt.ask(self.window(), "Đổi tên keymap", "Đổi tên", old)
        # The phone may have opened another game, with its own keymap, while the question was up.
        if name in (None, old) or scheme is not self.manager.repo.active_scheme:
            return
        scheme["Name"] = name
        if self._dirty:  # goes with the other unsaved changes: Save keeps it, "Không lưu" drops it
            self.sync_schemes()
        else:
            self._on_save_clicked()

    def _on_duplicate_scheme(self) -> None:
        idx = self.manager.repo.active_scheme_index
        cur_name = self.manager.repo.scheme_names[idx] if idx >= 0 else "Custom"
        name = NamePrompt.ask(self.window(), "Sao chép keymap", "Sao chép", f"{cur_name} Copy")
        if name is not None:
            self.manager.repo.create_scheme(name, copy_from_index=idx)
            self.manager.reload_active_scheme()
            self.canvas.update()

    def _on_delete_scheme(self) -> None:
        idx = self.manager.repo.active_scheme_index
        if len(self.manager.repo.schemes) <= 1:
            NoticePrompt(self.window(), "Xóa keymap", "Phải còn ít nhất một keymap.").answer()
            return
        if self.manager.repo.delete_scheme(idx):
            self.manager.reload_active_scheme()
            self.canvas.update()

    def _on_import(self) -> None:
        fn, _ = QFileDialog.getOpenFileName(self, "Import control scheme", str(USER_DATA_DIR), "Config Files (*.cfg *.json)")
        if fn:
            self.manager.repo.import_cfg(pathlib.Path(fn))
            self.manager.reload_active_scheme()
            self.canvas.update()

    def _on_export(self) -> None:
        fn, _ = QFileDialog.getSaveFileName(self, "Export control scheme", str(USER_DATA_DIR / "exported_scheme.cfg"), "Config Files (*.cfg)")
        if fn:
            idx = self.manager.repo.active_scheme_index
            self.manager.repo.export_cfg(pathlib.Path(fn), [idx] if idx >= 0 else None)

    def _on_open_folder(self) -> None:
        USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            subprocess.Popen(["explorer", str(USER_DATA_DIR)])

    def _on_close_clicked(self) -> None:
        if self._dirty:
            answer = SavePrompt(self.window()).answer()
            if answer == QDialog.DialogCode.Accepted:
                self._on_save_clicked()
            elif answer == SavePrompt.DISCARDED:
                if self._backup_data is not None:
                    self.manager.repo.data = copy.deepcopy(self._backup_data)
                    self.manager.reload_active_scheme()
                self._dirty = False
            else:
                return
        self.canvas.close_settings_dialog()
        self.closeRequested.emit()
