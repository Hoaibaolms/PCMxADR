"""Settings page opened by the gear button: a tab list as in BlueStacks."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QIntValidator, QPainter, QPen
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from bs5.core.display import MAX_SIZE, MIN_SIZE
from bs5.ui.app_cursor import app_hand_cursor
from bs5.ui.display_tab import DisplayTab
from bs5.ui.graphics_tab import GraphicsTab
from bs5.ui.performance_tab import PerformanceTab
from bs5.ui.settings_widgets import PageBox, solid_button, text_box
from bs5.ui.theme import UiColors, ui_font

SETTINGS_TABS = ("Hiệu suất", "Hiển thị", "Đồ họa")


class _CloseButton(QPushButton):
    """The X that closes the page, in the titlebar's icon colour, white on red under the pointer."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setFixedSize(44, 38)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(app_hand_cursor())
        self.setToolTip("Đóng")
        self.setAccessibleName("Đóng")

    def event(self, event: QEvent) -> bool:
        if event.type() in (QEvent.Type.Enter, QEvent.Type.Leave):
            self.update()
        return super().event(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        lit = self.isDown() or self.underMouse()
        if lit:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#8F000E" if self.isDown() else "#D70015"))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8.0, 8.0)
        p.setPen(QPen(QColor("#FFFFFF" if lit else UiColors.PRIMARY_20), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        c, r = QPointF(self.width() / 2.0, self.height() / 2.0), 5.5
        p.drawLine(c + QPointF(-r, -r), c + QPointF(r, r))
        p.drawLine(c + QPointF(r, -r), c + QPointF(-r, r))
        p.end()


class _TabButton(QPushButton):
    """One line of the tab list; the open tab is brighter, with a blue line as wide as its name."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.setCheckable(True)
        self.setFont(ui_font(14))
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(app_hand_cursor())
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        # 31px apart as in BlueStacks, closer together when the app window is low.
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(24)
        self.setMaximumHeight(31)
        self._changed = False

    def set_changed(self, changed: bool) -> None:
        """Show the red dot of a tab with unsaved changes."""
        self._changed = changed
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        lit = self.isChecked() or self.underMouse()
        p.setPen(QColor(UiColors.PRIMARY_10 if lit else UiColors.PRIMARY_20))
        fm = p.fontMetrics()
        baseline = (self.height() + fm.ascent() - fm.descent()) // 2
        p.drawText(0, baseline, self.text())
        if self.isChecked():
            p.fillRect(QRectF(0, baseline + 4, fm.horizontalAdvance(self.text()), 1.6), QColor(UiColors.ACCENT_NORMAL))
        if self._changed:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(UiColors.DANGER_NORMAL))
            p.drawEllipse(QPointF(self.width() - 22, self.height() / 2), 3, 3)
        p.end()


class _DiscardPrompt(PageBox):
    """Asks before unsaved changes are thrown away."""

    def __init__(self, parent: QWidget) -> None:
        text = QLabel("Bạn có chắc muốn hủy các thay đổi và rời\nkhỏi thẻ này không?")
        text.setFont(ui_font(14))
        text.setStyleSheet(f"color: {UiColors.PRIMARY_20};")
        self.btn_discard = solid_button("Hủy thay đổi", UiColors.DANGER_NORMAL, UiColors.DANGER_HOVER, UiColors.DANGER_CLICK)
        self.btn_keep = solid_button("Không", UiColors.PRIMARY_10, "#FFFFFF", UiColors.PRIMARY_20, UiColors.PRIMARY_90)
        super().__init__(parent, "Hủy thay đổi", text, self.btn_discard, self.btn_keep)


class _AddResolution(PageBox):
    """Asks for a new max size."""

    added = Signal(int)

    def __init__(self, parent: QWidget) -> None:
        label = QLabel("Max size")
        label.setFont(ui_font(14))
        label.setStyleSheet(f"color: {UiColors.PRIMARY_20};")
        self.edit = text_box(label.text())
        self.edit.setPlaceholderText(f"{MIN_SIZE}-{MAX_SIZE}")
        self.edit.setValidator(QIntValidator(MIN_SIZE, MAX_SIZE, self.edit))
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        lay.addWidget(label)
        lay.addWidget(self.edit, 1)
        self.btn_ok = solid_button("Thêm", UiColors.ACCENT_NORMAL, UiColors.ACCENT_HOVER, UiColors.ACCENT_CLICK)
        self.btn_cancel = solid_button("Hủy", UiColors.PRIMARY_10, "#FFFFFF", UiColors.PRIMARY_20, UiColors.PRIMARY_90)
        super().__init__(parent, "Thêm độ phân giải", row, self.btn_ok, self.btn_cancel)
        self.btn_ok.clicked.connect(self._accept)
        self.edit.returnPressed.connect(self._accept)  # only with a number in range, says the validator
        self.edit.textChanged.connect(self._check)

    def open_empty(self) -> None:
        self.edit.clear()
        self._check()
        self.show()
        self.edit.setFocus(Qt.FocusReason.OtherFocusReason)

    def _check(self) -> None:
        self.btn_ok.setEnabled(self.edit.hasAcceptableInput())

    def _accept(self) -> None:
        self.hide()
        self.added.emit(int(self.edit.text()))

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.parentWidget().setFocus(Qt.FocusReason.OtherFocusReason)


class SettingsPage(QFrame):
    """Page in the topbar's colour covering the whole app window.

    It is part of that window: over the topbar it lets the drag through, so the app moves as usual.
    """

    closed = Signal()
    saved = Signal()  # "Lưu thay đổi" was pressed: every tab keeps what it shows
    discarded = Signal()  # the changes were thrown away: every tab goes back to what was saved

    # Below the 32px topbar, so a double click on this X never lands on the app's own window buttons.
    _CLOSE_TOP, _CLOSE_RIGHT = 34, 28

    def __init__(self, window: Optional[QWidget] = None) -> None:
        super().__init__(window)
        self.setObjectName("SettingsPage")
        self.setStyleSheet(f"QFrame#SettingsPage {{ background-color: {UiColors.PRIMARY_80}; border: none; }}")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._changed: set[int] = set()  # tabs with unsaved changes
        self._build_tabs()
        self.btn_close = _CloseButton(self)  # after the tabs, so it stays on top of them
        self.btn_close.clicked.connect(self.request_close)
        # On top of everything, the X too.
        self.add_resolution = _AddResolution(self)
        self.display.addRequested.connect(self.add_resolution.open_empty)
        self.add_resolution.added.connect(self.display.add)
        self.prompt = _DiscardPrompt(self)
        self.prompt.btn_discard.clicked.connect(self._discard)
        self.hide()

    def _build_tabs(self) -> None:
        """Title and tab list on the left, the open tab's framed area on the right, centred in the app."""
        title = QLabel("Cài đặt")
        title.setFont(ui_font(24, bold=True))

        # One page per tab, in the order of SETTINGS_TABS.
        self.performance, self.display, self.graphics = pages = PerformanceTab(), DisplayTab(), GraphicsTab()
        for index, tab in enumerate(pages):
            tab.changed.connect(lambda index=index, tab=tab: self.set_changed(index, tab.is_changed()))
            self.saved.connect(tab.keep)
            self.discarded.connect(tab.revert)
        self.content = QStackedWidget()
        self.content.setObjectName("SettingsContent")
        self.content.setStyleSheet(f"QStackedWidget#SettingsContent {{ border: 1px solid {UiColors.PRIMARY_50}; }}")
        self.tabs = QButtonGroup(self)
        self.tabs.idClicked.connect(self.content.setCurrentIndex)
        names = QWidget()
        names.setMaximumWidth(184)
        names_lay = QVBoxLayout(names)
        names_lay.setContentsMargins(0, 0, 12, 0)
        names_lay.setSpacing(0)
        for index, (name, page) in enumerate(zip(SETTINGS_TABS, pages, strict=True)):
            button = _TabButton(name)
            self.tabs.addButton(button, index)
            names_lay.addWidget(button)
            self.content.addWidget(page)
        names_lay.addStretch()
        self.tabs.button(0).setChecked(True)

        self.btn_save = solid_button(
            "Lưu thay đổi", UiColors.ACCENT_NORMAL, UiColors.ACCENT_HOVER, UiColors.ACCENT_CLICK
        )
        self.btn_save.setEnabled(False)
        self.btn_save.clicked.connect(self._save)
        right = QVBoxLayout()
        right.setSpacing(16)
        right.addWidget(self.content, 1)
        right.addWidget(self.btn_save, 0, Qt.AlignmentFlag.AlignRight)
        columns = QHBoxLayout()
        columns.setSpacing(0)
        columns.addWidget(names, 184)
        columns.addLayout(right, 581)
        body = QWidget()
        body.setMaximumSize(765, 620)  # BlueStacks' size; a smaller app window shrinks it
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(0, 0, 0, 0)
        body_lay.setSpacing(18)
        body_lay.addWidget(title)
        body_lay.addLayout(columns, 1)
        page_lay = QGridLayout(self)  # centres the body both ways once it is at its full size
        page_lay.setContentsMargins(16, self._CLOSE_TOP, 16, self._CLOSE_TOP)
        page_lay.addWidget(body)

    def set_changed(self, tab: int, changed: bool = True) -> None:
        """A tab's controls report here whether they now differ from what is saved."""
        (self._changed.add if changed else self._changed.discard)(tab)
        self._show_changed()

    def _show_changed(self) -> None:
        for index, button in enumerate(self.tabs.buttons()):
            button.set_changed(index in self._changed)
        self.btn_save.setEnabled(bool(self._changed))

    def _save(self) -> None:
        self.saved.emit()
        self._changed.clear()
        self._show_changed()

    def _discard(self) -> None:
        self.prompt.hide()
        self.discarded.emit()
        self._changed.clear()
        self._show_changed()
        self.close_page()

    @property
    def is_open(self) -> bool:
        """Whether the page is up, also while the app itself is minimized."""
        return not self.isHidden()

    def open_page(self) -> None:
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def request_close(self) -> None:
        """The X or Esc: asks first when something is unsaved; Esc on an open box only closes that box."""
        if not self.prompt.isHidden():
            self.prompt.hide()
        elif not self.add_resolution.isHidden():
            self.add_resolution.hide()
        elif self._changed:
            self.prompt.show()
        else:
            self.close_page()

    def close_page(self) -> None:
        self.hide()
        self.closed.emit()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.prompt.setGeometry(self.rect())
        self.add_resolution.setGeometry(self.rect())
        self.btn_close.move(max(0, self.width() - self.btn_close.width() - self._CLOSE_RIGHT), self._CLOSE_TOP)
