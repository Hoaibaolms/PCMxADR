"""Background helper programs (adb, scrcpy): line-by-line output, and never left running after the app."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import threading
from typing import Any, Callable, Mapping, Optional, Sequence

from bs5.core.diag_log import get_logger

_LOG = get_logger("bs5.tool_process")


class ProcessJob:
    """Kill-on-close job: scrcpy.exe also starts adb.exe, and neither may outlive the app, even after a crash."""

    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    _JobObjectExtendedLimitInformation = 9

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class _ExtendedLimits(ctypes.Structure):
        pass

    _ExtendedLimits._fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]

    def __init__(self, handle: int, k32: Any) -> None:
        self._handle = handle
        self._k32 = k32

    @classmethod
    def own(cls, proc: Any) -> Optional["ProcessJob"]:
        """Put a just-started process in a kill-on-close job; None if Windows refuses."""
        process_handle = getattr(proc, "_handle", None)
        if os.name != "nt" or not isinstance(process_handle, int):
            return None
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.restype = wt.HANDLE
            k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wt.LPCWSTR]
            k32.SetInformationJobObject.restype = wt.BOOL
            k32.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
            k32.AssignProcessToJobObject.restype = wt.BOOL
            k32.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
            k32.TerminateJobObject.restype = wt.BOOL
            k32.TerminateJobObject.argtypes = [wt.HANDLE, wt.UINT]
            k32.CloseHandle.restype = wt.BOOL
            k32.CloseHandle.argtypes = [wt.HANDLE]
            job = k32.CreateJobObjectW(None, None)
            if not job:
                return None
            limits = cls._ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = cls._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(
                job, cls._JobObjectExtendedLimitInformation, ctypes.byref(limits), ctypes.sizeof(limits)
            ) or not k32.AssignProcessToJobObject(job, process_handle):
                _LOG.warning("job ownership unavailable (winerror=%s)", ctypes.get_last_error())
                k32.CloseHandle(job)
                return None
            return cls(job, k32)
        except Exception:
            return None

    def terminate(self) -> None:
        """End every process in the job and release it."""
        handle, self._handle = self._handle, 0
        if handle:
            self._k32.TerminateJobObject(handle, 1)
            self._k32.CloseHandle(handle)


class ToolProcess:
    """One long-running helper: every output line goes to ``on_line``, an unexpected exit to ``on_exit``.

    Both callbacks run on the reader thread. ``on_exit`` stays silent after ``stop()``.
    With ``takes_input`` it reads what ``send`` writes, and its input ends with ``stop()`` or with the app.
    """

    def __init__(
        self,
        args: Sequence[str],
        *,
        on_line: Callable[[str], None],
        on_exit: Optional[Callable[[int], None]] = None,
        env: Optional[Mapping[str, str]] = None,
        takes_input: bool = False,
    ) -> None:
        self._on_line = on_line
        self._on_exit = on_exit
        self._stopping = False
        self._proc = subprocess.Popen(
            list(args),
            stdin=subprocess.PIPE if takes_input else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=None if env is None else {**os.environ, **env},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._job = ProcessJob.own(self._proc)
        self._reader = threading.Thread(target=self._read, name="tool-output", daemon=True)
        self._reader.start()

    @property
    def pid(self) -> int:
        return int(self._proc.pid)

    @property
    def is_running(self) -> bool:
        return self._proc.poll() is None

    def send(self, line: str) -> None:
        """Give the program one line of input; nothing happens when it has already ended."""
        assert self._proc.stdin is not None
        try:
            os.write(self._proc.stdin.fileno(), f"{line}\n".encode())
        except (OSError, ValueError):  # it ended by itself, or was stopped
            _LOG.info("the program is gone, input dropped: %s", line)

    def _read(self) -> None:
        stream = self._proc.stdout
        assert stream is not None
        with stream:
            for raw in stream:
                line = raw.strip()
                if not line:
                    continue
                try:
                    self._on_line(line)
                except Exception:
                    _LOG.exception("tool output handler failed")
        code = self._proc.wait()
        if not self._stopping and self._on_exit is not None:
            self._on_exit(int(code))

    def stop(self) -> None:
        """End the program and everything it started; safe to call twice or from its own callbacks."""
        self._stopping = True
        if self._job is not None:
            self._job.terminate()
        if self._proc.poll() is None:
            self._proc.kill()
        if self._proc.stdin is not None:
            self._proc.stdin.close()
        if threading.current_thread() is not self._reader:
            self._reader.join(timeout=2.0)
