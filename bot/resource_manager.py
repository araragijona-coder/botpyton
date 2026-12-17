"""Opt-in whole-process-tree memory ceilings for BotPyton on Windows.

The ceiling is a Windows Job Object committed-memory limit, not a RAM reservation
or a CPU/network sandbox. An explicitly requested limit fails closed whenever
Windows cannot enforce it or the host-memory safety reserve is unavailable.
"""
from __future__ import annotations

import os
import threading

from .system_profile import _available_memory_bytes

SUPPORTED_MEMORY_LIMITS_MB = (2048, 4096)
MIN_AVAILABLE_RESERVE_MB = 1024
MIB = 1024 * 1024
ENV_MEMORY_LIMIT = "BOTPYTON_RESOURCE_MEMORY_LIMIT_MB"

_ACTIVE_JOB_HANDLE = None
_ACTIVE_JOB_KERNEL32 = None
_ACTIVE_LIMIT_MB: int | None = None
_LOCK = threading.RLock()


class ResourceManagerError(ValueError):
    """Raised when a requested process-tree resource ceiling cannot be applied."""


def validate_memory_limit_mb(value: object) -> int:
    """Accept only the two deliberately supported, explicit user profiles."""
    if isinstance(value, bool) or not isinstance(value, int) or value not in SUPPORTED_MEMORY_LIMITS_MB:
        choices = " or ".join(str(item) for item in SUPPORTED_MEMORY_LIMITS_MB)
        raise ResourceManagerError(f"memory limit must be exactly {choices} MB")
    return value


def read_environment_memory_limit() -> int | None:
    """Read the optional launcher setting without silently accepting bad values."""
    raw = os.environ.get(ENV_MEMORY_LIMIT)
    if raw is None or not raw.strip():
        return None
    try:
        value = int(raw.strip(), 10)
    except (TypeError, ValueError) as exc:
        raise ResourceManagerError(f"{ENV_MEMORY_LIMIT} must be 2048 or 4096") from exc
    return validate_memory_limit_mb(value)


def get_process_tree_resource_status() -> dict:
    """Describe the limit actually applied by this BotPyton process."""
    with _LOCK:
        active = _ACTIVE_LIMIT_MB
    return {
        "status": "enforced" if active is not None else "not_requested",
        "platform_supported": os.name == "nt",
        "mechanism": "windows_job_object_job_memory_limit" if active is not None else "none",
        "memory_limit_mb": active,
        "scope": "botpyton_process_and_descendants",
        "limit_kind": "total_committed_memory_not_physical_ram_reservation",
        "children_terminated_when_botpyton_exits": active is not None,
        "cpu_limit_enforced": False,
        "network_isolation_enforced": False,
    }


def _create_windows_job(memory_limit_mb: int):
    """Create and assign a total Job Object memory cap to the current process."""
    import ctypes
    from ctypes import wintypes

    limit_bytes = memory_limit_mb * MIB
    max_size_t = (1 << (ctypes.sizeof(ctypes.c_size_t) * 8)) - 1
    if limit_bytes > max_size_t:
        raise ResourceManagerError(
            f"The {memory_limit_mb} MB profile requires a 64-bit Python runtime on Windows"
        )

    class BasicLimitInformation(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class ExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimitInformation),
            ("IoInfo", IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    JOB_OBJECT_LIMIT_JOB_MEMORY = 0x200
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except (AttributeError, OSError) as exc:
        raise ResourceManagerError("Windows Job Objects are unavailable in this runtime") from exc

    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
    ]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise ResourceManagerError(
            f"Could not create Windows Job Object (winerror {ctypes.get_last_error()})"
        )

    information = ExtendedLimitInformation()
    information.BasicLimitInformation.LimitFlags = (
        JOB_OBJECT_LIMIT_JOB_MEMORY | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    )
    information.JobMemoryLimit = limit_bytes

    if not kernel32.SetInformationJobObject(
        job,
        JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        ctypes.byref(information),
        ctypes.sizeof(information),
    ):
        error = ctypes.get_last_error()
        kernel32.CloseHandle(job)
        raise ResourceManagerError(
            f"Could not configure the Windows Job Object memory ceiling (winerror {error})"
        )

    current_process = kernel32.GetCurrentProcess()
    if not kernel32.AssignProcessToJobObject(job, current_process):
        error = ctypes.get_last_error()
        kernel32.CloseHandle(job)
        raise ResourceManagerError(
            "Windows refused to place BotPyton in the process-tree memory Job Object "
            f"(winerror {error}); the requested limit was not applied"
        )

    # Keep the handle open for the complete lifetime of BotPyton. The
    # KILL_ON_JOB_CLOSE flag then terminates remaining descendants at exit.
    return job, kernel32


def apply_process_tree_memory_limit(memory_limit_mb: int) -> dict:
    """Apply a strict Windows Job Object commit-memory ceiling to this process tree."""
    global _ACTIVE_JOB_HANDLE, _ACTIVE_JOB_KERNEL32, _ACTIVE_LIMIT_MB

    limit = validate_memory_limit_mb(memory_limit_mb)
    with _LOCK:
        if _ACTIVE_LIMIT_MB is not None:
            if _ACTIVE_LIMIT_MB != limit:
                raise ResourceManagerError(
                    f"BotPyton already runs with a {_ACTIVE_LIMIT_MB} MB process-tree limit; "
                    f"it cannot be changed to {limit} MB without restarting"
                )
            return get_process_tree_resource_status()

        if os.name != "nt":
            raise ResourceManagerError(
                "A strict process-tree memory ceiling is currently supported only on Windows; "
                "the requested limit was not applied"
            )

        available_bytes = _available_memory_bytes()
        if available_bytes is None or available_bytes <= 0:
            raise ResourceManagerError(
                "Windows did not provide a reliable available-memory measurement; "
                "the requested limit was not applied"
            )
        available_mb = available_bytes // MIB
        minimum_required_mb = limit + MIN_AVAILABLE_RESERVE_MB
        if available_mb < minimum_required_mb:
            raise ResourceManagerError(
                f"Not enough RAM available to activate the {limit} MB profile safely: "
                f"{available_mb} MB available; at least {minimum_required_mb} MB is required "
                f"to preserve a {MIN_AVAILABLE_RESERVE_MB} MB system reserve. "
                "Close applications you recognize and retry, or use the adaptive profile."
            )

        try:
            handle, kernel32 = _create_windows_job(limit)
        except ResourceManagerError:
            raise
        except (AttributeError, OSError) as exc:
            raise ResourceManagerError(
                f"Could not apply the Windows process-tree memory limit: {type(exc).__name__}"
            ) from exc
        if not handle:
            raise ResourceManagerError("Windows returned an invalid Job Object handle")
        _ACTIVE_JOB_HANDLE = handle
        _ACTIVE_JOB_KERNEL32 = kernel32
        _ACTIVE_LIMIT_MB = limit
        return get_process_tree_resource_status()


def apply_environment_resource_limit() -> dict | None:
    """Apply the optional limit selected by a launcher; unset means adaptive mode."""
    limit = read_environment_memory_limit()
    if limit is None:
        return None
    return apply_process_tree_memory_limit(limit)
