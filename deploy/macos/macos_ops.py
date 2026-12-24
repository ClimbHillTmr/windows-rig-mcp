"""macOS deployment, LaunchAgent, client setup, operator panel, Funnel, and Doctor helper.

Provides the macOS counterpart to Setup-Windows.ps1, Host-Deployment.ps1,
Panel.ps1, and Doctor.ps1 without modifying any Windows script or behaviour:

  * LaunchAgent background service (~/Library/LaunchAgents/com.rig-gateway.agent.plist)
  * Self-healing Python 3.10+ .venv creation (with offline wheelhouse/ support)
  * Loopback-first binding (127.0.0.1 default; optional private/Tailscale IPv4)
  * Standard private-network tiers (rig1: pairing code handoff) AND public/mobile
    strict profile (--profile mobile-safe with OAuth 2.1 / Bearer + JSONL audit)
  * Path-scoped Tailscale Funnel helper (exposing only /mcp, never whole host/SSH)
  * Layered Host & Client Doctor diagnostics and native osascript operator panel
"""
from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
SCRIPTS_DIR = REPO_ROOT / "skills" / "rig-remote-ops" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from rig_gateway import __version__, runtime  # noqa: E402
from rig_gateway.mobile_safe import (  # noqa: E402
    MOBILE_SAFE_PROFILE,
    STANDARD_PROFILE,
    default_audit_log_path,
    default_state_dir,
)

LAUNCHD_LABEL = "com.rig-gateway.agent"
MANAGED_COMMENT = "rig-gateway managed macOS LaunchAgent"


def launchd_plist_dir() -> Path:
    override = os.environ.get("RIG_LAUNCHD_PLIST_DIR", "").strip()
    if override:
        return Path(override)
    return Path.home() / "Library" / "LaunchAgents"


def launchd_plist_path() -> Path:
    return launchd_plist_dir() / f"{LAUNCHD_LABEL}.plist"


def pointer_path() -> Path:
    return default_state_dir() / "deployment.json"


