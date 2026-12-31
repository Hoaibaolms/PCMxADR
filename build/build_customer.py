"""Compile PCM BS5 and package its customer installer."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree

from build_touch_server import check_touch_jar
from make_payload import ROOT, SCRCPY_DIR, check_scrcpy, make_payload


APP_EXE = "PCM_BS5.exe"
SETUP_EXE = "PCM_BS5_Setup.exe"


def build_installer(output_dir: Path) -> Path:
    check_scrcpy(SCRCPY_DIR)  # fail now, not after the long compile
    check_touch_jar()
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pcm-bs5-", dir=output_dir) as temporary:
        work = Path(temporary)
        shutil.copy2(ROOT / "main.py", work)
        shutil.copytree(ROOT / "bs5", work / "bs5", ignore=shutil.ignore_patterns("__pycache__"))
        assets = ROOT / "assets"
        report = work / "compile.xml"
        subprocess.run([
            sys.executable, "-m", "nuitka", "--standalone", "--enable-plugin=pyside6",
            "--windows-console-mode=disable", "--assume-yes-for-downloads",
            "--nofollow-import-to=pdb,bdb",
            f"--output-dir={work}", f"--output-filename={APP_EXE}", f"--report={report}",
            f"--windows-icon-from-ico={assets / 'keymapIOS.ico'}",
            f"--include-data-dir={assets / 'qrcAssets'}=assets/qrcAssets",
            f"--include-data-files={assets / 'keymapIOS.ico'}=assets/keymapIOS.ico",
            f"--include-data-files={assets / 'keymapIOS_logo.png'}=assets/keymapIOS_logo.png",
            f"--include-data-files={assets / 'app_cursor.png'}=assets/app_cursor.png",
            f"--include-data-files={assets / 'app_hand_cursor.png'}=assets/app_hand_cursor.png",
            f"--include-data-files={assets / 'pcm-bs5-touch.jar'}=assets/pcm-bs5-touch.jar",
            f"--include-data-dir={ROOT / 'presets'}=presets",
            str(work / "main.py"),
        ], cwd=work, check=True)

        modules = {node.attrib["name"]: node.attrib["kind"] for node in ElementTree.parse(report).findall("module")}
        if modules.get("__main__") != "PythonMainModule":
            raise SystemExit("Customer build missing compiled entry point.")
        if not modules.get("bs5.ui.main_window", "").startswith("Compiled"):
            raise SystemExit("Customer build missing compiled module: bs5.ui.main_window")
        if any(name.startswith("bs5.") and not kind.startswith("Compiled") for name, kind in modules.items()):
            raise SystemExit("Customer build contains uncompiled bs5 modules.")

        app_dir = work / "main.dist"
        for path in app_dir.rglob("*"):
            if path.is_file() and path.suffix.lower() in {".py", ".pyc", ".pyo", ".pyi", ".pdb", ".pyz"}:
                raise SystemExit(f"Unexpected source, bytecode, or symbols in customer build: {path.relative_to(app_dir)}")

        payload = work / "payload.zip"
        make_payload(app_dir, payload, executable_name=APP_EXE)
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
            "--distpath", str(work / "setup"), "--workpath", str(work / "setup_build"),
            str(ROOT / "build" / "PCM_BS5_Setup.spec"),
        ], cwd=ROOT, env={**os.environ, "PCMIOS_SETUP_PAYLOAD": str(payload)}, check=True)
        installer = output_dir / SETUP_EXE
        (work / "setup" / installer.name).replace(installer)
        return installer


def main() -> None:
    print(build_installer(ROOT / "output"))


if __name__ == "__main__":
    main()
