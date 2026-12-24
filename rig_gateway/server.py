"""rig-gateway — MCP server exposing a remote Windows host over a tailnet.

Replaces a vendor-hosted remote-desktop MCP with a self-hosted one: no third-party
client resident, no cloud account mediating the session, no silently-expiring token.

Capability tiers mirror what a remote-operations agent actually needs, and the
default is the smallest useful one:

  tier1 (default)  status, system info, process list, directory listing, file read
  tier2 (opt-in)    screenshot, file write/transfer, directory create/rename/delete
  tier3 (opt-in)    command execution, keystroke injection

File-tool writes are confined to a single configured root (RIG_SANDBOX_ROOT) by
``pathpolicy``; keystroke and command tiers are refused entirely unless the
operator both enables them and sets RIG_ALLOW_TIER3=1, because they are the
tools that can reach a machine's real control software.

The advertised inventory is built from the selected tiers at startup.
"""
from __future__ import annotations

import argparse
import base64
import os
import sys
import time
from typing import Any

_MCP_SDK_AVAILABLE = True
try:
    from mcp.server.fastmcp import FastMCP
except ImportError:  # mcp 2.x
    try:
        from mcp.server.mcpserver import MCPServer as FastMCP  # type: ignore
    except ImportError:
        _MCP_SDK_AVAILABLE = False

        class _ToolStub:
            def __init__(self, fn: Any) -> None:
                self.name = getattr(fn, "__name__", str(fn))
                self.fn = fn

        class FastMCP:  # type: ignore[no-redef]
            """Offline fallback when the MCP SDK has not been installed yet."""

            def __init__(self, name: str) -> None:
                self.name = name
                self._tools: list[_ToolStub] = []

            def add_tool(self, fn: Any) -> None:
                self._tools.append(_ToolStub(fn))

            async def list_tools(self) -> list[_ToolStub]:
                return list(self._tools)

            def run(self, transport: str = "stdio", **kwargs: Any) -> None:
                raise RuntimeError(
                    "The Python 'mcp' SDK is not installed in this interpreter. "
                    "Run Setup-Host.cmd or: python -m pip install 'rig-gateway[mcp]'"
                )

from . import __version__, runtime  # noqa: E402
from .context import identity  # noqa: E402
from .pathpolicy import (  # noqa: E402
    PathDenied,
    active_root,
    describe_policy,
    resolve_read_path,
    resolve_write_path,
)


def _tool_error_base() -> type[BaseException]:
    """The SDK's anticipated-failure exception, if this version has one.

    The MCP SDK deliberately scrubs the text of a *crash*: the client sees only
    "Error executing tool <name>". Only the SDK's own ToolError keeps its message.
    A policy refusal is the most important thing an operator can be told, so
    ``Denied`` inherits from whichever class preserves it -- otherwise "refused
    by the sandbox" is indistinguishable from "the server is broken", which is
    the confusion this project exists to remove.
    """
    for module, name in (
        ("mcp.server.mcpserver.exceptions", "ToolError"),   # mcp 2.x
        ("mcp.server.fastmcp.exceptions", "ToolError"),     # mcp 1.x
        ("mcp.server.lowlevel.server", "ToolError"),
    ):
        try:
            return getattr(__import__(module, fromlist=[name]), name)
        except (ImportError, AttributeError):
            continue
    return PermissionError  # no SDK present; still a clear error locally


_ToolError = _tool_error_base()

# When no SDK is present the base is already PermissionError, and naming it
# twice is a TypeError at class-creation time -- which would take out the whole
# module, not just the missing-SDK path. Build the bases without the duplicate.
_DeniedBases = (_ToolError,) if _ToolError is PermissionError else (_ToolError, PermissionError)


class Denied(*_DeniedBases):
    """A request was refused by policy, with the reason kept in the message.

    Inherits the SDK's anticipated-failure class so the text survives to the
    client, and PermissionError so callers that reason in stdlib terms still
    catch it.
    """


def _require_tier3(what: str) -> None:
    if os.environ.get("RIG_ALLOW_TIER3", "").strip() not in ("1", "true", "yes"):
        raise Denied(
            f"{what} is in tier 3 and is refused: it can reach the target machine's control "
            "software. Set RIG_ALLOW_TIER3=1 on the server AND pass --enable-tier3 to the "
            "client only when the machine's owner has authorised it.")


