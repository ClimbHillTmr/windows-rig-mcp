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

import json
import os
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
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
        return Path(base) / "rig-gateway" / "runtime.json"
    state_home = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(state_home) / "rig-gateway" / "runtime.json"


def write(**fields: Any) -> Path:
    """Atomically replace the manifest with this process's record."""
    path = manifest_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "schema": SCHEMA,
        "pid": os.getpid(),
        "written_at": _iso(time.time()),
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

    ``stale`` means the file names a process that no longer exists. A stale
    record is exactly what a crashed or killed gateway leaves behind; callers
    should not read it as "the server is running".
    """
    path = manifest_path()
    payload = read()
    if payload is None:
        return {"present": False, "path": str(path), "stale": None,
                "note": "no readable manifest; the server may predate it or have been started outside main()"}
    pid = payload.get("pid")
    try:
        import psutil

        alive = bool(pid) and psutil.pid_exists(int(pid))
    except Exception:  # noqa: BLE001 - psutil absent is not a manifest failure
        alive = None
    return {
        "present": True,
        "path": str(path),
        "pid": pid,
        "matches_this_process": pid == os.getpid(),
        "stale": (not alive) if alive is not None else None,
        "written_at": payload.get("written_at"),
        "host": payload.get("host"),
        "port": payload.get("port"),
        "transport": payload.get("transport"),
    }


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(epoch))
