"""OPTIONAL second layer (Windows only): cap the whole process with a Job Object.

Nothing else in the package imports this module except the CLI's `--hard-mem`
flag. The interpreter's own limits work without it. Uses ctypes only.
"""

import sys

from .errors import ScrtyError
from .limits import MB

# The job cap must cover the Python runtime itself, not just script data.
HEADROOM = 256 * MB

_job_handle = None  # keep the handle alive for the lifetime of the process


def available():
    return sys.platform == "win32"


def apply_memory_limit(limit_bytes):
    """Put the current process into a Job Object whose total memory cannot exceed limit_bytes."""
    global _job_handle
    if not available():
        raise ScrtyError("E_HOST", "Windows Job Objects are only available on Windows")

    import ctypes
    from ctypes import wintypes

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class BASIC(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class EXTENDED(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
    JobObjectExtendedLimitInformation = 9

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    k32.SetInformationJobObject.restype = wintypes.BOOL
    k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    k32.AssignProcessToJobObject.restype = wintypes.BOOL
    k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    k32.GetCurrentProcess.restype = wintypes.HANDLE

    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise ScrtyError("E_HOST", f"CreateJobObject failed (error {ctypes.get_last_error()})")
    info = EXTENDED()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_JOB_MEMORY
    info.JobMemoryLimit = int(limit_bytes)
    if not k32.SetInformationJobObject(job, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info)):
        raise ScrtyError("E_HOST", f"SetInformationJobObject failed (error {ctypes.get_last_error()})")
    if not k32.AssignProcessToJobObject(job, k32.GetCurrentProcess()):
        raise ScrtyError("E_HOST", f"AssignProcessToJobObject failed (error {ctypes.get_last_error()})")
    _job_handle = job
