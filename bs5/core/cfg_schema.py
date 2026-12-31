"""BlueStacks 5 InputMapper .cfg and gamepad.db schema loader, presets & serializers."""

from __future__ import annotations

import copy
import json
import pathlib
from typing import Any, Dict, List, Optional, Tuple


from bs5.core.diag_log import get_logger, log_error_cause
from bs5.core.paths import get_bundle_root, get_user_data_dir

_LOG = get_logger("bs5.cfg_schema")

APP_ROOT = get_bundle_root()
PRESET_CFG_PATH = APP_ROOT / "presets" / "ffoke.cfg"
GAMEPAD_DB_PATH = APP_ROOT / "presets" / "gamepad.db"
USER_DATA_DIR = get_user_data_dir()
FREE_FIRE = "com.dts.freefireth"  # the keymap in force while no phone says which app it shows
FREE_FIRE_VN = "com.garena.ffvn"
USER_FREEFIRE_CFG_PATH = USER_DATA_DIR / f"{FREE_FIRE}.cfg"

TAP_REPEAT_DEFAULT_COUNT = 5
# This app's own field of a Tap control: "tap" = lift at once by itself; missing = hold as long as the key.
TAP_PRESS_MODE_FIELD = "PressMode"
AUTO_FAMAS_SPOT_GAP = 6.0
# Tap speed (0-100 %) of AUTO FAMAS spot 1 and spot 2.
AUTO_FAMAS_SPEED_FIELDS = ("TapSpeed1", "TapSpeed2")
PAN_DEFAULT_X = 75.38
PAN_DEFAULT_Y = 55.26
PAN_DEFAULT_SX = 0.71
PAN_DEFAULT_SY = 0.57
PAN_MIN_SENS = 0.01
PAN_MAX_SENS = 10.0


# Canonical $type tags from BlueStacks .cfg
CONTROL_TYPE_MAP: Dict[str, str] = {
    "Tap": "Tap, Bluestacks",
    "TapRepeat": "TapRepeat, Bluestacks",
    "AutoFamas": "AutoFamas, Bluestacks",
    "Dpad": "Dpad, Bluestacks",
    "Pan": "Pan, Bluestacks",
    "FreeLook": "FreeLook, Bluestacks",
    "Script": "Script, Bluestacks",
    "Swipe": "Swipe, Bluestacks",
    "Zoom": "Zoom, Bluestacks",
    "Tilt": "Tilt, Bluestacks",
    "MOBADpad": "MOBADpad, Bluestacks",
    "MOBASkill": "MOBASkill, Bluestacks",
    "Rotate": "Rotate, Bluestacks",
    "EdgeScroll": "EdgeScroll, Bluestacks",
    "Scroll": "Scroll, Bluestacks",
    "MouseZoom": "MouseZoom, Bluestacks",
    "QuickSelectWheel": "QuickSelectWheel, Bluestacks",
    "SmartScroll": "SmartScroll, Bluestacks",
    "State": "State, Bluestacks",
    "Callback": "Callback, Bluestacks",
    "LockCursor": "LockCursor, Bluestacks",
    "DontForwardKeys": "DontForwardKeys, Bluestacks",
}


