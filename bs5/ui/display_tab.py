"""The Hiển thị tab of the settings page: the resolution of the phone's picture."""

from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal
from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from bs5.core.display import READY_MADE, DisplaySettings
from bs5.ui.app_cursor import app_hand_cursor
from bs5.ui.settings_widgets import Choice, SettingsTab, tab_label
from bs5.ui.theme import SvgIconButton, UiColors, load_pixmap, ui_font

_ALWAYS = (None, *READY_MADE)  # offered above the sizes the user added


class DisplayTab(SettingsTab):
    addRequested = Signal()  # "Thêm độ phân giải" was pressed; the page asks for the size

    def __init__(self) -> None:
        super().__init__(
            DisplaySettings(),
            f"""
            QPushButton#AddResolution {{
                background: {UiColors.PRIMARY_60}; color: {UiColors.PRIMARY_10}; border: none; padding: 0px 10px;
            }}
            QPushButton#AddResolution:hover {{ background: {UiColors.PRIMARY_50}; }}
            QPushButton#AddResolution:pressed {{ background: {UiColors.PRIMARY_40}; }}
            """,
        )
        self._sizes: List[int] = []
        self.choices = QButtonGroup(self)  # ids count through _ALWAYS, then the added sizes
        self._rows = QVBoxLayout()
        self._rows.setSpacing(10)
        self._none_yet = tab_label("Chưa có độ phân giải tùy chỉnh nào", 12)
        self.btn_add = QPushButton(" Thêm độ phân giải")
        self.btn_add.setObjectName("AddResolution")
        self.btn_add.setFont(ui_font(12, bold=True))
        self.btn_add.setIcon(load_pixmap("AddSmall", 14, 14))
        self.btn_add.setIconSize(QSize(14, 14))
        self.btn_add.setFixedHeight(26)
        self.btn_add.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_add.setCursor(app_hand_cursor())

        lay = self.body_layout
        lay.addWidget(tab_label("Độ phân giải màn hình", 15, UiColors.PRIMARY_10))
        lay.addSpacing(12)
        for index, size in enumerate(_ALWAYS):
            choice = Choice(str(size) if size else "Gốc (Tỷ lệ điện thoại)")
            self.choices.addButton(choice, index)
            lay.addWidget(choice, 0, Qt.AlignmentFlag.AlignLeft)
            lay.addSpacing(10)
        lay.addLayout(self._rows)
        lay.addWidget(self._none_yet)
        lay.addSpacing(12)
        lay.addWidget(self.btn_add, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addStretch(1)

        self.choices.idToggled.connect(lambda *_: self.changed.emit())
        self.btn_add.clicked.connect(self.addRequested)
        self.load(self._saved)

    def _show(self, sizes: List[int], chosen: Optional[int]) -> None:
        with QSignalBlocker(self):
            for button in self.choices.buttons()[len(_ALWAYS):]:
                self.choices.removeButton(button)
            while self._rows.count():
                row = self._rows.takeAt(0).widget()
                row.hide()
                row.deleteLater()
            self._sizes = list(sizes)
            for index, size in enumerate(self._sizes, len(_ALWAYS)):
                self._rows.addWidget(self._size_row(index, size))
            self._none_yet.setVisible(not self._sizes)
            options = [*_ALWAYS, *self._sizes]
            self.choices.button(options.index(chosen) if chosen in options else 0).setChecked(True)

    def _size_row(self, index: int, size: int) -> QWidget:
        choice = Choice(str(size))
        self.choices.addButton(choice, index)
        remove = SvgIconButton("CloseSmall", btn_size=22, icon_size=10, tooltip="Xóa")
        remove.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        remove.setAccessibleName(f"Xóa {choice.text()}")
        remove.clicked.connect(lambda: self._remove(size))
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(choice)
        lay.addWidget(remove)
        lay.addStretch(1)
        return row

    def add(self, size: int) -> None:
        """Add a size and choose it; one that is already there is only chosen."""
        self._show(self._sizes if size in (*_ALWAYS, *self._sizes) else [*self._sizes, size], size)
        self.changed.emit()

    def _remove(self, size: int) -> None:
        self._show([s for s in self._sizes if s != size], self.value().chosen)
        self.changed.emit()

    def value(self) -> DisplaySettings:
        return DisplaySettings(tuple(self._sizes), [*_ALWAYS, *self._sizes][self.choices.checkedId()])

    def load(self, settings: DisplaySettings) -> None:
        self._show(list(settings.custom), settings.chosen)
        self._saved = self.value()