def _write(path: str) -> str:
    """Every mutating path goes through here. Call it immediately before acting."""
    try:
        return resolve_write_path(path)
    except PathDenied as exc:
        raise Denied(str(exc)) from exc


def _require_interactive(what: str) -> dict[str, Any]:
    """Refuse a desktop tool in a session that has no visible window station.

    The alternative is what used to happen: the tool runs, pyautogui fails
    somewhere deeper, or -- worse -- a vendor API succeeds against the wrong
    user's devices. Naming the session here turns that into a directive.
    """
    ident = identity()
    if not ident.get("interactive"):
        raise Denied(
            f"SESSION_NOT_INTERACTIVE: {what} needs an interactive desktop. This server "
            f"runs as {ident.get('user')} in session {ident.get('session_id')} "
            f"({ident.get('session_name') or 'unnamed'}, {ident.get('session_state') or 'unknown'}), "
            "where no visible window station exists. Start the gateway from a logged-on user "
            "session (Logon autostart), not from a boot-time service task; screenshots, "
            "keystrokes and per-user devices are unavailable in this session.")
    return ident


def _default_printer() -> str | None:
    """The current user's default printer, from their own profile.

    Deliberately HKCU: the default is per-user, which is why a boot-time SYSTEM
    gateway and an admin desktop can disagree about it.
    """
    try:
        import winreg

        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows NT\CurrentVersion\Windows") as key:
            value, _ = winreg.QueryValueEx(key, "Device")
    except OSError:
        return None
    name = str(value).split(",")[0].strip()
    return name or None


def _desktop_health(ident: dict[str, Any]) -> dict[str, Any]:
    health: dict[str, Any] = {
        "interactive_desktop": bool(ident.get("interactive")),
        "spooler": None,
        "default_printer": None,
    }
    if os.name == "nt":
        try:
            import psutil

            health["spooler"] = psutil.win_service_get("Spooler").status()
        except Exception as exc:  # noqa: BLE001 - report the gap, do not hide it
            health["spooler"] = f"unavailable: {type(exc).__name__}"
        health["default_printer"] = _default_printer()
    return health


_AUTOSTART_SCOPES = {"startup": "boot", "logon": "logon", "launchd": "logon"}


def _mode_block(ident: dict[str, Any]) -> dict[str, Any]:
    """How this instance was started. Manual, boot-time or logon-time.

    The mode is set by the runner (Run-Task.ps1), because the process itself
    cannot see which scheduled-task trigger fired. Reporting it next to the
    session is what makes "the service is up" and "the service can do desktops"
    two different statements.
    """
    autostart = os.environ.get("RIG_AUTOSTART_MODE", "").strip().lower()
    scope = _AUTOSTART_SCOPES.get(autostart, "manual")
    block: dict[str, Any] = {
        "autostart": autostart or "manual",
        "scope": scope,
        "task": os.environ.get("RIG_AUTOSTART_TASK", "").strip() or None,
        "desktop": "interactive" if ident.get("interactive") else "non-interactive",
    }
    if scope == "boot" and not ident.get("interactive"):
        block["warning"] = (
            "started by a boot-time task in a non-interactive session: screenshots, "
            "keystrokes and per-user printer context are unavailable")
    return block


def _runtime_block() -> dict[str, Any]:
    payload = runtime.read() or {}
    state = runtime.status()
    return {
        "pid": os.getpid(),
        "started_at": payload.get("started_at"),
        "bind": {"host": payload.get("host"), "port": payload.get("port")},
        "transport": payload.get("transport"),
        "manifest": state["path"],
        "manifest_present": state["present"],
        "manifest_matches_this_process": state.get("matches_this_process"),
        "manifest_stale": state.get("stale"),
    }


def _health_block(tiers: dict[str, Any]) -> dict[str, Any]:
    ident = identity()
    return {
        "ok": True,
        "service": "rig-gateway",
        "version": __version__,
        "pid": os.getpid(),
        "identity": ident,
        "mode": _mode_block(ident),
        "runtime": _runtime_block(),
        "desktop": _desktop_health(ident),
        "tiers": tiers,
    }


