"""Writing on the phone with the PC keyboard, while no keymap is in play."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from bs5.core.scrcpy_touch import META_CTRL, META_SHIFT, ScrcpyTouchAdapter

# android.view.KeyEvent codes
_KEYCODE_A = 29
_EDIT_KEYS = {
    Qt.Key.Key_Up: 19,
    Qt.Key.Key_Down: 20,
    Qt.Key.Key_Left: 21,
    Qt.Key.Key_Right: 22,
    Qt.Key.Key_Tab: 61,
    Qt.Key.Key_Backtab: 61,  # what Qt calls Shift+Tab
    Qt.Key.Key_Return: 66,
    Qt.Key.Key_Enter: 66,
    Qt.Key.Key_Backspace: 67,
    Qt.Key.Key_PageUp: 92,
    Qt.Key.Key_PageDown: 93,
    Qt.Key.Key_Escape: 111,
    Qt.Key.Key_Delete: 112,
    Qt.Key.Key_Home: 122,
    Qt.Key.Key_End: 123,
}


class PhoneTyping(QObject):
    """Turns key presses into text and editing keys on the phone. What is typed is never logged."""

    # UniKey rewrites "thuong" as Backspaces and then "ương", one letter at a time but all at once.
    _GATHER_MS = 20

    def __init__(self, link: ScrcpyTouchAdapter, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._link = link
        self._waiting = ""
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(self._GATHER_MS)
        self._timer.timeout.connect(self.flush)

    def handle_key(self, event: QKeyEvent) -> bool:
        key, mods = event.key(), event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        if ctrl and not alt and key == Qt.Key.Key_V:
            if not event.isAutoRepeat():
                self._paste_from_pc()
            return True
        if ctrl and not alt and key == Qt.Key.Key_A:
            self._press(_KEYCODE_A, META_CTRL)
            return True
        if key in _EDIT_KEYS and not alt:
            shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
            self._press(_EDIT_KEYS[key], META_CTRL * ctrl | META_SHIFT * shift)
            return True
        text = event.text()
        if text and text.isprintable() and ctrl == alt:  # both together are AltGr
            self.type_text(text)
            return True
        return False

    def type_text(self, text: str) -> None:
        if text.isascii() and not self._waiting:
            self._link.send_text(text)
            return
        # Accented letters are pasted: gathered, so that one paste cannot overtake the one before it.
        self._waiting += text
        self._timer.start()

    def flush(self) -> None:
        self._timer.stop()
        text, self._waiting = self._waiting, ""
        if text:
            self._link.send_text(text)

    def _press(self, keycode: int, meta: int) -> None:
        self.flush()
        self._link.send_key(keycode, meta)

    def _paste_from_pc(self) -> None:
        self.flush()
        text = QApplication.clipboard().text()
        if text:
            self._link.send_text(text, paste=True)
