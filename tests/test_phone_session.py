"""The main window's life with a phone: listing, mirroring, touch, sound and every way it can end."""

from __future__ import annotations

import json
import os
import pathlib
import tempfile
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import shiboken6
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt, QTimer
from PySide6.QtGui import QFontDatabase, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QStyle, QStyleOptionComboBox

from bs5.core.adb import AdbError, AndroidDevice
from bs5.core.cfg_schema import ConfigRepository
from bs5.core.display import DisplaySettings
from bs5.core.graphics import GraphicsSettings
from bs5.core.manager import ImapManager
from bs5.core.performance import PerformanceSettings
from bs5.core.phone_load import PhoneLoad
from bs5.core.scrcpy_touch import KEYCODE_BACK, KEYCODE_HOME, TouchStatus
from bs5.core.scrcpy_view import EXIT_DISCONNECTED, ViewEvent
from bs5.core.touch_bridge import NullTouchAdapter
from bs5.core.touch_geometry import TouchGeometry
from bs5.ui.controls_editor import SavePrompt
from bs5.ui.main_window import BlueStacksMainWindow
from bs5.ui.settings_page import SETTINGS_TABS
from bs5.ui.theme import UiColors

_APP = QApplication.instance() or QApplication([])
# Offscreen Qt has no fonts and measures text far too wide; the topbar's width needs the app's real one.
QFontDatabase.addApplicationFont(str(pathlib.Path(os.environ["WINDIR"]) / "Fonts" / "segoeui.ttf"))
_PHONE = AndroidDevice("SER1", "device", "Pixel 8")
_PRESET = pathlib.Path(__file__).resolve().parents[1] / "presets" / "ffoke.cfg"


def _destroy(win: BlueStacksMainWindow) -> None:
    """Close and free the window: leftovers make every later restyle in the same run slower."""
    win.close()
    _APP.processEvents()  # let what the window put off finish before it goes
    shiboken6.delete(win)


def _temporary_manager(test: unittest.TestCase) -> ImapManager:
    """Settings in a throwaway folder: these tests change them, and the default ones are the user's."""
    folder = tempfile.TemporaryDirectory()
    test.addCleanup(folder.cleanup)
    return ImapManager(ConfigRepository(pathlib.Path(folder.name) / "ff.cfg", _PRESET))


class PhoneSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.phone = MagicMock()
        self.phone.list_devices.return_value = [_PHONE]
        self.view = MagicMock()
        self.emit = None

        def open_view(serial, parent_hwnd, on_event, performance, display, graphics):
            self.emit = on_event
            return self.view

        self.phone.open_view.side_effect = open_view
        self.touch = MagicMock()
        self.touch.is_ready = False
        self.win = BlueStacksMainWindow(
            _temporary_manager(self), phone_client=self.phone, touch_adapter=self.touch
        )
        self.addCleanup(_destroy, self.win)
        # Run workers on the spot so each test sees the settled state.
        self.win._spawn_worker = lambda fn: (fn(), MagicMock())[1]
        self.win.manager.audio_volume = 40

    def _title(self) -> str:
        return self.win.viewport.lbl_empty_title.text()

    def _serials(self) -> list[str]:
        return [self.win.cmb_device.itemData(i) for i in range(self.win.cmb_device.count())]

    def _start(self, *, size=(2400, 1080), touch_ready=True) -> None:
        self.win.refresh_devices()
        self.win.start_stream()
        self.emit(ViewEvent("window", 0x1234))
        self.emit(ViewEvent("size", (*size, 440)))
        self.emit(ViewEvent("shown"))
        if touch_ready:
            self.touch.is_ready = True
            self.win._on_touch_status(TouchStatus("ready"))

    # ---- finding phones ----
    def test_only_usable_phones_are_offered(self) -> None:
        self.phone.list_devices.return_value = [AndroidDevice("LOCKED", "unauthorized", "Locked"), _PHONE]
        self.win.refresh_devices()
        self.assertEqual(self._serials(), ["SER1"])
        self.assertEqual(self._title(), "Sẵn sàng")
        self.assertTrue(self.win.btn_start_stream.isEnabled())

    def test_without_a_usable_phone_it_just_keeps_looking(self) -> None:
        for found in (
            [],
            [AndroidDevice("X", "unauthorized", "X")],
            [AndroidDevice("X", "offline", "X")],
            AdbError("adb hỏng"),
        ):
            self.phone.list_devices.side_effect = [found]
            self.win._scan_devices()
            self.assertEqual(self._title(), "Đang dò")
            self.assertFalse(self.win.btn_start_stream.isEnabled())
            self.assertTrue(self.win.btn_refresh_device.isEnabled())

    def test_the_refresh_button_is_an_icon_that_looks_again(self) -> None:
        button = self.win.btn_refresh_device
        self.assertEqual((button.text(), button.accessibleName()), ("", "Làm mới"))
        icon = lambda: button.icon().pixmap(button.iconSize()).toImage()
        still = icon()
        self.assertTrue(
            any(still.pixelColor(x, y).alpha() for x in range(still.width()) for y in range(still.height())),
            "the icon file is missing",
        )
        for _ in range(2):  # it turns on every click, not only the first one
            self.phone.list_devices.reset_mock()
            button.click()
            self.phone.list_devices.assert_called_once()
            turn = button._spin
            self.assertEqual(turn.state(), turn.State.Running)
            turn.setCurrentTime(turn.duration() * 2 // 5)
            self.assertNotEqual(icon(), still)
            turn.setCurrentTime(turn.duration())
            self.assertEqual(turn.state(), turn.State.Stopped)
            self.assertEqual(icon(), still)

    def test_plugging_in_and_out_is_noticed_without_pressing_anything(self) -> None:
        for found, title in (([], "Đang dò"), ([_PHONE], "Sẵn sàng"), ([], "Đang dò"), ([_PHONE], "Sẵn sàng")):
            self.phone.list_devices.return_value = found
            self.win._scan_timer.timeout.emit()
            self.assertEqual(self._title(), title)
            self.assertEqual(self.win.btn_start_stream.isEnabled(), bool(found))

    def test_scanning_keeps_the_chosen_phone(self) -> None:
        other = AndroidDevice("SER2", "device", "Galaxy")
        self.phone.list_devices.return_value = [_PHONE, other]
        self.win.refresh_devices()
        self.win.cmb_device.setCurrentIndex(1)
        rebuilt = MagicMock()
        self.win.cmb_device.model().rowsInserted.connect(rebuilt)
        self.win._scan_devices()
        rebuilt.assert_not_called()  # an open list must not be pulled away every scan
        self.win.start_stream()
        self.win.btn_start_stream.click()
        self.assertEqual(self.win.cmb_device.currentData(), "SER2")

    def test_a_scan_that_ends_after_the_mirror_began_changes_nothing(self) -> None:
        self.win.refresh_devices()
        late = []
        self.win._spawn_worker = late.append
        self.win._scan_devices()
        self.win._spawn_worker = lambda fn: (fn(), MagicMock())[1]
        self.win.start_stream()
        self.phone.list_devices.return_value = []
        late[0]()
        self.assertEqual(self._serials(), ["SER1"])
        self.assertEqual(self.win.btn_start_stream.text(), "Dừng")
        self.phone.list_devices.reset_mock()
        self.win._scan_devices()
        self.phone.list_devices.assert_not_called()

    # ---- mirroring ----
    def test_picture_touch_and_keymap_come_up_together(self) -> None:
        with patch("bs5.ui.native_preview.child_rect", return_value=(0, 0, 1, 1)), patch(
            "bs5.ui.native_preview.place_child"
        ) as place:
            self._start(touch_ready=False)
        serial, parent_hwnd, _cb, *settings = self.phone.open_view.call_args.args
        self.assertEqual(settings, list(self.win.manager.mirror_settings))
        self.assertEqual((serial, parent_hwnd), ("SER1", self.win._preview_widget.hwnd()))
        self.assertEqual(place.call_args.args[0], 0x1234)
        self.touch.start.assert_called_once_with("SER1", stay_awake=True)
        self.touch.set_screen_size.assert_called_once_with(2400, 1080)
        self.assertEqual(self.win._touch_geometry.turns, 0)
        self.assertEqual(self.win.btn_start_stream.text(), "Dừng")
        self.assertFalse(self.win._is_keymap_session_ready())

        self.touch.is_ready = True
        self.win._on_touch_status(TouchStatus("ready"))
        self.assertTrue(self.win._is_keymap_session_ready())
        self.assertEqual(self.win.lbl_bridge_status.text(), "")
        self.win._toggle_controls_popup()
        self.assertFalse(self.win.popup.isHidden())
        self.win.open_controls_editor()
        self.assertTrue(self.win._editor_open)

    def test_events_arriving_before_scrcpy_is_handed_over_are_not_lost(self) -> None:
        self.win.manager.performance = PerformanceSettings(show_fps=True)

        def eager(serial, parent_hwnd, on_event, performance, display, graphics):
            on_event(ViewEvent("size", (1080, 2400, 440)))
            on_event(ViewEvent("fps", 58.0))
            return self.view

        self.phone.open_view.side_effect = eager
        self.win.refresh_devices()
        self.win.start_stream()
        # touch.start() forgets the old screen size, so the replay has to come after it.
        names = [c[0] for c in self.touch.method_calls if c[0] in ("start", "set_screen_size")]
        self.assertEqual(names, ["start", "set_screen_size"])
        self.assertEqual(self.win.lbl_fps.text(), "FPS 58")

    def test_turning_the_phone_moves_the_picture_not_the_window(self) -> None:
        self.win.show()
        self.win.resize(1200, 700)
        self._start(size=(1080, 2400))
        self.assertEqual(self.win.size().toTuple(), (1200, 700), "no tall window for an upright phone")
        viewport = self.win.viewport
        x, y, w, h = viewport.content_bounds_local()
        self.assertEqual((y, h), (0, viewport.height()))
        self.assertAlmostEqual(w / h, 1080 / 2400, delta=0.01)
        self.assertAlmostEqual(x, (viewport.width() - w) / 2, delta=1, msg="upright picture in the middle")
        self.assertFalse(self.win._is_keymap_session_ready(), "keymap play is for landscape games")
        self.emit(ViewEvent("size", (2400, 1080, 440)))
        self.assertEqual(self.win.size().toTuple(), (1200, 700))
        self.assertEqual(self.touch.set_screen_size.call_args.args, (2400, 1080))
        self.assertTrue(self.win._is_keymap_session_ready())

    def test_start_goes_straight_to_the_phone_screen(self) -> None:
        self.win.refresh_devices()
        self.win.start_stream()
        self.assertTrue(self.win.viewport.empty_state.isHidden())
        self.assertEqual(self.win._preview_widget.findChildren(QLabel), [])

    def test_right_and_middle_click_are_back_and_home_outside_keymap_play(self) -> None:
        self._start(size=(1080, 2400))
        self.touch.send_key.return_value = True
        for button in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton):
            pos = QPointF(10, 10)
            self.win._preview_widget.mousePressEvent(
                QMouseEvent(QEvent.Type.MouseButtonPress, pos, pos, button, button, Qt.KeyboardModifier.NoModifier)
            )
        self.assertEqual([c.args[0] for c in self.touch.send_key.call_args_list], [KEYCODE_BACK, KEYCODE_HOME])
        self.touch.send_key.reset_mock()
        self.emit(ViewEvent("size", (2400, 1080, 440)))
        self.win.manager.set_game_controls_enabled(True)
        self.win._on_preview_mouse_button("MouseXButton1", True)
        self.assertFalse(self.win._on_preview_mouse_button("MouseMButton", True))
        self.touch.send_key.assert_not_called()

    # ---- sound ----
    def test_sound_follows_the_switch_and_slider_once_the_picture_is_up(self) -> None:
        self.win.refresh_devices()
        self.win.start_stream()
        self.win._on_audio_preference_changed()
        self.view.set_audio.assert_not_called()
        self.emit(ViewEvent("shown"))
        self.view.set_audio.assert_called_with(True, 0.4)
        self.win.manager.audio_volume = 75
        self.win._on_audio_preference_changed()
        self.view.set_volume.assert_called_with(0.75)
        self.win.manager.audio_to_pc = False
        self.win._on_audio_preference_changed()
        self.view.set_audio.assert_called_with(False, 0.75)
        self.assertTrue(self.win.sld_audio_volume.isHidden())
        self.emit(ViewEvent("no_audio", None, "x"))
        self.assertIn("Android 11", self.win.lbl_bridge_status.text())

    # ---- performance settings ----
    def _save(self, **changes) -> None:
        tab, graphics = self.win.settings_page.performance, self.win.settings_page.graphics
        self.win.btn_device_settings.click()
        for name, value in changes.items():
            {"max_fps": tab.max_fps.set_value, "vsync": tab.sw_vsync.setChecked,
             "show_fps": tab.sw_show_fps.setChecked, "stay_awake": graphics.sw_stay_awake.setChecked,
             "screen_off": graphics.sw_screen_off.setChecked, "codec": lambda i: tab.codec.button(i).setChecked(True),
             "video_buffer": lambda i: graphics.video_buffer.button(i).setChecked(True)}[name](value)
        self.win.settings_page.btn_save.click()

    def test_saving_another_picture_restarts_the_running_mirror_by_itself(self) -> None:
        self._start()
        self._save(max_fps=90, vsync=False)
        self.assertEqual(self.phone.open_view.call_count, 2)
        self.assertEqual(self.phone.open_view.call_args.args[3], PerformanceSettings(max_fps=90, vsync=False))
        self.view.stop.assert_called_once()
        self.assertEqual((self.win._session_handle, self.win.btn_start_stream.text()), (2, "Dừng"))
        self.assertTrue(self.win.settings_page.is_open)
        # Stopped by hand it stays stopped.
        self.win.btn_start_stream.click()
        self.assertEqual((self.win._session_handle, self.phone.open_view.call_count), (0, 2))

    def test_a_running_mirror_takes_the_chosen_buffer_at_once(self) -> None:
        self._start()
        for count, (index, ms) in enumerate(((2, 50), (0, 0)), 2):
            self._save(video_buffer=index)
            self.assertEqual(self.phone.open_view.call_count, count)
            self.assertEqual(self.phone.open_view.call_args.args[5], GraphicsSettings(video_buffer=ms))

    def test_the_pan_curve_reaches_the_camera_at_once_and_after_a_restart(self) -> None:
        self._start()
        engine, manager = self.win._pcm_engine, self.win.manager
        self.assertEqual(engine._pan_curve, "k7xd")
        manager.set_mirror_settings(PerformanceSettings(pan_curve="batkey"), manager.display, manager.graphics)
        self.assertEqual((engine._pan_curve, engine._free_fire), ("batkey", True))
        again, camera = ImapManager(manager.repo), MagicMock()
        again.set_pcm_engine(camera)
        camera.set_pan_curve.assert_called_once_with("batkey", True)
        for package, free_fire in (("com.garena.game.kgvn", False), ("com.garena.ffvn", True)):
            manager.open_game(package)
            self.assertEqual((engine._pan_curve, engine._free_fire), ("batkey", free_fire), package)
        self.phone.open_view.assert_called_once()  # the picture goes on

    def test_saving_what_does_not_change_the_picture_leaves_the_mirror_alone(self) -> None:
        self._start()
        self._save(show_fps=True, codec=1)  # H.264 is what "Tự động" already runs
        self.phone.open_view.assert_called_once()
        self.view.stop.assert_not_called()

    def test_the_phones_screen_goes_black_and_comes_back_without_a_restart(self) -> None:
        self._save(screen_off=True)
        self.touch.reset_mock()
        self._start()
        names = [c[0] for c in self.touch.method_calls if c[0] in ("start", "set_screen_off")]
        self.assertEqual(names, ["set_screen_off", "start"], "known before the link comes up")
        self.touch.set_screen_off.assert_called_once_with(True)
        self._save(screen_off=False)
        self.assertEqual(self.touch.set_screen_off.call_args.args, (False,))
        self.phone.open_view.assert_called_once()

    def test_letting_the_phone_lock_again_takes_a_new_link(self) -> None:
        self._start()
        self._save(stay_awake=False)
        self.assertEqual([c.kwargs for c in self.touch.start.call_args_list], [{"stay_awake": True}, {"stay_awake": False}])

    def test_saving_without_a_phone_starts_nothing_until_the_next_start(self) -> None:
        self.win.refresh_devices()
        self._save(max_fps=30)
        self.phone.open_view.assert_not_called()
        self.win.start_stream()
        self.assertEqual(self.phone.open_view.call_args.args[3].max_fps, 30)

    def test_a_running_mirror_takes_an_added_max_size_at_once(self) -> None:
        self.win.show()
        self._start()
        self.emit(ViewEvent("size", (2400, 1080, 440)))
        self.win.btn_device_settings.click()
        self.win.settings_page.display.add(1280)
        self.win.settings_page.btn_save.click()
        self.assertEqual(self.phone.open_view.call_count, 2)
        self.assertEqual(self.phone.open_view.call_args.args[4], DisplaySettings((1280,), 1280))
        self.emit(ViewEvent("size", (2400, 1080, 440)))
        self.assertEqual(self.win._touch_geometry, TouchGeometry(2400, 1080, 0, 440), "still the phone's own shape")
        self.assertEqual(self.touch.set_screen_size.call_args.args, (2400, 1080), "touches use the phone's own pixels")

    def test_a_running_mirror_takes_the_chosen_processor_at_once(self) -> None:
        self.win.show()
        self._start()
        for count, (index, processor) in enumerate(((1, "cpu"), (2, "gpu"), (0, "auto")), 2):
            self.win.btn_device_settings.click()
            self.win.settings_page.graphics.processor.button(index).click()
            self.win.settings_page.btn_save.click()
            self.assertEqual(self.phone.open_view.call_count, count)
            self.assertEqual(self.phone.open_view.call_args.args[5], GraphicsSettings(processor))

    def test_a_phone_gone_during_the_restart_is_not_started_later(self) -> None:
        self._start()
        self.phone.list_devices.return_value = []
        self._save(max_fps=30)
        self.phone.list_devices.return_value = [_PHONE]
        self.win._scan_devices()
        self.assertEqual(self._title(), "Sẵn sàng")
        self.phone.open_view.assert_called_once()

    def test_settings_saved_while_scrcpy_is_starting_are_not_lost(self) -> None:
        waiting = []
        self.win.refresh_devices()
        self.win._spawn_worker = waiting.append
        self.win.start_stream()
        self._save(max_fps=30)
        self.win._spawn_worker = lambda fn: (fn(), MagicMock())[1]
        waiting[0]()
        self.assertEqual([c.args[3].max_fps for c in self.phone.open_view.call_args_list], [60, 30])

    def test_fps_shows_only_when_asked_for(self) -> None:
        self.win.show()
        self._start()
        self.emit(ViewEvent("fps", 58.0))
        self.assertTrue(self.win.lbl_fps.text() == "" and self.win.fps_bar.isHidden())
        self._save(show_fps=True)
        self.emit(ViewEvent("fps", 58.0))
        self.assertTrue(self.win.lbl_fps.text() == "FPS 58" and not self.win.fps_bar.isHidden())
        self._save(show_fps=False)
        self.assertTrue(self.win.lbl_fps.text() == "" and self.win.fps_bar.isHidden())

    def test_the_topbar_tells_how_busy_and_below_that_how_hot_the_phone_is(self) -> None:
        self.win.show()
        self._start()
        shown, bar = self.win.phone_load, self.win.topbar
        self.assertTrue(shown.isHidden(), "nothing before the first numbers")
        self.emit(ViewEvent("load", PhoneLoad(48, 23, 64, 48)))
        _APP.processEvents()
        cpu, gpu = shown.cpu, shown.gpu
        texts = lambda: [label.text() for box in (cpu, gpu) for label in (box.lbl_busy, box.lbl_heat)]
        self.assertEqual(texts(), ["48%", "64°C", "23%", "48°C"])
        image, ratio = bar.grab().toImage(), bar.devicePixelRatio()
        frames = []
        for box in (cpu, gpu):
            busy, heat = box.lbl_busy, box.lbl_heat
            self.assertEqual(busy.x(), heat.x())
            self.assertLessEqual(busy.geometry().bottom(), heat.y())
            self.assertTrue(box.rect().contains(box.childrenRect()))
            place = QRect(box.mapTo(bar, QPoint(0, 0)), box.size())
            self.assertTrue(place.top() > 0 and place.bottom() < bar.height() - 1, "the whole frame is seen")
            at = lambda x, y: image.pixelColor(round(x * ratio), round(y * ratio)).name()
            frames += [at(place.left(), place.center().y()), at(place.left() + 3, place.center().y())]
        self.assertEqual(len({*frames, UiColors.PRIMARY_80.lower(), UiColors.AUDIO_BOX.lower()}), 6, "each its own colours")
        self.assertLess(cpu.geometry().right(), gpu.x())

        before = shown.geometry(), cpu.geometry(), gpu.geometry()
        self.emit(ViewEvent("load", PhoneLoad(100, 100, 100, 100)))
        _APP.processEvents()
        self.assertEqual((shown.geometry(), cpu.geometry(), gpu.geometry()), before, "nothing moves with the numbers")
        for label in (cpu.lbl_busy, cpu.lbl_heat, gpu.lbl_busy, gpu.lbl_heat):
            self.assertGreaterEqual(label.width(), label.sizeHint().width(), label.text())
        self.emit(ViewEvent("load", PhoneLoad(cpu=7, cpu_temp=41)))
        self.assertEqual(texts(), ["7%", "41°C", "", ""])
        self.assertTrue(gpu.isHidden(), "no empty box")

        spot = cpu.mapTo(self.win, cpu.rect().center())
        QTest.mouseDClick(self.win.windowHandle(), Qt.MouseButton.LeftButton, pos=spot)
        self.assertTrue(self.win.isMaximized(), "still the topbar")
        self.win.btn_start_stream.click()
        self.assertTrue(shown.isHidden())

    # ---- touch problems ----
    def test_touch_states_are_explained_and_stop_keymap_play(self) -> None:
        self._start()
        self.touch.is_ready = False
        for state, words in (
            ("reconnecting", "kết nối lại"),
            ("blocked", "Cài đặt bảo mật"),
            ("failed", "bấm Dừng và Bắt đầu lại"),
        ):
            self.win._on_touch_status(TouchStatus(state, "raw cause"))
            self.assertIn(words, self.win.lbl_bridge_status.text())
            self.assertFalse(self.win._is_keymap_session_ready())

    # ---- endings ----
    def _assert_idle(self) -> None:
        self.assertEqual(self.win._session_handle, 0)
        self.assertIsNone(self.win._view)
        self.assertIsNone(self.win._preview_widget)
        self.assertIsNone(self.win.viewport._hosted_widget)
        self.assertIsInstance(self.win.manager.pool._adapter, NullTouchAdapter)
        self.assertFalse(self.win._capture_poll_timer.isActive())
        self.assertFalse(self.win._stream_timer_acquired)
        self.assertEqual(self.win.btn_start_stream.text(), "Bắt đầu")
        self.view.stop.assert_called_once()
        self.touch.stop.assert_called_once()

    def test_stop_button_ends_everything_and_lists_phones_again(self) -> None:
        self._start()
        self.phone.list_devices.reset_mock()
        self.win.btn_start_stream.click()
        self._assert_idle()
        self.phone.list_devices.assert_called_once()
        self.assertEqual(self._title(), "Sẵn sàng")
        self.assertTrue(self.win.btn_start_stream.isEnabled())
        # A late event of the old mirror must not disturb the idle window or the next mirror.
        self.emit(ViewEvent("ended", 1, "late"))
        self.assertEqual(self._title(), "Sẵn sàng")
        self.win.start_stream()
        self.assertEqual(self.win._session_handle, 2)

    def test_unplugging_goes_back_to_looking(self) -> None:
        self._start(size=(1080, 2400))
        self.phone.list_devices.return_value = []
        self.emit(ViewEvent("ended", EXIT_DISCONNECTED, "Device disconnected"))
        self._assert_idle()
        self.assertEqual(self._title(), "Đang dò")
        self.assertFalse(self.win.viewport.empty_state.isHidden())
        self.assertEqual(self.win.cmb_device.count(), 0)
        self.assertTrue(self.win.btn_refresh_device.isEnabled())

    def test_unplugging_keeps_the_window_maximized(self) -> None:
        self.win.show()
        self.win.btn_max.click()
        self._start()
        self.emit(ViewEvent("ended", EXIT_DISCONNECTED, "Device disconnected"))
        self.assertTrue(self.win.isMaximized())

    def test_every_ending_shows_looking_until_the_phone_is_found_again(self) -> None:
        self._start()
        self.win._spawn_worker = lambda fn: MagicMock()  # the touch link is still closing
        self.emit(ViewEvent("ended", None, "no picture after 15 seconds"))
        self.assertEqual(self._title(), "Đang dò")
        self.assertFalse(self.win.btn_start_stream.isEnabled())
        self.win._spawn_worker = lambda fn: (fn(), MagicMock())[1]
        self.win._on_session_released()
        self.assertEqual(self._title(), "Sẵn sàng")
        self.assertTrue(self.win.btn_start_stream.isEnabled(), "the same phone can be tried again")

    def test_a_failed_start_returns_to_idle(self) -> None:
        self.phone.open_view.side_effect = AdbError("Thiếu bộ scrcpy")
        self.win.refresh_devices()
        self.win.start_stream()
        self.assertEqual(self._title(), "Sẵn sàng")
        self.assertEqual(self.win._session_handle, 0)
        self.assertTrue(self.win.btn_start_stream.isEnabled())
        self.touch.start.assert_not_called()

    def test_closing_the_app_stops_scrcpy_and_touch(self) -> None:
        self._start()
        self.win.close()
        self.view.stop.assert_called_once()
        self.touch.stop.assert_called_once()


