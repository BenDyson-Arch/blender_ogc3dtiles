"""Memory used by this Blender, for the memory cap (no bpy).

``used_mb()``: on macOS the process's physical footprint (``task_info`` TASK_VM_INFO
``phys_footprint``, what Activity Monitor shows as Memory), which on Apple silicon includes what
the GPU holds for the process (unified memory); on Linux the resident set (``/proc/self/statm``);
on Windows the private bytes. Elsewhere None. ``gpu_counted()``: whether that figure already
includes GPU memory (macOS); otherwise the caller adds an estimate. ``physical_mb()``: the
machine's RAM.

``mem_factor`` is the cap's feedback step, as CesiumJS's ``memoryAdjustedScreenSpaceError``: over
the budget the SSE multiplier grows by STEP per check, under RELAX_BELOW of it (and the view
loaded) it shrinks by STEP back towards 1; MAX_FACTOR bounds it."""
from __future__ import annotations

import ctypes
import os
import sys

# per check (ui.MEM_PERIOD_S): about x1.5 a second, CesiumJS does x1.02 a frame
STEP = 1.1
RELAX_BELOW = 0.85         # share of the budget under which detail comes back
MAX_FACTOR = 8.0
# automatic budget: this share of the machine's RAM (9.6 GB on a 16 GB Mac)
AUTO_SHARE = 0.6


def physical_mb() -> float | None:
    try:
        if sys.platform == "win32":
            class MS(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            m = MS()
            m.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.ullTotalPhys / 1048576.0
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 1048576.0
    except (ValueError, OSError, AttributeError):
        return None


def budget_mb(setting_gb: float) -> float | None:
    """The cap in MB: the setting, or AUTO_SHARE of the RAM when it is 0."""
    if setting_gb > 0:
        return setting_gb * 1024.0
    ram = physical_mb()
    return ram * AUTO_SHARE if ram else None


def _mac_footprint() -> float | None:
    # task_vm_info_data_t (mach/task_info.h) up to phys_footprint; its count is in natural_t
    # (32-bit) units
    class TaskVMInfo(ctypes.Structure):
        _fields_ = [
            ("virtual_size", ctypes.c_uint64),
            ("region_count", ctypes.c_int32),
            ("page_size", ctypes.c_int32),
            ("resident_size", ctypes.c_uint64),
            ("resident_size_peak", ctypes.c_uint64),
            ("device", ctypes.c_uint64),
            ("device_peak", ctypes.c_uint64),
            ("internal", ctypes.c_uint64),
            ("internal_peak", ctypes.c_uint64),
            ("external", ctypes.c_uint64),
            ("external_peak", ctypes.c_uint64),
            ("reusable", ctypes.c_uint64),
            ("reusable_peak", ctypes.c_uint64),
            ("purgeable_volatile_pmap", ctypes.c_uint64),
            ("purgeable_volatile_resident", ctypes.c_uint64),
            ("purgeable_volatile_virtual", ctypes.c_uint64),
            ("compressed", ctypes.c_uint64),
            ("compressed_peak", ctypes.c_uint64),
            ("compressed_lifetime", ctypes.c_uint64),
            ("phys_footprint", ctypes.c_uint64),
        ]

    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    TASK_VM_INFO = 22
    info = TaskVMInfo()
    count = ctypes.c_uint32(ctypes.sizeof(TaskVMInfo) // 4)
    libc.mach_task_self.restype = ctypes.c_uint32
    task = libc.mach_task_self()
    kr = libc.task_info(task, TASK_VM_INFO, ctypes.byref(info), ctypes.byref(count))
    if kr != 0 or not info.phys_footprint:
        return None
    return info.phys_footprint / 1048576.0


_FAILED = [False]


def used_mb() -> float | None:
    if _FAILED[0]:
        return None
    try:
        if sys.platform == "darwin":
            return _mac_footprint()
        if sys.platform.startswith("linux"):
            with open("/proc/self/statm") as fh:
                return int(fh.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1048576.0
        if sys.platform == "win32":

            class PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                    ("PrivateUsage", ctypes.c_size_t),
                ]

            c = PMC()
            c.cb = ctypes.sizeof(PMC)
            h = ctypes.windll.kernel32.GetCurrentProcess()
            ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(c), c.cb)
            return c.PrivateUsage / 1048576.0
    except Exception:  # noqa: BLE001
        _FAILED[0] = True
    return None


def gpu_counted() -> bool:
    return sys.platform == "darwin"


def mem_factor(factor: float, used: float, budget: float, settled: bool = True) -> float:
    """Next SSE multiplier of the memory cap (see the module docstring)."""
    if not budget or budget <= 0 or used is None:
        return 1.0
    if used > budget:
        return min(MAX_FACTOR, factor * STEP)
    if settled and factor > 1.0 and used < RELAX_BELOW * budget:
        return max(1.0, factor / STEP)
    return factor
