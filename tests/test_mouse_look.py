"""Tests for 1:1 Free Fire mobile mouse-look, touch pacing, Raw Input, and UI."""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import tempfile
import threading
import time
import unittest
import zipfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QImage, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QSlider

from bs5.core.batkey_pan import BatkeyPanCamera
from bs5.core.cfg_schema import (
    PAN_DEFAULT_SX,
    PAN_DEFAULT_SY,
    PAN_DEFAULT_X,
    PAN_DEFAULT_Y,
    ConfigRepository,
    get_pan_look_params,
    is_quick_tap,
    make_default_control,
    set_pan_look_params,
)
from bs5.core.manager import ImapManager
from bs5.core.pcm_engine import (
    DEFAULT_SENSITIVITY_X,
    DEFAULT_SENSITIVITY_Y,
    PcmLookConfig,
    PcmLookEngine,
    look_from_pan_cfg,
    pcm_motion_joystick,
    validate_pcm_look,
)
from bs5.core.raw_input import (
    MOUSE_MOVE_ABSOLUTE,
    MOUSE_VIRTUAL_DESKTOP,
    RawMouseDeltaTracker,
)
from bs5.core.k7xd_pan import K7xdPanCamera
from bs5.core.spline import PcmPoint
from bs5.core.touch_bridge import NullTouchAdapter
from bs5.core.touch_geometry import TouchGeometry, map_normalized_point
from bs5.core.viewer_touch_session import (
    JOYSTICK_ID,
    KEY_FRAME_MS,
    KEY_TAP_MS,
    LOOK_ID,
    MAPPED_BUTTON_BASE_ID,
    MAX_SLOTS,
    PRESS_BACKLOG_LIMIT,
    ViewerTouchSession,
)
from bs5.ui.control_settings_dialog import ControlSettingsDialog
from bs5.ui.controls_editor import ControlsEditorCanvas, ControlsEditorPanel
from bs5.ui.game_controls_popup import GameControlsPopup
from bs5.ui.main_window import BlueStacksMainWindow
from bs5.ui.native_preview import NativePreviewWidget
from bs5.ui.overlay_window import KeymapOverlayWidget

_APP = QApplication.instance() or QApplication([])
_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


class _RecordingBridge:
    def __init__(self, *, ready: bool = True, input_generation: int = 1, ack_delay_s: float = 0.0) -> None:
        self.is_ready = ready
        self._input_generation = input_generation
        self.ack_delay_s = ack_delay_s
        self.ack_gate: threading.Event | None = None
        self.sent_batches: list[dict] = []
        self.sent_frames: list[dict] = []
        self.release_all_calls = 0
        self.lock = threading.Lock()
        self._contacts: set[int] = set()
        self.session = None

    @property
    def input_generation(self) -> int:
        return self._input_generation

    @property
    def generation(self) -> int:
        return self._input_generation

    def attach_viewer_session(self, session) -> None:
        self.session = session

    def advance_generation(self, ready: bool = True) -> int:
        with self.lock:
            self._input_generation += 1
            self.is_ready = ready
            self._contacts.clear()
            return self._input_generation

    def held_contacts(self) -> set[int]:
        with self.lock:
            return set(self._contacts)

    def release_all(self) -> None:
        with self.lock:
            self.release_all_calls += 1
            self._contacts.clear()

    def send_touch_frames(
        self,
        points,
        *,
        lead_in=None,
        wait_for_receipt=True,
        can_send=None,
        expected_generation=None,
    ) -> bool:
        if expected_generation is not None and expected_generation != self._input_generation:
            return False
        if can_send is not None and (lead_in or any(p.get("action") != "up" for p in points)):
            if not can_send():
                return False
        if self.ack_gate is not None:
            self.ack_gate.wait(timeout=2.0)
        if self.ack_delay_s > 0.0:
            time.sleep(self.ack_delay_s)
        ts_ns = time.perf_counter_ns()
        with self.lock:
            self.sent_batches.append(
                {
                    "ts_ns": ts_ns,
                    "lead_in": [dict(x) for x in lead_in] if lead_in else None,
                    "points": [dict(x) for x in points],
                    "wait_for_receipt": bool(wait_for_receipt),
                    "generation": expected_generation,
                }
            )
            if lead_in:
                for p in lead_in:
                    cp = dict(p)
                    self.sent_frames.append({"ts_ns": ts_ns, **cp})
                    if p["action"] == "up":
                        self._contacts.discard(p["pointerId"])
                    elif p["action"] == "down":
                        self._contacts.add(p["pointerId"])
            for p in points:
                cp = dict(p)
                self.sent_frames.append({"ts_ns": ts_ns, **cp})
                if p["action"] == "down":
                    self._contacts.add(p["pointerId"])
                elif p["action"] == "up":
                    self._contacts.discard(p["pointerId"])
        return True


def _wait_until(predicate, timeout_s: float = 2.5, msg: str = "condition timed out") -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.002)
    raise AssertionError(msg)


class ViewerTouchSessionTests(unittest.TestCase):
    def test_touch_capacity_and_grouped_release(self) -> None:
        bridge = _RecordingBridge()
        session = ViewerTouchSession(bridge, start_writer=True)
        try:
            gen = session.input_generation
            points = [(10 + i, (0.5, 0.5)) for i in range(MAX_SLOTS)]
            session.enqueue_mapped_buttons(points, True, gen)
            _wait_until(lambda: len(bridge.held_contacts()) == MAX_SLOTS, msg="not every touch is held")
            self.assertFalse(session.enqueue(100, "down", (0.5, 0.5), gen))
            session.enqueue_mapped_buttons(points, False, gen)
            _wait_until(lambda: len(bridge.held_contacts()) == 0, msg="grouped release left contacts")
        finally:
            session.stop()

    def test_unlocking_during_a_lift_does_not_tap_the_game(self) -> None:
        bridge = _RecordingBridge()
        session = ViewerTouchSession(bridge, start_writer=True)
        try:
            gen = session.input_generation
            self.assertTrue(session.send_contact(LOOK_ID, "down", (0.775, 0.50), wait_for_receipt=True, expected_generation=gen))
            before = len(bridge.sent_frames)
            bridge.ack_gate = threading.Event()  # the lift is on its way, the new touch still waits behind it
            for action, point in (("up", (0.85, 0.50)), ("down", (0.775, 0.50)), ("move", (0.80, 0.50))):
                self.assertTrue(session.enqueue(LOOK_ID, action, point, gen))
            started = time.monotonic()
            self.assertTrue(session.send_contact(LOOK_ID, "up", (0.80, 0.50), wait_for_receipt=True, expected_generation=gen))
            self.assertLess(time.monotonic() - started, 1.0)
            bridge.ack_gate.set()
            _wait_until(lambda: LOOK_ID not in bridge.held_contacts(), msg="the lift was dropped")
            time.sleep(0.04)
            self.assertEqual([f["action"] for f in bridge.sent_frames[before:]], ["up"])

            # The camera finger can be put down again straight away.
            self.assertTrue(session.enqueue(LOOK_ID, "down", (0.775, 0.50), gen))
            _wait_until(lambda: LOOK_ID in bridge.held_contacts(), msg="camera finger did not touch again")
        finally:
            session.stop()

    def test_a_far_camera_move_goes_out_whole_and_waiting_ones_become_the_newest(self) -> None:
        bridge = _RecordingBridge()
        session = ViewerTouchSession(bridge, start_writer=False)
        gen = session.input_generation
        for action, points in (("down", (0.7,)), ("move", (0.71, 1.0 / 3.0, -2.0 / 3.0))):
            for x in points:
                self.assertTrue(session.enqueue(LOOK_ID, action, (x, 0.5), gen))
        while (step := session._try_dequeue())[0]:
            self.assertTrue(session._send_batch(step[1], step[3], step[4]))
        self.assertEqual(
            [(f["action"], f["normalizedX"]) for f in bridge.sent_frames], [("down", 0.7), ("move", -2.0 / 3.0)]
        )

    def test_bs5_joystick_pacing_and_concurrent_look(self) -> None:
        clamped = pcm_motion_joystick(0.95, 0.95, 0.20, 16.0 / 9.0, 1, 1)
        self.assertLessEqual(clamped[0], 1.0)
        self.assertLessEqual(clamped[1], 1.0)

        bridge = _RecordingBridge(ack_delay_s=0.004)
        session = ViewerTouchSession(bridge, start_writer=True)
        try:
            gen = session.input_generation
            aspect = 16.0 / 9.0
            session.set_display_metrics(turns=1, aspect=aspect)
            self.assertTrue(session.send_contact(LOOK_ID, "down", (0.70, 0.50), wait_for_receipt=True, expected_generation=gen))
            before = len(bridge.sent_frames)
            self.assertTrue(session.enqueue(LOOK_ID, "move", (0.90, 0.50), gen))
            self.assertTrue(session.enqueue(JOYSTICK_ID, "down", (0.20, 0.70), gen))
            self.assertTrue(session.enqueue(JOYSTICK_ID, "move", (0.20, 0.83), gen))
            _wait_until(
                lambda: any(
                    f["pointerId"] == JOYSTICK_ID and f["action"] == "move" and abs(f["normalizedY"] - 0.83) < 1e-6
                    for f in bridge.sent_frames[before:]
                )
                and any(
                    f["pointerId"] == LOOK_ID and f["action"] == "move" and abs(f["normalizedX"] - 0.90) < 1e-6
                    for f in bridge.sent_frames[before:]
                ),
                msg="concurrent look and joystick did not complete",
            )
            frames = bridge.sent_frames[before:]
            joy_moves = [f for f in frames if f["pointerId"] == JOYSTICK_ID and f["action"] == "move"]
            self.assertGreaterEqual(len(joy_moves), 5)
            look_end_idx = next(i for i, f in enumerate(frames) if f["pointerId"] == LOOK_ID)
            self.assertLess(look_end_idx, frames.index(joy_moves[0]), "the camera does not wait for the joystick")

            before_up = len(bridge.sent_frames)
            self.assertTrue(session.enqueue(LOOK_ID, "move", (0.65, 0.50), gen))
            self.assertTrue(session.enqueue(JOYSTICK_ID, "up", (0.20, 0.83), gen))
            _wait_until(lambda: JOYSTICK_ID not in bridge.held_contacts(), msg="joystick up left contact")
            up_frames = bridge.sent_frames[before_up:]
            self.assertNotIn("move", [f["action"] for f in up_frames if f["pointerId"] == JOYSTICK_ID])
        finally:
            session.stop()


