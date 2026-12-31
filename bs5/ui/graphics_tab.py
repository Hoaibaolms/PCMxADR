"""The Đồ họa tab of the settings page: this PC's parts, whether the CPU or the GPU handles the picture, the phone's own
screen, and how long pictures are held against stutter."""

from __future__ import annotations

import threading
from typing import Sequence, Tuple

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout

from bs5.core.graphics import PROCESSORS, VIDEO_BUFFERS, GraphicsSettings
from bs5.core.hardware import HardwareInfo, read_hardware
from bs5.ui.settings_widgets import SettingsTab, Switch, add_divider, choice_row, switch_row, tab_label
from bs5.ui.theme import UiColors, ui_font


class _PartBox(QFrame):
    """One part of the PC: its kind, its name and a few figures; blank until it is known."""

    def __init__(self, kind: str) -> None:
        super().__init__()
        self.setObjectName("PartBox")
        self.setMinimumHeight(128)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)  # a long name never widens it
        self.name = QLabel()
        self.name.setFont(ui_font(14, bold=True))
        self.name.setStyleSheet(f"color: {UiColors.PRIMARY_10};")
        self.name.setWordWrap(True)
        self._figures = QGridLayout()
        self._figures.setVerticalSpacing(4)
        self._figures.setColumnStretch(0, 1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(4)
        lay.addWidget(tab_label(kind, 12))
        lay.addWidget(self.name)
        lay.addStretch(1)
        lay.addLayout(self._figures)

    def show_part(self, name: str, figures: Sequence[Tuple[str, str]] = ()) -> None:
        self.name.setText(name)
        for row, (label, value) in enumerate(figures):
            self._figures.addWidget(tab_label(label, 12), row, 0)
            self._figures.addWidget(tab_label(value, 12, UiColors.PRIMARY_10), row, 1, Qt.AlignmentFlag.AlignRight)


class GraphicsTab(SettingsTab):
    _hardwareRead = Signal(object)

    def __init__(self) -> None:
        super().__init__(
            GraphicsSettings(),
            f"QFrame#PartBox {{ background: transparent; border: 1px solid {UiColors.PRIMARY_50}; }}",
        )
        self._reading = False
        self.cpu, self.gpu, self.ram = boxes = _PartBox("CPU"), _PartBox("GPU"), _PartBox("RAM")
        parts = QHBoxLayout()
        parts.setSpacing(12)
        for box in boxes:
            parts.addWidget(box, 1)
        self.processor, choices = choice_row(("Tự động", "CPU", "GPU"))
        self.sw_stay_awake = Switch()
        self.sw_screen_off = Switch()
        self.video_buffer, buffers = choice_row([f"{ms} ms" for ms in VIDEO_BUFFERS])
        lay = self.body_layout
        lay.addLayout(parts)
        lay.addSpacing(22)
        lay.addWidget(tab_label("Ưu tiên dùng", 15, UiColors.PRIMARY_10))
        lay.addSpacing(12)
        lay.addLayout(choices)
        add_divider(lay)
        lay.addLayout(switch_row("Chống khóa màn hình", self.sw_stay_awake))
        lay.addSpacing(8)
        lay.addLayout(switch_row("Tắt màn hình điện thoại (PC vẫn chiếu)", self.sw_screen_off))
        lay.addSpacing(8)
        lay.addWidget(tab_label("Đệm chống khựng hình"))
        lay.addSpacing(8)
        lay.addLayout(buffers)
        lay.addStretch(1)
        for signal in (
            self.processor.idToggled, self.sw_stay_awake.toggled, self.sw_screen_off.toggled, self.video_buffer.idToggled,
        ):  # fmt: skip
            signal.connect(lambda *_: self.changed.emit())
        self._hardwareRead.connect(self._show_hardware)
        self.load(self._saved)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._reading:
            self._reading = True  # once is enough: the parts do not change while the app runs
            threading.Thread(target=self._read_hardware, name="hardware", daemon=True).start()

    def _read_hardware(self) -> None:
        """Off the window's thread: a sleeping graphics card takes a moment to answer."""
        info = read_hardware()
        try:
            self._hardwareRead.emit(info)
        except RuntimeError:
            pass  # the app was closed meanwhile

    def _show_hardware(self, info: HardwareInfo) -> None:
        if info.cpu is not None:
            self.cpu.show_part(
                info.cpu.name,
                (
                    ("Clock", f"{info.cpu.mhz / 1000:.1f} GHz"),
                    ("Cores", str(info.cpu.cores)),
                    ("Threads", str(info.cpu.threads)),
                ),
            )
        if info.gpu is not None:
            figures = (
                ("Clock", info.gpu.mhz, " MHz"), ("Cores", info.gpu.cores, ""), ("VRAM", info.gpu.memory_gb, " GB"),
            )  # fmt: skip
            self.gpu.show_part(info.gpu.name, [(label, f"{value}{unit}") for label, value, unit in figures if value])
        if info.ram_gb is not None:
            self.ram.show_part(f"{info.ram_gb} GB")

    def value(self) -> GraphicsSettings:
        return GraphicsSettings(
            processor=PROCESSORS[self.processor.checkedId()],
            stay_awake=self.sw_stay_awake.isChecked(),
            screen_off=self.sw_screen_off.isChecked(),
            video_buffer=VIDEO_BUFFERS[self.video_buffer.checkedId()],
        )

    def load(self, settings: GraphicsSettings) -> None:
        with QSignalBlocker(self):
            self.processor.button(PROCESSORS.index(settings.processor)).setChecked(True)
            self.sw_stay_awake.setChecked(settings.stay_awake)
            self.sw_screen_off.setChecked(settings.screen_off)
            self.video_buffer.button(VIDEO_BUFFERS.index(settings.video_buffer)).setChecked(True)
        self._saved = settings
