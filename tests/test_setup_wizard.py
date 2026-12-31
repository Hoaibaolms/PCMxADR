import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStyleFactory

from installer import setup_wizard

BAR_COLOR = QColor("#E0243A")


class SetupWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        worker = patch.object(setup_wizard, "InstallWorker")
        self.worker_cls = worker.start()
        self.addCleanup(worker.stop)
        self.win = setup_wizard.SetupWindow()
        self.addCleanup(self._destroy, self.win)
        self.win.show()
        self.win.activateWindow()
        QTest.qWaitForWindowActive(self.win)

    @staticmethod
    def _destroy(win: setup_wizard.SetupWindow) -> None:
        """Free the window now: if Python collects it during a later setStyle(), Qt crashes."""
        win.close()
        shiboken6.delete(win)

    def test_install_clears_highlight_and_locks_folder(self) -> None:
        self.win.ed_dir.setFocus()
        self.win.ed_dir.selectAll()
        self.assertTrue(self.win.ed_dir.hasSelectedText())
        folder = self.win.ed_dir.text()

        QTest.mouseClick(self.win.btn_install, Qt.MouseButton.LeftButton)
        self.app.processEvents()

        self.worker_cls.return_value.start.assert_called_once()
        self.assertFalse(self.win.ed_dir.hasSelectedText())
        QTest.mouseDClick(self.win.ed_dir, Qt.MouseButton.LeftButton)
        QTest.keyClicks(self.win.ed_dir, "x")
        self.assertFalse(self.win.ed_dir.hasSelectedText())
        self.assertEqual(self.win.ed_dir.text(), folder)
        self.assertFalse(self.win.btn_browse.isEnabled())

    def test_failed_install_unlocks_folder(self) -> None:
        self.win._start_install()
        with patch.object(setup_wizard.QMessageBox, "critical"):
            self.win._on_failed("boom")
        for widget in (self.win.ed_dir, self.win.btn_browse, self.win.btn_install):
            self.assertTrue(widget.isEnabled())

    def test_progress_color_ignores_system_style_and_accent(self) -> None:
        old_style, old_palette = self.app.style().objectName(), self.app.palette()
        self.addCleanup(self.app.setPalette, old_palette)
        self.addCleanup(self.app.setStyle, old_style)
        for style in QStyleFactory.keys():
            for accent in ("#00FF00", "#1A90FF"):
                with self.subTest(style=style, accent=accent):
                    self.app.setStyle(style)
                    palette = QPalette(old_palette)
                    palette.setColor(QPalette.ColorRole.Highlight, QColor(accent))
                    palette.setColor(QPalette.ColorRole.Accent, QColor(accent))
                    self.app.setPalette(palette)
                    self.win.pbar.setValue(60)
                    image = self.win.pbar.grab().toImage()
                    pixel = image.pixelColor(image.width() // 5, image.height() // 2)
                    self.assertEqual(pixel.name(), BAR_COLOR.name())


class UpgradeAndHelperTests(unittest.TestCase):
    def _folder(self) -> pathlib.Path:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return pathlib.Path(folder.name)

    def test_iphone_files_go_only_from_a_folder_that_held_the_iphone_app(self) -> None:
        root = self._folder()
        for name in ("tools/a.exe", "drivers/b.msi", "Wireless/c.dll", "libusb0.dll", "UserData/keep.json", "own.txt"):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(b"x")
        setup_wizard.remove_iphone_leftovers(root)
        self.assertTrue((root / "tools" / "a.exe").exists(), "somebody else's folder is left alone")

        (root / setup_wizard.IPHONE_MARKER).write_bytes(b"x")
        setup_wizard.remove_iphone_leftovers(root)
        self.assertEqual(sorted(p.name for p in root.iterdir()), ["UserData", "own.txt"])
        self.assertTrue((root / "UserData" / "keep.json").exists())

    def test_only_helpers_inside_the_install_folder_are_stopped(self) -> None:
        # A copied system program under the helper's name, once in our folder and once elsewhere.
        ours, other = self._folder() / "it's ours", self._folder()
        running = []
        for folder in (ours, other):
            folder.mkdir(exist_ok=True)
            shutil.copy2(r"C:\Windows\System32\PING.EXE", folder / "adb.exe")
            proc = subprocess.Popen(
                [str(folder / "adb.exe"), "-n", "60", "127.0.0.1"],
                stdout=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self.addCleanup(proc.wait)
            self.addCleanup(proc.kill)
            running.append(proc)
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", setup_wizard.stop_helpers_command(ours)],
            check=False,  # Get-Process counts every helper that is not running as an error
            timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        running[0].wait(timeout=5)
        self.assertIsNone(running[1].poll(), "the user's own adb must keep running")

    def test_uninstall_stops_helpers_before_removing_files(self) -> None:
        folder = pathlib.Path(r"C:\App")
        cmd = setup_wizard.build_uninstall_script(folder, pathlib.Path(r"C:\D\a.lnk"), pathlib.Path(r"C:\S\a.lnk"))
        self.assertIn(setup_wizard.stop_helpers_command(folder), cmd)
        self.assertNotIn("/IM adb.exe", cmd)


if __name__ == "__main__":
    unittest.main()