class PcmLookEngine1To1Tests(unittest.TestCase):
    def _make_engine(self, *, turns: int = 1, sx: float = 0.71, sy: float = 0.57):
        bridge = _RecordingBridge()
        session = ViewerTouchSession(bridge, start_writer=True)
        events: list[bool] = []
        engine = PcmLookEngine(
            session,
            on_cursor_hidden_changed=events.append,
            start_threads=False,
        )
        engine.update_geometry(
            main_hwnd=100,
            preview_hwnd=200,
            preview_origin_x=10,
            preview_origin_y=20,
            preview_width=1600,
            preview_height=900,
            video_width=1920,
            video_height=1080,
            turns=turns,
            can_capture_look=True,
            can_play_keys=True,
            stream_handle=1,
        )
        engine.update_scheme(
            {
                "Name": "Test",
                "GameControls": [
                    {
                        "Type": "Pan",
                        "X": 75.38,
                        "Y": 55.26,
                        "Sensitivity": sx,
                        "SensitivityY": sy,
                        "KeyStartStop": "LeftCtrl",
                    },
                    {"Type": "Dpad", "X": 15.0, "Y": 75.0, "XRadius": 8.0},
                    {"Type": "Tap", "X": 88.0, "Y": 78.0, "Key": "MouseLButton"},
                ],
            }
        )
        return engine, session, bridge, events

    def test_hide_touches_center_immediately_clips_1x1_and_feed_pans_and_unhides(self) -> None:
        engine, session, bridge, events = self._make_engine(turns=0)
        clips: list[tuple[int, int, int, int]] = []
        unclips: list[bool] = []
        try:
            with (
                patch("bs5.core.pcm_engine.hide_win32_cursor"),
                patch("bs5.core.pcm_engine._set_cursor_pos", return_value=True),
                patch("bs5.core.pcm_engine._get_cursor_pos", return_value=(810, 470)),
                patch("bs5.core.pcm_engine.clip_cursor_rect", side_effect=lambda l, t, r, b: clips.append((l, t, r, b)) or True),
                patch("bs5.core.pcm_engine.release_cursor_clip", side_effect=lambda: unclips.append(True)),
            ):
                self.assertTrue(engine.set_pcm_cursor_hidden(True))
                self.assertEqual(clips, [(810, 470, 811, 471)])
                self.assertEqual(events, [True])

                _wait_until(lambda: LOOK_ID in bridge.held_contacts(), msg="pan down not sent on hide")
                down_frame = next(f for f in bridge.sent_frames if f["pointerId"] == LOOK_ID and f["action"] == "down")
                self.assertAlmostEqual(down_frame["normalizedX"], 0.7538, delta=15 / 1920)
                self.assertAlmostEqual(down_frame["normalizedY"], 0.5526, delta=15 / 1080)

                # Mapped MouseLButton works while cursor is hidden, blocked when unhidden.
                self.assertTrue(engine.handle_mouse_button("MouseLButton", True))
                _wait_until(lambda: MAPPED_BUTTON_BASE_ID in bridge.held_contacts(), msg="fire button not held")
                self.assertTrue(engine.handle_mouse_button("MouseLButton", False))

                # External release of LOOK_ID: the next move touches again.
                session.cancel_pointer(LOOK_ID)
                _wait_until(lambda: LOOK_ID not in bridge.held_contacts(), msg="external release did not lift")
                before_reanchor = len(bridge.sent_frames)
                self.assertTrue(engine.feed_pcm_mouse(12.0, 0.0))
                _wait_until(
                    lambda: any(
                        f["pointerId"] == LOOK_ID and f["action"] == "down"
                        for f in bridge.sent_frames[before_reanchor:]
                    ),
                    msg="the camera finger did not touch again",
                )

                self.assertFalse(engine.set_pcm_cursor_hidden(False))
                self.assertEqual(unclips, [True])
                self.assertEqual(events, [True, False])
                _wait_until(lambda: len(bridge.held_contacts()) == 0, msg="unhide left contacts")
                self.assertFalse(engine.handle_mouse_button("MouseLButton", True))
        finally:
            engine.stop()
            session.stop()

    def test_the_camera_finger_leaves_the_screen_without_ever_being_lifted(self) -> None:
        for turns in (0, 1):
            engine, session, bridge, _events = self._make_engine(turns=turns)

            def look_frames() -> list[dict]:
                with bridge.lock:
                    return [f for f in bridge.sent_frames if f["pointerId"] == LOOK_ID]

            def at(x: float, y: float) -> bool:
                want = map_normalized_point(x, y, turns)
                return any(
                    abs(f["normalizedX"] - want[0]) < 2e-6 and abs(f["normalizedY"] - want[1]) < 2e-6
                    for f in look_frames()[-1:]
                )

            try:
                self.assertTrue(engine.set_pcm_cursor_hidden(True, skip_cursor_ops=True))
                # Out past the right, left, bottom and top edge, straight across the screen each time.
                for dx, dy in ((150.0, 0.0), (-1500.0, 0.0), (150.0, 30.0), (0.0, -60.0)):
                    for _ in range(100):
                        self.assertTrue(engine._move_pcm_pan(session, engine._pcm_look_session_gen, dx, dy))
                        self.assertTrue(engine._flush_pcm_pan(session, engine._pcm_look_session_gen, at_once=True))
                    spot = engine._pan.position
                    self.assertFalse(0.0 <= spot.x <= 1.0 and 0.0 <= spot.y <= 1.0, spot)
                    _wait_until(lambda: at(spot.x, spot.y), msg="the finger was stopped at the edge")
                self.assertEqual([f["action"] for f in look_frames()[:1]], ["down"])
                self.assertEqual({f["action"] for f in look_frames()[1:]}, {"move"})

                # Lifted where it is: an up anywhere else would turn the camera once more.
                engine.set_pcm_cursor_hidden(False, skip_cursor_ops=True)
                _wait_until(lambda: look_frames()[-1]["action"] == "up", msg="unlocking left the finger down")
                self.assertTrue(at(spot.x, spot.y), look_frames()[-1])
            finally:
                engine.stop()
                session.stop()

    def test_the_chosen_camera_counts_from_the_next_lock_and_gets_the_phones_screen(self) -> None:
        engine, session, _bridge, _events = self._make_engine(turns=0)
        try:
            for curve, kind in ((None, K7xdPanCamera), ("batkey", BatkeyPanCamera), ("k7xd", K7xdPanCamera)):
                for width, height, dpi in ((2400, 1080, 440), (1220, 2712, 480), (2400, 1080, 0)):
                    engine.update_geometry(video_width=width, video_height=height, density_dpi=dpi)
                    if curve is not None:
                        engine.set_pan_curve(curve)
                    with patch("bs5.core.k7xd_pan.random.random", return_value=0.25):
                        self.assertTrue(engine.set_pcm_cursor_hidden(True, skip_cursor_ops=True))
                        expected = kind(engine.look_config.center, 0.71, 0.57, width, height, dpi or kind.DEFAULT_DPI)
                    self.assertIs(type(engine._pan), kind)
                    self.assertEqual(session._look_paced, curve == "batkey", "only BATKEY has a pace of its own")
                    engine.set_pan_curve("k7xd" if curve == "batkey" else "batkey")  # not before the next lock
                    self.assertTrue(engine.feed_pcm_mouse(1500.0, 40.0))
                    if kind is K7xdPanCamera:
                        expected.gather(1500.0, 40.0, 1)
                        self.assertTrue(expected.flush())
                    else:
                        expected.move(1500.0, 40.0)
                    self.assertEqual(engine._pan.position, expected.position)
                    engine.set_pcm_cursor_hidden(False, skip_cursor_ops=True)
                    engine.set_pan_curve("k7xd")
        finally:
            engine.stop()
            session.stop()