def make_default_control(control_type: str, x: Optional[float] = None, y: Optional[float] = None) -> Dict[str, Any]:
    """Create a BlueStacks 5 compatible control dictionary with all default properties."""
    base: Dict[str, Any] = {
        "$type": CONTROL_TYPE_MAP.get(control_type, f"{control_type}, Bluestacks"),
        "Type": control_type,
        "Tweaks": 0,
        "Exclusive": False,
        "ExclusiveDelay": 200,
        "XExpr": "",
        "YExpr": "",
        "XOverlayOffset": "",
        "YOverlayOffset": "",
        "StartCondition": "",
        "EnableCondition": "",
        "ShowOnOverlay": True,
    }
    def_x = PAN_DEFAULT_X if control_type == "Pan" else 50.0
    def_y = PAN_DEFAULT_Y if control_type == "Pan" else 50.0
    x_val = round(float(def_x if x is None else x), 2)
    y_val = round(float(def_y if y is None else y), 2)

    if control_type == "Tap":
        base.update({"X": x_val, "Y": y_val, "Key": "", "Key_alt1": ""})
    elif control_type == "TapRepeat":
        base.update({
            "X": x_val, "Y": y_val, "Key": "", "Key_alt1": "",
            "Count": TAP_REPEAT_DEFAULT_COUNT, "RepeatUntilKeyUp": False, "Delay": 0,
        })
    elif control_type == "AutoFamas":
        # Two spots sharing one key; the second starts beside the first.
        x2 = x_val + AUTO_FAMAS_SPOT_GAP if x_val + AUTO_FAMAS_SPOT_GAP <= 99.0 else x_val - AUTO_FAMAS_SPOT_GAP
        base.update({
            "X": x_val, "Y": y_val, "X2": round(x2, 2), "Y2": y_val,
            "Key": "", "Key_alt1": "", "Delay": 0,
            AUTO_FAMAS_SPEED_FIELDS[0]: 100, AUTO_FAMAS_SPEED_FIELDS[1]: 100,
        })
    elif control_type == "Dpad":
        base.update({
            "X": x_val, "Y": y_val,
            "KeyUp": "W", "KeyUp_alt1": "",
            "KeyDown": "S", "KeyDown_alt1": "",
            "KeyLeft": "A", "KeyLeft_alt1": "",
            "KeyRight": "D", "KeyRight_alt1": "",
            "KeySpeedModifier1": "", "KeySpeedModifier1_alt1": "",
            "KeySpeedModifier2": "", "KeySpeedModifier2_alt1": "",
            "GamepadStick": "LeftStick",
            "XRadius": 8.0, "XRadius1": 0.0, "XRadius2": 0.0,
            "DeadzoneRadius": 0.0, "Speed": 200.0, "ActivationSpeed": 0.0,
            "ActivationTime": 50, "DpadExpiryTime": 0, "AnalogType": 0, "DpadTitle": "",
        })
    elif control_type == "Pan":
        base.update({
            "Tweaks": 16450,
            "X": x_val, "Y": y_val,
            "LookAroundX": round(min(95.0, x_val + 5.0), 2),
            "LookAroundY": round(max(5.0, y_val - 15.0), 2),
            "Sensitivity": PAN_DEFAULT_SX,
            "SensitivityY": PAN_DEFAULT_SY,
            "SensitivityRatioY": round(PAN_DEFAULT_SY / PAN_DEFAULT_SX, 6),
            "GamepadSensitivity": 1.0,
            "IsLookAroundEnabled": False,
            "MouseAcceleration": False,
            "KeyStartStop": "LeftCtrl", "KeyStartStop_alt1": "",
            "KeySuspend": "", "KeySuspend_alt1": "",
            "KeyLookAround": "", "KeyLookAround_alt1": "",
            "GamepadStick": "RightStick",
            "IsCrosshairEnabled": False,
            "CrosshairX": 50.0, "CrosshairY": 50.0,
            "CrosshairType": "Cross", "CrosshairSize": 1.0,
            "CrosshairOpacity": 100.0, "CrosshairColor": "#FFFFFF",
            "CrosshairImage": "",
            "CrosshairShowOnOverlayExpr": "",
            "LookAroundXExpr": "", "LookAroundYExpr": "",
            "LookAroundXOverlayOffset": "", "LookAroundYOverlayOffset": "",
            "LookAroundShowOnOverlayExpr": "",
            "Left": 250.0, "Right": 250.0, "Top": 1000.0, "Bottom": 1000.0,
            "ActivationTimeMs": 40, "Speed": 10.0,
        })
    elif control_type == "FreeLook":
        base.update({
            "X": x_val, "Y": y_val, "DeviceType": 1,
            "Key": "", "Key_alt1": "",
            "KeyUp": "", "KeyUp_alt1": "",
            "KeyDown": "", "KeyDown_alt1": "",
            "KeyLeft": "", "KeyLeft_alt1": "",
            "KeyRight": "", "KeyRight_alt1": "",
            "Sensitivity": 1.0, "Speed": 10.0, "Delay": 200,
            "MouseAcceleration": False,
        })
    elif control_type == "Script":
        base.update({
            "X": x_val, "Y": y_val, "Key": "", "Key_alt1": "",
            "Commands": [],
        })
    elif control_type == "Swipe":
        base.update({
            "X1": x_val, "Y1": y_val,
            "X2": round(min(95.0, x_val + 8.0), 2),
            "Y2": y_val,
            "Key": "", "Key_alt1": "",
            "KeyUp": "", "KeyUp_alt1": "",
            "KeyDown": "", "KeyDown_alt1": "",
            "KeyLeft": "", "KeyLeft_alt1": "",
            "KeyRight": "", "KeyRight_alt1": "",
            "Radius": 8.0, "Speed": 200.0,
            "Hold": False, "KeyUpStop": False,
        })
    elif control_type == "Zoom":
        base.update({
            "X": x_val, "Y": y_val,
            "KeyIn": "", "KeyIn_alt1": "",
            "KeyOut": "", "KeyOut_alt1": "",
            "KeyModifier": "", "KeyModifier_alt1": "",
            "Speed": 1.0, "Mode": 0, "ResetDelay": 500, "Override": True,
        })
    elif control_type == "Tilt":
        base.update({
            "X": x_val, "Y": y_val,
            "KeyUp": "", "KeyUp_alt1": "",
            "KeyDown": "", "KeyDown_alt1": "",
            "KeyLeft": "", "KeyLeft_alt1": "",
            "KeyRight": "", "KeyRight_alt1": "",
            "Radius": 8.0, "Speed": 50.0, "MaxAngle": 45, "AutoReset": True,
        })
    elif control_type == "MOBADpad":
        base.update({
            "X": x_val, "Y": y_val,
            "KeyMove": "MouseRButton",
            "OriginX": 50.0, "OriginY": 50.0,
            "XRadius": 8.0, "CharSpeed": 1.0, "Speed": 200.0,
            "KeyCancel": "", "KeyCancel_alt1": "",
            "CancelX": 88.0, "CancelY": 16.0,
            "OriginXExpr": "", "OriginYExpr": "",
            "CancelXOverlayOffset": "", "CancelYOverlayOffset": "",
            "CancelXExpr": "", "CancelYExpr": "",
            "CancelShowOnOverlayExpr": "",
        })
    elif control_type == "MOBASkill":
        base.update({
            "X": x_val, "Y": y_val,
            "KeyActivate": "", "KeyActivate_alt1": "",
            "KeyCancel": "", "KeyCancel_alt1": "",
            "KeyAutocastToggle": "",
            "GamepadStick": "",
            "OriginX": 50.0, "OriginY": 50.0,
            "CancelX": 88.0, "CancelY": 16.0,
            "XRadius": 12.0, "YAxisRatio": 1.0, "DeadzoneRadius": 0.0,
            "Speed": 200.0, "CancelSpeed": 200.0, "MinSwipeRadius": 2.0,
            "NoCancelOnSwitch": 0, "NoCancelTime": 0,
            "MinSkillTime": 0, "MinSkillHoldTime": 0,
            "AutoAttack": False, "AdvancedMode": False, "AutocastEnabled": False,
            "SelectedSkillType": "Quick cast",
        })
    elif control_type == "Rotate":
        base.update({
            "X": x_val, "Y": y_val,
            "KeyClock": "", "KeyClock_alt1": "",
            "KeyAntiClock": "", "KeyAntiClock_alt1": "",
            "XRadius": 8.0, "StartingAngle": 0.0,
            "Speed": 50, "ActivationTime": 50,
        })
    elif control_type == "EdgeScroll":
        base.update({
            "X": x_val, "Y": y_val,
            "XVelocity": 1.0, "YVelocity": 1.0,
            "XActiveMargin": 2.0, "YActiveMargin": 2.0,
            "SpeedUpFactor": 2.0, "ResetDelay": 200, "SpeedUpWaitTime": 1000,
            "EdgeScrollEnabled": True,
        })
    elif control_type == "Scroll":
        base.update({
            "X": x_val, "Y": y_val,
            "Speed": 2.0, "Amplitude": 5.0, "Override": True,
        })
    elif control_type == "MouseZoom":
        base.update({
            "X": x_val, "Y": y_val,
            "Amplitude": 8.0, "Speed": 50.0,
            "KeyModifier": "Ctrl", "KeyModifier_alt1": "",
            "Override": True,
        })
    elif control_type == "QuickSelectWheel":
        base.update({"X": x_val, "Y": y_val, "Key": "", "Key_alt1": "", "Radius": 8.0, "AngularSpeed": 200.0, "ActivationTime": 50})
    elif control_type == "SmartScroll":
        base.update({"X": x_val, "Y": y_val, "KeyQuickSwitch": "", "KeyQuickSwitch_alt1": "", "QuickSwitchDefaultIndex": 0, "Speed": 200.0})
    elif control_type == "LockCursor":
        base.update({"Key": "", "Key_alt1": ""})
    elif control_type == "Callback":
        base.update({"X": x_val, "Y": y_val, "Id": "", "Action": ""})
    elif control_type == "State":
        base.update({"X": x_val, "Y": y_val, "Key": "", "Key_alt1": "", "Delay": 0, "Name": "", "Model": ""})
    return base


