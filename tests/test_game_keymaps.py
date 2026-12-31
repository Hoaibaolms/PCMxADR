"""Every app on the phone has a keymap of its own; without one, the PC keyboard writes on the phone."""

from __future__ import annotations

import json
import os
import pathlib
import tempfile
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import shiboken6
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QInputMethodEvent, QKeyEvent, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton

from bs5.core.adb import AndroidDevice
from bs5.core.cfg_schema import FREE_FIRE, FREE_FIRE_VN, ConfigRepository, make_default_control
from bs5.core.manager import ImapManager
from bs5.core.scrcpy_touch import KEYCODE_BACK, META_CTRL, META_SHIFT, TouchStatus
from bs5.core.scrcpy_view import ViewEvent
from bs5.ui.controls_editor import NamePrompt, NoticePrompt, ResetPrompt, SavePrompt
from bs5.ui.main_window import BlueStacksMainWindow
from bs5.ui.theme import UiColors

_APP = QApplication.instance() or QApplication([])
_PRESET = pathlib.Path(__file__).resolve().parents[1] / "presets" / "ffoke.cfg"
FREE_FIRE_MAX = "com.dts.freefiremax"
LIEN_QUAN = "com.garena.game.kgvn"
HOME = "com.sec.android.app.launcher"


def _x(repo: ConfigRepository) -> float:
    return repo.active_scheme["GameControls"][0]["X"]


class KeymapFileTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)
        self.repo = ConfigRepository(self.folder / f"{FREE_FIRE}.cfg", _PRESET)

    def _files(self) -> set[str]:
        return {p.name for p in self.folder.iterdir()}

    def test_a_new_app_starts_empty_and_only_a_change_writes_its_file(self) -> None:
        self.assertTrue(self.repo.active_scheme["GameControls"])
        for app in (HOME, LIEN_QUAN):
            self.repo.open_game(app)
            self.assertEqual([s["GameControls"] for s in self.repo.schemes], [[]])
        self.assertEqual(self._files(), set())
        self.repo.active_scheme["GameControls"].append(make_default_control("Tap", 30.0, 40.0))
        self.repo.save()
        self.assertEqual(self._files(), {f"{LIEN_QUAN}.cfg"})

    def test_each_game_keeps_its_own_keys(self) -> None:
        self.repo.active_scheme["GameControls"][0]["X"] = 11.0
        self.repo.save()
        self.repo.open_game(LIEN_QUAN)
        self.repo.active_scheme["GameControls"].append(make_default_control("Tap", 22.0, 40.0))
        self.repo.save()
        self.repo.open_game(FREE_FIRE)
        self.assertEqual(_x(self.repo), 11.0)
        self.repo.open_game(LIEN_QUAN)
        self.assertEqual((_x(self.repo), len(self.repo.active_scheme["GameControls"])), (22.0, 1))

    def test_free_fire_max_starts_from_the_users_free_fire_keys_then_goes_its_own_way(self) -> None:
        self.repo.open_game(FREE_FIRE_MAX)
        self.assertEqual(self.repo.data["ControlSchemes"], json.loads(_PRESET.read_text("utf-8-sig"))["ControlSchemes"])
        self.repo.open_game(FREE_FIRE)
        self.repo.active_scheme["GameControls"][0]["X"] = 11.0
        self.repo.save()
        self.repo.open_game(FREE_FIRE_MAX)
        self.assertEqual(_x(self.repo), 11.0)
        self.repo.active_scheme["GameControls"][0]["X"] = 33.0
        self.repo.save()
        self.repo.open_game(FREE_FIRE)
        self.assertEqual(_x(self.repo), 11.0)

    def test_free_fire_vn_has_the_ready_made_keys_whatever_was_done_to_free_fire(self) -> None:
        ready_made = json.loads(_PRESET.read_text("utf-8-sig"))["ControlSchemes"]
        self.assertEqual(self.repo.schemes, ready_made)
        self.repo.active_scheme["GameControls"][0]["X"] = 11.0
        self.repo.save()
        self.repo.open_game(FREE_FIRE_VN)
        self.assertEqual(self.repo.schemes, ready_made)
        self.assertEqual(self._files(), {f"{FREE_FIRE}.cfg"})
        self.repo.active_scheme["GameControls"][0]["X"] = 33.0
        self.repo.save()
        self.repo.open_game(FREE_FIRE)
        self.assertEqual(_x(self.repo), 11.0)
        self.repo.open_game(FREE_FIRE_VN)
        self.assertEqual(_x(self.repo), 33.0)

    def test_reset_in_free_fire_vn_touches_only_the_selected_scheme(self) -> None:
        self.repo.open_game(FREE_FIRE_VN)
        ready_made = [dict(c) for c in self.repo.active_scheme["GameControls"]]
        self.repo.active_scheme["GameControls"][0]["X"] = 33.0
        self.repo.create_scheme("Standard")
        self.repo.reset_to_default()
        self.repo.load()
        self.assertEqual(self.repo.scheme_names, ["ff", "Standard"])
        self.assertEqual(self.repo.active_scheme["Name"], "Standard")
        self.assertEqual(self.repo.active_scheme["GameControls"], ready_made)
        self.assertEqual(self.repo.schemes[0]["GameControls"][0]["X"], 33.0)

    def test_reset_never_puts_free_fire_keys_into_another_game(self) -> None:
        self.repo.open_game(LIEN_QUAN)
        for name in ("Rừng", "Mid"):
            self.repo.create_scheme(name)
            self.repo.active_scheme["GameControls"].append(make_default_control("Tap", 22.0, 40.0))
        self.repo.reset_to_default()
        self.repo.load()
        self.assertEqual([(s["Name"], len(s["GameControls"])) for s in self.repo.schemes], [("Standard", 0), ("Rừng", 1), ("Mid", 0)])
        self.repo.open_game(FREE_FIRE)
        self.repo.active_scheme["GameControls"].clear()
        self.repo.reset_to_default()
        self.assertTrue(self.repo.active_scheme["GameControls"])

    def test_a_damaged_file_never_leaves_another_games_keys_behind(self) -> None:
        for broken in ("{", "[]", "{}", '{"ControlSchemes": null}', "\udcff"):
            (self.folder / f"{LIEN_QUAN}.cfg").write_text(broken, encoding="utf-8", errors="surrogateescape")
            self.repo.open_game(FREE_FIRE)
            with self.assertLogs("bs5.cfg_schema", "ERROR"):
                self.repo.open_game(LIEN_QUAN)
            self.assertEqual([s["GameControls"] for s in self.repo.schemes], [[]], broken)