class RawMouseDeltaTracker1To1Tests(unittest.TestCase):
    def test_relative_and_rdp_absolute_translation_and_bounds_reset(self) -> None:
        tracker = RawMouseDeltaTracker()
        self.assertEqual(tracker.translate_raw(1, 0, 15, -8, 1920, 1080), (15.0, -8.0))

        flags = MOUSE_MOVE_ABSOLUTE | MOUSE_VIRTUAL_DESKTOP
        self.assertEqual(tracker.translate_raw(2, flags, 32768, 32768, 1920, 1080), (0.0, 0.0))
        dx, dy = tracker.translate_raw(2, flags, 32868, 32668, 1920, 1080)
        self.assertAlmostEqual(dx, 100 * 1919.0 / 65535.0, places=4)
        self.assertAlmostEqual(dy, -100 * 1079.0 / 65535.0, places=4)

        # Out-of-range coordinates reset state cleanly.
        self.assertEqual(tracker.translate_raw(2, flags, -1, 100, 1920, 1080), (0.0, 0.0))
        self.assertEqual(tracker.translate_raw(2, flags, 32768, 32768, 1920, 1080), (0.0, 0.0))


class ConfigPresetAndNoRightRegionUiTests(unittest.TestCase):
    def test_defaults_and_presets(self) -> None:
        pan = make_default_control("Pan")
        self.assertNotIn("LookRegionPct", pan)
        self.assertNotIn("PollingMs", pan)
        self.assertEqual(pan["X"], PAN_DEFAULT_X)
        self.assertEqual(pan["Y"], PAN_DEFAULT_Y)
        self.assertEqual(pan["Sensitivity"], PAN_DEFAULT_SX)
        self.assertEqual(pan["SensitivityY"], PAN_DEFAULT_SY)
        self.assertEqual(pan["KeyStartStop"], "LeftCtrl")

        params = get_pan_look_params(pan)
        self.assertNotIn("region_pct", params)
        self.assertEqual(params["x"], PAN_DEFAULT_X)
        self.assertEqual(params["y"], PAN_DEFAULT_Y)

        pan["LookRegionPct"] = 45.0
        pan["PollingMs"] = 2
        pan["FarSwipe"] = 1.25  # a setting of earlier versions
        set_pan_look_params(pan, x=62.5, y=44.25, sx=1.25, sy=0.95)
        self.assertNotIn("LookRegionPct", pan)
        self.assertNotIn("PollingMs", pan)
        self.assertNotIn("FarSwipe", pan)
        self.assertEqual(pan["X"], 62.5)
        self.assertEqual(pan["Y"], 44.25)

        look = look_from_pan_cfg(pan)
        self.assertIsNone(validate_pcm_look(look))
        self.assertAlmostEqual(look.center_x, 0.625, places=4)
        self.assertAlmostEqual(look.center_y, 0.4425, places=4)

        for preset_name in ("ffoke.cfg", "com.dts.freefireth.cfg"):
            data = json.loads((_REPO_ROOT / "presets" / preset_name).read_text(encoding="utf-8-sig"))
            for scheme in data.get("ControlSchemes", []):
                for ctrl in scheme.get("GameControls", []):
                    if ctrl.get("Type") == "Pan":
                        self.assertNotIn("LookRegionPct", ctrl, f"{preset_name} still has LookRegionPct")
                        self.assertNotIn("PollingMs", ctrl, f"{preset_name} still has PollingMs")

    def test_editor_overlay_dialog_and_native_preview_offscreen(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = pathlib.Path(tmp) / "ff.cfg"
            repo = ConfigRepository(user_cfg_path=cfg_path, preset_cfg_path=_REPO_ROOT / "presets" / "ffoke.cfg")
            bridge = NullTouchAdapter()
            manager = ImapManager(repo=repo, bridge=bridge, enable_os_cursor_lock=False)
            canvas = ControlsEditorCanvas(manager)
            canvas.resize(800, 450)
            panel = ControlsEditorPanel(manager, canvas)

            self.assertFalse(hasattr(panel, "txt_region_pct"))

            # Paint canvas and verify Pan has only its key, arrows and delete button (no gear), and can be dragged freely.
            img = QImage(800, 450, QImage.Format.Format_ARGB32)
            canvas.render(img)
            pan_roles = {role for _r, c, role in canvas._hit_boxes if c.get("Type") == "Pan"}
            self.assertEqual(pan_roles, {"main", "delete", "sens_x_up", "sens_x_down", "sens_y_up", "sens_y_down"})
            pan_hit = next((rect, ctrl, role) for rect, ctrl, role in canvas._hit_boxes if ctrl.get("Type") == "Pan" and role == "main")
            start_pt = pan_hit[0].center()
            ev_down = QMouseEvent(
                QMouseEvent.Type.MouseButtonPress,
                start_pt,
                start_pt,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            canvas.mousePressEvent(ev_down)
            target_pt = QPointF(320.0, 180.0)
            ev_move = QMouseEvent(
                QMouseEvent.Type.MouseMove,
                target_pt,
                target_pt,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            canvas.mouseMoveEvent(ev_move)
            ev_up = QMouseEvent(
                QMouseEvent.Type.MouseButtonRelease,
                target_pt,
                target_pt,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
            canvas.mouseReleaseEvent(ev_up)
            self.assertAlmostEqual(pan_hit[1]["X"], 40.0, places=1)
            self.assertAlmostEqual(pan_hit[1]["Y"], 40.0, places=1)

            self.assertNotIn("Bù vuốt xa", [label.text() for label in panel.findChildren(QLabel)])

            # Overlay renders Pan reticle without right-region error.
            overlay = KeymapOverlayWidget(manager)
            self.assertTrue(overlay.has_visible_content())
            overlay.resize(800, 450)
            ov_img = QImage(800, 450, QImage.Format.Format_ARGB32)
            ov_img.fill(0)
            overlay.render(ov_img)

            # ControlSettingsDialog builds Pan fields without region or latency profile.
            dlg = ControlSettingsDialog(pan_hit[1])
            self.assertGreaterEqual(dlg.height(), 100)
            dlg.close()

            # NativePreviewWidget forwards double-click while cursor is hidden.
            mapped_events: list[tuple[str, bool]] = []
            preview = NativePreviewWidget(
                on_mapped_mouse_button=lambda tok, down: mapped_events.append((tok, down)) or True
            )
            preview.set_touch_geometry(TouchGeometry(1920, 1080, 1))
            preview.set_hide_pointer(True)
            dbl = QMouseEvent(
                QMouseEvent.Type.MouseButtonDblClick,
                QPointF(100.0, 100.0),
                QPointF(100.0, 100.0),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            preview.mouseDoubleClickEvent(dbl)
            self.assertEqual(mapped_events, [("MouseLButton", True)])

            preview.close()
            overlay.close()
            panel.close()
            canvas.close()
            manager.release_all_active()

    def test_dragging_a_control_moves_it_only_as_far_as_the_pointer(self) -> None:
        def mouse(kind: QEvent.Type, at: QPointF) -> QMouseEvent:
            left = Qt.MouseButton.LeftButton
            return QMouseEvent(kind, at, at, left, left, Qt.KeyboardModifier.NoModifier)

        with tempfile.TemporaryDirectory() as tmp:
            repo = ConfigRepository(
                user_cfg_path=pathlib.Path(tmp) / "ff.cfg", preset_cfg_path=_REPO_ROOT / "presets" / "ffoke.cfg"
            )
            manager = ImapManager(repo=repo, bridge=NullTouchAdapter(), enable_os_cursor_lock=False)
            canvas = ControlsEditorCanvas(manager)
            canvas.resize(1000, 600)
            img = QImage(1000, 600, QImage.Format.Format_ARGB32)

            # (type, grabbed part, grab point off that part's centre, fields that move)
            cases = (
                ("Dpad", "main", QPointF(-30, -12), ("X", "Y")),
                ("Dpad", "dpad_up", QPointF(6, 5), ("X", "Y")),
                ("Pan", "main", QPointF(14, -9), ("X", "Y")),
                ("Tap", "main", QPointF(-8, 7), ("X", "Y")),
                ("AutoFamas", "main", QPointF(7, 6), ("X", "Y")),
                ("AutoFamas", "famas_2", QPointF(-7, 6), ("X2", "Y2")),
                ("Swipe", "main", QPointF(7, -6), ("X1", "Y1", "X2", "Y2")),
            )
            for ctype, role, off, fields in cases:
                with self.subTest(ctype=ctype, role=role):
                    ctrl = make_default_control(ctype, 40.0, 50.0)
                    canvas._controls()[:] = [ctrl]
                    canvas._selected_ctrl = None  # no delete/gear badges over the grab point
                    canvas.render(img)
                    start = {f: float(ctrl[f]) for f in fields}
                    others = {f: v for f, v in ctrl.items() if f not in fields}
                    grab = next(r for r, _c, hit in canvas._hit_boxes if hit == role).center() + off
                    canvas.mousePressEvent(mouse(QEvent.Type.MouseButtonPress, grab))
                    # Nudge, a fraction of a pixel (scaled screens), a long pull, then back to where it was picked up.
                    for dx, dy in ((0, 0), (1, 0), (1.5, -0.5), (90, -60), (0, 0)):
                        canvas.mouseMoveEvent(mouse(QEvent.Type.MouseMove, grab + QPointF(dx, dy)))
                        for f in fields:
                            moved = dx / 10.0 if f.startswith("X") else dy / 6.0
                            self.assertAlmostEqual(ctrl[f], start[f] + moved, delta=0.011, msg=f"{f} after {dx},{dy}")
                    canvas.mouseReleaseEvent(mouse(QEvent.Type.MouseButtonRelease, grab))
                    self.assertEqual({f: v for f, v in ctrl.items() if f not in fields}, others)

            # The joystick's resize corner keeps its size when picked up, then grows with the pull.
            dpad = make_default_control("Dpad", 40.0, 50.0)
            canvas._controls()[:] = [dpad]
            canvas.render(img)
            radius = float(dpad["XRadius"])
            grab = next(r for r, _c, hit in canvas._hit_boxes if hit == "scale").center() + QPointF(7, 7)
            canvas.mousePressEvent(mouse(QEvent.Type.MouseButtonPress, grab))
            for pull in (0, 1, 50, 0):
                canvas.mouseMoveEvent(mouse(QEvent.Type.MouseMove, grab + QPointF(pull, pull)))
                self.assertAlmostEqual(dpad["XRadius"], radius + pull / 10.0, delta=0.011)
            canvas.close()
            manager.release_all_active()

    def test_on_screen_controls_toggle_removed_while_opacity_slider_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = pathlib.Path(tmp)
            cfg_path = tmp_dir / "ff.cfg"
            state_path = tmp_dir / "keymap_state.json"
            state_path.write_text(
                json.dumps(
                    {
                        "game_controls_enabled": True,
                        "overlay_enabled": False,
                        "overlay_opacity": 0.8,
                        "controls_for": "keyboard",
                    }
                ),
                encoding="utf-8",
            )
            repo = ConfigRepository(user_cfg_path=cfg_path, preset_cfg_path=_REPO_ROOT / "presets" / "ffoke.cfg")
            bridge = NullTouchAdapter()
            manager = ImapManager(repo=repo, bridge=bridge, enable_os_cursor_lock=False)
            self.assertFalse(hasattr(manager, "overlay_enabled"))
            self.assertFalse(hasattr(manager, "set_overlay_enabled"))
            self.assertAlmostEqual(manager.overlay_opacity, 0.8, places=4)

            manager.save_preferences()
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertNotIn("overlay_enabled", saved)
            self.assertAlmostEqual(saved["overlay_opacity"], 0.8, places=4)

            popup = GameControlsPopup(manager)
            self.assertFalse(hasattr(popup, "sw_onscreen"))
            self.assertFalse(hasattr(popup, "btn_help"))
            self.assertFalse(hasattr(popup, "_show_help"))
            self.assertIsInstance(popup.slider_opacity, QSlider)
            self.assertEqual(popup.slider_opacity.value(), 80)
            popup_labels = [lbl.text() for lbl in popup.findChildren(QLabel)]
            self.assertNotIn("On-screen controls", popup_labels)
            self.assertIn("Opacity", popup_labels)

            # Ctrl + Shift + Q quick scheme switcher and KeySuspend fallback are removed.
            self.assertFalse(hasattr(repo, "cycle_next_scheme"))
            repo.create_scheme("SecondScheme")
            manager.reload_active_scheme()
            self.assertEqual(repo.active_scheme["Name"], "SecondScheme")
            self.assertFalse(manager.on_key_event("Ctrl", True))
            self.assertFalse(manager.on_key_event("Shift", True))
            self.assertFalse(manager.on_key_event("Q", True))
            self.assertFalse(manager.on_key_event("Q", False))
            self.assertFalse(manager.on_key_event("Shift", False))
            self.assertFalse(manager.on_key_event("Ctrl", False))
            self.assertEqual(repo.active_scheme["Name"], "SecondScheme")
            repo.select_scheme(0)
            repo.delete_scheme(1)
            manager.reload_active_scheme()

            pan_no_toggle = make_default_control("Pan")
            pan_no_toggle["KeyStartStop"] = ""
            pan_no_toggle["KeySuspend"] = "X"
            self.assertEqual(get_pan_look_params(pan_no_toggle)["toggle"], "LeftCtrl")
            self.assertEqual(look_from_pan_cfg(pan_no_toggle).toggle, "LeftCtrl")

            tap_ctrl = make_default_control("Tap", x=30.0, y=40.0)
            tap_ctrl["Key"] = "Tab"
            dlg = ControlSettingsDialog(tap_ctrl)
            dlg_labels = [lbl.text() for lbl in dlg.findChildren(QLabel)]
            self.assertNotIn("Show keys on-screen", dlg_labels)
            press = dlg.findChild(QComboBox)
            self.assertEqual((press.currentText(), is_quick_tap(tap_ctrl)), ("Giữ theo phím", False))
            press.setCurrentIndex(1)
            self.assertTrue(is_quick_tap(tap_ctrl))
            press.setCurrentIndex(0)
            self.assertNotIn("PressMode", tap_ctrl)
            dlg.close()

            # Shift + Tab is no longer consumed by an on-screen controls toggle.
            repo.active_scheme["GameControls"] = [tap_ctrl]
            manager.reload_active_scheme()
            manager.set_viewport_geometry(1000, 500, (0, 0, 1000, 500))
            self.assertFalse(manager.on_key_event("Shift", True))
            self.assertTrue(manager.on_key_event("Tab", True))
            self.assertTrue(manager.on_key_event("Tab", False))
            self.assertFalse(manager.on_key_event("Shift", False))
            self.assertGreaterEqual(len(bridge.events), 2)

            # Opacity slider controls mapped key button transparency and hides them at 0%.
            pan_ctrl = make_default_control("Pan")
            pan_ctrl["IsCrosshairEnabled"] = False
            repo.active_scheme["GameControls"] = [tap_ctrl, pan_ctrl]
            manager.reload_active_scheme()
            overlay = KeymapOverlayWidget(manager)
            overlay.resize(400, 300)

            popup.slider_opacity.setValue(80)
            self.assertAlmostEqual(manager.overlay_opacity, 0.8, places=4)
            self.assertTrue(overlay.has_visible_content())
            img_high = QImage(400, 300, QImage.Format.Format_ARGB32)
            img_high.fill(0)
            overlay.render(img_high)
            alpha_high = img_high.pixelColor(120, 120).alpha()
            self.assertGreater(alpha_high, 0)

            popup.slider_opacity.setValue(25)
            self.assertAlmostEqual(manager.overlay_opacity, 0.25, places=4)
            img_low = QImage(400, 300, QImage.Format.Format_ARGB32)
            img_low.fill(0)
            overlay.render(img_low)
            alpha_low = img_low.pixelColor(120, 120).alpha()
            self.assertGreater(alpha_low, 0)
            self.assertLess(alpha_low, alpha_high)

            popup.slider_opacity.setValue(0)
            self.assertAlmostEqual(manager.overlay_opacity, 0.0, places=4)
            self.assertFalse(overlay.has_visible_content())
            img_zero = QImage(400, 300, QImage.Format.Format_ARGB32)
            img_zero.fill(0)
            overlay.render(img_zero)
            self.assertEqual(img_zero.pixelColor(120, 120).alpha(), 0)

            popup.close()
            overlay.close()
            manager.release_all_active()

    def test_controls_popup_dismisses_on_screen_click_and_mapped_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = pathlib.Path(tmp) / "ff.cfg"
            repo = ConfigRepository(user_cfg_path=cfg_path, preset_cfg_path=_REPO_ROOT / "presets" / "ffoke.cfg")
            imap_bridge = NullTouchAdapter()
            manager = ImapManager(repo=repo, bridge=imap_bridge, enable_os_cursor_lock=False)

            bridge = _RecordingBridge()
            touch_stub = SimpleNamespace(
                is_ready=True,
                attach_viewer_session=lambda *_: None,
                stop=lambda: None,
                release_all=lambda: None,
                set_screen_size=lambda *_: None,
            )

            with (
                patch("bs5.ui.main_window.QTimer.singleShot"),
                patch("bs5.ui.main_window.acquire_high_res_timer"),
                patch("bs5.ui.main_window.release_high_res_timer"),
                patch("bs5.ui.main_window.set_stream_execution_state"),
            ):
                win = BlueStacksMainWindow(manager=manager, phone_client=MagicMock(), touch_adapter=touch_stub)
                win._skip_close_confirm = True
                try:
                    win._viewer_session.stop()
                    win._viewer_session = ViewerTouchSession(bridge, can_send=lambda: True, start_writer=True)
                    win._pcm_engine.stop()
                    win._pcm_engine = PcmLookEngine(
                        win._viewer_session,
                        on_cursor_hidden_changed=win._emit_cursor_hidden_changed,
                        start_threads=False,
                    )
                    win.manager.set_pcm_engine(win._pcm_engine)

                    win.resize(1000, 600)
                    win.show()
                    _APP.processEvents()

                    # 0. Clicking btn_controls opens popup; MouseButtonPress on btn_controls must not double-toggle.
                    win.btn_controls.click()
                    self.assertTrue(win.popup.isVisible())
                    self.assertTrue(win.btn_controls._highlight)
                    btn_pt = win.btn_controls.rect().center()
                    _APP.sendEvent(
                        win.btn_controls,
                        QMouseEvent(
                            QMouseEvent.Type.MouseButtonPress,
                            QPointF(btn_pt),
                            QPointF(win.btn_controls.mapToGlobal(btn_pt)),
                            Qt.MouseButton.LeftButton,
                            Qt.MouseButton.LeftButton,
                            Qt.KeyboardModifier.NoModifier,
                        ),
                    )
                    self.assertTrue(win.popup.isVisible())
                    win.btn_controls.click()
                    self.assertFalse(win.popup.isVisible())

                    # Clicking inside idle BlankViewport closes popup too.
                    win.btn_controls.click()
                    self.assertTrue(win.popup.isVisible())
                    vp_pt = QPointF(win.viewport.width() * 0.5, win.viewport.height() * 0.5)
                    _APP.sendEvent(
                        win.viewport,
                        QMouseEvent(
                            QMouseEvent.Type.MouseButtonPress,
                            vp_pt,
                            QPointF(win.viewport.mapToGlobal(vp_pt.toPoint())),
                            Qt.MouseButton.LeftButton,
                            Qt.MouseButton.LeftButton,
                            Qt.KeyboardModifier.NoModifier,
                        ),
                    )
                    self.assertFalse(win.popup.isVisible())

                    # Attach active preview & ready geometry so look/keys execute.
                    direct_touches: list[tuple[str, float, float]] = []
                    preview = NativePreviewWidget(
                        can_direct_touch=lambda: True,
                        on_direct_touch=lambda act, nx, ny: direct_touches.append((act, nx, ny)) or True,
                        on_mapped_mouse_button=win._on_preview_mouse_button,
                    )
                    preview.set_touch_geometry(TouchGeometry(1920, 1080, 0))
                    win._preview_widget = preview
                    win._session_handle = 1
                    win.viewport.set_viewport_content(preview)
                    win.viewport.set_video_size(1920, 1080)
                    win._touch_geometry = TouchGeometry(1920, 1080, 0)
                    _APP.processEvents()
                    win._update_keymap_readiness()

                    # 1. Opening popup keeps it visible; clicking inside popup or cmb_scheme dropdown keeps it open.
                    win._toggle_controls_popup()
                    self.assertTrue(win.popup.isVisible())
                    self.assertTrue(win.btn_controls._highlight)
                    sl_pt = win.popup.slider_opacity.rect().center()
                    _APP.sendEvent(
                        win.popup.slider_opacity,
                        QMouseEvent(
                            QMouseEvent.Type.MouseButtonPress,
                            QPointF(sl_pt),
                            QPointF(win.popup.slider_opacity.mapToGlobal(sl_pt)),
                            Qt.MouseButton.LeftButton,
                            Qt.MouseButton.LeftButton,
                            Qt.KeyboardModifier.NoModifier,
                        ),
                    )
                    self.assertTrue(win.popup.isVisible())

                    win.popup.cmb_scheme.showPopup()
                    _APP.processEvents()
                    combo_popup = _APP.activePopupWidget()
                    if combo_popup is not None:
                        in_pt = combo_popup.rect().center()
                        _APP.sendEvent(
                            combo_popup,
                            QMouseEvent(
                                QMouseEvent.Type.MouseButtonPress,
                                QPointF(in_pt),
                                QPointF(combo_popup.mapToGlobal(in_pt)),
                                Qt.MouseButton.LeftButton,
                                Qt.MouseButton.LeftButton,
                                Qt.KeyboardModifier.NoModifier,
                            ),
                        )
                        self.assertTrue(win.popup.isVisible())
                        combo_popup.hide()

                    # Clicking outside an open cmb_scheme dropdown onto the phone screen closes win.popup.
                    win.popup.cmb_scheme.showPopup()
                    _APP.processEvents()
                    combo_popup = _APP.activePopupWidget()
                    scr_pt = QPointF(preview.width() * 0.5, preview.height() * 0.5)
                    scr_global = QPointF(preview.mapToGlobal(scr_pt.toPoint()))
                    if combo_popup is not None:
                        out_pt = QPointF(combo_popup.mapFromGlobal(scr_global.toPoint()))
                        _APP.sendEvent(
                            combo_popup,
                            QMouseEvent(
                                QMouseEvent.Type.MouseButtonPress,
                                out_pt,
                                scr_global,
                                Qt.MouseButton.LeftButton,
                                Qt.MouseButton.LeftButton,
                                Qt.KeyboardModifier.NoModifier,
                            ),
                        )
                        combo_popup.hide()
                        self.assertFalse(win.popup.isVisible())
                        win._toggle_controls_popup()
                        self.assertTrue(win.popup.isVisible())

                    # 2. Clicking inside the phone screen closes popup AND performs direct touch.
                    _APP.sendEvent(
                        preview,
                        QMouseEvent(
                            QMouseEvent.Type.MouseButtonPress,
                            scr_pt,
                            scr_global,
                            Qt.MouseButton.LeftButton,
                            Qt.MouseButton.LeftButton,
                            Qt.KeyboardModifier.NoModifier,
                        ),
                    )
                    _APP.sendEvent(
                        preview,
                        QMouseEvent(
                            QMouseEvent.Type.MouseButtonRelease,
                            scr_pt,
                            scr_global,
                            Qt.MouseButton.LeftButton,
                            Qt.MouseButton.NoButton,
                            Qt.KeyboardModifier.NoModifier,
                        ),
                    )
                    self.assertFalse(win.popup.isVisible())
                    self.assertFalse(win.btn_controls._highlight)
                    self.assertEqual([act for act, _nx, _ny in direct_touches], ["down", "up"])

                    # 3. Right-clicking on phone screen closes popup cleanly.
                    win._toggle_controls_popup()
                    self.assertTrue(win.popup.isVisible())
                    _APP.sendEvent(
                        preview,
                        QMouseEvent(
                            QMouseEvent.Type.MouseButtonPress,
                            scr_pt,
                            scr_global,
                            Qt.MouseButton.RightButton,
                            Qt.MouseButton.RightButton,
                            Qt.KeyboardModifier.NoModifier,
                        ),
                    )
                    _APP.sendEvent(
                        preview,
                        QMouseEvent(
                            QMouseEvent.Type.MouseButtonRelease,
                            scr_pt,
                            scr_global,
                            Qt.MouseButton.RightButton,
                            Qt.MouseButton.NoButton,
                            Qt.KeyboardModifier.NoModifier,
                        ),
                    )
                    self.assertFalse(win.popup.isVisible())

                    # 3b. Mapped mouse button (BackButton -> MouseXButton1 in ffoke) dismisses popup & fires touch.
                    win._toggle_controls_popup()
                    self.assertTrue(win.popup.isVisible())
                    before_xb1 = len(bridge.sent_frames)
                    _APP.sendEvent(
                        preview,
                        QMouseEvent(
                            QMouseEvent.Type.MouseButtonPress,
                            scr_pt,
                            scr_global,
                            Qt.MouseButton.BackButton,
                            Qt.MouseButton.BackButton,
                            Qt.KeyboardModifier.NoModifier,
                        ),
                    )
                    _APP.sendEvent(
                        preview,
                        QMouseEvent(
                            QMouseEvent.Type.MouseButtonRelease,
                            scr_pt,
                            scr_global,
                            Qt.MouseButton.BackButton,
                            Qt.MouseButton.NoButton,
                            Qt.KeyboardModifier.NoModifier,
                        ),
                    )
                    self.assertFalse(win.popup.isVisible())
                    _wait_until(lambda: any(f["action"] == "down" for f in bridge.sent_frames[before_xb1:]))
                    _wait_until(lambda: len(bridge.held_contacts()) == 0)

                    # 4. Pressing an unmapped key keeps popup open; pressing a mapped key closes popup AND fires key.
                    win._toggle_controls_popup()
                    self.assertTrue(win.popup.isVisible())
                    _APP.sendEvent(
                        win.popup.cmb_scheme,
                        QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_K, Qt.KeyboardModifier.NoModifier, "k"),
                    )
                    self.assertTrue(win.popup.isVisible())

                    before_q = len(bridge.sent_frames)
                    _APP.sendEvent(
                        win.popup.cmb_scheme,
                        QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Q, Qt.KeyboardModifier.NoModifier, "q"),
                    )
                    self.assertFalse(win.popup.isVisible())
                    self.assertFalse(win.btn_controls._highlight)
                    self.assertTrue(win._pcm_engine._geometry.can_capture_look)
                    _wait_until(lambda: len([f for f in bridge.sent_frames[before_q:] if f["action"] == "down"]) == 2)
                    _APP.sendEvent(
                        win.viewport,
                        QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Q, Qt.KeyboardModifier.NoModifier, "q"),
                    )
                    _wait_until(lambda: len(bridge.held_contacts()) == 0)

                    # 5. Pressing Tab (also mapped in ffoke) while popup is open closes popup via event filter.
                    win._toggle_controls_popup()
                    self.assertTrue(win.popup.isVisible())
                    _APP.sendEvent(
                        win.viewport,
                        QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier, "\t"),
                    )
                    self.assertFalse(win.popup.isVisible())
                    _APP.sendEvent(
                        win.viewport,
                        QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier, "\t"),
                    )

                    # 6. Typing inside SensitivityStepper QLineEdit keeps popup open even for mapped digit keys.
                    win._toggle_controls_popup()
                    self.assertTrue(win.popup.isVisible())
                    win.popup.spin_x.edit.setFocus()
                    _APP.processEvents()
                    _APP.sendEvent(
                        win.popup.spin_x.edit,
                        QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_2, Qt.KeyboardModifier.NoModifier, "2"),
                    )
                    self.assertTrue(win.popup.isVisible())
                finally:
                    win._capture_poll_timer.stop()
                    win._tick_timer.stop()
                    win._pcm_engine.stop()
                    win._viewer_session.stop()
                    win.gamepad_poller.stop()
                    win._can_close = True
                    win.close()