def _atomic_write_json(path: Path, payload: dict[str, Any], *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            if mode is not None and hasattr(os, "fchmod"):
                try:
                    os.fchmod(handle.fileno(), mode)
                except OSError:
                    pass
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp, path)
        if mode is not None and sys.platform != "win32":
            try:
                os.chmod(path, mode)
            except OSError:
                pass
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _clipboard_set(text: str) -> bool:
    if not text or not shutil.which("pbcopy"):
        return False
    try:
        subprocess.run(["pbcopy"], input=text, text=True, timeout=5, check=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _clipboard_get_rig1() -> str | None:
    if not shutil.which("pbpaste"):
        return None
    try:
        proc = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    cleaned = proc.stdout.strip().strip("\"'").strip()
    if re.fullmatch(r"rig1:[A-Za-z0-9_-]{16,}", cleaned):
        return cleaned
    return None


def find_tailscale_cli() -> str | None:
    candidates = [
        shutil.which("tailscale"),
        "/opt/homebrew/bin/tailscale",
        "/usr/local/bin/tailscale",
        "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    ]
    for cand in candidates:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def get_tailscale_status() -> dict[str, Any]:
    cli = find_tailscale_cli()
    if not cli:
        return {"installed": False, "backend_state": "Absent", "ipv4": None, "dns_name": None, "cli": None}
    try:
        proc = subprocess.run(
            [cli, "status", "--json"],
            capture_output=True,
            text=True,
            timeout=6,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {"installed": True, "backend_state": "Unavailable", "ipv4": None, "dns_name": None, "cli": cli}
        payload = json.loads(proc.stdout)
        self_node = payload.get("Self") or {}
        dns_name = str(self_node.get("DNSName") or "").rstrip(".") or None
        addrs = self_node.get("TailscaleIPs") or []
        ipv4 = next((ip for ip in addrs if "." in str(ip)), None)
        return {
            "installed": True,
            "backend_state": str(payload.get("BackendState") or "Unknown"),
            "ipv4": ipv4,
            "dns_name": dns_name,
            "cli": cli,
        }
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"installed": True, "backend_state": "Unavailable", "ipv4": None, "dns_name": None, "cli": cli}


def get_funnel_status() -> dict[str, Any]:
    cli = find_tailscale_cli()
    if not cli:
        return {"available": False, "active": False, "mcp_only": False, "raw": "Tailscale CLI not found"}
    try:
        proc = subprocess.run(
            [cli, "funnel", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=6,
            check=False,
        )
        raw_out = (proc.stdout or "").strip()
        if proc.returncode == 0 and raw_out.startswith("{"):
            data = json.loads(raw_out)
            allow_funnel = data.get("AllowFunnel") or {}
            active = any(bool(v) for v in allow_funnel.values())
            web = data.get("Web") or {}
            handlers: dict[str, Any] = {}
            for host_cfg in web.values():
                if isinstance(host_cfg, dict):
                    handlers.update(host_cfg.get("Handlers") or {})
            paths = sorted(handlers.keys())
            mcp_only = bool(paths) and all(
                p == "/mcp" or p.startswith(("/mcp/", "/.well-known"))
                for p in paths
            )
            return {
                "available": True,
                "active": active and bool(paths),
                "paths": paths,
                "mcp_only": mcp_only,
                "raw": raw_out,
            }
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return {"available": True, "active": False, "paths": [], "mcp_only": False, "raw": "unavailable"}


def find_deployment(explicit_root: str = "") -> dict[str, Any] | None:
    candidates: list[Path] = []
    if explicit_root:
        candidates.append(Path(explicit_root).expanduser().resolve())
    ptr = _read_json(pointer_path())
    if ptr and ptr.get("root"):
        candidates.append(Path(str(ptr["root"])).expanduser())
    candidates.append(REPO_ROOT)

    plist_file = launchd_plist_path()
    plist_data: dict[str, Any] | None = None
    if plist_file.is_file():
        try:
            plist_data = plistlib.loads(plist_file.read_bytes())
            env_vars = plist_data.get("EnvironmentVariables") or {}
            if env_vars.get("RIG_ROOT"):
                candidates.insert(0, Path(str(env_vars["RIG_ROOT"])))
        except Exception:  # noqa: BLE001
            plist_data = None

    seen: set[Path] = set()
    for root in candidates:
        try:
            resolved = root.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        manifest = _read_json(resolved / "deployment.json")
        if manifest:
            return {
                "root": resolved,
                "manifest": manifest,
                "manifest_path": resolved / "deployment.json",
                "version": str(manifest.get("version") or __version__),
                "profile": str(manifest.get("profile") or STANDARD_PROFILE),
                "bind_ip": str(manifest.get("bind_ip") or "127.0.0.1"),
                "port": int(manifest.get("port") or 8099),
                "tier": int(manifest.get("tier") or (0 if manifest.get("profile") == MOBILE_SAFE_PROFILE else 1)),
                "sandbox_root": str(manifest.get("sandbox_root") or ""),
                "mobile_config": str(manifest.get("mobile_config") or ""),
                "audit_log": str(manifest.get("audit_log") or ""),
                "plist_path": plist_file,
                "plist": plist_data,
            }

    if plist_data:
        env_vars = plist_data.get("EnvironmentVariables") or {}
        root_val = Path(str(env_vars.get("RIG_ROOT") or REPO_ROOT)).resolve()
        prof = str(env_vars.get("RIG_PROFILE") or STANDARD_PROFILE)
        return {
            "root": root_val,
            "manifest": None,
            "manifest_path": root_val / "deployment.json",
            "version": __version__,
            "profile": prof,
            "bind_ip": str(env_vars.get("RIG_BIND_IP") or "127.0.0.1"),
            "port": int(env_vars.get("RIG_PORT") or 8099),
            "tier": int(env_vars.get("RIG_TIER") or (0 if prof == MOBILE_SAFE_PROFILE else 1)),
            "sandbox_root": str(env_vars.get("RIG_SANDBOX_ROOT") or ""),
            "mobile_config": str(env_vars.get("RIG_MOBILE_CONFIG") or ""),
            "audit_log": str(env_vars.get("RIG_AUDIT_LOG") or ""),
            "plist_path": plist_file,
            "plist": plist_data,
        }
    return None


def build_launchagent_plist(
    *,
    root: Path,
    bind_ip: str,
    port: int,
    profile: str,
    tier: int,
    sandbox_root: str,
    allow_tier3: bool,
    mobile_config: str,
    audit_log: str,
    run_at_load: bool = True,
) -> dict[str, Any]:
    runner = root / "deploy" / "macos" / "run_launchd.sh"
    env_vars: dict[str, str] = {
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "RIG_ROOT": str(root),
        "RIG_BIND_IP": bind_ip,
        "RIG_PORT": str(port),
        "RIG_PROFILE": profile,
        "RIG_TIER": str(tier),
        "RIG_AUTOSTART_MODE": "launchd",
        "RIG_AUTOSTART_TASK": LAUNCHD_LABEL,
    }
    if sandbox_root:
        env_vars["RIG_SANDBOX_ROOT"] = sandbox_root
    if profile == STANDARD_PROFILE and tier == 3 and allow_tier3:
        env_vars["RIG_ALLOW_TIER3"] = "1"
    if profile == MOBILE_SAFE_PROFILE:
        if mobile_config:
            env_vars["RIG_MOBILE_CONFIG"] = mobile_config
        if audit_log:
            env_vars["RIG_AUDIT_LOG"] = audit_log

    return {
        "Label": LAUNCHD_LABEL,
        "Comment": MANAGED_COMMENT,
        "ProgramArguments": ["/bin/bash", str(runner)],
        "WorkingDirectory": str(root),
        "RunAtLoad": bool(run_at_load),
        "KeepAlive": True,
        "ThrottleInterval": 10,
        "ProcessType": "Interactive",
        "EnvironmentVariables": env_vars,
    }


def _plist_is_ours(plist_path: Path) -> bool:
    if not plist_path.is_file():
        return False
    try:
        data = plistlib.loads(plist_path.read_bytes())
    except Exception:  # noqa: BLE001
        return False
    if data.get("Comment") == MANAGED_COMMENT:
        return True
    prog_args = data.get("ProgramArguments") or []
    return any("run_launchd.sh" in str(a) or "rig_gateway.server" in str(a) for a in prog_args)


def _launchctl_domain() -> str:
    return f"gui/{os.getuid()}"


def launchd_is_loaded() -> tuple[bool, str]:
    domain = _launchctl_domain()
    try:
        proc = subprocess.run(
            ["launchctl", "print", f"{domain}/{LAUNCHD_LABEL}"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            state_match = re.search(r"state\s*=\s*([^\n]+)", proc.stdout)
            state = state_match.group(1).strip() if state_match else "loaded"
            return True, state
    except (OSError, subprocess.SubprocessError):
        pass
    return False, "not loaded"


def launchd_unload(plist_path: Path) -> None:
    domain = _launchctl_domain()
    subprocess.run(
        ["launchctl", "bootout", domain, str(plist_path)],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    subprocess.run(
        ["launchctl", "bootout", f"{domain}/{LAUNCHD_LABEL}"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def launchd_load(plist_path: Path) -> None:
    domain = _launchctl_domain()
    launchd_unload(plist_path)
    boot = subprocess.run(
        ["launchctl", "bootstrap", domain, str(plist_path)],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if boot.returncode != 0:
        fallback = subprocess.run(
            ["launchctl", "load", "-w", str(plist_path)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if fallback.returncode != 0:
            detail = (boot.stderr or fallback.stderr or "launchctl bootstrap/load failed").strip()
            raise RuntimeError(f"Could not load LaunchAgent {plist_path}: {detail}")
    subprocess.run(
        ["launchctl", "kickstart", "-k", f"{domain}/{LAUNCHD_LABEL}"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def is_tcp_listening(bind_ip: str, port: int, timeout: float = 1.0) -> bool:
    probe_host = "127.0.0.1" if bind_ip in ("0.0.0.0", "::") else bind_ip
    try:
        with socket.create_connection((probe_host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_listener(bind_ip: str, port: int, seconds: int = 30) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if is_tcp_listening(bind_ip, port, timeout=0.8):
            return True
        time.sleep(0.5)
    return False


def stop_manifest_process(port: int, bind_ip: str) -> None:
    """Stop only a live process recorded in runtime.json that owns this port."""
    if port <= 0:
        return
    manifest = runtime.read()
    state = runtime.status()
    if not manifest or state.get("stale"):
        return
    pid = manifest.get("pid")
    m_port = manifest.get("port")
    m_host = str(manifest.get("host") or "")
    if not pid or int(m_port or 0) != int(port):
        return
    if bind_ip and m_host and m_host != bind_ip:
        return
    try:
        os.kill(int(pid), 15)  # SIGTERM
        for _ in range(10):
            if not is_tcp_listening(bind_ip, port, timeout=0.3):
                break
            time.sleep(0.2)
        print(f"Stopped gateway process from runtime manifest: PID {pid} (port {port})")
    except ProcessLookupError:
        pass
    except OSError as exc:
        print(f"Warning: could not terminate PID {pid}: {exc}", file=sys.stderr)


def ensure_virtualenv(base_python: str, target_root: Path, *, extras: str, offline: bool) -> Path:
    venv_dir = target_root / ".venv"
    venv_py = venv_dir / "bin" / "python"

    def _healthy(exe: Path) -> bool:
        if not exe.is_file() or not os.access(exe, os.X_OK):
            return False
        proc = subprocess.run(
            [str(exe), "-c", "import sys, pip; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"],
            capture_output=True,
            timeout=10,
            check=False,
        )
        return proc.returncode == 0

    if not _healthy(venv_py):
        if venv_dir.exists():
            print(f"Rebuilding stale or relocated virtual environment at {venv_dir} ...")
            shutil.rmtree(venv_dir)
        subprocess.run([base_python, "-m", "venv", str(venv_dir)], check=True)
        if not _healthy(venv_py):
            raise RuntimeError(f"Created virtual environment at {venv_dir} is not runnable.")

    wheelhouse = target_root / "wheelhouse"
    wheels = list(wheelhouse.glob("*.whl")) if wheelhouse.is_dir() else []
    spec = f"{target_root}[{extras}]" if extras else str(target_root)
    if wheels:
        print(f"Installing from offline wheelhouse ({wheelhouse}) into {venv_py} ...")
        res = subprocess.run(
            [
                str(venv_py),
                "-m",
                "pip",
                "install",
                "--upgrade",
                "--disable-pip-version-check",
                "--no-index",
                "--find-links",
                str(wheelhouse),
                "--no-build-isolation",
                spec,
            ],
            check=False,
        )
        if res.returncode == 0:
            return venv_py
        if offline:
            raise RuntimeError(f"Offline wheelhouse install failed from {wheelhouse}.")
        print("Warning: wheelhouse incomplete; falling back to PyPI.", file=sys.stderr)
    elif offline:
        raise RuntimeError("No wheelhouse/*.whl found for --offline install.")

    print(f"Installing rig-gateway into {venv_py} ...")
    subprocess.run(
        [
            str(venv_py),
            "-m",
            "pip",
            "install",
            "--upgrade",
            "--disable-pip-version-check",
            "--retries",
            "3",
            "--timeout",
            "30",
            spec,
        ],
        check=True,
    )
    return venv_py


def ensure_mobile_safe_config_file(
    target_root: Path,
    *,
    config_path: Path | None = None,
    read_roots: list[str] | None = None,
    approve_repos: list[str] | None = None,
    public_url: str = "",
) -> tuple[Path, dict[str, Any]]:
    cfg_file = config_path or (target_root / "mobile-safe.json")
    existing = _read_json(cfg_file) or {}

    oauth = dict(existing.get("oauth") or {})
    if not oauth.get("client_id"):
        oauth["client_id"] = f"rig-gemini-{secrets.token_hex(6)}"
    if not oauth.get("client_secret") or len(str(oauth["client_secret"])) < 24:
        oauth["client_secret"] = secrets.token_urlsafe(36)
    if not oauth.get("approval_code") or len(str(oauth["approval_code"])) < 12:
        oauth["approval_code"] = secrets.token_urlsafe(18)
    if public_url:
        oauth["public_base_url"] = public_url.rstrip("/")

    bearer_token = str(existing.get("bearer_token") or "").strip()
    if len(bearer_token) < 32:
        bearer_token = secrets.token_urlsafe(36)

    roots = list(existing.get("allowed_read_roots") or [])
    for item in read_roots or []:
        resolved = str(Path(item).expanduser().resolve())
        if resolved not in roots:
            roots.append(resolved)
    if not roots:
        default_ro = target_root / "sandbox"
        default_ro.mkdir(parents=True, exist_ok=True)
        roots.append(str(default_ro.resolve()))

    repos = dict(existing.get("approved_repos") or {})
    for pair in approve_repos or []:
        if "=" in pair:
            alias, rpath = pair.split("=", 1)
        else:
            p = Path(pair).expanduser().resolve()
            alias, rpath = p.name, str(p)
        repos[alias.strip()] = str(Path(rpath).expanduser().resolve())
    if not repos:
        repos["windows-rig-mcp"] = str(target_root.resolve())

    scripts = dict(existing.get("approved_scripts") or {})
    audit_path = str(existing.get("audit_log") or default_audit_log_path())

    payload: dict[str, Any] = {
        "profile": MOBILE_SAFE_PROFILE,
        "bearer_token": bearer_token,
        "oauth": oauth,
        "allowed_read_roots": roots,
        "approved_repos": repos,
        "approved_scripts": scripts,
        "audit_log": audit_path,
    }
    _atomic_write_json(cfg_file, payload, mode=0o600)
    return cfg_file, payload


def _http_get_json(url: str, timeout: float = 5.0) -> tuple[int, dict[str, Any] | None]:
    req = urllib.request.Request(url, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, json.loads(raw)
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except Exception:  # noqa: BLE001
        return 0, None


def _verify_live_deployment(
    python_exe: str,
    target_root: Path,
    *,
    bind_ip: str,
    port: int,
    profile: str,
    tier: int,
    record_path: Path,
    mobile_cfg_data: dict[str, Any] | None,
) -> str | None:
    """Verify the running gateway and return a rig1: connection code (standard mode)."""
    if profile == MOBILE_SAFE_PROFILE:
        verifier = target_root / "skills" / "rig-remote-ops" / "scripts" / "verify_endpoint.py"
        if not verifier.is_file():
            verifier = REPO_ROOT / "skills" / "rig-remote-ops" / "scripts" / "verify_endpoint.py"
        token = str((mobile_cfg_data or {}).get("bearer_token") or "")
        env = {**os.environ, "RIG_BEARER_TOKEN": token}
        proc = subprocess.run(
            [
                python_exe,
                str(verifier),
                "--host",
                bind_ip,
                "--port",
                str(port),
                "--profile",
                "mobile-safe",
                "--auth",
                "required",
                "--expect-hostname",
                socket.gethostname(),
                "--timeout",
                "8",
                "--connect-attempts",
                "3",
            ],
            env=env,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError("mobile-safe MCP endpoint verification failed.")
        return None

    helper = target_root / "skills" / "rig-remote-ops" / "scripts" / "setup_connection.py"
    if not helper.is_file():
        helper = REPO_ROOT / "skills" / "rig-remote-ops" / "scripts" / "setup_connection.py"
    hostname = socket.gethostname()
    ok = False
    for _ in range(8):
        proc = subprocess.run(
            [
                python_exe,
                str(helper),
                str(record_path),
                "export",
                bind_ip,
                str(port),
                str(tier),
                hostname,
            ],
            check=False,
        )
        if proc.returncode == 0:
            ok = True
            break
        time.sleep(1.5)
    if not ok:
        raise RuntimeError("Standard MCP endpoint did not pass verification.")
    code_proc = subprocess.run(
        [python_exe, str(helper), str(record_path), "code"],
        capture_output=True,
        text=True,
        check=True,
    )
    return code_proc.stdout.strip()


def host_status_cmd(explicit_root: str = "") -> int:
    dep = find_deployment(explicit_root)
    if not dep:
        print("No rig-gateway macOS deployment was found.")
        return 1
    loaded, lstate = launchd_is_loaded()
    listening = is_tcp_listening(dep["bind_ip"], dep["port"])
    code, _ = _http_get_json(f"http://{dep['bind_ip']}:{dep['port']}/healthz")
    funnel = get_funnel_status()

    print(f"root        : {dep['root']}")
    print(f"version     : {dep['version']}")
    print(f"profile     : {dep['profile']}")
    print(f"endpoint    : http://{dep['bind_ip']}:{dep['port']}/mcp")
    if dep["profile"] == MOBILE_SAFE_PROFILE:
        print(f"mobile_cfg  : {dep['mobile_config'] or '(env)'}")
        print(f"audit_log   : {dep['audit_log'] or default_audit_log_path()}")
    else:
        print(f"tier        : {dep['tier']}")
        print(f"sandbox     : {dep['sandbox_root'] or '(unset)'}")
    print(f"autostart   : launchd ({dep['plist_path']})")
    print(f"launchagent : {LAUNCHD_LABEL} [{'loaded: ' + lstate if loaded else 'not loaded'}]")
    print(f"listener    : {'yes' if listening else 'no'}")
    print(
        f"funnel      : {'active ' + str(funnel.get('paths')) if funnel.get('active') else 'off'}"
    )
    print(f"healthz     : {f'HTTP {code}' if code > 0 else 'no response'}")
    return 0


def host_funnel_cmd(
    *,
    explicit_root: str = "",
    mode: str = "status",
    with_oauth_discovery: bool = False,
    dry_run: bool = False,
) -> int:
    dep = find_deployment(explicit_root)
    cli = find_tailscale_cli()
    if mode == "status":
        st = get_funnel_status()
        ts = get_tailscale_status()
        print(f"tailscale   : {ts['backend_state']} (dns={ts['dns_name'] or 'unknown'})")
        print(f"funnel      : {'active' if st.get('active') else 'off'} paths={st.get('paths', [])}")
        if dep:
            print(f"local_mcp   : http://{dep['bind_ip']}:{dep['port']}/mcp (profile={dep['profile']})")
        return 0

    if mode == "off":
        cmd = [cli or "tailscale", "funnel", "--https=443", "off"]
        print("Command:", " ".join(cmd))
        if dry_run:
            return 0
        if not cli:
            raise RuntimeError("Tailscale CLI was not found on this Mac.")
        return subprocess.run(cmd, check=False).returncode

    # mode == "enable": strictly fail-closed unless deployment is loopback + mobile-safe!
    if not dep:
        raise RuntimeError(
            "No local rig-gateway deployment found. Install with '--profile mobile-safe' first."
        )
    if dep["profile"] != MOBILE_SAFE_PROFILE:
        raise RuntimeError(
            f"Refusing to enable public Tailscale Funnel: deployment profile is {dep['profile']!r}, "
            "not 'mobile-safe'. Reinstall with './setup-host.command Install --profile mobile-safe' first."
        )
    if dep["bind_ip"] != "127.0.0.1":
        raise RuntimeError(
            f"Refusing to enable public Tailscale Funnel: gateway binds {dep['bind_ip']!r}; "
            "mobile-safe Funnel deployments must bind 127.0.0.1."
        )

    port = dep["port"]
    cmds = [
        [cli or "tailscale", "funnel", "--bg", "--set-path", "/mcp", f"http://127.0.0.1:{port}/mcp"],
    ]
    if with_oauth_discovery:
        cmds.append(
            [
                cli or "tailscale",
                "funnel",
                "--bg",
                "--set-path",
                "/.well-known",
                f"http://127.0.0.1:{port}/.well-known",
            ]
        )

    print("Configuring path-scoped Tailscale Funnel (/mcp only; root '/' and SSH remain unexposed):")
    for c in cmds:
        print("  $", " ".join(c))
    if dry_run:
        return 0
    if not cli:
        raise RuntimeError("Tailscale CLI was not found on this Mac.")
    for c in cmds:
        res = subprocess.run(c, check=False)
        if res.returncode != 0:
            raise RuntimeError(f"Tailscale Funnel command failed (exit {res.returncode}).")

    ts = get_tailscale_status()
    if ts.get("dns_name"):
        print(f"\nPublic HTTPS MCP URL (Gemini Connectors): https://{ts['dns_name']}/mcp")
    return 0


def run_doctor(
    *,
    role: str = "Host",
    explicit_root: str = "",
    record: str = "",
    connect_code: str = "",
    base_python: str = sys.executable,
) -> int:
    dep = find_deployment(explicit_root)
    if role == "Host" and not record and not connect_code and dep is None:
        sibling = REPO_ROOT / "rig-connection.json"
        clip = _clipboard_get_rig1()
        if sibling.is_file():
            role = "Client"
            record = str(sibling)
        elif clip:
            role = "Client"
            connect_code = clip

    failures = 0

    def _ok(step: str, detail: str) -> None:
        print(f"[ ok ] {step}: {detail}")

    def _warn(step: str, detail: str) -> None:
        print(f"[warn] {step}: {detail}")

    def _fail(step: str, detail: str) -> None:
        nonlocal failures
        print(f"[FAIL] {step}: {detail}")
        failures += 1

    if role == "Client":
        target_arg = connect_code or record or _clipboard_get_rig1() or ""
        if not target_arg:
            _fail("record", "pass --record <path>, --connect-code <rig1:...>, or copy a rig1: code to clipboard")
        else:
            helper = REPO_ROOT / "skills" / "rig-remote-ops" / "scripts" / "setup_connection.py"
            print("=== rig-gateway macOS client doctor ===")
            show = subprocess.run(
                [base_python, str(helper), target_arg, "Show"],
                capture_output=True,
                text=True,
                check=False,
            )
            rec_obj = json.loads(show.stdout) if show.returncode == 0 and show.stdout.strip() else None
            if rec_obj:
                expected_url = f"http://{rec_obj['host']}:{rec_obj['port']}/mcp"
                print(f"endpoint  : {expected_url}")
                print(f"hostname  : {rec_obj['hostname']}")
                print(f"tier      : {rec_obj['tier']}")
            else:
                _fail("record", "could not decode rig1: code or connection record")

            ver = subprocess.run([base_python, str(helper), target_arg, "Verify"], check=False)
            if ver.returncode == 0:
                _ok("endpoint", "TCP, HTTP, MCP inventory and hostname verified")
            else:
                _fail("endpoint", "endpoint verification failed; see output above")

            if rec_obj:
                expected_url = f"http://{rec_obj['host']}:{rec_obj['port']}/mcp"
                checks = [
                    ("cursor-entry", Path.home() / ".cursor" / "mcp.json", "mcpServers", "url"),
                    ("gemini-entry", Path.home() / ".gemini" / "settings.json", "mcpServers", "httpUrl"),
                    (
                        "vscode-entry",
                        Path.home() / "Library" / "Application Support" / "Code" / "User" / "mcp.json",
                        "servers",
                        "url",
                    ),
                ]
                for step_name, cfg_path, root_key, field_name in checks:
                    if not cfg_path.is_file():
                        continue
                    cfg = _read_json(cfg_path)
                    if not cfg:
                        _fail(step_name, f"cannot parse {cfg_path}")
                        continue
                    entry = (cfg.get(root_key) or {}).get("rig-gateway")
                    if not isinstance(entry, dict):
                        continue
                    actual = str(entry.get(field_name) or "")
                    if actual == expected_url:
                        _ok(step_name, f"rig-gateway points at {actual}")
                    else:
                        _fail(step_name, f"rig-gateway points at {actual!r} in {cfg_path}, expected {expected_url!r}")
    else:
        if not dep:
            _fail("deployment", "no rig-gateway deployment found; run ./setup-host.command first")
        else:
            print("=== rig-gateway macOS host doctor ===")
            print(f"root      : {dep['root']}")
            print(f"version   : {dep['version']}")
            print(f"profile   : {dep['profile']}")
            print(f"endpoint  : http://{dep['bind_ip']}:{dep['port']}/mcp")
            if dep["profile"] == MOBILE_SAFE_PROFILE:
                print(f"config    : {dep['mobile_config']}")
                print(f"audit     : {dep['audit_log'] or default_audit_log_path()}")
            else:
                print(f"tier      : {dep['tier']}")
                print(f"sandbox   : {dep['sandbox_root'] or '(unset)'}")

            plist_path = dep["plist_path"]
            loaded, lstate = launchd_is_loaded()
            if plist_path.is_file() and loaded:
                _ok("launchd", f"{LAUNCHD_LABEL} ({lstate}) at {plist_path}")
            elif plist_path.is_file():
                _warn("launchd", f"plist exists at {plist_path} but job is not loaded in launchctl")
            else:
                _fail("launchd", f"no LaunchAgent plist at {plist_path}")

            if is_tcp_listening(dep["bind_ip"], dep["port"]):
                _ok("listener", f"{dep['bind_ip']}:{dep['port']} is listening")
            else:
                _fail("listener", f"{dep['bind_ip']}:{dep['port']} is not listening")

            if dep["bind_ip"].startswith("127."):
                _ok("network", "loopback bind (127.0.0.1); no macOS firewall rule changes required")
            else:
                _ok("network", f"bound to private/tailnet interface {dep['bind_ip']}")

            funnel = get_funnel_status()
            if funnel.get("active"):
                if dep["profile"] != MOBILE_SAFE_PROFILE:
                    _fail("funnel", "Tailscale Funnel is active on a non-mobile-safe profile!")
                elif funnel.get("mcp_only"):
                    _ok("funnel", f"Tailscale Funnel restricts public proxy paths to {funnel.get('paths')}")
                else:
                    _warn("funnel", f"Tailscale Funnel exposes non-/mcp paths: {funnel.get('paths')}")

            code, health = _http_get_json(f"http://{dep['bind_ip']}:{dep['port']}/healthz")
            if code == 200 and isinstance(health, dict):
                _ok("healthz", f"HTTP 200 (profile={health.get('profile', dep['profile'])})")
            else:
                _warn("healthz", f"HTTP {code or 'unreachable'} from /healthz")

            venv_py = dep["root"] / ".venv" / "bin" / "python"
            py_exe = str(venv_py) if venv_py.is_file() else base_python
            verifier = dep["root"] / "skills" / "rig-remote-ops" / "scripts" / "verify_endpoint.py"
            if not verifier.is_file():
                verifier = REPO_ROOT / "skills" / "rig-remote-ops" / "scripts" / "verify_endpoint.py"

            if dep["profile"] == MOBILE_SAFE_PROFILE:
                mcfg = _read_json(Path(dep["mobile_config"])) if dep["mobile_config"] else None
                token = str((mcfg or {}).get("bearer_token") or os.environ.get("RIG_BEARER_TOKEN") or "")
                if len(token) < 32:
                    _fail("mcp", "mobile-safe bearer_token missing or <32 chars in mobile-safe.json")
                else:
                    env = {**os.environ, "RIG_BEARER_TOKEN": token}
                    res = subprocess.run(
                        [
                            py_exe,
                            str(verifier),
                            "--host",
                            dep["bind_ip"],
                            "--port",
                            str(dep["port"]),
                            "--profile",
                            "mobile-safe",
                            "--auth",
                            "required",
                            "--expect-hostname",
                            socket.gethostname(),
                            "--timeout",
                            "8",
                            "--connect-attempts",
                            "2",
                        ],
                        env=env,
                        check=False,
                    )
                    if res.returncode == 0:
                        _ok("mcp", "401 unauthenticated gate, authenticated MCP handshake, 5-tool allowlist, and hostname verified")
                    else:
                        _fail("mcp", "mobile-safe MCP verification failed; see output above")
            else:
                res = subprocess.run(
                    [
                        py_exe,
                        str(verifier),
                        "--host",
                        dep["bind_ip"],
                        "--port",
                        str(dep["port"]),
                        "--auth",
                        "none",
                        "--tier",
                        str(dep["tier"]),
                        "--expect-hostname",
                        socket.gethostname(),
                        "--timeout",
                        "8",
                        "--connect-attempts",
                        "2",
                    ],
                    check=False,
                )
                if res.returncode == 0:
                    _ok("mcp", "MCP handshake, tool inventory and hostname verified")
                else:
                    _fail("mcp", "MCP verification failed; see output above")

            log_dir = dep["root"] / "startup-logs"
            if log_dir.is_dir():
                logs = sorted(log_dir.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)[:3]
                for lf in logs:
                    print(f"       log: {lf.name} ({lf.stat().st_size} bytes)")
            else:
                print("       logs: none yet")

    print()
    if failures == 0:
        print("RESULT: OK")
        return 0
    print(f"RESULT: {failures} check(s) failed")
    return 1


def run_panel(*, explicit_root: str = "", inspect_only: bool = False) -> int:
    dep = find_deployment(explicit_root)
    ts = get_tailscale_status()
    funnel = get_funnel_status()
    loaded, lstate = launchd_is_loaded()

    if dep:
        endpoint = f"http://{dep['bind_ip']}:{dep['port']}/mcp"
        listening = is_tcp_listening(dep["bind_ip"], dep["port"])
        rec_file = dep["root"] / "rig-connection.json"
        code = None
        if dep["profile"] == STANDARD_PROFILE and rec_file.is_file():
            import setup_connection

            rec_data = _read_json(rec_file)
            if rec_data:
                code = setup_connection.encode_record(rec_data)
        summary = {
            "deployed": True,
            "endpoint": endpoint,
            "profile": dep["profile"],
            "tier": dep["tier"],
            "version": dep["version"],
            "listening": listening,
            "launchd": lstate if loaded else "not loaded",
            "tailscale": ts["backend_state"],
            "funnel_active": bool(funnel.get("active")),
            "funnel_paths": funnel.get("paths", []),
            "code_available": bool(code),
        }
    else:
        code = None
        summary = {
            "deployed": False,
            "endpoint": "",
            "profile": None,
            "tier": None,
            "version": __version__,
            "listening": False,
            "launchd": "not deployed",
            "tailscale": ts["backend_state"],
            "funnel_active": bool(funnel.get("active")),
            "funnel_paths": funnel.get("paths", []),
            "code_available": False,
        }

    if inspect_only or not shutil.which("osascript") or not sys.stdin.isatty():
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    status_lines = [
        f"rig-gateway v{summary['version']} (macOS)",
        f"Endpoint : {summary['endpoint'] or '(not installed)'}",
        f"Profile  : {summary['profile'] or 'none'}"
        + (f" (Tier {summary['tier']})" if summary["profile"] == STANDARD_PROFILE else ""),
        f"Listener : {'Listening' if summary['listening'] else 'Stopped'}",
        f"Launchd  : {summary['launchd']}",
        f"Tailscale: {summary['tailscale']}",
        f"Funnel   : {'Active ' + str(summary['funnel_paths']) if summary['funnel_active'] else 'Off'}",
    ]
    dialog_text = "\n".join(status_lines)
    buttons = ["Close", "Copy MCP URL"]
    if code:
        buttons.insert(1, "Copy rig1: Code")
    elif dep and dep["plist_path"].is_file():
        buttons.insert(1, "Restart Agent")

    btn_list = ", ".join(f'"{b}"' for b in buttons)
    escaped_text = dialog_text.replace("\\", "\\\\").replace('"', '\\"')
    script = (
        f'display dialog "{escaped_text}" with title "rig-gateway Operator Panel" '
        f'buttons {{{btn_list}}} default button "{buttons[-1]}"'
    )
    proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, check=False)
    chosen = proc.stdout.strip()
    if "Copy MCP URL" in chosen and summary["endpoint"]:
        _clipboard_set(summary["endpoint"])
        print(f"Copied MCP URL to clipboard: {summary['endpoint']}")
    elif "Copy rig1: Code" in chosen and code:
        _clipboard_set(code)
        print("Copied rig1: connection code to clipboard.")
    elif "Restart Agent" in chosen and dep and dep["plist_path"].is_file():
        launchd_load(dep["plist_path"])
        print("Restarted LaunchAgent com.rig-gateway.agent.")
    return 0


def _normalize_cli_flags(argv: list[str]) -> list[str]:
    """Allow both PowerShell-style (-Action, -BindIp) and POSIX (--action, --bind-ip) flags."""
    aliases = {
        "-Action": "--action",
        "-Role": "--role",
        "-Root": "--root",
        "-BindIp": "--bind-ip",
        "-Port": "--port",
        "-Tier": "--tier",
        "-SandboxRoot": "--sandbox-root",
        "-AllowTier3": "--allow-tier3",
        "-Profile": "--profile",
        "-MobileConfig": "--mobile-config",
        "-Offline": "--offline",
        "-Force": "--force",
        "-RemoveFiles": "--remove-files",
        "-Record": "--record",
        "-ConnectCode": "--connect-code",
        "-Client": "--client",
        "-Inspect": "--inspect",
    }
    return [aliases.get(token, token) for token in argv]


def cmd_host(argv: list[str], base_python: str) -> int:
    ap = argparse.ArgumentParser(prog="setup-host.command")
    ap.add_argument(
        "positional_action",
        nargs="?",
        default="",
        help="Install (default), Upgrade, Status, Export, Doctor, Funnel, or Uninstall",
    )
    ap.add_argument("--action", default="")
    ap.add_argument("--root", default="")
    ap.add_argument("--bind-ip", default="")
    ap.add_argument("--tailnet", action="store_true", help="bind to this Mac's Tailscale IPv4 instead of 127.0.0.1")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--tier", type=int, choices=(0, 1, 2, 3), default=0)
    ap.add_argument("--sandbox-root", default="")
    ap.add_argument("--allow-tier3", action="store_true")
    ap.add_argument("--profile", choices=(STANDARD_PROFILE, MOBILE_SAFE_PROFILE), default="")
    ap.add_argument("--mobile-config", default="")
    ap.add_argument("--read-root", action="append", default=[], help="allowed read directory for mobile-safe (repeatable)")
    ap.add_argument("--approve-repo", action="append", default=[], help="alias=/abs/path for mobile-safe run_checks")
    ap.add_argument("--public-url", default="", help="external HTTPS base URL (e.g. https://node.tailnet.ts.net)")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--remove-files", action="store_true")
    ap.add_argument("--record", default="")
    ap.add_argument("--funnel-off", action="store_true")
    ap.add_argument("--funnel-status", action="store_true")
    ap.add_argument("--with-oauth-discovery", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(_normalize_cli_flags(argv))

    raw_action = (args.action or args.positional_action or "Install").strip()
    action_map = {a.lower(): a for a in ("Install", "Upgrade", "Status", "Export", "Doctor", "Funnel", "Uninstall")}
    if raw_action.lower() not in action_map:
        raise SystemExit(
            f"Unsupported Host action {raw_action!r}. Choose Install, Upgrade, Status, Export, Doctor, Funnel, or Uninstall."
        )
    action = action_map[raw_action.lower()]

    if action == "Status":
        return host_status_cmd(args.root)
    if action == "Doctor":
        return run_doctor(role="Host", explicit_root=args.root, base_python=base_python)
    if action == "Funnel":
        fmode = "off" if args.funnel_off else ("status" if args.funnel_status else "enable")
        return host_funnel_cmd(
            explicit_root=args.root,
            mode=fmode,
            with_oauth_discovery=args.with_oauth_discovery,
            dry_run=args.dry_run,
        )

    existing = find_deployment(args.root)

    if action == "Export":
        if not existing:
            raise SystemExit("No macOS deployment found to export. Run ./setup-host.command Install first.")
        venv_py = existing["root"] / ".venv" / "bin" / "python"
        py_exe = str(venv_py) if venv_py.is_file() else base_python
        target_record = Path(args.record) if args.record else (existing["root"] / "rig-connection.json")
        mcfg = _read_json(Path(existing["mobile_config"])) if existing["mobile_config"] else None
        code = _verify_live_deployment(
            py_exe,
            existing["root"],
            bind_ip=existing["bind_ip"],
            port=existing["port"],
            profile=existing["profile"],
            tier=existing["tier"],
            record_path=target_record,
            mobile_cfg_data=mcfg,
        )
        if existing["profile"] == MOBILE_SAFE_PROFILE:
            ts = get_tailscale_status()
            pub_url = (
                ((mcfg or {}).get("oauth") or {}).get("public_base_url")
                or (f"https://{ts['dns_name']}/mcp" if ts.get("dns_name") else f"http://{existing['bind_ip']}:{existing['port']}/mcp")
            )
            cid = ((mcfg or {}).get("oauth") or {}).get("client_id", "(env)")
            print("profile     : mobile-safe (verified 401 + 5-tool allowlist)")
            print(f"mcp_url     : {pub_url}")
            print(f"client_id   : {cid}")
            print(f"secrets     : {existing['mobile_config']} (chmod 600)")
        else:
            copied = _clipboard_set(code or "")
            suffix = " (copied to clipboard)" if copied else ""
            print(f"record      : {target_record}")
            print(f"connection  : {code}{suffix}")
            print(f'client      : ./setup-client.command --connect-code "{code}"')
        return 0

    if action == "Uninstall":
        plist_file = launchd_plist_path()
        if plist_file.is_file():
            if not _plist_is_ours(plist_file) and not args.force:
                raise SystemExit(f"{plist_file} was not created by rig-gateway; pass --force to remove it.")
            launchd_unload(plist_file)
            plist_file.unlink(missing_ok=True)
            print(f"Removed LaunchAgent: {plist_file}")
        if existing:
            stop_manifest_process(existing["port"], existing["bind_ip"])
            ptr = _read_json(pointer_path())
            if ptr and str(ptr.get("root") or "") == str(existing["root"]):
                pointer_path().unlink(missing_ok=True)
            if args.remove_files:
                for item in (".venv", "deployment.json", "startup-logs"):
                    p = existing["root"] / item
                    if p.is_dir():
                        shutil.rmtree(p, ignore_errors=True)
                    elif p.is_file():
                        p.unlink(missing_ok=True)
                print(f"Removed runtime files under {existing['root']} (kept sandbox, records, mobile-safe.json, and audit logs).")
            else:
                print(f"Deployment files kept under {existing['root']}.")
        else:
            print("No deployment manifest found; LaunchAgent cleanup complete.")
        return 0

    if action == "Upgrade" and not existing:
        raise SystemExit("No existing deployment found to upgrade. Run ./setup-host.command Install first.")

    # --- Install / Upgrade ---
    target_root = (
        existing["root"]
        if existing and not args.root
        else Path(args.root).expanduser().resolve()
        if args.root
        else REPO_ROOT
    )
    target_root.mkdir(parents=True, exist_ok=True)
    if target_root.resolve() != REPO_ROOT.resolve():
        for item in (
            "rig_gateway",
            "skills",
            "deploy",
            "docs",
            "pyproject.toml",
            "README.md",
            "README.en.md",
            "LICENSE",
            "setup-host.command",
            "setup-client.command",
            "open-panel.command",
            "doctor.command",
        ):
            src = REPO_ROOT / item
            dst = target_root / item
            if not src.exists():
                continue
            if src.is_dir():
                shutil.copytree(src, dst, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            else:
                shutil.copy2(src, dst)

    profile = args.profile or (existing["profile"] if existing else STANDARD_PROFILE)

    if args.bind_ip:
        bind_ip = args.bind_ip.strip()
    elif args.tailnet:
        ts = get_tailscale_status()
        if not ts.get("ipv4"):
            raise SystemExit("Tailscale IPv4 is unavailable; sign in to Tailscale or omit --tailnet to bind 127.0.0.1.")
        bind_ip = str(ts["ipv4"])
    elif existing and existing.get("bind_ip"):
        bind_ip = existing["bind_ip"]
    else:
        bind_ip = "127.0.0.1"

    port = args.port if args.port > 0 else (existing["port"] if existing and existing["port"] > 0 else 8099)

    if profile == MOBILE_SAFE_PROFILE:
        if args.tier in (2, 3) or args.allow_tier3:
            raise SystemExit("Refusing install: --profile mobile-safe forbids --tier 2/3 and --allow-tier3.")
        if bind_ip in ("0.0.0.0", "::"):
            raise SystemExit("Refusing install: --profile mobile-safe must not bind 0.0.0.0/::; use 127.0.0.1.")
        tier = 0
        sandbox_root = ""
        cfg_path = Path(args.mobile_config).expanduser().resolve() if args.mobile_config else None
        mobile_cfg_file, mobile_cfg_data = ensure_mobile_safe_config_file(
            target_root,
            config_path=cfg_path,
            read_roots=args.read_root,
            approve_repos=args.approve_repo,
            public_url=args.public_url,
        )
        audit_log = str(mobile_cfg_data.get("audit_log") or default_audit_log_path())
    else:
        tier = args.tier if args.tier > 0 else (existing["tier"] if existing and existing["tier"] > 0 else 1)
        recorded_sb = existing["sandbox_root"] if existing else ""
        if args.sandbox_root:
            sb_path = Path(args.sandbox_root).expanduser()
            if not sb_path.is_absolute():
                raise SystemExit("--sandbox-root must be an absolute path.")
            sandbox_root = str(sb_path)
        elif tier >= 2:
            if existing and existing["tier"] >= 2 and recorded_sb and Path(recorded_sb).is_absolute():
                sandbox_root = recorded_sb
            else:
                raise SystemExit(
                    "Tier 2/3 requires --sandbox-root <abs-path>; refusing to use the installation directory as a sandbox."
                )
        else:
            sandbox_root = recorded_sb or str(target_root / "sandbox")

        tier3_ok = args.allow_tier3 or bool(existing and existing["tier"] == 3)
        if tier == 3 and not tier3_ok:
            raise SystemExit("Tier 3 requires --allow-tier3.")
        if tier >= 2:
            Path(sandbox_root).mkdir(parents=True, exist_ok=True)
        mobile_cfg_file = None
        mobile_cfg_data = None
        audit_log = ""

    plist_file = launchd_plist_path()
    if plist_file.is_file() and not _plist_is_ours(plist_file) and not args.force:
        raise SystemExit(f"Existing {plist_file} was not created by rig-gateway; pass --force to replace it.")

    # Stop previous managed instance before rebuilding or rebinding.
    if plist_file.is_file():
        launchd_unload(plist_file)
    if existing and existing["port"] > 0:
        stop_manifest_process(existing["port"], existing["bind_ip"])
    stop_manifest_process(port, bind_ip)

    if is_tcp_listening(bind_ip, port, timeout=0.4):
        raise SystemExit(f"Port {port} on {bind_ip} is already held by another process. Pick another --port.")

    extras = "all" if (profile == STANDARD_PROFILE and tier >= 2) else "mcp"
    venv_py = ensure_virtualenv(base_python, target_root, extras=extras, offline=args.offline)

    plist_payload = build_launchagent_plist(
        root=target_root,
        bind_ip=bind_ip,
        port=port,
        profile=profile,
        tier=tier,
        sandbox_root=sandbox_root,
        allow_tier3=(tier == 3),
        mobile_config=str(mobile_cfg_file) if mobile_cfg_file else "",
        audit_log=audit_log,
    )
    plist_file.parent.mkdir(parents=True, exist_ok=True)
    plist_file.write_bytes(plistlib.dumps(plist_payload))
    print(f"Registered LaunchAgent: {plist_file}")

    launchd_load(plist_file)
    if not wait_for_listener(bind_ip, port, seconds=45):
        raise SystemExit(
            f"Gateway did not listen on {bind_ip}:{port} within 45s. Run ./doctor.command to inspect startup-logs."
        )

    record_path = Path(args.record).expanduser().resolve() if args.record else (target_root / "rig-connection.json")
    code = _verify_live_deployment(
        str(venv_py),
        target_root,
        bind_ip=bind_ip,
        port=port,
        profile=profile,
        tier=tier,
        record_path=record_path,
        mobile_cfg_data=mobile_cfg_data,
    )

    now_iso = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())
    installed_at = (
        str(existing["manifest"].get("installed_at"))
        if existing and existing.get("manifest") and existing["manifest"].get("installed_at")
        else now_iso
    )
    manifest_data: dict[str, Any] = {
        "schema": 1,
        "platform": "darwin",
        "version": __version__,
        "root": str(target_root),
        "profile": profile,
        "bind_ip": bind_ip,
        "port": port,
        "tier": tier,
        "sandbox_root": sandbox_root,
        "mobile_config": str(mobile_cfg_file) if mobile_cfg_file else None,
        "audit_log": audit_log or None,
        "autostart_mode": "launchd",
        "task_name": LAUNCHD_LABEL,
        "plist_path": str(plist_file),
        "installed_at": installed_at,
        "updated_at": now_iso,
        "python": str(venv_py),
        "record": str(record_path) if profile == STANDARD_PROFILE else None,
    }
    _atomic_write_json(target_root / "deployment.json", manifest_data)
    _atomic_write_json(
        pointer_path(),
        {
            "schema": 1,
            "root": str(target_root),
            "task_name": LAUNCHD_LABEL,
            "updated_at": now_iso,
        },
    )

    print()
    if profile == MOBILE_SAFE_PROFILE:
        oauth_info = (mobile_cfg_data or {}).get("oauth") or {}
        print(f"Verified http://{bind_ip}:{port}/mcp (profile=mobile-safe, launchd).")
        print(f"Config      : {mobile_cfg_file} (0600)")
        print(f"Audit JSONL : {audit_log}")
        print(f"Client ID   : {oauth_info.get('client_id')}")
        print("Funnel      : ./setup-host.command Funnel")
        print("Diagnose    : ./doctor.command")
    else:
        copied = _clipboard_set(code or "")
        suffix = " (copied to clipboard)" if copied else ""
        print(f"Verified http://{bind_ip}:{port}/mcp (Tier {tier}, launchd).")
        print(f"Record      : {record_path}")
        if code:
            print(f"Connection  : {code}{suffix}")
            print(f'Client      : ./setup-client.command --connect-code "{code}"')
        print("Panel       : ./open-panel.command")
        print("Diagnose    : ./doctor.command")
    return 0


def cmd_client(argv: list[str], base_python: str) -> int:
    ap = argparse.ArgumentParser(prog="setup-client.command")
    ap.add_argument("positional_action", nargs="?", default="Connect")
    ap.add_argument("--action", default="")
    ap.add_argument("--client", choices=("Codex", "Claude", "Cursor", "Gemini", "VSCode", "Generic"), default="")
    ap.add_argument("--connect-code", default="")
    ap.add_argument("--record", default="")
    args = ap.parse_args(_normalize_cli_flags(argv))

    action = (args.action or args.positional_action or "Connect").strip()
    if action.lower() == "doctor":
        return run_doctor(
            role="Client",
            record=args.record,
            connect_code=args.connect_code,
            base_python=base_python,
        )
    if action.lower() != "connect":
        raise SystemExit(f"Unsupported Client action {action!r}; expected Connect or Doctor.")

    record_arg = args.connect_code.strip() or args.record.strip()
    if not record_arg:
        clip = _clipboard_get_rig1()
        sibling = REPO_ROOT / "rig-connection.json"
        default_val = clip or (str(sibling) if sibling.is_file() else "")
        if not sys.stdin.isatty():
            if not default_val:
                raise SystemExit("Pass --connect-code <rig1:...> or --record <path/to/rig-connection.json>.")
            record_arg = default_val
        else:
            prompt = (
                "Paste rig1: code or path, or press Enter to use clipboard rig1: code: "
                if clip
                else f"Paste rig1: code or path [{default_val}]: "
                if default_val
                else "Paste rig1: connection code or path to rig-connection.json: "
            )
            entered = input(prompt).strip().strip("\"'").strip()
            record_arg = entered or default_val
            if not record_arg:
                raise SystemExit("A rig1: connection code or rig-connection.json path is required.")

    client_name = args.client
    if not client_name:
        if not sys.stdin.isatty():
            client_name = "Generic"
        else:
            choice = input(
                "MCP client: 1 Codex, 2 Claude Code, 3 Cursor, 4 Gemini CLI, 5 VS Code, 6 Generic JSON [default 6]: "
            ).strip()
            mapping = {
                "": "Generic",
                "1": "Codex",
                "2": "Claude",
                "3": "Cursor",
                "4": "Gemini",
                "5": "VSCode",
                "6": "Generic",
            }
            if choice not in mapping:
                raise SystemExit("Choose 1 (Codex), 2 (Claude), 3 (Cursor), 4 (Gemini), 5 (VSCode), or 6 (Generic).")
            client_name = mapping[choice]

    helper = REPO_ROOT / "skills" / "rig-remote-ops" / "scripts" / "setup_connection.py"
    return subprocess.run([base_python, str(helper), record_arg, client_name], check=False).returncode


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw:
        raise SystemExit("Usage: macos_ops.py <host|client|doctor|panel> [options]")
    entry, rest = raw[0], raw[1:]
    base_py = sys.executable
    if entry == "host":
        return cmd_host(rest, base_py)
    if entry == "client":
        return cmd_client(rest, base_py)
    if entry == "doctor":
        ap = argparse.ArgumentParser(prog="doctor.command")
        ap.add_argument("--role", choices=("Host", "Client"), default="Host")
        ap.add_argument("--root", default="")
        ap.add_argument("--record", default="")
        ap.add_argument("--connect-code", default="")
        parsed = ap.parse_args(_normalize_cli_flags(rest))
        role = "Client" if (parsed.connect_code and "--role" not in _normalize_cli_flags(rest)) else parsed.role
        return run_doctor(
            role=role,
            explicit_root=parsed.root,
            record=parsed.record,
            connect_code=parsed.connect_code,
            base_python=base_py,
        )
    if entry == "panel":
        ap = argparse.ArgumentParser(prog="open-panel.command")
        ap.add_argument("--root", default="")
        ap.add_argument("--inspect", action="store_true")
        ap.add_argument("--describe", action="store_true")
        parsed = ap.parse_args(_normalize_cli_flags(rest))
        return run_panel(explicit_root=parsed.root, inspect_only=(parsed.inspect or parsed.describe))
    raise SystemExit(f"Unknown entry {entry!r}")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