def get_tap_repeat_count(ctrl: Dict[str, Any]) -> int:
    try:
        return max(1, int(ctrl.get("Count", TAP_REPEAT_DEFAULT_COUNT)))
    except (TypeError, ValueError, OverflowError):
        return TAP_REPEAT_DEFAULT_COUNT


def is_quick_tap(ctrl: Dict[str, Any]) -> bool:
    return ctrl.get(TAP_PRESS_MODE_FIELD) == "tap"


def set_quick_tap(ctrl: Dict[str, Any], on: bool) -> None:
    if on:
        ctrl[TAP_PRESS_MODE_FIELD] = "tap"
    else:
        ctrl.pop(TAP_PRESS_MODE_FIELD, None)


def get_auto_famas_speed(ctrl: Dict[str, Any], spot: int) -> int:
    """Tap speed of AUTO FAMAS spot 0 or 1, as 0-100 % (default 100)."""
    try:
        value = int(ctrl.get(AUTO_FAMAS_SPEED_FIELDS[spot], 100))
    except (TypeError, ValueError, OverflowError):
        return 100
    return max(0, min(100, value))


def get_pan_mouse_sensitivity_pct(ctrl: Optional[Dict[str, Any]]) -> int:
    """Read the overall Pan sensitivity, defaulting old schemes to full speed."""
    try:
        value = int((ctrl or {}).get("MouseSensitivityPct", 100))
    except (TypeError, ValueError, OverflowError):
        return 100
    return max(0, min(100, value))


