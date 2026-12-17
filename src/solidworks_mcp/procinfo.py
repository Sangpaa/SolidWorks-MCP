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


class _ProcessEntry(ctypes.Structure):
    _fields_ = [("dwSize", ctypes.c_uint32), ("cntUsage", ctypes.c_uint32),
                ("th32ProcessID", ctypes.c_uint32), ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", ctypes.c_uint32), ("cntThreads", ctypes.c_uint32),
                ("th32ParentProcessID", ctypes.c_uint32), ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", ctypes.c_uint32), ("szExeFile", ctypes.c_wchar * 260)]


def processes() -> list:
    """Every running process as (pid, parent pid, exe name); [] when unreadable."""
    if sys.platform != "win32":
        return []
    try:
        k32 = ctypes.WinDLL("kernel32")
        k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        k32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessEntry)]
        k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessEntry)]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == ctypes.c_void_p(-1).value:
            return []
        out = []
        try:
            entry = _ProcessEntry()
            entry.dwSize = ctypes.sizeof(entry)
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                out.append((int(entry.th32ProcessID), int(entry.th32ParentProcessID), entry.szExeFile))
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
        return out
    except Exception:  # noqa: BLE001 - diagnostics only
        return []


def image_path(pid) -> "str | None":
    """Full path of process `pid`'s executable."""
    if sys.platform != "win32" or not pid:
        return None
    try:
        kernel32, _ = _libs()
        kernel32.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p,
                                                        ctypes.POINTER(ctypes.c_uint32)]
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return None
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_uint32(len(buf))
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return None
            return buf.value
        finally:
            kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001 - diagnostics only
        return None


def helper_pids(pid, table=None, path_of=None) -> list:
    """Processes that work for SolidWorks `pid` and can hold its calls with a
    dialog of their own: its descendants (the Simulation solver STAR.exe,
    CWANALYSISPROC.exe, ...) and any other process started from SolidWorks'
    install folder. `table`/`path_of` are for tests."""
    if not pid:
        return []
    table = processes() if table is None else table
    path_of = image_path if path_of is None else path_of
    children = {}
    for p, parent, _ in table:
        children.setdefault(parent, []).append(p)
    found, todo = set(), list(children.get(pid, []))
    while todo:
        p = todo.pop()
        if p not in found and p != pid:
            found.add(p)
            todo.extend(children.get(p, []))
    sw_path = path_of(pid)
    if sw_path:
        root = sw_path.rsplit("\\", 1)[0].lower() + "\\"
        for p, _, exe in table:
            if p == pid or p in found or not exe.lower().endswith(".exe"):
                continue
            path = path_of(p)
            if path and path.lower().startswith(root):
                found.add(p)
    return sorted(found)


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


class _MemoryStatus(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_uint32), ("dwMemoryLoad", ctypes.c_uint32),
                ("ullTotalPhys", ctypes.c_uint64), ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64), ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64), ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64)]


_PROCESS_QUERY_INFORMATION = 0x0400
_PROCESS_VM_READ = 0x0010


def process_memory(pid) -> "dict | None":
    """Committed (private) bytes and working set of the process `pid`."""
    if sys.platform != "win32" or not pid:
        return None
    try:
        kernel32, psapi = _libs()
        handle = kernel32.OpenProcess(_PROCESS_QUERY_INFORMATION | _PROCESS_VM_READ, False, int(pid))
        if not handle:
            handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return None
        try:
            counters = _MemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return None
            return {"private": int(counters.PrivateUsage), "working_set": int(counters.WorkingSetSize)}
        finally:
            kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001 - diagnostics only
        return None


def system_commit() -> "dict | None":
    """The system's commit charge: bytes still free and the limit (RAM + page file)."""
    if sys.platform != "win32":
        return None
    try:
        status = _MemoryStatus()
        status.dwLength = ctypes.sizeof(status)
        if not ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return {"free": int(status.ullAvailPageFile), "limit": int(status.ullTotalPageFile)}
    except Exception:  # noqa: BLE001 - diagnostics only
        return None


_SYNCHRONIZE = 0x00100000


def wait_for_exit(pid, timeout_s) -> bool:
    """True once process `pid` has ended (or no longer exists), False after
    timeout_s. Waits on the process handle: the image path stays readable while
    any handle to an ended process is open."""
    if sys.platform != "win32" or not pid:
        return True
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(_SYNCHRONIZE, False, int(pid))
    if not handle:
        return True  # gone already
    try:
        return kernel32.WaitForSingleObject(handle, int(timeout_s * 1000)) == 0  # WAIT_OBJECT_0
    finally:
        kernel32.CloseHandle(handle)


def launch_detached(exe) -> None:
    """Start `exe` so that it does not end with this server: out of the
    server's job object when the job allows that, else through Explorer, whose
    child it then is."""
    import subprocess
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        subprocess.Popen([exe], close_fds=True, creationflags=flags | 0x01000000)  # CREATE_BREAKAWAY_FROM_JOB
    except OSError:
        subprocess.Popen(["explorer.exe", exe], close_fds=True, creationflags=flags)
