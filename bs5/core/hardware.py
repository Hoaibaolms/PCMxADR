"""The PC's processor, graphics card and memory, read straight from Windows; shown on the Đồ họa tab."""

from __future__ import annotations

import ctypes as c
import os
import re
import uuid
import winreg
from dataclasses import dataclass
from typing import Any, Callable, List, Optional

from bs5.core.diag_log import get_logger

_LOG = get_logger("bs5.hardware")


@dataclass(frozen=True, slots=True)
class CpuInfo:
    name: str
    mhz: int
    cores: int
    threads: int


@dataclass(frozen=True, slots=True)
class GpuInfo:
    name: str
    mhz: int  # highest clock; 0 = the driver does not tell
    cores: int  # 0 = the driver does not tell; only NVIDIA's does
    memory_gb: int


@dataclass(frozen=True, slots=True)
class HardwareInfo:
    cpu: Optional[CpuInfo]
    gpu: Optional[GpuInfo]  # None also when there is no graphics card of its own
    ram_gb: Optional[int]


def read_hardware() -> HardwareInfo:
    """This PC's parts; one that cannot be read is None and does not take the others with it."""

    def attempt(read: Callable[[], Any]) -> Any:
        try:
            return read()
        except Exception:
            _LOG.warning("%s failed", read.__name__, exc_info=True)
            return None

    return HardwareInfo(attempt(read_cpu), attempt(read_gpu), attempt(read_ram_gb))


