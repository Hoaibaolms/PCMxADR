"""The green sidebar switch, and what holds the phone sideways and puts it back."""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, call, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from bs5.core.cfg_schema import ConfigRepository
from bs5.core.manager import ImapManager
from bs5.core.phone_rotation import LANDSCAPE_SCRIPT
from bs5.ui.main_window import BlueStacksMainWindow
from bs5.ui.theme import SidebarLandscapeSwitch

_SH = shutil.which("sh")

# A phone whose settings are files; "log" keeps every value that was in force for the rotation of all apps.
_PHONE = r"""
settings() {
  case $1 in get) cat $3 2>/dev/null || echo null;; put) echo $4 > $3;; delete) rm -f $3;; esac
}
cmd() {
  case " $KNOWN " in *" $2 "*) ;; *) echo "Unknown command: $2"; return 255;; esac
  [ $3 ] || { cat fixed; return; }
  case " $MODES " in *" $3 "*) echo $3 > fixed; echo $3 >> log;; *) return 255;; esac
}
"""
_NEW = "KNOWN=fixed-to-user-rotation; MODES='enabled disabled default enabled_if_no_auto_rotation'\n"
_OLD = "KNOWN=set-fix-to-user-rotation; MODES='enabled disabled'\n"
_KEPT = "pcm-bs5-rotation"


@unittest.skipUnless(_SH, "needs a POSIX shell")
class PhoneRotationScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.phone = pathlib.Path(folder.name)

    def _set(self, auto: str | None, turn: str | None, fixed: str) -> None:
        for name, value in (("accelerometer_rotation", auto), ("user_rotation", turn), ("fixed", fixed)):
            (self.phone / name).unlink(missing_ok=True)
            if value is not None:
                (self.phone / name).write_text(value + "\n")

    def _state(self) -> tuple[str | None, ...]:
        paths = [self.phone / name for name in ("accelerometer_rotation", "user_rotation", "fixed")]
        return tuple(p.read_text().strip() if p.exists() else None for p in paths)

    def _run(self, typed: str, android: str = _NEW, after: str = "") -> str:
        """What the PC typed until the link ended; ``after`` runs once the last line has been obeyed."""
        script = LANDSCAPE_SCRIPT.replace("/data/local/tmp/", "")
        self.assertNotIn("/data/", script)
        if after:
            script = script.replace("esac; done; let_go;", f"esac; done; {after}; let_go;")
            self.assertIn(after, script)
        done = subprocess.run([_SH, "-c", _PHONE + android + script], input=typed.encode(), cwd=self.phone,
                              capture_output=True, timeout=30)
        return done.stdout.decode()

    def test_it_is_sideways_while_linked_and_as_before_afterwards(self) -> None:
        seen = "cat accelerometer_rotation user_rotation fixed > seen"
        for android, held in ((_NEW, "enabled_if_no_auto_rotation"), (_OLD, "enabled")):
            for before in (("0", "0", "disabled"), ("1", "3", "disabled"), ("1", None, "disabled")):
                with self.subTest(held=held, before=before):
                    self._set(*before)
                    self._run("on\n", android, after=seen)
                    self.assertEqual((self.phone / "seen").read_text().split(), ["0", "1", held])
                    self.assertEqual(self._state(), before, "the end of the link alone must put it back")
                    self.assertFalse((self.phone / _KEPT).exists())

    def test_off_puts_it_back_at_once_and_on_twice_keeps_the_true_values(self) -> None:
        self._set("1", "0", "default")
        self._run("on\non\noff\n", after="cat accelerometer_rotation user_rotation fixed > seen")
        self.assertEqual((self.phone / "seen").read_text().split(), ["1", "0", "default"])

    def test_nothing_on_the_phone_is_touched_while_the_switch_is_up(self) -> None:
        self._set("1", "0", "disabled")
        self.assertEqual(self._run("off\n"), "")
        self.assertFalse((self.phone / "log").exists())
        self.assertEqual(self._state(), ("1", "0", "disabled"))

    def test_a_phone_that_was_switched_off_sideways_is_put_right_by_the_next_mirror(self) -> None:
        self._set("0", "1", "enabled")
        (self.phone / _KEPT).write_text("disabled 1 0\n")
        self._run("")
        self.assertEqual(self._state(), ("1", "0", "disabled"))
        self.assertFalse((self.phone / _KEPT).exists())