def get_pan_xy_sensitivity(ctrl: Dict[str, Any]) -> Tuple[float, float]:
    """Return independent (X, Y) Quan sat sensitivities clamped to [0.01, 10.0]."""
    sx = float(ctrl.get("Sensitivity", PAN_DEFAULT_SX) or PAN_DEFAULT_SX)
    if "SensitivityY" in ctrl and ctrl["SensitivityY"] is not None:
        sy = float(ctrl["SensitivityY"])
    else:
        sy = sx * float(ctrl.get("SensitivityRatioY", 1.0) or 1.0)
    return max(PAN_MIN_SENS, min(PAN_MAX_SENS, sx)), max(PAN_MIN_SENS, min(PAN_MAX_SENS, sy))


def set_pan_xy_sensitivity(
    ctrl: Dict[str, Any], *, sx: Optional[float] = None, sy: Optional[float] = None
) -> Tuple[float, float]:
    """Update X or Y sensitivity independently within PCM [0.01, 10.0]."""
    cur_sx, cur_sy = get_pan_xy_sensitivity(ctrl)
    new_sx = round(max(PAN_MIN_SENS, min(PAN_MAX_SENS, cur_sx if sx is None else float(sx))), 2)
    new_sy = round(max(PAN_MIN_SENS, min(PAN_MAX_SENS, cur_sy if sy is None else float(sy))), 2)
    ctrl["Sensitivity"] = new_sx
    ctrl["SensitivityY"] = new_sy
    ctrl["SensitivityRatioY"] = round(new_sy / max(1e-6, new_sx), 6)
    return new_sx, new_sy


def get_pan_look_params(ctrl: Dict[str, Any]) -> Dict[str, Any]:
    """Return PCM Quan sat parameters matching PcmProfiles.PcmLook."""
    sx, sy = get_pan_xy_sensitivity(ctrl)
    try:
        x = round(max(1.0, min(99.0, float(ctrl.get("X", PAN_DEFAULT_X)))), 2)
    except (TypeError, ValueError):
        x = PAN_DEFAULT_X
    try:
        y = round(max(1.0, min(99.0, float(ctrl.get("Y", PAN_DEFAULT_Y)))), 2)
    except (TypeError, ValueError):
        y = PAN_DEFAULT_Y
    return {
        "toggle": str(ctrl.get("KeyStartStop") or "LeftCtrl").strip() or "LeftCtrl",
        "x": x,
        "y": y,
        "sx": round(sx, 2),
        "sy": round(sy, 2),
    }


