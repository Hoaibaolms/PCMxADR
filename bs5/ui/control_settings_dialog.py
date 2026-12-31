"""Exact BlueStacks 5 KmmEditorControlSettings panel (Screenshot 4)."""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Tuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from bs5.core.cfg_schema import (
    get_pan_look_params,
    get_pan_xy_sensitivity,
    is_quick_tap,
    set_pan_look_params,
    set_pan_xy_sensitivity,
    set_quick_tap,
)
from bs5.core.raw_input import MODIFIER_KEYS, format_key_display, resolve_qt_key_token
from bs5.ui.app_cursor import app_hand_cursor
from bs5.ui.theme import SvgIconButton, ToggleSwitch, UiColors, load_pixmap, ui_font


class KeyCaptureLineEdit(QLineEdit):
    """Dark BlueStacks key/value input box supporting live keyboard, mouse button, and wheel binding."""

    valueCommitted = Signal(str)

    def __init__(self, initial: str = "", mode: str = "key", gamepad: bool = False, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.mode = mode  # "key" | "double" | "int" | "bool" | "string"
        self.gamepad = gamepad
        self._raw_value = initial
        self._pending_modifier = ""
        self.setFixedSize(116, 24)
        self.setFont(ui_font(11))
        self._sync_display()
        self.setStyleSheet(
            f"""
            QLineEdit {{
                background: {UiColors.PRIMARY_80};
                border: 1px solid {UiColors.PRIMARY_50};
                border-radius: 3px;
                color: {UiColors.PRIMARY_10};
                padding: 0 6px;
            }}
            QLineEdit:focus {{ border-color: {UiColors.ACCENT_NORMAL}; }}
            """
        )
        if self.mode != "key" and self.mode != "bool":
            self.editingFinished.connect(self._on_text_edited)
        if self.mode == "bool":
            self.setReadOnly(True)
            self.setCursor(app_hand_cursor())

    def set_raw_value(self, raw: str) -> None:
        self._raw_value = str(raw)
        self._sync_display()

    def _sync_display(self) -> None:
        if self.mode == "bool":
            self.setText("TRUE" if str(self._raw_value).lower() in ("true", "1") else "FALSE")
        elif self.mode == "key":
            self.setText(format_key_display(self._raw_value))
        else:
            self.setText(str(self._raw_value))

    def _commit(self, new_val: str) -> None:
        self._pending_modifier = ""
        self._raw_value = new_val
        self._sync_display()
        self.valueCommitted.emit(new_val)

    def _on_text_edited(self) -> None:
        self._raw_value = self.text().strip()
        self.valueCommitted.emit(self._raw_value)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self.mode == "bool":
            return
        if self.mode != "key":
            super().keyPressEvent(event)
            return
        if event.isAutoRepeat():
            return
        if event.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
            self._commit("")
            return
        tok = resolve_qt_key_token(
            event.key(),
            event.text(),
            event.nativeVirtualKey(),
            event.nativeScanCode(),
        )
        if not tok:
            return
        if tok in MODIFIER_KEYS:
            self._pending_modifier = tok
            return
        mods = []
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier and "Ctrl" not in mods:
            mods.append("Ctrl")
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier and "Shift" not in mods:
            mods.append("Shift")
        if event.modifiers() & Qt.KeyboardModifier.AltModifier and "Alt" not in mods:
            mods.append("Alt")
        full = " + ".join(mods + [tok]) if mods else tok
        self._commit(full)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if self.mode != "key":
            super().keyReleaseEvent(event)
            return
        if self._pending_modifier and not event.isAutoRepeat():
            tok = resolve_qt_key_token(
                event.key(), event.text(), event.nativeVirtualKey(), event.nativeScanCode(),
            )
            if tok == self._pending_modifier:
                self._commit(tok)

    def focusOutEvent(self, event) -> None:
        self._pending_modifier = ""
        super().focusOutEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self.mode == "bool":
            cur = str(self._raw_value).lower() in ("true", "1")
            self._commit("False" if cur else "True")
            return
        if self.mode == "key" and not self.gamepad:
            btn = event.button()
            if btn == Qt.MouseButton.RightButton:
                self._commit("MouseRButton")
                return
            if btn == Qt.MouseButton.MiddleButton:
                self._commit("MouseMButton")
                return
            if btn == Qt.MouseButton.XButton1:
                self._commit("MouseXButton1")
                return
            if btn == Qt.MouseButton.XButton2:
                self._commit("MouseXButton2")
                return
        super().mousePressEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self.mode == "key" and not self.gamepad:
            self._commit("MouseWheelUp" if event.angleDelta().y() > 0 else "MouseWheelDown")
            event.accept()
            return
        super().wheelEvent(event)


CONTROL_FRIENDLY_TITLES: Dict[str, str] = {
    "Pan": "Aim and pan",
    "Dpad": "D-pad",
    "Tap": "Tap spot",
    "TapRepeat": "Repeated tap",
    "FreeLook": "Free look",
    "Script": "Script",
    "Swipe": "Swipe",
    "Zoom": "Zoom",
    "Tilt": "Tilt",
    "MOBADpad": "MOBA D-Pad",
    "MOBASkill": "MOBA Skill pad",
    "Rotate": "Rotate",
    "EdgeScroll": "Edge scroll",
    "Scroll": "Scroll",
    "MouseZoom": "Mouse wheel",
}


class ControlSettingsDialog(QFrame):
    """Exact replica of BlueStacks 5 KmmEditorControlSettings.qml."""

    closed = Signal()
    changed = Signal()
    deleteRequested = Signal(dict)

    def __init__(self, ctrl: Dict[str, Any], gamepad_tab: bool = False, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.ctrl = ctrl
        self.gamepad_tab = gamepad_tab
        self.setObjectName("ControlSettingsDialog")
        self.setFixedSize(262, 560)
        self.setStyleSheet(
            f"""
            QFrame#ControlSettingsDialog {{
                background-color: {UiColors.PRIMARY_70};
                border: 1px solid {UiColors.PRIMARY_50};
                border-radius: 4px;
            }}
            """
        )

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Header (#232642)
        header = QWidget()
        header.setFixedHeight(32)
        header.setStyleSheet(f"background: {UiColors.PRIMARY_80}; border-bottom: 1px solid {UiColors.PRIMARY_60};")
        hlay = QHBoxLayout(header)
        hlay.setContentsMargins(10, 0, 4, 0)
        ctype = ctrl.get("Type", "Control")
        title = QLabel(f"{CONTROL_FRIENDLY_TITLES.get(ctype, ctype)} settings")
        title.setFont(ui_font(12, bold=True))
        btn_close = SvgIconButton("TitlebarClose", btn_size=28, icon_size=12)
        btn_close.clicked.connect(self._close)
        hlay.addWidget(title)
        hlay.addStretch(1)
        hlay.addWidget(btn_close)
        outer.addWidget(header)

        # Scroll body
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(f"background: {UiColors.PRIMARY_70}; border: none;")
        self._body = QWidget()
        self._body.setStyleSheet(f"background: {UiColors.PRIMARY_70};")
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(10, 8, 10, 10)
        self._body_lay.setSpacing(6)
        scroll.setWidget(self._body)
        outer.addWidget(scroll, 1)

        # Footer
        footer = QWidget()
        footer.setFixedHeight(32)
        footer.setStyleSheet(f"background: {UiColors.PRIMARY_80}; border-top: 1px solid {UiColors.PRIMARY_60};")
        flay = QHBoxLayout(footer)
        flay.setContentsMargins(8, 0, 2, 0)
        flay.setSpacing(6)
        ico = QLabel()
        ico.setPixmap(load_pixmap("MenuInfo", 12, 12))
        lbl_auto = QLabel("Changes will be saved automatically")
        lbl_auto.setFont(ui_font(10))
        lbl_auto.setStyleSheet(f"color: {UiColors.PRIMARY_30};")
        btn_del = SvgIconButton("TitlebarDelete", btn_size=28, icon_size=14, tooltip="Delete control")
        btn_del.clicked.connect(self._on_delete)
        flay.addWidget(ico)
        flay.addWidget(lbl_auto, 1)
        flay.addWidget(btn_del)
        outer.addWidget(footer)

        self._rebuild()

    def _clear_body(self) -> None:
        while self._body_lay.count():
            item = self._body_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def _add_header(self, text: str) -> None:
        lbl = QLabel(text)
        lbl.setFont(ui_font(12, bold=True))
        lbl.setStyleSheet(f"color: {UiColors.PRIMARY_10}; margin-top: 2px;")
        self._body_lay.addWidget(lbl)

    def _add_divider(self) -> None:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {UiColors.PRIMARY_60};")
        self._body_lay.addWidget(line)

    def _add_row(self, label: str, val: Any, mode: str, on_change: Callable[[str], None]) -> None:
        row = QHBoxLayout()
        row.setSpacing(4)
        lbl = QLabel(label)
        lbl.setFont(ui_font(11))
        lbl.setWordWrap(True)
        lbl.setStyleSheet(f"color: {UiColors.PRIMARY_20};")
        inp = KeyCaptureLineEdit(str(val), mode=mode, gamepad=self.gamepad_tab)
        inp.valueCommitted.connect(lambda v: (on_change(v), self.changed.emit()))
        row.addWidget(lbl, 1)
        row.addWidget(inp)
        self._body_lay.addLayout(row)

    def _key_prop_name(self, base: str) -> str:
        return f"{base}_alt1" if self.gamepad_tab and base != "GamepadStick" else base

    def _set_float(self, field: str, raw: str, round_dp: int = 2) -> None:
        try:
            self.ctrl[field] = round(float(raw), round_dp)
        except ValueError:
            pass

    def _set_int(self, field: str, raw: str) -> None:
        try:
            self.ctrl[field] = int(float(raw))
        except ValueError:
            pass

    def _set_bool(self, field: str, raw: str) -> None:
        self.ctrl[field] = str(raw).lower() in ("true", "1")

    def _rebuild(self) -> None:
        self.gamepad_tab = False
        self._clear_body()
        c = self.ctrl
        ctype = c.get("Type", "")

        if ctype == "Pan":
            self._build_pan(c)
        elif ctype == "Dpad":
            self._build_dpad(c)
        elif ctype == "FreeLook":
            self._build_freelook(c)
        elif ctype in ("Tap", "TapRepeat", "Script", "QuickSelectWheel", "SmartScroll", "LockCursor"):
            self._build_key_point(c, ctype)
        elif ctype == "Swipe":
            self._build_swipe(c)
        elif ctype in ("Zoom", "MouseZoom"):
            self._build_zoom(c)
        elif ctype == "Tilt":
            self._build_tilt(c)
        elif ctype == "Rotate":
            self._build_rotate(c)
        elif ctype in ("MOBADpad", "MOBASkill"):
            self._build_moba(c, ctype)
        else:
            self._add_header("Properties")
            if "X" in c:
                self._add_row("X", c.get("X", 50.0), "double", lambda v: self._set_float("X", v))
                self._add_row("Y", c.get("Y", 50.0), "double", lambda v: self._set_float("Y", v))
            if "Amplitude" in c:
                self._add_row("Amplitude", c.get("Amplitude", 5.0), "double", lambda v: self._set_float("Amplitude", v))
            if "Speed" in c:
                self._add_row("Speed", c.get("Speed", 2.0), "double", lambda v: self._set_float("Speed", v))

        self._body_lay.addStretch(1)

    def _build_pan(self, c: Dict[str, Any]) -> None:
        self._add_header("Quan sát")
        ks = self._key_prop_name("KeyStartStop")
        params = get_pan_look_params(c)
        self._add_row("Phím ẩn/hiện chuột", c.get(ks, "LeftCtrl"), "key", lambda v: set_pan_look_params(c, toggle=v) if not self.gamepad_tab else c.__setitem__(ks, v))

        self._add_divider()
        self._add_header("Thông số PCM")
        if self.gamepad_tab:
            self._add_row("Gamepad stick", c.get("GamepadStick", "RightStick"), "key", lambda v: c.__setitem__("GamepadStick", v))
            self._add_row("Gamepad sensitivity", c.get("GamepadSensitivity", 1.0), "double", lambda v: self._set_float("GamepadSensitivity", v))
        else:
            self._add_row("X", f"{params['x']:.2f}", "double", self._set_pan_x)
            self._add_row("Y", f"{params['y']:.2f}", "double", self._set_pan_y)
            self._add_row("Sensitivity X", f"{params['sx']:.2f}", "double", self._set_pan_x_sens)
            self._add_row("Sensitivity Y", f"{params['sy']:.2f}", "double", self._set_pan_y_sens)

        self._add_divider()
        # Crosshair section
        ch_hdr = QHBoxLayout()
        lbl_ch = QLabel("Crosshair")
        lbl_ch.setFont(ui_font(12, bold=True))
        sw_ch = ToggleSwitch(bool(c.get("IsCrosshairEnabled", False)))
        sw_ch.toggled.connect(lambda ch: (c.__setitem__("IsCrosshairEnabled", ch), self.changed.emit()))
        ch_hdr.addWidget(lbl_ch, 1)
        ch_hdr.addWidget(sw_ch)
        self._body_lay.addLayout(ch_hdr)

        cmb_ch = QComboBox()
        for t in ("Cross", "Circle", "CrossDot", "Dot"):
            cmb_ch.addItem(t)
        cmb_ch.setCurrentText(c.get("CrosshairType", "Cross"))
        cmb_ch.currentTextChanged.connect(lambda t: (c.__setitem__("CrosshairType", t), self.changed.emit()))
        self._body_lay.addWidget(cmb_ch)
        self._add_row("Size", c.get("CrosshairSize", 1.0), "double", lambda v: self._set_float("CrosshairSize", v))
        self._add_row("Opacity", c.get("CrosshairOpacity", 100.0), "double", lambda v: self._set_float("CrosshairOpacity", v))

        # Color picker row
        crow = QHBoxLayout()
        lbl_col = QLabel("Color")
        lbl_col.setFont(ui_font(11))
        lbl_col.setStyleSheet(f"color: {UiColors.PRIMARY_20};")
        btn_color = QPushButton(str(c.get("CrosshairColor", "#FFFFFF")))
        btn_color.setFixedSize(116, 24)
        btn_color.setStyleSheet(f"background: {UiColors.PRIMARY_80}; border: 1px solid {UiColors.PRIMARY_50}; color: {UiColors.PRIMARY_10};")
        btn_color.clicked.connect(lambda: self._pick_color(c, btn_color))
        crow.addWidget(lbl_col, 1)
        crow.addWidget(btn_color)
        self._body_lay.addLayout(crow)

    def _set_pan_x(self, raw_x: str) -> None:
        try:
            set_pan_look_params(self.ctrl, x=float(str(raw_x).strip().replace(",", ".")))
        except ValueError:
            pass

    def _set_pan_y(self, raw_y: str) -> None:
        try:
            set_pan_look_params(self.ctrl, y=float(str(raw_y).strip().replace(",", ".")))
        except ValueError:
            pass

    def _set_pan_x_sens(self, raw_x: str) -> None:
        try:
            set_pan_xy_sensitivity(self.ctrl, sx=float(str(raw_x).strip().replace(",", ".")))
        except ValueError:
            pass

    def _set_pan_y_sens(self, raw_y: str) -> None:
        try:
            set_pan_xy_sensitivity(self.ctrl, sy=float(str(raw_y).strip().replace(",", ".")))
        except ValueError:
            pass

    def _pick_color(self, c: Dict[str, Any], btn: QPushButton) -> None:
        col = QColorDialog.getColor(QColor(c.get("CrosshairColor", "#FFFFFF")), self, "Choose color")
        if col.isValid():
            hx = col.name().upper()
            c["CrosshairColor"] = hx
            btn.setText(hx)
            self.changed.emit()

    def _build_dpad(self, c: Dict[str, Any]) -> None:
        self._add_header("Key bindings")
        for label, field in [("Up", "KeyUp"), ("Down", "KeyDown"), ("Left", "KeyLeft"), ("Right", "KeyRight"), ("Speed Modifier 1", "KeySpeedModifier1"), ("Speed Modifier 2", "KeySpeedModifier2")]:
            kf = self._key_prop_name(field)
            self._add_row(label, c.get(kf, ""), "key", lambda v, f=kf: c.__setitem__(f, v))
        self._add_divider()
        self._add_header("Properties")
        self._add_row("X", f"{float(c.get('X', 16.77)):.2f}", "double", lambda v: self._set_float("X", v))
        self._add_row("Y", f"{float(c.get('Y', 75.51)):.2f}", "double", lambda v: self._set_float("Y", v))
        self._add_row("Radius", c.get("XRadius", 8.0), "double", lambda v: self._set_float("XRadius", v))
        self._add_row("Radius 1", c.get("XRadius1", 0.0), "double", lambda v: self._set_float("XRadius1", v))
        self._add_row("Radius 2", c.get("XRadius2", 0.0), "double", lambda v: self._set_float("XRadius2", v))
        self._add_row("Speed", c.get("Speed", 200.0), "double", lambda v: self._set_float("Speed", v))

    def _build_freelook(self, c: Dict[str, Any]) -> None:
        self._add_header("Key bindings")
        if int(c.get("DeviceType", 1) or 0) == 1:
            kf = self._key_prop_name("Key")
            self._add_row("Key", c.get(kf, ""), "key", lambda v: c.__setitem__(kf, v))
        else:
            for lbl, f in [("Key up", "KeyUp"), ("Key down", "KeyDown"), ("Key left", "KeyLeft"), ("Key right", "KeyRight")]:
                kf = self._key_prop_name(f)
                self._add_row(lbl, c.get(kf, ""), "key", lambda v, fn=kf: c.__setitem__(fn, v))
        self._add_divider()
        self._add_header("Properties")
        self._add_row("X", f"{float(c.get('X', 50.0)):.2f}", "double", lambda v: self._set_float("X", v))
        self._add_row("Y", f"{float(c.get('Y', 50.0)):.2f}", "double", lambda v: self._set_float("Y", v))
        self._add_row("Device type (0=KB,1=Mouse)", c.get("DeviceType", 1), "int", lambda v: (self._set_int("DeviceType", v), self._rebuild()))
        self._add_row("Sensitivity", c.get("Sensitivity", 1.0), "double", lambda v: self._set_float("Sensitivity", v))
        self._add_row("Swipe speed", c.get("Speed", 10.0), "double", lambda v: self._set_float("Speed", v))
        self._add_row("Edge reset delay", c.get("Delay", 200), "int", lambda v: self._set_int("Delay", v))
        self._add_row("Mouse acceleration", bool(c.get("MouseAcceleration", False)), "bool", lambda v: self._set_bool("MouseAcceleration", v))

    def _build_key_point(self, c: Dict[str, Any], ctype: str) -> None:
        self._add_header("Key bindings")
        kf = self._key_prop_name("Key")
        self._add_row("Tap key" if ctype == "Tap" else "Key", c.get(kf, ""), "key", lambda v: c.__setitem__(kf, v))
        self._add_divider()
        self._add_header("Properties")
        if "X" in c:
            self._add_row("X", f"{float(c.get('X', 50.0)):.2f}", "double", lambda v: self._set_float("X", v))
            self._add_row("Y", f"{float(c.get('Y', 50.0)):.2f}", "double", lambda v: self._set_float("Y", v))
        if ctype == "Tap":
            self._add_divider()
            self._add_header("Kiểu bấm")
            cmb_press = QComboBox()
            cmb_press.addItems(["Giữ theo phím", "Chạm nhanh"])
            cmb_press.setCurrentIndex(int(is_quick_tap(c)))
            cmb_press.currentIndexChanged.connect(lambda i: (set_quick_tap(c, i == 1), self.changed.emit()))
            self._body_lay.addWidget(cmb_press)
        if ctype == "TapRepeat":
            self._add_row("Count", c.get("Count", 5), "int", lambda v: self._set_int("Count", v))
            self._add_row("Only tap while held", bool(c.get("RepeatUntilKeyUp", False)), "bool", lambda v: self._set_bool("RepeatUntilKeyUp", v))

    def _build_swipe(self, c: Dict[str, Any]) -> None:
        self._add_header("Key bindings")
        for lbl, f in [("Key", "Key"), ("Swipe up", "KeyUp"), ("Swipe down", "KeyDown"), ("Swipe left", "KeyLeft"), ("Swipe right", "KeyRight")]:
            kf = self._key_prop_name(f)
            self._add_row(lbl, c.get(kf, ""), "key", lambda v, fn=kf: c.__setitem__(fn, v))
        self._add_divider()
        self._add_header("Properties")
        self._add_row("X1", c.get("X1", 50.0), "double", lambda v: self._set_float("X1", v))
        self._add_row("Y1", c.get("Y1", 50.0), "double", lambda v: self._set_float("Y1", v))
        self._add_row("Radius", c.get("Radius", 8.0), "double", lambda v: self._set_float("Radius", v))
        self._add_row("Speed", c.get("Speed", 200.0), "double", lambda v: self._set_float("Speed", v))
        self._add_row("Swipe & hold", bool(c.get("Hold", False)), "bool", lambda v: self._set_bool("Hold", v))

    def _build_zoom(self, c: Dict[str, Any]) -> None:
        self._add_header("Key bindings")
        if c.get("Type") == "Zoom":
            for lbl, f in [("Zoom in", "KeyIn"), ("Zoom out", "KeyOut"), ("Modifier key", "KeyModifier")]:
                kf = self._key_prop_name(f)
                self._add_row(lbl, c.get(kf, ""), "key", lambda v, fn=kf: c.__setitem__(fn, v))
        else:
            kf = self._key_prop_name("KeyModifier")
            self._add_row("Modifier key", c.get(kf, ""), "key", lambda v: c.__setitem__(kf, v))
        self._add_divider()
        self._add_header("Properties")
        self._add_row("X", c.get("X", 50.0), "double", lambda v: self._set_float("X", v))
        self._add_row("Y", c.get("Y", 50.0), "double", lambda v: self._set_float("Y", v))
        self._add_row("Speed", c.get("Speed", 1.0), "double", lambda v: self._set_float("Speed", v))

    def _build_tilt(self, c: Dict[str, Any]) -> None:
        self._add_header("Key bindings")
        for lbl, f in [("Up", "KeyUp"), ("Down", "KeyDown"), ("Left", "KeyLeft"), ("Right", "KeyRight")]:
            kf = self._key_prop_name(f)
            self._add_row(lbl, c.get(kf, ""), "key", lambda v, fn=kf: c.__setitem__(fn, v))
        self._add_divider()
        self._add_header("Properties")
        self._add_row("Tilt X", c.get("X", 50.0), "double", lambda v: self._set_float("X", v))
        self._add_row("Tilt Y", c.get("Y", 50.0), "double", lambda v: self._set_float("Y", v))
        self._add_row("Tilt radius", c.get("Radius", 8.0), "double", lambda v: self._set_float("Radius", v))
        self._add_row("Speed", c.get("Speed", 50.0), "double", lambda v: self._set_float("Speed", v))
        self._add_row("Auto reset", bool(c.get("AutoReset", True)), "bool", lambda v: self._set_bool("AutoReset", v))

    def _build_rotate(self, c: Dict[str, Any]) -> None:
        self._add_header("Key bindings")
        for lbl, f in [("Clockwise", "KeyClock"), ("Anticlockwise", "KeyAntiClock")]:
            kf = self._key_prop_name(f)
            self._add_row(lbl, c.get(kf, ""), "key", lambda v, fn=kf: c.__setitem__(fn, v))
        self._add_divider()
        self._add_header("Properties")
        self._add_row("Origin X", c.get("X", 50.0), "double", lambda v: self._set_float("X", v))
        self._add_row("Origin Y", c.get("Y", 50.0), "double", lambda v: self._set_float("Y", v))
        self._add_row("XRadius", c.get("XRadius", 8.0), "double", lambda v: self._set_float("XRadius", v))
        self._add_row("Speed", c.get("Speed", 50), "int", lambda v: self._set_int("Speed", v))

    def _build_moba(self, c: Dict[str, Any], ctype: str) -> None:
        self._add_header("Key bindings")
        if ctype == "MOBADpad":
            self._add_row("Movement", c.get("KeyMove", "MouseRButton"), "key", lambda v: c.__setitem__("KeyMove", v))
        else:
            ka = self._key_prop_name("KeyActivate")
            self._add_row("Activate", c.get(ka, ""), "key", lambda v: c.__setitem__(ka, v))
        kc = self._key_prop_name("KeyCancel")
        self._add_row("Cancel", c.get(kc, ""), "key", lambda v: c.__setitem__(kc, v))
        self._add_divider()
        self._add_header("Properties")
        self._add_row("X", c.get("X", 50.0), "double", lambda v: self._set_float("X", v))
        self._add_row("Y", c.get("Y", 50.0), "double", lambda v: self._set_float("Y", v))
        self._add_row("Radius", c.get("XRadius", 10.0), "double", lambda v: self._set_float("XRadius", v))
        self._add_row("OriginX", c.get("OriginX", 50.0), "double", lambda v: self._set_float("OriginX", v))
        self._add_row("OriginY", c.get("OriginY", 50.0), "double", lambda v: self._set_float("OriginY", v))

    def _on_delete(self) -> None:
        self.deleteRequested.emit(self.ctrl)
        self._close()

    def _close(self) -> None:
        self.closed.emit()
        self.close()
