"""The Hiệu suất tab of the settings page: bit rate, video codec, frame rate, VSync, the FPS readout and the camera pan's
curve."""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QGraphicsOpacityEffect,
    QSlider,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from bs5.core.performance import AUTO_BIT_RATE, CODECS, MAX_BIT_RATE, MAX_FPS, PerformanceSettings
from bs5.ui.app_cursor import app_hand_cursor
from bs5.ui.settings_widgets import SettingsTab, Switch, add_divider, choice_row, switch_row, tab_label
from bs5.ui.theme import UiColors, ui_font

_KNOB = 16
_CURVE_NAMES = {"k7xd": "K7XD", "batkey": "BATKEY"}  # one choice for each of spline.PAN_CURVES
_CURVES = tuple(_CURVE_NAMES)
_FINE = 100  # knob places per whole value, so that a slider of few values still glides with the mouse


class _Slider(QSlider):
    """Goes straight to where it is pressed, and leaves the wheel to the page it scrolls with."""

    released = Signal()

    def __init__(self, maximum: int) -> None:
        super().__init__(Qt.Orientation.Horizontal)
        self.setRange(0, maximum)
        self.setFixedHeight(18)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(app_hand_cursor())

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            x = round(event.position().x() - _KNOB / 2)
            self.setValue(QStyle.sliderValueFromPosition(0, self.maximum(), x, self.width() - _KNOB))
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        self.released.emit()

    def wheelEvent(self, event) -> None:
        event.ignore()


class _Scale(QWidget):
    """The slider's two ends in numbers and, if asked for, a tick at one value in between."""

    def __init__(self, maximum: int, tick: Optional[int]) -> None:
        super().__init__()
        self._maximum, self._tick = maximum, tick
        self.setFont(ui_font(12))
        self.setFixedHeight(20)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setPen(QColor(UiColors.PRIMARY_20))
        area = self.rect().adjusted(0, 3, 0, 0)
        p.drawText(area, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, "0")
        p.drawText(area, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop, str(self._maximum))
        if self._tick is not None:
            x = _KNOB / 2 + (self.width() - _KNOB) * self._tick / self._maximum  # where the knob's middle is
            p.fillRect(QRectF(x - 0.75, 0, 1.5, 4), QColor(UiColors.ACCENT_NORMAL))
            p.setPen(QColor(UiColors.PRIMARY_10))
            p.drawText(QRectF(x - 40, 4, 80, 16), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, f"{self._tick} FPS")
        p.end()


class _ValueRow(QWidget):
    """A slider with its value in words above it and its range below."""

    valueChanged = Signal(int)

    def __init__(self, maximum: int, words: Callable[[int], str], tick: Optional[int] = None) -> None:
        super().__init__()
        self._words = words
        self.lbl_value = tab_label("", color=UiColors.PRIMARY_10)
        self._value = 0
        self.slider = _Slider(maximum * _FINE)
        self.slider.valueChanged.connect(self._on_moved)
        self.slider.released.connect(lambda: self.set_value(self._value))  # the knob ends up on the value shown
        self._dim = QGraphicsOpacityEffect(self)
        self._dim.setOpacity(0.4)
        self._dim.setEnabled(False)
        self.setGraphicsEffect(self._dim)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.lbl_value)
        lay.addWidget(self.slider)
        lay.addWidget(_Scale(maximum, tick))
        self.lbl_value.setText(words(0))

    def value(self) -> int:
        return self._value

    def set_value(self, value: int) -> None:
        self.slider.setValue(value * _FINE)

    def _on_moved(self, place: int) -> None:
        value = round(place / _FINE)
        if value != self._value:
            self._value = value
            self.lbl_value.setText(self._words(value))
            self.valueChanged.emit(value)

    def set_dimmed(self, dimmed: bool) -> None:
        self.setEnabled(not dimmed)
        self._dim.setEnabled(dimmed)


