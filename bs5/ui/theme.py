"""Exact BlueStacks 5 UiTheme palette, asset loader, and reusable custom widgets."""

from __future__ import annotations

import pathlib
from functools import lru_cache
from typing import Optional

from PySide6.QtCore import QByteArray, QEasingCurve, QEvent, QRectF, QSignalBlocker, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractButton,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)


from bs5.core.paths import get_bundle_root
from bs5.ui.app_cursor import app_hand_cursor, sharpest_screen_dpr

APP_ROOT = get_bundle_root()
ASSETS_DIR = APP_ROOT / "assets" / "qrcAssets"


class UiColors:
    PRIMARY_100 = "#080A1F"
    PRIMARY_90 = "#1B1E38"
    PRIMARY_80 = "#232642"
    PRIMARY_70 = "#2B2E4C"
    PRIMARY_60 = "#373A58"
    PRIMARY_50 = "#434664"
    PRIMARY_40 = "#565977"
    PRIMARY_30 = "#7F82A0"
    PRIMARY_20 = "#B6B8CD"
    PRIMARY_10 = "#F7FAFF"

    ACCENT_NORMAL = "#1A90FF"
    ACCENT_HOVER = "#2EA4FF"
    ACCENT_CLICK = "#057CEB"

    DANGER_NORMAL = "#EB553E"
    DANGER_HOVER = "#FF6952"
    DANGER_CLICK = "#D7412A"

    ALTERNATE_NORMAL = "#7AC143"
    WARNING = "#FFB54D"
    # AUTO FAMAS spot 1 (taps first) and spot 2.
    AUTO_FAMAS_SPOTS = ("#DC2626", "#1E40AF")
    ERROR = "#EB5D3E"
    VIEWPORT_WHITE = "#FFFFFF"
    # Sidebar audio box: clearly lighter than the sidebar (PRIMARY_90) so the frame is seen at a glance.
    AUDIO_BOX = "#4A5290"
    AUDIO_BOX_BORDER = "#9AA5F0"
    AUDIO_BOX_GROOVE = "#1B1E38"
    AUDIO_BOX_IDLE = "#B6B8CD"
    # The forced-landscape box above it: the same look in green.
    LANDSCAPE_BOX = "#2F7A3E"
    LANDSCAPE_BOX_BORDER = "#86E29A"
    LANDSCAPE_BOX_GROOVE = "#12321A"
    LANDSCAPE_BOX_IDLE = "#A8CDB0"
    # The phone's CPU and GPU in the topbar: (background, frame), as easy to see as the audio box but not its colour.
    CPU_BOX = ("#1F62A8", "#7DBBFF")
    GPU_BOX = ("#2F7A3E", "#86E29A")


def ui_font(px: int = 12, bold: bool = False) -> QFont:
    f = QFont("Rubik")
    f.setStyleHint(QFont.StyleHint.SansSerif)
    f.setPixelSize(px)
    f.setBold(bold)
    return f


def find_asset(name: str, state: str = "") -> Optional[pathlib.Path]:
    """Resolve an icon asset from assets/qrcAssets matching BlueStacks naming conventions."""
    if not name:
        return None
    stem = pathlib.Path(name).stem
    ext = pathlib.Path(name).suffix
    candidates = []
    if ext:
        if state:
            candidates.append(ASSETS_DIR / f"{stem}_{state}{ext}")
        candidates.append(ASSETS_DIR / f"{stem}{ext}")
    else:
        for e in (".svg", ".png"):
            if state:
                candidates.append(ASSETS_DIR / f"{stem}_{state}{e}")
            candidates.append(ASSETS_DIR / f"{stem}{e}")
    for c in candidates:
        if c.exists():
            return c
    return None


def load_pixmap(name: str, w: int, h: int, state: str = "", dpr: Optional[float] = None) -> QPixmap:
    """Load an SVG or PNG asset at logical size w x h, with enough pixels for the screen's scale.

    Without dpr it renders for the sharpest monitor, so icons stay crisp at 125%, 150%...
    """
    return _load_pixmap(name, w, h, state, dpr or sharpest_screen_dpr())


