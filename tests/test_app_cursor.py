"""Inside the app the pointer is always the blue arrow or hand; only the resize arrows are Windows' own."""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import unittest

_ON_HIDDEN_DESKTOP = __name__ == "__main__" and "--hidden-desktop" in sys.argv
if _ON_HIDDEN_DESKTOP:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
else:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QWidget

from bs5.core.paths import get_bundle_root
from bs5.ui.app_cursor import (
    CURSOR_FILE,
    CURSOR_HEIGHT,
    HAND_CURSOR_FILE,
    HAND_CURSOR_HEIGHT,
    app_cursor,
    app_hand_cursor,
    install_app_cursor,
)

_APP = None if _ON_HIDDEN_DESKTOP else QApplication.instance() or QApplication([])


class AppCursorTest(unittest.TestCase):
    def setUp(self) -> None:
        self._filter = install_app_cursor(_APP)
        self._windows: list[QWidget] = []

    def tearDown(self) -> None:
        _APP.removeEventFilter(self._filter)
        for w in self._windows:
            w.close()
            w.deleteLater()
        self._filter.deleteLater()
        # Gone now, not later: a text box left behind keeps the focus and stops the typing tests.
        _APP.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def _window(self, cls=QWidget) -> QWidget:
        w = cls()
        self._windows.append(w)
        return w

    def test_cursor_asset_is_bundled_and_tip_is_hot_spot(self) -> None:
        self.assertTrue((get_bundle_root() / "assets" / CURSOR_FILE).is_file())
        cur = app_cursor()
        self.assertEqual(cur.shape(), Qt.CursorShape.BitmapCursor)
        pm = cur.pixmap()
        self.assertAlmostEqual(pm.height() / pm.devicePixelRatio(), CURSOR_HEIGHT, delta=1)
        hot = cur.hotSpot()
        self.assertLessEqual(hot.x(), 3)
        self.assertLessEqual(hot.y(), 3)

    def test_hand_cursor_asset_is_bundled_and_fingertip_is_hot_spot(self) -> None:
        self.assertTrue((get_bundle_root() / "assets" / HAND_CURSOR_FILE).is_file())
        cur = app_hand_cursor()
        self.assertEqual(cur.shape(), Qt.CursorShape.BitmapCursor)
        pm = cur.pixmap()
        self.assertAlmostEqual(pm.height() / pm.devicePixelRatio(), HAND_CURSOR_HEIGHT, delta=1)
        hot = cur.hotSpot()
        self.assertGreaterEqual(hot.x(), 4)
        self.assertLessEqual(hot.x(), 14)
        self.assertLessEqual(hot.y(), 3)
        self.assertNotEqual(cur.pixmap().cacheKey(), app_cursor().pixmap().cacheKey())

    def test_shown_windows_get_app_pointer(self) -> None:
        arrow_key = app_cursor().pixmap().cacheKey()
        for cls in (QWidget, QDialog):
            win = self._window(cls)
            win.show()
            self.assertEqual(win.cursor().shape(), Qt.CursorShape.BitmapCursor, cls.__name__)
            self.assertEqual(win.cursor().pixmap().cacheKey(), arrow_key, cls.__name__)

    def test_only_resize_cursors_stay_as_windows_draws_them(self) -> None:
        win = self._window()
        child = QWidget(win)
        child.setCursor(Qt.CursorShape.SizeFDiagCursor)
        win.show()
        self.assertEqual(child.cursor().shape(), Qt.CursorShape.SizeFDiagCursor)
        arrow, hand = app_cursor().pixmap().cacheKey(), app_hand_cursor().pixmap().cacheKey()
        for shape, key in (
            (Qt.CursorShape.ArrowCursor, arrow),
            (Qt.CursorShape.IBeamCursor, arrow),
            (Qt.CursorShape.OpenHandCursor, hand),
            (Qt.CursorShape.ClosedHandCursor, hand),
        ):
            child.setCursor(shape)
            self.assertEqual(child.cursor().pixmap().cacheKey(), key, shape.name)

    def test_text_boxes_get_the_app_arrow(self) -> None:
        win = self._window()
        box = QLineEdit(win)
        win.show()
        self.assertEqual(box.cursor().pixmap().cacheKey(), app_cursor().pixmap().cacheKey())

    def test_pointing_hand_cursor_is_unified_to_app_hand_cursor(self) -> None:
        win = self._window()
        btn = QWidget(win)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        win.show()
        self.assertEqual(win.cursor().pixmap().cacheKey(), app_cursor().pixmap().cacheKey())
        self.assertEqual(btn.cursor().shape(), Qt.CursorShape.BitmapCursor)
        self.assertEqual(btn.cursor().pixmap().cacheKey(), app_hand_cursor().pixmap().cacheKey())

    def test_child_widget_inherits_app_pointer(self) -> None:
        win = self._window()
        child = QWidget(win)
        win.show()
        self.assertEqual(child.cursor().shape(), Qt.CursorShape.BitmapCursor)
        self.assertEqual(child.cursor().pixmap().cacheKey(), app_cursor().pixmap().cacheKey())

    @unittest.skipUnless(os.name == "nt", "Windows pointers")
    def test_the_windows_arrow_never_stays_in_the_real_window(self) -> None:
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        env.pop("QT_QPA_PLATFORM", None)
        run = subprocess.run(
            [sys.executable, "-B", __file__, "--hidden-desktop"],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
        )  # fmt: skip
        self.assertEqual((run.returncode, run.stdout), (0, "checked\n"), run.stderr)


