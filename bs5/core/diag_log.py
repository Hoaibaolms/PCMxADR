"""Central rotating diagnostic logger recording app errors and exact root causes."""

from __future__ import annotations

import faulthandler
import json
import logging
import os
import pathlib
import platform
import sys
import threading
from logging.handlers import RotatingFileHandler
from typing import IO, Any, Optional, Union

from bs5.core.paths import get_log_dir, get_scrcpy_dir, is_packaged

_LOCK = threading.Lock()
_ACTIVE_HANDLER: Optional[RotatingFileHandler] = None
_ACTIVE_LOG_PATH: Optional[pathlib.Path] = None
_FAULT_STREAM: Optional[IO[str]] = None
_HOOKS_INSTALLED = False


def _install_global_hooks() -> None:
    global _HOOKS_INSTALLED
    if _HOOKS_INSTALLED:
        return
    _HOOKS_INSTALLED = True

    orig_excepthook = sys.excepthook

    def _sys_hook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            orig_excepthook(exc_type, exc_value, exc_tb)
            return
        try:
            get_logger("bs5.unhandled").critical(
                "Unhandled exception in main thread | cause=%s",
                exc_value,
                exc_info=(exc_type, exc_value, exc_tb),
            )
            flush_logs()
        except Exception:
            pass
        orig_excepthook(exc_type, exc_value, exc_tb)

    sys.excepthook = _sys_hook

    if hasattr(threading, "excepthook"):
        orig_thread_hook = threading.excepthook

        def _thread_hook(args) -> None:
            try:
                tname = getattr(args.thread, "name", None) or "unknown"
                get_logger("bs5.thread").error(
                    "Unhandled exception in thread=%s | cause=%s",
                    tname,
                    args.exc_value,
                    exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
                )
                flush_logs()
            except Exception:
                pass
            orig_thread_hook(args)

        threading.excepthook = _thread_hook

    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler

        def _qt_msg_handler(msg_type, context, message) -> None:
            try:
                text = str(message or "").strip()
                if not text:
                    return
                if msg_type in (
                    QtMsgType.QtWarningMsg,
                    QtMsgType.QtCriticalMsg,
                    QtMsgType.QtFatalMsg,
                ):
                    lvl = logging.ERROR if msg_type != QtMsgType.QtWarningMsg else logging.WARNING
                    get_logger("bs5.qt").log(lvl, "[Qt] %s", text)
            except Exception:
                pass

        qInstallMessageHandler(_qt_msg_handler)
    except Exception:
        pass


def init_logging(
    log_dir: Optional[pathlib.Path] = None,
    *,
    install_hooks: bool = True,
    log_startup_banner: bool = True,
) -> pathlib.Path:
    """Configure UTF-8 rotating file logging at pcm-bs5.log."""
    global _ACTIVE_HANDLER, _ACTIVE_LOG_PATH
    target_dir = pathlib.Path(log_dir) if log_dir is not None else get_log_dir()
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    log_path = target_dir / "pcm-bs5.log"

    with _LOCK:
        global _FAULT_STREAM
        root_logger = logging.getLogger("bs5")
        root_logger.setLevel(logging.INFO)
        root_logger.propagate = False

        if _ACTIVE_HANDLER is not None and _ACTIVE_LOG_PATH != log_path:
            try:
                root_logger.removeHandler(_ACTIVE_HANDLER)
                _ACTIVE_HANDLER.close()
            except Exception:
                pass
            _ACTIVE_HANDLER = None
            _ACTIVE_LOG_PATH = None

        # The packaged app opens the log while its modules load (see get_logger): keep that file open,
        # but still install the hooks and write the banner below.
        if _ACTIVE_HANDLER is None:
            try:
                handler = RotatingFileHandler(
                    log_path,
                    maxBytes=5 * 1024 * 1024,
                    backupCount=3,
                    encoding="utf-8",
                    delay=False,
                )
                handler.setLevel(logging.INFO)
                handler.setFormatter(
                    logging.Formatter("%(asctime)s [%(levelname)s] [%(threadName)s] %(name)s: %(message)s")
                )
                root_logger.addHandler(handler)
                _ACTIVE_HANDLER = handler
                _ACTIVE_LOG_PATH = log_path
            except OSError:
                pass

        if install_hooks:
            _install_global_hooks()
            if _FAULT_STREAM is None:
                try:
                    crash_log = target_dir / "crash-trace.log"
                    _FAULT_STREAM = crash_log.open("a", encoding="utf-8", errors="replace")
                    faulthandler.enable(file=_FAULT_STREAM, all_threads=True)
                except Exception:
                    _FAULT_STREAM = None

    if log_startup_banner:
        root_logger.info(
            "STARTUP os=%s arch=%s py=%s packaged=%s cpu=%s scrcpy=%s",
            platform.platform(),
            platform.machine(),
            platform.python_version(),
            is_packaged(),
            os.cpu_count(),
            get_scrcpy_dir(),
        )
    return log_path


def flush_logs() -> None:
    with _LOCK:
        if _ACTIVE_HANDLER is not None:
            try:
                _ACTIVE_HANDLER.flush()
            except Exception:
                pass


def close_logging() -> None:
    """Flush and close the active rotating log handler (used cleanly by tests or shutdown)."""
    global _ACTIVE_HANDLER, _ACTIVE_LOG_PATH, _FAULT_STREAM
    with _LOCK:
        root_logger = logging.getLogger("bs5")
        if _ACTIVE_HANDLER is not None:
            try:
                root_logger.removeHandler(_ACTIVE_HANDLER)
                _ACTIVE_HANDLER.flush()
                _ACTIVE_HANDLER.close()
            except Exception:
                pass
            _ACTIVE_HANDLER = None
            _ACTIVE_LOG_PATH = None
        if _FAULT_STREAM is not None:
            try:
                faulthandler.disable()
            except Exception:
                pass
            try:
                _FAULT_STREAM.flush()
                _FAULT_STREAM.close()
            except Exception:
                pass
            _FAULT_STREAM = None


def get_logger(name: str = "bs5") -> logging.Logger:
    if is_packaged() and _ACTIVE_HANDLER is None:
        try:
            init_logging(install_hooks=False, log_startup_banner=False)
        except Exception:
            pass
    norm = name if (name == "bs5" or name.startswith("bs5.")) else f"bs5.{name}"
    return logging.getLogger(norm)


def _format_value(val: Any) -> str:
    if isinstance(val, pathlib.Path):
        return str(val)
    if isinstance(val, (dict, list, tuple)):
        try:
            return json.dumps(val, ensure_ascii=False, default=str)
        except Exception:
            return str(val)
    return str(val)


def log_error_cause(
    logger_or_name: Union[logging.Logger, str],
    summary: str,
    *,
    cause: str = "",
    level: int = logging.ERROR,
    exc_info: Any = None,
    **fields: Any,
) -> None:
    """Emit a consistent structured error entry with root-cause hypothesis and context."""
    log = get_logger(logger_or_name) if isinstance(logger_or_name, str) else logger_or_name
    parts = [summary]
    if cause:
        parts.append(f"cause={cause}")
    for key, value in fields.items():
        if value is None or value == "":
            continue
        parts.append(f"{key}={_format_value(value)}")
    log.log(level, " | ".join(parts), exc_info=exc_info)
    if level >= logging.ERROR:
        flush_logs()
