"""Application launcher for the BlueStacks 5 Windows Shell & Keymapper recreation."""

from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from bs5.core.diag_log import close_logging, get_logger, init_logging, log_error_cause
from bs5.core.manager import ImapManager
from bs5.core.paths import get_bundle_root
from bs5.ui.app_cursor import install_app_cursor
from bs5.ui.main_window import BlueStacksMainWindow


def main() -> int:
    # Mouse look runs on two latency-critical Python threads (2 ms raw-input poll and the USB touch
    # writer). With the default 5 ms GIL hand-off, a busy UI thread (many keys at once, busy
    # match) could hold them back a whole report and make camera speed uneven.
    sys.setswitchinterval(0.0005)
    try:
        init_logging()
    except Exception:
        pass
    log = get_logger("bs5.main")
    try:
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
        app = QApplication(sys.argv)
        app.setApplicationName("PCM BS5")
        ico = get_bundle_root() / "assets" / "keymapIOS.ico"
        if ico.exists():
            app.setWindowIcon(QIcon(str(ico)))
        install_app_cursor(app)

        manager = ImapManager()
        win = BlueStacksMainWindow(manager=manager)
        win.show()
        rc = int(app.exec())
        log.info("SHUTDOWN exit_code=%s", rc)
        return rc
    except Exception as exc:
        log_error_cause(log, "Fatal app failure", cause=str(exc), exc_info=True)
        raise
    finally:
        close_logging()


if __name__ == "__main__":
    raise SystemExit(main())
