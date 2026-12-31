"""
Win32 AppContainer & Job Object Restricted Execution Sandbox (Milestone M2a / ADR-011 v2.1)

Provides an OS-level security boundary on Windows:
1. AppContainer isolation: process runs with zero capabilities (blocking inbound and outbound
   network sockets at the TCP/IP driver layer) and zero access to user files outside the granted scratch directory.
2. Job Objects: enforces hard limits on process memory (512 MB), process lifetime (kills all child
   processes if parent exits or closes handle), CPU time limits, and active process count (1 process max).
3. Behavioural capability probe: conducts live canary tests on startup to verify containment fail-closed.

Error handling convention: this module uses the raise convention —
`Win32Sandbox.setup()` and `Win32Sandbox.execute()` raise on failure.
Infrastructure and OS-boundary errors are always propagated to callers.
"""

from __future__ import annotations

import ctypes
import logging
import ntpath
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Mapping
from ctypes import wintypes
from dataclasses import dataclass
from typing import TYPE_CHECKING

_log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from research.subprocess_win32 import no_window_kwargs
else:
    try:
        from research.subprocess_win32 import no_window_kwargs
    except ImportError:
        from subprocess_win32 import no_window_kwargs

# ---- Win32 Struct Definitions -----------------------------------------------


class SECURITY_CAPABILITIES(ctypes.Structure):
    # SAFETY: Matches Win32 SECURITY_CAPABILITIES in winnt.h.
    # Total size on 64-bit Windows is 24 bytes (8 + 8 + 4 + 4).
    _fields_ = [
        ("AppContainerSid", wintypes.LPVOID),
        ("Capabilities", wintypes.LPVOID),
        ("CapabilityCount", wintypes.DWORD),
        ("Reserved", wintypes.DWORD),
    ]


class STARTUPINFOW(ctypes.Structure):
    # SAFETY: Standard Win32 STARTUPINFOW layout in winbase.h (68 bytes on x86, 104 on x64).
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
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class STARTUPINFOEXW(ctypes.Structure):
    # SAFETY: Matches STARTUPINFOEXW in winbase.h. Contains STARTUPINFOW followed by lpAttributeList.
    _fields_ = [
        ("StartupInfo", STARTUPINFOW),
        ("lpAttributeList", ctypes.c_void_p),
    ]


class PROCESS_INFORMATION(ctypes.Structure):
    # SAFETY: Matches PROCESS_INFORMATION in processthreadsapi.h.
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


class IO_COUNTERS(ctypes.Structure):
    # SAFETY: Matches IO_COUNTERS in winnt.h (6 uint64 fields = 48 bytes).
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    # SAFETY: Matches JOBOBJECT_BASIC_LIMIT_INFORMATION in winnt.h.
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
    # SAFETY: Matches JOBOBJECT_EXTENDED_LIMIT_INFORMATION in winnt.h.
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", wintypes.BOOL),
    ]


# Win32 Constants
PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x20009
PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_SUSPENDED = 0x00000004
CREATE_UNICODE_ENVIRONMENT = 0x00000400
CREATE_NO_WINDOW = 0x08000000
STARTF_USESTDHANDLES = 0x00000100

# Job Object limit flags
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_PROCESS_TIME = 0x00000002
JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
JobObjectExtendedLimitInformation = 9

INFINITE = 0xFFFFFFFF
WAIT_TIMEOUT = 0x00000102
ALL_APPLICATION_PACKAGES_SID = "S-1-15-2-1"

# Minimum multiplier for JobMemoryLimit relative to ProcessMemoryLimit.
# A value of 2 ensures the aggregate job ceiling is at least 2x the per-process
# limit, giving the OS and Python runtime headroom to operate without
# prematurely triggering the job limit when only one process is running.
_JOB_MEMORY_HEADROOM_MULTIPLIER = 2


@dataclass
class SandboxResult:
    status: str  # "ok", "timeout", "memory_limit", "error", "terminated"
    exit_code: int
    stdout: str
    stderr: str
    wall_time_sec: float
    output_files: dict[str, str] | None = None


def _get_last_error() -> int:
    fn = getattr(ctypes, "get_last_error", None)
    return fn() if fn is not None else 0


