"""Compile phone/TouchServer.java into assets/pcm-bs5-touch.jar.

Run it after changing the source or scrcpy's version, then commit the jar: only this step needs JAVA_HOME
(JDK 17) and ANDROID_HOME (one platform and one build-tools version); the app build just packs the jar.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "phone" / "TouchServer.java"
SCRCPY_API = ROOT / "phone" / "scrcpy_api"  # what it calls in scrcpy-server, to compile against only
JAR = ROOT / "assets" / "pcm-bs5-touch.jar"
SOURCE_HASH = "source.sha256"  # inside the jar, so that a jar older than its source is noticed


def source_hash() -> str:
    return hashlib.sha256(SOURCE.read_text(encoding="utf-8").encode("utf-8")).hexdigest()


def check_touch_jar() -> None:
    with zipfile.ZipFile(JAR) as jar:
        if jar.read(SOURCE_HASH).decode() != source_hash():
            raise SystemExit(f"{JAR.name} is older than {SOURCE.name}: run build/build_touch_server.py")


def build() -> None:
    java = Path(os.environ["JAVA_HOME"]) / "bin"
    sdk = Path(os.environ["ANDROID_HOME"])
    android = max((sdk / "platforms").glob("android-*/android.jar"))
    d8 = max((sdk / "build-tools").glob("*/lib/d8.jar"))
    with tempfile.TemporaryDirectory(prefix="touch-server-") as folder:
        work = Path(folder)
        subprocess.run([
            java / "javac.exe", "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:all,-options",
            "-bootclasspath", android, "-sourcepath", SCRCPY_API, "-d", work, SOURCE,
        ], check=True)
        classes = sorted((work / "pcm" / "bs5").glob("*.class"))
        subprocess.run([
            java / "java.exe", f"-Djava.io.tmpdir={work}", "-cp", d8, "com.android.tools.r8.D8", "--release",
            "--min-api", "21", "--lib", android, "--classpath", work, "--output", work, *classes,
        ], check=True)
        with zipfile.ZipFile(JAR, "w", compression=zipfile.ZIP_DEFLATED) as jar:
            for name, data in (("classes.dex", (work / "classes.dex").read_bytes()), (SOURCE_HASH, source_hash())):
                jar.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
    print(f"{JAR}: {JAR.stat().st_size} bytes")


if __name__ == "__main__":
    sys.exit(build())
