"""What the settings page and the app's question boxes are built from."""

from __future__ import annotations

from typing import Any, Optional, Sequence, Tuple

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from bs5.ui.app_cursor import app_hand_cursor
from bs5.ui.theme import SvgIconButton, ToggleSwitch, UiColors, ui_font


def tab_label(text: str, px: int = 14, color: str = UiColors.PRIMARY_20) -> QLabel:
    label = QLabel(text)
    label.setFont(ui_font(px))
    label.setStyleSheet(f"color: {color}; background: transparent;")
    return label


def solid_button(text: str, normal: str, hover: str, click: str, color: str = UiColors.PRIMARY_10) -> QPushButton:
    button = QPushButton(text)
    button.setFont(ui_font(14, bold=True))
    button.setFixedHeight(32)
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    button.setCursor(app_hand_cursor())
    button.setStyleSheet(
        f"QPushButton {{ background: {normal}; color: {color}; border: none; padding: 0px 16px; }}"
        f"QPushButton:hover {{ background: {hover}; }} QPushButton:pressed {{ background: {click}; }}"
        "QPushButton:disabled { background: #1F518E; color: #7595BB; }"  # BlueStacks' faded blue
    )
    return button


def text_box(name: str) -> QLineEdit:
    """A line to type in, for a question box; the name is what a screen reader says."""
    edit = QLineEdit()
    edit.setFont(ui_font(14))
    edit.setFixedHeight(32)
    edit.setAccessibleName(name)
    edit.setStyleSheet(
        f"QLineEdit {{ background: {UiColors.PRIMARY_90}; border: 1px solid {UiColors.PRIMARY_50}; padding: 0px 8px;"
        f" color: {UiColors.PRIMARY_10}; placeholder-text-color: {UiColors.PRIMARY_30};"
        f" selection-background-color: {UiColors.ACCENT_NORMAL}; selection-color: {UiColors.PRIMARY_10}; }}"
        f"QLineEdit:focus {{ border-color: {UiColors.ACCENT_NORMAL}; }}"
    )
    return edit


class PageBox(QFrame):
    """Dims the whole page and asks something in a box in its middle; its X answers no.

    Without a title the X stands at the end of the content's first line.
    """

    def __init__(
        self,
        parent: QWidget,
        title: str,
        content: QWidget,
        yes: QPushButton,
        no: Optional[QPushButton] = None,
        other: Optional[QPushButton] = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("PageBox")
        self.setStyleSheet(
            "QFrame#PageBox { background: rgba(0, 0, 0, 200); border: none; }"
            f"QFrame#PageBoxFrame {{ background: {UiColors.PRIMARY_70}; border: 1px solid {UiColors.PRIMARY_60}; }}"
        )
        self.box = QFrame()
        self.box.setObjectName("PageBoxFrame")
        self.box.setFixedWidth(320 if other is None else 420)
        self.btn_x = SvgIconButton("CloseSmall", btn_size=24, icon_size=14)
        self.btn_x.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_x.setAccessibleName("Đóng" if no is None else no.text())
        self.btn_x.clicked.connect(self.hide)

        buttons = QHBoxLayout()
        buttons.setSpacing(12)
        buttons.addWidget(yes, 168)
        if other is not None:
            buttons.addWidget(other, 108)
        if no is not None:
            no.clicked.connect(self.hide)
            buttons.addWidget(no, 108)
        box_lay = QVBoxLayout(self.box)
        box_lay.setContentsMargins(16, 18, 16, 21)
        box_lay.setSpacing(27)
        if title:
            lbl_title = QLabel(title)
            lbl_title.setFont(ui_font(16, bold=True))
            head = QHBoxLayout()
            head.addWidget(lbl_title, 1)
            head.addWidget(self.btn_x)
            box_lay.addLayout(head)
            box_lay.addWidget(content)
        else:
            both = QGridLayout()
            both.addWidget(content, 0, 0)
            both.addWidget(self.btn_x, 0, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
            box_lay.addLayout(both)
        box_lay.addLayout(buttons)
        QGridLayout(self).addWidget(self.box, 0, 0, Qt.AlignmentFlag.AlignCenter)
        self.hide()


class Choice(QAbstractButton):
    """One round choice: a ring, or a filled circle with a white dot when chosen."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.setText(text)
        self.setCheckable(True)
        self.setFont(ui_font(14))
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(app_hand_cursor())
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def sizeHint(self) -> QSize:
        return QSize(28 + self.fontMetrics().horizontalAdvance(self.text()), 22)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        center = QPointF(9.5, self.height() / 2)
        lit = self.isChecked() or self.underMouse()
        if self.isChecked():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(UiColors.ACCENT_NORMAL))
            p.drawEllipse(center, 9, 9)
            p.setBrush(QColor("#FFFFFF"))
            p.drawEllipse(center, 3.5, 3.5)
        else:
            p.setPen(QPen(QColor(UiColors.PRIMARY_10 if lit else UiColors.PRIMARY_20), 1.5))
            p.drawEllipse(center, 8.25, 8.25)
        p.setPen(QColor(UiColors.PRIMARY_10 if lit else UiColors.PRIMARY_20))
        p.drawText(self.rect().adjusted(27, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        p.end()


def choice_row(names: Sequence[str]) -> Tuple[QButtonGroup, QHBoxLayout]:
    """Choices side by side, of which one is on; their ids count from 0."""
    row = QHBoxLayout()
    group = QButtonGroup(row)
    for index, name in enumerate(names):
        choice = Choice(name)
        group.addButton(choice, index)
        row.addWidget(choice, 1)
    return group, row


class Switch(ToggleSwitch):
    """The app's switch, an empty outline while off."""

    def __init__(self) -> None:
        super().__init__(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def paintEvent(self, event) -> None:
        if self.isChecked():
            super().paintEvent(event)
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(UiColors.PRIMARY_10 if self.underMouse() else UiColors.PRIMARY_20)
        p.setPen(QPen(color, 1.5))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 8, 8)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(UiColors.PRIMARY_10))
        p.drawEllipse(QPointF(9, 9), 5, 5)
        p.end()


def switch_row(text: str, switch: ToggleSwitch) -> QHBoxLayout:
    switch.setAccessibleName(text)
    row = QHBoxLayout()
    row.addWidget(tab_label(text))
    row.addStretch(1)
    row.addWidget(switch)
    return row


def add_divider(lay: QVBoxLayout) -> None:
    line = QFrame()
    line.setFixedHeight(1)
    line.setStyleSheet(f"background: {UiColors.PRIMARY_60}; border: none;")
    lay.addSpacing(12)
    lay.addWidget(line)
    lay.addSpacing(12)


class SettingsTab(QScrollArea):
    """Shows one set of settings and says when the user has made it differ from the saved one."""

    changed = Signal()

    def __init__(self, saved: Any, style: str = "") -> None:
        super().__init__()
        self._saved = saved
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        body = QWidget()
        body.setObjectName("SettingsTabBody")
        self.setStyleSheet(
            "QScrollArea, QWidget#SettingsTabBody { background: transparent; border: none; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }" + style
        )
        self.body_layout = QVBoxLayout(body)
        self.body_layout.setContentsMargins(22, 18, 22, 16)
        self.body_layout.setSpacing(0)
        self.setWidget(body)

    def value(self) -> Any:
        """The settings as shown right now."""
        raise NotImplementedError

    def load(self, settings: Any) -> None:
        """Show these settings as the saved ones."""
        raise NotImplementedError

    def is_changed(self) -> bool:
        return self.value() != self._saved

    def keep(self) -> None:
        self._saved = self.value()

    def revert(self) -> None:
        self.load(self._saved)
