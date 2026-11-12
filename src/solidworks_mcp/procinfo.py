"""Process figures the server reads to tell a busy SolidWorks from a busy server.

Windows only, through ctypes (no psutil dependency). Every function returns
None instead of raising when the figure cannot be read: they feed diagnostics,
and a diagnostic must never break the call it describes.
"""

import ctypes
import sys

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _libs():
    """Private kernel32/psapi handles with their own prototypes, so setting
    argtypes here never changes ctypes.windll for the rest of the server."""
    global _K32, _PSAPI
    if _K32 is None:
        k32 = ctypes.WinDLL("kernel32")
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.c_void_p] * 4
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        psapi = ctypes.WinDLL("psapi")
        psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
        _K32, _PSAPI = k32, psapi
    return _K32, _PSAPI


_K32 = _PSAPI = None


class _FileTime(ctypes.Structure):
    _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]

    def seconds(self) -> float:
        return ((self.high << 32) | self.low) / 1e7  # 100 ns units


class _MemoryCounters(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_uint32), ("PageFaultCount", ctypes.c_uint32),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t)]


def cpu_seconds(pid) -> "float | None":
    """User + kernel CPU time the process `pid` has used, in seconds."""
    if sys.platform != "win32" or not pid:
        return None
    try:
        kernel32, _ = _libs()
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return None
        try:
            created, exited, kernel, user = _FileTime(), _FileTime(), _FileTime(), _FileTime()
            if not kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                            ctypes.byref(kernel), ctypes.byref(user)):
                return None
            return kernel.seconds() + user.seconds()
        finally:
            kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001 - diagnostics only
        return None


def private_bytes() -> "int | None":
    """Memory committed by this (the server's) process, in bytes."""
    if sys.platform != "win32":
        return None
    try:
        counters = _MemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        kernel32, psapi = _libs()
        process = kernel32.GetCurrentProcess()
        if not psapi.GetProcessMemoryInfo(process, ctypes.byref(counters), counters.cb):
            return None
        return int(counters.PrivateUsage)
    except Exception:  # noqa: BLE001 - diagnostics only
        return None
