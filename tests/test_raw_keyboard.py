"""Tests for Win32 Raw Input Keyboard decoding and UniKey/EVKey anti-IME integration."""

from __future__ import annotations

import os
import pathlib
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QLineEdit

from bs5.core.cfg_schema import ConfigRepository
from bs5.core.raw_input import (
    KEYBOARD_OVERRUN_MAKE_CODE,
    RI_KEY_BREAK,
    RI_KEY_E0,
    RI_KEY_E1,
    RI_KEY_MAKE,
    decode_raw_keyboard,
    register_raw_keyboard,
)
from bs5.ui.main_window import BlueStacksMainWindow

_APP = QApplication.instance() or QApplication([])
_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
_HW_DEV = 0x10042


class RawKeyboardDecodeTests(unittest.TestCase):
    def test_decodes_physical_keys_and_extended_flags(self) -> None:
        cases = [
            (0x11, RI_KEY_MAKE, 0x57, True, False, "W", ("raw", 0x11)),
            (0x1E, RI_KEY_MAKE, 0x41, True, False, "A", ("raw", 0x1E)),
            (0x1F, RI_KEY_MAKE, 0x53, True, False, "S", ("raw", 0x1F)),
            (0x20, RI_KEY_MAKE, 0x44, True, False, "D", ("raw", 0x20)),
            (0x39, RI_KEY_MAKE, 0x20, True, False, "Space", ("raw", 0x39)),
            (0x1C, RI_KEY_MAKE, 0x0D, True, False, "Enter", ("raw", 0x1C)),
            (0x0E, RI_KEY_BREAK, 0x08, False, False, "Backspace", ("raw", 0x0E)),
            (0x02, RI_KEY_MAKE, 0x31, True, False, "1", ("raw", 0x02)),
            (0x3B, RI_KEY_MAKE, 0x70, True, False, "F1", ("raw", 0x3B)),
            (0x29, RI_KEY_MAKE, 0xC0, True, False, "Oem3", ("raw", 0x29)),
            (0x2A, RI_KEY_MAKE, 0x10, True, False, "Shift", ("raw", 0x2A)),
            (0x36, RI_KEY_MAKE, 0x10, True, False, "Shift", ("raw", 0x36)),
            (0x1D, RI_KEY_MAKE, 0x11, True, False, "Ctrl", ("raw", 0x1D)),
            (0x1D, RI_KEY_MAKE | RI_KEY_E0, 0x11, True, True, "Ctrl", ("raw", 0xE01D)),
            (0x38, RI_KEY_MAKE, 0x12, True, False, "Alt", ("raw", 0x38)),
            (0x38, RI_KEY_MAKE | RI_KEY_E0, 0x12, True, True, "Alt", ("raw", 0xE038)),
            (0x48, RI_KEY_MAKE | RI_KEY_E0, 0x26, True, True, "Up", ("raw", 0xE048)),
            (0x4F, RI_KEY_MAKE, 0x61, True, False, "NUM1", ("raw", 0x4F)),
        ]
        for mc, fl, vk, is_down, is_e0, token, phys_id in cases:
            ev = decode_raw_keyboard(mc, fl, vk, 0x0100 if is_down else 0x0101, _HW_DEV)
            self.assertIsNotNone(ev, f"expected event for mc={mc:#x} vk={vk:#x}")
            assert ev is not None
            self.assertEqual(ev.token, token)
            self.assertEqual(ev.is_down, is_down)
            self.assertEqual(ev.is_e0, is_e0)
            self.assertEqual(ev.phys_id, phys_id)
            self.assertEqual(ev.h_device, _HW_DEV)

    def test_distinct_left_right_modifier_phys_ids(self) -> None:
        l_shift = decode_raw_keyboard(0x2A, RI_KEY_MAKE, 0x10, 0x0100, _HW_DEV)
        r_shift = decode_raw_keyboard(0x36, RI_KEY_MAKE, 0x10, 0x0100, _HW_DEV)
        l_ctrl = decode_raw_keyboard(0x1D, RI_KEY_MAKE, 0x11, 0x0100, _HW_DEV)
        r_ctrl = decode_raw_keyboard(0x1D, RI_KEY_MAKE | RI_KEY_E0, 0x11, 0x0100, _HW_DEV)
        l_alt = decode_raw_keyboard(0x38, RI_KEY_MAKE, 0x12, 0x0100, _HW_DEV)
        r_alt = decode_raw_keyboard(0x38, RI_KEY_MAKE | RI_KEY_E0, 0x12, 0x0100, _HW_DEV)
        assert l_shift and r_shift and l_ctrl and r_ctrl and l_alt and r_alt
        self.assertNotEqual(l_shift.phys_id, r_shift.phys_id)
        self.assertNotEqual(l_ctrl.phys_id, r_ctrl.phys_id)
        self.assertNotEqual(l_alt.phys_id, r_alt.phys_id)

    def test_filters_synthetic_ime_and_overrun_packets(self) -> None:
        # UniKey/EVKey SendInput synthetic Backspace and VK_PACKET Unicode char have hDevice == 0
        self.assertIsNone(decode_raw_keyboard(0x0E, RI_KEY_MAKE, 0x08, 0x0100, 0))
        self.assertIsNone(decode_raw_keyboard(0x00, RI_KEY_MAKE, 0xE7, 0x0100, 0))
        self.assertIsNone(decode_raw_keyboard(0x1E, RI_KEY_MAKE, 0x41, 0x0100, 0))
        # Overrun / fake shift / E1 Pause prefix must be ignored even with real hDevice
        self.assertIsNone(decode_raw_keyboard(0x2A, RI_KEY_MAKE, 0xFF, 0x0100, _HW_DEV))
        self.assertIsNone(decode_raw_keyboard(KEYBOARD_OVERRUN_MAKE_CODE, RI_KEY_MAKE, 0x41, 0x0100, _HW_DEV))
        self.assertIsNone(decode_raw_keyboard(0x1D, RI_KEY_MAKE | RI_KEY_E1, 0x13, 0x0100, _HW_DEV))

    def test_register_raw_keyboard_uses_remove_flag_with_null_hwnd(self) -> None:
        with patch("bs5.core.raw_input.user32.RegisterRawInputDevices", return_value=1) as mock_reg:
            self.assertTrue(register_raw_keyboard(0x1234, True))
            rid_on = mock_reg.call_args[0][0]._obj
            self.assertEqual(rid_on.usUsagePage, 1)
            self.assertEqual(rid_on.usUsage, 6)
            self.assertEqual(rid_on.dwFlags, 0)
            self.assertEqual(int(rid_on.hwndTarget or 0), 0x1234)

            self.assertTrue(register_raw_keyboard(0x1234, False))
            rid_off = mock_reg.call_args[0][0]._obj
            self.assertEqual(rid_off.usUsagePage, 1)
            self.assertEqual(rid_off.usUsage, 6)
            self.assertEqual(rid_off.dwFlags, 1)  # RIDEV_REMOVE
            self.assertIsNone(rid_off.hwndTarget)

            self.assertFalse(register_raw_keyboard(0, True))