class WindowSizeTests(unittest.TestCase):
    """The app is always wide and reopens the way it was closed."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = pathlib.Path(folder.name) / "ff.cfg"
        self.saved = self.cfg.with_name("keymap_state.json")
        self._use_screen(1536, 816)

    def _use_screen(self, width: int, height: int) -> None:
        screen = MagicMock()
        screen.availableGeometry.return_value = QRect(0, 0, width, height)
        patcher = patch.object(BlueStacksMainWindow, "screen", return_value=screen)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _open(self) -> BlueStacksMainWindow:
        """Start the app as after a fresh launch: settings come from the file only."""
        win = BlueStacksMainWindow(
            ImapManager(ConfigRepository(self.cfg, _PRESET)), phone_client=MagicMock(), touch_adapter=MagicMock(is_ready=True)
        )
        self.addCleanup(lambda: shiboken6.isValid(win) and _destroy(win))
        win.show()
        _APP.processEvents()
        return win

    def _reopen(self, win: BlueStacksMainWindow) -> BlueStacksMainWindow:
        _destroy(win)
        return self._open()

    def test_first_start_is_wide_and_writes_nothing(self) -> None:
        win = self._open()
        self.assertEqual(win.size().toTuple(), (1023, 588))
        self.assertFalse(win.isMaximized())
        _destroy(win)
        self.assertFalse(self.saved.exists())

    def test_reopens_at_the_size_it_was_closed_with(self) -> None:
        win = self._open()
        for size in ((1200, 700), (900, 500)):
            win.resize(*size)
            win = self._reopen(win)
            self.assertEqual(win.size().toTuple(), size)

    def test_reopens_maximized_with_the_old_size_behind_it(self) -> None:
        win = self._open()
        win.resize(1200, 700)
        win.btn_max.click()
        for _ in range(2):
            win = self._reopen(win)
            self.assertTrue(win.isMaximized())
            self.assertEqual(win.btn_max.toolTip(), "Restore")
        win.btn_max.click()
        self.assertFalse(win.isMaximized())
        self.assertEqual(win.size().toTuple(), (1200, 700))
        win = self._reopen(win)
        self.assertFalse(win.isMaximized())
        self.assertEqual(win.size().toTuple(), (1200, 700))

    def test_fullscreen_reopens_as_it_was_before(self) -> None:
        for maximized in (False, True):
            win = self._open()
            win.resize(1100, 650)
            if win.isMaximized() != maximized:
                win.btn_max.click()
            win._toggle_fullscreen()
            _APP.processEvents()
            win = self._reopen(win)
            self.assertFalse(win.isFullScreen())
            self.assertEqual(win.isMaximized(), maximized)
            self.assertTrue(win.topbar.isVisible())
            _destroy(win)

    def test_the_editors_extra_width_is_never_remembered(self) -> None:
        win = self._open()
        win.resize(1100, 650)
        win.open_controls_editor()
        self.assertGreater(win.width(), 1100)
        win = self._reopen(win)
        self.assertEqual(win.size().toTuple(), (1100, 650))
        # Opened small, closed while maximized, and the other way round.
        win.open_controls_editor()
        win.btn_max.click()
        win.close_controls_editor()
        win.btn_max.click()
        self.assertEqual(win.size().toTuple(), (1100, 650))
        win.btn_max.click()
        win.open_controls_editor()
        win.btn_max.click()
        self.assertGreater(win.width(), 1100)
        win.close_controls_editor()
        self.assertEqual(win.size().toTuple(), (1100, 650))

    def test_never_narrower_than_the_topbar_needs(self) -> None:
        win = self._open()
        win.phone_load.show_load(PhoneLoad(100, 100, 100, 100))
        for editor in (False, True):
            if editor:
                win.open_controls_editor()
            win.resize(100, 100)
            _APP.processEvents()
            self.assertGreater(win.width(), win.height())
            self.assertGreaterEqual(win.topbar.width(), win.topbar.minimumSizeHint().width(), editor)

    def test_a_long_phone_name_shows_its_whole_code(self) -> None:
        win = self._open()
        name = "Redmi Note 12 Pro+ (22101316UCP)"
        win._show_devices([AndroidDevice("SER1", "device", name)])
        box, option = win.cmb_device, QStyleOptionComboBox()
        box.initStyleOption(option)
        style = box.style()
        room = style.subControlRect(QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, box)
        self.assertGreaterEqual(room.width(), box.fontMetrics().horizontalAdvance(name))

    def test_the_app_name_stands_beside_the_logo(self) -> None:
        win = self._open()
        name = win.lbl_app_name
        self.assertEqual(name.text(), "PCM BS5")
        self.assertGreaterEqual(name.width(), name.sizeHint().width(), "never cut off")
        self.assertLess(win.lbl_brand.geometry().right(), name.x())
        self.assertLess(name.geometry().right(), win.lbl_dev.x())
        QTest.mouseDClick(name, Qt.MouseButton.LeftButton)
        self.assertTrue(win.isMaximized(), "double click works on it as on the rest of the topbar")

    def test_a_smaller_screen_or_a_broken_file_is_survived(self) -> None:
        win = self._open()
        win.resize(1500, 800)
        _destroy(win)
        self._use_screen(1280, 680)
        win = self._open()
        self.assertEqual(win.size().toTuple(), (1280, 680))
        _destroy(win)
        self._use_screen(1536, 816)
        win = self._open()
        self.assertEqual(win.size().toTuple(), (1500, 800), "back on the usual screen")
        _destroy(win)
        for broken in ('"wide"', "[1200]", '[1200, "x"]', "null", "[1e999, 700]"):
            self.saved.write_text(f'{{"audio_volume": 40, "window_size": {broken}, "window_maximized": 3}}', encoding="utf-8")
            win = self._open()
            self.assertEqual(win.size().toTuple(), (1023, 588), broken)
            self.assertEqual(win.manager.audio_volume, 40)
            self.assertFalse(win.isMaximized())
            _destroy(win)


class SavePromptTests(unittest.TestCase):
    """Closing the map editor with unsaved changes."""

    def setUp(self) -> None:
        self.win = BlueStacksMainWindow(
            _temporary_manager(self), phone_client=MagicMock(), touch_adapter=MagicMock(is_ready=True)
        )
        self.addCleanup(_destroy, self.win)
        self.win.show()

    def _x(self) -> float:
        return self.win.manager.repo.schemes[0]["GameControls"][0]["X"]

    def _close_after_moving_a_key(self, answer) -> None:
        self.win.open_controls_editor()
        self.win.manager.repo.schemes[0]["GameControls"][0]["X"] = 12.5
        self.win.editor_panel._mark_dirty()
        seen = []

        def reply() -> None:
            prompt = _APP.activeModalWidget()
            seen.append(prompt)
            try:
                self.assertIsInstance(prompt, SavePrompt)
                self.assertEqual(prompt.geometry(), self.win.geometry(), "dims the whole app")
                answer(prompt)
            finally:
                if prompt is not None and prompt.isVisible():
                    prompt.reject()  # never leave the test waiting

        QTimer.singleShot(0, reply)
        self.win.editor_panel.btn_close.click()
        self.assertEqual(len(seen), 1)

    def test_it_speaks_vietnamese(self) -> None:
        words = []
        self._close_after_moving_a_key(lambda prompt: words.extend(
            w.text() for w in (*prompt.findChildren(QLabel), *prompt.findChildren(QPushButton)) if w.text()
        ))
        self.assertEqual(words, ["Lưu thay đổi", "Bạn có muốn lưu thay đổi map phím trước khi đóng không?",
                                 "Lưu thay đổi", "Không lưu", "Ở lại"])

    def test_staying_keeps_the_editor_and_the_change(self) -> None:
        for stay in (lambda prompt: prompt.btn_stay.click(), lambda prompt: prompt.btn_x.click(),
                     lambda prompt: QTest.keyClick(prompt, Qt.Key.Key_Escape)):
            self._close_after_moving_a_key(stay)
            self.assertTrue(self.win._editor_open)
            self.assertTrue(self.win.editor_panel.btn_save.isEnabled())
            self.assertEqual(self._x(), 12.5)

    def test_saving_or_not_closes_the_editor(self) -> None:
        before = self._x()
        self.assertNotEqual(before, 12.5)
        self._close_after_moving_a_key(lambda prompt: prompt.btn_discard.click())
        self.assertFalse(self.win._editor_open)
        self.assertEqual(self._x(), before)
        for save in (lambda prompt: prompt.btn_save.click(), lambda prompt: QTest.keyClick(prompt, Qt.Key.Key_Return)):
            with patch.object(self.win.manager.repo, "save", wraps=self.win.manager.repo.save) as written:
                self._close_after_moving_a_key(save)
            written.assert_called_once()
            self.assertFalse(self.win._editor_open)
            self.assertEqual(self._x(), 12.5)


class SettingsPageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.win = BlueStacksMainWindow(
            _temporary_manager(self), phone_client=MagicMock(), touch_adapter=MagicMock(is_ready=True)
        )
        self.addCleanup(_destroy, self.win)
        self.win.resize(1023, 588)
        self.win.show()
        self.page = self.win.settings_page

    def _start_game(self) -> None:
        self.win._session_handle = 1
        self.win._touch_geometry = TouchGeometry(2400, 1080, 0)
        self.win._update_keymap_readiness()

    def test_gear_covers_the_whole_app_in_the_topbar_colour_with_one_x(self) -> None:
        self.assertFalse(self.page.is_open)
        bar = self.win.topbar
        topbar_colour = self.win.grab().toImage().pixelColor(bar.mapTo(self.win, QPoint(bar.width() // 2, 16))).name()
        self.assertEqual(topbar_colour, "#232642")
        self.win.btn_device_settings.click()
        self.assertTrue(self.page.isVisible())
        self.assertFalse(self.page.isWindow(), "a page of the app, not a window that can be dragged away")
        self.assertEqual(self.page.geometry(), self.win.rect())
        self.page.tabs.button(2).click()  # its lower half is empty
        buttons = {button for button in self.page.findChildren(QPushButton) if button.isVisible()}
        self.assertEqual(buttons, {*self.page.tabs.buttons(), self.page.btn_save, self.page.btn_close})
        image = self.win.grab().toImage()
        right, bottom = image.width() - 1, image.height() - 1
        for x, y in ((0, 0), (right, 0), (0, bottom), (right, bottom), (right // 2, bottom * 3 // 4), (right // 2, 10)):
            self.assertEqual(image.pixelColor(x, y).name(), topbar_colour, (x, y))

    def test_each_tab_opens_its_own_page(self) -> None:
        self.win.btn_device_settings.click()
        self.assertIs(self.page.content.widget(0), self.page.performance)
        self.assertIs(self.page.content.widget(1), self.page.display)
        self.assertIs(self.page.content.widget(2), self.page.graphics)
        self.assertIs(self.page.content.currentWidget(), self.page.performance)
        self.assertEqual([tab.text() for tab in self.page.tabs.buttons()], list(SETTINGS_TABS))
        self.assertEqual(SETTINGS_TABS, ("Hiệu suất", "Hiển thị", "Đồ họa"))
        self.assertEqual(self.page.content.count(), len(SETTINGS_TABS))
        for index, tab in reversed(list(enumerate(self.page.tabs.buttons()))):
            QTest.mouseClick(tab, Qt.MouseButton.LeftButton)
            self.assertEqual([t for t in self.page.tabs.buttons() if t.isChecked()], [tab])
            self.assertEqual(self.page.content.currentIndex(), index)
        QTest.keyClick(self.page, Qt.Key.Key_Escape)
        self.assertFalse(self.page.is_open, "Esc still closes it after a tab was clicked")

    def _click(self, button: QPushButton) -> None:
        """Click where the button is on the app, so whatever covers it gets the click instead."""
        at = button.mapTo(self.win, button.rect().center())
        target = self.win.childAt(at)
        QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=target.mapFrom(self.win, at))

    def _colour(self, widget, x: int, y: int) -> str:
        return self.win.grab().toImage().pixelColor(widget.mapTo(self.win, QPoint(x, y))).name()

    def test_save_button_is_faded_until_something_changes(self) -> None:
        page, events = self.page, []
        page.saved.connect(lambda: events.append("saved"))
        self.win.btn_device_settings.click()
        dot = (page.tabs.button(1), page.tabs.button(1).width() - 22, page.tabs.button(1).height() // 2)

        def expect(lit: bool) -> None:
            self.assertEqual(page.btn_save.isEnabled(), lit)
            self.assertEqual(self._colour(page.btn_save, 5, 5), "#1a90ff" if lit else "#1f518e")
            self.assertFalse([w for w in page.findChildren(QLabel) if "chưa lưu" in w.text()], "the button says it all")
            self.assertEqual(self._colour(*dot), "#eb553e" if lit else "#232642")

        expect(False)
        self._click(page.btn_save)
        self.assertEqual(events, [])
        page.set_changed(1)
        expect(True)
        page.set_changed(1, False)  # put back by hand to what was saved
        expect(False)
        page.set_changed(1)
        page.set_changed(2)
        page.set_changed(2, False)
        expect(True)
        self._click(page.btn_save)
        self.assertEqual(events, ["saved"])
        expect(False)
        self.assertTrue(page.is_open, "saving stays on the page")
        self._click(page.btn_close)
        self.assertFalse(page.is_open, "nothing left to ask about")

    def test_performance_tab_edits_save_and_come_back(self) -> None:
        page, tab, manager = self.page, self.page.performance, self.win.manager
        self.win.btn_device_settings.click()
        self.assertEqual(tab.value(), PerformanceSettings())
        self.assertFalse(tab.bit_rate.isEnabled(), "auto picks the rate")
        self.assertEqual(tab.bit_rate.lbl_value.text(), "Tốc độ bit : 8 Mbps")

        for touch, undo in (
            (lambda: self._click(tab.sw_auto),) * 2,
            (lambda: self._click(tab.codec.button(2)), lambda: self._click(tab.codec.button(0))),
            (lambda: tab.max_fps.set_value(61), lambda: tab.max_fps.set_value(60)),
            (lambda: self._click(tab.sw_vsync),) * 2,
            (lambda: self._click(tab.sw_show_fps),) * 2,
            (lambda: self._click(tab.pan_curve.button(1)), lambda: self._click(tab.pan_curve.button(0))),
        ):
            touch()
            self.assertTrue(page.btn_save.isEnabled())
            undo()
            self.assertFalse(page.btn_save.isEnabled(), "back to what is saved")
        self.assertEqual([choice.text() for choice in tab.pan_curve.buttons()], ["K7XD", "BATKEY"])

        def tick_under(row) -> bool:
            """A blue tick just under the knob's place at half way."""
            scale = row.layout().itemAt(2).widget()
            return self._colour(scale, scale.width() // 2, 1) == "#1a90ff"

        self.assertTrue(tick_under(tab.max_fps), "60 of 120 is marked")
        self.assertFalse(tick_under(tab.bit_rate))
        self._click(tab.sw_auto)
        slider = tab.bit_rate.slider
        QTest.mouseClick(slider, Qt.MouseButton.LeftButton, pos=QPoint(slider.width() - 8, 9))
        self.assertEqual(tab.bit_rate.value(), 30, "goes where it is pressed")
        tab.bit_rate.set_value(0)
        self.assertEqual(tab.bit_rate.lbl_value.text(), "Tốc độ bit : Tự động")
        tab.bit_rate.set_value(20)
        tab.max_fps.set_value(999)
        self.assertEqual(tab.max_fps.lbl_value.text(), "Tốc độ khung hình : 120")
        tab.max_fps.set_value(90)
        self.assertEqual([label.text() for label in tab.findChildren(QLabel) if "Khuyên" in label.text()], [])
        self._click(tab.codec.button(2))
        self._click(tab.sw_vsync)
        self._click(tab.pan_curve.button(1))
        self._click(page.btn_save)
        wanted = PerformanceSettings(False, 20, "h265", 90, False, False, "batkey")
        self.assertEqual(manager.performance, wanted)
        self.assertFalse(page.btn_save.isEnabled())
        self.assertEqual(ImapManager(manager.repo).performance, wanted, "still there after a restart of the app")

        self._click(tab.sw_auto)
        tab.max_fps.set_value(0)
        self.assertEqual(tab.max_fps.lbl_value.text(), "Tốc độ khung hình : Không giới hạn")
        self._click(page.btn_close)
        self._click(page.prompt.btn_discard)
        self.assertEqual((tab.value(), manager.performance), (wanted, wanted), "thrown away")

    def test_performance_tab_fits_or_scrolls_and_the_wheel_changes_nothing(self) -> None:
        tab = self.page.performance
        self.win.btn_device_settings.click()
        _APP.processEvents()
        self.assertEqual(tab.verticalScrollBar().maximum(), 0, "all of it is seen in the default window")
        self.win.resize(680, 420)
        _APP.processEvents()
        self.assertGreater(tab.verticalScrollBar().maximum(), 0)
        self.assertLessEqual(tab.widget().width(), tab.viewport().width(), "nothing cut off at the side")
        tab.sw_auto.click()
        slider = tab.bit_rate.slider
        at = QPointF(slider.mapTo(self.win, slider.rect().center()))
        QTest.wheelEvent(self.win.windowHandle(), at, QPoint(0, -120))
        self.assertEqual(tab.bit_rate.value(), 8)
        self.assertGreater(tab.verticalScrollBar().value(), 0)

    def test_display_tab_adds_chooses_removes_and_saves_resolutions(self) -> None:
        page, tab, box, manager = self.page, self.page.display, self.page.add_resolution, self.win.manager
        self.win.btn_device_settings.click()
        self._click(page.tabs.button(1))
        self.assertEqual(tab.value(), DisplaySettings())
        self.assertEqual([b.text() for b in tab.choices.buttons()], ["Gốc (Tỷ lệ điện thoại)", "720", "900", "1080", "1600"])
        self.assertTrue(all(b.isVisible() for b in tab.choices.buttons()), "all in the open, no list to pull down")
        self.assertTrue(tab._none_yet.isVisible())

        # The box: nothing out of range gets in, Enter works, "Hủy", X and Esc add nothing.
        for leave in (lambda: self._click(box.btn_cancel), lambda: self._click(box.btn_x),
                      lambda: QTest.keyClick(box.edit, Qt.Key.Key_Escape)):
            self._click(tab.btn_add)
            self.assertTrue(box.isVisible())
            self.assertEqual(box.geometry(), page.rect())
            QTest.keyClicks(box.edit, "1280")
            leave()
            self.assertFalse(box.isVisible())
            self.assertTrue(page.is_open)
        self.assertFalse(page.btn_save.isEnabled())
        self._click(tab.btn_add)
        self.assertEqual(box.edit.text(), "", "starts empty every time")
        for typed, ok in (("", False), ("100", False), ("5000", False), ("abc", False), ("1280", True)):
            box.edit.clear()
            QTest.keyClicks(box.edit, typed)
            self.assertEqual(box.btn_ok.isEnabled(), ok, typed)
            if not ok:
                QTest.keyClick(box.edit, Qt.Key.Key_Return)
                self.assertTrue(box.isVisible(), typed)
        QTest.keyClick(box.edit, Qt.Key.Key_Return)
        self.assertFalse(box.isVisible())
        self.assertEqual(tab.value(), DisplaySettings((1280,), 1280))
        self.assertTrue(page.btn_save.isEnabled())
        self.assertFalse(tab._none_yet.isVisible())
        tab.add(2000)
        tab.add(1080)
        self.assertEqual(tab.value(), DisplaySettings((1280, 2000), 1080), "already offered: only chosen")
        tab.add(1280)
        both = (1280, 2000)
        self.assertEqual(tab.value(), DisplaySettings(both, 1280), "no doubles, only chosen again")
        _APP.processEvents()  # lays the new rows out
        self._click(tab.choices.button(6))
        self._click(page.btn_save)
        wanted = DisplaySettings(both, 2000)
        self.assertEqual((manager.display, ImapManager(manager.repo).display), (wanted, wanted), "also after a restart")

        for index, size in enumerate((720, 900, 1080, 1600), 1):
            self._click(tab.choices.button(index))
            self.assertEqual(tab.value(), DisplaySettings(both, size), "the added sizes stay")
            self.assertTrue(page.btn_save.isEnabled())
        self._click(tab.choices.button(6))
        self.assertFalse(page.btn_save.isEnabled(), "back to what is saved")

        _APP.processEvents()
        removes = [b for b in tab.findChildren(QPushButton) if b.accessibleName().startswith("Xóa") and b.isVisible()]
        self.assertEqual(len(removes), 2)
        self._click(removes[1])
        self.assertEqual(tab.value(), DisplaySettings((1280,)), "the chosen one went: back to Gốc")
        self._click(page.btn_close)
        self._click(page.prompt.btn_discard)
        self.assertEqual((tab.value(), manager.display), (wanted, wanted), "thrown away")

    def test_damaged_saved_resolutions_fall_back_to_defaults(self) -> None:
        for saved in (None, [], {"custom": "x", "chosen": 5}, {"chosen": 1280}, {"chosen": {}}, {"chosen": True},
                      {"custom": [1, 9999, "a", None, True, [1280, 2000], 720], "chosen": "720"}):
            self.assertEqual(DisplaySettings.from_json(saved), DisplaySettings())
        self.assertEqual(
            DisplaySettings.from_json({"custom": [1280, 1280, 0, 2000], "chosen": 2000}), DisplaySettings((1280, 2000), 2000)
        )

    def test_a_slider_of_few_values_glides_with_the_mouse_and_rests_on_a_value(self) -> None:
        row = self.page.performance.bit_rate
        self.win.btn_device_settings.click()
        self._click(self.page.performance.sw_auto)
        _APP.processEvents()
        slider, seen, places = row.slider, [], []
        row.valueChanged.connect(seen.append)
        QTest.mousePress(slider, Qt.MouseButton.LeftButton, pos=QPoint(100, 9))
        for x in range(101, 141):
            QTest.mouseMove(slider, QPoint(x, 9))
            places.append(slider.value() * (slider.width() - 16) / slider.maximum())
        steps = [after - before for before, after in zip(places, places[1:])]
        self.assertTrue(all(0 < step < 2 for step in steps), steps)
        self.assertEqual(seen, sorted(set(seen)), "each whole value is told once")
        QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, pos=QPoint(140, 9))
        self.assertEqual(slider.value() / slider.maximum(), row.value() / 30)

    def test_graphics_tab_saves_and_reverts_the_processor(self) -> None:
        page, tab, manager = self.page, self.page.graphics, self.win.manager
        self.win.btn_device_settings.click()
        self._click(page.tabs.button(2))
        self.assertEqual([b.text() for b in tab.processor.buttons()], ["Tự động", "CPU", "GPU"])
        self.assertEqual((tab.value(), page.btn_save.isEnabled()), (GraphicsSettings("auto"), False))
        self._click(tab.processor.button(1))
        self.assertTrue(page.btn_save.isEnabled())
        self._click(page.btn_save)
        wanted = GraphicsSettings("cpu")
        self.assertEqual((manager.graphics, ImapManager(manager.repo).graphics), (wanted, wanted), "also after a restart")
        self._click(tab.processor.button(2))
        self._click(page.btn_close)
        self._click(page.prompt.btn_discard)
        self.assertEqual((tab.value(), manager.graphics), (wanted, wanted), "thrown away")
        for saved in (None, [], {"processor": "npu"}, {"processor": ["cpu"]}, {"processor": 1}, {"screen_off": 1, "stay_awake": None},
                      {"video_buffer": 999}, {"video_buffer": 33}, {"video_buffer": "50"}, {"video_buffer": False}, {"video_buffer": [50]}):
            self.assertEqual(GraphicsSettings.from_json(saved), GraphicsSettings())

    def test_graphics_tab_saves_the_phones_screen_and_the_buffer(self) -> None:
        page, tab, manager = self.page, self.page.graphics, self.win.manager
        self.win.btn_device_settings.click()
        self._click(page.tabs.button(2))
        _APP.processEvents()
        self.assertEqual(tab.verticalScrollBar().maximum(), 0, "all of it is seen in the default window")
        self.assertEqual([b.text() for b in tab.video_buffer.buttons()], ["0 ms", "20 ms", "50 ms", "100 ms"])
        self.assertEqual(tab.value(), GraphicsSettings(stay_awake=True, screen_off=False, video_buffer=0))
        for touch, undo in (
            (lambda: self._click(tab.sw_stay_awake),) * 2,
            (lambda: self._click(tab.sw_screen_off),) * 2,
            (lambda: self._click(tab.video_buffer.button(1)), lambda: self._click(tab.video_buffer.button(0))),
        ):
            touch()
            self.assertTrue(page.btn_save.isEnabled())
            undo()
            self.assertFalse(page.btn_save.isEnabled(), "back to what is saved")
        self._click(tab.sw_stay_awake)
        self._click(tab.sw_screen_off)
        self._click(tab.video_buffer.button(3))
        self._click(page.btn_save)
        wanted = GraphicsSettings(stay_awake=False, screen_off=True, video_buffer=100)
        self.assertEqual((manager.graphics, ImapManager(manager.repo).graphics), (wanted, wanted), "also after a restart")
        self._click(tab.sw_screen_off)
        self._click(page.btn_close)
        self._click(page.prompt.btn_discard)
        self.assertEqual((tab.value(), manager.graphics), (wanted, wanted), "thrown away")

    def test_the_phones_screen_options_saved_by_an_older_version_are_kept(self) -> None:
        manager = self.win.manager
        old = {"performance": {"max_fps": 90, "stay_awake": False, "screen_off": True}, "graphics": {"processor": "cpu"}}
        manager.preferences_path.write_text(json.dumps(old), encoding="utf-8")
        again = ImapManager(manager.repo)
        self.assertEqual(again.performance, PerformanceSettings(max_fps=90))
        self.assertEqual(again.graphics, GraphicsSettings("cpu", stay_awake=False, screen_off=True))
        again.set_mirror_settings(again.performance, again.display, GraphicsSettings("cpu"))
        self.assertEqual(ImapManager(manager.repo).graphics, GraphicsSettings("cpu"), "what is saved now wins")

    def test_damaged_saved_performance_falls_back_to_defaults(self) -> None:
        for saved in (None, [], "x", {"bit_rate": "9", "max_fps": None, "codec": "av1", "vsync": 0}, {"codec": []},
                      {"pan_curve": "bluestacks"}, {"pan_curve": []}):  # a curve that is gone again
            self.assertEqual(PerformanceSettings.from_json(saved), PerformanceSettings())
        self.assertEqual(
            PerformanceSettings.from_json({"auto_bit_rate": False, "bit_rate": 999, "max_fps": -5}),
            PerformanceSettings(auto_bit_rate=False, bit_rate=30, max_fps=0),
        )

    def test_x_with_unsaved_changes_asks_first(self) -> None:
        page, prompt, events = self.page, self.page.prompt, []
        page.saved.connect(lambda: events.append("saved"))
        page.discarded.connect(lambda: events.append("discarded"))
        self.win.btn_device_settings.click()
        page.set_changed(1)
        stay = (lambda: self._click(prompt.btn_keep), lambda: self._click(prompt.btn_x),
                lambda: QTest.keyClick(page, Qt.Key.Key_Escape))
        for leave_question in stay:
            self._click(page.btn_close)
            self.assertTrue(prompt.isVisible())
            self.assertEqual(prompt.geometry(), page.rect())
            self._click(page.btn_close)  # out of reach behind the question, like the rest of the page
            self._click(page.btn_save)
            self.assertTrue(prompt.isVisible())
            leave_question()
            self.assertFalse(prompt.isVisible())
            self.assertTrue(page.is_open)
            self.assertTrue(page.btn_save.isEnabled(), "the change is still waiting")
        self.assertEqual(events, [])
        QTest.keyClick(page, Qt.Key.Key_Escape)
        self.assertTrue(prompt.isVisible(), "Esc asks as well")
        self._click(prompt.btn_discard)
        self.assertEqual(events, ["discarded"])
        self.assertFalse(page.is_open)
        self.win.btn_device_settings.click()
        self.assertFalse(prompt.isVisible())
        self.assertFalse(page.btn_save.isEnabled())
        self._click(page.btn_close)
        self.assertFalse(page.is_open)

    def test_tabs_and_frame_fit_every_window_size(self) -> None:
        self.win.btn_device_settings.click()
        self.page.set_changed(0)
        self.page.prompt.show()
        for size in ((1023, 588), (1322, 754), (1920, 1040), (900, 480), (680, 420)):
            self.win.resize(*size)
            _APP.processEvents()
            places = [w.rect().translated(w.mapTo(self.page, QPoint(0, 0)))
                      for w in (*self.page.tabs.buttons(), self.page.content)]
            frame = places[-1]
            for upper, lower in zip(places, places[1:-1]):
                self.assertLess(upper.bottom(), lower.top(), size)
            for place in places:
                self.assertTrue(self.page.rect().contains(place), (size, place))
                self.assertFalse(place.intersects(self.page.btn_close.geometry()), (size, place))
            for tab, place in zip(self.page.tabs.buttons(), places):
                # The name and, after it, the red dot of unsaved changes.
                self.assertGreaterEqual(place.width(), tab.fontMetrics().horizontalAdvance(tab.text()) + 25, size)
                self.assertLess(place.right(), frame.left(), size)
            self.assertAlmostEqual(places[0].left(), self.page.width() - 1 - frame.right(), delta=1, msg="centred")
            save, box = (w.rect().translated(w.mapTo(self.page, QPoint(0, 0)))
                         for w in (self.page.btn_save, self.page.prompt.box))
            self.assertGreater(save.top(), frame.bottom(), size)
            self.assertEqual(save.right(), frame.right(), size)
            for place in (save, box):
                self.assertTrue(self.page.rect().contains(place), (size, place))

    def test_page_follows_the_window_size(self) -> None:
        self.win.btn_device_settings.click()
        for size in ((1000, 600), (680, 420), (1500, 800)):
            self.win.resize(*size)
            _APP.processEvents()
            self.assertEqual(self.page.geometry(), self.win.rect())
            x = self.page.btn_close.geometry()
            self.assertTrue(self.page.rect().contains(x))
            self.assertGreater(x.left(), self.page.width() - 90)

    def test_x_closes_it_and_never_sits_over_the_apps_own_buttons(self) -> None:
        self.win.btn_device_settings.click()
        x = self.page.btn_close.geometry()
        for button in (self.win.btn_min, self.win.btn_max, self.win.btn_close):
            self.assertFalse(x.intersects(button.rect().translated(button.mapTo(self.win, QPoint(0, 0)))))
        QTest.mouseClick(self.page.btn_close, Qt.MouseButton.LeftButton)
        self.assertFalse(self.page.is_open)
        self.win.btn_device_settings.click()
        self.assertTrue(self.page.is_open)
        QTest.keyClick(self.page, Qt.Key.Key_Escape)
        self.assertFalse(self.page.is_open)

    def _drag(self, start: QPoint) -> QPoint:
        """Drag from this spot of the page by (60, 40); returns how far the app went."""
        before = self.win.pos()
        left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
        steps = ((QEvent.Type.MouseButtonPress, left, left, QPoint(0, 0)), (QEvent.Type.MouseMove, none, left, QPoint(60, 40)),
                 (QEvent.Type.MouseButtonRelease, left, none, QPoint(60, 40)))
        for kind, button, buttons, offset in steps:
            at = QPointF(start + offset)
            event = QMouseEvent(kind, at, QPointF(before) + at, button, buttons, Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(self.page, event)
        return self.win.pos() - before

    def test_only_the_top_edge_moves_the_app_like_the_topbar(self) -> None:
        w, h = self.win.width(), self.win.height()
        self.assertTrue(self.win._is_in_topbar(QPoint(w // 2, 10)), "the same strip as without the page")
        self.win.btn_device_settings.click()
        for start in (QPoint(w // 2, 10), QPoint(200, 30), QPoint(w - 100, 20)):
            self.assertEqual(self._drag(start), QPoint(60, 40), start)
            self.assertIsNone(self.win._drag_pos, "let go")
            self.assertEqual(self.page.geometry(), self.win.rect())
        for start in (QPoint(200, 40), QPoint(15, h // 2), QPoint(w - 15, h // 2), QPoint(w // 2, h - 15), QPoint(w // 2, h // 2)):
            self.assertEqual(self._drag(start), QPoint(0, 0), start)

    def test_double_click_on_the_page_changes_nothing(self) -> None:
        self.win.btn_device_settings.click()
        QTest.mouseDClick(self.page, Qt.MouseButton.LeftButton, pos=QPoint(400, 12))
        self.assertFalse(self.win.isMaximized())
        self.assertTrue(self.page.is_open)

    def test_game_keys_rest_while_it_is_open(self) -> None:
        self._start_game()
        self.assertTrue(self.win.manager.effective_controls_enabled)
        self.win.btn_device_settings.click()
        self.assertFalse(self.win.manager.effective_controls_enabled)
        self.win._update_keymap_readiness()  # the touch link reports in while the page is up
        self.assertFalse(self.win.manager.effective_controls_enabled)
        self.page.btn_close.click()
        self.assertTrue(self.win.manager.effective_controls_enabled)

    def test_controls_editor_hides_behind_it_and_comes_back(self) -> None:
        self.win.open_controls_editor()
        canvas = self.win.viewport.editor_canvas
        self.win.btn_device_settings.click()
        self.assertTrue(canvas.isHidden())
        self.win.viewport.sync_layers()  # what restoring the minimized app runs
        self.assertTrue(canvas.isHidden())
        self.page.btn_close.click()
        self.assertFalse(canvas.isHidden())
        self.assertTrue(self.win.viewport.overlay.isHidden())


if __name__ == "__main__":
    unittest.main()
