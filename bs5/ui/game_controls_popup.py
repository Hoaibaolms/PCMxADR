"""BlueStacks 5 Game Controls sidebar popup (exact recreation of PlrSidebar.qml iGameControlsPopupComponent)."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from bs5.core.cfg_schema import get_pan_mouse_sensitivity_pct
from bs5.core.manager import ImapManager
from bs5.ui.app_cursor import app_hand_cursor
from bs5.ui.theme import (
    MouseSensitivitySlider,
    SensitivityStepper,
    ToggleSwitch,
    UiColors,
    load_pixmap,
    ui_font,
)


class GameControlsPopup(QFrame):
    """Popup anchored immediately left of the sidebar Game controls icon (Screenshot 1)."""

    openEditorRequested = Signal()

    def __init__(self, manager: ImapManager, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.manager = manager
        self.setObjectName("GameControlsPopup")
        self.setFixedWidth(232)
        self.setStyleSheet(
            f"""
            QFrame#GameControlsPopup {{
                background-color: {UiColors.PRIMARY_70};
                border: 1px solid {UiColors.PRIMARY_60};
                border-radius: 4px;
            }}
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(10)

        # Row 1: Game controls [Switch]
        r1 = QHBoxLayout()
        r1.setSpacing(6)
        lbl_gc = QLabel("Game controls")
        lbl_gc.setFont(ui_font(13, bold=True))
        lbl_gc.setStyleSheet(f"color: {UiColors.PRIMARY_10};")
        self.sw_game_controls = ToggleSwitch(self.manager.game_controls_enabled)
        self.sw_game_controls.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.sw_game_controls.toggled.connect(self._on_game_controls_toggled)
        r1.addWidget(lbl_gc)
        r1.addStretch(1)
        r1.addWidget(self.sw_game_controls)
        root.addLayout(r1)

        # Row 2: Opacity slider for mapped key buttons
        r2 = QHBoxLayout()
        r2.setSpacing(10)
        lbl_op = QLabel("Opacity")
        lbl_op.setFont(ui_font(12))
        lbl_op.setStyleSheet(f"color: {UiColors.PRIMARY_10};")
        self.slider_opacity = QSlider(Qt.Orientation.Horizontal)
        self.slider_opacity.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.slider_opacity.setRange(0, 100)
        self.slider_opacity.setValue(int(round(self.manager.overlay_opacity * 100)))
        self.slider_opacity.valueChanged.connect(self._on_opacity_changed)
        r2.addWidget(lbl_op)
        r2.addWidget(self.slider_opacity, 1)
        root.addLayout(r2)

        root.addWidget(self._divider())

        # Scheme dropdown
        lbl_scheme = QLabel("Scheme")
        lbl_scheme.setFont(ui_font(13, bold=True))
        lbl_scheme.setStyleSheet(f"color: {UiColors.PRIMARY_10};")
        root.addWidget(lbl_scheme)

        self.cmb_scheme = QComboBox()
        self.cmb_scheme.setFont(ui_font(12))
        self.cmb_scheme.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cmb_scheme.currentIndexChanged.connect(self._on_scheme_changed)
        root.addWidget(self.cmb_scheme)

        # Mouse sensitivity X & Y
        sens_row = QHBoxLayout()
        sens_row.setSpacing(6)
        lbl_x = QLabel("X")
        lbl_x.setFont(ui_font(12))
        lbl_y = QLabel("Y")
        lbl_y.setFont(ui_font(12))
        sx, sy = self.manager.get_pan_sensitivity()
        self.spin_x = SensitivityStepper(sx, minimum=0.01, maximum=10.0, step=0.01)
        self.spin_y = SensitivityStepper(sy, minimum=0.01, maximum=10.0, step=0.01)
        for stepper in (self.spin_x, self.spin_y):
            stepper.btn_up.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            stepper.btn_down.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.spin_x.valueChanged.connect(lambda v: self.manager.set_pan_sensitivity(sx=v))
        self.spin_y.valueChanged.connect(lambda v: self.manager.set_pan_sensitivity(sy=v))
        sens_row.addWidget(lbl_x)
        sens_row.addWidget(self.spin_x)
        sens_row.addStretch(1)
        sens_row.addWidget(lbl_y)
        sens_row.addWidget(self.spin_y)
        root.addLayout(sens_row)

        self.mouse_sensitivity = MouseSensitivitySlider()
        self.mouse_sensitivity.slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mouse_sensitivity.valueChanged.connect(
            lambda value: self.manager.set_pan_sensitivity(mouse_sensitivity_pct=value)
        )
        root.addWidget(self.mouse_sensitivity)

        root.addWidget(self._divider())

        # Controls editor clickable button row
        self.btn_editor = QPushButton("  Controls editor")
        self.btn_editor.setFont(ui_font(12))
        self.btn_editor.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_editor.setCursor(app_hand_cursor())
        self.btn_editor.setStyleSheet(
            f"""
            QPushButton {{
                background: transparent;
                border: none;
                text-align: left;
                color: {UiColors.PRIMARY_10};
                padding: 4px 0px;
            }}
            QPushButton:hover {{ color: {UiColors.ACCENT_HOVER}; }}
            """
        )
        self.btn_editor.setIcon(load_pixmap("EditIcon", 14, 14))
        self.btn_editor.clicked.connect(self._on_open_editor)
        root.addWidget(self.btn_editor)

        self.manager.add_change_listener(self.sync_from_manager)
        self.sync_from_manager()

    def _divider(self) -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {UiColors.PRIMARY_60}; border: none;")
        return line

    def sync_from_manager(self) -> None:
        self.sw_game_controls.blockSignals(True)
        self.sw_game_controls.setChecked(self.manager.game_controls_enabled)
        self.sw_game_controls.blockSignals(False)

        self.slider_opacity.blockSignals(True)
        self.slider_opacity.setValue(int(round(self.manager.overlay_opacity * 100)))
        self.slider_opacity.blockSignals(False)

        self.cmb_scheme.blockSignals(True)
        self.cmb_scheme.clear()
        for i, s in enumerate(self.manager.repo.schemes):
            name = s.get("Name", f"Scheme {i+1}")
            self.cmb_scheme.addItem(name)
        idx = self.manager.repo.active_scheme_index
        if idx >= 0:
            self.cmb_scheme.setCurrentIndex(idx)
        self.cmb_scheme.blockSignals(False)

        sx, sy = self.manager.get_pan_sensitivity()
        pan = self.manager.primary_pan_cfg
        has_pan = pan is not None
        self.spin_x.setEnabled(has_pan)
        self.spin_y.setEnabled(has_pan)
        self.mouse_sensitivity.setEnabled(has_pan)
        self.spin_x.set_value(sx, emit=False)
        self.spin_y.set_value(sy, emit=False)
        self.mouse_sensitivity.set_value(get_pan_mouse_sensitivity_pct(pan))

    def _on_game_controls_toggled(self, checked: bool) -> None:
        self.manager.set_game_controls_enabled(checked)

    def _on_opacity_changed(self, value: int) -> None:
        self.manager.set_overlay_opacity(value / 100.0)

    def _set_controls_for(self, mode: str) -> None:
        self.manager.set_controls_for(mode)

    def _on_scheme_changed(self, idx: int) -> None:
        if idx >= 0:
            self.manager.repo.select_scheme(idx)
            self.manager.reload_active_scheme()

    def _on_open_editor(self) -> None:
        self.hide()
        self.openEditorRequested.emit()
