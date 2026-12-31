import os
import pathlib
import sys
import tempfile
import threading
import unittest
import zipfile
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import qCritical, qInstallMessageHandler
from PySide6.QtWidgets import QApplication

from bs5.core import diag_log
from bs5.core.scrcpy_view import ViewEvent
from bs5.ui.main_window import BlueStacksMainWindow
from installer import setup_wizard


_APP = QApplication.instance() or QApplication([])


class DiagnosticLoggingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._prev_sys_hook = sys.excepthook
        self._prev_thread_hook = threading.excepthook

    def tearDown(self) -> None:
        diag_log.close_logging()
        qInstallMessageHandler(None)
        sys.excepthook = self._prev_sys_hook
        threading.excepthook = self._prev_thread_hook

    def test_init_logging_creates_file_and_logs_causes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = pathlib.Path(tmp)
            try:
                log_file = diag_log.init_logging(log_dir, install_hooks=True)
                self.assertEqual(log_file, log_dir / "pcm-bs5.log")

                logger = diag_log.get_logger("bs5.test")
                diag_log.log_error_cause(
                    logger,
                    "Starting scrcpy failed",
                    cause="device offline",
                    exit_code=1,
                    serial="SER1",
                )
                qCritical("Simulated Qt critical render failure")
            finally:
                diag_log.close_logging()

            text = log_file.read_text(encoding="utf-8")
            self.assertIn("STARTUP", text)
            self.assertIn("Starting scrcpy failed", text)
            self.assertIn("cause=device offline", text)
            self.assertIn("exit_code=1", text)
            self.assertIn("serial=SER1", text)
            self.assertIn("Simulated Qt critical render failure", text)

    def test_packaged_app_still_gets_banner_and_crash_trace_after_an_early_logger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = pathlib.Path(tmp)
            with patch.object(diag_log, "is_packaged", return_value=True), patch.object(
                diag_log, "get_log_dir", return_value=log_dir
            ):
                try:
                    diag_log.get_logger("bs5.early").info("while modules load")
                    diag_log.init_logging()
                    self.assertTrue((log_dir / "crash-trace.log").exists())
                finally:
                    diag_log.close_logging()
            text = (log_dir / "pcm-bs5.log").read_text(encoding="utf-8")
            self.assertEqual(text.count("while modules load"), 1)
            self.assertEqual(text.count("STARTUP"), 1)

    def test_a_mirror_that_dies_leaves_its_cause_in_the_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_file = diag_log.init_logging(pathlib.Path(tmp), install_hooks=False)
            try:
                win = BlueStacksMainWindow(phone_client=MagicMock(), touch_adapter=MagicMock(is_ready=False))
                try:
                    win._spawn_worker = lambda fn: fn()
                    win.cmb_device.addItem("Pixel 8", "SER1")
                    win.start_stream()
                    win._on_view_event(win._session_handle, ViewEvent("ended", 1, "Could not open video stream"))
                finally:
                    win.close()
            finally:
                diag_log.close_logging()

            text = log_file.read_text(encoding="utf-8")
            self.assertIn("scrcpy ended by itself", text)
            self.assertIn("cause=Could not open video stream", text)
            self.assertIn("exit_code=1", text)

    def test_setup_wizard_writes_setup_log_on_failure_and_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            setup_log = root / "logs" / "setup.log"
            install_dir = root / "install_target"
            payload_zip = root / "payload.zip"
            with zipfile.ZipFile(payload_zip, "w") as zf:
                zf.writestr(setup_wizard.EXE_NAME, b"MZ-dummy")

            with (
                patch.object(setup_wizard, "get_setup_log_path", return_value=setup_log),
                patch.object(setup_wizard, "terminate_app_processes"),
            ):
                with patch.object(setup_wizard, "resource_path", return_value=root / "missing.zip"):
                    with self.assertRaises(FileNotFoundError):
                        setup_wizard.run_install(install_dir, make_desktop=False, make_startmenu=False)

                with (
                    patch.object(setup_wizard, "resource_path", return_value=payload_zip),
                    patch.object(setup_wizard.winreg, "CreateKey", side_effect=OSError("registry denied")),
                ):
                    exe_path = setup_wizard.run_install(install_dir, make_desktop=False, make_startmenu=False)
                    self.assertTrue(exe_path.exists())

            text = setup_log.read_text(encoding="utf-8")
            self.assertIn("Install aborted: payload missing", text)
            self.assertIn("Install start version=", text)
            self.assertIn("Extracted 1 payload entries", text)
            self.assertIn("Registry uninstall entry failed: registry denied", text)
            self.assertIn("Install complete", text)

    def test_setup_wizard_refuses_another_editions_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            payload_zip = root / "payload.zip"
            with zipfile.ZipFile(payload_zip, "w") as zf:
                zf.writestr(setup_wizard.EXE_NAME, b"MZ-dummy")
            for exe in setup_wizard.OTHER_EDITION_EXES:
                other = root / pathlib.Path(exe).stem
                other.mkdir()
                (other / exe).write_bytes(b"MZ-other")
                with (
                    patch.object(setup_wizard, "get_setup_log_path", return_value=root / "setup.log"),
                    patch.object(setup_wizard, "terminate_app_processes") as terminate,
                    patch.object(setup_wizard, "resource_path", return_value=payload_zip),
                    self.assertRaises(ValueError),
                ):
                    setup_wizard.run_install(other, make_desktop=False, make_startmenu=False)
                terminate.assert_not_called()
                self.assertEqual([f.name for f in other.iterdir()], [exe])


if __name__ == "__main__":
    unittest.main()