def _drag(switch: SidebarLandscapeSwitch, to_y: float) -> None:
    left, none = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    start, end = QPointF(16, 40), QPointF(16, to_y)
    switch.mousePressEvent(QMouseEvent(QEvent.Type.MouseButtonPress, start, start, left, left, none))
    switch.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, end, end, left, left, none))
    switch.mouseReleaseEvent(QMouseEvent(QEvent.Type.MouseButtonRelease, end, end, left, left, none))


class LandscapeSwitchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name)

    def _manager(self) -> ImapManager:
        path = self.root / "config.json"
        return ImapManager(ConfigRepository(path, path))

    def _window(self, manager: ImapManager) -> BlueStacksMainWindow:
        for name in ("QTimer.singleShot", "acquire_high_res_timer", "release_high_res_timer", "set_stream_execution_state"):
            patcher = patch(f"bs5.ui.main_window.{name}")
            patcher.start()
            self.addCleanup(patcher.stop)
        win = BlueStacksMainWindow(manager, phone_client=MagicMock(), touch_adapter=MagicMock(is_ready=True))
        win._skip_close_confirm = True
        win._spawn_worker = lambda fn: fn()
        self.addCleanup(win.close)
        return win

    def test_down_is_on_and_there_is_no_text(self) -> None:
        switch = SidebarLandscapeSwitch(False)
        up = switch.grab().toImage()
        _drag(switch, 60)
        self.assertTrue(switch.isChecked())
        self.assertNotEqual(switch.grab().toImage(), up)
        _drag(switch, 60)
        self.assertTrue(switch.isChecked(), "already down")
        _drag(switch, 20)
        self.assertFalse(switch.isChecked())
        self.assertEqual(switch.grab().toImage(), up)
        self.assertEqual((switch.toolTip(), switch.text()), ("", ""))

    def test_it_is_off_at_first_and_remembered(self) -> None:
        manager = self._manager()
        self.assertFalse(manager.force_landscape)
        manager.set_force_landscape(True)
        self.assertTrue(self._manager().force_landscape)
        self.assertTrue(self._window(self._manager()).sw_landscape.isChecked())

    def test_it_acts_on_the_running_mirror_and_on_the_next_one(self) -> None:
        manager = self._manager()
        win = self._window(manager)
        view = win._phone.open_view.return_value
        win.sw_landscape.click()  # no phone yet
        view.set_landscape.assert_not_called()
        win.cmb_device.addItem("Pixel 8", "SER1")
        win.start_stream()
        win.sw_landscape.click()
        win.sw_landscape.click()
        self.assertEqual(view.set_landscape.mock_calls, [call(True), call(False), call(True)])
        win._phone.open_view.assert_called_once()  # the picture is never restarted for it
        view.stop.assert_not_called()
        win._toggle_stream()
        view.stop.assert_called_once()
        self.assertTrue(win.sw_landscape.isChecked())

    def test_the_green_box_sits_above_the_sound_and_all_fits_the_smallest_window(self) -> None:
        win = self._window(self._manager())
        places = [win._sidebar_layout.indexOf(w) for w in (win.btn_controls, win.landscape_box, win.audio_box)]
        self.assertEqual(places, [1, 2, 3])
        self.assertEqual(win.landscape_box.width(), win.audio_box.width())
        win.show()
        win.resize(win.minimumSize())
        self._app.processEvents()
        self.assertGreaterEqual(win.audio_box.height(), win.audio_box.layout().minimumSize().height())
        self.assertLessEqual(win.audio_box.geometry().bottom(), win.sidebar.height())


if __name__ == "__main__":
    unittest.main()
