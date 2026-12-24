"""Who and where this process is: user, session, desktop visibility, integrity.

The gateway once ran for weeks as SYSTEM in session 0 while callers assumed an
interactive desktop. Nothing in ``host_status`` said which session it was in, so
the only symptom was a printer API returning "no printer" -- a fact about the
session that read like a fault in the printer.

A session is not a detail of the deployment: it decides whether screenshots,
keystrokes and per-user devices exist at all. It is recomputed per call rather
than cached, because a cached copy is a second source of truth that can disagree
with the desktop the next tool call actually reaches.
"""
from __future__ import annotations

import os
import platform
from typing import Any

_WINDOWS = os.name == "nt"

# WTS_CONNECTSTATE_CLASS values.
_SESSION_STATES = {
    0: "active",
    1: "connected",
    2: "connect_query",
    3: "shadow",
    4: "disconnected",
    5: "idle",
    6: "listen",
    7: "reset",
    8: "down",
    9: "init",
}

# Integrity RIDs: 0x1000 medium, 0x2000 high, 0x3000 system, 0x4000 protected.
_INTEGRITY = {0x1000: "medium", 0x2000: "high", 0x3000: "system", 0x4000: "protected"}

# GetUserObjectInformation index for USEROBJECTFLAGS, and WSF_VISIBLE.
_UOI_FLAGS = 1
_WSF_VISIBLE = 0x0001

# WTS_INFO_CLASS values used here. WinStationName is 6, not 4: 4 is WTSSessionId,
# which returns a DWORD -- decoding it as a string yields "\x01" and looks like a
# plausible (if useless) answer.
_WTS_WINSTATION_NAME = 6
_WTS_CONNECT_STATE = 8

_TOKEN_QUERY = 0x0008
_TOKEN_INTEGRITY_LEVEL = 25


def identity() -> dict[str, Any]:
    """Return this process's identity and whether it has an interactive desktop.

    ``interactive`` is the load-bearing field: it is true only when the process
    is in a non-zero session *and* its window station is visible. Both conditions
    matter -- services in session 0 have a window station, it is just not visible.
    """
    result: dict[str, Any] = {
        "platform": f"{platform.system()} {platform.release()}",
        "machine": platform.node(),
        "user": _username(),
        "session_id": None,
        "session_name": None,
        "session_state": None,
        "interactive": False,
        "integrity": "unknown",
        "elevated": None,
    }
    if not _WINDOWS:
        return result

    try:
        session_id = _session_id()
        result["session_id"] = session_id
        if session_id is not None:
            result["session_name"] = _session_name(session_id)
            result["session_state"] = _session_state(session_id)
        result["interactive"] = bool(session_id) and session_id != 0 and _window_station_visible()
        integrity, elevated = _integrity_and_elevation()
        result["integrity"] = integrity
        result["elevated"] = elevated
    except OSError as exc:
        # Diagnostics must describe the machine, not take it down. The fields
        # that could not be read stay None; the reason travels with them.
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def _username() -> str:
    try:
        import psutil

        return psutil.Process().username() or _env_user()
    except Exception:  # noqa: BLE001 - psutil absent, access denied, or no process
        return _env_user()


def _env_user() -> str:
    if not _WINDOWS:
        return os.environ.get("USER") or os.environ.get("LOGNAME") or "unknown"
    user = os.environ.get("USERNAME", "")
    domain = os.environ.get("USERDOMAIN", "")
    if domain and user:
        return f"{domain}\\{user}"
    return user or "unknown"


def _session_id() -> int | None:
    import ctypes
    from ctypes import wintypes

    session = wintypes.DWORD()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    if not kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
        return None
    return int(session.value)


def _window_station_visible() -> bool:
    import ctypes
    from ctypes import wintypes

    class USEROBJECTFLAGS(ctypes.Structure):
        _fields_ = [
            ("fInherit", wintypes.BOOL),
            ("fReserved", wintypes.BOOL),
            ("dwFlags", wintypes.DWORD),
        ]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    handle = user32.GetProcessWindowStation()
    if not handle:
        return False
    flags = USEROBJECTFLAGS()
    needed = wintypes.DWORD()
    ok = user32.GetUserObjectInformationW(
        handle, _UOI_FLAGS, ctypes.byref(flags), ctypes.sizeof(flags), ctypes.byref(needed))
    return bool(ok and (flags.dwFlags & _WSF_VISIBLE))


def _session_name(session_id: int) -> str | None:
    import ctypes
    from ctypes import wintypes

    buffer = ctypes.c_void_p()
    length = wintypes.DWORD()
    wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
    wtsapi32.WTSQuerySessionInformationW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
    wtsapi32.WTSQuerySessionInformationW.restype = wintypes.BOOL
    ok = wtsapi32.WTSQuerySessionInformationW(
        None, wintypes.DWORD(session_id), _WTS_WINSTATION_NAME,
        ctypes.byref(buffer), ctypes.byref(length))
    if not ok or not buffer:
        return None
    try:
        return ctypes.cast(buffer, ctypes.c_wchar_p).value
    finally:
        wtsapi32.WTSFreeMemory(buffer)


def _session_state(session_id: int) -> str | None:
    import ctypes
    from ctypes import wintypes

    buffer = ctypes.c_void_p()
    length = wintypes.DWORD()
    wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
    wtsapi32.WTSQuerySessionInformationW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
    wtsapi32.WTSQuerySessionInformationW.restype = wintypes.BOOL
    ok = wtsapi32.WTSQuerySessionInformationW(
        None, wintypes.DWORD(session_id), _WTS_CONNECT_STATE,
        ctypes.byref(buffer), ctypes.byref(length))
    if not ok or not buffer:
        return None
    try:
        value = ctypes.cast(buffer, ctypes.POINTER(wintypes.DWORD)).contents.value
        return _SESSION_STATES.get(int(value), f"state_{value}")
    finally:
        wtsapi32.WTSFreeMemory(buffer)


def _integrity_and_elevation() -> tuple[str, bool | None]:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD)]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
    advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)

    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), _TOKEN_QUERY,
                                     ctypes.byref(token)):
        return "unknown", None
    try:
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, None, 0,
                                     ctypes.byref(size))
        if not size.value:
            return "unknown", None
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, buffer,
                                            size, ctypes.byref(size)):
            return "unknown", None
        # TOKEN_MANDATORY_LABEL { SID_AND_ATTRIBUTES { PSID Sid; DWORD Attributes; } }
        sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
        count = advapi32.GetSidSubAuthorityCount(sid).contents.value
        rid = advapi32.GetSidSubAuthority(sid, count - 1).contents.value
    finally:
        kernel32.CloseHandle(token)

    name = _INTEGRITY.get(rid, f"rid_0x{rid:x}")
    return name, name in ("high", "system", "protected")
