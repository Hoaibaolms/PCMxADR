"""Exact BlueStacks 5 Windows Shell (Topbar, pure-white central viewport, 2-button Right Sidebar).

Architecture highlights:
- Frameless Qt window with 1px BlueStacks border (#373A58), custom 32px Topbar (#232642),
  native Win32 WM_INPUT hook, focus-out safety release, and 16ms continuous runtime tick.
- Central viewport ("ruot") shows idle texts, or hosts the scrcpy window of an Android phone
  through `set_viewport_content(widget)`.
- Right sidebar (40px, #1B1E38) contains:
  1. Toggle fullscreen (`SidebarFullScreen`)
  2. Game controls (`SidebarControls.png`) -> GameControlsPopup (LMB) / ControlsEditor (RMB)
  3. Framed green switch (`SidebarLandscapeSwitch`: UP = the phone turns as it is set to, DOWN = held sideways)
  4. Framed audio group: phone-to-PC switch (`SidebarAudioSwitch`: UP = PC audio, DOWN = phone-only)
     and the volume slider (hidden while DOWN).
"""

from __future__ import annotations

import os
import threading
import time
import weakref
from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QAbstractNativeEventFilter, QEvent, QObject, QPoint, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QIcon, QInputMethodEvent, QKeyEvent, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from bs5.core.adb import AdbError, AndroidDevice
from bs5.core.cfg_schema import FREE_FIRE
from bs5.core.diag_log import get_logger, log_error_cause
from bs5.core.manager import ImapManager
from bs5.core.paths import get_bundle_root, get_scrcpy_dir
from bs5.core.pcm_engine import PcmLookEngine
from bs5.core.raw_input import (
    HTCLIENT,
    MODIFIER_KEYS,
    WM_INPUT,
    WM_SETCURSOR,
    RawKeyboardEvent,
    XInputPoller,
    acquire_high_res_timer,
    client_point_to_screen,
    hide_win32_cursor,
    is_foreground_for_window,
    parse_wm_input_keyboard_lparam,
    register_raw_keyboard,
    release_high_res_timer,
    resolve_qt_key_token,
    set_stream_execution_state,
    set_window_ime_enabled,
)
from bs5.core.scrcpy_touch import KEYCODE_BACK, KEYCODE_HOME, ScrcpyTouchAdapter, TouchStatus
from bs5.core.scrcpy_view import ScrcpyClient, ScrcpyView, ViewEvent
from bs5.core.touch_bridge import NullTouchAdapter
from bs5.core.touch_geometry import TouchGeometry, compute_content_rect
from bs5.core.viewer_touch_session import MOUSE_ID, ViewerTouchSession
from bs5.ui.app_cursor import app_hand_cursor, keep_app_cursor
from bs5.ui.controls_editor import ControlsEditorCanvas, ControlsEditorPanel
from bs5.ui.game_controls_popup import GameControlsPopup
from bs5.ui.native_preview import NativePreviewWidget
from bs5.ui.overlay_window import KeymapOverlayWidget
from bs5.ui.phone_load_view import PhoneLoadView
from bs5.ui.phone_typing import PhoneTyping
from bs5.ui.settings_page import SettingsPage
from bs5.ui.theme import (
    ASSETS_DIR,
    SHARED_QSS,
    SidebarAudioSwitch,
    SidebarLandscapeSwitch,
    SidebarVolumeSlider,
    SpinIconButton,
    SvgIconButton,
    UiColors,
    load_pixmap,
    ui_font,
)

_LOG = get_logger("bs5.ui.main")