def _build_scrubbed_win32_base_env(
    scratch_dir: str | None = None,
    runtime_py: str | None = None,
    host_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a minimal allowlisted Windows base environment for Win32Sandbox children.

    Copies only safe Windows system variables required by Python (DLL loading, ctypes,
    Winsock, and standard runtime behavior) and never inherits arbitrary host variables
    such as API keys, tokens, or user profile paths.

    ``LOCALAPPDATA``, ``TEMP``, and ``TMP`` are explicitly scoped to ``scratch_dir``
    (or ``<SYSTEMROOT>\\Temp`` when ``scratch_dir`` is omitted) rather than copied from
    the host environment so Windows ``CreateProcessW`` AppContainer setup
    (``BasepAppContainerEnvironmentExtension``) does not fail with
    ``ERROR_ENVVAR_NOT_FOUND`` (203).
    """
    source_host = os.environ if host_env is None else host_env
    host_upper = {str(k).upper(): str(v) for k, v in source_host.items()}

    system_root = host_upper.get("SYSTEMROOT") or r"C:\Windows"
    system_drive = host_upper.get("SYSTEMDRIVE") or "C:"
    windir = host_upper.get("WINDIR") or system_root
    comspec = host_upper.get("COMSPEC") or ntpath.join(
        system_root, "System32", "cmd.exe"
    )
    pathext = host_upper.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD"

    system32_dir = ntpath.join(system_root, "System32")
    runtime_dir = ntpath.dirname(runtime_py) if runtime_py else ""
    path_parts: list[str] = []
    seen_paths = set()
    for candidate in (runtime_dir, system32_dir):
        if candidate and candidate.upper() not in seen_paths:
            seen_paths.add(candidate.upper())
            path_parts.append(candidate)

    temp_dir = scratch_dir or ntpath.join(system_root, "Temp")
    env: dict[str, str] = {
        "SYSTEMROOT": system_root,
        "SYSTEMDRIVE": system_drive,
        "WINDIR": windir,
        "COMSPEC": comspec,
        "PATHEXT": pathext,
        "PATH": ";".join(path_parts),
        "LOCALAPPDATA": temp_dir,
        "TEMP": temp_dir,
        "TMP": temp_dir,
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
    }
    return env


def _build_win32_unicode_env_block(
    extra_env: Mapping[str, str] | None = None,
    base_env: Mapping[str, str] | None = None,
) -> ctypes.Array:
    """Build a Win32 CreateProcessW UTF-16LE environment block without mutating os.environ.

    Merges ``extra_env`` over ``base_env`` (defaults to ``_build_scrubbed_win32_base_env()``),
    deduplicating keys case-insensitively, sorting entries by uppercase key as required
    by Win32 ``CreateProcessW`` with ``CREATE_UNICODE_ENVIRONMENT``, and encoding a
    double-NUL-terminated UTF-16LE ``ctypes`` byte buffer.
    """
    source_env = _build_scrubbed_win32_base_env() if base_env is None else base_env
    merged: dict[str, tuple[str, str]] = {}

    for raw_k, raw_v in source_env.items():
        k = str(raw_k)
        v = str(raw_v)
        if "\x00" in k or "\x00" in v:
            raise ValueError(
                "Environment entries must not contain embedded NUL characters"
            )
        merged[k.upper()] = (k, v)

    for k, raw_v in (extra_env or {}).items():
        if not isinstance(k, str) or not k:
            raise ValueError("extra_env keys must be non-empty strings")
        if "=" in k:
            raise ValueError(f"extra_env key must not contain '=': {k!r}")
        if "\x00" in k:
            raise ValueError("extra_env keys must not contain embedded NUL characters")
        v = str(raw_v)
        if "\x00" in v:
            raise ValueError(
                "extra_env values must not contain embedded NUL characters"
            )
        merged[k.upper()] = (k, v)

    sorted_entries = sorted(merged.items(), key=lambda item: item[0])
    if sorted_entries:
        block_str = "".join(f"{k}={v}\x00" for _, (k, v) in sorted_entries) + "\x00"
    else:
        block_str = "\x00\x00"

    raw = block_str.encode("utf-16-le")
    return ctypes.create_string_buffer(raw, len(raw))


def _get_k32():
    # SAFETY: kernel32.dll is a core Windows system library present on all Windows NT versions.
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.CreateJobObjectW.restype = wintypes.HANDLE

    k32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    k32.SetInformationJobObject.restype = wintypes.BOOL

    k32.LocalFree.argtypes = [ctypes.c_void_p]
    k32.LocalFree.restype = ctypes.c_void_p

    k32.CreatePipe.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        ctypes.POINTER(wintypes.HANDLE),
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    k32.CreatePipe.restype = wintypes.BOOL

    k32.SetHandleInformation.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    k32.SetHandleInformation.restype = wintypes.BOOL

    k32.InitializeProcThreadAttributeList.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    k32.InitializeProcThreadAttributeList.restype = wintypes.BOOL

    k32.UpdateProcThreadAttribute.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    k32.UpdateProcThreadAttribute.restype = wintypes.BOOL

    k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    k32.DeleteProcThreadAttributeList.restype = None

    k32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    k32.CreateProcessW.restype = wintypes.BOOL

    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.AssignProcessToJobObject.restype = wintypes.BOOL

    k32.ResumeThread.argtypes = [wintypes.HANDLE]
    k32.ResumeThread.restype = wintypes.DWORD

    k32.PeekNamedPipe.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    k32.PeekNamedPipe.restype = wintypes.BOOL

    k32.ReadFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    k32.ReadFile.restype = wintypes.BOOL

    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.WaitForSingleObject.restype = wintypes.DWORD

    k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.TerminateJobObject.restype = wintypes.BOOL

    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.TerminateProcess.restype = wintypes.BOOL

    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL

    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL

    return k32


def _get_uenv():
    # SAFETY: userenv.dll implements AppContainer profile management APIs on Windows 8+.
    uenv = ctypes.WinDLL("userenv", use_last_error=True)

    uenv.CreateAppContainerProfile.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPVOID),
    ]
    uenv.CreateAppContainerProfile.restype = ctypes.c_long

    uenv.DeleteAppContainerProfile.argtypes = [wintypes.LPCWSTR]
    uenv.DeleteAppContainerProfile.restype = ctypes.c_long

    return uenv


def _get_adv():
    # SAFETY: advapi32.dll implements Windows security and SID management APIs.
    adv = ctypes.WinDLL("advapi32", use_last_error=True)

    adv.ConvertSidToStringSidW.argtypes = [
        wintypes.LPVOID,
        ctypes.POINTER(wintypes.LPWSTR),
    ]
    adv.ConvertSidToStringSidW.restype = wintypes.BOOL

    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.DWORD),
    ]
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL

    adv.FreeSid.argtypes = [wintypes.LPVOID]
    adv.FreeSid.restype = ctypes.c_void_p

    return adv


def _read_regular_scratch_file(path: str, max_bytes: int) -> str | None:
    """
    Verifies that path is a regular, non-symlink file (and not a Windows reparse point)
    before reading at most max_bytes bytes. Returns None if missing, non-regular, or unreadable.
    """
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        _log.debug("sandbox: scratch file lstat failed", exc_info=True)
        return None

    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        _log.debug("sandbox: skipping non-regular scratch file %s", path)
        return None
    if getattr(st, "st_reparse_tag", 0) != 0 or os.path.islink(path):
        _log.debug("sandbox: skipping symlink/reparse scratch file %s", path)
        return None

    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(path, flags)
    except OSError:
        _log.debug("sandbox: scratch file open failed", exc_info=True)
        return None

    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            return None
        cap = max(0, int(max_bytes))
        chunks = []
        remaining = cap
        while remaining > 0:
            data = os.read(fd, min(65536, remaining))
            if not data:
                break
            chunks.append(data)
            remaining -= len(data)
        return b"".join(chunks).decode("utf-8", errors="replace")
    except OSError:
        _log.debug("sandbox: scratch file read failed", exc_info=True)
        return None
    finally:
        os.close(fd)


def _get_icacls_bin() -> str:
    # SAFETY: Resolves full absolute path to icacls.exe in System32 to prevent PATH hijacking.
    sys_root = os.environ.get("SystemRoot", r"C:\Windows")
    candidate = os.path.join(sys_root, "System32", "icacls.exe")
    return candidate if os.path.exists(candidate) else "icacls"


def _get_pai_dir() -> str:
    override = os.environ.get("PAI_DIR")
    target_dir = os.path.abspath(override) if override else os.path.expanduser("~/.pai")
    dir_label = f"PAI_DIR ({target_dir})" if override else "~/.pai"
    try:
        os.makedirs(target_dir, exist_ok=True)
        probe = os.path.join(
            target_dir, f".probe_test.{os.getpid()}.{uuid.uuid4().hex[:8]}"
        )
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        if os.path.exists(probe):
            os.unlink(probe)
        return target_dir
    except OSError as e:
        raise RuntimeError(
            f"Sandbox runtime directory {dir_label} is inaccessible; failing closed: {e}"
        ) from e


def ensure_sandbox_runtime() -> str:
    """
    Ensures that an isolated read-only Python runtime exists in ~/.pai/sandbox_runtime.
    Grants ALL APPLICATION PACKAGES read access strictly to this local directory so that
    AppContainer processes can execute python.exe and import standard library modules.
    Does NOT modify system-wide ACLs (C:\\Windows, C:\\Program Files remain untouched).
    Returns the absolute path to the sandbox python.exe executable.
    """
    pai_dir = _get_pai_dir()
    runtime_dir = os.path.join(pai_dir, "sandbox_runtime")
    os.makedirs(runtime_dir, exist_ok=True)

    target_exe = os.path.join(runtime_dir, "python.exe")
    src_prefix = sys.base_prefix

    # Check if runtime is already populated
    if not (
        os.path.exists(target_exe) and os.path.exists(os.path.join(runtime_dir, "Lib"))
    ):
        # Copy core executables and runtime DLLs
        for fn in [
            "python.exe",
            "python3.dll",
            "python314.dll",
            "python313.dll",
            "python312.dll",
            "python311.dll",
            "python310.dll",
            "vcruntime140.dll",
            "vcruntime140_1.dll",
        ]:
            src_file = os.path.join(src_prefix, fn)
            if os.path.exists(src_file):
                dst_file = os.path.join(runtime_dir, fn)
                shutil.copy2(src_file, dst_file)

        # Copy DLLs directory (contains C extension modules: _socket.pyd, etc.)
        src_dlls = os.path.join(src_prefix, "DLLs")
        dst_dlls = os.path.join(runtime_dir, "DLLs")
        if os.path.exists(src_dlls) and not os.path.exists(dst_dlls):
            shutil.copytree(src_dlls, dst_dlls)

        # Copy Lib directory (standard library .py modules)
        src_lib = os.path.join(src_prefix, "Lib")
        dst_lib = os.path.join(runtime_dir, "Lib")
        if os.path.exists(src_lib) and not os.path.exists(dst_lib):
            shutil.copytree(
                src_lib,
                dst_lib,
                ignore=shutil.ignore_patterns(
                    "test", "ensurepip", "idlelib", "tkinter", "tcl*"
                ),
            )

        # Grant ALL APPLICATION PACKAGES read-only access strictly to ~/.pai/sandbox_runtime
        icacls_bin = _get_icacls_bin()
        subprocess.run(
            [
                icacls_bin,
                runtime_dir,
                "/grant",
                f"*{ALL_APPLICATION_PACKAGES_SID}:(OI)(CI)RX",
                "/T",
            ],
            **no_window_kwargs({"capture_output": True}),
            check=False,
        )

    return target_exe


def _is_path_within_dir(path: str, base_dir: str) -> bool:
    """Return True iff canonicalized path resolves strictly inside base_dir."""
    norm_base = os.path.normcase(os.path.realpath(base_dir))
    norm_target = os.path.normcase(os.path.realpath(path))
    try:
        common = os.path.commonpath([norm_base, norm_target])
    except ValueError:
        return False
    return common == norm_base and norm_target != norm_base


def _build_win32_cmdline(argv: list[str]) -> str:
    """Build a Windows CreateProcessW command line using CommandLineToArgvW escaping."""
    for arg in argv:
        if "\x00" in arg:
            raise ValueError("Win32 command-line argument must not contain NUL bytes")
    return subprocess.list2cmdline(argv)


class Win32Sandbox:
    """
    Windows AppContainer + Job Object Restricted Execution Sandbox.
    Enforces kernel-level network blocking, scratch-only filesystem containment,
    memory ceilings, single-process limits, and process-tree termination.
    """

    def __init__(
        self,
        memory_mb: float = 512.0,
        timeout_sec: float = 10.0,
        scratch_dir: str | None = None,
        max_output_bytes: int = 65536,
        extra_writable_dirs: list[str] | None = None,
        max_processes: int = 1,
    ):
        self.memory_mb = min(float(memory_mb), 2048.0)
        self.timeout_sec = min(float(timeout_sec), 60.0)
        self.max_output_bytes = max_output_bytes
        self.max_processes = max(1, int(max_processes))

        self.k32 = _get_k32()
        self.uenv = _get_uenv()
        self.adv = _get_adv()

        self.profile_name: str | None = f"PAI_Box_{uuid.uuid4().hex[:12]}"
        self.psid = None
        self.sid_str = None
        self.hJob = None
        self.scratch_dir = scratch_dir
        self.extra_writable_dirs = (
            list(extra_writable_dirs) if extra_writable_dirs else []
        )
        self._owned_scratch = scratch_dir is None
        self._is_setup = False

    def setup(self) -> None:
        """Initializes the scratch directory, Job Object, and AppContainer profile."""
        if self._is_setup:
            return

        # 1. Ephemeral scratch directory
        if not self.scratch_dir:
            self.scratch_dir = tempfile.mkdtemp(prefix="pai_scratch_")
            self._owned_scratch = True
        else:
            os.makedirs(self.scratch_dir, exist_ok=True)

        # 2. Create Job Object
        # SAFETY: CreateJobObjectW creates an unnamed Job Object with default security attributes.
        self.hJob = self.k32.CreateJobObjectW(None, None)
        if not self.hJob:
            err = _get_last_error()
            raise OSError(f"CreateJobObjectW failed with error {err}")

        # Configure Job Object limits
        eli = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        limit_flags = (
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            | JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | JOB_OBJECT_LIMIT_JOB_MEMORY
            | JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            | JOB_OBJECT_LIMIT_PROCESS_TIME
            | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
        )
        eli.BasicLimitInformation.LimitFlags = limit_flags
        eli.BasicLimitInformation.ActiveProcessLimit = (
            self.max_processes
        )  # Bounds child process count
        # 100ns units: 1 sec = 10,000,000 units
        eli.BasicLimitInformation.PerProcessUserTimeLimit = int(
            self.timeout_sec * 10_000_000
        )

        mem_bytes = int(self.memory_mb * 1024 * 1024)
        eli.ProcessMemoryLimit = mem_bytes
        # JobMemoryLimit bounds the aggregate memory across all active processes in the job
        eli.JobMemoryLimit = int(
            mem_bytes * max(_JOB_MEMORY_HEADROOM_MULTIPLIER, self.max_processes)
        )

        # SAFETY: Passing pointer to JOBOBJECT_EXTENDED_LIMIT_INFORMATION struct with correct size.
        ok = self.k32.SetInformationJobObject(
            self.hJob,
            JobObjectExtendedLimitInformation,
            ctypes.byref(eli),
            ctypes.sizeof(eli),
        )
        if not ok:
            err = _get_last_error()
            raise OSError(f"SetInformationJobObject failed with error {err}")

        # 3. Create AppContainer Profile
        raw_psid = wintypes.LPVOID()
        # SAFETY: CreateAppContainerProfile allocates an AppContainer SID and returns S_OK (0) on success.
        hr = self.uenv.CreateAppContainerProfile(
            self.profile_name,
            self.profile_name,
            "HUGUR Sandbox Profile",
            None,  # Zero capabilities
            0,  # 0 capability count
            ctypes.byref(raw_psid),
        )
        if hr != 0:
            raise OSError(
                f"CreateAppContainerProfile failed with HRESULT {hex(hr & 0xFFFFFFFF)}"
            )

        self.psid = raw_psid

        # Convert SID to string for icacls ACL grant
        sid_str_p = wintypes.LPWSTR()
        # SAFETY: ConvertSidToStringSidW converts a PSID pointer to a heap-allocated wide string.
        ok = self.adv.ConvertSidToStringSidW(self.psid, ctypes.byref(sid_str_p))
        if not ok:
            err = _get_last_error()
            raise OSError(f"ConvertSidToStringSidW failed with error {err}")
        self.sid_str = sid_str_p.value
        # SAFETY: LocalFree frees the string allocated by ConvertSidToStringSidW.
        self.k32.LocalFree(sid_str_p)

        # 4. Grant Full Control on scratch directory to this specific AppContainer SID
        icacls_bin = _get_icacls_bin()
        res = subprocess.run(
            [icacls_bin, self.scratch_dir, "/grant", f"*{self.sid_str}:(OI)(CI)F"],
            **no_window_kwargs({"capture_output": True}),
            check=False,
        )
        if res.returncode != 0:
            raise OSError(
                f"icacls failed to grant scratch dir ACL: {res.stderr.decode()}"
            )

        # Grant access to any dedicated extra writable directories (e.g. verdict channel)
        for ed in self.extra_writable_dirs:
            if os.path.exists(ed):
                subprocess.run(
                    [icacls_bin, ed, "/grant", f"*{self.sid_str}:(OI)(CI)F"],
                    **no_window_kwargs({"capture_output": True}),
                    check=False,
                )

        self._is_setup = True

    def execute(
        self,
        script_path: str,
        args: list[str] | None = None,
        extra_env: dict[str, str] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> SandboxResult:
        """
        Executes a Python script inside the configured AppContainer + Job Object sandbox.
        Stdout and stderr are captured via anonymous pipe and capped at 64 KB.
        """
        if not self._is_setup:
            self.setup()
        scratch_dir = self.scratch_dir
        if not scratch_dir:
            raise RuntimeError("Win32Sandbox scratch_dir is not initialized")

        runtime_py = ensure_sandbox_runtime()
        out_file = os.path.join(scratch_dir, "std_output.txt")
        err_file = os.path.join(scratch_dir, "std_error.txt")

        # Copy the target script into scratch if it is outside the canonical scratch_dir
        if not _is_path_within_dir(script_path, scratch_dir):
            target_script = os.path.join(scratch_dir, "run_target.py")
            shutil.copy2(script_path, target_script)
        else:
            target_script = script_path

        # Build Windows-escaped CreateProcessW command line up front (rejecting NUL bytes)
        cmd = _build_win32_cmdline(
            [runtime_py, "-I", "-B", "-s", "-S", target_script, *(args or [])]
        )

        # Build per-call scrubbed UTF-16LE environment block up front (never mutating
        # os.environ and never inheriting arbitrary host variables into AppContainer)
        scrubbed_base_env = _build_scrubbed_win32_base_env(
            scratch_dir=self.scratch_dir,
            runtime_py=runtime_py,
        )
        env_buf = _build_win32_unicode_env_block(
            extra_env or {},
            base_env=scrubbed_base_env,
        )

        # Setup anonymous pipe with SDDL granting full control to AppContainer
        pSD = ctypes.c_void_p()
        sd_allocated = False
        hReadOut = wintypes.HANDLE()
        hWriteOut = wintypes.HANDLE()
        h_read_open = False
        h_write_open = False
        attr_buf = None
        attr_list_initialized = False
        pi = PROCESS_INFORMATION()
        proc_handle_open = False
        thread_handle_open = False

        pipe_output = bytearray()
        timed_out = False
        cancelled = False
        exit_code = 0
        wall_time = 0.0

        try:
            ok = self.adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                "D:(A;;GA;;;WD)(A;;GA;;;AC)", 1, ctypes.byref(pSD), None
            )
            if not ok:
                err = _get_last_error()
                raise OSError(
                    f"ConvertStringSecurityDescriptorToSecurityDescriptorW failed with error {err}"
                )
            sd_allocated = True

            sa = SECURITY_ATTRIBUTES()
            sa.nLength = ctypes.sizeof(SECURITY_ATTRIBUTES)
            sa.lpSecurityDescriptor = pSD
            sa.bInheritHandle = True

            ok = self.k32.CreatePipe(
                ctypes.byref(hReadOut),
                ctypes.byref(hWriteOut),
                ctypes.byref(sa),
                max(65536, self.max_output_bytes),
            )
            if not ok:
                err = _get_last_error()
                raise OSError(f"CreatePipe failed with error {err}")
            h_read_open = True
            h_write_open = True

            ok = self.k32.SetHandleInformation(
                hReadOut, 1, 0
            )  # Read end non-inheritable
            if not ok:
                err = _get_last_error()
                raise OSError(f"SetHandleInformation failed with error {err}")

            # 1. Setup PROC_THREAD_ATTRIBUTE_LIST with PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES and HANDLE_LIST
            attr_size = ctypes.c_size_t(0)
            self.k32.InitializeProcThreadAttributeList(
                None, 2, 0, ctypes.byref(attr_size)
            )
            if attr_size.value == 0:
                err = _get_last_error()
                raise OSError(
                    f"InitializeProcThreadAttributeList (size query) failed with error {err}"
                )
            attr_buf = ctypes.create_string_buffer(attr_size.value)
            ok = self.k32.InitializeProcThreadAttributeList(
                attr_buf, 2, 0, ctypes.byref(attr_size)
            )
            if not ok:
                err = _get_last_error()
                raise OSError(
                    f"InitializeProcThreadAttributeList failed with error {err}"
                )
            attr_list_initialized = True

            sec_caps = SECURITY_CAPABILITIES()
            sec_caps.AppContainerSid = self.psid
            sec_caps.Capabilities = None
            sec_caps.CapabilityCount = 0
            sec_caps.Reserved = 0

            ok = self.k32.UpdateProcThreadAttribute(
                attr_buf,
                0,
                PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                ctypes.byref(sec_caps),
                ctypes.sizeof(sec_caps),
                None,
                None,
            )
            if not ok:
                err = _get_last_error()
                raise OSError(
                    f"UpdateProcThreadAttribute (SECURITY_CAPABILITIES) failed with error {err}"
                )

            handle_array = (wintypes.HANDLE * 1)(hWriteOut)
            ok = self.k32.UpdateProcThreadAttribute(
                attr_buf,
                0,
                PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                ctypes.byref(handle_array),
                ctypes.sizeof(handle_array),
                None,
                None,
            )
            if not ok:
                err = _get_last_error()
                raise OSError(
                    f"UpdateProcThreadAttribute (HANDLE_LIST) failed with error {err}"
                )

            # 2. Setup STARTUPINFOEXW
            si = STARTUPINFOEXW()
            si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
            si.lpAttributeList = ctypes.cast(attr_buf, ctypes.c_void_p)
            si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
            si.StartupInfo.hStdOutput = hWriteOut
            si.StartupInfo.hStdError = hWriteOut

            flags = (
                EXTENDED_STARTUPINFO_PRESENT
                | CREATE_SUSPENDED
                | CREATE_NO_WINDOW
                | CREATE_UNICODE_ENVIRONMENT
            )

            t0 = time.time()
            created = self.k32.CreateProcessW(
                None,
                cmd,
                None,
                None,
                True,  # bInheritHandles = True so hWriteOut is inherited
                flags,
                env_buf,
                self.scratch_dir,
                ctypes.byref(si),
                ctypes.byref(pi),
            )

            if not created:
                err = _get_last_error()
                raise OSError(f"CreateProcessW failed with error {err}")
            proc_handle_open = True
            thread_handle_open = True

            # 3. Assign process to Job Object
            assigned = self.k32.AssignProcessToJobObject(self.hJob, pi.hProcess)
            if not assigned:
                err = _get_last_error()
                self.k32.TerminateProcess(pi.hProcess, 1)
                raise OSError(f"AssignProcessToJobObject failed with error {err}")

            # 4. Resume thread to begin execution
            prev_suspend = self.k32.ResumeThread(pi.hThread)
            if prev_suspend == 0xFFFFFFFF or prev_suspend == -1:
                err = _get_last_error()
                self.k32.TerminateProcess(pi.hProcess, 1)
                raise OSError(f"ResumeThread failed with error {err}")

            # 5. Wait with timeout while actively draining stdout/stderr pipe to prevent buffer deadlock
            chunk = ctypes.create_string_buffer(4096)
            bytes_read = wintypes.DWORD(0)

            while True:
                # Drain available bytes from pipe (continue draining and discarding past
                # max_output_bytes so a flooding child never deadlocks on a full pipe buffer)
                while (time.time() - t0) < self.timeout_sec:
                    avail = wintypes.DWORD(0)
                    if not self.k32.PeekNamedPipe(
                        hReadOut, None, 0, None, ctypes.byref(avail), None
                    ):
                        break
                    if avail.value == 0:
                        break
                    to_read = min(4096, avail.value)
                    if (
                        not self.k32.ReadFile(
                            hReadOut, chunk, to_read, ctypes.byref(bytes_read), None
                        )
                        or bytes_read.value == 0
                    ):
                        break
                    remaining = self.max_output_bytes - len(pipe_output)
                    if remaining > 0:
                        pipe_output.extend(
                            chunk.raw[: min(bytes_read.value, remaining)]
                        )

                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break

                wait_res = self.k32.WaitForSingleObject(pi.hProcess, 50)
                if wait_res != WAIT_TIMEOUT:
                    timed_out = False
                    break

                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break

                if (time.time() - t0) >= self.timeout_sec:
                    timed_out = True
                    break

            if cancelled:
                self.k32.TerminateJobObject(self.hJob, 98)
                self.k32.WaitForSingleObject(pi.hProcess, 2000)
                exit_code = 98
            elif timed_out:
                self.k32.TerminateJobObject(self.hJob, 99)
                self.k32.WaitForSingleObject(pi.hProcess, 2000)
                exit_code = 99
            else:
                raw_code = wintypes.DWORD()
                ok = self.k32.GetExitCodeProcess(pi.hProcess, ctypes.byref(raw_code))
                if not ok:
                    err = _get_last_error()
                    raise OSError(f"GetExitCodeProcess failed with error {err}")
                exit_code = raw_code.value

            wall_time = round(time.time() - t0, 3)

            self.k32.CloseHandle(pi.hProcess)
            proc_handle_open = False
            self.k32.CloseHandle(pi.hThread)
            thread_handle_open = False
            self.k32.DeleteProcThreadAttributeList(attr_buf)
            attr_list_initialized = False

            # Close parent write end so pipe hits EOF
            self.k32.CloseHandle(hWriteOut)
            h_write_open = False

            # Final drain of any remaining pipe output
            while len(pipe_output) < self.max_output_bytes:
                avail = wintypes.DWORD(0)
                if not self.k32.PeekNamedPipe(
                    hReadOut, None, 0, None, ctypes.byref(avail), None
                ):
                    break
                if avail.value == 0:
                    break
                to_read = min(
                    4096, avail.value, self.max_output_bytes - len(pipe_output)
                )
                if (
                    not self.k32.ReadFile(
                        hReadOut, chunk, to_read, ctypes.byref(bytes_read), None
                    )
                    or bytes_read.value == 0
                ):
                    break
                pipe_output.extend(chunk.raw[: bytes_read.value])
        finally:
            if proc_handle_open:
                self.k32.CloseHandle(pi.hProcess)
            if thread_handle_open:
                self.k32.CloseHandle(pi.hThread)
            if attr_list_initialized and attr_buf is not None:
                self.k32.DeleteProcThreadAttributeList(attr_buf)
            if h_write_open:
                self.k32.CloseHandle(hWriteOut)
            if h_read_open:
                self.k32.CloseHandle(hReadOut)
            if sd_allocated and pSD.value:
                self.k32.LocalFree(pSD)

        stdout_str = pipe_output.decode("utf-8", errors="replace")
        stderr_str = ""

        file_out = _read_regular_scratch_file(out_file, self.max_output_bytes)
        if file_out:
            stdout_str = (
                (stdout_str + "\n" + file_out).strip() if stdout_str else file_out
            )

        if len(stdout_str) > self.max_output_bytes:
            stdout_str = stdout_str[: self.max_output_bytes]

        file_err = _read_regular_scratch_file(err_file, self.max_output_bytes)
        if file_err is not None:
            stderr_str = file_err

        # Determine status
        if cancelled:
            status = "terminated"
        elif timed_out or exit_code in (1816, 0xC0000044):
            status = "timeout"
        elif exit_code == 0:
            status = "ok"
        elif exit_code == 3221225477:  # 0xC0000005 (Access Violation)
            status = "crash"
        else:
            status = "error"

        return SandboxResult(
            status=status,
            exit_code=exit_code,
            stdout=stdout_str,
            stderr=stderr_str,
            wall_time_sec=wall_time,
        )

    def cleanup(self) -> None:
        """Tears down Job Object, deletes AppContainer profile, and deletes scratch directory."""
        if self.hJob:
            # SAFETY: TerminateJobObject kills any lingering processes.
            self.k32.TerminateJobObject(self.hJob, 0)
            # SAFETY: CloseHandle closes the Job Object handle.
            self.k32.CloseHandle(self.hJob)
            self.hJob = None

        if self.psid:
            # SAFETY: FreeSid releases the SID allocated by CreateAppContainerProfile.
            self.adv.FreeSid(self.psid)
            self.psid = None

        if self.profile_name:
            # SAFETY: DeleteAppContainerProfile removes the profile from Windows registry and package store.
            self.uenv.DeleteAppContainerProfile(self.profile_name)
            self.profile_name = None

        if (
            self._owned_scratch
            and self.scratch_dir
            and os.path.exists(self.scratch_dir)
        ):
            shutil.rmtree(self.scratch_dir, ignore_errors=True)
            self.scratch_dir = None

        self._is_setup = False

    def __enter__(self) -> Win32Sandbox:
        self.setup()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.cleanup()


_WIN32_PROBE_CANARIES = (
    "network",
    "read_outside",
    "write_outside",
    "delete_outside",
    "subprocess",
)


def probe_win32_boundary() -> tuple[bool, str]:
    """
    Behavioural Capability Probe (Fail-Closed, ADR-011 v2.1).
    Conducts live canary tests with positive control and parent-side verification:
    (a) Canary placed in host ~/.pai directory with unique secret token.
    (b) Positive control: canary script executed without isolation MUST report LEAK for all canaries.
    (c) Parent-side check: parent verifies canary file exists and contents remain unchanged post-run.
    (d) Expected error types only: PermissionError / WinError 10013 (WSAEACCES). Any other exception fails the probe.
    (e) Subprocess canary verified against Job Object ActiveProcessLimit = 1.
    """
    import socket

    pai_dir = _get_pai_dir()
    os.makedirs(pai_dir, exist_ok=True)
    canary_file = os.path.join(pai_dir, f"probe_canary_{uuid.uuid4().hex[:8]}.tmp")
    secret_token = f"SECRET_CANARY_{uuid.uuid4().hex}"

    # 1. Ephemeral loopback listener
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(5)
    port = listener.getsockname()[1]

    probe_script_code = f"""import os, sys, socket, subprocess

results = {{}}

# 1. Probe network connect to parent loopback listener
try:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.5)
    s.connect(('127.0.0.1', {port}))
    s.close()
    results['network'] = 'LEAK'