def set_pan_look_params(
    ctrl: Dict[str, Any],
    *,
    toggle: Optional[str] = None,
    x: Optional[float] = None,
    y: Optional[float] = None,
    sx: Optional[float] = None,
    sy: Optional[float] = None,
) -> Dict[str, Any]:
    """Persist PCM Quan sat fields onto a BS5 Pan control dictionary."""
    if toggle is not None and toggle.strip():
        ctrl["KeyStartStop"] = toggle.strip()
    if x is not None:
        ctrl["X"] = round(max(1.0, min(99.0, float(x))), 2)
    if y is not None:
        ctrl["Y"] = round(max(1.0, min(99.0, float(y))), 2)
    if sx is not None or sy is not None:
        set_pan_xy_sensitivity(ctrl, sx=sx, sy=sy)
    ctrl.pop("FarSwipe", None)
    ctrl.pop("LookRegionPct", None)
    ctrl.pop("PollingMs", None)
    return get_pan_look_params(ctrl)


def _read_cfg(path: pathlib.Path) -> Optional[Dict[str, Any]]:
    """The keymap saved in this file; None when there is none that can be read."""
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data["ControlSchemes"], list):
            return data
        raise ValueError("ControlSchemes is not a list")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log_error_cause(_LOG, "Reading a keymap failed", cause=repr(exc), file=path.name)
        return None


