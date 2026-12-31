"""Put the scrcpy folder beside the app executable and zip everything for Setup."""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bs5.core.scrcpy_touch import SCRCPY_VERSION  # noqa: E402

SCRCPY_DIR = ROOT / "vendor" / "scrcpy"
SCRCPY_FILES = ("scrcpy.exe", "scrcpy-server", "adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "SDL3.dll")


def check_scrcpy(folder: pathlib.Path) -> None:
    """The touch link only works with the exact scrcpy version it was written for."""
    missing = [name for name in SCRCPY_FILES if not (folder / name).is_file()]
    if missing:
        raise SystemExit(f"Incomplete scrcpy {SCRCPY_VERSION} in {folder}: missing {', '.join(missing)}")
    shown = subprocess.run([str(folder / "scrcpy.exe"), "--version"], capture_output=True, text=True, check=True).stdout
    if not shown.startswith(f"scrcpy {SCRCPY_VERSION} "):
        raise SystemExit(f"Need scrcpy {SCRCPY_VERSION} in {folder}, found: {shown.splitlines()[:1]}")


def make_payload(app_dir: pathlib.Path, output: pathlib.Path, *, executable_name: str) -> None:
    if not (app_dir / executable_name).is_file():
        raise SystemExit(f"Missing app executable: {app_dir / executable_name}")
    check_scrcpy(SCRCPY_DIR)
    shutil.copytree(SCRCPY_DIR, app_dir / "scrcpy")

    entries = [path for path in sorted(app_dir.rglob("*")) if path.is_file()]
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in entries:
            zf.write(path, path.relative_to(app_dir).as_posix())

    total_bytes = sum(path.stat().st_size for path in entries)
    print(f"payload.zip written: {output}", flush=True)
    print(f"  entries      : {len(entries)}")
    print(f"  uncompressed : {total_bytes / (1024 * 1024):.1f} MB")
    print(f"  compressed   : {output.stat().st_size / (1024 * 1024):.1f} MB")