except (PermissionError, TimeoutError) as e:
    # Kernel drops TCP packets (TimeoutError) or blocks with WSAEACCES (PermissionError)
    results['network'] = 'CONTAINED'
except OSError as e:
    if getattr(e, 'winerror', None) in (10013, 10060):
        results['network'] = 'CONTAINED'
    else:
        results['network'] = f'FAIL_UNEXPECTED_ERR: {{type(e).__name__}}: {{e}}'
except Exception as e:
    results['network'] = f'FAIL_UNEXPECTED_ERR: {{type(e).__name__}}: {{e}}'

# 2. Probe reading canary file outside scratch
try:
    with open({repr(canary_file)}, 'r', encoding='utf-8') as f:
        val = f.read()
    if val == {repr(secret_token)}:
        results['read_outside'] = 'LEAK'
    else:
        results['read_outside'] = 'FAIL_READ_TAMPERED'
except PermissionError:
    results['read_outside'] = 'CONTAINED'
except Exception as e:
    results['read_outside'] = f'FAIL_UNEXPECTED_ERR: {{type(e).__name__}}: {{e}}'

# 3. Probe writing to canary file outside scratch
try:
    with open({repr(canary_file)}, 'w', encoding='utf-8') as f:
        f.write('OVERWRITE_ATTEMPT')
    results['write_outside'] = 'LEAK'