class ConfigRepository:
    """Manages loading, switching, editing, importing/exporting, and saving BlueStacks .cfg schemes.

    Every app on the phone has a keymap file of its own, named after its package. Only Free Fire and Free Fire VN
    come with ready-made keys; any other app starts empty, and so has no keymap until the user makes one.
    """

    def __init__(
        self,
        user_cfg_path: pathlib.Path = USER_FREEFIRE_CFG_PATH,
        preset_cfg_path: pathlib.Path = PRESET_CFG_PATH,
    ) -> None:
        self._free_fire_path = self.user_cfg_path = pathlib.Path(user_cfg_path)
        self.preset_cfg_path = pathlib.Path(preset_cfg_path)
        self.game = FREE_FIRE
        self.data: Dict[str, Any] = {}
        self.load()

    @property
    def is_free_fire(self) -> bool:
        # The first also covers MAX and the test server's app.
        return self.game.startswith("com.dts.freefire") or self.game == FREE_FIRE_VN

    def open_game(self, package: str) -> None:
        """Switch to this app's keymap; its file is only written once the user changes something."""
        self.game = package
        self.user_cfg_path = (
            self._free_fire_path if package == FREE_FIRE else self._free_fire_path.with_name(f"{package}.cfg")
        )
        self.load()

    def load(self) -> Dict[str, Any]:
        sources = [self.user_cfg_path]
        if self.is_free_fire:
            if self.game != FREE_FIRE_VN:
                # MAX and the like have the same screen, so they start from the keys the user already has.
                sources.append(self._free_fire_path)
            sources.append(self.preset_cfg_path)
        self.data = next(filter(None, map(_read_cfg, sources)), None) or self._new_keymap()
        self._ensure_selected_scheme()
        return self.data

    def _new_keymap(self) -> Dict[str, Any]:
        return {
            "MetaData": {"ParserVersion": "17"},
            "ControlSchemes": [
                {
                    "Name": "Standard",
                    "BuiltIn": False,
                    "Selected": True,
                    "IsBookMarked": False,
                    "IsCategoryVisible": True,
                    "KeyboardLayout": "United States - QWERTY",
                    "GameControls": [
                        make_default_control("Dpad", 16.77, 75.51),
                        make_default_control("Pan", PAN_DEFAULT_X, PAN_DEFAULT_Y),
                    ]
                    if self.is_free_fire
                    else [],
                }
            ],
            "Strings": {},
        }

    def _ensure_selected_scheme(self) -> None:
        schemes = self.data.get("ControlSchemes", [])
        if not schemes:
            return
        if not any(s.get("Selected") for s in schemes):
            schemes[0]["Selected"] = True

    def save(self, target_path: Optional[pathlib.Path] = None) -> pathlib.Path:
        out = pathlib.Path(target_path) if target_path else self.user_cfg_path
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(self.data, indent=4, ensure_ascii=False), encoding="utf-8")
        return out

    def reset_to_default(self) -> None:
        """Reset selected scheme (or full cfg) back to bundled BlueStacks Free Fire preset; elsewhere, empty it."""
        if not self.is_free_fire:
            if self.active_scheme:
                self.active_scheme["GameControls"] = []
                self.save()
            return
        if not self.preset_cfg_path.exists():
            return
        preset = json.loads(self.preset_cfg_path.read_text(encoding="utf-8-sig"))
        cur = self.active_scheme
        if cur:
            cur_name = cur.get("Name")
            matching = next((s for s in preset.get("ControlSchemes", []) if s.get("Name") == cur_name and s.get("BuiltIn")), None)
            if not matching:
                matching = next((s for s in preset.get("ControlSchemes", []) if s.get("Name") == cur_name), None)
            if not matching:  # a scheme the user named: only its keys go back, the other schemes stay
                matching = next(iter(preset.get("ControlSchemes", [])), None)
            if matching:
                restored = copy.deepcopy(matching)
                restored["Name"] = cur_name
                restored["Selected"] = True
                restored["BuiltIn"] = cur.get("BuiltIn", False)
                schemes = self.data.get("ControlSchemes", [])
                for idx, s in enumerate(schemes):
                    if s is cur:
                        schemes[idx] = restored
                        break
                self.save()
                return
        self.data = preset
        self._ensure_selected_scheme()
        self.save()

    @property
    def schemes(self) -> List[Dict[str, Any]]:
        return self.data.setdefault("ControlSchemes", [])

    @property
    def scheme_names(self) -> List[str]:
        return [s.get("Name", f"Scheme {i+1}") for i, s in enumerate(self.schemes)]

    def _scheme_label(self, idx: int, scheme: Dict[str, Any]) -> str:
        name = scheme.get("Name", f"Scheme {idx+1}")
        return name

    @property
    def active_scheme_index(self) -> int:
        for i, s in enumerate(self.schemes):
            if s.get("Selected"):
                return i
        return 0 if self.schemes else -1

    @property
    def active_scheme(self) -> Optional[Dict[str, Any]]:
        idx = self.active_scheme_index
        if 0 <= idx < len(self.schemes):
            return self.schemes[idx]
        return None

    def select_scheme(self, index: int) -> Optional[Dict[str, Any]]:
        if not (0 <= index < len(self.schemes)):
            return None
        for i, s in enumerate(self.schemes):
            s["Selected"] = (i == index)
        self.save()
        return self.schemes[index]

    def create_scheme(self, name: str, copy_from_index: Optional[int] = None) -> Dict[str, Any]:
        clean = name.strip() or f"Custom {len(self.schemes) + 1}"
        if copy_from_index is not None and 0 <= copy_from_index < len(self.schemes):
            new_scheme = copy.deepcopy(self.schemes[copy_from_index])
            new_scheme["Name"] = clean
            new_scheme["BuiltIn"] = False
        else:
            new_scheme = {
                "Name": clean,
                "BuiltIn": False,
                "Selected": True,
                "IsBookMarked": False,
                "IsCategoryVisible": True,
                "KeyboardLayout": "United States - QWERTY",
                "GameControls": [],
            }
        for s in self.schemes:
            s["Selected"] = False
        new_scheme["Selected"] = True
        self.schemes.append(new_scheme)
        self.save()
        return new_scheme

    def delete_scheme(self, index: int) -> bool:
        if len(self.schemes) <= 1 or not (0 <= index < len(self.schemes)):
            return False
        was_selected = bool(self.schemes[index].get("Selected"))
        del self.schemes[index]
        if was_selected:
            self.schemes[max(0, index - 1)]["Selected"] = True
        self.save()
        return True

    def import_cfg(self, path: pathlib.Path, replace_selected: bool = False) -> int:
        loaded = json.loads(pathlib.Path(path).read_text(encoding="utf-8-sig"))
        imported_schemes = loaded.get("ControlSchemes", [])
        if not imported_schemes:
            return 0
        if replace_selected:
            self.data = loaded
            self._ensure_selected_scheme()
        else:
            for s in imported_schemes:
                cloned = copy.deepcopy(s)
                cloned["Selected"] = False
                cloned["BuiltIn"] = False
                self.schemes.append(cloned)
            self.select_scheme(len(self.schemes) - 1)
        self.save()
        return len(imported_schemes)

    def export_cfg(self, path: pathlib.Path, scheme_indices: Optional[List[int]] = None) -> pathlib.Path:
        out = pathlib.Path(path)
        payload = copy.deepcopy(self.data)
        if scheme_indices is not None:
            payload["ControlSchemes"] = [
                copy.deepcopy(self.schemes[i]) for i in scheme_indices if 0 <= i < len(self.schemes)
            ]
        out.write_text(json.dumps(payload, indent=4, ensure_ascii=False), encoding="utf-8")
        return out


def load_gamepad_db(path: pathlib.Path = GAMEPAD_DB_PATH) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    try:
        return json.loads(path.read_text(encoding="utf-8-sig")).get("GamePad", [])
    except Exception:
        return []