class PerformanceTab(SettingsTab):
    def __init__(self) -> None:
        super().__init__(
            PerformanceSettings(),
            f"""
            QSlider {{ background: transparent; }}
            QSlider::handle:horizontal {{
                background: {UiColors.ACCENT_NORMAL}; width: {_KNOB}px; height: {_KNOB}px; margin: -7px 0; border-radius: 8px;
            }}
            QSlider::handle:horizontal:hover {{ background: {UiColors.ACCENT_HOVER}; }}
            QSlider::handle:horizontal:disabled, QSlider::sub-page:horizontal:disabled {{ background: {UiColors.PRIMARY_20}; }}
            """,
        )

        self.sw_auto = Switch()
        self.bit_rate = _ValueRow(
            MAX_BIT_RATE,
            lambda value: f"Tốc độ bit : {value} Mbps" if value else "Tốc độ bit : Tự động",
        )
        self.codec, codecs = choice_row(("Tự động", "H.264", "HEVC (H.265)"))
        self.max_fps = _ValueRow(
            MAX_FPS,
            lambda value: f"Tốc độ khung hình : {value}" if value else "Tốc độ khung hình : Không giới hạn",
            tick=60,
        )
        self.sw_vsync = Switch()
        self.sw_show_fps = Switch()
        self.pan_curve, curves = choice_row(tuple(_CURVE_NAMES.values()))

        lay = self.body_layout
        lay.addWidget(tab_label("Chất lượng truyền & mã hóa", 15, UiColors.PRIMARY_10))
        lay.addSpacing(8)
        lay.addLayout(switch_row("Bitrate tự động", self.sw_auto))
        lay.addSpacing(10)
        lay.addWidget(self.bit_rate)
        lay.addSpacing(12)
        lay.addWidget(tab_label("Chuẩn nén video"))
        lay.addSpacing(8)
        lay.addLayout(codecs)
        add_divider(lay)
        lay.addWidget(self.max_fps)
        add_divider(lay)
        lay.addLayout(switch_row("Bật VSync (Để tránh xé hình)", self.sw_vsync))
        lay.addSpacing(8)
        lay.addLayout(switch_row("Hiển thị FPS khi chơi game", self.sw_show_fps))
        lay.addSpacing(8)
        lay.addWidget(tab_label("Kiểu nhạy xoay màn"))
        lay.addSpacing(8)
        lay.addLayout(curves)
        lay.addStretch(1)

        self.sw_auto.toggled.connect(self._on_auto)
        for signal in (
            self.sw_auto.toggled, self.bit_rate.valueChanged, self.codec.idToggled,
            self.max_fps.valueChanged, self.sw_vsync.toggled, self.sw_show_fps.toggled, self.pan_curve.idToggled,
        ):  # fmt: skip
            signal.connect(lambda *_: self.changed.emit())
        self.load(self._saved)

    def _on_auto(self, on: bool) -> None:
        """Auto shows the rate it uses; turned off, the slider starts from the rate that was saved."""
        self.bit_rate.set_dimmed(on)
        self.bit_rate.set_value(AUTO_BIT_RATE if on else self._saved.bit_rate)

    def value(self) -> PerformanceSettings:
        return PerformanceSettings(
            auto_bit_rate=self.sw_auto.isChecked(),
            bit_rate=self.bit_rate.value(),
            codec=CODECS[self.codec.checkedId()],
            max_fps=self.max_fps.value(),
            vsync=self.sw_vsync.isChecked(),
            show_fps=self.sw_show_fps.isChecked(),
            pan_curve=_CURVES[self.pan_curve.checkedId()],
        )

    def load(self, settings: PerformanceSettings) -> None:
        """Show these settings as the saved ones."""
        self._saved = settings
        with QSignalBlocker(self):
            self.sw_auto.setChecked(settings.auto_bit_rate)
            self._on_auto(settings.auto_bit_rate)
            self.codec.button(CODECS.index(settings.codec)).setChecked(True)
            self.max_fps.set_value(settings.max_fps)
            self.sw_vsync.setChecked(settings.vsync)
            self.sw_show_fps.setChecked(settings.show_fps)
            self.pan_curve.button(_CURVES.index(settings.pan_curve)).setChecked(True)
        self._saved = self.value()