def _short(name: str) -> str:
    """Without the parts nobody says: (R), (TM), the clock and the built-in graphics."""
    name = re.sub(r"\((?:R|TM|C)\)|®|™|\bCPU\b|@.*", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\s(?:with|w/) .*Graphics|(?:\s\d+-Core)? Processor", "", name)
    return " ".join(name.split())


def read_cpu() -> CpuInfo:
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
        name = winreg.QueryValueEx(key, "ProcessorNameString")[0]
        mhz = winreg.QueryValueEx(key, "~MHz")[0]
    return CpuInfo(_short(name), mhz, _physical_cores(), os.cpu_count() or 0)


def _physical_cores() -> int:
    kernel32 = c.WinDLL("kernel32")
    size = c.c_ulong(0)
    kernel32.GetLogicalProcessorInformationEx(0, None, c.byref(size))  # 0 = one record per core
    data = c.create_string_buffer(size.value)
    if not kernel32.GetLogicalProcessorInformationEx(0, data, c.byref(size)):
        return 0
    cores = at = 0
    while at < size.value:
        cores += 1
        at += int.from_bytes(data.raw[at + 4 : at + 8], "little")
    return cores


def read_ram_gb() -> int:
    """What is plugged in, not the slightly smaller part Windows can use."""
    kilobytes = c.c_ulonglong(0)
    if not c.WinDLL("kernel32").GetPhysicallyInstalledSystemMemory(c.byref(kilobytes)):
        raise OSError("the PC does not tell its memory size")
    return round(kilobytes.value / 1024**2)


# ---- graphics card ----
def _guid(text: str) -> Any:
    return (c.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


_FACTORY = _guid("78ee5945-c36e-4b13-a669-005dd11c0f06")
_LIST = _guid("526c7776-40e9-459b-b711-f32ad76dfc28")
_ADAPTER = _guid("f0db4c7f-fe5a-42a2-bd62-f2a6cf6fc83e")
_D3D11_GRAPHICS = _guid("8c47866b-7583-450d-f0f0-6bada895af4b")
_LUID, _DESCRIPTION, _DEDICATED_MEMORY, _IS_HARDWARE, _IS_INTEGRATED = 0, 2, 7, 11, 12  # DXCoreAdapterProperty


def _call(obj: c.c_void_p, slot: int, *args: Any, result: Any = c.HRESULT) -> Any:
    """Call a COM method by its place in the object's table; a failed HRESULT raises OSError."""
    table = c.cast(obj, c.POINTER(c.POINTER(c.c_void_p))).contents
    kinds = [type(arg) if isinstance(arg, c._SimpleCData) else c.c_void_p for arg in args]
    return c.WINFUNCTYPE(result, c.c_void_p, *kinds)(table[slot])(obj, *args)


def _property(adapter: c.c_void_p, number: int, kind: Any) -> Any:
    value = kind()
    _call(adapter, 6, c.c_uint32(number), c.c_size_t(c.sizeof(value)), c.byref(value))
    return value


def read_gpu() -> Optional[GpuInfo]:
    """The graphics card of its own with the most memory; None when there is only built-in graphics."""
    factory, adapters = c.c_void_p(), c.c_void_p()
    found: List[tuple] = []
    create = c.WinDLL("dxcore").DXCoreCreateAdapterFactory  # Windows 10 2004 or later
    create.restype = c.HRESULT
    create(_FACTORY, c.byref(factory))
    try:
        _call(factory, 3, c.c_uint32(1), _D3D11_GRAPHICS, _LIST, c.byref(adapters))
        try:
            for index in range(_call(adapters, 4, result=c.c_uint32)):
                adapter = c.c_void_p()
                _call(adapters, 3, c.c_uint32(index), _ADAPTER, c.byref(adapter))
                try:
                    if _property(adapter, _IS_HARDWARE, c.c_bool) and not _property(adapter, _IS_INTEGRATED, c.c_bool):
                        name = _property(adapter, _DESCRIPTION, c.c_char * 256).value.decode("utf-8", "replace")
                        memory = _property(adapter, _DEDICATED_MEMORY, c.c_uint64).value
                        found.append((memory, name, _property(adapter, _LUID, c.c_uint64).value))
                finally:
                    _call(adapter, 2, result=c.c_ulong)
        finally:
            _call(adapters, 2, result=c.c_ulong)
    finally:
        _call(factory, 2, result=c.c_ulong)
    if not found:
        return None
    memory, name, luid = max(found)
    return GpuInfo(_short(name), _gpu_mhz(luid), _nvidia_cores(name), round(memory / 1024**3))


class _OpenAdapter(c.Structure):
    _fields_ = [("luid", c.c_uint32 * 2), ("handle", c.c_uint32)]


class _NodePerfData(c.Structure):  # D3DKMT_NODE_PERFDATA, frequencies in Hz
    _fields_ = [
        ("node", c.c_uint32), ("adapter", c.c_uint32), ("now", c.c_uint64), ("highest", c.c_uint64),
        ("highest_oc", c.c_uint64), ("volts", c.c_uint32 * 3), ("transitions", c.c_uint64),
    ]  # fmt: skip


class _QueryAdapter(c.Structure):
    _fields_ = [("handle", c.c_uint32), ("kind", c.c_int), ("data", c.c_void_p), ("size", c.c_uint32)]


def _gpu_mhz(luid: int) -> int:
    """The highest clock of the card's 3D part, as its driver reports it to Windows, whatever the make."""
    gdi32 = c.WinDLL("gdi32")
    card = _OpenAdapter((c.c_uint32 * 2)(luid & 0xFFFFFFFF, luid >> 32))
    if gdi32.D3DKMTOpenAdapterFromLuid(c.byref(card)):
        return 0
    try:
        data = _NodePerfData()
        query = _QueryAdapter(card.handle, 61, c.addressof(data), c.sizeof(data))  # 61 = KMTQAITYPE_NODEPERFDATA
        return 0 if gdi32.D3DKMTQueryAdapterInfo(c.byref(query)) else round(data.highest / 1e6)
    finally:
        gdi32.D3DKMTCloseAdapter(c.byref(c.c_uint32(card.handle)))


def _nvidia_cores(name: str) -> int:
    """Windows does not know a card's core count, but NVIDIA's driver brings a library that does."""
    try:
        nvml = c.CDLL("nvml.dll")
    except OSError:
        return 0
    if nvml.nvmlInit_v2():
        return 0
    try:
        count, cores = c.c_uint(0), c.c_uint(0)
        nvml.nvmlDeviceGetCount_v2(c.byref(count))
        for index in range(count.value):
            card, text = c.c_void_p(), c.create_string_buffer(96)
            nvml.nvmlDeviceGetHandleByIndex_v2(index, c.byref(card))
            nvml.nvmlDeviceGetName(card, text, c.c_uint(len(text)))
            if text.value and text.value.decode("utf-8", "replace") in name:
                if not nvml.nvmlDeviceGetNumGpuCores(card, c.byref(cores)):
                    return cores.value
        return 0
    except AttributeError:  # a driver from before 2021 cannot count them
        return 0
    finally:
        nvml.nvmlShutdown()