class BlueStacksSidebarButton(SvgIconButton):
    """Sidebar icon button supporting BlueStacks active/orange frame highlight."""

    rightClicked = SvgIconButton.clicked  # placeholder overridden below

    def __init__(self, asset: str, tooltip: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(asset, btn_size=40, icon_size=36, tooltip=tooltip, parent=parent)
        self._highlight = False

    def set_highlighted(self, on: bool) -> None:
        self._highlight = on
        if on:
            self.setStyleSheet(
                f"QPushButton {{ background: {UiColors.PRIMARY_70}; border-left: 2px solid {UiColors.WARNING}; }}"
            )
        else:
            self.setStyleSheet(
                f"QPushButton {{ background: transparent; border: none; }}"
                f"QPushButton:hover {{ background: {UiColors.PRIMARY_70}; }}"
            )


def _pcm_empty_font(px: int, bold: bool = False) -> QFont:
    f = QFont("Segoe UI")
    f.setStyleHint(QFont.StyleHint.SansSerif)
    f.setPixelSize(px)
    if bold:
        f.setWeight(QFont.Weight.DemiBold)
    return f


class BlankViewport(QFrame):
    """Dark central viewport hosting idle/ready texts and the phone picture."""

    def __init__(self, manager: ImapManager, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.manager = manager
        self.setObjectName("BlankViewport")
        self.setStyleSheet("QFrame#BlankViewport { background-color: #000000; border: none; }")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._hosted_widget: Optional[QWidget] = None
        self._video_size: Tuple[int, int] = (0, 0)
        self._window_filter_target: Optional[QWidget] = None
        self._host_layout = QVBoxLayout(self)
        self._host_layout.setContentsMargins(0, 0, 0, 0)
        self._host_layout.setSpacing(0)

        self.empty_state = QWidget(self)
        self.empty_state.setObjectName("EmptyState")
        self.empty_state.setMaximumWidth(504)
        self.empty_state.setStyleSheet("background: transparent; border: none;")
        empty_lay = QVBoxLayout(self.empty_state)
        empty_lay.setContentsMargins(32, 32, 32, 32)
        empty_lay.setSpacing(0)

        self.lbl_empty_title = QLabel("Đang dò", self.empty_state)
        self.lbl_empty_title.setFont(_pcm_empty_font(22, bold=True))
        self.lbl_empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_empty_title.setStyleSheet("color: #E8EDF5; background: transparent; border: none;")

        empty_lay.addWidget(self.lbl_empty_title)
        self._host_layout.addWidget(self.empty_state, 1, Qt.AlignmentFlag.AlignCenter)

        self.overlay = KeymapOverlayWidget(self.manager, self)
        self.editor_canvas = ControlsEditorCanvas(self.manager, self)
        self.editor_canvas.hide()

        self.installEventFilter(self)

    def show_idle(self, title: str) -> None:
        self.lbl_empty_title.setText(title)
        if self._hosted_widget is None:
            self.empty_state.show()

    def hide_idle(self) -> None:
        self.empty_state.hide()

    def set_video_size(self, width: int, height: int) -> None:
        sz = (max(0, int(width)), max(0, int(height)))
        if sz != self._video_size:
            self._video_size = sz
            self.sync_overlay_bounds()

    def set_viewport_content(self, widget: Optional[QWidget]) -> None:
        """Mount the phone preview widget (switching overlays to floating Tool layer when active)."""
        if self._hosted_widget is not None and self._hosted_widget is not widget:
            self._host_layout.removeWidget(self._hosted_widget)
            self._hosted_widget.setParent(None)
        self._hosted_widget = widget
        if widget is not None:
            self._host_layout.removeWidget(self.empty_state)
            self.empty_state.hide()
            self.setStyleSheet("QFrame#BlankViewport { background-color: #000000; border: none; }")
            self._host_layout.addWidget(widget)
        else:
            self.setStyleSheet("QFrame#BlankViewport { background-color: #000000; border: none; }")
            if self._host_layout.indexOf(self.empty_state) < 0:
                self._host_layout.addWidget(self.empty_state, 1, Qt.AlignmentFlag.AlignCenter)
            self.empty_state.show()
            self._video_size = (0, 0)

        use_floating = widget is not None and QApplication.platformName() != "offscreen"
        owner = self.window()
        if use_floating and owner is not None:
            if self._window_filter_target is not owner:
                if self._window_filter_target is not None:
                    self._window_filter_target.removeEventFilter(self)
                owner.installEventFilter(self)
                self._window_filter_target = owner
            self.overlay.set_floating_mode(True, owner)
            self.editor_canvas.set_floating_mode(True, owner)
        else:
            if self._window_filter_target is not None:
                self._window_filter_target.removeEventFilter(self)
                self._window_filter_target = None
            self.overlay.set_floating_mode(False, self)
            self.editor_canvas.set_floating_mode(False, self)

        if not use_floating:
            self.overlay.raise_()
            if self.editor_canvas.isVisible():
                self.editor_canvas.raise_()
        self.sync_overlay_bounds()

    def sync_layers(self) -> None:
        """Show the key labels or the editor canvas; neither while the settings page covers the app.

        With a phone picture both are windows of their own, above everything in the app window.
        """
        win = self.window()
        covered = win.settings_page.is_open
        self.overlay.set_suppressed(covered or win._editor_open)
        self.editor_canvas.setVisible(win._editor_open and not covered)

    def content_bounds_local(self) -> Tuple[int, int, int, int]:
        vw, vh = self._video_size
        w, h = max(1, self.width()), max(1, self.height())
        if vw > 0 and vh > 0:
            lx, ty, cw, ch = compute_content_rect(float(w), float(h), vw, vh)
            if cw >= 1.0 and ch >= 1.0:
                return int(round(lx)), int(round(ty)), max(1, int(round(cw))), max(1, int(round(ch)))
        return 0, 0, w, h

    def sync_overlay_bounds(self) -> None:
        lx, ty, cw, ch = self.content_bounds_local()
        top_left = self.mapToGlobal(QPoint(lx, ty))
        ov_rect = (top_left.x(), top_left.y(), cw, ch) if self.overlay._floating_mode else (lx, ty, cw, ch)
        cur_ov = self.overlay.geometry()
        if (cur_ov.x(), cur_ov.y(), cur_ov.width(), cur_ov.height()) != ov_rect:
            self.overlay.setGeometry(*ov_rect)

        ed_rect = (top_left.x(), top_left.y(), cw, ch) if self.editor_canvas._floating_mode else (lx, ty, cw, ch)
        cur_ed = self.editor_canvas.geometry()
        if (cur_ed.x(), cur_ed.y(), cur_ed.width(), cur_ed.height()) != ed_rect:
            self.editor_canvas.setGeometry(*ed_rect)

        dpr = float(self.devicePixelRatioF() or 1.0)
        phys_origin = None
        if QApplication.platformName() != "offscreen" and self.isVisible():
            phys_origin = client_point_to_screen(int(self.winId()), 0, 0)
        if phys_origin is not None:
            px0 = int(round(phys_origin[0] + lx * dpr))
            py0 = int(round(phys_origin[1] + ty * dpr))
            pw = max(1, int(round(cw * dpr)))
            ph = max(1, int(round(ch * dpr)))
            phys_rect = (px0, py0, px0 + pw, py0 + ph)
        else:
            phys_rect = (
                int(round(top_left.x() * dpr)),
                int(round(top_left.y() * dpr)),
                int(round((top_left.x() + cw) * dpr)),
                int(round((top_left.y() + ch) * dpr)),
            )
        self.manager.set_viewport_geometry(cw, ch, phys_rect)
        win = self.window()
        sync_pcm = getattr(win, "_sync_pcm_geometry", None)
        if callable(sync_pcm):
            sync_pcm()

    def eventFilter(self, watched, event) -> bool:
        if watched is self._window_filter_target:
            etype = event.type()
            if etype in (QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.Show):
                self.sync_overlay_bounds()
            elif etype == QEvent.Type.WindowStateChange:
                minimized = bool(self._window_filter_target and self._window_filter_target.isMinimized())
                if minimized:
                    self.overlay.set_suppressed(True)
                    self.editor_canvas.hide()
                else:
                    self.sync_layers()
                    self.sync_overlay_bounds()
        return super().eventFilter(watched, event)

    def inputMethodEvent(self, event: QInputMethodEvent) -> None:
        """Words from Windows' own Vietnamese keyboard, which never come as key presses."""
        if event.commitString():
            self.window().type_on_phone(event.commitString())
        super().inputMethodEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.sync_overlay_bounds()

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self.sync_overlay_bounds()


class _ChildNcHitTestFilter(QAbstractNativeEventFilter):
    """Route child HWND border WM_NCHITTEST hits to the frameless top-level window.

    It sees every window of the app, popups included, so it also keeps the app's pointer in all of them.
    """

    def __init__(self, window: "BlueStacksMainWindow") -> None:
        super().__init__()
        self._win_ref = weakref.ref(window)

    def nativeEventFilter(self, eventType, message):
        if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            win = self._win_ref()
            if win is None:
                return False, 0
            import ctypes
            import ctypes.wintypes as wt

            try:
                msg_ptr = int(message)
                if win._closing or not msg_ptr:
                    return False, 0
                msg = ctypes.cast(msg_ptr, ctypes.POINTER(wt.MSG)).contents
                if msg.message == WM_SETCURSOR:
                    # Windows asks the window under the pointer first, then its parents; only the first one counts.
                    in_client = msg.hWnd == msg.wParam and msg.lParam & 0xFFFF == HTCLIENT
                    if in_client and not win._pcm_engine.is_cursor_hidden:
                        keep_app_cursor(msg.hWnd)
                    return False, 0
                if msg.message != 0x0084 or not msg.hWnd:
                    return False, 0
                if win.isMaximized() or win.isFullScreen() or not win.isVisible():
                    return False, 0
                u32 = getattr(self, "_u32_nchit", None)
                if u32 is None:
                    u32 = ctypes.WinDLL("user32", use_last_error=True)
                    u32.IsChild.argtypes = [wt.HWND, wt.HWND]
                    u32.IsChild.restype = wt.BOOL
                    self._u32_nchit = u32

                top_hwnd = int(win.winId())
                child_hwnd = int(msg.hWnd)
                if child_hwnd != top_hwnd and u32.IsChild(top_hwnd, child_hwnd):
                    sx = ctypes.c_short(msg.lParam & 0xFFFF).value
                    sy = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
                    if win._hit_test_screen_point(sx, sy):
                        return True, -1  # HTTRANSPARENT -> bubble hit-test to parent top-level HWND
            except (RuntimeError, ValueError, OSError, ctypes.ArgumentError):
                return False, 0
        return False, 0


class _PopupDismissFilter(QObject):
    """Dismiss GameControlsPopup on screen/outside clicks or mapped key presses."""

    def __init__(self, window: "BlueStacksMainWindow") -> None:
        super().__init__(window)
        self._win_ref = weakref.ref(window)

    def eventFilter(self, watched, event) -> bool:
        win = self._win_ref()
        if win is None:
            return False
        return win._handle_popup_app_event(watched, event)


class BlueStacksMainWindow(QMainWindow):
    """Cloned BlueStacks 5 App Player Windows shell hosting an Android phone through scrcpy."""

    _devicesRefreshed = Signal(object, str)
    _sessionCreated = Signal(int, object, str)
    _viewEventReceived = Signal(int, object)
    _touchStatusReceived = Signal(object)
    _sessionReleased = Signal()
    _closeReady = Signal()
    _uiDispatchRequested = Signal(object)
    _cursorHiddenChanged = Signal(bool)
    _usbEwmaUpdated = Signal(float)

    # Always wide: room for the whole topbar, also beside the controls editor, and for everything in the sidebar.
    _MIN_SIZE = (860, 462)

    def __init__(
        self,
        manager: Optional[ImapManager] = None,
        *,
        phone_client: Optional[ScrcpyClient] = None,
        touch_adapter: Optional[ScrcpyTouchAdapter] = None,
    ) -> None:
        super().__init__()
        self.manager = manager or ImapManager()
        self.manager.set_session_ready(False)
        self._uiDispatchRequested.connect(self._run_ui_callback, Qt.ConnectionType.QueuedConnection)
        self._cursorHiddenChanged.connect(self._on_pcm_cursor_hidden_changed, Qt.ConnectionType.QueuedConnection)
        self._last_usb_ewma_emit_ts = 0.0
        self._last_pcm_geom_key: Optional[tuple] = None
        self._usbEwmaUpdated.connect(self._on_usb_ewma_updated, Qt.ConnectionType.QueuedConnection)
        self.manager._ui_dispatch = self._dispatch_to_ui
        self.manager._on_capture_changed = self._on_mouse_capture_changed
        self._phone = phone_client or ScrcpyClient(get_scrcpy_dir())
        self._touch = touch_adapter or ScrcpyTouchAdapter(self._phone.adb, on_status=self._touchStatusReceived.emit)
        self._closing: bool = False
        self._can_close: bool = False
        self._direct_pointer_down: bool = False
        self._direct_pointer_generation: int = 0
        self._viewer_session = ViewerTouchSession(
            self._touch,
            can_send=lambda: not self._closing and self._touch.is_ready,
            on_ewma_updated=self._maybe_emit_usb_ewma,
        )
        self._touch.attach_viewer_session(self._viewer_session)
        self._typing = PhoneTyping(self._touch, self)
        self._pcm_engine = PcmLookEngine(
            self._viewer_session,
            on_cursor_hidden_changed=self._emit_cursor_hidden_changed,
            start_threads=(QApplication.platformName() != "offscreen"),
        )
        self.manager.set_pcm_engine(self._pcm_engine)
        self._pending_workers: List[threading.Thread] = []
        self._preview_widget: Optional[NativePreviewWidget] = None
        self._view: Optional[ScrcpyView] = None
        self._early_view_events: List[ViewEvent] = []
        self._session_count: int = 0
        self._opening_session: int = 0  # the mirror whose events count, from the click on Bắt đầu
        self._session_handle: int = 0  # the same number once scrcpy runs, 0 when idle
        self._mirror_settings = self.manager.mirror_settings  # what the running mirror was started with
        self._resume_serial = ""  # phone to mirror again by itself, only while its mirror restarts
        self._stream_busy: bool = False
        self._picture_shown: bool = False
        self._refresh_busy: bool = False
        self._last_scan: str = ""  # what the last scan saw, so the log only gets changes
        self._last_serial: str = ""  # the phone to pick again when it comes back
        self._initial_refresh_done: bool = False
        self._touch_geometry = TouchGeometry()
        self._phone_app: str = ""  # package in front on the phone, "" while unknown
        self._phone_keyboard_open: bool = False  # a text box on the phone is being filled in
        self._key_began_typing: bool = False  # the key pressed last was for the phone's text, not for the game

        self._editor_open = False
        self._ime_gameplay_state: Optional[Tuple[int, bool]] = None
        self._editor_width_delta = 0
        self._normal_size: Tuple[int, int] = self._start_size()  # not maximized, without the editor's extra width
        self._drag_pos: Optional[QPoint] = None
        self._fps_drag_forwarded: bool = False
        self._skip_close_confirm = False
        self._was_maximized_before_fullscreen = False
        self._native_hit_filter: Optional[_ChildNcHitTestFilter] = None

        self.setWindowTitle("PCM BS5")
        ico = get_bundle_root() / "assets" / "keymapIOS.ico"
        if ico.exists():
            self.setWindowIcon(QIcon(str(ico)))
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setMinimumSize(*self._MIN_SIZE)
        self.resize(*self._normal_size)
        self.setStyleSheet(SHARED_QSS)

        # Outer 1px BlueStacks border shell: [Left main column (Topbar + Body)] | [Outer Right Controls editor]
        outer = QFrame(self)
        outer.setObjectName("MainShell")
        outer.setStyleSheet(f"QFrame#MainShell {{ background: {UiColors.PRIMARY_90}; border: 1px solid {UiColors.PRIMARY_60}; }}")
        self.setCentralWidget(outer)

        shell_lay = QHBoxLayout(outer)
        shell_lay.setContentsMargins(1, 1, 1, 1)
        shell_lay.setSpacing(0)

        main_col = QWidget(outer)
        outer_lay = QVBoxLayout(main_col)
        outer_lay.setContentsMargins(0, 0, 0, 0)
        outer_lay.setSpacing(0)
        shell_lay.addWidget(main_col, 1)

        # ---- Topbar (32px, #232642) ----
        self.topbar = QWidget()
        self.topbar.setFixedHeight(32)
        self.topbar.setStyleSheet(f"background: {UiColors.PRIMARY_80}; border-bottom: 1px solid {UiColors.PRIMARY_60};")
        tlay = QHBoxLayout(self.topbar)
        tlay.setContentsMargins(10, 0, 0, 0)
        tlay.setSpacing(8)

        self.lbl_brand = QLabel()
        self.lbl_brand.setFixedSize(26, 26)
        self.lbl_brand.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_brand.setPixmap(load_pixmap("keymapIOS_logo.png", 24, 24))
        self.lbl_brand.setStyleSheet("background: transparent; border: none;")
        tlay.addWidget(self.lbl_brand)
        self.lbl_app_name = QLabel("PCM BS5")
        self.lbl_app_name.setFont(ui_font(13))
        self.lbl_app_name.setStyleSheet(f"color: {UiColors.PRIMARY_10}; background: transparent; border: none;")
        tlay.addWidget(self.lbl_app_name)
        self._topbar_spacer = QWidget()
        self._topbar_spacer.setFixedSize(12, 1)
        self._topbar_spacer.setStyleSheet("background: transparent; border: none;")
        tlay.addWidget(self._topbar_spacer)

        # ---- Topbar device controls strip (exact UI placeholder right next to keymapIOS) ----
        self.lbl_dev = QLabel("Thiết bị")
        self.lbl_dev.setFont(ui_font(12))
        self.lbl_dev.setStyleSheet("color: #C8CCE0; background: transparent; border: none;")
        tlay.addWidget(self.lbl_dev)

        arrow_url = (ASSETS_DIR / "ArrowDownDark.svg").as_posix()
        self.cmb_device = QComboBox()
        self.cmb_device.setFixedSize(214, 22)  # a long name with its code: Redmi Note 12 Pro+ (22101316UCP)
        self.cmb_device.setFont(ui_font(11))
        self.cmb_device.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cmb_device.setStyleSheet(
            f"""
            QComboBox {{
                background-color: #F4F4F4;
                border: 1px solid #ADADAD;
                border-radius: 0px;
                padding: 1px 6px;
                color: #111111;
            }}
            QComboBox:hover {{ border-color: #0078D7; }}
            QComboBox::drop-down {{
                border: none;
                width: 20px;
                subcontrol-origin: padding;
                subcontrol-position: center right;
            }}
            QComboBox::down-arrow {{
                image: url({arrow_url});
                width: 9px;
                height: 6px;
            }}
            QComboBox QAbstractItemView {{
                background-color: #FFFFFF;
                color: #111111;
                border: 1px solid #ADADAD;
                selection-background-color: #0078D7;
                selection-color: #FFFFFF;
            }}
            """
        )

        classic_btn_qss = """
            QPushButton {
                background-color: #E1E1E1;
                border: 1px solid #ADADAD;
                border-radius: 0px;
                color: #111111;
                padding: 0px 10px;
            }
            QPushButton:hover {
                background-color: #E5F1FB;
                border-color: #0078D7;
            }
            QPushButton:pressed {
                background-color: #CCE4F7;
                border-color: #005499;
            }
            QPushButton:disabled {
                background-color: #F5F5F5;
                border-color: #D2D2D2;
                color: #8A8A8A;
            }
        """

        self.btn_refresh_device = SpinIconButton("RefreshArrows", icon_size=18)
        self.btn_refresh_device.setFixedSize(28, 22)
        self.btn_refresh_device.setToolTip("Làm mới")
        self.btn_refresh_device.setAccessibleName("Làm mới")
        self.btn_refresh_device.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_refresh_device.setCursor(app_hand_cursor())
        self.btn_refresh_device.setStyleSheet(classic_btn_qss.replace("padding: 0px 10px;", "padding: 0px;"))

        self.btn_start_stream = QPushButton("Bắt đầu")
        self.btn_start_stream.setFixedHeight(22)
        self.btn_start_stream.setMinimumWidth(72)
        self.btn_start_stream.setFont(ui_font(11))
        self.btn_start_stream.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_start_stream.setEnabled(False)
        self.btn_start_stream.setStyleSheet(classic_btn_qss)

        tlay.addWidget(self.cmb_device)
        tlay.addWidget(self.btn_refresh_device)
        tlay.addWidget(self.btn_start_stream)
        self.phone_load = PhoneLoadView()
        tlay.addWidget(self.phone_load)
        tlay.addStretch(1)

        self.btn_refresh_device.clicked.connect(self.refresh_devices)
        self.btn_start_stream.clicked.connect(self._toggle_stream)
        self.cmb_device.currentIndexChanged.connect(lambda _: self._update_stream_button_state())

        self._devicesRefreshed.connect(self._on_devices_refreshed)
        self._sessionCreated.connect(self._on_session_created)
        self._viewEventReceived.connect(self._on_view_event)
        self._touchStatusReceived.connect(self._on_touch_status)
        self._sessionReleased.connect(self._on_session_released)
        self._closeReady.connect(self._on_close_ready)

        # Window control buttons (native 32x32 BlueStacks SVGs)
        self.btn_device_settings = SvgIconButton("SidebarSettings", btn_size=32, icon_size=32, tooltip="Cài đặt")
        self.btn_min = SvgIconButton("TitlebarMinimize", btn_size=32, icon_size=32, tooltip="Minimize")
        self.btn_max = SvgIconButton("TitlebarMaximize", btn_size=32, icon_size=32, tooltip="Maximize")
        self.btn_close = SvgIconButton("TitlebarClose", btn_size=32, icon_size=32, tooltip="Close")
        for _w in (self.btn_device_settings, self.btn_min, self.btn_max, self.btn_close):
            _w.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_device_settings.clicked.connect(self._open_settings_page)
        self.btn_min.clicked.connect(self.showMinimized)
        self.btn_max.clicked.connect(self._toggle_maximize)
        self.btn_close.clicked.connect(self._prompt_close)
        tlay.addWidget(self.btn_device_settings)
        tlay.addWidget(self.btn_min)
        tlay.addWidget(self.btn_max)
        tlay.addWidget(self.btn_close)
        outer_lay.addWidget(self.topbar)

        # ---- Body: Central blank pure-white viewport + 32px Right Sidebar (OR 260px Controls editor panel) ----
        body = QWidget()
        blay = QHBoxLayout(body)
        blay.setContentsMargins(0, 0, 0, 0)
        blay.setSpacing(0)

        viewport_col = QWidget(body)
        vlay = QVBoxLayout(viewport_col)
        vlay.setContentsMargins(0, 0, 0, 0)
        vlay.setSpacing(0)

        self.viewport = BlankViewport(self.manager, viewport_col)
        vlay.addWidget(self.viewport, 1)

        self.fps_bar = QFrame(viewport_col)
        self.fps_bar.setObjectName("FpsBar")
        self.fps_bar.setStyleSheet("QFrame#FpsBar { background-color: #000000; border: none; }")
        fps_lay = QHBoxLayout(self.fps_bar)
        fps_lay.setContentsMargins(6, 1, 8, 1)
        fps_lay.setSpacing(10)
        self.lbl_fps = QLabel("", self.fps_bar)
        self.lbl_fps.setToolTip("Số khung hình mỗi giây nhận từ điện thoại")
        self.lbl_fps.setFont(_pcm_empty_font(14, bold=True))
        self.lbl_fps.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_fps.setStyleSheet("color: #E8EDF5; background: transparent; border: none;")
        fps_lay.addWidget(self.lbl_fps)
        fps_lay.addStretch(1)
        self.lbl_bridge_status = QLabel("", self.fps_bar)
        self.lbl_bridge_status.setFont(_pcm_empty_font(12, bold=False))
        self.lbl_bridge_status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_bridge_status.setStyleSheet("color: #B4C0D2; background: transparent; border: none;")
        self.lbl_bridge_status.hide()
        fps_lay.addWidget(self.lbl_bridge_status)
        self.fps_bar.hide()
        self.fps_bar.installEventFilter(self)
        vlay.addWidget(self.fps_bar)

        blay.addWidget(viewport_col, 1)

        # Right sidebar (40px, ONLY Toggle Fullscreen + Game controls buttons)
        self.sidebar = QFrame(body)
        self.sidebar.setFixedWidth(40)
        self.sidebar.setStyleSheet(
            f"QFrame {{ background: {UiColors.PRIMARY_90}; border-left: 1px solid {UiColors.PRIMARY_60}; }}"
        )
        slay = QVBoxLayout(self.sidebar)
        slay.setContentsMargins(0, 6, 0, 6)
        slay.setSpacing(8)
        self._sidebar_layout = slay

        self.btn_fullscreen = BlueStacksSidebarButton("SidebarFullScreen", tooltip="Toggle fullscreen (F11)")
        self.btn_fullscreen.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_fullscreen.clicked.connect(self._toggle_fullscreen)

        self.btn_controls = BlueStacksSidebarButton("SidebarControls.png", tooltip="Game controls")
        self.btn_controls.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_controls.clicked.connect(self._toggle_controls_popup)
        self.btn_controls.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.btn_controls.customContextMenuRequested.connect(lambda _pt: self.open_controls_editor())

        self.landscape_box = self._sidebar_box(UiColors.LANDSCAPE_BOX, UiColors.LANDSCAPE_BOX_BORDER)
        self.sw_landscape = SidebarLandscapeSwitch(self.manager.force_landscape, self.landscape_box)
        self.sw_landscape.toggled.connect(self._on_sidebar_landscape_toggled)
        self.landscape_box.layout().addWidget(self.sw_landscape)

        # Audio switch + volume slider share one framed box with its own background.
        self.audio_box = self._sidebar_box(UiColors.AUDIO_BOX, UiColors.AUDIO_BOX_BORDER)

        self.sw_audio_to_pc = SidebarAudioSwitch(getattr(self.manager, "audio_to_pc", True), self.audio_box)
        self.sw_audio_to_pc.toggled.connect(self._on_sidebar_audio_toggled)

        self.sld_audio_volume = SidebarVolumeSlider(getattr(self.manager, "audio_volume", 100), self.audio_box)
        self.sld_audio_volume.valueChanged.connect(self._on_sidebar_volume_changed)
        self.sld_audio_volume.valueCommitted.connect(self._on_sidebar_volume_committed)
        self.sld_audio_volume.setVisible(bool(getattr(self.manager, "audio_to_pc", True)))

        self.audio_box.layout().addWidget(self.sw_audio_to_pc)
        self.audio_box.layout().addWidget(self.sld_audio_volume)

        slay.addWidget(self.btn_fullscreen)
        slay.addWidget(self.btn_controls)
        slay.addWidget(self.landscape_box, 0, Qt.AlignmentFlag.AlignHCenter)
        slay.addWidget(self.audio_box, 0, Qt.AlignmentFlag.AlignHCenter)
        slay.addStretch(1)
        blay.addWidget(self.sidebar)

        outer_lay.addWidget(body, 1)

        # Controls editor panel (260px wide, docked outside on the far right full window height)
        self.editor_panel = ControlsEditorPanel(self.manager, self.viewport.editor_canvas, outer)
        self.editor_panel.closeRequested.connect(self.close_controls_editor)
        self.editor_panel.hide()
        shell_lay.addWidget(self.editor_panel)

        # Floating Game controls popup
        self.popup = GameControlsPopup(self.manager, self)
        self.popup.openEditorRequested.connect(self.open_controls_editor)
        self.popup.hide()
        self.settings_page = SettingsPage(self)
        self.settings_page.closed.connect(self._on_settings_page_closed)
        self.settings_page.performance.load(self.manager.performance)
        self.settings_page.display.load(self.manager.display)
        self.settings_page.graphics.load(self.manager.graphics)
        self.settings_page.saved.connect(self._on_settings_saved)
        self._popup_dismiss_filter = _PopupDismissFilter(self)
        self._popup_filter_installed = False
        self.popup.installEventFilter(self)
        self.sidebar.installEventFilter(self)
        self.manager.add_change_listener(lambda: self._dispatch_to_ui(self._on_audio_preference_changed))

        # XInput gamepad poller -> dispatched safely to main manager
        self.gamepad_poller = XInputPoller(
            on_button=self.manager.on_gamepad_button,
            on_stick=self.manager.on_gamepad_stick,
        )
        self.gamepad_poller.start()

        # Adaptive tick timer: 8ms/12ms PreciseTimer while active, 100ms CoarseTimer while idle
        self._active_key_tokens: Dict[Tuple[str, int], str] = {}
        self._raw_keyboard_hwnd: int = 0
        self._active_tick_interval_ms = 12 if (os.cpu_count() or 4) <= 2 else 8
        self._last_tick_ts = time.perf_counter()
        self._tick_timer = QTimer(self)
        self._tick_timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._tick_timer.setInterval(100)
        self._tick_timer.timeout.connect(self._on_tick_timer)
        self._tick_timer.start()

        self._capture_poll_timer = QTimer(self)
        self._capture_poll_timer.setInterval(200)
        self._capture_poll_timer.timeout.connect(self._poll_view)
        self._stream_timer_acquired = False

        # While nothing is mirrored, plugging a phone in or out is noticed without pressing anything.
        self._scan_timer = QTimer(self)
        self._scan_timer.setInterval(1500)
        self._scan_timer.timeout.connect(self._scan_devices)

        self._set_editor_tab(False)
        self.viewport.show_idle("Đang dò")
        if self.manager.window_maximized:
            self.setWindowState(Qt.WindowState.WindowMaximized)

    def _sidebar_box(self, fill: str, border: str) -> QFrame:
        """A frame with its own background around the controls that belong together."""
        box = QFrame(self.sidebar)
        box.setObjectName("SidebarBox")
        box.setFixedWidth(34)
        box.setStyleSheet(
            f"QFrame#SidebarBox {{ background: {fill}; border: 1px solid {border}; border-radius: 8px; }}"
        )
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 3, 0, 3)
        lay.setSpacing(2)
        return box

    def _start_size(self) -> Tuple[int, int]:
        """The size the app had when it was last closed, no larger than this screen."""
        (w, h), avail = self.manager.window_size, self.screen().availableGeometry()
        return max(self._MIN_SIZE[0], min(w, avail.width())), max(self._MIN_SIZE[1], min(h, avail.height()))

    def _remember_window(self) -> None:
        """Fullscreen is not kept: the app reopens as it was before that."""
        maximized = self._was_maximized_before_fullscreen if self.isFullScreen() else self.isMaximized()
        # A size only cut down to fit a small screen must not replace the one kept for the usual screen.
        untouched = self._normal_size == self._start_size()
        self.manager.set_window_state(self.manager.window_size if untouched else self._normal_size, maximized)

    def _show_normal(self) -> None:
        w, h = self._normal_size
        self.showNormal()
        self.resize(w + self._editor_width_delta, h)  # the editor may have opened or closed meanwhile

    def _run_ui_callback(self, fn: object) -> None:
        if callable(fn):
            fn()

    def _dispatch_to_ui(self, fn: Callable[[], None]) -> None:
        if threading.current_thread() is threading.main_thread():
            fn()
        else:
            self._uiDispatchRequested.emit(fn)

    def _emit_cursor_hidden_changed(self, hidden: bool) -> None:
        if threading.current_thread() is threading.main_thread():
            self._on_pcm_cursor_hidden_changed(bool(hidden))
        else:
            self._cursorHiddenChanged.emit(bool(hidden))

    def _on_pcm_cursor_hidden_changed(self, hidden: bool) -> None:
        if hidden:
            self._cancel_direct_pointer()
        self.manager.is_mouse_captured = bool(hidden)
        if self._preview_widget is not None:
            self._preview_widget.set_hide_pointer(bool(hidden))

    def _on_direct_touch(self, action: str, nx: float, ny: float) -> bool:
        if action == "down":
            if self._direct_pointer_down:
                return False
            gen = self._viewer_session.input_generation
            if not self._viewer_session.enqueue(MOUSE_ID, "down", (nx, ny), gen):
                return False
            self._direct_pointer_down = True
            self._direct_pointer_generation = gen
            return True
        if action == "move":
            if not self._direct_pointer_down:
                return False
            return self._viewer_session.enqueue(
                MOUSE_ID, "move", (nx, ny), self._direct_pointer_generation
            )
        if action == "up":
            if not self._direct_pointer_down:
                return False
            self._direct_pointer_down = False
            return self._viewer_session.enqueue(
                MOUSE_ID, "up", (nx, ny), self._direct_pointer_generation
            )
        return False

    def _cancel_direct_pointer(self) -> None:
        if not self._direct_pointer_down:
            return
        self._direct_pointer_down = False
        self._viewer_session.cancel_pointer(MOUSE_ID)

    def _maybe_emit_usb_ewma(self, ewma_ms: float) -> None:
        if not self._editor_open or self._closing:
            return
        now = time.monotonic()
        if (now - self._last_usb_ewma_emit_ts) < 0.25:
            return
        self._last_usb_ewma_emit_ts = now
        self._usbEwmaUpdated.emit(float(ewma_ms))

    def _on_usb_ewma_updated(self, ewma_ms: float) -> None:
        self.editor_panel.set_usb_handler_average(ewma_ms)

    def _on_mouse_capture_changed(self, captured: bool) -> None:
        if self._preview_widget is not None:
            self._preview_widget.set_hide_pointer(bool(captured))

    def _on_preview_mouse_button(self, token: str, down: bool) -> bool:
        if self._editor_open:
            return False
        if self._pcm_engine.handle_mouse_button(token, down):
            return True
        if not down and token not in self.manager.pressed_keys:
            return False
        only_types = ("TapRepeat", "AutoFamas") if down and self._pcm_engine.is_cursor_hidden else None
        if self.manager.on_key_event(token, down, only_control_types=only_types):
            return True
        if not down or self._session_handle == 0 or self.manager.effective_controls_enabled:
            return False
        # Outside keymap play, scrcpy's usual mouse shortcuts: right = Back, middle = Home.
        keycode = {"MouseRButton": KEYCODE_BACK, "MouseMButton": KEYCODE_HOME}.get(token)
        return keycode is not None and self._touch.send_key(keycode)

    def _sync_pcm_geometry(self) -> None:
        main_hwnd = int(self.winId()) if self.testAttribute(Qt.WidgetAttribute.WA_WState_Created) else 0
        prev = self._preview_widget
        if prev is not None and prev.isVisible():
            cw, ch = prev.physical_client_size()
            org = prev.physical_screen_origin()
            prev_hwnd = int(prev.winId()) if prev.testAttribute(Qt.WidgetAttribute.WA_WState_Created) else 0
            ox, oy = org if org is not None else (0, 0)
        else:
            prev_hwnd, ox, oy, cw, ch = 0, 0, 0, 0, 0
        can_play = (
            not self._editor_open
            and self._is_keymap_session_ready()
            and self.manager.effective_controls_enabled
        )
        can_look = (
            can_play
            and prev is not None
            and cw > 0
            and ch > 0
            and not self.popup.isVisible()
        )
        geom_key = (
            self._session_handle,
            main_hwnd,
            prev_hwnd,
            ox,
            oy,
            cw,
            ch,
            self._touch_geometry.video_width,
            self._touch_geometry.video_height,
            self._touch_geometry.turns,
            self._touch_geometry.density_dpi,
            can_look,
            can_play,
        )
        if geom_key == self._last_pcm_geom_key:
            return
        self._last_pcm_geom_key = geom_key
        self._sync_ime_enabled(can_play, main_hwnd)
        self._sync_raw_keyboard(can_play, main_hwnd)
        self._pcm_engine.update_geometry(
            stream_handle=self._session_handle,
            main_hwnd=main_hwnd,
            preview_hwnd=prev_hwnd,
            preview_origin_x=ox,
            preview_origin_y=oy,
            preview_width=cw,
            preview_height=ch,
            video_width=self._touch_geometry.video_width,
            video_height=self._touch_geometry.video_height,
            turns=self._touch_geometry.turns,
            density_dpi=self._touch_geometry.density_dpi,
            can_capture_look=can_look,
            can_play_keys=can_play,
        )

    def _sync_ime_enabled(self, can_play: bool, main_hwnd: int) -> None:
        want_ime = not bool(can_play)
        state = (int(main_hwnd), want_ime)
        if self._ime_gameplay_state == state:
            return
        self._ime_gameplay_state = state
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, want_ime)
        if getattr(self, "viewport", None) is not None:
            self.viewport.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, want_ime)
        if main_hwnd and QApplication.platformName() != "offscreen":
            set_window_ime_enabled(main_hwnd, want_ime)

    def _sync_raw_keyboard(self, can_play: bool, main_hwnd: int) -> None:
        if QApplication.platformName() == "offscreen":
            return
        want_hwnd = int(main_hwnd) if (can_play and main_hwnd) else 0
        if want_hwnd == self._raw_keyboard_hwnd:
            return
        if want_hwnd:
            ok = register_raw_keyboard(want_hwnd, True)
            self._raw_keyboard_hwnd = want_hwnd if ok else 0
        elif self._raw_keyboard_hwnd:
            register_raw_keyboard(self._raw_keyboard_hwnd, False)
            self._raw_keyboard_hwnd = 0
            self._active_key_tokens.clear()  # their releases will not be heard here any more

    @staticmethod
    def _is_text_input_focused() -> bool:
        return isinstance(
            QApplication.focusWidget(),
            (QLineEdit, QAbstractSpinBox, QTextEdit, QPlainTextEdit, QComboBox),
        )

    def _can_type_on_phone(self) -> bool:
        """The PC keyboard writes on the phone whenever it is not playing a keymap."""
        return (
            self._session_handle != 0
            and self._touch.is_ready
            and not self._closing
            and not self._editor_open
            and not self.settings_page.is_open
            and not self.manager.effective_controls_enabled
            and not self._is_text_input_focused()
        )

    def type_on_phone(self, text: str) -> None:
        if self._can_type_on_phone():
            self._typing.type_text(text)

    def _should_use_raw_keyboard(self) -> bool:
        return (
            self._raw_keyboard_hwnd != 0
            and not self._closing
            and not self._editor_open
            and self._is_keymap_session_ready()
            and self.manager.effective_controls_enabled
            and self.isActiveWindow()
            and not self.isMinimized()
            and QApplication.activeModalWidget() is None
            and QApplication.activePopupWidget() is None
            and not self._is_text_input_focused()
        )

    def _sync_tick_timer_mode(self) -> None:
        active = bool(self._session_handle != 0 and self.manager.effective_controls_enabled)
        want_ms = self._active_tick_interval_ms if active else 100
        if self._tick_timer.interval() != want_ms:
            self._tick_timer.setTimerType(
                Qt.TimerType.PreciseTimer if active else Qt.TimerType.CoarseTimer
            )
            self._tick_timer.setInterval(want_ms)

    def _on_tick_timer(self) -> None:
        self._sync_tick_timer_mode()
        if not self.manager.effective_controls_enabled or (self._session_handle == 0 and not self.manager.pressed_keys):
            self._last_tick_ts = time.perf_counter()
            return
        now = time.perf_counter()
        dt_ms = max(1.0, min(50.0, (now - self._last_tick_ts) * 1000.0))
        self._last_tick_ts = now
        self.manager.tick(dt_ms)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._native_hit_filter is None and QApplication.platformName() != "offscreen":
            app = QApplication.instance()
            if app is not None:
                self._native_hit_filter = _ChildNcHitTestFilter(self)
                app.installNativeEventFilter(self._native_hit_filter)
        if not self._initial_refresh_done and QApplication.platformName() != "offscreen":
            self._initial_refresh_done = True
            QTimer.singleShot(80, self.refresh_devices)
            self._scan_timer.start()
        self._sync_pcm_geometry()
        QTimer.singleShot(0, self.viewport.sync_overlay_bounds)

    def _hit_test_screen_point(self, sx: int, sy: int) -> int:
        import ctypes
        import ctypes.wintypes as wt

        dpr = float(self.devicePixelRatioF() or 1.0)
        hwnd = int(self.winId())
        rect = wt.RECT()
        if hwnd and ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            lx = int(round((sx - rect.left) / dpr))
            ly = int(round((sy - rect.top) / dpr))
        else:
            local_pt = self.mapFromGlobal(QPoint(int(round(sx / dpr)), int(round(sy / dpr))))
            lx, ly = local_pt.x(), local_pt.y()
        return self._hit_test_resize_border(lx, ly)

    def _hit_test_resize_border(self, lx: int, ly: int) -> int:
        """Return Win32 WM_NCHITTEST edge/corner code for frameless window drag-resizing."""
        if self.isMaximized() or self.isFullScreen():
            return 0
        w, h = self.width(), self.height()
        if lx < 0 or ly < 0 or lx >= w or ly >= h:
            return 0
        edge = 7
        top_edge = 4
        if self.topbar.isVisible() and ly < (self.topbar.y() + self.topbar.height()):
            min_btn_x = self.btn_min.mapTo(self, QPoint(0, 0)).x()
            if min_btn_x > 0 and lx >= min_btn_x:
                edge = 2
                top_edge = 2
        left = lx < edge
        right = lx >= (w - edge)
        top = ly < top_edge
        bottom_edge = 3 if self._session_handle else edge
        bottom = ly >= (h - bottom_edge)
        if top and left:
            return 13  # HTTOPLEFT
        if top and right:
            return 14  # HTTOPRIGHT
        if bottom and left:
            return 16  # HTBOTTOMLEFT
        if bottom and right:
            return 17  # HTBOTTOMRIGHT
        if left:
            return 10  # HTLEFT
        if right:
            return 11  # HTRIGHT
        if top:
            return 12  # HTTOP
        if bottom:
            return 15  # HTBOTTOM
        return 0

    def nativeEvent(self, eventType, message):
        # Capture Windows WM_NCHITTEST (frameless resize borders) + WM_SETCURSOR while cursor hidden
        if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            import ctypes
            import ctypes.wintypes as wt

            msg = ctypes.cast(int(message), ctypes.POINTER(wt.MSG)).contents
            if msg.message == 0x0084 and not self.isMaximized() and not self.isFullScreen():
                sx = ctypes.c_short(msg.lParam & 0xFFFF).value
                sy = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
                ht = self._hit_test_screen_point(sx, sy)
                if ht:
                    return True, ht
            if msg.message == WM_SETCURSOR and self._pcm_engine.is_cursor_hidden and not self._editor_open:
                hide_win32_cursor()
                return True, 1
            if msg.message == WM_INPUT and self._raw_keyboard_hwnd:
                if is_foreground_for_window(self._raw_keyboard_hwnd):
                    raw_ev = parse_wm_input_keyboard_lparam(msg.lParam)
                    if raw_ev is not None:
                        self._handle_raw_keyboard_event(raw_ev)
        return super().nativeEvent(eventType, message)

    def focusNextPrevChild(self, next: bool) -> bool:  # type: ignore[override]
        if self.settings_page.is_open:
            return False  # Tab must not reach the fields hidden behind the page
        # Keep Tab / Shift+Tab for the game or the phone instead of shifting Qt focus
        if not self._editor_open and (self.manager.effective_controls_enabled or self._can_type_on_phone()):
            return False
        return super().focusNextPrevChild(next)

    def _forward_fps_bar_mouse(self, event: QMouseEvent) -> bool:
        prev = self._preview_widget
        if prev is None or prev.hide_pointer or self._session_handle == 0 or self._editor_open:
            self._fps_drag_forwarded = False
            return False
        etype = event.type()
        if etype == QEvent.Type.MouseButtonPress and event.button() != Qt.MouseButton.LeftButton:
            return False
        if etype in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease) and not self._fps_drag_forwarded:
            return False
        pos = event.position()
        local_pos = QPointF(
            pos.x() + float(self.fps_bar.x() - self.viewport.x() - prev.x()),
            pos.y() + float(self.fps_bar.y() - self.viewport.y() - prev.y()),
        )
        forwarded = QMouseEvent(
            etype,
            local_pos,
            event.scenePosition(),
            event.globalPosition(),
            event.button(),
            event.buttons(),
            event.modifiers(),
        )
        if etype == QEvent.Type.MouseButtonPress:
            prev.mousePressEvent(forwarded)
            if prev.has_active_pointer:
                self._fps_drag_forwarded = True
                return True
            return False
        if etype == QEvent.Type.MouseMove:
            prev.mouseMoveEvent(forwarded)
            return True
        if etype == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            self._fps_drag_forwarded = False
            prev.mouseReleaseEvent(forwarded)
            return True
        return False

    def eventFilter(self, watched, event) -> bool:
        if watched is getattr(self, "fps_bar", None) and isinstance(event, QMouseEvent):
            if event.type() in (
                QEvent.Type.MouseButtonPress,
                QEvent.Type.MouseMove,
                QEvent.Type.MouseButtonRelease,
            ):
                if self._forward_fps_bar_mouse(event):
                    return True
        if watched is getattr(self, "popup", None):
            if event.type() == QEvent.Type.Show:
                self._set_popup_filter_installed(True)
            elif event.type() == QEvent.Type.Hide:
                self._set_popup_filter_installed(False)
        if watched is getattr(self, "sidebar", None) and event.type() in (
            QEvent.Type.Move,
            QEvent.Type.Resize,
            QEvent.Type.Show,
        ):
            self._position_controls_popup()
        return super().eventFilter(watched, event)

    def event(self, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.ShortcutOverride
            and not self._editor_open
            and self.manager.effective_controls_enabled
        ):
            ke = event if isinstance(event, QKeyEvent) else None
            if ke is None or ke.key() != Qt.Key.Key_F11:
                event.accept()
                return True
        return super().event(event)

    @staticmethod
    def _key_physical_id(event: QKeyEvent) -> Tuple[str, int]:
        sc = int(event.nativeScanCode() or 0)
        if sc > 0:
            return "sc", sc
        vk = int(event.nativeVirtualKey() or 0)
        if 0xA0 <= vk <= 0xA5:
            return "vk", vk
        return "qt", int(event.key())

    @staticmethod
    def _resolve_key_token(event: QKeyEvent) -> str:
        return resolve_qt_key_token(
            event.key(),
            event.text(),
            int(event.nativeVirtualKey() or 0),
            int(event.nativeScanCode() or 0),
        )

    def _dispatch_gameplay_token_press(self, phys_id: Tuple[str, int], resolved: str) -> bool:
        if self._editor_open or not resolved:
            return False
        if self.popup.isVisible() and self.manager.game_controls_enabled and self.manager.is_key_mapped(resolved):
            self._close_controls_popup(focus_viewport=True)
        modifier_already_held = resolved in MODIFIER_KEYS and resolved in self._active_key_tokens.values()
        self._active_key_tokens[phys_id] = resolved
        if modifier_already_held:
            return True
        if self._pcm_engine.play_pcm_input(resolved, True, is_repeat=False):
            return True
        if self.manager.on_key_event(resolved, True):
            return True
        return False

    def _dispatch_gameplay_token_release(self, phys_id: Tuple[str, int], fallback_token: str = "") -> bool:
        tok = self._active_key_tokens.pop(phys_id, "") or fallback_token
        if not tok:
            return False
        if tok in MODIFIER_KEYS and tok in self._active_key_tokens.values():
            return True
        handled = self._pcm_engine.play_pcm_input(tok, False, is_repeat=False)
        if not handled or tok in self.manager.pressed_keys:
            if self.manager.on_key_event(tok, False):
                handled = True
        return handled

    def _handle_raw_keyboard_event(self, ev: RawKeyboardEvent) -> bool:
        if not ev.is_down:
            if ev.phys_id in self._active_key_tokens or self._should_use_raw_keyboard():
                self._dispatch_gameplay_token_release(ev.phys_id, ev.token)
                return True
            return False
        if not self._should_use_raw_keyboard():
            return False
        if ev.phys_id in self._active_key_tokens:
            return True
        if ev.token == "F11":
            return False
        if (
            ev.token == "F4"
            and "Alt" in self._active_key_tokens.values()
            and not self.manager.is_key_mapped("F4")
        ):
            return False
        if self.popup.isVisible():
            if self.manager.game_controls_enabled and self.manager.is_key_mapped(ev.token):
                self._dispatch_gameplay_token_press(ev.phys_id, ev.token)
                return True
            return False
        self._dispatch_gameplay_token_press(ev.phys_id, ev.token)
        return True

    def _dispatch_gameplay_key_press(self, event: QKeyEvent, tok: Optional[str] = None) -> bool:
        if self._editor_open or event.isAutoRepeat():
            return False
        resolved = tok if tok is not None else self._resolve_key_token(event)
        if not resolved:
            return False
        return self._dispatch_gameplay_token_press(self._key_physical_id(event), resolved)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_F11 and not event.isAutoRepeat():
            self._toggle_fullscreen()
            return
        if event.key() == Qt.Key.Key_Escape and self.settings_page.is_open:
            self.settings_page.request_close()
            return
        typing = self._can_type_on_phone()
        if not event.isAutoRepeat():
            self._key_began_typing = typing
        elif self._key_began_typing != typing:
            event.accept()  # W still held from running must not write "wwww" once a text box opens
            return
        if typing and self._typing.handle_key(event):
            event.accept()
            return
        if self._should_use_raw_keyboard():
            if (
                event.key() == Qt.Key.Key_F4
                and bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
                and not self.manager.is_key_mapped("F4")
            ):
                super().keyPressEvent(event)
                return
            if not self.popup.isVisible() or self.manager.is_key_mapped(self._resolve_key_token(event)):
                event.accept()
                return
        if self._dispatch_gameplay_key_press(event):
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if self._should_use_raw_keyboard():
            event.accept()
            return
        if not self._editor_open and not event.isAutoRepeat():
            phys_id = self._key_physical_id(event)
            fallback = resolve_qt_key_token(
                event.key(),
                event.text(),
                int(event.nativeVirtualKey() or 0),
                int(event.nativeScanCode() or 0),
            )
            if self._dispatch_gameplay_token_release(phys_id, fallback):
                event.accept()
                return
        super().keyReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self._editor_open:
            delta = int(event.angleDelta().y())
            if delta and self.manager.on_mouse_wheel(delta):
                event.accept()
                return
        super().wheelEvent(event)

    def changeEvent(self, event: QEvent) -> None:
        etype = event.type()
        if etype == QEvent.Type.ActivationChange:
            if not self.isActiveWindow():
                self._active_key_tokens.clear()
                self._pcm_engine.set_pcm_cursor_hidden(False)
                self._pcm_engine.clear_all_inputs()
                self.manager.release_all_active()
                if self._preview_widget is not None:
                    self._preview_widget.release_direct_pointer()
            else:
                if not self.manager.is_mouse_captured:
                    self._pcm_engine.set_pcm_cursor_hidden(False)
                if (
                    not self._editor_open
                    and not self.settings_page.is_open
                    and self._session_handle != 0
                    and not self.popup.isVisible()
                    and QApplication.activePopupWidget() is None
                    and QApplication.activeModalWidget() is None
                ):
                    self.viewport.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
                self._sync_pcm_geometry()
        elif etype == QEvent.Type.WindowStateChange:
            if self.isMinimized():
                self._pcm_engine.clear_all_inputs()
                self._cancel_direct_pointer()
            self._sync_maximize_button()
            self._position_controls_popup()
            QTimer.singleShot(0, self.viewport.sync_overlay_bounds)
            QTimer.singleShot(0, self._position_controls_popup)
        super().changeEvent(event)

    def _remove_native_hit_filter(self) -> None:
        if self._native_hit_filter is not None:
            app = QApplication.instance()
            if app is not None:
                try:
                    app.removeNativeEventFilter(self._native_hit_filter)
                except Exception:
                    pass
            self._native_hit_filter = None

    def _prompt_close(self) -> None:
        if self._closing:
            return
        self.close()

    def closeEvent(self, event) -> None:
        if self._can_close:
            self._set_popup_filter_installed(False)
            super().closeEvent(event)
            return
        if self._closing:
            event.ignore()
            return

        self._closing = True
        self._remember_window()
        self._set_popup_filter_installed(False)
        self._remove_native_hit_filter()
        self._set_stream_timer_active(False)
        self._capture_poll_timer.stop()
        self._scan_timer.stop()
        self._tick_timer.stop()
        self.gamepad_poller.stop()
        self.manager.release_all_active()
        self.manager.set_session_ready(False)
        close_hwnd = int(self.winId()) if self.testAttribute(Qt.WidgetAttribute.WA_WState_Created) else 0
        self._sync_ime_enabled(False, close_hwnd)
        self._sync_raw_keyboard(False, close_hwnd)
        self.manager.set_bridge_adapter(NullTouchAdapter())
        try:
            self._pcm_engine.stop()
        except Exception:
            pass
        if QApplication.platformName() == "offscreen":
            try:
                self._viewer_session.stop()
            except Exception:
                pass
        if self._preview_widget is not None:
            self._preview_widget.release_direct_pointer()
        self._fps_drag_forwarded = False

        # In headless tests cleanup synchronously so TemporaryDirectory fixtures never race daemon threads.
        if QApplication.platformName() == "offscreen":
            view = self._reset_session()
            if view is not None:
                view.stop()
            self._touch.stop()
            self._can_close = True
            super().closeEvent(event)
            return

        # Hide everything at once, then stop scrcpy and the touch link off the GUI thread.
        self._start_background_close()
        event.ignore()

    def _start_background_close(self) -> None:
        self.popup.hide()
        self.fps_bar.hide()
        self.viewport.overlay.hide()
        self.viewport.editor_canvas.hide()
        self.hide()

        view, self._view = self._view, None
        self._session_handle = 0
        workers = [t for t in self._pending_workers if t.is_alive()]

        def cleanup_worker() -> None:
            for stop in (
                *((view.stop,) if view is not None else ()),
                *(lambda t=t: t.join(timeout=2.5) for t in workers),
                self._viewer_session.stop,
                self._touch.stop,
            ):
                try:
                    stop()
                except Exception:
                    _LOG.exception("shutdown step failed")
            self._closeReady.emit()

        threading.Thread(target=cleanup_worker, daemon=True).start()

    def _on_close_ready(self) -> None:
        self._can_close = True
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    # ---- Android phones: list, mirror, touch ----
    def _update_stream_button_state(self) -> None:
        if self._session_handle:
            self.btn_start_stream.setText("Dừng")
            self.btn_start_stream.setEnabled(not self._stream_busy)
            self.btn_refresh_device.setEnabled(False)
            self.cmb_device.setEnabled(False)
        else:
            self.btn_start_stream.setText("Bắt đầu")
            ready = not self._stream_busy and not self._closing
            self.btn_start_stream.setEnabled(bool(self.cmb_device.currentData()) and ready)
            self.btn_refresh_device.setEnabled(ready)
            self.cmb_device.setEnabled(ready)

    def _open_settings_page(self) -> None:
        if self._closing:
            return
        self._close_controls_popup()
        self.settings_page.open_page()
        self.viewport.sync_layers()
        self._update_keymap_readiness()

    def _on_settings_page_closed(self) -> None:
        self.viewport.sync_layers()
        if not self._editor_open:
            self.viewport.setFocus(Qt.FocusReason.OtherFocusReason)
        self._update_keymap_readiness()

    def _on_settings_saved(self) -> None:
        page = self.settings_page
        self.manager.set_mirror_settings(page.performance.value(), page.display.value(), page.graphics.value())
        if not self.manager.performance.show_fps:
            self._set_fps_display(None)
        self._touch.set_screen_off(self.manager.graphics.screen_off)
        self._restart_outdated_mirror()

    def _restart_outdated_mirror(self) -> None:
        """scrcpy takes its settings only when it starts: start it again if the saved ones ask for another picture."""
        same = all(new.same_mirror(old) for new, old in zip(self.manager.mirror_settings, self._mirror_settings))
        if self._session_handle and not same:
            self._resume_serial = str(self.cmb_device.currentData() or "")
            self._end_session()

    def _spawn_worker(self, fn: Callable[[], None]) -> threading.Thread:
        self._pending_workers = [t for t in self._pending_workers if t.is_alive()]
        t = threading.Thread(target=fn, daemon=True)
        self._pending_workers.append(t)
        t.start()
        return t

    def refresh_devices(self) -> None:
        """Start over from "Đang dò"; a usable phone is back as soon as the scan sees it."""
        if self._closing or self._stream_busy or self._session_handle:
            return
        self._show_devices([])
        self._scan_devices()

    def _scan_devices(self) -> None:
        """Look for phones; the window only changes when the result does."""
        if self._closing or self._refresh_busy or self._stream_busy or self._session_handle:
            return
        self._refresh_busy = True

        def worker() -> None:
            devices: List[AndroidDevice] = []
            err = ""
            try:
                devices = self._phone.list_devices()
            except (AdbError, OSError) as exc:
                err = str(exc)
            if not self._closing:
                self._devicesRefreshed.emit(devices, err)

        self._spawn_worker(worker)

    def _on_devices_refreshed(self, devices: List[AndroidDevice], err: str) -> None:
        self._refresh_busy = False
        seen = err or ", ".join(f"{d.name}={d.state}" for d in devices) or "none"
        if seen != self._last_scan:
            # The window only says "Đang dò"; why a phone is not usable is found here.
            self._last_scan = seen
            if err:
                log_error_cause(_LOG, "Listing phones failed", cause=err)
            else:
                _LOG.info("phones: %s", seen)
        if self._stream_busy or self._session_handle:
            return  # mirroring began while this scan was running
        self._show_devices([d for d in devices if d.is_ready])
        resume, self._resume_serial = self._resume_serial, ""
        if resume and self.cmb_device.currentData() == resume:
            self.start_stream()

    def _show_devices(self, devices: List[AndroidDevice]) -> None:
        """Offer these phones: "Sẵn sàng" when there is one, "Đang dò" when there is none."""
        box = self.cmb_device
        self._last_serial = str(box.currentData() or self._last_serial)
        offered = [(box.itemText(i), box.itemData(i)) for i in range(box.count())]
        if offered != [(d.name, d.serial) for d in devices]:
            wanted = self._last_serial
            box.clear()
            for d in devices:
                box.addItem(d.name, d.serial)
            if devices:
                box.setCurrentIndex(max(0, box.findData(wanted)))
        self.viewport.show_idle("Sẵn sàng" if devices else "Đang dò")
        self._update_stream_button_state()

    def _toggle_stream(self) -> None:
        if self._closing or self._stream_busy:
            return
        if self._session_handle:
            self._end_session()
        else:
            self.start_stream()

    def start_stream(self) -> None:
        serial = str(self.cmb_device.currentData() or "")
        if self._stream_busy or self._session_handle or not serial:
            return
        self._stream_busy = True
        self._session_count += 1
        session = self._opening_session = self._session_count
        self._early_view_events = []
        self._picture_shown = False
        settings = self._mirror_settings = self.manager.mirror_settings
        self._update_stream_button_state()

        self._preview_widget = NativePreviewWidget(
            can_direct_touch=lambda: (
                not self._closing
                and not self._editor_open
                and not self._pcm_engine.is_cursor_hidden
                and self._touch.is_ready
            ),
            on_direct_touch=self._on_direct_touch,
            on_mapped_mouse_button=self._on_preview_mouse_button,
        )
        self.viewport.hide_idle()
        self.viewport.set_viewport_content(self._preview_widget)
        self.manager.set_bridge_adapter(self._touch)
        parent_hwnd = self._preview_widget.hwnd()

        def worker() -> None:
            view: Optional[ScrcpyView] = None
            err = ""
            try:
                view = self._phone.open_view(
                    serial, parent_hwnd, lambda event: self._viewEventReceived.emit(session, event), *settings
                )
            except (AdbError, OSError) as exc:
                err = str(exc)
                log_error_cause(_LOG, "Starting scrcpy failed", cause=err, serial=serial)
            self._sessionCreated.emit(session, view, err)

        self._spawn_worker(worker)

    def _on_session_created(self, session: int, view: Optional[ScrcpyView], err: str) -> None:
        if session != self._opening_session or self._closing:
            if view is not None:
                self._spawn_worker(view.stop)
            return
        if view is None:
            self._end_session()
            return
        self._stream_busy = False
        self._view = view
        self._session_handle = session
        self._set_stream_timer_active(True)
        self._touch.set_screen_off(self.manager.graphics.screen_off)
        self._touch.start(str(self.cmb_device.currentData() or ""), stay_awake=self._mirror_settings[2].stay_awake)
        view.set_landscape(self.manager.force_landscape)
        self._capture_poll_timer.start()
        self._update_stream_button_state()
        self._update_keymap_readiness()
        if not self.settings_page.is_open:
            self.viewport.setFocus(Qt.FocusReason.OtherFocusReason)
        early, self._early_view_events = self._early_view_events, []
        for event in early:
            self._on_view_event(session, event)
        self._restart_outdated_mirror()

    def _on_view_event(self, session: int, event: ViewEvent) -> None:
        if session != self._opening_session or self._closing:
            return
        if self._view is None:  # scrcpy was faster than the thread that started it
            self._early_view_events.append(event)
            return
        assert self._preview_widget is not None
        if event.kind == "window":
            self._preview_widget.attach_view(event.value)
        elif event.kind == "shown":
            self._picture_shown = True
            self._preview_widget.sync_view_layout()
            self._sync_audio()
        elif event.kind == "size":
            self._apply_screen_size(*event.value)
        elif event.kind == "app":
            _LOG.info("app on the phone: %s", event.value)
            self._phone_app = event.value
            self._follow_phone_app()
        elif event.kind == "keyboard":
            _LOG.info("keyboard on the phone: %s", "open" if event.value else "closed")
            self._phone_keyboard_open = event.value
            self._update_keymap_readiness()
        elif event.kind == "fps":
            self._set_fps_display(event.value)
        elif event.kind == "load":
            self.phone_load.show_load(event.value)
        elif event.kind == "no_audio":
            self._set_bridge_status_display(
                "Chưa đưa được âm thanh sang máy tính (cần Android 11 trở lên).", is_error=True
            )
        elif event.kind == "ended":
            self._on_view_ended(event.value, event.text)

    def _on_view_ended(self, code: Optional[int], reason: str) -> None:
        log_error_cause(_LOG, "scrcpy ended by itself", cause=reason, exit_code=code)
        self._end_session()

    def _poll_view(self) -> None:
        if self._preview_widget is not None:
            self._preview_widget.sync_view_layout()

    def _set_stream_timer_active(self, active: bool) -> None:
        if active and not self._stream_timer_acquired:
            acquire_high_res_timer()
            set_stream_execution_state(True)
            self._stream_timer_acquired = True
        elif not active and self._stream_timer_acquired:
            set_stream_execution_state(False)
            release_high_res_timer()
            self._stream_timer_acquired = False

    def _is_keymap_session_ready(self) -> bool:
        # Keymap play needs a live touch link, a landscape screen (Free Fire), the picture in view and no open text box.
        # Apps without keys keep their readiness: losing it lifts the finger, maybe in the middle of a swipe.
        return (
            not self._closing
            and not self.settings_page.is_open
            and self._session_handle != 0
            and not self._stream_busy
            and self._touch.is_ready
            and self._touch_geometry.can_map
            and self._touch_geometry.video_width > self._touch_geometry.video_height
            and not (self._phone_keyboard_open and self.manager.has_keymap)
        )

    def _update_keymap_readiness(self) -> None:
        self._last_pcm_geom_key = None
        self.manager.set_session_ready(self._is_keymap_session_ready())
        self._sync_pcm_geometry()

    _TOUCH_STATUS_TEXTS = {
        "connecting": "Đang kết nối cảm ứng…",
        "reconnecting": "Đang kết nối lại cảm ứng…",
        "ready": "",
        "blocked": (
            "Điện thoại đang chặn điều khiển. Bật Gỡ lỗi USB (Cài đặt bảo mật) trong Tuỳ chọn nhà phát triển "
            "rồi khởi động lại điện thoại."
        ),
        "failed": "Chưa kết nối được cảm ứng. Mở khoá điện thoại, kiểm tra cáp rồi bấm Dừng và Bắt đầu lại.",
    }

    def _on_touch_status(self, status: TouchStatus) -> None:
        if self._closing or not self._session_handle:
            return
        if status.state != "blocked":
            self._cancel_direct_pointer()
            self._pcm_engine.set_pcm_cursor_hidden(False)
        self._set_bridge_status_display(
            self._TOUCH_STATUS_TEXTS[status.state], is_error=status.state in ("blocked", "failed")
        )
        self._update_keymap_readiness()

    def _apply_screen_size(self, width: int, height: int, dpi: int) -> None:
        """The phone turned (or this is its first size): refit the picture and the touches inside the same window."""
        self._touch_geometry = TouchGeometry(width, height, 0, dpi)
        if self._preview_widget is not None:
            self._preview_widget.release_direct_pointer()
            self._preview_widget.set_touch_geometry(self._touch_geometry)
        self.manager.release_all_active()
        self._touch.set_screen_size(width, height)
        self.viewport.set_video_size(width, height)
        self._update_keymap_readiness()

    def _follow_phone_app(self) -> None:
        """Each app on the phone has its own keymap; one with unsaved changes stays until the editor closes."""
        if self._editor_open and self.editor_panel.has_changes:
            return
        if self.manager.open_game(self._phone_app or FREE_FIRE):
            if self._editor_open:
                self.editor_panel.begin_session()
            self._update_keymap_readiness()

    def _reset_session(self) -> Optional[ScrcpyView]:
        """Forget the running mirror and hand back its scrcpy, still to be stopped."""
        self._set_stream_timer_active(False)
        self._capture_poll_timer.stop()
        self._active_key_tokens.clear()
        self._pcm_engine.set_pcm_cursor_hidden(False)
        self._pcm_engine.clear_all_inputs()
        self.manager.release_all_active()
        self.manager.set_bridge_adapter(NullTouchAdapter())
        if self._preview_widget is not None:
            self._preview_widget.set_hide_pointer(False)
            self._preview_widget.release_direct_pointer()
            self._preview_widget.detach_view()
        self._fps_drag_forwarded = False
        view, self._view = self._view, None
        self._opening_session = 0
        self._session_handle = 0
        self._early_view_events = []
        self._picture_shown = False
        self._touch_geometry = TouchGeometry()
        self._phone_app = ""
        self._phone_keyboard_open = False
        self._follow_phone_app()
        self._set_fps_display(None)
        self.phone_load.show_load(None)
        self._set_bridge_status_display("")
        self._update_keymap_readiness()
        return view

    def _end_session(self) -> None:
        """However the mirror ended, go back to "Đang dò" and look for phones again."""
        self._stream_busy = True
        view = self._reset_session()
        if view is not None:
            # Before the preview goes away: the scrcpy window lives inside it.
            view.stop()
        self._preview_widget = None
        self.viewport.set_viewport_content(None)
        if self.isFullScreen():
            self._toggle_fullscreen()
        self._show_devices([])

        def worker() -> None:
            self._touch.stop()
            if not self._closing:
                self._sessionReleased.emit()

        self._spawn_worker(worker)

    def _on_session_released(self) -> None:
        self._stream_busy = False
        self.refresh_devices()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._pcm_engine.is_cursor_hidden:
            self._pcm_engine.set_pcm_cursor_hidden(False)
        if not (self.isMaximized() or self.isFullScreen() or self.isMinimized()):
            self._normal_size = (self.width() - self._editor_width_delta, self.height())
        self._position_controls_popup()
        self.settings_page.setGeometry(self.rect())
        self.viewport.sync_overlay_bounds()

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        if self._pcm_engine.is_cursor_hidden:
            self._pcm_engine.set_pcm_cursor_hidden(False)
        self._sync_pcm_geometry()

    def _on_sidebar_landscape_toggled(self, on: bool) -> None:
        self.manager.set_force_landscape(on)
        if self._view is not None:
            self._view.set_landscape(on)

    def _on_sidebar_audio_toggled(self, checked: bool) -> None:
        if hasattr(self.manager, "set_audio_to_pc"):
            self.manager.set_audio_to_pc(bool(checked))

    def _on_sidebar_volume_changed(self, value: int) -> None:
        if hasattr(self.manager, "set_audio_volume"):
            self.manager.set_audio_volume(int(value), save=False)

    def _on_sidebar_volume_committed(self, value: int) -> None:
        if hasattr(self.manager, "set_audio_volume"):
            self.manager.set_audio_volume(int(value), save=True)

    def _on_audio_preference_changed(self) -> None:
        want = bool(getattr(self.manager, "audio_to_pc", True))
        if self.sw_audio_to_pc.isChecked() != want:
            self.sw_audio_to_pc.blockSignals(True)
            self.sw_audio_to_pc.setChecked(want)
            self.sw_audio_to_pc.blockSignals(False)
        self.sld_audio_volume.setVisible(want)
        want_vol = max(0, min(100, int(getattr(self.manager, "audio_volume", 100))))
        if self.sld_audio_volume.value() != want_vol:
            self.sld_audio_volume.blockSignals(True)
            self.sld_audio_volume.setValue(want_vol)
            self.sld_audio_volume.blockSignals(False)
        self._sync_audio()

    def _sync_audio(self) -> None:
        """Bring phone sound in line with the sidebar switch and slider while a mirror is running."""
        view = self._view
        if view is None or not self._picture_shown or self._closing:
            return
        view.set_volume(self.manager.audio_volume / 100.0)
        # Read the switch again inside the worker: after quick flips the last one to run must win.
        self._spawn_worker(lambda: view.set_audio(self.manager.audio_to_pc, self.manager.audio_volume / 100.0))

    def _sync_fps_bar_visibility(self) -> None:
        self.lbl_bridge_status.setVisible(bool(self.lbl_bridge_status.text()))
        want = bool(self.lbl_fps.text() or self.lbl_bridge_status.text())
        if want and not self.fps_bar.isVisible():
            self.fps_bar.show()
            QTimer.singleShot(0, self.viewport.sync_overlay_bounds)
        elif not want and self.fps_bar.isVisible():
            self.fps_bar.hide()
            self.viewport.sync_overlay_bounds()
            QTimer.singleShot(0, self.viewport.sync_overlay_bounds)

    def _set_bridge_status_display(self, text: str, *, is_error: bool = False) -> None:
        color = "#FF8A80" if is_error else "#B4C0D2"
        self.lbl_bridge_status.setStyleSheet(f"color: {color}; background: transparent; border: none;")
        if self.lbl_bridge_status.text() != text:
            self.lbl_bridge_status.setText(text)
        self._sync_fps_bar_visibility()

    def _set_fps_display(self, fps: Optional[float]) -> None:
        if fps is None or not self.manager.performance.show_fps:
            self.lbl_fps.setText("")
            self._sync_fps_bar_visibility()
            return
        val = max(0.0, float(fps))
        text = f"FPS {val:.0f}"
        if self.lbl_fps.text() != text:
            self.lbl_fps.setText(text)
        self._sync_fps_bar_visibility()

    def _is_in_topbar(self, pos: QPoint) -> bool:
        return self.topbar.isVisible() and self.topbar.rect().contains(self.topbar.mapFrom(self, pos))

    # ---- Topbar Drag / Maximize / Fullscreen ----
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if not self.popup.geometry().contains(event.pos()):
                self._close_controls_popup()
            if self._is_in_topbar(event.pos()) and not self.isMaximized() and not self.isFullScreen():
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._is_in_topbar(event.pos()) and not self.isFullScreen():
            child = self.childAt(event.pos())
            if child in (None, self.topbar, self.lbl_app_name, self.lbl_dev, self._topbar_spacer):
                self._toggle_maximize()
        super().mouseDoubleClickEvent(event)

    def _sync_maximize_button(self) -> None:
        if self.isMaximized():
            self.btn_max.set_asset("TitlebarRestore")
            self.btn_max.setToolTip("Restore")
        else:
            self.btn_max.set_asset("TitlebarMaximize")
            self.btn_max.setToolTip("Maximize")

    def _toggle_maximize(self) -> None:
        if self.isMaximized():
            self._show_normal()
        else:
            self.showMaximized()
        self._sync_maximize_button()
        QTimer.singleShot(0, self.viewport.sync_overlay_bounds)
        QTimer.singleShot(0, self._position_controls_popup)

    def _toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            restore_max = self._was_maximized_before_fullscreen
            self._was_maximized_before_fullscreen = False
            if restore_max:
                self.showMaximized()
            else:
                self._show_normal()
            self.topbar.show()
            self.sidebar.show()
            self.btn_controls.setVisible(True)
            self.btn_fullscreen.set_asset("SidebarFullScreen")
            QTimer.singleShot(0, self._position_controls_popup)
        else:
            self._was_maximized_before_fullscreen = self.isMaximized()
            self._close_controls_popup()
            self.topbar.hide()
            self.showFullScreen()
            self.btn_fullscreen.set_asset("SidebarExitFullScreen")
        self._sync_maximize_button()
        QTimer.singleShot(0, self.viewport.sync_overlay_bounds)

    # ---- Sidebar Game Controls Popup & Controls Editor ----
    def _set_popup_filter_installed(self, enabled: bool) -> None:
        app = QApplication.instance()
        if app is None:
            self._popup_filter_installed = False
            return
        want = bool(enabled) and not self._closing
        if want == self._popup_filter_installed:
            return
        if want:
            app.installEventFilter(self._popup_dismiss_filter)
        else:
            app.removeEventFilter(self._popup_dismiss_filter)
        self._popup_filter_installed = want

    def _is_viewport_widget(self, widget: Optional[QWidget]) -> bool:
        if widget is None:
            return False
        return (
            widget is self.viewport
            or self.viewport.isAncestorOf(widget)
            or widget is self.fps_bar
            or self.fps_bar.isAncestorOf(widget)
        )

    def _is_inside_popup_ui(self, widget: Optional[QWidget]) -> bool:
        if widget is None:
            return False
        return (
            widget is self.popup
            or self.popup.isAncestorOf(widget)
            or widget is self.btn_controls
            or self.btn_controls.isAncestorOf(widget)
        )

    def _close_controls_popup(self, *, focus_viewport: bool = False) -> bool:
        if not hasattr(self, "popup") or not self.popup.isVisible():
            self._set_popup_filter_installed(False)
            return False
        self.popup.hide()
        self.btn_controls.set_highlighted(False)
        self._sync_pcm_geometry()
        if focus_viewport and not self._editor_open:
            self.viewport.setFocus(Qt.FocusReason.OtherFocusReason)
        return True

    def _handle_popup_app_event(self, watched, event) -> bool:
        if self._closing or self._editor_open or not self.popup.isVisible():
            return False
        if not isinstance(watched, QWidget):
            return False
        etype = event.type()
        if etype in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            active_popup = QApplication.activePopupWidget()
            if active_popup is not None and watched.window() is active_popup:
                global_pos = event.globalPosition().toPoint()
                if active_popup.rect().contains(active_popup.mapFromGlobal(global_pos)):
                    return False
                local_in_win = self.mapFromGlobal(global_pos)
                if self.rect().contains(local_in_win):
                    target = self.childAt(local_in_win)
                    if not self._is_inside_popup_ui(target):
                        self._close_controls_popup(focus_viewport=self._is_viewport_widget(target))
                return False
            if watched.window() is not self:
                return False
            if self._is_inside_popup_ui(watched):
                return False
            self._close_controls_popup(focus_viewport=self._is_viewport_widget(watched))
            return False

        if etype == QEvent.Type.KeyPress and isinstance(event, QKeyEvent) and not event.isAutoRepeat():
            if self._should_use_raw_keyboard():
                return False
            if watched.window() is not self:
                return False
            if event.key() == Qt.Key.Key_F11:
                return False
            if isinstance(watched, QLineEdit) or isinstance(QApplication.focusWidget(), QLineEdit):
                return False
            tok = self._resolve_key_token(event)
            if tok and self.manager.game_controls_enabled and self.manager.is_key_mapped(tok):
                self._close_controls_popup(focus_viewport=True)
                self._dispatch_gameplay_key_press(event, tok)
                event.accept()
                return True
        return False

    def _position_controls_popup(self) -> None:
        if not hasattr(self, "popup") or not self.popup.isVisible():
            return
        self._place_controls_popup()
        self.popup.raise_()

    def _place_controls_popup(self) -> None:
        central = self.centralWidget()
        if central is not None and central.layout() is not None:
            central.layout().activate()
        body = self.sidebar.parentWidget()
        if body is not None and body.layout() is not None:
            body.layout().activate()
        self.popup.adjustSize()
        min_y = (
            self.topbar.mapTo(self, QPoint(0, 0)).y() + self.topbar.height() + 4
            if self.topbar.isVisible()
            else 6
        )
        if self.sidebar.isVisible():
            sb_pos = self.sidebar.mapTo(self, QPoint(0, 0))
            x = sb_pos.x() - self.popup.width() - 4
            y = sb_pos.y() + 6
        else:
            x = self.width() - self.popup.width() - 5
            y = min_y + 2
        max_x = max(4, self.width() - self.popup.width() - 4)
        max_y = max(min_y, self.height() - self.popup.height() - 4)
        self.popup.move(max(4, min(x, max_x)), max(min_y, min(y, max_y)))

    def _toggle_controls_popup(self) -> None:
        if self._close_controls_popup(focus_viewport=(self._session_handle != 0)):
            return
        self.popup.sync_from_manager()
        self._place_controls_popup()
        self.popup.show()
        self.popup.raise_()
        self.btn_controls.set_highlighted(True)
        self._sync_pcm_geometry()

    def open_controls_editor(self) -> None:
        if self._editor_open:
            return
        self.popup.hide()
        self._active_key_tokens.clear()
        self._pcm_engine.set_pcm_cursor_hidden(False)
        self._pcm_engine.clear_all_inputs()
        self.manager.release_all_active()
        if self._preview_widget is not None:
            self._preview_widget.set_hide_pointer(False)
            self._preview_widget.release_direct_pointer()
        self._fps_drag_forwarded = False
        self._editor_open = True
        self._sync_pcm_geometry()
        self.sidebar.hide()
        self.editor_panel.set_usb_handler_average(self._viewer_session.send_ewma_ms)
        self.editor_panel.begin_session()
        self.editor_panel.show()
        w, h = self._normal_size
        avail = self.screen().availableGeometry()
        delta = max(0, min(self.editor_panel.width() - self.sidebar.width(), avail.width() - w))
        self._editor_width_delta = delta
        if not self.isMaximized() and not self.isFullScreen():
            if self.x() + w + delta > avail.right() + 1:
                self.move(max(avail.left(), avail.right() + 1 - (w + delta)), self.y())
            self.resize(w + delta, h)
        self.setMinimumWidth(self._MIN_SIZE[0] + delta)
        self.viewport.overlay.set_suppressed(True)
        self.viewport.editor_canvas.show()
        self.viewport.editor_canvas.raise_()
        QTimer.singleShot(0, self.viewport.sync_overlay_bounds)

    def close_controls_editor(self) -> None:
        if not self._editor_open:
            return
        self._editor_open = False
        self._ime_gameplay_state: Optional[Tuple[int, bool]] = None
        self.editor_panel.hide()
        self.viewport.editor_canvas.hide()
        self.viewport.overlay.set_suppressed(False)
        self.sidebar.show()
        self.btn_controls.setVisible(True)
        w, h = self._normal_size
        self._editor_width_delta = 0
        self.setMinimumWidth(self._MIN_SIZE[0])
        if not self.isMaximized() and not self.isFullScreen():
            self.resize(w, h)
        self.btn_controls.set_highlighted(False)
        self.activateWindow()
        self.viewport.setFocus(Qt.FocusReason.OtherFocusReason)
        self._follow_phone_app()
        self._update_keymap_readiness()
        QTimer.singleShot(0, self.viewport.sync_overlay_bounds)

    def _set_editor_tab(self, gamepad: bool) -> None:
        self.viewport.editor_canvas.set_gamepad_tab(False)
