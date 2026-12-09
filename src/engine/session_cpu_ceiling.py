"""A ceiling on the processor time all sessions' work may use together.

Sessions already run below the person's own apps (``session_host``), but a
lower priority only decides who goes first: a test suite, a build or a
headless browser still takes every idle core, and on a laptop that is what
turns the fans up.  With a ceiling set, every session's CLI is placed in one
shared Windows job object whose processor use is capped at that share of the
machine.  Whatever the CLI starts is in the job too, so the cap covers all
session work at once, however many sessions run.

Setting: ``session_cpu_ceiling`` in kanban_config.json, a percentage of the
whole machine (50 = half of all cores).  0, 100 or absent means no ceiling.
``VIBENODE_SESSION_CPU_CEILING`` overrides it.  The setting is read each time
a session's CLI starts, and the shared job is updated then, so a new value
reaches running sessions when the next one starts.

Windows only; elsewhere, and on any failure, the session runs uncapped.
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger("session_host")

PREF_KEY = "session_cpu_ceiling"
ENV_KEY = "VIBENODE_SESSION_CPU_CEILING"
JOB_NAME = "VibeNodeSessionWork"
MIN_PERCENT = 5

_JOB_OBJECT_ALL_ACCESS = 0x1F001F
_CPU_RATE_CONTROL_INFO = 15          # JobObjectCpuRateControlInformation
_EXTENDED_LIMIT_INFO = 9             # JobObjectExtendedLimitInformation
_RATE_ENABLE, _RATE_HARD_CAP = 0x1, 0x4
_LIMIT_BREAKAWAY_OK = 0x00000800
_PROCESS_SET_QUOTA, _PROCESS_TERMINATE = 0x0100, 0x0001

_handles: dict = {}                  # job name -> handle, kept open for the host's life


def parse_percent(value) -> int:
    """The ceiling as a whole percentage, or 0 for none."""
    try:
        n = int(float(str(value).strip().rstrip("%")))
    except (TypeError, ValueError):
        return 0
    if n <= 0 or n >= 100:
        return 0
    return max(MIN_PERCENT, n)


def ceiling_percent(env=None, config=None) -> int:
    """The ceiling in force: the environment's if it names one, else the
    settings file's."""
    env = os.environ if env is None else env
    if str(env.get(ENV_KEY, "")).strip():
        return parse_percent(env.get(ENV_KEY))
    if config is None:
        try:
            from shared.config import get_kanban_config
            config = get_kanban_config()
        except Exception:
            config = {}
    return parse_percent(config.get(PREF_KEY, 0))


def _kernel32():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.OpenJobObjectW.restype = wintypes.HANDLE
    k.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                            wintypes.DWORD, ctypes.c_void_p]
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


def _rate_struct():
    import ctypes
    from ctypes import wintypes

    class Rate(ctypes.Structure):
        _fields_ = [("ControlFlags", wintypes.DWORD), ("CpuRate", wintypes.DWORD)]
    return Rate


def _set_rate(k, job, percent: int) -> bool:
    import ctypes
    Rate = _rate_struct()
    # CpuRate counts hundredths of a percent of all processors together.
    info = Rate(_RATE_ENABLE | _RATE_HARD_CAP, percent * 100) if percent else Rate(0, 0)
    return bool(k.SetInformationJobObject(job, _CPU_RATE_CONTROL_INFO, ctypes.byref(info), ctypes.sizeof(info)))


def _allow_breakaway(k, job) -> None:
    """A program that asks to start outside any job (some launchers and
    updaters do) keeps working; without this its start is refused."""
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class IoCounters(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("Io", IoCounters), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]
    info = Extended()
    info.Basic.LimitFlags = _LIMIT_BREAKAWAY_OK
    k.SetInformationJobObject(job, _EXTENDED_LIMIT_INFO, ctypes.byref(info), ctypes.sizeof(info))


def current_rate(name: str = "") -> int:
    """The percentage the shared job is capped at right now; 0 when there is
    no job or no cap."""
    if os.name != "nt":
        return 0
    import ctypes
    k = _kernel32()
    job = k.OpenJobObjectW(_JOB_OBJECT_ALL_ACCESS, False, name or JOB_NAME)
    if not job:
        return 0
    try:
        info = _rate_struct()()
        if not k.QueryInformationJobObject(job, _CPU_RATE_CONTROL_INFO, ctypes.byref(info),
                                           ctypes.sizeof(info), None):
            return 0
        return info.CpuRate // 100 if info.ControlFlags & _RATE_ENABLE else 0
    finally:
        k.CloseHandle(job)


def in_job(pid: int, name: str = "") -> bool:
    """Whether the process is inside the shared job."""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes
    k = _kernel32()
    job = k.OpenJobObjectW(_JOB_OBJECT_ALL_ACCESS, False, name or JOB_NAME)
    proc = k.OpenProcess(0x1000, False, int(pid))      # PROCESS_QUERY_LIMITED_INFORMATION
    try:
        if not job or not proc:
            return False
        inside = wintypes.BOOL(False)
        return bool(k.IsProcessInJob(proc, job, ctypes.byref(inside))) and bool(inside.value)
    finally:
        for h in (job, proc):
            if h:
                k.CloseHandle(h)


def apply(pid: int, percent: int, name: str = "") -> bool:
    """Put the process under the ceiling.  With no ceiling set, lift the cap
    from a job an earlier setting left behind and leave the process alone.
    True when the process is under a cap afterwards."""
    if os.name != "nt":
        return False
    name = name or JOB_NAME
    try:
        k = _kernel32()
        if not percent:
            job = k.OpenJobObjectW(_JOB_OBJECT_ALL_ACCESS, False, name)
            if job:
                _set_rate(k, job, 0)
                k.CloseHandle(job)
            return False
        job = _handles.get(name)
        if not job:
            job = k.CreateJobObjectW(None, name)
            if not job:
                raise OSError("the shared job could not be created")
            _handles[name] = job
            _allow_breakaway(k, job)
        if not _set_rate(k, job, percent):
            raise OSError("the cap could not be set on the shared job")
        proc = k.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, int(pid))
        if not proc:
            raise OSError("the session's process could not be opened")
        try:
            if not k.AssignProcessToJobObject(job, proc):
                raise OSError("the session's process could not join the shared job")
        finally:
            k.CloseHandle(proc)
        return True
    except Exception as exc:
        logger.warning("processor ceiling not applied to the session: %s", exc)
        return False
