"""Windows Job Object managed process launcher with explicit handle allowlisting."""

from __future__ import annotations

import ctypes
import subprocess
import time
from ctypes import wintypes
from pathlib import Path
from typing import Mapping

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JobObjectExtendedLimitInformation = 9

CREATE_SUSPENDED = 0x00000004
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_NO_WINDOW = 0x08000000
STARTF_USESTDHANDLES = 0x00000100
PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
CREATE_ALWAYS = 2
FILE_ATTRIBUTE_NORMAL = 0x00000080

INFINITE = 0xFFFFFFFF
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
STILL_ACTIVE = 259
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", wintypes.LPVOID),
        ("bInheritHandle", wintypes.BOOL),
    ]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [
        ("StartupInfo", STARTUPINFOW),
        ("lpAttributeList", wintypes.LPVOID),
    ]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.POINTER(SECURITY_ATTRIBUTES),
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HANDLE,
]
kernel32.CreateFileW.restype = wintypes.HANDLE

kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
kernel32.CreateJobObjectW.restype = wintypes.HANDLE

kernel32.SetInformationJobObject.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    wintypes.LPVOID,
    wintypes.DWORD,
]
kernel32.SetInformationJobObject.restype = wintypes.BOOL

kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
kernel32.AssignProcessToJobObject.restype = wintypes.BOOL

kernel32.InitializeProcThreadAttributeList.argtypes = [
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.POINTER(ctypes.c_size_t),
]
kernel32.InitializeProcThreadAttributeList.restype = wintypes.BOOL

kernel32.UpdateProcThreadAttribute.argtypes = [
    wintypes.LPVOID,
    wintypes.DWORD,
    ctypes.c_size_t,
    wintypes.LPVOID,
    ctypes.c_size_t,
    wintypes.LPVOID,
    wintypes.LPVOID,
]
kernel32.UpdateProcThreadAttribute.restype = wintypes.BOOL

kernel32.DeleteProcThreadAttributeList.argtypes = [wintypes.LPVOID]
kernel32.DeleteProcThreadAttributeList.restype = None

kernel32.CreateProcessW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.LPWSTR,
    wintypes.LPVOID,
    wintypes.LPVOID,
    wintypes.BOOL,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.LPCWSTR,
    wintypes.LPVOID,
    ctypes.POINTER(PROCESS_INFORMATION),
]
kernel32.CreateProcessW.restype = wintypes.BOOL

kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
kernel32.ResumeThread.restype = wintypes.DWORD

kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD

kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
kernel32.GetExitCodeProcess.restype = wintypes.BOOL

kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL


def _build_env_block(env: Mapping[str, str] | None) -> ctypes.Array[ctypes.c_wchar] | None:
    if env is None:
        return None
    pairs = [f"{k}={v}" for k, v in env.items()]
    block = "\0".join(pairs) + "\0\0"
    return ctypes.create_unicode_buffer(block)


def _open_inheritable_file(path: Path, *, write: bool) -> int:
    sa = SECURITY_ATTRIBUTES()
    sa.nLength = ctypes.sizeof(sa)
    sa.lpSecurityDescriptor = None
    sa.bInheritHandle = True

    access = GENERIC_WRITE if write else GENERIC_READ
    share = FILE_SHARE_READ | FILE_SHARE_WRITE
    disp = CREATE_ALWAYS if write else OPEN_EXISTING
    handle = kernel32.CreateFileW(
        str(path),
        access,
        share,
        ctypes.byref(sa),
        disp,
        FILE_ATTRIBUTE_NORMAL,
        None,
    )
    if handle == INVALID_HANDLE_VALUE or not handle:
        err = ctypes.get_last_error()
        raise OSError(err, f"CreateFileW failed for {path} (err={err})")
    return int(handle)


