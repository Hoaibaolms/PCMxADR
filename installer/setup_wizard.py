"""Windows Setup Wizard for PCM BS5 (PySide6 + dark theme + app logo).

Extracts compressed `payload.zip` cleanly, creates Desktop / Start Menu shortcuts,
registers Windows Installed Apps uninstaller, and supports `--silent --dir=...` CLI mode.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import os
import pathlib
import shutil
import subprocess
import sys
import traceback
import winreg
import zipfile

from PySide6.QtCore import QSize, Qt, QThread, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


APP_NAME = "PCM BS5"
APP_VERSION = "5.22.153.1021"
EXE_NAME = "PCM_BS5.exe"
# Other editions keep their own install folder; never unpack on top of one.
OTHER_EDITION_EXES = ("PCxIPhone.exe", "PCxIPhone_BS5.exe")
# Helpers this app runs from its own folder; the last three belong to the old iPhone version.
HELPER_PROCESSES = ("scrcpy", "adb", "iUsbBridge", "iPhoneMirror.UsbConfigurationSwitch", "iPhoneMirror.Driver")
# Left behind by the old iPhone version of this app; IPHONE_MARKER proves the folder held it.
IPHONE_MARKER = "iPhoneMirror.Core.dll"
IPHONE_LEFTOVERS = (
    "tools",
    "drivers",
    "Wireless",
    "assets/iPhoneMirror.ico",
    "iPhoneMirror.UsbConfigurationSwitch.exe",
    "libusb-1.0.dll",
    "libusb0.dll",
    IPHONE_MARKER,
)
INSTALL_FOLDER = pathlib.Path(EXE_NAME).stem
# The default keymap of earlier versions, as Setup copied it; one never changed since gives way to the new default.
OLD_DEFAULT_KEYMAP_SHA256 = "c974760adc019cb8e1f42dfc4c312592e251359dc58c4c0c8e534c000dbf2b4d"
UNINSTALL_REG_KEY = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{INSTALL_FOLDER}"


def _local_app_data_dir() -> pathlib.Path:
    local = os.environ.get("LOCALAPPDATA") or str(pathlib.Path.home() / "AppData" / "Local")
    return pathlib.Path(local)


def get_setup_log_path() -> pathlib.Path:
    return _local_app_data_dir() / INSTALL_FOLDER / "logs" / "setup.log"


def get_default_user_keymap_path() -> pathlib.Path:
    return _local_app_data_dir() / INSTALL_FOLDER / "UserData" / "InputMapper" / "com.dts.freefireth.cfg"


def seed_default_keymap(install_dir: pathlib.Path) -> pathlib.Path | None:
    """Seed the bundled default keymap config without overwriting one the user has changed."""
    preset = install_dir / "presets" / "ffoke.cfg"
    target = get_default_user_keymap_path()
    if not preset.is_file():
        return None
    try:
        if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() != OLD_DEFAULT_KEYMAP_SHA256:
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(preset, target)
        _write_setup_log(f"Seeded default keymap config from {preset} -> {target}")
        return target
    except Exception as exc:
        _write_setup_log(f"Failed seeding default keymap config -> {target}: {exc}", exc=exc)
        return None


def _write_setup_log(message: str, *, exc: BaseException | None = None) -> None:
    try:
        log_path = get_setup_log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        lines = [f"{stamp} [INFO] {message}"]
        if exc is not None:
            tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).rstrip()
            lines = [f"{stamp} [ERROR] {message}", tb]
        with log_path.open("a", encoding="utf-8", errors="replace") as fh:
            fh.write("\n".join(lines) + "\n")
    except OSError:
        pass


def stop_helpers_command(install_dir: pathlib.Path) -> str:
    """PowerShell that ends our helpers by folder, so the user's other copies of adb keep running."""
    folder = str(install_dir).replace("'", "''")
    return (
        f"Get-Process -Name {','.join(HELPER_PROCESSES)} -ErrorAction SilentlyContinue"
        f" | Where-Object {{ $_.Path -and $_.Path.StartsWith('{folder}\\', 'OrdinalIgnoreCase') }}"
        " | Stop-Process -Force"
    )


