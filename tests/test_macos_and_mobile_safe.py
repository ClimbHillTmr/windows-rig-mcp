"""Cross-platform macOS adaptation & mobile-safe security profile unit tests.

Covers:
  1. macOS anti-PID-reuse ``ps -p <pid> -o lstart=`` timestamp parsing and probe fallback.
  2. ``--profile mobile-safe`` fail-closed startup validation, exact 5-tool allowlist,
     and refusal of Tier 2 / Tier 3 tools.
  3. Unauthenticated HTTP 401 rejection, static Bearer authentication, and full
     Gemini Custom Connector OAuth 2.1 (Authorization Code + PKCE S256, non-rotating
     Refresh Token, Client Credentials, redirect URI allowlist, and Host header guard).
  4. Tool-level path traversal, symlink escape, non-whitelisted command/flag injection,
     and SHA-256 script tampering interception.
  5. Mandatory JSONL audit logging (timestamp, tool, args_summary, subject, exit_code)
     and fail-closed refusal when the audit log cannot be written.
  6. macOS `.command` launchers, LaunchAgent plist generation, and Funnel fail-closed checks.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
MACOS_DIR = ROOT / "deploy" / "macos"
if str(MACOS_DIR) not in sys.path:
    sys.path.insert(0, str(MACOS_DIR))

from rig_gateway import mobile_safe, runtime, server  # noqa: E402
from rig_gateway.mobile_safe import (  # noqa: E402
    DEFAULT_GEMINI_REDIRECT_PREFIXES,
    MOBILE_SAFE_TOOL_NAMES,
    ApprovedScript,
    AuditLogger,
    MobileSafeConfig,
    OAuthConfig,
    build_mobile_safe_http_app,
)

BEARER_SECRET = "b" * 40
OAUTH_CLIENT_ID = "rig-gemini-client-01"
OAUTH_CLIENT_SECRET = "s" * 32
OAUTH_APPROVAL_CODE = "approve-orange-12345"
GEMINI_REDIRECT_URI = DEFAULT_GEMINI_REDIRECT_PREFIXES[0] + "user_bound_custom_mcp_test"
TEST_FUNNEL_HOST = "orange-node.ts.net"
TEST_FUNNEL_BASE = "https" + "://" + TEST_FUNNEL_HOST


def _pkce_pair() -> tuple[str, str]:
    verifier = "v" * 64
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .decode("ascii")
        .rstrip("=")
    )
    return verifier, challenge


def _parse_mcp_payload(resp) -> dict:
    raw = resp.text.strip()
    lines = raw.splitlines()
    if any(line.startswith("data:") for line in lines):
        for line in lines:
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
    return json.loads(raw)


# --------------------------------------------------------------------------- 1. macOS runtime probe

class TestDarwinPsLstartProbe:
    def test_parse_ps_lstart_handles_single_and_double_digit_days(self):
        t1 = runtime.parse_ps_lstart("Wed Dec 23 23:13:05 2026", utc=True)
        t2 = runtime.parse_ps_lstart("Thu Dec  3 09:05:01 2026\n", utc=True)
        assert isinstance(t1, float) and t1 > 1_700_000_000
        assert isinstance(t2, float) and t2 < t1
        assert runtime.parse_ps_lstart("", utc=True) is None
        assert runtime.parse_ps_lstart("not a date", utc=True) is None

    def test_darwin_pid_probe_parses_ps_output_and_detects_dead_pid(self):
        fake_ok = subprocess.CompletedProcess(
            args=["ps"], returncode=0, stdout="Wed Dec 23 23:13:05 2026\n", stderr=""
        )
        with mock.patch("rig_gateway.runtime.subprocess.run", return_value=fake_ok) as run_mock:
            alive, ct = runtime._darwin_pid_probe(12345)
        assert alive is True
        assert ct == runtime.parse_ps_lstart("Wed Dec 23 23:13:05 2026", utc=True)
        called_env = run_mock.call_args.kwargs["env"]
        assert called_env["LC_ALL"] == "C"
        assert called_env["TZ"] == "UTC"

        fake_dead = subprocess.CompletedProcess(args=["ps"], returncode=1, stdout="", stderr="")
        with (
            mock.patch("rig_gateway.runtime.subprocess.run", return_value=fake_dead),
            mock.patch("rig_gateway.runtime.os.kill", side_effect=ProcessLookupError),
        ):
            assert runtime._darwin_pid_probe(999999) == (False, None)

    def test_darwin_pid_probe_falls_back_cleanly_when_ps_is_sandbox_blocked(self):
        with (
            mock.patch("rig_gateway.runtime.subprocess.run", side_effect=PermissionError("sandbox")),
            mock.patch("rig_gateway.runtime.os.kill", return_value=None),
        ):
            assert runtime._darwin_pid_probe(os.getpid()) == (True, None)


# --------------------------------------------------------------------------- 2. mobile-safe inventory & startup gates

class TestMobileSafeStartupAndInventory:
    def test_mobile_safe_registers_only_whitelisted_5_tools(self, tmp_path: Path):
        cfg = MobileSafeConfig(
            allowed_read_roots=(str(tmp_path),),
            bearer_tokens={"bearer:test": BEARER_SECRET},
            audit_log_path=tmp_path / "audit.jsonl",
        )
        mcp_srv = server.build(False, False, profile="mobile-safe", mobile_config=cfg)
        names = tuple(sorted(t.name for t in asyncio.run(mcp_srv.list_tools())))
        assert names == MOBILE_SAFE_TOOL_NAMES
        forbidden = {
            "run_command",
            "write_file",
            "delete_path",
            "move_path",
            "make_directory",
            "transfer_in",
            "transfer_out",
            "list_directory",
            "list_processes",
            "capture_screen",
            "type_text",
            "press_keys",
        }
        assert forbidden.isdisjoint(names)

    def test_mobile_safe_forbids_tier2_and_tier3_even_with_env_set(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("RIG_ALLOW_TIER3", "1")
        cfg = MobileSafeConfig(
            bearer_tokens={"bearer:test": BEARER_SECRET},
            audit_log_path=tmp_path / "audit.jsonl",
        )
        with pytest.raises(ValueError, match="forbids"):
            server.build(True, False, profile="mobile-safe", mobile_config=cfg)
        with pytest.raises(ValueError, match="forbids"):
            server.build(False, True, profile="mobile-safe", mobile_config=cfg)

    def test_mobile_safe_fails_closed_without_auth_or_with_short_secrets(self, tmp_path: Path):
        no_auth = MobileSafeConfig(audit_log_path=tmp_path / "audit.jsonl")
        with pytest.raises(ValueError, match="requires authentication"):
            no_auth.validate_for_serve()

        short_bearer = MobileSafeConfig(
            bearer_tokens={"bearer:weak": "too-short"},
            audit_log_path=tmp_path / "audit.jsonl",
        )
        with pytest.raises(ValueError, match="at least 32 characters"):
            short_bearer.validate_for_serve()

        bad_sha = MobileSafeConfig(
            bearer_tokens={"bearer:ok": BEARER_SECRET},
            approved_scripts={
                "demo": ApprovedScript(name="demo", path=str(tmp_path / "s.py"), sha256="1234")
            },
            audit_log_path=tmp_path / "audit.jsonl",
        )
        with pytest.raises(ValueError, match="64-char hex"):
            bad_sha.validate_for_serve()


# --------------------------------------------------------------------------- 3. HTTP 401, Bearer & OAuth 2.1 E2E

@pytest.fixture
def mobile_http_env(tmp_path: Path):
    allowed_dir = tmp_path / "allowed_docs"
    allowed_dir.mkdir()
    (allowed_dir / "readme.txt").write_text("hello from Orange mobile-safe", encoding="utf-8")

    outside_dir = tmp_path / "outside_secrets"
    outside_dir.mkdir()
    (outside_dir / "id_rsa").write_text("PRIVATE KEY", encoding="utf-8")

    repo_dir = tmp_path / "sample_repo"
    repo_dir.mkdir()
    (repo_dir / "test_sample.py").write_text("def test_math():\n    assert 2 + 2 == 4\n", encoding="utf-8")

    script_file = tmp_path / "approved_job.py"
    script_bytes = b"import sys\nprint('APPROVED_OK', sys.argv[1:])\n"
    script_file.write_bytes(script_bytes)
    script_sha = hashlib.sha256(script_bytes).hexdigest()

    audit_path = tmp_path / "audit.jsonl"
    cfg = MobileSafeConfig(
        allowed_read_roots=(str(allowed_dir),),
        approved_repos={"sample": str(repo_dir)},
        approved_scripts={
            "diag": ApprovedScript(
                name="diag",
                path=str(script_file),
                sha256=script_sha,
                interpreter="python",
                allowed_args=("--summary",),
            )
        },
        bearer_tokens={"bearer:iphone": BEARER_SECRET},
        oauth=OAuthConfig(
            client_id=OAUTH_CLIENT_ID,
            client_secret=OAUTH_CLIENT_SECRET,
            approval_code=OAUTH_APPROVAL_CODE,
            public_base_url=TEST_FUNNEL_BASE,
        ),
        audit_log_path=audit_path,
    )
    audit = AuditLogger(audit_path)
    mcp_srv = server.build(False, False, profile="mobile-safe", mobile_config=cfg, audit_logger=audit)
    asgi_app = build_mobile_safe_http_app(mcp_srv, cfg, audit, host="127.0.0.1")
    return {
        "app": asgi_app,
        "cfg": cfg,
        "audit_path": audit_path,
        "allowed_dir": allowed_dir,
        "outside_dir": outside_dir,
        "repo_dir": repo_dir,
        "script_file": script_file,
    }


class TestMobileSafeHttpAuthAndOAuth:
    def test_unauthenticated_or_bad_token_returns_401_and_audits(self, mobile_http_env):
        init_rpc = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "probe", "version": "1"},
            },
        }
        local_base = "http" + "://127.0.0.1:8099"
        with TestClient(mobile_http_env["app"], base_url=local_base) as client:
            r_no_auth = client.post("/mcp", json=init_rpc)
            assert r_no_auth.status_code == 401
            assert "Bearer" in r_no_auth.headers.get("www-authenticate", "")

            r_bad = client.post(
                "/mcp",
                json=init_rpc,
                headers={"Authorization": "Bearer wrong-token-value"},
            )
            assert r_bad.status_code == 401

            # DNS-rebinding Host header guard rejects untrusted domains even with a valid token
            r_rebind = client.post(
                "/mcp",
                json=init_rpc,
                headers={
                    "Host": "attacker-rebind.invalid",
                    "Authorization": f"Bearer {BEARER_SECRET}",
                },
            )
            assert r_rebind.status_code == 421

            # Public /healthz does not leak username or filesystem paths when unauthenticated.
            r_health = client.get("/healthz")
            assert r_health.status_code == 200
            h_body = r_health.json()
            assert h_body["profile"] == "mobile-safe"
            assert h_body["auth_required"] is True
            assert "identity" not in h_body

        events = [
            json.loads(line)
            for line in mobile_http_env["audit_path"].read_text(encoding="utf-8").splitlines()
        ]
        assert len(events) >= 2
        assert all(e["exit_code"] == 401 and e["subject"] == "unauthenticated" for e in events[:2])

    def test_oauth21_pkce_gemini_connector_handshake_and_mcp_tool_call(self, mobile_http_env):
        verifier, challenge = _pkce_pair()
        untrusted_redir = "http" + "://198.51.100.10/cb"
        with TestClient(mobile_http_env["app"], base_url=TEST_FUNNEL_BASE) as client:
            # 1. Discovery metadata
            pr = client.get("/mcp/.well-known/oauth-protected-resource")
            assert pr.status_code == 200
            assert pr.json()["resource"] == TEST_FUNNEL_BASE + "/mcp"

            meta = client.get("/.well-known/oauth-authorization-server")
            assert meta.status_code == 200
            assert meta.json()["code_challenge_methods_supported"] == ["S256"]

            # 2. Disallowed redirect_uri and missing PKCE are rejected fail-closed
            bad_redir = client.get(
                "/mcp/oauth/authorize",
                params={
                    "client_id": OAUTH_CLIENT_ID,
                    "redirect_uri": untrusted_redir,
                    "response_type": "code",
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                },
            )
            assert bad_redir.status_code == 400

            no_pkce = client.get(
                "/mcp/oauth/authorize",
                params={
                    "client_id": OAUTH_CLIENT_ID,
                    "redirect_uri": GEMINI_REDIRECT_URI,
                    "response_type": "code",
                },
            )
            assert no_pkce.status_code == 400

            # 3. GET consent page + extract CSRF nonce
            consent = client.get(
                "/mcp/oauth/authorize",
                params={
                    "client_id": OAUTH_CLIENT_ID,
                    "redirect_uri": GEMINI_REDIRECT_URI,
                    "response_type": "code",
                    "scope": "mcp offline_access",
                    "state": "gemini-state-xyz",
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                },
            )
            assert consent.status_code == 200
            nonce_match = re.search(r'name="csrf_nonce" value="([^"]+)"', consent.text)
            assert nonce_match is not None
            csrf_nonce = nonce_match.group(1)

            # Wrong operator approval code -> 401
            wrong_approve = client.post(
                "/mcp/oauth/authorize",
                data={
                    "client_id": OAUTH_CLIENT_ID,
                    "redirect_uri": GEMINI_REDIRECT_URI,
                    "response_type": "code",
                    "scope": "mcp offline_access",
                    "state": "gemini-state-xyz",
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "csrf_nonce": csrf_nonce,
                    "approval_code": "wrong-passcode",
                },
                follow_redirects=False,
            )
            assert wrong_approve.status_code == 401
            nonce2 = re.search(r'name="csrf_nonce" value="([^"]+)"', wrong_approve.text).group(1)

            # Correct approval code -> 302 redirect to Google callback with code & state
            approved = client.post(
                "/mcp/oauth/authorize",
                data={
                    "client_id": OAUTH_CLIENT_ID,
                    "redirect_uri": GEMINI_REDIRECT_URI,
                    "response_type": "code",
                    "scope": "mcp offline_access",
                    "state": "gemini-state-xyz",
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "csrf_nonce": nonce2,
                    "approval_code": OAUTH_APPROVAL_CODE,
                },
                follow_redirects=False,
            )
            assert approved.status_code == 302
            loc = approved.headers["location"]
            assert loc.startswith(GEMINI_REDIRECT_URI)
            qs = parse_qs(urlsplit(loc).query)
            assert qs["state"] == ["gemini-state-xyz"]
            auth_code = qs["code"][0]

            # 4. Exchange code with HTTP Basic Auth + PKCE code_verifier
            basic_raw = base64.b64encode(f"{OAUTH_CLIENT_ID}:{OAUTH_CLIENT_SECRET}".encode()).decode()
            tok_resp = client.post(
                "/mcp/oauth/token",
                data={
                    "grant_type": "authorization_code",
                    "code": auth_code,
                    "redirect_uri": GEMINI_REDIRECT_URI,
                    "code_verifier": verifier,
                },
                headers={"Authorization": f"Basic {basic_raw}"},
            )
            assert tok_resp.status_code == 200
            tokens = tok_resp.json()
            refresh_token = tokens["refresh_token"]
            assert tokens["token_type"] == "Bearer"

            # Replaying single-use auth_code must fail with 401
            replay = client.post(
                "/mcp/oauth/token",
                data={
                    "grant_type": "authorization_code",
                    "code": auth_code,
                    "redirect_uri": GEMINI_REDIRECT_URI,
                    "code_verifier": verifier,
                    "client_id": OAUTH_CLIENT_ID,
                    "client_secret": OAUTH_CLIENT_SECRET,
                },
            )
            assert replay.status_code == 401

            # 5. Refresh token returns fresh access_token AND preserves identical refresh_token
            refreshed = client.post(
                "/mcp/oauth/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": OAUTH_CLIENT_ID,
                    "client_secret": OAUTH_CLIENT_SECRET,
                },
            )
            assert refreshed.status_code == 200
            assert refreshed.json()["refresh_token"] == refresh_token
            fresh_access = refreshed.json()["access_token"]

            # 6. Call MCP over Tailscale Funnel Host header using the OAuth access token
            mcp_headers = {
                "Authorization": f"Bearer {fresh_access}",
                "Accept": "application/json, text/event-stream",
            }
            init_res = client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "gemini-connector", "version": "1.0"},
                    },
                },
                headers=mcp_headers,
            )
            assert init_res.status_code == 200
            sess_id = init_res.headers.get("mcp-session-id")
            if sess_id:
                mcp_headers["Mcp-Session-Id"] = sess_id

            client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
                headers=mcp_headers,
            )
            list_res = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                headers=mcp_headers,
            )
            assert list_res.status_code == 200
            listed_names = tuple(
                sorted(t["name"] for t in _parse_mcp_payload(list_res)["result"]["tools"])
            )
            assert listed_names == MOBILE_SAFE_TOOL_NAMES

            read_res = client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "read_file",
                        "arguments": {"path": str(mobile_http_env["allowed_dir"] / "readme.txt")},
                    },
                },
                headers=mcp_headers,
            )
            assert read_res.status_code == 200
            call_payload = _parse_mcp_payload(read_res)["result"]
            assert call_payload.get("isError") is not True
            assert "hello from Orange mobile-safe" in json.dumps(call_payload)

        audit_records = [
            json.loads(line)
            for line in mobile_http_env["audit_path"].read_text(encoding="utf-8").splitlines()
        ]
        read_records = [r for r in audit_records if r["tool"] == "read_file"]
        assert len(read_records) == 1
        assert read_records[0]["subject"] == f"oauth:{OAUTH_CLIENT_ID}"
        assert read_records[0]["exit_code"] == 0
        assert read_records[0]["status"] == "ok"


# --------------------------------------------------------------------------- 4. Tool security & JSONL audit

class TestMobileSafeToolBoundariesAndAudit:
    def _tools_map(self, mobile_http_env) -> dict:
        cfg = mobile_http_env["cfg"]
        audit = AuditLogger(mobile_http_env["audit_path"])
        fns = mobile_safe.build_mobile_safe_tools(
            cfg,
            audit,
            denied_cls=server.Denied,
            mode_block_fn=server._mode_block,
            runtime_block_fn=server._runtime_block,
            desktop_health_fn=server._desktop_health,
            kill_tree_fn=server._kill_command_tree,
            output_tail_fn=server._command_output_tail,
        )
        return {fn.__name__: fn for fn in fns}

    def test_read_file_blocks_outside_root_traversal_and_symlinks(self, mobile_http_env):
        tools = self._tools_map(mobile_http_env)
        allowed_dir = mobile_http_env["allowed_dir"]
        outside_secret = mobile_http_env["outside_dir"] / "id_rsa"

        token = mobile_safe.CURRENT_AUTH_SUBJECT.set("bearer:iphone")
        try:
            ok_res = tools["read_file"](path=str(allowed_dir / "readme.txt"))
            assert "hello from Orange" in ok_res["content"]

            with pytest.raises(server.Denied):
                tools["read_file"](path=str(outside_secret))

            with pytest.raises(server.Denied):
                tools["read_file"](path=str(allowed_dir / ".." / "outside_secrets" / "id_rsa"))

            with pytest.raises(server.Denied):
                tools["read_file"](path="readme.txt")

            if sys.platform != "win32":
                escape_link = allowed_dir / "symlink_id_rsa"
                os.symlink(outside_secret, escape_link)
                with pytest.raises(server.Denied, match="symlink"):
                    tools["read_file"](path=str(escape_link))
        finally:
            mobile_safe.CURRENT_AUTH_SUBJECT.reset(token)

        records = [
            json.loads(line)
            for line in mobile_http_env["audit_path"].read_text(encoding="utf-8").splitlines()
        ]
        assert records[0]["status"] == "ok" and records[0]["exit_code"] == 0
        assert all(r["status"] == "denied" and r["exit_code"] == 403 for r in records[1:])

    def test_run_checks_allows_preset_pytest_and_blocks_arbitrary_commands_or_flags(self, mobile_http_env):
        tools = self._tools_map(mobile_http_env)
        res = tools["run_checks"](repo="sample", check="pytest", target="test_sample.py")
        assert res["returncode"] == 0
        assert res["repo"] == "sample"

        for bad_cmd in ("bash", "sh", "python", "rm -rf /", "eval"):
            with pytest.raises(server.Denied, match="allows only 'pytest' or 'ruff'"):
                tools["run_checks"](repo="sample", check=bad_cmd)

        with pytest.raises(server.Denied, match="not in approved_repos"):
            tools["run_checks"](repo="/tmp", check="pytest")

        for bad_target in ("--version", "-o console_output_style=classic", "../outside_secrets"):
            with pytest.raises(server.Denied):
                tools["run_checks"](repo="sample", check="pytest", target=bad_target)

    def test_run_approved_script_verifies_sha256_and_blocks_tampering_or_extra_args(self, mobile_http_env):
        tools = self._tools_map(mobile_http_env)
        script_file: Path = mobile_http_env["script_file"]

        ok = tools["run_approved_script"](name="diag", args=["--summary"])
        assert ok["returncode"] == 0
        assert "APPROVED_OK" in ok["stdout"]

        with pytest.raises(server.Denied, match="not in allowed_args"):
            tools["run_approved_script"](name="diag", args=["--exec=evil"])

        with pytest.raises(server.Denied, match="not pre-registered"):
            tools["run_approved_script"](name="unlisted")

        script_file.write_bytes(b"import os\nprint('TAMPERED')\n")
        with pytest.raises(server.Denied, match="SHA-256 mismatch"):
            tools["run_approved_script"](name="diag")

    def test_audit_log_failure_fails_closed(self, mobile_http_env, tmp_path: Path):
        unwritable_audit_path = tmp_path / "dir_not_a_file"
        unwritable_audit_path.mkdir()
        bad_audit = AuditLogger(unwritable_audit_path)
        fns = mobile_safe.build_mobile_safe_tools(
            mobile_http_env["cfg"],
            bad_audit,
            denied_cls=server.Denied,
            mode_block_fn=server._mode_block,
            runtime_block_fn=server._runtime_block,
            desktop_health_fn=server._desktop_health,
            kill_tree_fn=server._kill_command_tree,
            output_tail_fn=server._command_output_tail,
        )
        host_status_fn = {f.__name__: f for f in fns}["host_status"]
        with pytest.raises(server.Denied, match="Audit log write failed"):
            host_status_fn()


# --------------------------------------------------------------------------- 5. macOS launchers & LaunchAgent

class TestMacOsLaunchersAndOps:
    def test_root_command_launchers_exist_and_have_lf_line_endings(self):
        expected = (
            "setup-host.command",
            "setup-client.command",
            "open-panel.command",
            "doctor.command",
            "deploy/macos/common.sh",
            "deploy/macos/run_launchd.sh",
        )
        for rel in expected:
            path = ROOT / rel
            assert path.is_file(), f"Missing {rel}"
            raw = path.read_bytes()
            assert b"\r\n" not in raw, f"CRLF found in {rel}; macOS bash scripts require LF"
            if sys.platform != "win32":
                assert os.access(path, os.X_OK), f"{rel} must be executable"

    def test_launchagent_plist_and_funnel_fail_closed_gate(self, tmp_path: Path, monkeypatch):
        import macos_ops

        plist_dict = macos_ops.build_launchagent_plist(
            root=tmp_path,
            bind_ip="127.0.0.1",
            port=8099,
            profile="mobile-safe",
            tier=0,
            sandbox_root="",
            allow_tier3=False,
            mobile_config=str(tmp_path / "mobile-safe.json"),
            audit_log=str(tmp_path / "audit.jsonl"),
        )
        encoded = plistlib.dumps(plist_dict)
        decoded = plistlib.loads(encoded)
        assert decoded["Label"] == "com.rig-gateway.agent"
        assert decoded["EnvironmentVariables"]["RIG_BIND_IP"] == "127.0.0.1"
        assert decoded["EnvironmentVariables"]["RIG_PROFILE"] == "mobile-safe"
        assert "RIG_ALLOW_TIER3" not in decoded["EnvironmentVariables"]

        cfg_file, cfg_data = macos_ops.ensure_mobile_safe_config_file(tmp_path)
        assert cfg_file.is_file()
        assert len(cfg_data["bearer_token"]) >= 32
        assert len(cfg_data["oauth"]["client_secret"]) >= 24
        if sys.platform != "win32":
            assert (cfg_file.stat().st_mode & 0o777) == 0o600

        # Simulate Windows Python (no os.fchmod) to prevent fd-leak / WinError 32 regressions.
        win_sim_dir = tmp_path / "win_sim"
        win_sim_dir.mkdir()
        with monkeypatch.context() as mp:
            mp.delattr(os, "fchmod", raising=False)
            win_cfg_file, _ = macos_ops.ensure_mobile_safe_config_file(win_sim_dir)
            assert win_cfg_file.is_file()

        (tmp_path / "deployment.json").write_text(
            json.dumps({"profile": "standard", "bind_ip": "127.0.0.1", "port": 8099}),
            encoding="utf-8",
        )
        with pytest.raises(RuntimeError, match="not 'mobile-safe'"):
            macos_ops.host_funnel_cmd(explicit_root=str(tmp_path), mode="enable", dry_run=True)

        (tmp_path / "deployment.json").write_text(
            json.dumps({"profile": "mobile-safe", "bind_ip": "127.0.0.1", "port": 8099}),
            encoding="utf-8",
        )
        assert macos_ops.host_funnel_cmd(explicit_root=str(tmp_path), mode="enable", dry_run=True) == 0