class ManagedProcess:
    """Runs a process inside an uninherited Win32 Job Object with KILL_ON_JOB_CLOSE.

    Only the 3 redirected file handles (stdin, stdout, stderr) are allowed to be
    inherited via PROC_THREAD_ATTRIBUTE_HANDLE_LIST so the parent's MCP stdio
    pipes and Job Object handle are never leaked to child processes.
    """

    def __init__(
        self,
        argv: list[str],
        cwd: Path,
        stdin_file: Path,
        stdout_file: Path,
        stderr_file: Path,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.argv = argv
        self.cwd = cwd
        self.stdin_file = stdin_file
        self.stdout_file = stdout_file
        self.stderr_file = stderr_file
        self.env = dict(env) if env is not None else None

        self.pid: int | None = None
        self._job_handle: int | None = None
        self._proc_handle: int | None = None
        self._returncode: int | None = None
        self._terminated = False

    def start(self) -> int:
        if self._proc_handle is not None:
            raise RuntimeError("Process already started.")

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            err = ctypes.get_last_error()
            raise OSError(err, f"CreateJobObjectW failed (err={err})")

        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(
            job, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info)
        ):
            err = ctypes.get_last_error()
            kernel32.CloseHandle(job)
            raise OSError(err, f"SetInformationJobObject failed (err={err})")

        h_in = h_out = h_err = None
        attr_buf = None
        attr_initialized = False
        try:
            h_in = _open_inheritable_file(self.stdin_file, write=False)
            h_out = _open_inheritable_file(self.stdout_file, write=True)
            h_err = _open_inheritable_file(self.stderr_file, write=True)

            handles_arr = (wintypes.HANDLE * 3)(h_in, h_out, h_err)
            size = ctypes.c_size_t(0)
            kernel32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
            attr_buf = (ctypes.c_byte * size.value)()
            if not kernel32.InitializeProcThreadAttributeList(
                ctypes.cast(attr_buf, wintypes.LPVOID), 1, 0, ctypes.byref(size)
            ):
                err = ctypes.get_last_error()
                raise OSError(err, f"InitializeProcThreadAttributeList failed (err={err})")
            attr_initialized = True

            if not kernel32.UpdateProcThreadAttribute(
                ctypes.cast(attr_buf, wintypes.LPVOID),
                0,
                PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                ctypes.cast(handles_arr, wintypes.LPVOID),
                ctypes.sizeof(handles_arr),
                None,
                None,
            ):
                err = ctypes.get_last_error()
                raise OSError(err, f"UpdateProcThreadAttribute failed (err={err})")

            siex = STARTUPINFOEXW()
            siex.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
            siex.StartupInfo.dwFlags = STARTF_USESTDHANDLES
            siex.StartupInfo.hStdInput = h_in
            siex.StartupInfo.hStdOutput = h_out
            siex.StartupInfo.hStdError = h_err
            siex.lpAttributeList = ctypes.cast(attr_buf, wintypes.LPVOID)

            pi = PROCESS_INFORMATION()
            cmdline = subprocess.list2cmdline(self.argv)
            env_block = _build_env_block(self.env)
            flags = CREATE_SUSPENDED | EXTENDED_STARTUPINFO_PRESENT | CREATE_NO_WINDOW
            if env_block is not None:
                flags |= 0x00000400  # CREATE_UNICODE_ENVIRONMENT

            ok = kernel32.CreateProcessW(
                None,
                ctypes.create_unicode_buffer(cmdline),
                None,
                None,
                True,  # bInheritHandles=True, filtered strictly by PROC_THREAD_ATTRIBUTE_HANDLE_LIST
                flags,
                env_block,
                str(self.cwd),
                ctypes.byref(siex),
                ctypes.byref(pi),
            )
            if not ok:
                err = ctypes.get_last_error()
                raise OSError(err, f"CreateProcessW failed for {self.argv[0]!r} (err={err})")

            if not kernel32.AssignProcessToJobObject(job, pi.hProcess):
                err = ctypes.get_last_error()
                kernel32.CloseHandle(pi.hThread)
                kernel32.CloseHandle(pi.hProcess)
                raise OSError(err, f"AssignProcessToJobObject failed (err={err})")

            res = kernel32.ResumeThread(pi.hThread)
            kernel32.CloseHandle(pi.hThread)
            if res == 0xFFFFFFFF:
                err = ctypes.get_last_error()
                kernel32.CloseHandle(pi.hProcess)
                raise OSError(err, f"ResumeThread failed (err={err})")

            self._job_handle = int(job)
            self._proc_handle = int(pi.hProcess)
            self.pid = int(pi.dwProcessId)
            return self.pid
        except Exception:
            kernel32.CloseHandle(job)
            raise
        finally:
            if attr_initialized and attr_buf is not None:
                kernel32.DeleteProcThreadAttributeList(ctypes.cast(attr_buf, wintypes.LPVOID))
            for h in (h_in, h_out, h_err):
                if h is not None:
                    kernel32.CloseHandle(h)

    def poll(self) -> int | None:
        if self._returncode is not None:
            return self._returncode
        if self._proc_handle is None:
            return None
        code = wintypes.DWORD()
        if kernel32.GetExitCodeProcess(self._proc_handle, ctypes.byref(code)):
            if code.value != STILL_ACTIVE:
                self._returncode = int(code.value)
                self._cleanup_handles()
                return self._returncode
        return None

    def wait(self, timeout_seconds: float | None = None) -> int | None:
        if self._returncode is not None:
            return self._returncode
        if self._proc_handle is None:
            raise RuntimeError("Process has not been started.")
        ms = INFINITE if timeout_seconds is None else max(0, int(timeout_seconds * 1000))
        res = kernel32.WaitForSingleObject(self._proc_handle, ms)
        if res == WAIT_OBJECT_0:
            return self.poll()
        if res == WAIT_TIMEOUT:
            return None
        err = ctypes.get_last_error()
        raise OSError(err, f"WaitForSingleObject failed (err={err})")

    def terminate_tree(self, settle_seconds: float = 2.0) -> bool:
        """Close the Job Object handle to kill the entire process tree and verify exit."""
        self._terminated = True
        if self._job_handle is not None:
            kernel32.CloseHandle(self._job_handle)
            self._job_handle = None

        deadline = time.monotonic() + settle_seconds
        exited = False
        while time.monotonic() < deadline:
            if self._proc_handle is None:
                exited = True
                break
            res = kernel32.WaitForSingleObject(self._proc_handle, 100)
            if res == WAIT_OBJECT_0:
                self.poll()
                exited = True
                break
        if exited:
            self._cleanup_handles()
        return exited

    def _cleanup_handles(self) -> None:
        if self._proc_handle is not None:
            kernel32.CloseHandle(self._proc_handle)
            self._proc_handle = None
        if self._job_handle is not None:
            kernel32.CloseHandle(self._job_handle)
            self._job_handle = None
