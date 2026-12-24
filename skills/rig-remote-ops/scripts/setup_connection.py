"""Write a verified host handoff or register its endpoint on a Windows client."""
import argparse
import asyncio
import base64
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import subprocess
import sys
import tempfile

from repair_codex import (RepairError, RIG_GATEWAY_TOOLS, RIG_TIER2_TOOLS, RIG_TIER3_TOOLS,
                          check_endpoint, codex_connection, inspect_policy, repair, write_url)

CODE_PREFIX = "rig1:"
PRIVATE_NETWORKS = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("100.64.0.0/10"),
    ipaddress.IPv4Network("169.254.0.0/16"),
)


def encode_record(record):
    """A single copyable line; the JSON file remains the durable form."""
    raw = json.dumps(record, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return CODE_PREFIX + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _clean_token(text):
    if not isinstance(text, str):
        return text
    cleaned = text.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ("'", '"'):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def decode_record(text):
    cleaned = _clean_token(text)
    if not isinstance(cleaned, str) or not cleaned.startswith(CODE_PREFIX):
        return None
    payload = cleaned[len(CODE_PREFIX):]
    payload += "=" * (-len(payload) % 4)
    try:
        record = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")).decode("utf-8"))
    except Exception as exc:  # binascii.Error and UnicodeDecodeError are not one family
        raise ValueError("Invalid rig1: connection code.") from exc
    if not isinstance(record, dict):
        raise ValueError("Invalid rig1: connection code.")
    return record


def load_record(value):
    record = decode_record(value)
    if record is not None:
        return record
    target = Path(_clean_token(value) if isinstance(value, str) else value)
    return json.loads(target.read_text(encoding="utf-8-sig"))


def settings(record):
    host = ipaddress.IPv4Address(record["host"])
    if not (host.is_loopback or any(host in network for network in PRIVATE_NETWORKS)):
        raise ValueError("Expected a private IPv4 address (LAN, Tailscale, or loopback).")
    port, tier, name = record["port"], record["tier"], record["hostname"]
    if type(port) is not int or not 1 <= port <= 65535 or type(tier) is not int or tier not in (1, 2, 3):
        raise ValueError("Invalid deployment port or tier.")
    if not isinstance(name, str) or not re.fullmatch(r"[\w.-]{1,253}", name):
        raise ValueError("Invalid Windows hostname.")
    return argparse.Namespace(host=host, port=port, tier=tier, expect_hostname=name, codex_entry="rig-gateway")


def reinstall_port(record, host, hostname):
    prior = settings(record)
    if str(prior.host) != host or prior.expect_hostname.casefold() != hostname.casefold():
        raise ValueError("The saved record belongs to a different host. Select the intended -Record.")
    if prior.tier != 1:
        raise ValueError("The recorded higher-tier task is missing. Restore its original deployment.")
    if prior.port < 1024:
        raise ValueError("The recorded port is outside the one-click host installation range.")
    return prior.port


def inventory(args):
    return (RIG_GATEWAY_TOOLS, RIG_TIER2_TOOLS, RIG_TIER3_TOOLS)[args.tier - 1].split(",")


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as tmp:
        tmp.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def export_record(path, args):
    policy = inspect_policy(args, inventory(args))
    sandbox = policy["sandbox_root"]
    if not policy["writes_confined_to_root"]:
        if args.tier != 1 or sandbox != "(unset -- all writes will be refused)":
            raise ValueError("Unexpected deployment sandbox policy.")
        sandbox = "unset"
    elif not (PureWindowsPath(sandbox).is_absolute() or PurePosixPath(sandbox).is_absolute()):
        raise ValueError("Expected an absolute sandbox path.")
    record = dict(host=str(args.host), port=args.port, tier=args.tier, hostname=args.expect_hostname, sandbox=sandbox)
    _atomic_write_json(path, record)


def _merge_json_mcp_entry(config_path: Path, root_key: str, entry_name: str, entry_value: dict) -> Path:
    data: dict = {}
    if config_path.exists():
        raw = config_path.read_text(encoding="utf-8-sig").strip()
        if raw:
            loaded = json.loads(raw)
            if not isinstance(loaded, dict):
                raise ValueError(f"Expected a JSON object in {config_path}.")
            data = loaded
    container = data.get(root_key)
    if container is None:
        container = {}
    elif not isinstance(container, dict):
        raise ValueError(f"Expected '{root_key}' in {config_path} to be a JSON object.")
    existing = container.get(entry_name)
    merged_entry = dict(existing) if isinstance(existing, dict) else {}
    merged_entry.update(entry_value)
    container[entry_name] = merged_entry
    data[root_key] = container
    _atomic_write_json(config_path, data)
    verified = json.loads(config_path.read_text(encoding="utf-8"))
    if verified.get(root_key, {}).get(entry_name) != merged_entry:
        raise ValueError(f"Read-back verification failed for {config_path}.")
    return config_path


def connect_cursor(args, url, home: Path | None = None):
    base = home or Path(os.environ.get("RIG_CURSOR_HOME") or Path.home() / ".cursor")
    target = _merge_json_mcp_entry(base / "mcp.json", "mcpServers", args.codex_entry, {"type": "http", "url": url})
    print(f"Cursor MCP configuration updated and verified at {target} ({url}).")


def connect_gemini(args, url, home: Path | None = None):
    base = home or Path(os.environ.get("RIG_GEMINI_HOME") or Path.home() / ".gemini")
    target = _merge_json_mcp_entry(base / "settings.json", "mcpServers", args.codex_entry, {"httpUrl": url})
    print(f"Gemini CLI MCP configuration updated and verified at {target} ({url}).")


def connect_vscode(args, url, config_dir: Path | None = None):
    if config_dir is not None:
        base = config_dir
    elif os.environ.get("RIG_VSCODE_USER_DIR"):
        base = Path(os.environ["RIG_VSCODE_USER_DIR"])
    elif os.name == "nt" and os.environ.get("APPDATA"):
        base = Path(os.environ["APPDATA"]) / "Code" / "User"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "Code" / "User"
    else:
        base = Path.home() / ".config" / "Code" / "User"
    target = _merge_json_mcp_entry(base / "mcp.json", "servers", args.codex_entry, {"type": "http", "url": url})
    print(f"VS Code MCP configuration updated and verified at {target} ({url}).")


async def connect_codex(args, url):
    async with codex_connection() as rpc:
        state = await rpc("config/read", {"cwd": str(Path.cwd()), "includeLayers": True})
        if args.codex_entry not in state["config"].get("mcp_servers", {}):
            layers = [layer for layer in state["layers"] if layer["name"]["type"] == "user"
                      and not layer["name"].get("profile") and not layer.get("disabledReason")]
            if len(layers) != 1 or args.codex_entry in layers[0]["config"].get("mcp_servers", {}):
                raise RepairError("Cannot identify an available user entry.")
            result = await write_url(rpc, layers[0], "mcp_servers.rig-gateway.url", url)
            if result["status"] != "ok":
                raise RepairError("Codex registration was overridden.")
    await repair(args)


def connect_claude(args, url):
    exe = shutil.which("claude")
    if not exe:
        raise ValueError("Claude Code is missing from PATH.")
    def cli(*argv):
        return subprocess.run([exe, "mcp", *argv], capture_output=True, timeout=90,
                              encoding="utf-8", errors="replace")
    info = cli("get", args.codex_entry)
    if info.returncode and re.search(r"No MCP server (?:found|named)", info.stdout + info.stderr):
        if cli("add", "--scope", "user", "--transport", "http", args.codex_entry, url).returncode:
            raise ValueError("Claude Code could not create the user entry.")
        info = cli("get", args.codex_entry)
    elif not info.returncode and not re.search(r"(?m)^\s*URL:\s*" + re.escape(url) + r"\s*$", info.stdout):
        # Update an existing user entry when the host port changed deliberately.
        cli("remove", "--scope", "user", args.codex_entry)
        if cli("add", "--scope", "user", "--transport", "http", args.codex_entry, url).returncode == 0:
            info = cli("get", args.codex_entry)
    if (info.returncode or not re.search(r"(?m)^\s*URL:\s*" + re.escape(url) + r"\s*$", info.stdout)
            or not re.search(r"(?im)^\s*Status:.*\bConnected\b", info.stdout)):
        raise ValueError("Claude Code did not confirm a connected entry at this URL. Check 'claude mcp get rig-gateway'.")
    print("Claude Code confirmed Connected at the verified URL.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("record", help="rig-connection.json path or rig1: connection code")
    commands = parser.add_subparsers(dest="mode", required=True)
    export = commands.add_parser("export")
    export.add_argument("host")
    export.add_argument("port", type=int)
    export.add_argument("tier", type=int)
    export.add_argument("hostname")
    saved = commands.add_parser("saved-port")
    saved.add_argument("host")
    saved.add_argument("hostname")
    commands.add_parser("Show")
    commands.add_parser("Verify")
    commands.add_parser("Generic")
    commands.add_parser("code")
    commands.add_parser("Codex")
    commands.add_parser("Claude")
    commands.add_parser("Cursor")
    commands.add_parser("Gemini")
    commands.add_parser("VSCode")
    options = parser.parse_args()
    if options.mode == "export":
        export_record(Path(options.record), settings(vars(options)))
        return
    record = load_record(options.record)
    if options.mode == "saved-port":
        print(reinstall_port(record, options.host, options.hostname))
        return
    if options.mode == "Show":
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return
    if options.mode == "code":
        print(encode_record(record))
        return
    args = settings(record)
    args.expect_sandbox = record["sandbox"]
    check_endpoint(args, inventory(args))
    url = f"http://{args.host}:{args.port}/mcp"
    if options.mode == "Verify":
        print("Endpoint verified.")
        return
    if options.mode == "Generic":
        config = {"mcpServers": {"rig-gateway": {"type": "http", "url": url}}}
        print("Add this entry in the MCP client's configuration:")
        print(json.dumps(config, ensure_ascii=False, indent=2))
        return
    if options.mode == "Codex":
        asyncio.run(connect_codex(args, url))
    elif options.mode == "Claude":
        connect_claude(args, url)
    elif options.mode == "Cursor":
        connect_cursor(args, url)
    elif options.mode == "Gemini":
        connect_gemini(args, url)
    else:
        connect_vscode(args, url)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, TypeError, RepairError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"Setup failed: {exc}")
