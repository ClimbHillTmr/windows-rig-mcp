"""Runtime manifest: what is running, where, and in which session.

Management used to identify the gateway by matching its command line. That is
how an operator script killed itself: its own command line contained the pattern
it was searching for. Identity has to come from a record this process wrote, not
from a string search over every process on the host.

The manifest is written atomically at startup and never updated by a second
instance without replacing the first, so the newest one describes the instance
that most recently started.
"""
from __future__ import annotations

import calendar
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

SCHEMA = 1


def manifest_path() -> Path:
    """Where the manifest lives. ``RIG_RUNTIME_MANIFEST`` overrides it.

    The default is per-user state, not the deployment directory: a boot-time
    SYSTEM task and a logon-time admin task must not silently overwrite each
    other's record, and both can write their own profile.
    """
    explicit = os.environ.get("RIG_RUNTIME_MANIFEST", "").strip()
    if explicit:
        return Path(explicit)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
        return Path(base) / "rig-gateway" / "runtime.json"
    state_home = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(state_home) / "rig-gateway" / "runtime.json"


def _win32_pid_probe(pid: int) -> tuple[bool, float | None]:
    """Stdlib Win32 fallback when psutil is not installed yet."""
    import ctypes
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    ERROR_ACCESS_DENIED = 5
    STILL_ACTIVE = 259
    EPOCH_AS_FILETIME = 116444736000000000

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return (ctypes.get_last_error() == ERROR_ACCESS_DENIED), None
    try:
        exit_code = wintypes.DWORD()
        if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) and exit_code.value != STILL_ACTIVE:
            return False, None
        creation = wintypes.FILETIME()
        exit_ft = wintypes.FILETIME()
        kernel_ft = wintypes.FILETIME()
        user_ft = wintypes.FILETIME()
        if kernel32.GetProcessTimes(
            handle, ctypes.byref(creation), ctypes.byref(exit_ft),
            ctypes.byref(kernel_ft), ctypes.byref(user_ft),
        ):
            ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
            if ticks > EPOCH_AS_FILETIME:
                return True, round((ticks - EPOCH_AS_FILETIME) / 10_000_000.0, 3)
        return True, None
    finally:
        kernel32.CloseHandle(handle)


def parse_ps_lstart(raw: str, *, utc: bool = True) -> float | None:
    """Parse ``LC_ALL=C ps -p <pid> -o lstart=`` output into epoch seconds."""
    text = " ".join((raw or "").strip().split())
    if not text:
        return None
    try:
        parsed = time.strptime(text, "%a %b %d %H:%M:%S %Y")
    except ValueError:
        return None
    epoch = calendar.timegm(parsed) if utc else time.mktime(parsed)
    return round(float(epoch), 3)


def _posix_kill_probe(pid: int) -> tuple[bool | None, float | None]:
    try:
        os.kill(int(pid), 0)
        return True, None
    except ProcessLookupError:
        return False, None
    except PermissionError:
        return True, None
    except OSError:
        return None, None


def _darwin_pid_probe(pid: int) -> tuple[bool | None, float | None]:
    """Stdlib macOS fallback via ``ps -p <pid> -o lstart=`` when psutil is absent."""
    env = {**os.environ, "LC_ALL": "C", "TZ": "UTC"}
    try:
        proc = subprocess.run(
            ["ps", "-p", str(int(pid)), "-o", "lstart="],
            capture_output=True,
            text=True,
            env=env,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return _posix_kill_probe(int(pid))

    text = proc.stdout.strip()
    if proc.returncode == 0 and text:
        return True, parse_ps_lstart(text, utc=True)
    # ps exits non-zero when the PID does not exist (or cannot be inspected).
    alive, _ = _posix_kill_probe(int(pid))
    return alive, None


def _probe_process(pid: int) -> tuple[bool | None, float | None]:
    """Return (alive, create_time_epoch_seconds) using psutil or OS stdlib."""
    if not pid or int(pid) <= 0:
        return False, None
    try:
        import psutil

        if not psutil.pid_exists(int(pid)):
            return False, None
        try:
            ct = round(float(psutil.Process(int(pid)).create_time()), 3)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            ct = None
        return True, ct
    except ImportError:
        pass
    except Exception:  # noqa: BLE001
        return None, None

    if sys.platform == "win32":
        try:
            return _win32_pid_probe(int(pid))
        except Exception:  # noqa: BLE001
            return None, None
    if sys.platform == "darwin":
        return _darwin_pid_probe(int(pid))
    return _posix_kill_probe(int(pid))


def _process_create_time(pid: int | None = None) -> float | None:
    """Process start timestamp (epoch seconds) to detect PID recycling."""
    _, ct = _probe_process(os.getpid() if pid is None else int(pid))
    return ct


def write(**fields: Any) -> Path:
    """Atomically replace the manifest with this process's record."""
    path = manifest_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    create_time = _process_create_time()
    payload: dict[str, Any] = {
        "schema": SCHEMA,
        "pid": os.getpid(),
        "written_at": _iso(time.time()),
        **({"process_create_time": create_time} if create_time is not None else {}),
        **fields,
    }
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".runtime-", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return path


def read() -> dict[str, Any] | None:
    """The manifest as recorded, or None. A corrupt file is reported, not raised."""
    try:
        return json.loads(manifest_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def status() -> dict[str, Any]:
    """Presence and liveness of the manifest, without assuming it is ours.

    ``stale`` means the file names a process that no longer exists (or whose PID
    was recycled for a newer process). A stale record is what a crashed or
    killed gateway leaves behind; callers should not read it as "the server is
    running".
    """
    path = manifest_path()
    payload = read()
    if payload is None:
        return {"present": False, "path": str(path), "stale": None,
                "note": "no readable manifest; the server may predate it or have been started outside main()"}
    pid = payload.get("pid")
    recorded_ct = payload.get("process_create_time")
    alive, actual_ct = _probe_process(int(pid)) if pid else (False, None)
    if alive and isinstance(recorded_ct, (int, float)) and actual_ct is not None:
        if abs(actual_ct - float(recorded_ct)) > 2.0:
            alive = False
    this_ct = _process_create_time() if pid == os.getpid() else None
    same_process = (
        pid == os.getpid()
        and (
            not isinstance(recorded_ct, (int, float))
            or this_ct is None
            or abs(this_ct - float(recorded_ct)) <= 2.0
        )
    )
    return {
        "present": True,
        "path": str(path),
        "pid": pid,
        "process_create_time": recorded_ct,
        "matches_this_process": same_process,
        "stale": (not alive) if alive is not None else None,
        "written_at": payload.get("written_at"),
        "host": payload.get("host"),
        "port": payload.get("port"),
        "transport": payload.get("transport"),
    }


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(epoch))