class KeyTimingTests(unittest.TestCase):
    """How long a mapped key's finger stays down and up, at the least."""

    A = [(MAPPED_BUTTON_BASE_ID, (0.9, 0.2)), (MAPPED_BUTTON_BASE_ID + 1, (0.8, 0.4))]
    B = [(MAPPED_BUTTON_BASE_ID + 2, (0.7, 0.5))]

    def setUp(self) -> None:
        self.bridge = _RecordingBridge()
        self.session = ViewerTouchSession(self.bridge, start_writer=True)
        self.addCleanup(self.session.stop)
        self.gen = self.session.input_generation

    def _events(self, pid: int) -> list[tuple[str, float]]:
        with self.bridge.lock:
            return [(f["action"], f["ts_ns"] / 1e6) for f in self.bridge.sent_frames if f["pointerId"] == pid]

    def _press(self, spots, *actions: bool, tap: bool = False) -> None:
        for down in actions:
            self.session.enqueue_mapped_buttons(spots, down, self.gen, tap=tap)

    def _wait_idle(self, pid: int, count: int) -> list[tuple[str, float]]:
        _wait_until(lambda: len(self._events(pid)) == count, msg=f"finger {pid}: {self._events(pid)}")
        time.sleep(0.05)
        events = self._events(pid)
        self.assertEqual(len(events), count, events)
        return events

    def _assert_a_frame_apart(self, events) -> None:
        for (_, earlier), (_, later) in zip(events, events[1:]):
            self.assertGreaterEqual(later - earlier, KEY_FRAME_MS - 2.0, events)

    def test_a_press_the_game_could_miss_is_held_for_a_frame_and_delays_no_other_key(self) -> None:
        self._press(self.A, True, False)
        started = time.perf_counter_ns() / 1e6
        self._press(self.B, True)
        for pid, _ in self.A:
            events = self._wait_idle(pid, 2)
            self.assertEqual([a for a, _ in events], ["down", "up"])
            self._assert_a_frame_apart(events)
        self.assertLess(self._events(self.B[0][0])[0][1] - started, KEY_FRAME_MS - 2.0)
        self.assertEqual(self.bridge.held_contacts(), {self.B[0][0]})
        ups = [b for b in self.bridge.sent_batches if b["points"][0]["action"] == "up"]
        self.assertEqual([len(b["points"]) for b in ups], [2], "both spots of the key lift together")

    def test_a_fast_wheel_plays_whole_taps_and_does_not_pile_up(self) -> None:
        self._press(self.A, *([True, False] * 10))
        events = self._wait_idle(self.A[0][0], 4)
        self.assertEqual([a for a, _ in events], ["down", "up"] * 2)
        self._assert_a_frame_apart(events)
        self._press(self.A, True)
        _wait_until(lambda: len(self.bridge.held_contacts()) == 2, msg="the key no longer works after the burst")

    def test_a_normal_press_lasts_as_long_as_the_key(self) -> None:
        self._press(self.B, True)
        time.sleep(0.06)
        released = time.perf_counter_ns() / 1e6
        self._press(self.B, False)
        self.assertLess(self._wait_idle(self.B[0][0], 2)[1][1] - released, 10.0)

    def test_a_quick_tap_lifts_by_itself_and_a_new_press_cuts_it_short(self) -> None:
        self._press(self.B, True, tap=True)
        down, up = self._wait_idle(self.B[0][0], 2)
        self.assertEqual((down[0], up[0]), ("down", "up"))
        self.assertAlmostEqual(up[1] - down[1], KEY_TAP_MS, delta=15.0)
        self._press(self.B, False, tap=True)  # the key's own release comes later and does nothing

        self._press(self.B, True, False, tap=True)
        time.sleep(0.04)
        self._press(self.B, True, False, tap=True)
        events = self._wait_idle(self.B[0][0], 6)[2:]
        self.assertEqual([a for a, _ in events], ["down", "up", "down", "up"])
        self._assert_a_frame_apart(events)
        self.assertLess(events[1][1] - events[0][1], KEY_TAP_MS - 20.0)

    def test_a_cancel_forgets_presses_that_have_not_been_sent(self) -> None:
        self._press(self.A, True, False, True)
        self.session.cancel_pointer()
        time.sleep(0.1)
        self.assertEqual(self.bridge.held_contacts(), set())
        self.assertFalse(self.session._later)