class _MirrorCase(unittest.TestCase):
    """The main window with a phone, held sideways, that says which app is in front."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)
        phone, self.view = MagicMock(), MagicMock()
        phone.list_devices.return_value = [AndroidDevice("SER1", "device", "Galaxy")]

        def open_view(serial, parent_hwnd, on_event, *settings):
            self.emit = on_event
            return self.view

        phone.open_view.side_effect = open_view
        self.touch = MagicMock(is_ready=True)
        manager = ImapManager(ConfigRepository(self.folder / f"{FREE_FIRE}.cfg", _PRESET))
        self.win = BlueStacksMainWindow(manager, phone_client=phone, touch_adapter=self.touch)
        self.addCleanup(self._destroy)
        self.win._spawn_worker = lambda fn: (fn(), MagicMock())[1]
        self.repo = manager.repo
        self.win.refresh_devices()
        self.win.start_stream()
        self.emit(ViewEvent("size", (2400, 1080, 440)))
        self.emit(ViewEvent("shown"))
        self.win._on_touch_status(TouchStatus("ready"))

    def _destroy(self) -> None:
        self.win.close()
        _APP.processEvents()
        shiboken6.delete(self.win)

    def _open_app(self, package: str) -> None:
        self.emit(ViewEvent("app", package))

    def _controls(self) -> list:
        return self.repo.active_scheme["GameControls"]

    def _ask(self, button: QPushButton, reply, kind: type = NamePrompt) -> None:
        """Press the button and let `reply` use the question that comes up."""
        seen = []

        def use() -> None:
            prompt = _APP.activeModalWidget()
            seen.append(prompt)
            try:
                self.assertIsInstance(prompt, kind)
                reply(prompt)
            finally:
                if prompt is not None and prompt.isVisible():
                    prompt.reject()  # never leave the test waiting

        QTimer.singleShot(0, use)
        button.click()
        self.assertEqual(len(seen), 1)


class PhoneAppTests(_MirrorCase):
    def test_keys_show_and_work_only_in_a_game_that_has_them(self) -> None:
        manager, overlay = self.win.manager, self.win.viewport.overlay
        for app, plays in ((FREE_FIRE, True), (HOME, False), (LIEN_QUAN, False), (FREE_FIRE_VN, True)):
            self._open_app(app)
            self.assertEqual(manager.effective_controls_enabled, plays, app)
            self.assertEqual(overlay.has_visible_content(), plays, app)
            self.assertEqual(self.win._pcm_engine._geometry.can_play_keys, plays, app)
            self.assertEqual(manager.is_key_mapped("W"), plays, app)
        self.assertTrue(manager.game_controls_enabled, "the user's own switch is left alone")

    def test_right_click_is_back_on_a_sideways_home_screen(self) -> None:
        self._open_app(HOME)
        pos = QPointF(10, 10)
        right = Qt.MouseButton.RightButton
        self.win._preview_widget.mousePressEvent(
            QMouseEvent(QEvent.Type.MouseButtonPress, pos, pos, right, right, Qt.KeyboardModifier.NoModifier)
        )
        self.touch.send_key.assert_called_once_with(KEYCODE_BACK)

    def test_keys_held_while_the_game_goes_away_are_let_go(self) -> None:
        self._open_app(FREE_FIRE)
        with patch.object(self.win._pcm_engine, "clear_all_inputs") as cleared:
            self._open_app(HOME)
        cleared.assert_called()
        with patch.object(self.win.manager, "release_all_active") as released:
            self._open_app(HOME)  # the same app again changes nothing
        released.assert_not_called()

    def test_keys_made_in_a_game_belong_to_it(self) -> None:
        self._open_app(LIEN_QUAN)
        self.win.open_controls_editor()
        self.win.viewport.editor_canvas.spawn_control("Tap", 30.0, 40.0)
        self._controls()[0]["Key"] = "Q"
        self.win.editor_panel.btn_save.click()
        self.win.editor_panel.btn_close.click()
        self.assertTrue(self.win.manager.effective_controls_enabled, "ready to play at once")
        self.assertTrue(self.win._pcm_engine._geometry.can_play_keys)
        self._open_app(FREE_FIRE)
        self.assertGreater(len(self._controls()), 1)
        self._open_app(LIEN_QUAN)
        self.assertEqual([c["Key"] for c in self._controls()], ["Q"])
        self.assertEqual({p.name for p in self.folder.glob("com.*")}, {f"{LIEN_QUAN}.cfg"})

    def test_an_open_editor_follows_the_phone_until_something_is_changed(self) -> None:
        panel, canvas = self.win.editor_panel, self.win.viewport.editor_canvas
        self._open_app(HOME)
        self.win.open_controls_editor()
        self.assertEqual(canvas._controls(), [], "no keys over the phone's home screen")
        self._open_app(FREE_FIRE)
        canvas._selected_ctrl = canvas._controls()[0]
        self._open_app(LIEN_QUAN)
        self.assertEqual((canvas._controls(), canvas._selected_ctrl), ([], None))
        canvas.spawn_control("Tap", 30.0, 40.0)
        self._open_app(HOME)
        self.assertEqual((self.repo.game, len(canvas._controls())), (LIEN_QUAN, 1), "a change is never thrown away")
        panel.btn_save.click()
        panel.btn_close.click()
        self.assertEqual((self.repo.game, self._controls()), (HOME, []))
        self._open_app(LIEN_QUAN)
        self.assertEqual(len(self._controls()), 1)

    def test_without_a_phone_the_editor_has_free_fire_again(self) -> None:
        self._open_app(LIEN_QUAN)
        self.win.btn_start_stream.click()
        self.assertEqual(self.repo.game, FREE_FIRE)
        self.win.start_stream()
        self._open_app(LIEN_QUAN)
        self.assertEqual(self.repo.game, LIEN_QUAN, "the next mirror says it anew")

    def test_unplugging_in_the_middle_of_a_change_keeps_it(self) -> None:
        self._open_app(LIEN_QUAN)
        self.win.open_controls_editor()
        self.win.viewport.editor_canvas.spawn_control("Tap", 30.0, 40.0)
        self.emit(ViewEvent("ended", 2, ""))
        self.assertEqual((self.repo.game, len(self._controls())), (LIEN_QUAN, 1))
        self.win.editor_panel.btn_save.click()
        self.win.editor_panel.btn_close.click()
        self.assertEqual(self.repo.game, FREE_FIRE)
        self.assertTrue((self.folder / f"{LIEN_QUAN}.cfg").exists())


class EditorBoxTests(_MirrorCase):
    """Reset, deleting the only keymap and help speak through the app's own dark box."""

    def setUp(self) -> None:
        super().setUp()
        self._open_app(FREE_FIRE)
        self.win.open_controls_editor()
        self.panel = self.win.editor_panel

    def _check_look(self, prompt) -> None:
        self.assertEqual(prompt.geometry(), self.win.geometry(), "dims the whole app")
        text, x = prompt.findChild(QLabel), prompt.btn_x
        self.assertGreaterEqual(text.height(), text.heightForWidth(text.width()), "no words are cut off")
        self.assertIs(prompt.childAt(x.mapTo(prompt, x.rect().center())), x, "nothing lies over the X")
        image = prompt.grab().toImage()
        at = text.mapTo(prompt, QPoint(-8, text.height() // 2)) * image.devicePixelRatio()
        self.assertEqual(image.pixelColor(at).name().upper(), UiColors.PRIMARY_70)

    def test_the_reset_question_names_what_it_does(self) -> None:
        for app, words in ((FREE_FIRE, "mặc định của Free Fire"), (LIEN_QUAN, "xóa hết phím")):
            self._open_app(app)

            def reply(prompt: ResetPrompt) -> None:
                self.assertIn(words, prompt.findChild(QLabel).text())
                self._check_look(prompt)

            self._ask(self.panel.btn_reset, reply, ResetPrompt)

    def test_only_the_red_button_resets(self) -> None:
        ready_made = json.loads(json.dumps(self._controls()))
        self._controls()[0]["X"] = 11.0
        for leave in (lambda prompt: prompt.btn_cancel.click(), lambda prompt: prompt.btn_x.click(),
                      lambda prompt: QTest.keyClick(prompt, Qt.Key.Key_Escape),
                      lambda prompt: QTest.keyClick(prompt, Qt.Key.Key_Return)):
            self._ask(self.panel.btn_reset, leave, ResetPrompt)
            self.assertEqual(self._controls()[0]["X"], 11.0)
        self._ask(self.panel.btn_reset, lambda prompt: prompt.btn_reset.click(), ResetPrompt)
        self.assertEqual(self._controls(), ready_made)

    def test_another_game_opened_meanwhile_is_not_reset(self) -> None:
        self._open_app(LIEN_QUAN)
        self._controls().append(make_default_control("Tap", 22.0, 40.0))
        self.repo.save()
        self._open_app(FREE_FIRE)

        def reply(prompt: ResetPrompt) -> None:
            self._open_app(LIEN_QUAN)
            prompt.btn_reset.click()

        self._ask(self.panel.btn_reset, reply, ResetPrompt)
        self.assertEqual((self.repo.game, len(self._controls())), (LIEN_QUAN, 1))

    def test_the_only_keymap_stays_and_a_second_one_goes_without_a_question(self) -> None:
        def reply(prompt: NoticePrompt) -> None:
            self._check_look(prompt)
            QTest.keyClick(prompt, Qt.Key.Key_Return)
            self.assertFalse(prompt.isVisible(), "Enter closes it")

        self._ask(self.panel.btn_del, reply, NoticePrompt)
        self.assertEqual(self.repo.scheme_names, ["ff"])
        self.repo.create_scheme("Hai")
        self.panel.btn_del.click()
        self.assertEqual(self.repo.scheme_names, ["ff"])

    def test_help(self) -> None:
        def reply(prompt: NoticePrompt) -> None:
            self._check_look(prompt)
            prompt.btn_ok.click()
            self.assertFalse(prompt.isVisible())

        self._ask(self.panel.btn_help, reply, NoticePrompt)


class RenameKeymapTests(_MirrorCase):
    """The pencil in the editor renames the selected keymap; it never adds one."""

    def setUp(self) -> None:
        super().setUp()
        self._open_app(FREE_FIRE)
        self.repo.create_scheme("Hai", copy_from_index=0)
        self.repo.create_scheme("Ba")
        self.repo.select_scheme(1)
        self.win.open_controls_editor()
        self.panel = self.win.editor_panel

    @staticmethod
    def _type(answer: str, leave=lambda prompt: QTest.keyClick(prompt.edit, Qt.Key.Key_Return)):
        def reply(prompt: NamePrompt) -> None:
            prompt.edit.insert(answer)  # over the old name, which starts out selected
            leave(prompt)

        return reply

    def _rename(self, answer: str) -> None:
        self._ask(self.panel.btn_rename, self._type(answer))

    def _saved(self) -> ConfigRepository:
        return ConfigRepository(self.folder / f"{FREE_FIRE}.cfg", _PRESET)

    def _listed(self) -> list:
        return [self.panel.cmb_scheme.itemText(i) for i in range(self.panel.cmb_scheme.count())]

    def test_only_the_selected_name_changes_and_it_is_saved_at_once(self) -> None:
        keys = json.dumps(self._controls())
        self._rename("  Leo rank  ")
        for repo in (self.repo, self._saved()):
            self.assertEqual((repo.scheme_names, repo.active_scheme_index), (["ff", "Leo rank", "Ba"], 1))
            self.assertEqual(json.dumps(repo.active_scheme["GameControls"]), keys)
        self.assertEqual((self._listed(), self.panel.cmb_scheme.currentText()), (["ff", "Leo rank", "Ba"], "Leo rank"))
        self.assertFalse(self.panel.has_changes)

    def test_the_question_looks_like_the_apps_own(self) -> None:
        def look(prompt: NamePrompt) -> None:
            self.assertEqual(prompt.geometry(), self.win.geometry(), "dims the whole app")
            self.assertEqual((prompt.edit.text(), prompt.edit.selectedText()), ("Hai", "Hai"))
            words = [w.text() for w in (*prompt.findChildren(QLabel), *prompt.findChildren(QPushButton)) if w.text()]
            self.assertEqual(words, ["Tên keymap", "Đổi tên", "Hủy"])
            x = prompt.btn_x
            self.assertIs(prompt.childAt(x.mapTo(prompt, x.rect().center())), x, "nothing lies over the X")
            image = prompt.grab().toImage()
            for widget, colour in ((prompt.edit, UiColors.PRIMARY_90), (prompt.btn_cancel, UiColors.PRIMARY_50)):
                at = widget.mapTo(prompt, QPoint(widget.width() - 6, widget.height() // 2)) * image.devicePixelRatio()
                self.assertEqual(image.pixelColor(at).name().upper(), colour)

        self._ask(self.panel.btn_rename, look)

    def test_backing_out_an_empty_name_or_the_same_name_change_nothing(self) -> None:
        for leave in (lambda prompt: prompt.btn_cancel.click(), lambda prompt: prompt.btn_x.click(),
                      lambda prompt: QTest.keyClick(prompt.edit, Qt.Key.Key_Escape)):
            self._ask(self.panel.btn_rename, self._type("Khác", leave))
            self.assertEqual(self.repo.scheme_names, ["ff", "Hai", "Ba"])

        def nothing(prompt: NamePrompt) -> None:
            for blank in ("", "   "):
                prompt.edit.setText(blank)
                QTest.keyClick(prompt.edit, Qt.Key.Key_Return)
                self.assertTrue(prompt.isVisible() and not prompt.btn_ok.isEnabled())

        self._ask(self.panel.btn_rename, nothing)
        self._rename("Hai")
        self.assertEqual(self.repo.scheme_names, ["ff", "Hai", "Ba"])

    def test_copying_asks_the_same_way(self) -> None:
        def reply(prompt: NamePrompt) -> None:
            self.assertEqual((prompt.windowTitle(), prompt.edit.text()), ("Sao chép keymap", "Hai Copy"))
            prompt.btn_ok.click()

        self._ask(self.panel.btn_copy, lambda prompt: None)
        self.assertEqual(self.repo.scheme_names, ["ff", "Hai", "Ba"])
        self._ask(self.panel.btn_copy, reply)
        self.assertEqual((self._saved().scheme_names, self._saved().active_scheme_index), (["ff", "Hai", "Ba", "Hai Copy"], 3))
        self.assertEqual(self.repo.schemes[3]["GameControls"], self.repo.schemes[1]["GameControls"])

    def test_among_other_changes_it_waits_for_save_like_them(self) -> None:
        for answer, name in ((SavePrompt.DISCARDED, "Hai"), (QDialog.DialogCode.Accepted, "Mới")):
            self.win.open_controls_editor()
            before = len(self._controls())
            self.win.viewport.editor_canvas.spawn_control("Tap", 30.0, 40.0)
            self._rename("Mới")
            self.assertEqual((self._saved().active_scheme["Name"], self.panel.cmb_scheme.currentText()), ("Hai", "Mới"))
            with patch.object(SavePrompt, "exec", return_value=answer):
                self.panel.btn_close.click()
            kept = answer == QDialog.DialogCode.Accepted
            for repo in (self.repo, self._saved()):
                self.assertEqual((repo.active_scheme["Name"], len(repo.active_scheme["GameControls"])), (name, before + kept))

    def test_a_later_change_thrown_away_keeps_the_new_name(self) -> None:
        self._rename("Mới")
        self.win.viewport.editor_canvas.spawn_control("Tap", 30.0, 40.0)
        with patch.object(SavePrompt, "exec", return_value=SavePrompt.DISCARDED):
            self.panel.btn_close.click()
        self.assertEqual(self.repo.scheme_names, ["ff", "Mới", "Ba"])

    def test_another_game_opened_meanwhile_is_not_renamed(self) -> None:
        def reply(prompt: NamePrompt) -> None:
            self._open_app(LIEN_QUAN)
            self._type("Mới")(prompt)

        self._ask(self.panel.btn_rename, reply)
        self.assertEqual((self.repo.game, self.repo.scheme_names), (LIEN_QUAN, ["Standard"]))
        self.assertEqual(self._saved().scheme_names, ["ff", "Hai", "Ba"])
        self.assertFalse((self.folder / f"{LIEN_QUAN}.cfg").exists())


class PhoneTypingTests(_MirrorCase):
    def setUp(self) -> None:
        super().setUp()
        self._open_app(HOME)
        self.touch.reset_mock()

    def _press(self, key=Qt.Key.Key_unknown, text: str = "", mods=Qt.KeyboardModifier.NoModifier, *, repeat=False) -> None:
        """A key press where the phone picture's own area has the keyboard."""
        QApplication.sendEvent(self.win.viewport, QKeyEvent(QEvent.Type.KeyPress, key, mods, text, repeat))

    def _sent(self) -> list:
        """Everything the phone was sent, in order."""
        names = {"send_text": "text", "send_key": "key"}
        return [(names[c[0]], *c.args, *c.kwargs.values()) for c in self.touch.method_calls if c[0] in names]

    def test_letters_and_editing_keys_reach_the_phone(self) -> None:
        for key, text in ((Qt.Key.Key_H, "H"), (Qt.Key.Key_I, "i"), (Qt.Key.Key_Space, " "), (Qt.Key.Key_At, "@")):
            self._press(key, text)
        self._press(Qt.Key.Key_Return, "\r")
        self._press(Qt.Key.Key_Tab, "\t")
        self._press(Qt.Key.Key_Backspace, "\b", repeat=True)
        self._press(Qt.Key.Key_Left, mods=Qt.KeyboardModifier.ShiftModifier)
        self._press(Qt.Key.Key_A, "\x01", Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(
            self._sent(),
            [("text", "H"), ("text", "i"), ("text", " "), ("text", "@"), ("key", 66, 0), ("key", 61, 0), ("key", 67, 0),
             ("key", 21, META_SHIFT), ("key", 29, META_CTRL)],
        )  # fmt: skip

    def test_other_shortcuts_type_nothing(self) -> None:
        self._press(Qt.Key.Key_C, "\x03", Qt.KeyboardModifier.ControlModifier)
        self._press(Qt.Key.Key_F, "f", Qt.KeyboardModifier.AltModifier)
        self._press(Qt.Key.Key_Shift, "", Qt.KeyboardModifier.ShiftModifier)
        self._press(Qt.Key.Key_F5)
        self.assertEqual(self._sent(), [])
        both = Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.ControlModifier  # AltGr
        self._press(Qt.Key.Key_At, "@", both)
        self.assertEqual(self._sent(), [("text", "@")])

    def test_vietnamese_as_unikey_writes_it(self) -> None:
        for letter in "thuong":
            self._press(text=letter)
        for _ in range(4):
            self._press(Qt.Key.Key_Backspace, "\b")
        for letter in "ương":
            self._press(text=letter)
        self._press(Qt.Key.Key_Space, " ")
        self.assertEqual(self._sent(), [("text", c) for c in "thuong"] + [("key", 67, 0)] * 4, "still gathering")
        QTest.qWait(60)
        self._press(text="n")
        self.assertEqual(self._sent()[10:], [("text", "ương "), ("text", "n")])
        # A key right behind the letters must not get ahead of them.
        self._press(text="ế")
        self._press(Qt.Key.Key_Return, "\r")
        self.assertEqual(self._sent()[12:], [("text", "ế"), ("key", 66, 0)])

    def test_windows_own_vietnamese_keyboard(self) -> None:
        event = QInputMethodEvent()
        event.setCommitString("tiếng")
        QApplication.sendEvent(self.win.viewport, event)
        QTest.qWait(60)
        self.assertEqual(self._sent(), [("text", "tiếng")])

    def test_ctrl_v_pastes_what_was_copied_on_the_pc(self) -> None:
        with patch("bs5.ui.phone_typing.QApplication.clipboard") as clipboard:
            for copied in ("abc\nxyz", ""):
                clipboard.return_value.text.return_value = copied
                self._press(Qt.Key.Key_V, "\x16", Qt.KeyboardModifier.ControlModifier)
                self._press(Qt.Key.Key_V, "\x16", Qt.KeyboardModifier.ControlModifier, repeat=True)
        self.assertEqual(self._sent(), [("text", "abc\nxyz", True)])

    def test_keys_play_in_a_game_and_type_once_its_switch_is_off(self) -> None:
        self._open_app(FREE_FIRE)
        self._press(Qt.Key.Key_W, "w")
        self.assertEqual(self._sent(), [])
        self.win.manager.set_game_controls_enabled(False)
        self._press(Qt.Key.Key_W, "w")
        self.assertEqual(self._sent(), [("text", "w")])

    def test_a_text_box_in_a_game_pauses_its_keymap_until_it_closes(self) -> None:
        manager, overlay = self.win.manager, self.win.viewport.overlay
        self._open_app(FREE_FIRE)
        for _ in range(2):
            with patch.object(self.win._pcm_engine, "clear_all_inputs") as let_go:
                self.emit(ViewEvent("keyboard", True))
            let_go.assert_called()
            self.assertFalse(manager.effective_controls_enabled or overlay.has_visible_content())
            self.assertFalse(self.win._pcm_engine._geometry.can_play_keys)
            self.touch.reset_mock()
            self._press(Qt.Key.Key_W, "w")
            self.assertEqual(self._sent(), [("text", "w")])
            self.emit(ViewEvent("keyboard", False))
            self.assertTrue(manager.effective_controls_enabled and overlay.has_visible_content())
            self.assertTrue(self.win._pcm_engine._geometry.can_play_keys)
            self._press(Qt.Key.Key_W, "w")
            self.assertEqual(self._sent(), [("text", "w")], "a game key again")
        self.assertTrue(manager.game_controls_enabled, "the user's own switch is left alone")

    def test_a_key_held_since_before_the_text_box_writes_nothing(self) -> None:
        self._open_app(FREE_FIRE)
        self._press(Qt.Key.Key_W, "w")
        self.emit(ViewEvent("keyboard", True))
        self._press(Qt.Key.Key_W, "w", repeat=True)
        self.assertEqual(self._sent(), [])
        self._press(Qt.Key.Key_W, "w")
        self._press(Qt.Key.Key_W, "w", repeat=True)
        self.assertEqual(self._sent(), [("text", "w")] * 2)

    def test_the_phones_keyboard_never_lifts_a_finger_in_an_app_without_keys(self) -> None:
        with patch.object(self.win.manager, "release_all_active") as released:
            self.emit(ViewEvent("keyboard", True))
            self.emit(ViewEvent("keyboard", False))
        released.assert_not_called()

    def test_a_mirror_that_ends_with_a_text_box_open_does_not_pause_the_next_one(self) -> None:
        self._open_app(FREE_FIRE)
        self.emit(ViewEvent("keyboard", True))
        self.win.btn_start_stream.click()
        self.win.start_stream()
        self.emit(ViewEvent("size", (2400, 1080, 440)))
        self.win._on_touch_status(TouchStatus("ready"))
        self._open_app(FREE_FIRE)
        self.assertTrue(self.win.manager.effective_controls_enabled)

    def test_nothing_is_typed_behind_the_editor_the_settings_or_without_a_phone(self) -> None:
        self.win.open_controls_editor()
        self._press(Qt.Key.Key_B, "b")
        self.win.editor_panel.btn_close.click()
        self.win.btn_device_settings.click()
        self._press(Qt.Key.Key_B, "b")
        self.win.settings_page.btn_close.click()
        self.touch.is_ready = False
        self._press(Qt.Key.Key_B, "b")
        self.touch.is_ready = True
        self.win.btn_start_stream.click()
        self._press(Qt.Key.Key_B, "b")
        self.assertEqual(self._sent(), [])
        self.assertFalse(self.win._can_type_on_phone())


if __name__ == "__main__":
    unittest.main()