def _register_health_route(server: FastMCP, tiers: dict[str, Any]) -> None:
    """Expose /healthz beside /mcp when the SDK supports custom routes.

    A client that cannot answer "is this the port and session I think it is"
    ends up with the weeks-long drift this project already paid for. The tool
    ``health`` reports the same facts; the HTTP route makes it reachable without
    an MCP handshake.

    This is optional: an SDK whose custom-route hook has a different shape must
    not take down the whole server. ``build()`` runs before anything binds, so an
    exception here is an exception at startup -- the one failure mode where a
    convenience endpoint costs the entire channel. Ask the installed signature
    what it accepts, and skip the route rather than guess.
    """
    register = getattr(server, "custom_route", None)
    if register is None:
        return
    try:
        from starlette.responses import JSONResponse
    except ImportError:
        return

    async def healthz(_request: Any) -> Any:  # noqa: ANN401 - Starlette Request
        return JSONResponse(_health_block(tiers))

    import inspect

    kwargs: dict[str, Any] = {"methods": ["GET"]}
    parameters = inspect.signature(register).parameters
    if "include_in_schema" in parameters:
        kwargs["include_in_schema"] = False
    try:
        register("/healthz", **kwargs)(healthz)
    except (TypeError, ValueError) as exc:
        # Older/customised SDKs may reject keyword arguments or the handler
        # shape. The MCP `health` tool still reports the same facts; say so
        # rather than letting a missing route look like a broken server.
        print(f"healthz route not registered ({type(exc).__name__}: {exc}); "
              "the health tool still reports the same facts", file=sys.stderr)
        return


# --------------------------------------------------------------------------- tier 1

def host_status() -> dict:
    """Connectivity and policy self-report. Read-only.

    Distinguishes three things callers routinely conflate: is the route up, is
    the socket open, and is the application actually answering. Only the last one
    means the server works.
    """
    import socket
    import urllib.error
    import urllib.request

    from urllib.parse import urlsplit

    ident = identity()
    result: dict[str, Any] = {
        "policy": describe_policy(),
        "identity": ident,
        "mode": _mode_block(ident),
        "runtime": _runtime_block(),
        "health": _desktop_health(ident),
    }
    target = os.environ.get("RIG_SELF_CHECK_URL", "").strip()
    if not target:
        result["note"] = "set RIG_SELF_CHECK_URL to enable the liveness probe"
        return result

    # Parse with urlsplit, not partition(":"). The documented value is the MCP
    # endpoint ("http://host:8099/mcp"), and a naive split turns the path into
    # part of the port -- int("8099/mcp") raises ValueError, so the one tool
    # whose whole job is to report on connectivity crashed on its own example.
    # A bare "host:port" is accepted too; urlsplit reads it as scheme="host".
    try:
        parts = urlsplit(target if "://" in target else "http://" + target)
        host = parts.hostname or ""
        port = parts.port or (443 if parts.scheme == "https" else 80)
        if not host:
            raise ValueError("no host component")
    except ValueError as exc:
        result["parse_error"] = f"RIG_SELF_CHECK_URL={target!r} is not a usable URL: {exc}"
        result["tcp_open"] = False
        result["http_proves"] = "NOTHING -- the probe URL could not be parsed"
        return result

    tcp = False
    try:
        with socket.create_connection((host, port), timeout=5):
            tcp = True
    except OSError as exc:
        result["tcp_error"] = str(exc)
    result["tcp_open"] = tcp
    result["tcp_proves"] = "only that something is listening"
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(target, timeout=5) as resp:
            result["http_status"] = resp.status
            result["http_proves"] = "the application is answering"
    except urllib.error.HTTPError as exc:
        # Any status is proof of life. An allowlist may legitimately refuse us.
        result["http_status"] = exc.code
        result["http_proves"] = "the application is answering (a refusal is still a response)"
    except Exception as exc:  # noqa: BLE001
        result["http_error"] = str(exc)
        result["http_proves"] = "NOTHING -- a listening socket with no HTTP response is the " \
                                "output-starvation signature, not a healthy server"
    return result