class MultiButtonKeyAndBridgeTests(unittest.TestCase):
    def test_multi_bound_key_q_fires_and_releases_both_spots_with_active_look_and_wasd(self) -> None:
        bridge = _RecordingBridge()
        session = ViewerTouchSession(bridge, start_writer=True)
        engine = PcmLookEngine(session, start_threads=False)
        try:
            engine.update_geometry(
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
            engine.update_scheme(
                {
                    "Name": "FreeFire",
                    "GameControls": [
                        {"Type": "Pan", "X": 75.38, "Y": 55.26, "Sensitivity": 0.71, "SensitivityY": 0.57, "KeyStartStop": "LeftCtrl"},
                        {"Type": "Dpad", "X": 13.05, "Y": 80.1, "XRadius": 8.0},
                        {"Type": "Tap", "X": 31.39, "Y": 34.02, "Key": "Q"},
                        {"Type": "Tap", "X": 31.39, "Y": 27.81, "Key": "Q"},
                    ],
                }
            )
            with (
                patch("bs5.core.pcm_engine.hide_win32_cursor"),
                patch("bs5.core.pcm_engine._set_cursor_pos", return_value=True),
                patch("bs5.core.pcm_engine._get_cursor_pos", return_value=(800, 450)),
                patch("bs5.core.pcm_engine.clip_cursor_rect", return_value=True),
                patch("bs5.core.pcm_engine.release_cursor_clip"),
            ):
                self.assertTrue(engine.set_pcm_cursor_hidden(True))
                self.assertTrue(engine.play_pcm_input("W", True))
                expected_q_ids = {MAPPED_BUTTON_BASE_ID, MAPPED_BUTTON_BASE_ID + 1}

                for cycle in range(50):
                    before_batches = len(bridge.sent_batches)
                    self.assertTrue(engine.feed_pcm_mouse(6.0 if cycle % 2 == 0 else -5.0, 2.0))
                    self.assertTrue(engine.play_pcm_input("Q", True))
                    _wait_until(
                        lambda b=before_batches: any(
                            {p["pointerId"] for p in batch["points"] if p["action"] == "down"} == expected_q_ids
                            for batch in bridge.sent_batches[b:]
                        ),
                        msg=f"cycle {cycle}: Q press did not fire both spots in one down batch",
                    )
                    self.assertTrue(engine.play_pcm_input("Q", False))
                    _wait_until(
                        lambda b=before_batches: any(
                            {p["pointerId"] for p in batch["points"] if p["action"] == "up"} == expected_q_ids
                            for batch in bridge.sent_batches[b:]
                        ),
                        msg=f"cycle {cycle}: Q release did not lift both spots in one up batch",
                    )
                self.assertTrue(engine.play_pcm_input("W", False))
                self.assertFalse(engine.set_pcm_cursor_hidden(False))
                _wait_until(lambda: len(bridge.held_contacts()) == 0, msg="leftover active contacts after test")
        finally:
            engine.stop()
            session.stop()

    def test_backlog_guard_admits_all_spots_of_a_key_or_none(self) -> None:
        bridge = _RecordingBridge()
        session = ViewerTouchSession(bridge, start_writer=False)
        try:
            gen = session.input_generation
            q_spots = [(MAPPED_BUTTON_BASE_ID, (0.31, 0.34)), (MAPPED_BUTTON_BASE_ID + 1, (0.31, 0.28))]
            q_ids = {MAPPED_BUTTON_BASE_ID, MAPPED_BUTTON_BASE_ID + 1}
            # Rapid taps (e.g. TapRepeat during a bridge stall) leave the queue one short of its limit.
            tap_id = 100
            while len(session._pending) < PRESS_BACKLOG_LIMIT - 1:
                self.assertTrue(session.enqueue(tap_id, "down", (0.5, 0.5), gen))
                if len(session._pending) < PRESS_BACKLOG_LIMIT - 1:
                    self.assertTrue(session.enqueue(tap_id, "up", (0.5, 0.5), gen))
                tap_id += 1

            session.enqueue_mapped_buttons(q_spots, True, gen)
            q_downs = [s for s in session._pending if s.id in q_ids and s.action == "down"]
            self.assertEqual({s.id for s in q_downs}, q_ids, "the backlog guard kept only part of Q")
            self.assertEqual([s.starts_group for s in q_downs], [True, False])
            self.assertTrue(q_ids.issubset(session._held))

            session.enqueue_mapped_buttons(q_spots, False, gen)
            self.assertGreaterEqual(len(session._pending), PRESS_BACKLOG_LIMIT)
            session.enqueue_mapped_buttons(q_spots, True, gen)
            self.assertFalse(q_ids & session._held, "a full queue must drop the whole key, not one spot")
        finally:
            session.stop()

    def test_mapped_key_reports_spots_dropped_by_the_touch_limit(self) -> None:
        bridge = _RecordingBridge()
        session = ViewerTouchSession(bridge, start_writer=False)
        try:
            gen = session.input_generation
            # Camera, joystick, a left mouse button bound to two spots and other held keys: one touch left.
            self.assertTrue(session.enqueue(LOOK_ID, "down", (0.7, 0.5), gen))
            self.assertTrue(session.enqueue(JOYSTICK_ID, "down", (0.1, 0.8), gen))
            session.enqueue_mapped_buttons([(20, (0.33, 0.09)), (21, (0.35, 0.35))], True, gen)
            for tap_id in range(30, 30 + MAX_SLOTS - 5):
                self.assertTrue(session.enqueue(tap_id, "down", (0.5, 0.5), gen))
            self.assertEqual(len(session._held), MAX_SLOTS - 1)

            q_spots = [(MAPPED_BUTTON_BASE_ID, (0.31, 0.34)), (MAPPED_BUTTON_BASE_ID + 1, (0.31, 0.28))]
            with self.assertLogs("bs5.touch_session", level="WARNING") as logs:
                session.enqueue_mapped_buttons(q_spots, True, gen)
            self.assertIn("pressed 1 of 2 spots", "\n".join(logs.output))
            self.assertEqual(len(session._held), MAX_SLOTS)

            session.enqueue_mapped_buttons([(20, (0.33, 0.09)), (21, (0.35, 0.35))], False, gen)
            session.enqueue_mapped_buttons(q_spots, False, gen)
            session.enqueue_mapped_buttons(q_spots, True, gen)
            self.assertTrue({MAPPED_BUTTON_BASE_ID, MAPPED_BUTTON_BASE_ID + 1}.issubset(session._held))
        finally:
            session.stop()

    def test_viewer_session_retains_held_on_transient_send_failure(self) -> None:
        bridge = _RecordingBridge()
        session = ViewerTouchSession(bridge, start_writer=True)
        try:
            gen = session.input_generation
            pts = [(10, (0.31, 0.34)), (11, (0.31, 0.28))]
            with patch.object(bridge, "send_touch_frames", return_value=False):
                session.enqueue_mapped_buttons(pts, True, gen)
                _wait_until(
                    lambda: (not session._pending) and ({10, 11}.issubset(session._held)),
                    msg="_held should remain set when send_touch_frames transiently returns False",
                )
            before = len(bridge.sent_batches)
            session.enqueue_mapped_buttons(pts, False, gen)
            _wait_until(
                lambda: any(
                    {p["pointerId"] for p in b["points"] if p["action"] == "up"} == {10, 11}
                    for b in bridge.sent_batches[before:]
                ),
                msg="subsequent release did not send both up points",
            )
        finally:
            session.stop()

    def test_pcm_generation_sync_wheel_reset_clear_and_ctrl_shift_q(self) -> None:
        bridge = _RecordingBridge()
        session = ViewerTouchSession(bridge, start_writer=True)
        engine = PcmLookEngine(session, start_threads=False)
        try:
            engine.update_geometry(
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
            engine.update_scheme(
                {
                    "Name": "FreeFire",
                    "GameControls": [
                        {"Type": "Tap", "X": 31.39, "Y": 34.02, "Key": "Q"},
                        {"Type": "Tap", "X": 31.39, "Y": 27.81, "Key": "Q"},
                    ],
                }
            )
            self.assertTrue(engine.play_pcm_input("Q", True))
            _wait_until(lambda: len(bridge.held_contacts()) == 2, msg="Q press did not hold 2 contacts")

            # Unmapped wheel resets remainder and returns False.
            self.assertFalse(engine.handle_wheel(60))
            self.assertEqual(engine._wheel_remainder, 0)

            # clear_all_inputs invokes cancel_pointer so contacts lift at actual positions rather than (0.5, 0.5).
            before_clear = len(bridge.sent_frames)
            engine.clear_all_inputs()
            _wait_until(lambda: len(bridge.held_contacts()) == 0, msg="clear_all_inputs left held contacts")
            ups = [f for f in bridge.sent_frames[before_clear:] if f["action"] == "up"]
            self.assertEqual(len(ups), 2)
            self.assertTrue(all(abs(f["normalizedX"] - 0.3139) < 1e-4 for f in ups))

            # Generation bump clears stale _held_keys automatically on next press.
            self.assertTrue(engine.play_pcm_input("Q", True))
            _wait_until(lambda: len(bridge.held_contacts()) == 2)
            bridge.advance_generation(ready=True)
            self.assertTrue(engine.play_pcm_input("Q", True))
            _wait_until(lambda: len(bridge.held_contacts()) == 2, msg="Q press after generation bump failed")
            self.assertTrue(engine.play_pcm_input("Q", False))
            _wait_until(lambda: len(bridge.held_contacts()) == 0)
        finally:
            engine.stop()
            session.stop()

        # MainWindow keyPressEvent: Ctrl+Shift+Q with Q bound in PcmLookEngine must trigger Q, not cycle scheme.
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = pathlib.Path(tmp) / "ff.cfg"
            repo = ConfigRepository(user_cfg_path=cfg_path, preset_cfg_path=_REPO_ROOT / "presets" / "ffoke.cfg")
            initial_name = repo.active_scheme["Name"]
            repo.create_scheme("SecondScheme")
            repo.select_scheme(0)
            self.assertEqual(repo.active_scheme["Name"], initial_name)

            touch_mock = MagicMock()
            touch_mock.is_ready = False
            win = BlueStacksMainWindow(phone_client=MagicMock(), touch_adapter=touch_mock)
            try:
                win.manager.repo = repo
                win.manager.reload_active_scheme()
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
                # Simulate Ctrl+Shift already pressed in manager, then press Q.
                win.manager.on_key_event("Ctrl", True)
                win.manager.on_key_event("Shift", True)
                ev_q_down = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Q, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier, "Q")
                with patch.object(win._pcm_engine, "play_pcm_input", wraps=win._pcm_engine.play_pcm_input) as handled_spy:
                    win.keyPressEvent(ev_q_down)
                    handled_spy.assert_called_once_with("Q", True, is_repeat=False)
                self.assertEqual(win.manager.repo.active_scheme["Name"], initial_name)
                ev_q_up = QKeyEvent(QKeyEvent.Type.KeyRelease, Qt.Key.Key_Q, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier, "Q")
                with patch.object(win._pcm_engine, "play_pcm_input", wraps=win._pcm_engine.play_pcm_input) as up_spy:
                    win.keyReleaseEvent(ev_q_up)
                    up_spy.assert_called_once_with("Q", False, is_repeat=False)
                # Verify manager.on_key_event also ignores Ctrl+Shift+Q when Q is unmapped.
                win.manager.repo.active_scheme["GameControls"] = []
                win.manager.reload_active_scheme()
                win.manager.on_key_event("Ctrl", True)
                win.manager.on_key_event("Shift", True)
                self.assertFalse(win.manager.on_key_event("Q", True))
                self.assertEqual(win.manager.repo.active_scheme["Name"], initial_name)
            finally:
                win._capture_poll_timer.stop()
                win._tick_timer.stop()
                win._pcm_engine.stop()
                win._viewer_session.stop()
                win.gamepad_poller.stop()
                win._can_close = True
                win.close()

    def test_bundled_default_presets_match_ffvn_and_setup_seeds_on_fresh_install(self) -> None:
        from installer import setup_wizard

        ffoke_bytes = (_REPO_ROOT / "presets" / "ffoke.cfg").read_bytes()
        freefireth_bytes = (_REPO_ROOT / "presets" / "com.dts.freefireth.cfg").read_bytes()
        self.assertEqual(ffoke_bytes, freefireth_bytes)

        data = json.loads(ffoke_bytes.decode("utf-8-sig"))
        schemes = data.get("ControlSchemes", [])
        self.assertEqual(len(schemes), 1)
        scheme = schemes[0]
        self.assertEqual(scheme.get("Name"), "ff")
        self.assertTrue(scheme.get("Selected"))
        controls = scheme.get("GameControls", [])
        pan = next(c for c in controls if c.get("Type") == "Pan")
        self.assertEqual(pan.get("X"), 76.52)
        self.assertEqual(pan.get("Y"), 54.92)
        self.assertEqual(pan.get("Sensitivity"), 0.58)
        self.assertEqual(pan.get("SensitivityY"), 0.39)
        self.assertEqual(pan.get("MouseSensitivityPct"), 85)
        self.assertEqual(pan.get("KeyStartStop"), "Ctrl")
        dpad = next(c for c in controls if c.get("Type") == "Dpad")
        self.assertEqual((dpad.get("X"), dpad.get("Y")), (12.86, 82.91))
        q_spots = [(c.get("X"), c.get("Y")) for c in controls if c.get("Type") == "Tap" and c.get("Key") == "Q"]
        self.assertEqual(q_spots, [(32.79, 24.39), (39.38, 9.59)])
        lmb_spots = [(c.get("X"), c.get("Y")) for c in controls if c.get("Type") == "Tap" and c.get("Key") == "MouseLButton"]
        self.assertEqual(lmb_spots, [(39.04, 16.76)])

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            payload_zip = root / "payload.zip"
            with zipfile.ZipFile(payload_zip, "w") as zf:
                zf.writestr(setup_wizard.EXE_NAME, b"MZ-dummy")
                zf.write(_REPO_ROOT / "presets" / "ffoke.cfg", "presets/ffoke.cfg")

            local_app_data = root / "localappdata"
            install_dir = root / "install"
            with (
                patch.dict(os.environ, {"LOCALAPPDATA": str(local_app_data)}),
                patch.object(setup_wizard, "terminate_app_processes"),
                patch.object(setup_wizard, "resource_path", return_value=payload_zip),
                patch.object(setup_wizard.winreg, "CreateKey", side_effect=OSError("skip reg")),
            ):
                setup_wizard.run_install(install_dir, make_desktop=False, make_startmenu=False)
                seeded = local_app_data / setup_wizard.INSTALL_FOLDER / "UserData" / "InputMapper" / "com.dts.freefireth.cfg"
                self.assertTrue(seeded.is_file())
                self.assertEqual(seeded.read_bytes(), ffoke_bytes)

                # Subsequent install must preserve customized user config.
                custom_bytes = b'{"ControlSchemes": [{"Name": "Custom"}]}'
                seeded.write_bytes(custom_bytes)
                setup_wizard.run_install(install_dir, make_desktop=False, make_startmenu=False)
                self.assertEqual(seeded.read_bytes(), custom_bytes)

                # An earlier version's default that was never changed gives way to the new one.
                old_default = b"the default of an earlier version"
                seeded.write_bytes(old_default)
                with patch.object(setup_wizard, "OLD_DEFAULT_KEYMAP_SHA256", hashlib.sha256(old_default).hexdigest()):
                    setup_wizard.run_install(install_dir, make_desktop=False, make_startmenu=False)
                self.assertEqual(seeded.read_bytes(), ffoke_bytes)


if __name__ == "__main__":
    unittest.main()