@lru_cache(maxsize=512)
def _load_pixmap(name: str, w: int, h: int, state: str, dpr: float) -> QPixmap:
    path = find_asset(name, state)
    if path is None:
        pm = QPixmap(int(w * dpr), int(h * dpr))
        pm.fill(Qt.GlobalColor.transparent)
        return pm
    if path.suffix.lower() == ".svg":
        pm = QPixmap(max(1, int(round(w * dpr))), max(1, int(round(h * dpr))))
        pm.fill(Qt.GlobalColor.transparent)
        renderer = QSvgRenderer(str(path))
        painter = QPainter(pm)
        renderer.render(painter, QRectF(0, 0, pm.width(), pm.height()))
        painter.end()
        pm.setDevicePixelRatio(dpr)
        return pm
    pm = QPixmap(str(path))
    if pm.isNull():
        return pm
    scaled = pm.scaled(
        max(1, int(round(w * dpr))),
        max(1, int(round(h * dpr))),
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    scaled.setDevicePixelRatio(dpr)
    return scaled


def render_svg_tinted(name: str, w: int, h: int, color_hex: str) -> QPixmap:
    """Render an SVG asset tinted with color_hex (used for crosshairs & active states)."""
    path = find_asset(name)
    if path is None or path.suffix.lower() != ".svg":
        return load_pixmap(name, w, h)
    raw = path.read_text(encoding="utf-8", errors="ignore")
    # Replace white / currentColor fills/strokes gracefully while preserving structure
    tinted = raw.replace("#FFFFFF", color_hex).replace("#ffffff", color_hex).replace("white", color_hex)
    renderer = QSvgRenderer(QByteArray(tinted.encode("utf-8")))
    dpr = sharpest_screen_dpr()
    pm = QPixmap(max(1, round(w * dpr)), max(1, round(h * dpr)))
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    renderer.render(painter, QRectF(0, 0, pm.width(), pm.height()))
    painter.end()
    pm.setDevicePixelRatio(dpr)
    return pm


@lru_cache(maxsize=128)
def load_tinted_svg_pixmap(name: str, w: int, h: int, color_hex: str, dpr: float = 1.0) -> QPixmap:
    """Load an SVG icon and tint its opaque pixels cleanly with color_hex."""
    base = load_pixmap(name, w, h, dpr=dpr)
    if base.isNull():
        return base
    out = QPixmap(base.size())
    out.setDevicePixelRatio(base.devicePixelRatio())
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.drawPixmap(0, 0, base)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    p.fillRect(out.rect(), QColor(color_hex))
    p.end()
    return out


class SvgIconButton(QPushButton):
    """Icon button supporting normal, _hover, and _click qrcAssets variants."""

    def __init__(
        self,
        asset: str,
        btn_size: int = 32,
        icon_size: int = 20,
        tooltip: str = "",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._asset = asset
        self._icon_w = icon_size
        self._icon_h = icon_size
        self._hovered = False
        self._pressed_inside = False
        self._active_asset: Optional[str] = None
        self._is_active = False

        self.setFixedSize(btn_size, btn_size)
        self.setCursor(app_hand_cursor())
        self.setFlat(True)
        if tooltip:
            self.setToolTip(tooltip)
        self.setStyleSheet("QPushButton { background: transparent; border: none; padding: 0px; }")
        self._refresh_icon()

    def set_asset(self, asset: str, active_asset: Optional[str] = None) -> None:
        self._asset = asset
        self._active_asset = active_asset
        self._refresh_icon()

    def set_active(self, active: bool) -> None:
        self._is_active = active
        self._refresh_icon()

    def enterEvent(self, event: QEvent) -> None:
        self._hovered = True
        self._refresh_icon()
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._hovered = False
        self._refresh_icon()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        self._pressed_inside = True
        self._refresh_icon()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._pressed_inside = False
        self._refresh_icon()
        super().mouseReleaseEvent(event)

    def _refresh_icon(self) -> None:
        name = self._active_asset if (self._is_active and self._active_asset) else self._asset
        state = "click" if self._pressed_inside else ("hover" if self._hovered else "")
        pm = load_pixmap(name, self._icon_w, self._icon_h, state=state)
        self.setIcon(QIcon(pm))
        self.setIconSize(QSize(self._icon_w, self._icon_h))


class SpinIconButton(QPushButton):
    """Icon button whose SVG makes one full turn, counterclockwise, on every click."""

    def __init__(self, asset: str, icon_size: int, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._svg = QSvgRenderer(str(find_asset(asset)))
        self.setIconSize(QSize(icon_size, icon_size))
        self._spin = QVariantAnimation(self)
        self._spin.setStartValue(0.0)
        self._spin.setEndValue(-360.0)
        self._spin.setDuration(700)
        self._spin.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._spin.valueChanged.connect(self._draw_icon)
        self.clicked.connect(self._start_spin)
        self._draw_icon(0.0)

    def _start_spin(self) -> None:
        self._spin.start()  # does nothing while a turn is still running

    def _draw_icon(self, angle: float) -> None:
        dpr = sharpest_screen_dpr()
        side = max(1, round(self.iconSize().width() * dpr))
        pm = QPixmap(side, side)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(side / 2.0, side / 2.0)
        p.rotate(angle % 360.0)
        self._svg.render(p, QRectF(-side / 2.0, -side / 2.0, side, side))
        p.end()
        pm.setDevicePixelRatio(dpr)
        self.setIcon(QIcon(pm))


class ToggleSwitch(QAbstractButton):
    """Exact BlueStacks 5 pill toggle switch (UiTheme accent #1A90FF / #434664 track)."""

    def __init__(self, checked: bool = True, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(36, 18)
        self.setCursor(app_hand_cursor())

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        if not self.isEnabled():
            bg = QColor(UiColors.PRIMARY_60)
        elif self.isChecked():
            bg = QColor(UiColors.ACCENT_HOVER if self.underMouse() else UiColors.ACCENT_NORMAL)
        else:
            bg = QColor(UiColors.PRIMARY_50 if self.underMouse() else UiColors.PRIMARY_60)

        p.setPen(QColor(UiColors.PRIMARY_50) if not self.isChecked() else Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(0, 0, w, h, h / 2.0, h / 2.0)

        thumb_d = h - 4
        tx = w - thumb_d - 2 if self.isChecked() else 2
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFFFFF" if self.isChecked() else UiColors.PRIMARY_20))
        p.drawEllipse(tx, 2, thumb_d, thumb_d)
        p.end()


class SidebarSwitch(QAbstractButton):
    """Vertical switch in a sidebar box: an icon at each end, the one it points to is lit. No text or tooltip."""

    TOP_ICON = BOTTOM_ICON = ""
    ON_IS_UP = True
    OFF_NAME = ON_NAME = ""  # for screen readers
    ON_ICON_COLOR = ON_TRACK_COLOR = OFF_COLOR = ""
    IDLE_COLOR = GROOVE_COLOR = ""

    def __init__(self, checked: bool, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(bool(checked))
        self._press_y: Optional[float] = None
        self._dragged = False
        self.setCursor(app_hand_cursor())
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(32, 82)
        self.toggled.connect(self._sync_accessible_name)
        self._sync_accessible_name(self.isChecked())

    def _sync_accessible_name(self, checked: bool) -> None:
        self.setAccessibleName(self.ON_NAME if checked else self.OFF_NAME)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_y = float(event.position().y())
            self._dragged = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._press_y is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            dy = float(event.position().y()) - self._press_y
            if abs(dy) >= 4.0:
                self._dragged = True
                want_on = (dy < 0.0) == self.ON_IS_UP
                if want_on != self.isChecked():
                    self.setChecked(want_on)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragged:
            self._press_y = None
            self._dragged = False
            self.setDown(False)
            event.accept()
            return
        self._press_y = None
        self._dragged = False
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        on = self.isChecked()
        up = on == self.ON_IS_UP
        dpr = float(self.devicePixelRatioF() or 1.0)

        icon_sz, track_w, track_h, top_y = 17, 18, 30, 6
        bottom_y = h - top_y - icon_sz
        track_x = (w - track_w) / 2.0
        track_y = (h - track_h) / 2.0

        lit = self.ON_ICON_COLOR if on else self.OFF_COLOR
        pm_top = load_tinted_svg_pixmap(self.TOP_ICON, icon_sz, icon_sz, lit if up else self.IDLE_COLOR, dpr=dpr)
        pm_bot = load_tinted_svg_pixmap(self.BOTTOM_ICON, icon_sz, icon_sz, self.IDLE_COLOR if up else lit, dpr=dpr)
        p.drawPixmap(int(round((w - icon_sz) / 2.0)), top_y, pm_top)
        p.drawPixmap(int(round((w - icon_sz) / 2.0)), bottom_y, pm_bot)

        if not self.isEnabled():
            track_bg = QColor(UiColors.PRIMARY_60)
            track_pen = Qt.PenStyle.NoPen
        elif on:
            track_bg = QColor(self.ON_TRACK_COLOR)
            track_pen = Qt.PenStyle.NoPen
        else:
            track_bg = QColor(self.GROOVE_COLOR)
            track_pen = QColor(self.OFF_COLOR)

        p.setPen(track_pen)
        p.setBrush(track_bg)
        p.drawRoundedRect(QRectF(track_x, track_y, track_w, track_h), track_w / 2.0, track_w / 2.0)

        thumb_d = track_w - 4.0
        tx = track_x + 2.0
        ty = track_y + 2.0 if up else (track_y + track_h - thumb_d - 2.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFFFFF" if on else self.OFF_COLOR))
        p.drawEllipse(QRectF(tx, ty, thumb_d, thumb_d))
        p.end()


class SidebarAudioSwitch(SidebarSwitch):
    """UP = the phone's sound on the PC, DOWN = on the phone only."""

    TOP_ICON, BOTTOM_ICON = "PcDesktop", "MobilePhone"
    OFF_NAME, ON_NAME = "Chỉ xuất hình, giữ tiếng trên điện thoại", "Truyền tiếng điện thoại qua PC (Đang bật)"
    ON_ICON_COLOR, ON_TRACK_COLOR, OFF_COLOR = "#64D2FF", UiColors.ACCENT_NORMAL, UiColors.WARNING
    IDLE_COLOR, GROOVE_COLOR = UiColors.AUDIO_BOX_IDLE, UiColors.AUDIO_BOX_GROOVE


class SidebarLandscapeSwitch(SidebarSwitch):
    """UP = the phone turns as it is set to, DOWN = it is held sideways."""

    TOP_ICON, BOTTOM_ICON = "MobilePhone", "MobilePhoneLandscape"
    ON_IS_UP = False
    OFF_NAME, ON_NAME = "Xoay màn hình theo điện thoại", "Ép xoay ngang màn hình (Đang bật)"
    ON_ICON_COLOR, ON_TRACK_COLOR, OFF_COLOR = "#7CFFA0", "#1FC65B", "#FFFFFF"
    IDLE_COLOR, GROOVE_COLOR = UiColors.LANDSCAPE_BOX_IDLE, UiColors.LANDSCAPE_BOX_GROOVE


class SidebarVolumeSlider(QWidget):
    """Vertical 0–100 output volume slider with speaker icon only (no text or tooltip)."""

    valueChanged = Signal(int)
    valueCommitted = Signal(int)

    def __init__(self, value: int = 100, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._value: int = max(0, min(100, int(round(value))))
        self._last_nonzero_value: int = self._value if self._value > 0 else 100
        self._dragging: bool = False
        self.setCursor(app_hand_cursor())
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(32, 128)
        self._sync_accessible_name()

    def minimum(self) -> int:
        return 0

    def maximum(self) -> int:
        return 100

    def value(self) -> int:
        return self._value

    def setValue(self, value: int) -> None:
        clamped = max(0, min(100, int(round(value))))
        if clamped > 0:
            self._last_nonzero_value = clamped
        if clamped == self._value:
            return
        self._value = clamped
        self._sync_accessible_name()
        self.update()
        self.valueChanged.emit(self._value)

    def _sync_accessible_name(self) -> None:
        if self._value > 0:
            self.setAccessibleName(f"Âm lượng {self._value}%")
        else:
            self.setAccessibleName("Đã tắt tiếng (0%)")

    def _slider_geometry(self) -> tuple[int, int, float, float, float, float]:
        return (16, 106, 10.0, 96.0, 4.0, 12.0)

    def _value_from_y(self, y: float) -> int:
        _, _, track_top, track_bottom, _, _ = self._slider_geometry()
        span = max(1.0, track_bottom - track_top)
        ratio = max(0.0, min(1.0, (track_bottom - float(y)) / span))
        return int(round(ratio * 100.0))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            _, _, _, track_bottom, _, _ = self._slider_geometry()
            y = float(event.position().y())
            icon_cutoff = track_bottom + 8.0
            if y > icon_cutoff:
                target = 0 if self._value > 0 else self._last_nonzero_value
                self._dragging = False
                self.setValue(target)
                self.valueCommitted.emit(self._value)
                event.accept()
                return
            self._dragging = True
            self.setValue(self._value_from_y(y))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            self.setValue(self._value_from_y(float(event.position().y())))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self.valueCommitted.emit(self._value)
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:
        dy = event.angleDelta().y()
        if dy != 0:
            step = 5 if dy > 0 else -5
            self.setValue(self._value + step)
            self.valueCommitted.emit(self._value)
            event.accept()
            return
        super().wheelEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        dpr = float(self.devicePixelRatioF() or 1.0)

        icon_sz, icon_y, track_top, track_bottom, track_w, thumb_d = self._slider_geometry()
        icon_name = "Volume" if self._value > 0 else "VolumeMute"
        icon_color = "#64D2FF" if self._value > 0 else UiColors.AUDIO_BOX_IDLE
        pm = load_tinted_svg_pixmap(icon_name, icon_sz, icon_sz, icon_color, dpr=dpr)
        p.drawPixmap(int(round((w - icon_sz) / 2.0)), icon_y, pm)

        track_x = (w - track_w) / 2.0
        track_h = track_bottom - track_top
        thumb_y = track_bottom - (self._value / 100.0) * track_h

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(UiColors.AUDIO_BOX_GROOVE))
        p.drawRoundedRect(QRectF(track_x, track_top, track_w, track_h), track_w / 2.0, track_w / 2.0)

        if self._value > 0:
            fill_h = max(track_w, track_bottom - thumb_y)
            fill_top = track_bottom - fill_h
            p.setBrush(QColor(UiColors.ACCENT_NORMAL))
            p.drawRoundedRect(QRectF(track_x, fill_top, track_w, fill_h), track_w / 2.0, track_w / 2.0)

        thumb_x = (w - thumb_d) / 2.0
        p.setBrush(QColor("#FFFFFF" if self._value > 0 else "#9A9DB8"))
        p.drawEllipse(QRectF(thumb_x, thumb_y - thumb_d / 2.0, thumb_d, thumb_d))
        p.end()


class MouseSensitivitySlider(QWidget):
    valueChanged = Signal(int)

    def __init__(self, title: str = "Mouse sensitivity", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        header = QHBoxLayout()
        label = QLabel(title)
        self._readout = QLabel("100%")
        for text in (label, self._readout):
            text.setFont(ui_font(13))
        header.addWidget(label)
        header.addStretch(1)
        header.addWidget(self._readout)
        layout.addLayout(header)

        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setAccessibleName(label.text())
        self.slider.setRange(0, 100)
        self.slider.setValue(100)
        self.slider.setTracking(False)
        self.slider.sliderMoved.connect(self._update_readout)
        self.slider.valueChanged.connect(self._update_readout)
        self.slider.valueChanged.connect(self.valueChanged.emit)
        layout.addWidget(self.slider)
        self.setStyleSheet(
            f"QLabel {{ color: {UiColors.PRIMARY_10}; background: transparent; }}"
            f"QLabel:disabled {{ color: {UiColors.PRIMARY_30}; }}"
            f"QSlider::handle:horizontal:focus {{ background: {UiColors.PRIMARY_10}; }}"
            f"QSlider::handle:horizontal:disabled, QSlider::sub-page:horizontal:disabled "
            f"{{ background: {UiColors.PRIMARY_40}; }}"
        )

    def set_value(self, value: int) -> None:
        with QSignalBlocker(self):
            self.slider.setValue(value)

    def _update_readout(self, value: int) -> None:
        self._readout.setText(f"{value}%")


class SensitivityStepper(QWidget):
    """Exact BlueStacks 5 Mouse Sensitivity input box + integrated Up/Down stepper column."""

    valueChanged = Signal(float)

    def __init__(
        self,
        value: float = 1.0,
        minimum: float = 0.01,
        maximum: float = 10.0,
        step: float = 0.05,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._min = minimum
        self._max = maximum
        self._step = step
        self._value = max(minimum, min(maximum, float(value)))
        self.setFixedSize(78, 26)
        self.setStyleSheet(
            f"background: {UiColors.PRIMARY_80}; border: 1px solid {UiColors.PRIMARY_50}; border-radius: 3px;"
        )

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.edit = QLineEdit(f"{self._value:.2f}", self)
        self.edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.edit.setFont(ui_font(12))
        self.edit.setStyleSheet(
            f"QLineEdit {{ background: transparent; border: none; color: {UiColors.PRIMARY_10}; padding: 0 2px; }}"
        )
        self.edit.editingFinished.connect(self._on_edited)
        lay.addWidget(self.edit, 1)

        btn_col = QWidget(self)
        btn_col.setFixedWidth(20)
        btn_col.setStyleSheet(f"border: none; border-left: 1px solid {UiColors.PRIMARY_50}; background: {UiColors.PRIMARY_70};")
        vlay = QVBoxLayout(btn_col)
        vlay.setContentsMargins(0, 0, 0, 0)
        vlay.setSpacing(0)

        self.btn_up = QPushButton("▲", btn_col)
        self.btn_down = QPushButton("▼", btn_col)
        for b in (self.btn_up, self.btn_down):
            b.setFixedSize(20, 12)
            b.setCursor(app_hand_cursor())
            b.setStyleSheet(
                f"""
                QPushButton {{ background: transparent; border: none; color: {UiColors.PRIMARY_20}; font-size: 8px; padding: 0px; }}
                QPushButton:hover {{ background: {UiColors.PRIMARY_60}; color: {UiColors.PRIMARY_10}; }}
                """
            )
        self.btn_up.clicked.connect(lambda: self.set_value(self._value + self._step, emit=True))
        self.btn_down.clicked.connect(lambda: self.set_value(self._value - self._step, emit=True))
        vlay.addWidget(self.btn_up)
        vlay.addWidget(self.btn_down)
        lay.addWidget(btn_col)

    def value(self) -> float:
        return self._value

    def set_value(self, val: float, *, emit: bool = False) -> None:
        clamped = round(max(self._min, min(self._max, float(val))), 2)
        self._value = clamped
        self.edit.setText(f"{clamped:.2f}")
        if emit:
            self.valueChanged.emit(clamped)

    def _on_edited(self) -> None:
        try:
            v = float(self.edit.text().strip())
        except ValueError:
            v = self._value
        self.set_value(v, emit=True)


_CIRCLE_KEY_COMPACT_MAP = {
    "Left Click": "LMB",
    "Right click": "RMB",
    "Middle Click": "MMB",
    "X button1": "XB1",
    "X button2": "XB2",
    "Wheel Up": "W↑",
    "Wheel Down": "W↓",
    "Backspace": "BS",
    "CapsLock": "Caps",
    "Escape": "Esc",
    "Delete": "Del",
    "Insert": "Ins",
    "PageUp": "PgUp",
    "PageDown": "PgDn",
    "L-Stick": "LS",
    "R-Stick": "RS",
    "D-Up": "D↑",
    "D-Down": "D↓",
    "D-Left": "D←",
    "D-Right": "D→",
    "Semicolon": ";",
    "Apostrophe": "'",
    "BracketLeft": "[",
    "BracketRight": "]",
    "Backslash": "\\",
    "Comma": ",",
    "Period": ".",
    "Slash": "/",
    "Minus": "-",
    "Equal": "=",
}


def compact_circle_key_label(text: str) -> str:
    """Shorten long display key names so every keymap badge fits cleanly inside a circle."""
    raw = (text or "").strip()
    if not raw or raw == "...":
        return raw
    if " + " in raw:
        parts = [compact_circle_key_label(p) for p in raw.split(" + ") if p.strip()]
        return "\n".join(parts[:2]) if len(parts) <= 2 else f"{parts[0]}\n+{len(parts) - 1}"
    mapped = _CIRCLE_KEY_COMPACT_MAP.get(raw, raw)
    if "\n" not in mapped and " " in mapped and len(mapped) > 6:
        return mapped.replace(" ", "\n", 1)
    return mapped


def paint_key_circle(
    painter: QPainter,
    cx: float,
    cy: float,
    text: str,
    *,
    diameter: float = 26.0,
    bg_color: QColor,
    border_color: QColor,
    border_width: float = 1.2,
    text_color: QColor,
    max_font_px: int = 12,
    min_font_px: int = 6,
) -> QRectF:
    """Paint a uniform circular keymap badge and auto-fit its label inside the circle."""
    rect = QRectF(cx - diameter / 2.0, cy - diameter / 2.0, diameter, diameter)
    painter.setPen(QPen(border_color, border_width))
    painter.setBrush(bg_color)
    painter.drawEllipse(rect)

    label = compact_circle_key_label(text)
    if not label:
        return rect

    lines = label.split("\n")
    max_w = max(8.0, diameter - 4.0)
    max_h = max(8.0, diameter - 2.0)
    start_px = max_font_px if len(lines) == 1 else min(max_font_px, 8)
    chosen_font: Optional[QFont] = None
    for px in range(start_px, min_font_px - 1, -1):
        font = ui_font(px, bold=True)
        fm = QFontMetrics(font)
        if all(fm.horizontalAdvance(ln) <= max_w for ln in lines) and fm.lineSpacing() * len(lines) <= max_h + 2:
            chosen_font = font
            break
    if chosen_font is None:
        chosen_font = ui_font(min_font_px, bold=True)

    painter.setFont(chosen_font)
    painter.setPen(text_color)
    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)
    return rect


SHARED_QSS = f"""
QWidget {{
    font-family: "Rubik", "Segoe UI", sans-serif;
    color: {UiColors.PRIMARY_10};
}}
QComboBox {{
    background-color: {UiColors.PRIMARY_80};
    border: 1px solid {UiColors.PRIMARY_50};
    border-radius: 4px;
    padding: 4px 8px;
    color: {UiColors.PRIMARY_10};
    min-height: 20px;
}}
QComboBox:hover {{
    border-color: {UiColors.PRIMARY_40};
}}
QComboBox::drop-down {{
    border: none;
    width: 22px;
    subcontrol-origin: padding;
    subcontrol-position: center right;
}}
QComboBox::down-arrow {{
    image: url({(ASSETS_DIR / "DownPointingArrow.svg").as_posix()});
    width: 10px;
    height: 10px;
}}
QComboBox QAbstractItemView {{
    background-color: {UiColors.PRIMARY_70};
    border: 1px solid {UiColors.PRIMARY_50};
    selection-background-color: {UiColors.ACCENT_NORMAL};
    color: {UiColors.PRIMARY_10};
    outline: 0;
}}
QSlider::groove:horizontal {{
    height: 3px;
    background: {UiColors.PRIMARY_50};
    border-radius: 1px;
}}
QSlider::sub-page:horizontal {{
    background: {UiColors.ACCENT_NORMAL};
    border-radius: 1px;
}}
QSlider::handle:horizontal {{
    background: {UiColors.ACCENT_NORMAL};
    width: 12px;
    height: 12px;
    margin: -5px 0;
    border-radius: 6px;
}}
QToolTip {{
    background-color: {UiColors.PRIMARY_100};
    color: {UiColors.PRIMARY_10};
    border: 1px solid {UiColors.PRIMARY_60};
    padding: 4px 8px;
    font-size: 11px;
}}
QScrollBar:vertical {{
    background: {UiColors.PRIMARY_80};
    width: 6px;
    margin: 0px;
}}
QScrollBar::handle:vertical {{
    background: {UiColors.PRIMARY_50};
    border-radius: 3px;
    min-height: 24px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
"""
