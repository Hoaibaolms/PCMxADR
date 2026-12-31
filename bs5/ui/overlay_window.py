"""Click-through BlueStacks 5 keymap overlay + dynamic Crosshair overlay.

Mirrors KmmOverlayWindow.qml, KmmOverlayDpad.qml, KmmOverlayFreeLook.qml,
and KmmOverlayCrosshair.qml.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from bs5.core.cfg_schema import get_pan_look_params
from bs5.core.manager import ImapManager
from bs5.core.raw_input import format_key_display
from bs5.ui.theme import UiColors, paint_key_circle, render_svg_tinted


CROSSHAIR_ASSET_MAP = {
    "Cross": "CrosshairCross",
    "Circle": "CrosshairCircle",
    "CrossDot": "CrosshairCrossDot",
    "Dot": "CrosshairDot",
}


class KeymapOverlayWidget(QWidget):
    """Transparent, mouse-pass-through overlay drawing active scheme labels over the viewport/D3D11 HWND."""

    def __init__(self, manager: ImapManager, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.manager = manager
        self._crosshair_active = False
        self._floating_mode = False
        self._suppressed = False
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.manager.add_change_listener(self._on_manager_changed)
        self.manager.add_crosshair_listener(self._on_crosshair)

    def has_visible_content(self) -> bool:
        """Return True only when floating/painted overlay visuals should appear."""
        if not self.manager.effective_controls_enabled or not self.manager.repo.active_scheme:
            return False
        if self.manager.overlay_opacity > 0.01:
            return True
        pan = self.manager.primary_pan_cfg
        return bool(pan and pan.get("IsCrosshairEnabled") and self._crosshair_active)

    def set_suppressed(self, suppressed: bool) -> None:
        """Suppress overlay visibility while controls editor or minimized state is active."""
        sup = bool(suppressed)
        if sup == self._suppressed:
            return
        self._suppressed = sup
        self._sync_visibility(repaint=not sup)

    def _sync_visibility(self, *, repaint: bool = True) -> None:
        if self._floating_mode:
            owner = self.parentWidget()
            owner_visible = True if owner is None else (owner.isVisible() and not owner.isMinimized())
            should_show = owner_visible and (not self._suppressed) and self.has_visible_content()
            if should_show:
                if not self.isVisible():
                    self.show()
                if repaint:
                    self.update()
            elif self.isVisible():
                self.hide()
            return
        want_visible = not self._suppressed
        if self.isVisible() != want_visible:
            self.setVisible(want_visible)
        if want_visible and repaint:
            self.update()

    def _on_manager_changed(self) -> None:
        self._sync_visibility(repaint=True)

    def set_floating_mode(self, floating: bool, owner_window: Optional[QWidget] = None) -> None:
        """Toggle top-level layered Tool window so labels float cleanly over native D3D11 child HWND."""
        if floating == self._floating_mode:
            return
        self._floating_mode = floating
        if floating:
            if owner_window is not None:
                self.setParent(owner_window)
            self.setWindowFlags(
                Qt.WindowType.Tool
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowTransparentForInput
                | Qt.WindowType.WindowDoesNotAcceptFocus
            )
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        else:
            if owner_window is not None:
                self.setParent(owner_window)
            self.setWindowFlags(Qt.WindowType.Widget)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._sync_visibility(repaint=True)

    def _on_crosshair(self, visible: bool, _pan: Optional[Dict[str, Any]]) -> None:
        vis = bool(visible)
        if vis == self._crosshair_active:
            return
        self._crosshair_active = vis
        self._sync_visibility(repaint=True)

    def _pick_key(self, ctrl: Dict[str, Any], kb_field: str, gp_field: str = "") -> str:
        is_gp = self.manager.controls_for == "gamepad"
        if is_gp:
            gp_val = ctrl.get(gp_field or f"{kb_field}_alt1", "")
            if gp_val:
                return format_key_display(gp_val)
        return format_key_display(ctrl.get(kb_field, ""))

    def paintEvent(self, event) -> None:
        w, h = self.width(), self.height()
        if w <= 2 or h <= 2 or not self.manager.effective_controls_enabled:
            return
        scheme = self.manager.repo.active_scheme
        if not scheme:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # 1. Draw mapped key labels using the configured overlay opacity slider
        opacity = self.manager.overlay_opacity
        if opacity > 0.01:
            painter.save()
            painter.setOpacity(opacity)
            for ctrl in scheme.get("GameControls", []):
                if not ctrl.get("ShowOnOverlay", True):
                    continue
                self._draw_control(painter, ctrl, w, h)
            painter.restore()

        # 2. Draw Crosshair overlay when Pan IsCrosshairEnabled & Pan is actively shooting
        pan = self.manager.primary_pan_cfg
        if pan and pan.get("IsCrosshairEnabled") and (self._crosshair_active or opacity > 0.01):
            self._draw_crosshair(painter, pan, w, h)

        painter.end()

    def _px(self, pct_x: float, pct_y: float, w: int, h: int) -> QPointF:
        return QPointF((pct_x / 100.0) * w, (pct_y / 100.0) * h)

    def _draw_pill(self, painter: QPainter, cx: float, cy: float, text: str, fill: Optional[str] = None) -> None:
        if not text:
            return
        if fill:
            bg, border, fg = QColor(fill), QColor(247, 250, 255, 220), QColor("#FFFFFF")
            bg.setAlpha(235)
        else:
            bg, border, fg = QColor(245, 248, 255, 235), QColor(25, 28, 48, 220), QColor("#111328")
        paint_key_circle(
            painter,
            cx,
            cy,
            text,
            diameter=24.0,
            bg_color=bg,
            border_color=border,
            border_width=1.2,
            text_color=fg,
            max_font_px=11,
        )

    def _draw_control(self, painter: QPainter, ctrl: Dict[str, Any], w: int, h: int) -> None:
        ctype = ctrl.get("Type", "")
        if ctype in ("Tap", "TapRepeat", "Script", "QuickSelectWheel", "SmartScroll", "State", "Callback"):
            pt = self._px(float(ctrl.get("X", 50) or 50), float(ctrl.get("Y", 50) or 50), w, h)
            key_field = "KeyQuickSwitch" if ctype == "SmartScroll" else "Key"
            lbl = self._pick_key(ctrl, key_field)
            if lbl:
                self._draw_pill(painter, pt.x(), pt.y(), lbl)

        elif ctype == "AutoFamas":
            lbl = self._pick_key(ctrl, "Key")
            for (xf, yf), fill in zip((("X", "Y"), ("X2", "Y2")), UiColors.AUTO_FAMAS_SPOTS):
                pt = self._px(float(ctrl.get(xf, 50) or 50), float(ctrl.get(yf, 50) or 50), w, h)
                self._draw_pill(painter, pt.x(), pt.y(), lbl, fill)

        elif ctype == "Dpad":
            pt = self._px(float(ctrl.get("X", 16.77) or 16.77), float(ctrl.get("Y", 75.51) or 75.51), w, h)
            rad_px = max(24.0, (float(ctrl.get("XRadius", 8.11) or 8.11) / 100.0) * w)
            painter.setPen(QPen(QColor(26, 144, 255, 200), 2.0))
            painter.setBrush(QColor(26, 144, 255, 28))
            painter.drawEllipse(pt, rad_px, rad_px)
            if self.manager.controls_for == "gamepad":
                self._draw_pill(painter, pt.x(), pt.y(), format_key_display(ctrl.get("GamepadStick", "LeftStick")))
            else:
                off = rad_px * 0.56
                self._draw_pill(painter, pt.x(), pt.y() - off, self._pick_key(ctrl, "KeyUp"))
                self._draw_pill(painter, pt.x(), pt.y() + off, self._pick_key(ctrl, "KeyDown"))
                self._draw_pill(painter, pt.x() - off, pt.y(), self._pick_key(ctrl, "KeyLeft"))
                self._draw_pill(painter, pt.x() + off, pt.y(), self._pick_key(ctrl, "KeyRight"))

        elif ctype == "Pan":
            params = get_pan_look_params(ctrl)
            pt = self._px(params["x"], params["y"], w, h)
            painter.setPen(QPen(QColor(47, 140, 255), 2.4))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for dx, dy in ((1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0)):
                painter.drawLine(
                    QPointF(pt.x() + dx * 18.0, pt.y() + dy * 18.0),
                    QPointF(pt.x() + dx * 30.0, pt.y() + dy * 30.0),
                )
            painter.drawEllipse(pt, 22.0, 22.0)
            self._draw_pill(
                painter,
                pt.x(),
                pt.y(),
                self._pick_key(ctrl, "KeyStartStop") or format_key_display(params["toggle"]),
            )

        elif ctype == "FreeLook":
            pt = self._px(float(ctrl.get("X", 50) or 50), float(ctrl.get("Y", 50) or 50), w, h)
            painter.setPen(QPen(QColor(UiColors.ACCENT_NORMAL), 1.5))
            painter.setBrush(QColor(26, 144, 255, 24))
            painter.drawEllipse(pt, 18, 18)
            if int(ctrl.get("DeviceType", 1) or 0) == 1:
                self._draw_pill(painter, pt.x(), pt.y(), self._pick_key(ctrl, "Key"))
            else:
                self._draw_pill(painter, pt.x(), pt.y() - 22, self._pick_key(ctrl, "KeyUp"))
                self._draw_pill(painter, pt.x(), pt.y() + 22, self._pick_key(ctrl, "KeyDown"))
                self._draw_pill(painter, pt.x() - 24, pt.y(), self._pick_key(ctrl, "KeyLeft"))
                self._draw_pill(painter, pt.x() + 24, pt.y(), self._pick_key(ctrl, "KeyRight"))

        elif ctype == "Swipe":
            p1 = self._px(float(ctrl.get("X1", 50) or 50), float(ctrl.get("Y1", 50) or 50), w, h)
            p2 = self._px(float(ctrl.get("X2", 58) or 58), float(ctrl.get("Y2", 50) or 50), w, h)
            painter.setPen(QPen(QColor(UiColors.ACCENT_NORMAL), 1.8, Qt.PenStyle.DashLine))
            painter.drawLine(p1, p2)
            self._draw_pill(painter, p1.x(), p1.y(), self._pick_key(ctrl, "Key") or "Swipe")

        elif ctype in ("MOBADpad", "MOBASkill", "Tilt", "Rotate", "Zoom", "MouseZoom", "Scroll", "EdgeScroll"):
            pt = self._px(float(ctrl.get("X", 50) or 50), float(ctrl.get("Y", 50) or 50), w, h)
            lbl = self._pick_key(ctrl, "KeyActivate" if ctype == "MOBASkill" else ("KeyMove" if ctype == "MOBADpad" else "KeyIn"))
            self._draw_pill(painter, pt.x(), pt.y(), lbl or ctype)

    def _draw_crosshair(self, painter: QPainter, pan: Dict[str, Any], w: int, h: int) -> None:
        cx_pct = float(pan.get("CrosshairX", 50.0) or 50.0)
        cy_pct = float(pan.get("CrosshairY", 50.0) or 50.0)
        pt = self._px(cx_pct, cy_pct, w, h)
        ctype = pan.get("CrosshairType", "Cross")
        asset = CROSSHAIR_ASSET_MAP.get(ctype, "CrosshairCross")
        size = max(12, int(round(32 * float(pan.get("CrosshairSize", 1.0) or 1.0))))
        op = max(0.0, min(1.0, float(pan.get("CrosshairOpacity", 100.0) or 100.0) / 100.0))
        color = pan.get("CrosshairColor", "#FFFFFF") or "#FFFFFF"
        pm = render_svg_tinted(asset, size, size, color)
        painter.save()
        painter.setOpacity(op)
        painter.drawPixmap(int(pt.x() - size / 2), int(pt.y() - size / 2), pm)
        painter.restore()