class MainWindowRawKeyboardIntegrationTests(unittest.TestCase):
    def _make_window(self, tmp: str, stack: ExitStack) -> BlueStacksMainWindow:
        cfg_path = pathlib.Path(tmp) / "ff.cfg"
        repo = ConfigRepository(user_cfg_path=cfg_path, preset_cfg_path=_REPO_ROOT / "presets" / "ffoke.cfg")
        touch_mock = MagicMock()
        touch_mock.is_ready = True
        stack.enter_context(patch("bs5.ui.main_window.QTimer.singleShot"))
        stack.enter_context(patch.object(QApplication, "activeModalWidget", return_value=None))
        stack.enter_context(patch.object(QApplication, "activePopupWidget", return_value=None))
        stack.enter_context(patch.object(QApplication, "focusWidget", return_value=None))
        win = BlueStacksMainWindow(phone_client=MagicMock(), touch_adapter=touch_mock)
        stack.callback(self._close_window, win)
        win.manager.repo = repo
        win.manager.reload_active_scheme()
        win._session_handle = 1
        win._raw_keyboard_hwnd = 100
        win.manager.set_session_ready(True)
        win.manager.set_game_controls_enabled(True)
        win._pcm_engine.update_geometry(
            main_hwnd=100,
            preview_hwnd=200,
            preview_origin_x=0,
            preview_origin_y=0,
            preview_width=1600,
            preview_height=900,
            video_width=1920,
            video_height=1080,
            turns=0,
            can_capture_look=True,
            can_play_keys=True,
            stream_handle=1,
        )
        stack.enter_context(patch.object(win, "isActiveWindow", return_value=True))
        stack.enter_context(patch.object(win, "isMinimized", return_value=False))
        stack.enter_context(patch.object(win, "_is_keymap_session_ready", return_value=True))
        return win

    @staticmethod
    def _close_window(win: BlueStacksMainWindow) -> None:
        win._capture_poll_timer.stop()
        win._tick_timer.stop()
        win._pcm_engine.stop()
        win._viewer_session.stop()
        win.gamepad_poller.stop()
        win._can_close = True
        win.close()

    def test_unikey_telex_swallowed_key_and_fake_backspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            win = self._make_window(tmp, stack)
            events: list[tuple[str, bool]] = []
            with patch.object(
                win._pcm_engine,
                "play_pcm_input",
                side_effect=lambda tok, down, is_repeat=False: (events.append((tok, down)) or True),
            ):
                a_down = decode_raw_keyboard(0x1E, RI_KEY_MAKE, 0x41, 0x0100, _HW_DEV)
                a_up = decode_raw_keyboard(0x1E, RI_KEY_BREAK, 0x41, 0x0101, _HW_DEV)
                assert a_down and a_up

                # 1st 'a' down/up
                self.assertTrue(win._handle_raw_keyboard_event(a_down))
                self.assertTrue(win._handle_raw_keyboard_event(a_up))

                # 2nd 'a' swallowed by UniKey (only WM_INPUT sees it); UniKey injects Backspace + 'â'
                self.assertTrue(win._handle_raw_keyboard_event(a_down))
                self.assertIsNone(decode_raw_keyboard(0x0E, RI_KEY_MAKE, 0x08, 0x0100, 0))
                self.assertIsNone(decode_raw_keyboard(0x00, RI_KEY_MAKE, 0xE7, 0x0100, 0))
                win.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Backspace, Qt.KeyboardModifier.NoModifier, "\b"))
                win.keyReleaseEvent(QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Backspace, Qt.KeyboardModifier.NoModifier, "\b"))
                win.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Acircumflex, Qt.KeyboardModifier.NoModifier, "â"))
                self.assertTrue(win._handle_raw_keyboard_event(a_up))

            self.assertEqual(events, [("A", True), ("A", False), ("A", True), ("A", False)])
            self.assertEqual(win._active_key_tokens, {})

    def test_auto_repeat_suppressed_and_no_double_dispatch_with_qt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            win = self._make_window(tmp, stack)
            events: list[tuple[str, bool]] = []
            with patch.object(
                win._pcm_engine,
                "play_pcm_input",
                side_effect=lambda tok, down, is_repeat=False: (events.append((tok, down)) or True),
            ):
                w_down = decode_raw_keyboard(0x11, RI_KEY_MAKE, 0x57, 0x0100, _HW_DEV)
                w_up = decode_raw_keyboard(0x11, RI_KEY_BREAK, 0x57, 0x0101, _HW_DEV)
                assert w_down and w_up

                self.assertTrue(win._handle_raw_keyboard_event(w_down))
                # Hardware auto-repeat raw packets + legacy Qt press
                self.assertTrue(win._handle_raw_keyboard_event(w_down))
                win.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_W, Qt.KeyboardModifier.NoModifier, "w"))
                # Release via raw + legacy Qt release
                self.assertTrue(win._handle_raw_keyboard_event(w_up))
                win.keyReleaseEvent(QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_W, Qt.KeyboardModifier.NoModifier, "w"))

            self.assertEqual(events, [("W", True), ("W", False)])

    def test_a_key_let_go_while_the_keymap_was_paused_plays_at_its_next_press(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            win = self._make_window(tmp, stack)
            stack.enter_context(patch.object(QApplication, "platformName", return_value="windows"))
            stack.enter_context(patch("bs5.ui.main_window.register_raw_keyboard", return_value=True))
            played = stack.enter_context(patch.object(win._pcm_engine, "play_pcm_input", return_value=True))
            w_down = decode_raw_keyboard(0x11, RI_KEY_MAKE, 0x57, 0x0100, _HW_DEV)
            win._handle_raw_keyboard_event(w_down)
            win._sync_raw_keyboard(False, 100)  # its release now goes to the text box
            win._sync_raw_keyboard(True, 100)
            win._handle_raw_keyboard_event(w_down)
            self.assertEqual([c.args for c in played.call_args_list], [("W", True)] * 2)

    def test_f11_preserved_for_fullscreen_toggle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            win = self._make_window(tmp, stack)
            with patch.object(win, "_toggle_fullscreen") as toggle_spy:
                f11_down = decode_raw_keyboard(0x57, RI_KEY_MAKE, 0x7A, 0x0100, _HW_DEV)
                assert f11_down
                self.assertFalse(win._handle_raw_keyboard_event(f11_down))
                win.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F11, Qt.KeyboardModifier.NoModifier, ""))
                toggle_spy.assert_called_once()

    def test_editor_and_text_input_disable_raw_keyboard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            win = self._make_window(tmp, stack)
            edit = QLineEdit(win)
            w_down = decode_raw_keyboard(0x11, RI_KEY_MAKE, 0x57, 0x0100, _HW_DEV)
            assert w_down

            win._editor_open = True
            self.assertFalse(win._should_use_raw_keyboard())
            self.assertFalse(win._handle_raw_keyboard_event(w_down))
            win._editor_open = False

            with patch.object(QApplication, "focusWidget", return_value=edit):
                self.assertFalse(win._should_use_raw_keyboard())
                self.assertFalse(win._handle_raw_keyboard_event(w_down))

    def test_popup_mapped_key_closes_popup_unmapped_ignored_and_held_key_releases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            win = self._make_window(tmp, stack)
            win.show()
            events: list[tuple[str, bool]] = []
            with (
                patch.object(
                    win._pcm_engine,
                    "play_pcm_input",
                    side_effect=lambda tok, down, is_repeat=False: (events.append((tok, down)) or True),
                ),
                patch.object(win.manager, "is_key_mapped", side_effect=lambda tok: tok == "Q"),
            ):
                w_down = decode_raw_keyboard(0x11, RI_KEY_MAKE, 0x57, 0x0100, _HW_DEV)
                w_up = decode_raw_keyboard(0x11, RI_KEY_BREAK, 0x57, 0x0101, _HW_DEV)
                z_down = decode_raw_keyboard(0x2C, RI_KEY_MAKE, 0x5A, 0x0100, _HW_DEV)
                q_down = decode_raw_keyboard(0x10, RI_KEY_MAKE, 0x51, 0x0100, _HW_DEV)
                assert w_down and w_up and z_down and q_down

                # Hold W before popup opens
                self.assertTrue(win._handle_raw_keyboard_event(w_down))
                win.popup.show()
                _APP.processEvents()
                self.assertTrue(win.popup.isVisible())

                # Unmapped Z does not close popup or dispatch
                self.assertFalse(win._handle_raw_keyboard_event(z_down))
                self.assertTrue(win.popup.isVisible())

                # Held W still releases cleanly even while popup is visible
                self.assertTrue(win._handle_raw_keyboard_event(w_up))
                self.assertNotIn(("raw", 0x11), win._active_key_tokens)

                # Mapped Q closes popup and dispatches
                self.assertTrue(win._handle_raw_keyboard_event(q_down))
                self.assertFalse(win.popup.isVisible())

            key_events = [e for e in events if not e[0].startswith("Mouse")]
            self.assertEqual(key_events, [("W", True), ("W", False), ("Q", True)])

    def test_left_and_right_shift_held_together_and_focus_loss_clears(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            win = self._make_window(tmp, stack)
            events: list[tuple[str, bool]] = []
            l_down = decode_raw_keyboard(0x2A, RI_KEY_MAKE, 0x10, 0x0100, _HW_DEV)
            l_up = decode_raw_keyboard(0x2A, RI_KEY_BREAK, 0x10, 0x0101, _HW_DEV)
            r_down = decode_raw_keyboard(0x36, RI_KEY_MAKE, 0x10, 0x0100, _HW_DEV)
            r_up = decode_raw_keyboard(0x36, RI_KEY_BREAK, 0x10, 0x0101, _HW_DEV)
            assert l_down and l_up and r_down and r_up

            with patch.object(
                win._pcm_engine,
                "play_pcm_input",
                side_effect=lambda tok, down, is_repeat=False: (events.append((tok, down)) or True),
            ):
                self.assertTrue(win._handle_raw_keyboard_event(l_down))
                self.assertTrue(win._handle_raw_keyboard_event(r_down))
                # Release Left Shift while Right Shift is still held -> Shift stays active
                self.assertTrue(win._handle_raw_keyboard_event(l_up))
                self.assertEqual(events, [("Shift", True)])
                # Release Right Shift -> Shift releases
                self.assertTrue(win._handle_raw_keyboard_event(r_up))
                self.assertEqual(events, [("Shift", True), ("Shift", False)])

                # Focus loss clears held keys and releases active controls
                self.assertTrue(win._handle_raw_keyboard_event(l_down))
                self.assertEqual(len(win._active_key_tokens), 1)

            with (
                patch.object(win, "isActiveWindow", return_value=False),
                patch.object(win.manager, "release_all_active") as rel_spy,
            ):
                win.changeEvent(QEvent(QEvent.Type.ActivationChange))
                rel_spy.assert_called_once()
                self.assertEqual(win._active_key_tokens, {})


if __name__ == "__main__":
    unittest.main()