def _check_on_hidden_desktop() -> None:
    """Drive the real window where nobody sees it and ask Windows itself which pointer it holds.

    Offscreen Qt has no Windows pointer, and on the user's desktop this would grab the mouse.
    """
    import ctypes
    import ctypes.wintypes as wt
    import tempfile
    from unittest.mock import MagicMock, patch

    from PySide6.QtCore import QAbstractNativeEventFilter

    from bs5.core.cfg_schema import ConfigRepository
    from bs5.core.manager import ImapManager
    from bs5.core.raw_input import WM_SETCURSOR, is_app_pointer_lost, user32
    from bs5.core.touch_geometry import TouchGeometry
    from bs5.ui.main_window import BlueStacksMainWindow
    from bs5.ui.native_preview import NativePreviewWidget

    u32 = ctypes.WinDLL("user32", use_last_error=True)
    u32.CreateDesktopW.restype = wt.HANDLE
    u32.SetThreadDesktop.argtypes = [wt.HANDLE]
    u32.SendMessageW.argtypes = u32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    desktop = u32.CreateDesktopW(f"pcm_bs5_test_{os.getpid()}", None, None, 0, 0x10000000, None)  # GENERIC_ALL
    if not desktop or not u32.SetThreadDesktop(desktop):
        raise ctypes.WinError(ctypes.get_last_error())

    class NoMouseLeave(QAbstractNativeEventFilter):
        """No real mouse is here, so Windows says "it left" after every move, and Qt would set the pointer anew."""

        def nativeEventFilter(self, kind, message):
            return ctypes.cast(int(message), ctypes.POINTER(wt.MSG)).contents.message == 0x02A3, 0

    app = QApplication([])
    install_app_cursor(app)
    no_leave = NoMouseLeave()
    app.installNativeEventFilter(no_leave)

    def hover(widget: QWidget) -> None:
        native = widget if widget.internalWinId() else widget.nativeParentWidget()
        hwnd, dpr = int(native.internalWinId()), native.devicePixelRatioF()
        spot = widget.mapTo(native, widget.rect().center()) if widget is not native else widget.rect().center()
        u32.SendMessageW(hwnd, WM_SETCURSOR, hwnd, (0x0200 << 16) | 1)
        u32.PostMessageW(hwnd, 0x0200, 0, (int(spot.y() * dpr) << 16) | int(spot.x() * dpr))
        for _ in range(3):
            app.processEvents()

    preset = pathlib.Path(__file__).resolve().parents[1] / "presets" / "ffoke.cfg"
    phone, touch = MagicMock(), MagicMock(is_ready=False)
    phone.list_devices.return_value = []
    with tempfile.TemporaryDirectory() as folder, patch("bs5.core.pcm_engine.release_cursor_clip"):
        manager = ImapManager(ConfigRepository(pathlib.Path(folder) / "ff.cfg", preset))
        win = BlueStacksMainWindow(manager, phone_client=phone, touch_adapter=touch)
        win.show()
        picture = win._preview_widget = NativePreviewWidget()
        win.viewport.hide_idle()
        win.viewport.set_viewport_content(picture)
        picture.hwnd()  # its own native window, as when scrcpy goes inside
        picture.set_touch_geometry(TouchGeometry(2640, 1080, 0, 480))
        picture.show()
        hover(picture)

        for what, let_go in (
            ("keys let go", win._pcm_engine.clear_all_inputs),
            ("phone turned", win.manager.release_all_active),
            ("window active again", lambda: win._pcm_engine.set_pcm_cursor_hidden(False)),
        ):
            let_go()
            assert not is_app_pointer_lost(), f"{what}: Windows' arrow at once"
            hover(picture)
            assert not is_app_pointer_lost(), f"{what}: Windows' arrow after a mouse move"

        picture.set_hide_pointer(True)
        hover(picture)
        assert not user32.GetCursor(), "the pointer must stay hidden during mouse look"
        picture.set_hide_pointer(False)
        assert not is_app_pointer_lost(), "no app pointer after mouse look"

        arrow = user32.LoadCursorW(None, ctypes.c_void_p(32512))
        for widget in (picture, win.sidebar, win.btn_refresh_device):
            hover(widget)
            user32.SetCursor(arrow)  # as another program could
            hover(widget)
            assert not is_app_pointer_lost(), f"{type(widget).__name__}: a foreign arrow stayed"
        win.close()
    print("checked", flush=True)
    os._exit(0)  # the hidden desktop goes with the process


if __name__ == "__main__":
    if _ON_HIDDEN_DESKTOP:
        _check_on_hidden_desktop()
    unittest.main()
