"""The phone's CPU and GPU in the topbar: how busy they are, and below that how hot, each in a box of its own colour."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QWidget

from bs5.core.phone_load import PhoneLoad
from bs5.ui.theme import UiColors, ui_font

_LINE = 13  # px; two of them and the frame fit the 32px topbar


class _ChipBox(QFrame):
    """One chip's two numbers, framed like the sidebar's audio box."""

    def __init__(self, name: str, colours: tuple[str, str]) -> None:
        super().__init__()
        self.setObjectName("ChipBox")
        self.setStyleSheet(
            f"QFrame#ChipBox {{ background: {colours[0]}; border: 1px solid {colours[1]}; border-radius: 8px; }}"
            f"QLabel {{ color: {UiColors.PRIMARY_10}; background: transparent; border: none; }}"
        )
        grid = QGridLayout(self)
        grid.setContentsMargins(6, 0, 3, 0)
        grid.setHorizontalSpacing(4)
        grid.setVerticalSpacing(0)
        self.lbl_busy, self.lbl_heat = QLabel(), QLabel()
        font = ui_font(11)
        for label, row, column in ((QLabel(name), 0, 0), (self.lbl_busy, 0, 1), (self.lbl_heat, 1, 1)):
            label.setFont(font)
            label.setFixedHeight(_LINE)
            grid.addWidget(label, row, column)
        # Room for the widest value, so nothing moves when the numbers change.
        width = max(QFontMetrics(font).horizontalAdvance(text) for text in ("100%", "100°C"))
        self.lbl_busy.setFixedWidth(width + 2)

    def show_numbers(self, busy: Optional[int], heat: Optional[int]) -> None:
        self.lbl_busy.setText("" if busy is None else f"{busy}%")
        self.lbl_heat.setText("" if heat is None else f"{heat}°C")
        self.setVisible((busy, heat) != (None, None))


class PhoneLoadView(QWidget):
    """Hidden until the phone's first numbers arrive; a number the phone does not tell stays blank."""

    def __init__(self) -> None:
        super().__init__()
        # The topbar drags the app and maximizes it on a double click, here too.
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setObjectName("PhoneLoadView")
        self.setStyleSheet("QWidget#PhoneLoadView { background: transparent; border: none; }")
        self.cpu = _ChipBox("CPU", UiColors.CPU_BOX)
        self.gpu = _ChipBox("GPU", UiColors.GPU_BOX)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 1)  # the topbar's own line below
        lay.setSpacing(4)
        for box in (self.cpu, self.gpu):
            lay.addWidget(box, 0, Qt.AlignmentFlag.AlignVCenter)
        self.hide()

    def show_load(self, load: Optional[PhoneLoad]) -> None:
        """None while no phone is mirrored."""
        if load is not None:
            self.cpu.show_numbers(load.cpu, load.cpu_temp)
            self.gpu.show_numbers(load.gpu, load.gpu_temp)
        self.setVisible(load is not None)
