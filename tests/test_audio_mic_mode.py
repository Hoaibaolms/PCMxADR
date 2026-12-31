from __future__ import annotations

import json
import os
import pathlib
import tempfile
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication

from bs5.core.cfg_schema import ConfigRepository
from bs5.core.manager import ImapManager
from bs5.core.scrcpy_view import ViewEvent
from bs5.ui.main_window import BlueStacksMainWindow
from bs5.ui.theme import SidebarAudioSwitch, SidebarVolumeSlider, load_tinted_svg_pixmap


def _new_manager(root: pathlib.Path) -> ImapManager:
    cfg = {
        "DefaultSchemeName": "Test",
        "Schemes": [{"Name": "Test", "BuiltIn": True, "GuidanceCategory": "Test", "Controls": []}],
        "Mouse": {},
    }
    cfg_path = root / "config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    repo = ConfigRepository(cfg_path, cfg_path)
    return ImapManager(repo)


class ManualAudioSwitchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_audio_to_pc_preference_persists_and_migrates_legacy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            mgr = _new_manager(root)
            self.assertTrue(mgr.audio_to_pc)

            mgr.set_audio_to_pc(False)
            self.assertFalse(mgr.audio_to_pc)
            mgr2 = _new_manager(root)
            self.assertFalse(mgr2.audio_to_pc)

            # Legacy auto/phone migration: phone -> False, auto/pc -> True.
            state_path = mgr.preferences_path
            state_path.write_text(json.dumps({"audio_mode": "phone"}), encoding="utf-8")
            self.assertFalse(_new_manager(root).audio_to_pc)

            state_path.write_text(json.dumps({"audio_mode": "auto"}), encoding="utf-8")
            self.assertTrue(_new_manager(root).audio_to_pc)

    def test_audio_volume_preference_clamps_persists_and_supports_deferred_save(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            mgr = _new_manager(root)
            self.assertEqual(mgr.audio_volume, 100)

            mgr.set_audio_volume(-10)
            self.assertEqual(mgr.audio_volume, 0)
            mgr.set_audio_volume(150)
            self.assertEqual(mgr.audio_volume, 100)

            # Deferred save updates in-memory value immediately without writing to disk.
            mgr.set_audio_volume(35, save=False)
            self.assertEqual(mgr.audio_volume, 35)
            self.assertEqual(_new_manager(root).audio_volume, 100)

            # Commit saves the dirty value even when passing the same number.
            mgr.set_audio_volume(35, save=True)
            self.assertEqual(_new_manager(root).audio_volume, 35)

    def test_sidebar_switch_drag(self) -> None:
        self.assertFalse(load_tinted_svg_pixmap("PcDesktop", 17, 17, "#64D2FF").isNull())
        self.assertFalse(load_tinted_svg_pixmap("MobilePhone", 17, 17, "#FFB54D").isNull())
        sw = SidebarAudioSwitch(True)
        self.assertEqual(sw.toolTip(), "")
        self.assertEqual((sw.width(), sw.height()), (32, 82))

        # Drag down turns OFF; drag up turns ON.
        p0 = QPointF(20.0, 20.0)
        p_down = QPointF(20.0, 36.0)
        p_up = QPointF(20.0, 8.0)
        sw.mousePressEvent(QMouseEvent(QMouseEvent.Type.MouseButtonPress, p0, p0, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        sw.mouseMoveEvent(QMouseEvent(QMouseEvent.Type.MouseMove, p_down, p_down, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        sw.mouseReleaseEvent(QMouseEvent(QMouseEvent.Type.MouseButtonRelease, p_down, p_down, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        self.assertFalse(sw.isChecked())
        self.assertEqual(sw.toolTip(), "")

        sw.mousePressEvent(QMouseEvent(QMouseEvent.Type.MouseButtonPress, p0, p0, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        sw.mouseMoveEvent(QMouseEvent(QMouseEvent.Type.MouseMove, p_up, p_up, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        sw.mouseReleaseEvent(QMouseEvent(QMouseEvent.Type.MouseButtonRelease, p_up, p_up, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        self.assertTrue(sw.isChecked())
        self.assertEqual(sw.toolTip(), "")

    def test_sidebar_volume_slider_interaction_and_no_tooltip(self) -> None:
        self.assertFalse(load_tinted_svg_pixmap("Volume", 16, 16, "#64D2FF").isNull())
        self.assertFalse(load_tinted_svg_pixmap("VolumeMute", 16, 16, "#6D7190").isNull())
        sld = SidebarVolumeSlider(100)
        self.assertEqual((sld.minimum(), sld.maximum(), sld.value()), (0, 100, 100))
        self.assertEqual((sld.width(), sld.height()), (32, 128))
        self.assertEqual(sld.toolTip(), "")
        self.assertEqual(sld.focusPolicy(), Qt.FocusPolicy.NoFocus)

        changed = []
        committed = []
        sld.valueChanged.connect(changed.append)
        sld.valueCommitted.connect(committed.append)

        # Render at 0/50/100 to verify paintEvent succeeds, and verify the speaker icon sits below the track.
        _icon_sz, icon_y, _track_top, track_bottom, _track_w, _thumb_d = sld._slider_geometry()
        self.assertGreater(icon_y, track_bottom)
        for v in (100, 50, 0):
            sld.setValue(v)
            self.assertFalse(sld.grab().isNull())

        sld.setValue(100)
        changed.clear()
        committed.clear()

        # Drag from top (10) -> bottom (96) -> mid (53) -> top (10).
        p_top = QPointF(20.0, 10.0)
        p_bot = QPointF(20.0, 96.0)
        p_mid = QPointF(20.0, 53.0)
        sld.mousePressEvent(QMouseEvent(QMouseEvent.Type.MouseButtonPress, p_top, p_top, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        sld.mouseMoveEvent(QMouseEvent(QMouseEvent.Type.MouseMove, p_bot, p_bot, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        self.assertEqual(sld.value(), 0)
        sld.mouseMoveEvent(QMouseEvent(QMouseEvent.Type.MouseMove, p_mid, p_mid, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        self.assertEqual(sld.value(), 50)
        sld.mouseMoveEvent(QMouseEvent(QMouseEvent.Type.MouseMove, p_top, p_top, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        self.assertEqual(sld.value(), 100)
        sld.mouseReleaseEvent(QMouseEvent(QMouseEvent.Type.MouseButtonRelease, p_top, p_top, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        self.assertEqual(committed[-1], 100)
        self.assertEqual(sld.toolTip(), "")

        # Set to 60 then click bottom speaker icon to mute (0) and click again to restore (60).
        sld.setValue(60)
        committed.clear()
        p_icon = QPointF(20.0, 114.0)
        sld.mousePressEvent(QMouseEvent(QMouseEvent.Type.MouseButtonPress, p_icon, p_icon, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        self.assertEqual(sld.value(), 0)
        self.assertEqual(committed, [0])
        sld.mousePressEvent(QMouseEvent(QMouseEvent.Type.MouseButtonPress, p_icon, p_icon, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        self.assertEqual(sld.value(), 60)
        self.assertEqual(committed, [0, 60])

        # Wheel step +5 / -5.
        ev_up = QWheelEvent(p_mid, p_mid, QPoint(0, 0), QPoint(0, 120), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        sld.wheelEvent(ev_up)
        self.assertEqual(sld.value(), 65)
        self.assertEqual(committed[-1], 65)
        ev_dn = QWheelEvent(p_mid, p_mid, QPoint(0, 0), QPoint(0, -120), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        sld.wheelEvent(ev_dn)
        self.assertEqual(sld.value(), 60)
        self.assertEqual(committed[-1], 60)

    def test_audio_controls_look_the_same_under_the_mouse(self) -> None:
        for control in (SidebarAudioSwitch(True), SidebarAudioSwitch(False), SidebarVolumeSlider(60)):
            with self.subTest(control=control):
                plain = control.grab().toImage()
                control.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
                control._dragging = True
                self.assertEqual(control.grab().toImage(), plain)

    def test_sidebar_switch_and_slider_change_the_sound_live(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            mgr = _new_manager(root)
            touch = MagicMock(is_ready=True)

            with (
                patch("bs5.ui.main_window.QTimer.singleShot"),
                patch("bs5.ui.main_window.acquire_high_res_timer"),
                patch("bs5.ui.main_window.release_high_res_timer"),
                patch("bs5.ui.main_window.set_stream_execution_state"),
            ):
                win = BlueStacksMainWindow(mgr, phone_client=MagicMock(), touch_adapter=touch)
                win._skip_close_confirm = True
                try:
                    self.assertFalse(hasattr(win.popup, "cmb_audio_mode"))
                    self.assertFalse(hasattr(win, "btn_audio_mode"))
                    idx_controls = win._sidebar_layout.indexOf(win.btn_controls)
                    self.assertEqual(win._sidebar_layout.indexOf(win.audio_box), idx_controls + 2)
                    box = win.audio_box.layout()
                    self.assertEqual((box.indexOf(win.sw_audio_to_pc), box.indexOf(win.sld_audio_volume)), (0, 1))
                    # The frame stays inside the sidebar and still holds both controls.
                    self.assertLess(win.audio_box.width(), win.sidebar.width())
                    self.assertLess(win.sw_audio_to_pc.width(), win.audio_box.width())
                    self.assertLess(win.sld_audio_volume.width(), win.audio_box.width())
                    self.assertTrue(win.sw_audio_to_pc.isChecked())
                    self.assertFalse(win.sld_audio_volume.isHidden())

                    win._spawn_worker = lambda fn: fn()
                    view = win._phone.open_view.return_value
                    win.cmb_device.addItem("Pixel 8", "SER1")
                    win.start_stream()
                    win._on_view_event(win._session_handle, ViewEvent("shown"))
                    self.assertEqual(view.set_audio.call_args.args, (True, 1.0))

                    win.sld_audio_volume.setValue(42)
                    win.sld_audio_volume.valueCommitted.emit(42)
                    self.assertEqual(mgr.audio_volume, 42)
                    self.assertEqual(view.set_volume.call_args.args, (0.42,))

                    # Down: sound stays on the phone and the slider goes away. Up: it comes back at 42.
                    win.sw_audio_to_pc.click()
                    self.assertFalse(mgr.audio_to_pc)
                    self.assertTrue(win.sld_audio_volume.isHidden())
                    self.assertEqual(view.set_audio.call_args.args, (False, 0.42))
                    win.sw_audio_to_pc.click()
                    self.assertTrue(mgr.audio_to_pc)
                    self.assertFalse(win.sld_audio_volume.isHidden())
                    self.assertEqual(view.set_audio.call_args.args, (True, 0.42))

                    # None of that may touch the picture or the touch link.
                    win._phone.open_view.assert_called_once()
                    view.stop.assert_not_called()
                    touch.start.assert_called_once()
                    touch.stop.assert_not_called()
                finally:
                    win.close()

    def test_volume_slider_starts_hidden_when_audio_to_pc_saved_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            mgr = _new_manager(root)
            mgr.set_audio_to_pc(False)
            mgr.set_audio_volume(65)
            mgr2 = _new_manager(root)
            touch = MagicMock(is_ready=True)

            with (
                patch("bs5.ui.main_window.QTimer.singleShot"),
                patch("bs5.ui.main_window.acquire_high_res_timer"),
                patch("bs5.ui.main_window.release_high_res_timer"),
                patch("bs5.ui.main_window.set_stream_execution_state"),
            ):
                win = BlueStacksMainWindow(mgr2, phone_client=MagicMock(), touch_adapter=touch)
                win._skip_close_confirm = True
                try:
                    self.assertFalse(win.sw_audio_to_pc.isChecked())
                    self.assertTrue(win.sld_audio_volume.isHidden())
                    self.assertEqual(win.sld_audio_volume.value(), 65)
                finally:
                    win.close()


if __name__ == "__main__":
    unittest.main()