def remove_iphone_leftovers(install_dir: pathlib.Path) -> None:
    if not (install_dir / IPHONE_MARKER).is_file():
        return
    for name in IPHONE_LEFTOVERS:
        path = install_dir / name
        try:
            shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)
        except OSError as exc:
            _write_setup_log(f"Could not remove old iPhone file {path}: {exc}")


def terminate_app_processes(install_dir: pathlib.Path, timeout_s: float = 2.5) -> None:
    """Close the BS5 app gracefully, then stop what is left of it and its helpers in ``install_dir``."""
    if os.name != "nt":
        return
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            ["taskkill", "/IM", EXE_NAME],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            creationflags=flags,
        )
        if res.returncode == 0 and timeout_s > 0:
            import time

            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                chk = subprocess.run(
                    ["tasklist", "/FI", f"IMAGENAME eq {EXE_NAME}", "/NH"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                    creationflags=flags,
                )
                if EXE_NAME.lower() not in (chk.stdout or "").lower():
                    break
                time.sleep(0.2)
    except Exception:
        pass

    for command in (
        ["taskkill", "/F", "/T", "/IM", EXE_NAME],
        ["powershell", "-NoProfile", "-Command", stop_helpers_command(install_dir)],
    ):
        try:
            subprocess.run(command, capture_output=True, timeout=15, check=False, creationflags=flags)
        except Exception:
            pass


def default_install_dir() -> pathlib.Path:
    local = os.environ.get("LOCALAPPDATA") or str(pathlib.Path.home() / "AppData" / "Local")
    return pathlib.Path(local) / "Programs" / INSTALL_FOLDER


def resource_path(name: str) -> pathlib.Path:
    base = pathlib.Path(getattr(sys, "_MEIPASS", pathlib.Path(__file__).resolve().parent))
    return base / name


def create_shortcut(
    lnk_path: pathlib.Path,
    target_exe: pathlib.Path,
    working_dir: pathlib.Path,
    icon_path: pathlib.Path,
) -> None:
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    esc = lambda p: str(p).replace("'", "''")
    ps = (
        f"$s=(New-Object -COM WScript.Shell).CreateShortcut('{esc(lnk_path)}');"
        f"$s.TargetPath='{esc(target_exe)}';"
        f"$s.WorkingDirectory='{esc(working_dir)}';"
        f"$s.IconLocation='{esc(icon_path)}';"
        f"$s.Description='{APP_NAME}';"
        f"$s.Save()"
    )
    ps_proc = subprocess.run(
        ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
        capture_output=True,
        text=True,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if ps_proc.returncode != 0:
        _write_setup_log(
            f"Shortcut creation non-zero exit lnk={lnk_path} rc={ps_proc.returncode} stderr={ps_proc.stderr.strip()!r}"
        )


def build_uninstall_script(
    install_dir: pathlib.Path,
    desktop_lnk: pathlib.Path,
    startmenu_lnk: pathlib.Path,
) -> str:
    """Build Uninstall.cmd shutting down main & helper processes and removing shortcuts."""
    return (
        "@echo off\r\n"
        f"taskkill /IM {EXE_NAME} >nul 2>&1\r\n"
        "timeout /t 2 /nobreak >nul 2>&1\r\n"
        f"taskkill /F /T /IM {EXE_NAME} >nul 2>&1\r\n"
        f'powershell -NoProfile -Command "{stop_helpers_command(install_dir)}" >nul 2>&1\r\n'
        f'del /Q "{desktop_lnk}" >nul 2>&1\r\n'
        f'del /Q "{startmenu_lnk}" >nul 2>&1\r\n'
        f'reg delete "HKCU\\{UNINSTALL_REG_KEY}" /f >nul 2>&1\r\n'
        f'start "" cmd /c "timeout /t 2 >nul & rmdir /S /Q ""{install_dir}"""\r\n'
    )


def run_install(
    install_dir: pathlib.Path,
    make_desktop: bool,
    make_startmenu: bool,
    progress_cb=None,
) -> pathlib.Path:
    payload = resource_path("payload.zip")
    _write_setup_log(
        f"Install start version={APP_VERSION} target={install_dir} desktop={make_desktop} startmenu={make_startmenu} payload={payload}"
    )
    if not payload.exists():
        _write_setup_log(f"Install aborted: payload missing at {payload}")
        raise FileNotFoundError(f"Installer payload missing: {payload}")

    install_dir = install_dir.resolve()
    if any((folder / exe).is_file() for folder in (install_dir, *install_dir.parents) for exe in OTHER_EDITION_EXES):
        _write_setup_log(f"Install aborted: invalid target inside existing PCxIPhone folder ({install_dir})")
        raise ValueError("Choose a separate folder for PCM BS5.")

    if progress_cb:
        progress_cb(2, "Closing existing app processes...")
    terminate_app_processes(install_dir)

    install_dir.mkdir(parents=True, exist_ok=True)
    for stale_pattern in ("*.py", "*.pyc", "*.pyo"):
        for stale in install_dir.glob(stale_pattern):
            try:
                stale.unlink()
            except OSError:
                pass
    for stale_dir_rel in ("PySide6", "shiboken6", "cryptography", "scrcpy"):
        stale_dir = install_dir / stale_dir_rel
        if stale_dir.is_dir():
            try:
                shutil.rmtree(stale_dir, ignore_errors=True)
            except OSError:
                pass
    remove_iphone_leftovers(install_dir)
    with zipfile.ZipFile(payload, "r") as zf:
        members = zf.infolist()
        total = max(1, len(members))
        for idx, member in enumerate(members, 1):
            zf.extract(member, install_dir)
            if progress_cb and (idx % 12 == 0 or idx == total):
                progress_cb(int((idx / total) * 90), f"Extracting {member.filename}...")
    _write_setup_log(f"Extracted {len(members)} payload entries into {install_dir}")
    seed_default_keymap(install_dir)

    exe_path = install_dir / EXE_NAME
    icon_path = exe_path

    if progress_cb:
        progress_cb(93, "Creating shortcuts...")

    desktop_lnk = pathlib.Path.home() / "Desktop" / f"{APP_NAME}.lnk"
    startmenu_lnk = (
        pathlib.Path(os.environ.get("APPDATA", pathlib.Path.home() / "AppData" / "Roaming"))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / f"{APP_NAME}.lnk"
    )
    if make_desktop:
        create_shortcut(desktop_lnk, exe_path, install_dir, icon_path)
    if make_startmenu:
        create_shortcut(startmenu_lnk, exe_path, install_dir, icon_path)

    if progress_cb:
        progress_cb(97, "Registering application...")

    uninstall_cmd = install_dir / "Uninstall.cmd"
    uninstall_cmd.write_text(
        build_uninstall_script(install_dir, desktop_lnk, startmenu_lnk),
        encoding="utf-8",
    )

    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_KEY) as k:
            winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
            winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, APP_VERSION)
            winreg.SetValueEx(k, "Publisher", 0, winreg.REG_SZ, APP_NAME)
            winreg.SetValueEx(k, "InstallLocation", 0, winreg.REG_SZ, str(install_dir))
            winreg.SetValueEx(k, "DisplayIcon", 0, winreg.REG_SZ, str(icon_path))
            winreg.SetValueEx(k, "UninstallString", 0, winreg.REG_SZ, f'cmd /c "{uninstall_cmd}"')
            winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)
    except OSError as exc:
        _write_setup_log(f"Registry uninstall entry failed: {exc}", exc=exc)

    if os.name == "nt":
        try:
            import ctypes

            shell32 = ctypes.windll.shell32
            for p in (exe_path, icon_path, desktop_lnk, startmenu_lnk):
                if p.exists():
                    shell32.SHChangeNotify(0x00002000, 0x0005, str(p), None)  # SHCNE_UPDATEITEM | SHCNF_PATHW
            shell32.SHChangeNotify(0x08000000, 0x0000, None, None)  # SHCNE_ASSOCCHANGED
        except Exception:
            pass

    if progress_cb:
        progress_cb(100, "Installation complete!")
    _write_setup_log(f"Install complete exe={exe_path} exists={exe_path.exists()}")
    return exe_path