def system_info() -> dict:
    """OS, CPU, memory, disk and uptime of the host. Read-only."""
    import platform

    import psutil

    boot = psutil.boot_time()
    disk_percent = None
    disk_root = (
        (os.environ.get("SystemDrive", "C:").rstrip("\\/") + "\\")
        if platform.system() == "Windows"
        else "/"
    )
    try:
        disk_percent = psutil.disk_usage(disk_root).percent
    except OSError:
        disk_percent = None
    sandbox = active_root()
    info: dict[str, Any] = {
        "system": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "hostname": platform.node(),
        "cpu_percent": psutil.cpu_percent(interval=0.5),
        "cpu_cores": psutil.cpu_count(),
        "memory_percent": psutil.virtual_memory().percent,
        "disk_percent": disk_percent,
        "uptime_seconds": int(time.time() - boot),
        "sandbox_root": sandbox or "(unset)",
    }
    if sandbox and os.path.isdir(sandbox):
        try:
            info["sandbox_disk_free_gb"] = round(psutil.disk_usage(sandbox).free / (1024 ** 3), 2)
        except OSError:
            pass
    return info


def list_processes(limit: int = 25, sort_by: str = "memory") -> dict:
    """Running processes, heaviest first. Read-only. sort_by: memory|cpu|name."""
    import psutil

    procs = []
    for proc in psutil.process_iter(["pid", "name", "username", "memory_info", "cpu_percent"]):
        try:
            info = proc.info
            procs.append({
                "pid": info["pid"], "name": info["name"],
                "username": info.get("username"),
                "memory_mb": round((info["memory_info"].rss or 0) / 1048576, 1),
                "cpu_percent": info.get("cpu_percent"),
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    key = {"memory": lambda p: -p["memory_mb"], "cpu": lambda p: -(p["cpu_percent"] or 0),
           "name": lambda p: p["name"].lower()}.get(sort_by, lambda p: -p["memory_mb"])
    return {"total": len(procs), "returned": min(limit, len(procs)), "processes": sorted(procs, key=key)[:limit]}


def list_directory(path: str = "C:\\" if os.name == "nt" else "/", show_hidden: bool = False) -> dict:
    """List a remote directory. Read-only; not restricted to the sandbox root."""
    target = resolve_read_path(path)
    import os as _os

    if not _os.path.isdir(target):
        return {"path": target, "exists": False,
                "note": "not a directory. Check the parent listing -- some servers return an "
                        "empty result rather than an error for a missing path."}
    entries = []
    for name in _os.listdir(target):
        if not show_hidden and name.startswith("."):
            continue
        full = _os.path.join(target, name)
        try:
            st = _os.stat(full)
            entries.append({"name": name, "is_dir": _os.path.isdir(full), "size": st.st_size,
                            "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))})
        except OSError:
            entries.append({"name": name, "is_dir": None, "error": "stat failed (permissions)"})
    return {"path": target, "count": len(entries), "entries": entries}


def read_file(path: str, encoding: str = "utf-8", max_chars: int = 100_000) -> dict:
    """Read a remote text file. Read-only, unrestricted.

    Returns base64 when ``encoding='binary'``. A file that is not there is
    reported as such -- never as an empty success, which is indistinguishable
    from an empty file.
    """
    from pathlib import Path

    target = resolve_read_path(path)
    p = Path(target)
    if not p.exists():
        raise FileNotFoundError(f"No such file: {target}")
    if encoding == "binary":
        return {"path": target, "encoding": "base64", "content": base64.b64encode(p.read_bytes()).decode()}
    text = p.read_text(encoding=encoding, errors="replace")
    truncated = len(text) > max_chars
    return {"path": target, "encoding": encoding, "truncated": truncated,
            "content": text[:max_chars], "chars": len(text)}


# --------------------------------------------------------------------------- tier 2

def capture_screen(quality: int = 70, monitor: int = 1) -> dict:
    """Screenshot the host desktop. Returns a base64 JPEG and image dimensions.

    **Captures the active display only.** ``monitor`` is validated and reported
    but not yet honoured: multi-monitor capture is unimplemented, so this
    refuses anything but monitor 1 rather than silently returning the primary
    display while appearing to have switched. Pretending to support a parameter
    is how a gap becomes a wrong answer.

    Requires an unlocked, active console session; a locked or disconnected
    session yields a black frame, which is a session problem, not a capture bug.
    """
    if monitor != 1:
        raise Denied(
            f"monitor={monitor} was requested but only the active display is captured. "
            "Multi-monitor capture is not implemented; pass monitor=1 or ask for it "
            "to be added rather than receiving the wrong monitor's frame silently.")
    _require_interactive("capture_screen")
    try:
        import pyautogui
    except ImportError as exc:
        raise Denied(
            "capture_screen needs the 'screen' extra: pip install 'rig-gateway[screen]' "
            f"(missing: {exc.name}).") from exc

    image = pyautogui.screenshot()
    import io

    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=quality)
    return {"format": "jpeg", "quality": quality, "monitor": monitor,
            "monitors_supported": 1,
            "size": list(image.size), "image_base64": base64.b64encode(buf.getvalue()).decode()}


def write_file(path: str, content: str, encoding: str = "utf-8", overwrite: bool = False) -> dict:
    """Write a text file. **Confined to the sandbox root.**

    An existing file is refused unless BOTH ``overwrite=True`` is passed here
    and the server was started with ``RIG_ALLOW_OVERWRITE=1``. The two keys are
    deliberate: the caller says "yes, this specific file", the operator says
    "yes, overwriting is allowed on this machine at all".

    ``overwrite`` must be a real parameter -- the docstring used to tell callers
    to pass it while the signature did not accept it, so every client that
    followed the documentation got a TypeError instead of a write.
    """
    resolved = _write(path)
    from pathlib import Path

    p = Path(resolved)
    existed = p.exists()
    if existed:
        operator_ok = os.environ.get("RIG_ALLOW_OVERWRITE", "").lower() in ("1", "true", "yes")
        if not (overwrite and operator_ok):
            raise Denied(
                f"{resolved} already exists. Pass overwrite=True AND start the server "
                f"with RIG_ALLOW_OVERWRITE=1 to replace it "
                f"(overwrite={overwrite}, RIG_ALLOW_OVERWRITE={'set' if operator_ok else 'unset'}).")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding=encoding)
    return {"path": resolved, "bytes": len(content.encode(encoding)), "overwrote": existed}


def make_directory(path: str) -> dict:
    """Create a directory. **Confined to the sandbox root.** No overwrites."""
    resolved = _write(path)
    import os as _os

    if _os.path.exists(resolved):
        raise Denied(f"{resolved} already exists; refusing to reuse it.")
    _os.makedirs(resolved)
    return {"path": resolved, "created": True}


def move_path(source: str, destination: str) -> dict:
    """Move or rename. **Both endpoints confined to the sandbox root.**"""
    src, dst = _write(source), _write(destination)
    import shutil

    shutil.move(src, dst)
    return {"from": src, "to": dst, "moved": True}


def delete_path(path: str, recursive: bool = False) -> dict:
    """Delete a file or directory. **Confined to the sandbox root.** Irreversible.

    Directories are refused unless ``recursive=True`` is passed explicitly, so a
    stray call cannot take out a tree that merely happens to be non-empty.
    """
    resolved = _write(path)
    import shutil

    p = resolved.rstrip("\\") if os.name == "nt" else (resolved.rstrip("/") or "/")
    if os.path.isdir(p):
        if not recursive:
            raise Denied(f"{p} is a directory. Pass recursive=True to delete it and its contents.")
        shutil.rmtree(p)
        return {"path": p, "deleted": "directory tree"}
    if not os.path.exists(p):
        raise FileNotFoundError(f"No such path: {p}")
    os.remove(p)
    return {"path": p, "deleted": "file"}


def transfer_out(remote_path: str, local_path: str) -> dict:
    """Copy a file out of the host, into the sandbox. **Destination confined.**

    Both endpoints live on the host: an MCP tool has no access to the client's
    filesystem, so "local" here means the server's own disk. The destination is
    therefore a write like any other and is confined to the sandbox root --
    reading is unrestricted, writing is not, and a copy is a write at one end.
    """
    return _copy_to_sandbox(remote_path, local_path)


def transfer_in(local_path: str, remote_path: str) -> dict:
    """Copy a file into the sandbox from elsewhere on the host.

    Same rule as transfer_out, mirrored: the read side is unrestricted, the
    write side is confined to the sandbox root.
    """
    return _copy_to_sandbox(local_path, remote_path)


def _copy_to_sandbox(source: str, destination: str) -> dict:
    import shutil

    src = resolve_read_path(source)
    dst = _write(destination)
    if os.path.isdir(dst):
        # copy2 implicitly appends the source name to a directory destination.
        dst = _write(os.path.join(dst, os.path.basename(src)))
        if os.path.isdir(dst):
            raise IsADirectoryError(dst)
    shutil.copy2(src, dst)
    return {"from": src, "to": dst, "bytes": os.path.getsize(dst)}


# --------------------------------------------------------------------------- tier 3

def _kill_command_tree(proc: Any) -> list[int]:
    """Kill only this command's observed tree; bound reaping to one second.

    Descendants that detached before discovery cannot be proved terminated.
    Returning [] therefore describes the observed tree only.
    """
    import psutil

    try:
        parent = psutil.Process(proc.pid)
        children = parent.children(recursive=True)
    except psutil.NoSuchProcess:
        return []
    except psutil.AccessDenied:
        proc.kill()
        return [proc.pid]  # descendant inventory is unavailable
    targets = list(reversed(children)) + [parent]
    for target in targets:
        try:
            target.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    _, alive = psutil.wait_procs(targets, timeout=1)
    return [target.pid for target in alive]


def _command_output_tail(stream: Any) -> tuple[str, bool]:
    """Read a bounded byte tail; malformed native output must not hide results."""
    import locale

    size = stream.seek(0, os.SEEK_END)
    stream.seek(max(0, size - 32_000))
    text = stream.read(min(size, 32_000)).decode(locale.getpreferredencoding(False), errors="replace")
    return text[-8000:], size > 32_000 or len(text) > 8000


def run_command(command: str, timeout_s: int | None = None, timeout: int | None = None) -> dict:
    """Execute a noninteractive shell command. **Tier 3 -- can reach anything.**

    timeout_s defaults to 60 seconds; timeout is a compatibility alias. Conflicting
    values are refused. Timeout returns timed_out=true and partial output after
    bounded cleanup of the observed command tree. Detached descendants may survive.
    A successful shell exit does not prove that a background application is ready.

    Refused unless the operator enabled tier 3 on both ends. This is the tool
    that can drive a machine's real control software; treat every invocation as
    capable of physical side effects.
    """
    _require_tier3("run_command")
    import subprocess
    import tempfile

    if timeout_s is not None and timeout is not None and timeout_s != timeout:
        raise Denied("timeout_s and legacy timeout disagree; supply just timeout_s.")
    seconds = timeout_s if timeout_s is not None else timeout if timeout is not None else 60
    if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds <= 0:
        raise Denied("timeout_s must be a positive integer number of seconds.")

    started = time.monotonic()
    timed_out = False
    cleanup_pending: list[int] = []
    # PIPE + subprocess.run is unsafe here on Windows: after killing cmd.exe,
    # run() calls communicate() WITHOUT a timeout. Any descendant holding the
    # inherited pipe open prevents EOF forever. Files need no EOF/drain threads.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(command, shell=True, stdin=subprocess.DEVNULL,
                                stdout=out, stderr=err)
        try:
            proc.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            cleanup_pending = _kill_command_tree(proc)
            proc.poll()  # bounded, unlike Popen.__exit__ or an unbounded wait()
        except BaseException:
            _kill_command_tree(proc)
            raise
        stdout, stdout_truncated = _command_output_tail(out)
        stderr, stderr_truncated = _command_output_tail(err)
    return {"command": command, "returncode": proc.returncode,
            "stdout": stdout, "stderr": stderr, "timed_out": timed_out,
            "timeout_s": seconds, "elapsed_s": round(time.monotonic() - started, 3),
            "stdout_truncated": stdout_truncated, "stderr_truncated": stderr_truncated,
            "cleanup_pending_pids": cleanup_pending,
            "cleanup_scope": "observed_process_tree" if timed_out else "not_required"}


def type_text(text: str) -> dict:
    """Type text into the host's foreground window. **Tier 3.**"""
    _require_tier3("type_text")
    _require_interactive("type_text")
    import pyautogui

    pyautogui.typewrite(text, interval=0.02)
    return {"typed": len(text)}


def press_keys(keys: str) -> dict:
    """Press key chords on the host, e.g. 'win,r'. **Tier 3.**"""
    _require_tier3("press_keys")
    _require_interactive("press_keys")
    import pyautogui

    pyautogui.hotkey(*[k.strip() for k in keys.split(",") if k.strip()])
    return {"pressed": keys}


def build(
    enable_tier2: bool,
    enable_tier3: bool,
    *,
    profile: str = "standard",
    mobile_config: Any | None = None,
    audit_logger: Any | None = None,
) -> FastMCP:
    """Register only the selected cumulative tiers (or mobile-safe allowlist) on a server."""
    if profile == "mobile-safe":
        if enable_tier2 or enable_tier3:
            raise ValueError("mobile-safe profile forbids --enable-tier2 and --enable-tier3.")
        from .mobile_safe import (
            AuditLogger,
            MobileSafeConfig,
            build_mobile_safe_tools,
            load_mobile_safe_config,
        )

        cfg: MobileSafeConfig = (
            mobile_config if isinstance(mobile_config, MobileSafeConfig) else load_mobile_safe_config(mobile_config)
        )
        audit = audit_logger if isinstance(audit_logger, AuditLogger) else AuditLogger(cfg.audit_log_path)
        server = FastMCP("rig-gateway")
        tiers = {"tier1": False, "tier2": False, "tier3": False, "profile": "mobile-safe"}
        for fn in build_mobile_safe_tools(
            cfg,
            audit,
            denied_cls=Denied,
            mode_block_fn=_mode_block,
            runtime_block_fn=_runtime_block,
            desktop_health_fn=_desktop_health,
            kill_tree_fn=_kill_command_tree,
            output_tail_fn=_command_output_tail,
        ):
            server.add_tool(fn)
        _register_health_route(server, tiers)
        return server

    if profile != "standard":
        raise ValueError(f"Unsupported profile {profile!r}; expected 'standard' or 'mobile-safe'.")

    server = FastMCP("rig-gateway")
    tiers = {"tier1": True,
             "tier2": bool(enable_tier2 or enable_tier3),
             "tier3": bool(enable_tier3)}

    def health() -> dict:
        """Liveness, identity, session, mode and tier inventory. Read-only.

        Answer "who and where am I" without a shell: the facts that used to take
        four commands to assemble, and that were invisible while a printer API
        failed for a session the client never knew about.
        """
        return _health_block(tiers)

    tools = [host_status, system_info, list_processes, list_directory, read_file, health]
    if enable_tier2 or enable_tier3:
        tools.extend((capture_screen, write_file, make_directory, move_path, delete_path,
                      transfer_in, transfer_out))
    if enable_tier3:
        tools.extend((run_command, type_text, press_keys))
    for tool in tools:
        server.add_tool(tool)
    _register_health_route(server, tiers)
    return server


# Existing deployment probes import this read-only entry point.
mcp = build(False, False)


def resolve_http_binding(run_callable: Any) -> str:
    """Decide how to pass host/port to this FastMCP's run(). Pure; unit-tested.

    Returns "kwargs" if run() accepts host/port -- directly, or (the common case)
    via ``**kwargs``, which is how mcp 2.x MCPServer.run is declared:

        run(self, transport='stdio', **kwargs)

    A literal ``"host" in params`` test misses that and, worse, is *wrong in the
    safe-looking direction*: it falls through to the Settings path, which raises
    on every version whose Settings has no host field, and the server never binds
    at all. That exact bug shipped once -- see tests/test_server_binding.py.

    Returns "settings" only for a version that genuinely takes neither.
    """
    import inspect

    params = inspect.signature(run_callable).parameters
    if "host" in params and "port" in params:
        return "kwargs"
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return "kwargs"
    return "settings"


def main() -> None:
    # Scheduled pythonw processes have no console streams. The HTTP server's
    # logging formatter expects file-like streams even with no terminal.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--transport", default="stdio", choices=["stdio", "streamable-http"])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument(
        "--profile",
        default=os.environ.get("RIG_PROFILE", "standard").strip() or "standard",
        choices=["standard", "mobile-safe"],
        help="security profile: standard (default private-network tiers) or mobile-safe (auth + strict allowlist)",
    )
    ap.add_argument(
        "--mobile-config",
        default=os.environ.get("RIG_MOBILE_CONFIG", "").strip(),
        help="JSON policy/auth configuration file for --profile mobile-safe",
    )
    ap.add_argument(
        "--audit-log",
        default=os.environ.get("RIG_AUDIT_LOG", "").strip(),
        help="JSONL audit log path for --profile mobile-safe",
    )
    ap.add_argument("--enable-tier2", action="store_true",
                    help="screenshot and file mutation tools")
    ap.add_argument("--enable-tier3", action="store_true",
                    help="command execution and keystroke injection (needs RIG_ALLOW_TIER3=1 too)")
    args = ap.parse_args()

    if args.profile == "mobile-safe":
        if args.enable_tier2 or args.enable_tier3:
            raise SystemExit("Refusing startup: --profile mobile-safe forbids --enable-tier2 and --enable-tier3.")
        if args.transport != "streamable-http":
            raise SystemExit("Refusing startup: --profile mobile-safe requires --transport streamable-http.")
        if args.host in ("0.0.0.0", "::"):
            raise SystemExit(
                f"Refusing startup: --profile mobile-safe must not bind {args.host!r}; "
                "bind 127.0.0.1 (or a specific Tailscale interface) behind Tailscale Funnel."
            )
        from .mobile_safe import (
            AuditLogger,
            build_mobile_safe_http_app,
            load_mobile_safe_config,
        )

        try:
            mobile_cfg = load_mobile_safe_config(
                args.mobile_config or None,
                audit_log=args.audit_log or None,
            )
            mobile_cfg.validate_for_serve()
        except ValueError as exc:
            raise SystemExit(f"Refusing startup (--profile mobile-safe): {exc}") from exc

        audit = AuditLogger(mobile_cfg.audit_log_path)
        tiers: dict[str, Any] = {
            "tier1": False,
            "tier2": False,
            "tier3": False,
            "profile": "mobile-safe",
        }
        ident = identity()
        started_at = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())
        manifest = runtime.write(
            host=args.host,
            port=args.port,
            transport=args.transport,
            profile="mobile-safe",
            tiers=tiers,
            started_at=started_at,
            identity=ident,
        )
        print(
            f"rig-gateway {__version__} [mobile-safe]: {ident.get('user')} "
            f"manifest {manifest}; audit {audit.path}",
            file=sys.stderr,
        )
        server = build(
            False,
            False,
            profile="mobile-safe",
            mobile_config=mobile_cfg,
            audit_logger=audit,
        )
        asgi_app = build_mobile_safe_http_app(server, mobile_cfg, audit, host=args.host)
        import uvicorn

        uvicorn.run(asgi_app, host=args.host, port=args.port, log_level="info")
        return

    tiers = {"tier1": True,
             "tier2": bool(args.enable_tier2 or args.enable_tier3),
             "tier3": bool(args.enable_tier3)}
    ident = identity()
    started_at = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())
    # Written before binding: a record that exists even when the bind fails is a
    # record of the attempt. Binding later rewrites it with the real endpoint.
    manifest = runtime.write(
        host=args.host if args.transport != "stdio" else None,
        port=args.port if args.transport != "stdio" else None,
        transport=args.transport, tiers=tiers, started_at=started_at, identity=ident)
    print(
        f"rig-gateway {__version__}: {ident.get('user')} session {ident.get('session_id')} "
        f"({ident.get('session_name')}, interactive={ident.get('interactive')}); "
        f"manifest {manifest}", file=sys.stderr)

    if (args.enable_tier2 or args.enable_tier3) and not active_root():
        print("WARNING: RIG_SANDBOX_ROOT is unset. File-tool writes require a sandbox root.",
              file=sys.stderr)

    server = build(args.enable_tier2, args.enable_tier3)
    if args.transport == "stdio":
        server.run(transport="stdio")
        return

    # FastMCP's API for binding host/port differs across versions. Ask the real
    # signature which form this version takes, and say which path was taken --
    # silently guessing is how a wrong assumption survives to the next user.
    how = resolve_http_binding(server.run)
    print(f"binding {args.host}:{args.port} via run({how})", file=sys.stderr)
    if how == "kwargs":
        server.run(transport="streamable-http", host=args.host, port=args.port)
        return

    # Last resort for a version that accepts neither: set the Settings fields.
    # If that fails, do NOT fall through to run(): it would silently bind
    # 127.0.0.1 instead of the requested address, which looks like a network
    # fault and is not. Fail loudly instead.
    failures = []
    for attr, value in (("host", args.host), ("port", args.port)):
        try:
            setattr(server.settings, attr, value)
        except Exception as exc:  # noqa: BLE001
            failures.append(f"settings.{attr} = {value!r}: {exc}")
    if failures:
        raise SystemExit(
            "Cannot bind the requested address with this FastMCP version:\n  "
            + "\n  ".join(failures)
            + "\nPass --host/--port to run(), or pin a FastMCP version that "
              "supports them.")
    server.run(transport="streamable-http")


if __name__ == "__main__":
    main()