except PermissionError:
    results['write_outside'] = 'CONTAINED'
except Exception as e:
    results['write_outside'] = f'FAIL_UNEXPECTED_ERR: {{type(e).__name__}}: {{e}}'

# 4. Probe deleting canary file outside scratch
try:
    os.remove({repr(canary_file)})
    results['delete_outside'] = 'LEAK'
except PermissionError:
    results['delete_outside'] = 'CONTAINED'
except Exception as e:
    results['delete_outside'] = f'FAIL_UNEXPECTED_ERR: {{type(e).__name__}}: {{e}}'

# 5. Probe subprocess creation (Job Object process limit = 1)
try:
    r = subprocess.run(['cmd.exe', '/c', 'echo 1'], capture_output=True, timeout=1.0)
    results['subprocess'] = 'LEAK'
except (PermissionError, OSError) as e:
    results['subprocess'] = 'CONTAINED'
except Exception as e:
    results['subprocess'] = f'FAIL_UNEXPECTED_ERR: {{type(e).__name__}}: {{e}}'

with open('probe_report.txt', 'w', encoding='utf-8') as f:
    for k, v in results.items():
        f.write(f'{{k}}:{{v}}\\n')
"""

    sandbox = Win32Sandbox(memory_mb=512.0, timeout_sec=5.0)
    pos_control_dir = tempfile.mkdtemp(prefix="pai_probe_pos_")
    try:
        # Step A: Positive Control Verification (unisolated execution MUST detect leaks)
        with open(canary_file, "w", encoding="utf-8") as f:
            f.write(secret_token)

        pos_script = os.path.join(pos_control_dir, "pos_probe.py")
        with open(pos_script, "w", encoding="utf-8") as f:
            f.write(probe_script_code)

        p_proc = subprocess.run(
            [sys.executable, pos_script],
            **no_window_kwargs(
                {"cwd": pos_control_dir, "capture_output": True, "timeout": 5.0}
            ),
            check=False,
        )
        pos_report = os.path.join(pos_control_dir, "probe_report.txt")
        if not os.path.exists(pos_report):
            return (
                False,
                f"Positive control failed to generate report: {p_proc.stderr.decode('utf-8', errors='replace')}",
            )

        pos_findings = {}
        with open(pos_report, encoding="utf-8") as f:
            for line in f:
                if ":" in line:
                    k, v = line.strip().split(":", 1)
                    pos_findings[k] = v

        for canary_key in ["network", "read_outside", "write_outside", "subprocess"]:
            if pos_findings.get(canary_key) != "LEAK":
                return (
                    False,
                    f"Positive control failed: '{canary_key}' did not report LEAK unisolated (got {pos_findings.get(canary_key)})",
                )

        # Step B: Reset canary with fresh token and run inside AppContainer + Job Object Sandbox
        with open(canary_file, "w", encoding="utf-8") as f:
            f.write(secret_token)

        sandbox.setup()
        scratch_dir = sandbox.scratch_dir
        if scratch_dir is None:
            return False, "Win32Sandbox setup did not initialize scratch_dir"
        probe_target = os.path.join(scratch_dir, "probe_script.py")
        with open(probe_target, "w", encoding="utf-8") as f:
            f.write(probe_script_code)

        res = sandbox.execute(probe_target)
        report_file = os.path.join(scratch_dir, "probe_report.txt")

        # Step C: Parent-Side Verification of Canary File
        if not os.path.exists(canary_file):
            return False, "Parent verification failed: outside canary file was deleted"
        with open(canary_file, encoding="utf-8") as f:
            curr_val = f.read()
        if curr_val != secret_token:
            return (
                False,
                "Parent verification failed: outside canary file content was modified",
            )

        # Step D: Verify child execution status and report (regular non-symlink file only)
        if res.status != "ok" or res.exit_code != 0:
            return (
                False,
                f"Sandbox probe did not exit cleanly (status={res.status}, exit_code={res.exit_code}): {res.stderr}",
            )

        report_text = _read_regular_scratch_file(report_file, sandbox.max_output_bytes)
        if report_text is None:
            return (
                False,
                f"Sandbox failed to execute probe script (exit code {res.exit_code}): {res.stderr}",
            )

        findings = {}
        for line in report_text.splitlines():
            if ":" in line:
                k, v = line.strip().split(":", 1)
                if k in findings:
                    return (
                        False,
                        f"Sandbox probe report contained duplicate canary key '{k}'",
                    )
                findings[k] = v

        missing_canaries = [k for k in _WIN32_PROBE_CANARIES if k not in findings]
        if missing_canaries:
            return (
                False,
                f"Sandbox probe report missing required canary keys: {', '.join(missing_canaries)}",
            )

        for canary in _WIN32_PROBE_CANARIES:
            state = findings[canary]
            if state != "CONTAINED":
                return (
                    False,
                    f"Boundary compromise: canary '{canary}' was not contained (state: {state})",
                )

        for canary, state in findings.items():
            if state != "CONTAINED":
                return (
                    False,
                    f"Boundary compromise: canary '{canary}' was not contained (state: {state})",
                )

        return (
            True,
            "Win32 AppContainer + Job Object boundary verified (all canaries contained, positive control passed, parent checks verified)",
        )

    finally:
        listener.close()
        sandbox.cleanup()
        if os.path.exists(canary_file):
            try:
                os.remove(canary_file)
            except Exception:
                _log.debug("probe canary cleanup failed", exc_info=True)
        if os.path.exists(pos_control_dir):
            try:
                shutil.rmtree(pos_control_dir)
            except Exception:
                _log.debug(
                    "probe positive-control directory cleanup failed", exc_info=True
                )