class InstallWorker(QThread):
    progressChanged = Signal(int, str)
    finishedInstall = Signal(str)
    failedInstall = Signal(str)

    def __init__(self, target: pathlib.Path, desktop: bool, startmenu: bool) -> None:
        super().__init__()
        self.target = target
        self.desktop = desktop
        self.startmenu = startmenu

    def run(self) -> None:
        try:
            exe = run_install(
                self.target,
                self.desktop,
                self.startmenu,
                progress_cb=lambda pct, msg: self.progressChanged.emit(pct, msg),
            )
            self.finishedInstall.emit(str(exe))
        except Exception as exc:
            _write_setup_log(f"InstallWorker failed target={self.target}: {exc}", exc=exc)
            self.failedInstall.emit(str(exc))


class SetupWindow(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} Setup")
        self.setFixedSize(510, 236)
        ico = resource_path("keymapIOS.ico")
        if ico.exists():
            self.setWindowIcon(QIcon(str(ico)))
        self.setStyleSheet(
            """
            QWidget { background-color: #1B1E38; color: #F7FAFF; font-family: 'Segoe UI', sans-serif; }
            QLineEdit {
                background-color: #232642; border: 1px solid #434664;
                border-radius: 4px; padding: 6px 8px; color: #F7FAFF;
            }
            QProgressBar {
                background: #232642; border: 1px solid #373A58; border-radius: 4px;
                height: 14px; text-align: center; color: #F7FAFF; font-size: 10px;
            }
            QProgressBar::chunk { background-color: #E0243A; border-radius: 3px; }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        hdr = QFrame()
        hdr.setFixedHeight(62)
        hdr.setStyleSheet("background-color: #232642; border-bottom: 1px solid #373A58;")
        hlay = QHBoxLayout(hdr)
        hlay.setContentsMargins(16, 0, 18, 0)
        hlay.setSpacing(12)

        logo_lbl = QLabel()
        logo_lbl.setStyleSheet("background: transparent;")
        png = resource_path("keymapIOS_logo.png")
        if png.exists():
            logo_lbl.setPixmap(QIcon(str(png)).pixmap(QSize(36, 36), self.devicePixelRatioF()))
        lbl_title = QLabel(f"{APP_NAME} Installer")
        lbl_title.setStyleSheet("font-size: 16px; font-weight: bold; color: #F7FAFF; background: transparent;")
        hlay.addWidget(logo_lbl)
        hlay.addWidget(lbl_title)
        hlay.addStretch(1)
        root.addWidget(hdr)

        body = QVBoxLayout()
        body.setContentsMargins(20, 18, 20, 18)
        body.setSpacing(12)

        lbl_dst = QLabel("Destination Folder:")
        lbl_dst.setStyleSheet("font-size: 12px; font-weight: bold;")
        body.addWidget(lbl_dst)

        row_dir = QHBoxLayout()
        self.ed_dir = QLineEdit(str(default_install_dir()))
        self.btn_browse = QPushButton("Browse...")
        self.btn_browse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_browse.setStyleSheet(
            "QPushButton { background: #2B2E4C; border: 1px solid #434664; border-radius: 4px; padding: 6px 14px; color: #F7FAFF; }"
            "QPushButton:hover { background: #373A58; }"
            "QPushButton:disabled { color: #7F82A0; }"
        )
        self.btn_browse.clicked.connect(self._browse)
        row_dir.addWidget(self.ed_dir, 1)
        row_dir.addWidget(self.btn_browse)
        body.addLayout(row_dir)

        body.addStretch(1)
        self.pbar = QProgressBar()
        self.pbar.setRange(0, 100)
        self.pbar.setValue(0)
        body.addWidget(self.pbar)
        root.addLayout(body, 1)

        foot = QFrame()
        foot.setFixedHeight(52)
        foot.setStyleSheet("background-color: #232642; border-top: 1px solid #373A58;")
        flay = QHBoxLayout(foot)
        flay.setContentsMargins(16, 0, 16, 0)
        flay.addStretch(1)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.setStyleSheet(
            "QPushButton { background: #2B2E4C; border: none; border-radius: 4px; padding: 7px 16px; color: #B6B8CD; }"
            "QPushButton:hover { background: #373A58; color: #F7FAFF; }"
        )
        self.btn_cancel.clicked.connect(self.close)

        self.btn_install = QPushButton("Install now")
        self.btn_install.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_install.setStyleSheet(
            "QPushButton { background: #1A90FF; border: none; border-radius: 4px; padding: 7px 22px; color: #FFFFFF; font-weight: bold; }"
            "QPushButton:hover { background: #2EA4FF; }"
            "QPushButton:disabled { background: #373A58; color: #7F82A0; }"
        )
        self.btn_install.clicked.connect(self._start_install)
        flay.addWidget(self.btn_cancel)
        flay.addSpacing(8)
        flay.addWidget(self.btn_install)
        root.addWidget(foot)
        self._worker: InstallWorker | None = None

    def _browse(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Choose Install Directory", self.ed_dir.text())
        if chosen:
            p = pathlib.Path(chosen)
            if p.name.casefold() != INSTALL_FOLDER.casefold():
                p = p / INSTALL_FOLDER
            self.ed_dir.setText(str(p))

    def _set_inputs_enabled(self, enabled: bool) -> None:
        for widget in (self.ed_dir, self.btn_browse, self.btn_install):
            widget.setEnabled(enabled)

    def _start_install(self) -> None:
        # Disabling the focused button makes Qt focus the next field and select its whole text.
        self.setFocus()
        self.ed_dir.deselect()
        self._set_inputs_enabled(False)
        target = pathlib.Path(self.ed_dir.text().strip() or str(default_install_dir()))
        self._worker = InstallWorker(target, True, True)
        self._worker.progressChanged.connect(self._on_progress)
        self._worker.finishedInstall.connect(self._on_finished)
        self._worker.failedInstall.connect(self._on_failed)
        self._worker.start()

    def _on_progress(self, pct: int, _msg: str) -> None:
        self.pbar.setValue(pct)

    def _build_clean_launch_env(self) -> dict[str, str]:
        env = dict(os.environ)
        for key in ("_MEIPASS", "_MEIPASS2", "PYTHONHOME", "PYTHONPATH", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "QML_IMPORT_PATH"):
            env.pop(key, None)
        meipass = getattr(sys, "_MEIPASS", None)
        mei_norm = os.path.normcase(os.path.abspath(str(meipass))) if meipass else ""
        if "PATH" in env:
            kept = []
            for entry in env["PATH"].split(os.pathsep):
                norm = os.path.normcase(os.path.abspath(entry)) if entry else ""
                if mei_norm and (norm == mei_norm or norm.startswith(mei_norm + os.sep)):
                    continue
                if "_MEI" in pathlib.Path(entry).name:
                    continue
                kept.append(entry)
            env["PATH"] = os.pathsep.join(kept)
        return env

    def _on_finished(self, exe_str: str) -> None:
        exe = pathlib.Path(exe_str)
        if exe.exists():
            subprocess.Popen([str(exe)], cwd=str(exe.parent), env=self._build_clean_launch_env())
        else:
            QMessageBox.information(self, APP_NAME, f"Installed successfully to:\n{exe.parent}")
        self.close()

    def _on_failed(self, err: str) -> None:
        QMessageBox.critical(self, "Install failed", err)
        self._set_inputs_enabled(True)


def main() -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--silent", action="store_true")
    parser.add_argument("--dir", type=str, default="")
    parser.add_argument("--no-shortcuts", action="store_true")
    args, _ = parser.parse_known_args()

    if args.silent:
        target = pathlib.Path(args.dir) if args.dir else default_install_dir()
        try:
            exe = run_install(target, make_desktop=not args.no_shortcuts, make_startmenu=not args.no_shortcuts)
            print(f"INSTALLED_OK {exe}")
            return 0
        except Exception as exc:
            _write_setup_log(f"Silent install failed target={target}: {exc}", exc=exc)
            raise

    app = QApplication(sys.argv)
    ico = resource_path("keymapIOS.ico")
    if ico.exists():
        app.setWindowIcon(QIcon(str(ico)))
    win = SetupWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
