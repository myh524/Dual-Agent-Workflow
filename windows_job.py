"""Own a Windows process tree without touching processes outside this job."""

import ctypes
import subprocess
from ctypes import wintypes


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
HANDLE = wintypes.HANDLE
DWORD = wintypes.DWORD
SIZE_T = ctypes.c_size_t


class BASIC_LIMITS(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", DWORD), ("MinimumWorkingSetSize", SIZE_T),
                ("MaximumWorkingSetSize", SIZE_T),
                ("ActiveProcessLimit", DWORD), ("Affinity", SIZE_T),
                ("PriorityClass", DWORD), ("SchedulingClass", DWORD)]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in
                ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                 "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class EXTENDED_LIMITS(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", BASIC_LIMITS),
                ("IoInfo", IO_COUNTERS), ("ProcessMemoryLimit", SIZE_T),
                ("JobMemoryLimit", SIZE_T), ("PeakProcessMemoryUsed", SIZE_T),
                ("PeakJobMemoryUsed", SIZE_T)]


class THREADENTRY32(ctypes.Structure):
    _fields_ = [("dwSize", DWORD), ("cntUsage", DWORD),
                ("th32ThreadID", DWORD), ("th32OwnerProcessID", DWORD),
                ("tpBasePri", ctypes.c_long), ("tpDeltaPri", ctypes.c_long),
                ("dwFlags", DWORD)]


kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
kernel32.CreateJobObjectW.restype = HANDLE
kernel32.SetInformationJobObject.argtypes = [HANDLE, ctypes.c_int, ctypes.c_void_p, DWORD]
kernel32.SetInformationJobObject.restype = wintypes.BOOL
kernel32.AssignProcessToJobObject.argtypes = [HANDLE, HANDLE]
kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.GetCurrentProcess.restype = HANDLE
kernel32.CreateToolhelp32Snapshot.argtypes = [DWORD, DWORD]
kernel32.CreateToolhelp32Snapshot.restype = HANDLE
kernel32.Thread32First.argtypes = [HANDLE, ctypes.POINTER(THREADENTRY32)]
kernel32.Thread32First.restype = wintypes.BOOL
kernel32.Thread32Next.argtypes = [HANDLE, ctypes.POINTER(THREADENTRY32)]
kernel32.Thread32Next.restype = wintypes.BOOL
kernel32.OpenThread.argtypes = [DWORD, wintypes.BOOL, DWORD]
kernel32.OpenThread.restype = HANDLE
kernel32.ResumeThread.argtypes = [HANDLE]
kernel32.ResumeThread.restype = DWORD


def _check(ok):
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


class WindowsJob:
    """Closing kills assigned processes; keep a self-assigned job open until exit."""

    def __init__(self):
        self.handle = kernel32.CreateJobObjectW(None, None)
        _check(self.handle)
        info = EXTENDED_LIMITS()
        info.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
        try:
            _check(kernel32.SetInformationJobObject(
                self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)))
        except BaseException:
            self.close()
            raise

    def assign(self, process_handle):
        _check(kernel32.AssignProcessToJobObject(self.handle, HANDLE(process_handle)))

    def assign_current(self):
        self.assign(kernel32.GetCurrentProcess())

    def close(self):
        if self.handle:
            kernel32.CloseHandle(self.handle)
            self.handle = None


def _resume_primary_thread(pid):
    snapshot = kernel32.CreateToolhelp32Snapshot(4, 0)  # TH32CS_SNAPTHREAD
    if not snapshot or ctypes.c_void_p(snapshot).value == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = THREADENTRY32()
        entry.dwSize = ctypes.sizeof(entry)
        _check(kernel32.Thread32First(snapshot, ctypes.byref(entry)))
        while True:
            if entry.th32OwnerProcessID == pid:
                thread = kernel32.OpenThread(0x0002, False, entry.th32ThreadID)
                _check(thread)
                try:
                    if kernel32.ResumeThread(thread) == 0xFFFFFFFF:
                        raise ctypes.WinError(ctypes.get_last_error())
                    return
                finally:
                    kernel32.CloseHandle(thread)
            if not kernel32.Thread32Next(snapshot, ctypes.byref(entry)):
                break
        raise RuntimeError(f"No thread found for suspended process {pid}")
    finally:
        kernel32.CloseHandle(snapshot)


def popen_in_job(job, command, **kwargs):
    """Create suspended so no child code executes before assignment."""
    if "creationflags" in kwargs:
        raise ValueError("creationflags are controlled by popen_in_job")
    process = subprocess.Popen(command, creationflags=0x00000004, **kwargs)
    try:
        job.assign(process._handle)
        _resume_primary_thread(process.pid)
        return process
    except BaseException:
        process.kill()
        process.wait()
        raise
