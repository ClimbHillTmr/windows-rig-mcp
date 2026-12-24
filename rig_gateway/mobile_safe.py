"""Strict public/mobile security profile (``--profile mobile-safe``).

Designed for exposing a read/check-only MCP endpoint over Tailscale Funnel to
mobile clients such as Google Gemini Custom Connectors
(``https://gemini.google.com/customize/connectors``).

Security invariants (all fail-closed):
1. Mandatory authentication: every ``/mcp`` request must carry a verified
   static Bearer token or an OAuth 2.1 access token issued by this gateway's
   Client ID / Client Secret flow (Authorization Code + mandatory PKCE S256,
   stable Refresh Token, or Client Credentials). Unauthenticated requests
   immediately return HTTP 401 and record an audit event.
2. Strictly whitelisted tools: ``host_status``, ``system_info``, ``read_file``
   (confined to ``allowed_read_roots``), ``run_checks`` (``pytest`` / ``ruff``
   only on pre-registered ``approved_repos`` with ``shell=False``), and
   ``run_approved_script`` (pre-registered absolute path + live SHA-256 match
   before execution with ``shell=False``). No arbitrary shell, no ``eval``, no
   file writes, and no Tier 2/3 tools.
3. Mandatory JSONL audit trail: every tool invocation and authentication
   refusal is appended to a local JSONL file with timestamp, tool name,
   sanitised argument summary, authenticated subject, and exit code.
"""
from __future__ import annotations

import base64
import contextvars
import dataclasses
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit, urlunsplit

from . import __version__
from .context import identity
from .pathpolicy import PathDenied, resolve_allowed_read_path

MOBILE_SAFE_PROFILE = "mobile-safe"
STANDARD_PROFILE = "standard"
MOBILE_SAFE_TOOL_NAMES = (
    "host_status",
    "read_file",
    "run_approved_script",
    "run_checks",
    "system_info",
)

_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SAFE_ALIAS_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_SECRET_KEY_HINT = re.compile(r"(secret|token|password|passwd|auth|verifier|key|code)", re.IGNORECASE)

# Default allowed redirect prefixes for Google Gemini Custom Connectors.
DEFAULT_GEMINI_REDIRECT_PREFIXES = (
    "https://oauth-redirect.googleusercontent.com/r/",
    "https://vertexaisearch.cloud.google.com/oauth-redirect",
)

CURRENT_AUTH_SUBJECT: contextvars.ContextVar[str] = contextvars.ContextVar(
    "rig_gateway_auth_subject",
    default="local",
)


def default_state_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
        return Path(base) / "rig-gateway"
    state_home = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(state_home) / "rig-gateway"


def default_audit_log_path() -> Path:
    explicit = os.environ.get("RIG_AUDIT_LOG", "").strip()
    if explicit:
        return Path(explicit)
    return default_state_dir() / "audit.jsonl"


def _iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    padded = text + ("=" * (-len(text) % 4))
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def summarize_args(arguments: Mapping[str, Any] | None) -> dict[str, Any]:
    """Produce a bounded, secret-redacted argument summary for JSONL audit logs."""
    if not arguments:
        return {}
    summary: dict[str, Any] = {}
    for key, value in arguments.items():
        k = str(key)
        if _SECRET_KEY_HINT.search(k):
            summary[k] = "***REDACTED***"
        elif isinstance(value, str):
            summary[k] = value if len(value) <= 200 else f"{value[:197]}...({len(value)} chars)"
        elif isinstance(value, (int, float, bool)) or value is None:
            summary[k] = value
        elif isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
            items = [
                (v if isinstance(v, (int, float, bool)) else str(v)[:80])
                for v in list(value)[:16]
            ]
            summary[k] = items
        else:
            rendered = repr(value)
            summary[k] = rendered[:200]
    return summary


class AuditLogger:
    """Thread-safe local JSONL audit writer. Fails closed on write errors."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else default_audit_log_path()
        self._lock = threading.Lock()

    def write_event(
        self,
        *,
        tool: str,
        args_summary: Mapping[str, Any],
        subject: str,
        exit_code: int,
        status: str,
        event: str = "tool_call",
        profile: str = MOBILE_SAFE_PROFILE,
        duration_ms: float | None = None,
        error: str | None = None,
    ) -> None:
        record: dict[str, Any] = {
            "timestamp": _iso_now(),
            "event": event,
            "profile": profile,
            "tool": tool,
            "args_summary": dict(args_summary),
            "subject": subject,
            "exit_code": int(exit_code),
            "status": status,
        }
        if duration_ms is not None:
            record["duration_ms"] = round(float(duration_ms), 2)
        if error:
            record["error"] = str(error)[:400]

        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        encoded = line.encode("utf-8")
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
            fd = os.open(str(self.path), flags, 0o600)
            try:
                if sys.platform != "win32" and hasattr(os, "fchmod"):
                    try:
                        os.fchmod(fd, 0o600)
                    except OSError:
                        pass
                os.write(fd, encoded)
            finally:
                os.close(fd)


@dataclasses.dataclass(frozen=True)
class ApprovedScript:
    name: str
    path: str
    sha256: str
    interpreter: str | None = None
    allowed_args: tuple[str, ...] = ()
    timeout_s: int = 60


@dataclasses.dataclass(frozen=True)
class OAuthConfig:
    client_id: str
    client_secret: str
    approval_code: str = ""
    public_base_url: str = ""
    allowed_redirect_uris: tuple[str, ...] = ()
    allowed_redirect_prefixes: tuple[str, ...] = DEFAULT_GEMINI_REDIRECT_PREFIXES
    access_token_ttl_s: int = 3600
    refresh_token_ttl_s: int = 90 * 86400

    def effective_approval_code(self) -> str:
        return self.approval_code or self.client_secret

    def redirect_uri_allowed(self, uri: str) -> bool:
        if not uri or any(ch.isspace() for ch in uri):
            return False
        parsed = urlsplit(uri)
        if parsed.fragment:
            return False
        if uri in self.allowed_redirect_uris:
            return parsed.scheme == "https" or (
                parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost")
            )
        if parsed.scheme != "https":
            return False
        return any(uri.startswith(prefix) for prefix in self.allowed_redirect_prefixes)


@dataclasses.dataclass(frozen=True)
class MobileSafeConfig:
    allowed_read_roots: tuple[str, ...] = ()
    approved_repos: Mapping[str, str] = dataclasses.field(default_factory=dict)
    approved_scripts: Mapping[str, ApprovedScript] = dataclasses.field(default_factory=dict)
    bearer_tokens: Mapping[str, str] = dataclasses.field(default_factory=dict)
    oauth: OAuthConfig | None = None
    audit_log_path: Path = dataclasses.field(default_factory=default_audit_log_path)
    allowed_hosts: tuple[str, ...] = (
        "127.0.0.1:*",
        "localhost:*",
        "[::1]:*",
        "*.ts.net",
        "*.ts.net:*",
    )
    check_timeout_s: int = 60

    def validate_for_serve(self) -> None:
        """Fail closed before binding if authentication or policy values are unsafe."""
        has_bearer = bool(self.bearer_tokens)
        has_oauth = self.oauth is not None
        if not has_bearer and not has_oauth:
            raise ValueError(
                "mobile-safe profile requires authentication: configure OAuth "
                "(RIG_OAUTH_CLIENT_ID + RIG_OAUTH_CLIENT_SECRET or oauth in config) "
                "and/or a >=32-character Bearer token (RIG_BEARER_TOKEN)."
            )
        for subject, token in self.bearer_tokens.items():
            if not subject or len(token) < 32 or any(c.isspace() for c in token):
                raise ValueError(
                    f"Bearer token for {subject!r} must be at least 32 characters with no whitespace."
                )
        if self.oauth is not None:
            if not self.oauth.client_id or any(c.isspace() for c in self.oauth.client_id):
                raise ValueError("OAuth client_id must be non-empty with no whitespace.")
            if len(self.oauth.client_secret) < 24 or any(c.isspace() for c in self.oauth.client_secret):
                raise ValueError("OAuth client_secret must be at least 24 characters with no whitespace.")
            if len(self.oauth.effective_approval_code()) < 12:
                raise ValueError("OAuth approval_code must be at least 12 characters.")
        for root in self.allowed_read_roots:
            if not Path(root).is_absolute():
                raise ValueError(f"allowed_read_roots entry must be an absolute path: {root!r}")
        for alias, repo_path in self.approved_repos.items():
            if not _SAFE_ALIAS_RE.fullmatch(alias):
                raise ValueError(f"Invalid approved_repos alias {alias!r}.")
            if not Path(repo_path).is_absolute():
                raise ValueError(f"approved_repos[{alias!r}] must be an absolute path: {repo_path!r}")
        for name, spec in self.approved_scripts.items():
            if not _SAFE_ALIAS_RE.fullmatch(name):
                raise ValueError(f"Invalid approved_scripts name {name!r}.")
            if not Path(spec.path).is_absolute():
                raise ValueError(f"approved_scripts[{name!r}].path must be an absolute path: {spec.path!r}")
            if not _HEX64_RE.fullmatch(spec.sha256):
                raise ValueError(f"approved_scripts[{name!r}].sha256 must be a 64-char hex SHA-256 digest.")


def load_mobile_safe_config(
    config_path: str | Path | None = None,
    *,
    audit_log: str | Path | None = None,
) -> MobileSafeConfig:
    """Load ``MobileSafeConfig`` from an optional JSON file plus environment overrides."""
    raw_path = str(config_path or os.environ.get("RIG_MOBILE_CONFIG", "")).strip()
    data: dict[str, Any] = {}
    if raw_path:
        cfg_file = Path(raw_path)
        if not cfg_file.is_file():
            raise ValueError(f"Mobile config file not found: {cfg_file}")
        loaded = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
        if not isinstance(loaded, dict):
            raise ValueError(f"Expected a JSON object in {cfg_file}")
        data = loaded

    read_roots = list(data.get("allowed_read_roots") or [])
    env_roots = os.environ.get("RIG_MOBILE_READ_ROOTS", "").strip()
    if env_roots:
        read_roots.extend(p.strip() for p in env_roots.split(os.pathsep) if p.strip())

    raw_repos = data.get("approved_repos") or {}
    if not isinstance(raw_repos, dict):
        raise ValueError("approved_repos must be a JSON object mapping alias -> absolute path.")
    approved_repos = {str(k): str(v) for k, v in raw_repos.items()}

    raw_scripts = data.get("approved_scripts") or {}
    if not isinstance(raw_scripts, dict):
        raise ValueError("approved_scripts must be a JSON object.")
    approved_scripts: dict[str, ApprovedScript] = {}
    for name, entry in raw_scripts.items():
        if not isinstance(entry, dict):
            raise ValueError(f"approved_scripts[{name!r}] must be an object.")
        approved_scripts[str(name)] = ApprovedScript(
            name=str(name),
            path=str(entry.get("path", "")).strip(),
            sha256=str(entry.get("sha256", "")).strip().lower(),
            interpreter=(str(entry["interpreter"]).strip() if entry.get("interpreter") else None),
            allowed_args=tuple(str(a) for a in (entry.get("allowed_args") or ())),
            timeout_s=max(1, min(180, int(entry.get("timeout_s", 60)))),
        )

    bearer_tokens: dict[str, str] = {}
    if isinstance(data.get("bearer_tokens"), dict):
        for subj, tok in data["bearer_tokens"].items():
            if tok:
                bearer_tokens[str(subj)] = str(tok).strip()
    if data.get("bearer_token"):
        bearer_tokens["bearer:config"] = str(data["bearer_token"]).strip()
    env_bearer = (os.environ.get("RIG_BEARER_TOKEN") or os.environ.get("RIG_TOKEN") or "").strip()
    if env_bearer:
        bearer_tokens["bearer:env"] = env_bearer

    oauth_cfg: OAuthConfig | None = None
    raw_oauth = data.get("oauth") if isinstance(data.get("oauth"), dict) else {}
    client_id = (os.environ.get("RIG_OAUTH_CLIENT_ID") or raw_oauth.get("client_id") or "").strip()
    client_secret = (os.environ.get("RIG_OAUTH_CLIENT_SECRET") or raw_oauth.get("client_secret") or "").strip()
    approval_code = (
        os.environ.get("RIG_OAUTH_APPROVAL_CODE")
        or raw_oauth.get("approval_code")
        or ""
    ).strip()
    public_base_url = (
        os.environ.get("RIG_PUBLIC_BASE_URL")
        or raw_oauth.get("public_base_url")
        or data.get("public_base_url")
        or ""
    ).strip().rstrip("/")
    if client_id or client_secret:
        redirect_uris = tuple(str(u).strip() for u in (raw_oauth.get("allowed_redirect_uris") or ()) if str(u).strip())
        prefixes = tuple(
            str(p).strip()
            for p in (raw_oauth.get("allowed_redirect_prefixes") or DEFAULT_GEMINI_REDIRECT_PREFIXES)
            if str(p).strip()
        )
        oauth_cfg = OAuthConfig(
            client_id=client_id,
            client_secret=client_secret,
            approval_code=approval_code,
            public_base_url=public_base_url,
            allowed_redirect_uris=redirect_uris,
            allowed_redirect_prefixes=prefixes,
            access_token_ttl_s=max(60, int(raw_oauth.get("access_token_ttl_s", 3600))),
            refresh_token_ttl_s=max(3600, int(raw_oauth.get("refresh_token_ttl_s", 90 * 86400))),
        )

    hosts = [
        "127.0.0.1:*",
        "localhost:*",
        "[::1]:*",
        "*.ts.net",
        "*.ts.net:*",
    ]
    for extra in data.get("allowed_hosts") or ():
        if str(extra).strip() and str(extra).strip() not in hosts:
            hosts.append(str(extra).strip())
    if public_base_url:
        parsed_pub = urlsplit(public_base_url)
        if parsed_pub.hostname:
            for pattern in (parsed_pub.hostname, f"{parsed_pub.hostname}:*"):
                if pattern not in hosts:
                    hosts.append(pattern)

    resolved_audit = Path(audit_log) if audit_log else (
        Path(str(data["audit_log"])) if data.get("audit_log") else default_audit_log_path()
    )
    timeout_s = max(1, min(180, int(data.get("check_timeout_s", 60))))

    return MobileSafeConfig(
        allowed_read_roots=tuple(dict.fromkeys(str(r) for r in read_roots if str(r).strip())),
        approved_repos=approved_repos,
        approved_scripts=approved_scripts,
        bearer_tokens=bearer_tokens,
        oauth=oauth_cfg,
        audit_log_path=resolved_audit,
        allowed_hosts=tuple(hosts),
        check_timeout_s=timeout_s,
    )


@dataclasses.dataclass
class _PendingAuthCode:
    code: str
    client_id: str
    redirect_uri: str
    code_challenge: str
    scope: str
    subject: str
    expires_at: float


@dataclasses.dataclass
class _PendingCsrf:
    nonce: str
    client_id: str
    redirect_uri: str
    code_challenge: str
    expires_at: float


class MobileAuthenticator:
    """Validates static Bearer tokens and OAuth 2.1 Authorization Code + PKCE / Refresh / Client Credentials."""

    def __init__(self, config: MobileSafeConfig) -> None:
        self.config = config
        self._lock = threading.Lock()
        self._codes: dict[str, _PendingAuthCode] = {}
        self._csrf: dict[str, _PendingCsrf] = {}
        secret_material = (
            config.oauth.client_secret.encode("utf-8")
            if config.oauth is not None
            else secrets.token_bytes(32)
        )
        self._signing_key = hmac.new(
            b"rig-gateway-oauth-signing-v1",
            secret_material,
            hashlib.sha256,
        ).digest()

    def _issue_signed_token(self, *, token_type: str, subject: str, scope: str, ttl_s: int) -> str:
        if self.config.oauth is None:
            raise ValueError("OAuth is not configured.")
        now = int(time.time())
        payload = {
            "typ": token_type,
            "cid": self.config.oauth.client_id,
            "sub": subject,
            "scp": scope,
            "iat": now,
            "exp": now + int(ttl_s),
            "jti": secrets.token_urlsafe(12),
        }
        body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        sig = _b64url_encode(hmac.new(self._signing_key, body.encode("ascii"), hashlib.sha256).digest())
        return f"rigoa1.{body}.{sig}"

    def _verify_signed_token(self, token: str, *, expected_type: str) -> dict[str, Any] | None:
        if self.config.oauth is None or not token.startswith("rigoa1."):
            return None
        parts = token.split(".")
        if len(parts) != 3:
            return None
        _, body, sig = parts
        expected_sig = _b64url_encode(
            hmac.new(self._signing_key, body.encode("ascii"), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(sig, expected_sig):
            return None
        try:
            payload = json.loads(_b64url_decode(body).decode("utf-8"))
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(payload, dict):
            return None
        if payload.get("typ") != expected_type:
            return None
        if not hmac.compare_digest(str(payload.get("cid", "")), self.config.oauth.client_id):
            return None
        exp = payload.get("exp")
        if not isinstance(exp, int) or exp < int(time.time()):
            return None
        return payload

    def verify_authorization_header(self, header_value: str | None) -> str | None:
        """Return the authenticated subject for ``Authorization: Bearer ...``, or None."""
        if not header_value or not isinstance(header_value, str):
            return None
        scheme, _, credentials = header_value.strip().partition(" ")
        if scheme.lower() != "bearer":
            return None
        token = credentials.strip()
        if not token or any(ch.isspace() for ch in token):
            return None

        matched_subject: str | None = None
        for subject, expected in self.config.bearer_tokens.items():
            if hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
                matched_subject = subject
        if matched_subject is not None:
            return matched_subject

        claims = self._verify_signed_token(token, expected_type="access")
        if claims is not None:
            return str(claims.get("sub") or f"oauth:{self.config.oauth.client_id}")  # type: ignore[union-attr]
        return None

    def verify_client_credentials(self, client_id: str, client_secret: str) -> bool:
        oauth = self.config.oauth
        if oauth is None or not client_id or not client_secret:
            return False
        id_ok = hmac.compare_digest(client_id.encode("utf-8"), oauth.client_id.encode("utf-8"))
        sec_ok = hmac.compare_digest(client_secret.encode("utf-8"), oauth.client_secret.encode("utf-8"))
        return bool(id_ok and sec_ok)

    def create_csrf_nonce(self, *, client_id: str, redirect_uri: str, code_challenge: str) -> str:
        now = time.time()
        nonce = secrets.token_urlsafe(24)
        with self._lock:
            self._csrf = {k: v for k, v in self._csrf.items() if v.expires_at > now}
            if len(self._csrf) >= 128:
                oldest = min(self._csrf, key=lambda k: self._csrf[k].expires_at)
                self._csrf.pop(oldest, None)
            self._csrf[nonce] = _PendingCsrf(
                nonce=nonce,
                client_id=client_id,
                redirect_uri=redirect_uri,
                code_challenge=code_challenge,
                expires_at=now + 300.0,
            )
        return nonce

    def approve_authorization_code(
        self,
        *,
        csrf_nonce: str,
        approval_code: str,
        client_id: str,
        redirect_uri: str,
        code_challenge: str,
        scope: str,
    ) -> str | None:
        oauth = self.config.oauth
        if oauth is None:
            return None
        now = time.time()
        with self._lock:
            self._csrf = {k: v for k, v in self._csrf.items() if v.expires_at > now}
            csrf = self._csrf.pop(csrf_nonce, None)
        if csrf is None:
            return None
        if (
            csrf.client_id != client_id
            or csrf.redirect_uri != redirect_uri
            or csrf.code_challenge != code_challenge
        ):
            return None
        if not hmac.compare_digest(
            (approval_code or "").encode("utf-8"),
            oauth.effective_approval_code().encode("utf-8"),
        ):
            return None

        code = secrets.token_urlsafe(32)
        with self._lock:
            self._codes = {k: v for k, v in self._codes.items() if v.expires_at > now}
            if len(self._codes) >= 128:
                oldest = min(self._codes, key=lambda k: self._codes[k].expires_at)
                self._codes.pop(oldest, None)
            self._codes[code] = _PendingAuthCode(
                code=code,
                client_id=client_id,
                redirect_uri=redirect_uri,
                code_challenge=code_challenge,
                scope=scope,
                subject=f"oauth:{client_id}",
                expires_at=now + 60.0,
            )
        return code

    def exchange_authorization_code(
        self,
        *,
        client_id: str,
        client_secret: str,
        code: str,
        redirect_uri: str,
        code_verifier: str,
    ) -> dict[str, Any] | None:
        oauth = self.config.oauth
        if oauth is None or not self.verify_client_credentials(client_id, client_secret):
            return None
        now = time.time()
        with self._lock:
            self._codes = {k: v for k, v in self._codes.items() if v.expires_at > now}
            grant = self._codes.pop(code, None)
        if grant is None:
            return None
        if grant.client_id != client_id or grant.redirect_uri != redirect_uri:
            return None
        if not code_verifier or not (43 <= len(code_verifier) <= 128):
            return None
        computed_challenge = _b64url_encode(hashlib.sha256(code_verifier.encode("ascii")).digest())
        if not hmac.compare_digest(computed_challenge, grant.code_challenge):
            return None

        access = self._issue_signed_token(
            token_type="access",
            subject=grant.subject,
            scope=grant.scope,
            ttl_s=oauth.access_token_ttl_s,
        )
        refresh = self._issue_signed_token(
            token_type="refresh",
            subject=grant.subject,
            scope=grant.scope,
            ttl_s=oauth.refresh_token_ttl_s,
        )
        return {
            "access_token": access,
            "token_type": "Bearer",
            "expires_in": oauth.access_token_ttl_s,
            "refresh_token": refresh,
            "scope": grant.scope,
        }

    def exchange_refresh_token(
        self,
        *,
        client_id: str,
        client_secret: str,
        refresh_token: str,
    ) -> dict[str, Any] | None:
        oauth = self.config.oauth
        if oauth is None or not self.verify_client_credentials(client_id, client_secret):
            return None
        claims = self._verify_signed_token(refresh_token, expected_type="refresh")
        if claims is None:
            return None
        scope = str(claims.get("scp") or "mcp")
        subject = str(claims.get("sub") or f"oauth:{client_id}")
        access = self._issue_signed_token(
            token_type="access",
            subject=subject,
            scope=scope,
            ttl_s=oauth.access_token_ttl_s,
        )
        # Keep the same refresh_token so Gemini Custom Connectors do not force re-linking.
        return {
            "access_token": access,
            "token_type": "Bearer",
            "expires_in": oauth.access_token_ttl_s,
            "refresh_token": refresh_token,
            "scope": scope,
        }

    def exchange_client_credentials(
        self,
        *,
        client_id: str,
        client_secret: str,
        scope: str = "mcp",
    ) -> dict[str, Any] | None:
        oauth = self.config.oauth
        if oauth is None or not self.verify_client_credentials(client_id, client_secret):
            return None
        access = self._issue_signed_token(
            token_type="access",
            subject=f"oauth-client:{client_id}",
            scope=scope or "mcp",
            ttl_s=oauth.access_token_ttl_s,
        )
        return {
            "access_token": access,
            "token_type": "Bearer",
            "expires_in": oauth.access_token_ttl_s,
            "scope": scope or "mcp",
        }


def _bounded_subprocess_run(
    argv: list[str],
    *,
    cwd: str,
    timeout_s: int,
    kill_tree: Callable[[Any], list[int]],
    read_tail: Callable[[Any], tuple[str, bool]],
) -> dict[str, Any]:
    """Execute *argv* with ``shell=False``, bounded timeout, and file-backed output capture."""
    started = time.monotonic()
    timed_out = False
    cleanup_pending: list[int] = []
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("RIG_BEARER_TOKEN", "RIG_TOKEN", "RIG_OAUTH_CLIENT_SECRET", "RIG_OAUTH_APPROVAL_CODE")
    }
    clean_env["PYTHONDONTWRITEBYTECODE"] = "1"
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(
            argv,
            shell=False,
            cwd=cwd,
            env=clean_env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
        )
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            cleanup_pending = kill_tree(proc)
            proc.poll()
        except BaseException:
            kill_tree(proc)
            raise
        stdout, stdout_truncated = read_tail(out)
        stderr, stderr_truncated = read_tail(err)

    return {
        "returncode": proc.returncode if proc.returncode is not None else -9,
        "stdout": stdout,
        "stderr": stderr,
        "timed_out": timed_out,
        "timeout_s": timeout_s,
        "elapsed_s": round(time.monotonic() - started, 3),
        "stdout_truncated": stdout_truncated,
        "stderr_truncated": stderr_truncated,
        "cleanup_pending_pids": cleanup_pending,
    }


def _resolve_ruff_command(repo_root: str) -> list[str] | None:
    venv_bin = Path(repo_root) / (".venv\\Scripts\\ruff.exe" if sys.platform == "win32" else ".venv/bin/ruff")
    if venv_bin.is_file():
        return [str(venv_bin)]
    sibling_ruff = Path(sys.executable).parent / ("ruff.exe" if sys.platform == "win32" else "ruff")
    if sibling_ruff.is_file():
        return [str(sibling_ruff)]
    which_ruff = shutil.which("ruff")
    if which_ruff:
        return [which_ruff]
    return [sys.executable, "-m", "ruff"]


def _resolve_repo_python(repo_root: str) -> str:
    venv_py = Path(repo_root) / (".venv\\Scripts\\python.exe" if sys.platform == "win32" else ".venv/bin/python")
    if venv_py.is_file():
        return str(venv_py)
    return sys.executable


def build_mobile_safe_tools(
    config: MobileSafeConfig,
    audit: AuditLogger,
    *,
    denied_cls: type[BaseException],
    mode_block_fn: Callable[[dict[str, Any]], dict[str, Any]],
    runtime_block_fn: Callable[[], dict[str, Any]],
    desktop_health_fn: Callable[[dict[str, Any]], dict[str, Any]],
    kill_tree_fn: Callable[[Any], list[int]],
    output_tail_fn: Callable[[Any], tuple[str, bool]],
) -> list[Callable[..., dict[str, Any]]]:
    """Create the exact 5 whitelisted tool functions for ``--profile mobile-safe``."""

    def _audit_call(
        tool_name: str,
        args: Mapping[str, Any],
        fn: Callable[[], tuple[dict[str, Any], int]],
    ) -> dict[str, Any]:
        started = time.monotonic()
        subject = CURRENT_AUTH_SUBJECT.get()
        summary = summarize_args(args)
        exit_code = 0
        status = "ok"
        error_msg: str | None = None
        try:
            result, exit_code = fn()
            if exit_code != 0:
                status = "nonzero_exit"
            return result
        except denied_cls as exc:
            exit_code = 403
            status = "denied"
            error_msg = str(exc)
            raise
        except Exception as exc:
            exit_code = 1
            status = "error"
            error_msg = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            try:
                audit.write_event(
                    tool=tool_name,
                    args_summary=summary,
                    subject=subject,
                    exit_code=exit_code,
                    status=status,
                    duration_ms=elapsed_ms,
                    error=error_msg,
                )
            except OSError as audit_exc:
                raise denied_cls(
                    f"Audit log write failed ({audit_exc}); refusing unaudited execution in mobile-safe mode."
                ) from audit_exc

    def host_status() -> dict[str, Any]:
        """Connectivity, session identity, and mobile-safe policy self-report. Read-only."""
        def _impl() -> tuple[dict[str, Any], int]:
            ident = identity()
            payload = {
                "profile": MOBILE_SAFE_PROFILE,
                "policy": {
                    "profile": MOBILE_SAFE_PROFILE,
                    "auth_required": True,
                    "writes_confined_to_root": False,
                    "writes_enabled": False,
                    "reads_unrestricted": False,
                    "shell_enabled": False,
                    "allowed_read_roots": list(config.allowed_read_roots),
                    "approved_repos": sorted(config.approved_repos.keys()),
                    "approved_scripts": sorted(config.approved_scripts.keys()),
                    "audit_log": str(audit.path),
                },
                "identity": ident,
                "mode": mode_block_fn(ident),
                "runtime": runtime_block_fn(),
                "health": desktop_health_fn(ident),
            }
            return payload, 0

        return _audit_call("host_status", {}, _impl)

    def system_info() -> dict[str, Any]:
        """OS, CPU, memory, disk and uptime of the host. Read-only."""
        def _impl() -> tuple[dict[str, Any], int]:
            import platform

            import psutil

            boot = psutil.boot_time()
            disk_root = (
                (os.environ.get("SystemDrive", "C:").rstrip("\\/") + "\\")
                if platform.system() == "Windows"
                else "/"
            )
            try:
                disk_percent = psutil.disk_usage(disk_root).percent
            except OSError:
                disk_percent = None
            payload: dict[str, Any] = {
                "profile": MOBILE_SAFE_PROFILE,
                "system": f"{platform.system()} {platform.release()} ({platform.machine()})",
                "hostname": platform.node(),
                "cpu_percent": psutil.cpu_percent(interval=0.2),
                "cpu_cores": psutil.cpu_count(),
                "memory_percent": psutil.virtual_memory().percent,
                "disk_percent": disk_percent,
                "uptime_seconds": int(time.time() - boot),
                "allowed_read_roots_count": len(config.allowed_read_roots),
            }
            return payload, 0

        return _audit_call("system_info", {}, _impl)

    def read_file(path: str, encoding: str = "utf-8", max_chars: int = 100_000) -> dict[str, Any]:
        """Read a file strictly inside pre-approved ``allowed_read_roots``. Read-only."""
        def _impl() -> tuple[dict[str, Any], int]:
            if isinstance(max_chars, bool) or not isinstance(max_chars, int) or not (1 <= max_chars <= 200_000):
                raise denied_cls("max_chars must be an integer between 1 and 200000.")
            try:
                target = resolve_allowed_read_path(path, config.allowed_read_roots, must_exist=True)
            except PathDenied as exc:
                raise denied_cls(str(exc)) from exc
            p = Path(target)
            if p.is_dir() or not p.is_file():
                raise denied_cls(f"Refusing to read non-regular file: {target}")
            if encoding == "binary":
                size = p.stat().st_size
                if size > 2 * 1024 * 1024:
                    raise denied_cls(f"Binary read exceeds 2 MiB limit ({size} bytes): {target}")
                return {
                    "path": target,
                    "encoding": "base64",
                    "content": base64.b64encode(p.read_bytes()).decode("ascii"),
                }, 0
            text = p.read_text(encoding=encoding, errors="replace")
            truncated = len(text) > max_chars
            return {
                "path": target,
                "encoding": encoding,
                "truncated": truncated,
                "content": text[:max_chars],
                "chars": len(text),
            }, 0

        return _audit_call(
            "read_file",
            {"path": path, "encoding": encoding, "max_chars": max_chars},
            _impl,
        )

    def run_checks(repo: str, check: str = "pytest", target: str = "") -> dict[str, Any]:
        """Run ``pytest`` or ``ruff`` inside a pre-registered repository without a shell."""
        def _impl() -> tuple[dict[str, Any], int]:
            repo_key = (repo or "").strip()
            if repo_key not in config.approved_repos:
                raise denied_cls(
                    f"Repository {repo_key!r} is not in approved_repos "
                    f"({sorted(config.approved_repos.keys())})."
                )
            if check not in ("pytest", "ruff"):
                raise denied_cls(
                    f"Check {check!r} is refused: mobile-safe run_checks allows only 'pytest' or 'ruff'."
                )
            raw_repo_root = config.approved_repos[repo_key]
            try:
                repo_root = resolve_allowed_read_path(raw_repo_root, [raw_repo_root], must_exist=True)
            except PathDenied as exc:
                raise denied_cls(f"Configured repository root is invalid: {exc}") from exc
            if not os.path.isdir(repo_root):
                raise denied_cls(f"Configured repository directory does not exist: {repo_root}")

            rel_target: str | None = None
            cleaned_target = (target or "").strip()
            if cleaned_target:
                if cleaned_target.startswith("-") or "\x00" in cleaned_target:
                    raise denied_cls(
                        f"Target {target!r} is refused: CLI flags are prohibited; pass a relative path inside the repo."
                    )
                candidate = os.path.join(repo_root, cleaned_target)
                try:
                    resolved_target = resolve_allowed_read_path(candidate, [repo_root], must_exist=True)
                except PathDenied as exc:
                    raise denied_cls(f"Target {target!r} escapes repository {repo_key!r}: {exc}") from exc
                rel_target = os.path.relpath(resolved_target, repo_root)

            if check == "pytest":
                argv = [_resolve_repo_python(repo_root), "-m", "pytest", "-q"]
            else:
                ruff_cmd = _resolve_ruff_command(repo_root)
                assert ruff_cmd is not None
                argv = [*ruff_cmd, "check"]
            if rel_target:
                argv.extend(["--", rel_target])

            outcome = _bounded_subprocess_run(
                argv,
                cwd=repo_root,
                timeout_s=config.check_timeout_s,
                kill_tree=kill_tree_fn,
                read_tail=output_tail_fn,
            )
            result = {
                "repo": repo_key,
                "check": check,
                "target": rel_target or ".",
                **outcome,
            }
            return result, int(outcome["returncode"])

        return _audit_call(
            "run_checks",
            {"repo": repo, "check": check, "target": target},
            _impl,
        )

    def run_approved_script(name: str, args: list[str] | None = None) -> dict[str, Any]:
        """Execute a pre-registered script only after verifying its path and SHA-256."""
        def _impl() -> tuple[dict[str, Any], int]:
            script_key = (name or "").strip()
            spec = config.approved_scripts.get(script_key)
            if spec is None:
                raise denied_cls(
                    f"Script {script_key!r} is not pre-registered in approved_scripts "
                    f"({sorted(config.approved_scripts.keys())})."
                )
            supplied_args = list(args or [])
            if supplied_args:
                if not spec.allowed_args:
                    raise denied_cls(
                        f"Script {script_key!r} does not permit caller arguments."
                    )
                for item in supplied_args:
                    if not isinstance(item, str) or "\x00" in item or item not in spec.allowed_args:
                        raise denied_cls(
                            f"Argument {item!r} is not in allowed_args for script {script_key!r}."
                        )

            script_path = Path(spec.path)
            if not script_path.is_absolute():
                raise denied_cls(f"Registered script path for {script_key!r} is not absolute.")
            try:
                st = script_path.lstat()
            except FileNotFoundError as exc:
                raise denied_cls(f"Registered script {script_key!r} is missing: {script_path}") from exc
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise denied_cls(
                    f"Registered script {script_key!r} must be a regular non-symlink file: {script_path}"
                )
            parent_dir = str(script_path.parent)
            try:
                verified_path = resolve_allowed_read_path(str(script_path), [parent_dir], must_exist=True)
            except PathDenied as exc:
                raise denied_cls(f"Registered script path failed policy verification: {exc}") from exc

            actual_sha256 = hashlib.sha256(Path(verified_path).read_bytes()).hexdigest().lower()
            if not hmac.compare_digest(actual_sha256, spec.sha256.lower()):
                raise denied_cls(
                    f"SHA-256 mismatch for approved script {script_key!r}: "
                    f"expected {spec.sha256.lower()}, got {actual_sha256}."
                )

            if spec.interpreter in (None, "", "python", "python3"):
                if verified_path.endswith(".py") or spec.interpreter in ("python", "python3"):
                    argv = [sys.executable, "-I", verified_path, *supplied_args]
                else:
                    argv = [verified_path, *supplied_args]
            else:
                argv = [spec.interpreter, verified_path, *supplied_args]

            outcome = _bounded_subprocess_run(
                argv,
                cwd=parent_dir,
                timeout_s=spec.timeout_s,
                kill_tree=kill_tree_fn,
                read_tail=output_tail_fn,
            )
            result = {
                "script": script_key,
                "sha256_verified": actual_sha256,
                "args": supplied_args,
                **outcome,
            }
            return result, int(outcome["returncode"])

        return _audit_call(
            "run_approved_script",
            {"name": name, "args": list(args or [])},
            _impl,
        )

    return [host_status, system_info, read_file, run_checks, run_approved_script]


def _public_origin_and_prefix(scope: Mapping[str, Any], cfg: MobileSafeConfig) -> tuple[str, str]:
    """Infer external base origin and ``/mcp`` OAuth path prefix behind Tailscale Funnel."""
    if cfg.oauth and cfg.oauth.public_base_url:
        parsed = urlsplit(cfg.oauth.public_base_url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        base_path = parsed.path.rstrip("/")
        prefix = base_path if base_path.endswith("/mcp") else f"{base_path}/mcp"
        return origin, prefix

    headers = {
        k.decode("latin1").lower(): v.decode("latin1")
        for k, v in (scope.get("headers") or ())
    }
    proto = headers.get("x-forwarded-proto", "").split(",")[0].strip() or scope.get("scheme") or "http"
    host = (
        headers.get("x-forwarded-host", "").split(",")[0].strip()
        or headers.get("host", "").strip()
        or "127.0.0.1"
    )
    return f"{proto}://{host}", "/mcp"


def _extract_basic_auth(headers: Mapping[str, str]) -> tuple[str, str] | None:
    raw = headers.get("authorization", "")
    scheme, _, param = raw.strip().partition(" ")
    if scheme.lower() != "basic" or not param:
        return None
    try:
        decoded = base64.b64decode(param.strip()).decode("utf-8")
    except Exception:  # noqa: BLE001
        return None
    if ":" not in decoded:
        return None
    cid, secret = decoded.split(":", 1)
    return unquote(cid), unquote(secret)


def _render_authorize_html(
    *,
    action_path: str,
    client_id: str,
    redirect_uri: str,
    scope: str,
    state: str,
    code_challenge: str,
    code_challenge_method: str,
    csrf_nonce: str,
    error: str = "",
) -> bytes:
    err_html = (
        f'<p style="color:#b91c1c;font-weight:600;">{html.escape(error)}</p>' if error else ""
    )
    page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Authorize rig-gateway (mobile-safe)</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, sans-serif; max-width: 460px; margin: 40px auto; padding: 0 16px; color: #111827; }}
    .card {{ border: 1px solid #d1d5db; border-radius: 12px; padding: 20px; background: #fff; }}
    code {{ background: #f3f4f6; padding: 2px 6px; border-radius: 4px; word-break: break-all; }}
    input[type=password] {{ width: 100%; box-sizing: border-box; padding: 10px; margin: 8px 0 16px; border: 1px solid #9ca3af; border-radius: 8px; }}
    button {{ width: 100%; padding: 10px 14px; background: #111827; color: #fff; border: 0; border-radius: 8px; font-weight: 600; cursor: pointer; }}
  </style>
</head>
<body>
  <div class="card">
    <h2 style="margin-top:0;">Authorize rig-gateway</h2>
    <p>Profile: <code>mobile-safe</code> (read/check allowlist only)</p>
    <p>Client ID: <code>{html.escape(client_id)}</code></p>
    <p>Redirect URI: <code>{html.escape(redirect_uri)}</code></p>
    <p>Scope: <code>{html.escape(scope or "mcp")}</code></p>
    {err_html}
    <form method="post" action="{html.escape(action_path)}">
      <input type="hidden" name="client_id" value="{html.escape(client_id)}">
      <input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}">
      <input type="hidden" name="response_type" value="code">
      <input type="hidden" name="scope" value="{html.escape(scope)}">
      <input type="hidden" name="state" value="{html.escape(state)}">
      <input type="hidden" name="code_challenge" value="{html.escape(code_challenge)}">
      <input type="hidden" name="code_challenge_method" value="{html.escape(code_challenge_method)}">
      <input type="hidden" name="csrf_nonce" value="{html.escape(csrf_nonce)}">
      <label for="approval_code"><strong>Operator Approval Code</strong></label>
      <input id="approval_code" name="approval_code" type="password" required autocomplete="current-password">
      <button type="submit">Approve Connection</button>
    </form>
  </div>
</body>
</html>"""
    return page.encode("utf-8")


async def _send_json(
    send: Any,
    status_code: int,
    payload: Mapping[str, Any],
    *,
    extra_headers: Sequence[tuple[bytes, bytes]] = (),
) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = [
        (b"content-type", b"application/json; charset=utf-8"),
        (b"content-length", str(len(body)).encode("ascii")),
        (b"cache-control", b"no-store"),
        *extra_headers,
    ]
    await send({"type": "http.response.start", "status": status_code, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def _send_bytes(
    send: Any,
    status_code: int,
    body: bytes,
    *,
    content_type: bytes = b"text/html; charset=utf-8",
    extra_headers: Sequence[tuple[bytes, bytes]] = (),
) -> None:
    headers = [
        (b"content-type", content_type),
        (b"content-length", str(len(body)).encode("ascii")),
        (b"cache-control", b"no-store"),
        (b"x-frame-options", b"DENY"),
        *extra_headers,
    ]
    await send({"type": "http.response.start", "status": status_code, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def _read_request_body(receive: Any, *, max_bytes: int = 65536) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        message = await receive()
        if message["type"] != "http.request":
            break
        chunk = message.get("body", b"")
        total += len(chunk)
        if total > max_bytes:
            raise ValueError("Request body too large.")
        chunks.append(chunk)
        if not message.get("more_body", False):
            break
    return b"".join(chunks)


def _split_host_header(raw_host: str) -> tuple[str, str]:
    text = (raw_host or "").strip().lower()
    if not text:
        return "", ""
    if text.startswith("["):
        end = text.find("]")
        if end == -1:
            return "", ""
        host_only = text[: end + 1]
        rest = text[end + 1 :]
        port = rest[1:] if rest.startswith(":") else ""
        return host_only, port
    if ":" in text:
        host_only, port = text.rsplit(":", 1)
        return host_only, port
    return text, ""


def _is_host_allowed(raw_host: str, config: MobileSafeConfig) -> bool:
    host_only, _port = _split_host_header(raw_host)
    if not host_only:
        return False
    raw_lower = raw_host.strip().lower()

    patterns = list(config.allowed_hosts)
    if config.oauth and config.oauth.public_base_url:
        pub_host = (urlsplit(config.oauth.public_base_url).hostname or "").lower()
        if pub_host:
            patterns.extend((pub_host, f"{pub_host}:*"))

    for pat in patterns:
        p = pat.strip().lower()
        if not p:
            continue
        if raw_lower == p or host_only == p:
            return True
        if p.endswith(":*"):
            base = p[:-2]
            if base.startswith("*."):
                suffix = base[1:]  # '.ts.net'
                if host_only.endswith(suffix) and len(host_only) > len(suffix):
                    return True
            elif host_only == base:
                return True
        elif p.startswith("*."):
            suffix = p[1:]
            if host_only.endswith(suffix) and len(host_only) > len(suffix):
                return True
    return False


def wrap_mobile_safe_asgi(
    inner_app: Any,
    config: MobileSafeConfig,
    audit: AuditLogger,
    *,
    authenticator: MobileAuthenticator | None = None,
) -> Any:
    """Wrap an MCP Starlette/ASGI app with fail-closed 401 auth, OAuth 2.1, and JSONL audit."""
    config.validate_for_serve()
    auth = authenticator or MobileAuthenticator(config)

    well_known_as_paths = {
        "/.well-known/oauth-authorization-server",
        "/.well-known/oauth-authorization-server/mcp",
        "/mcp/.well-known/oauth-authorization-server",
        "/.well-known/openid-configuration",
        "/mcp/.well-known/openid-configuration",
    }
    well_known_pr_paths = {
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-protected-resource/mcp",
        "/mcp/.well-known/oauth-protected-resource",
    }
    authorize_paths = {"/mcp/oauth/authorize", "/oauth/authorize", "/authorize"}
    token_paths = {"/mcp/oauth/token", "/oauth/token", "/token"}

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await inner_app(scope, receive, send)
            return

        path = scope.get("path") or "/"
        method = (scope.get("method") or "GET").upper()
        headers = {
            k.decode("latin1").lower(): v.decode("latin1")
            for k, v in (scope.get("headers") or ())
        }

        if not _is_host_allowed(headers.get("host", ""), config):
            audit.write_event(
                event="http_host_guard",
                tool=f"{method} {path}",
                args_summary={"host": headers.get("host", "")},
                subject="unauthenticated",
                exit_code=421,
                status="denied",
                error="Disallowed Host header",
            )
            await _send_json(
                send,
                421,
                {"error": "misdirected_request", "error_description": "Invalid Host header."},
            )
            return

        # 1. Local minimal /healthz (redacts host identity unless authenticated).
        if path == "/healthz" and method == "GET":
            subject = auth.verify_authorization_header(headers.get("authorization"))
            if subject:
                token = CURRENT_AUTH_SUBJECT.set(subject)
                try:
                    await inner_app(scope, receive, send)
                finally:
                    CURRENT_AUTH_SUBJECT.reset(token)
                return
            await _send_json(
                send,
                200,
                {
                    "ok": True,
                    "service": "rig-gateway",
                    "version": __version__,
                    "profile": MOBILE_SAFE_PROFILE,
                    "auth_required": True,
                },
            )
            return

        # 2. OAuth 2.1 Discovery & Authorization Code + PKCE / Refresh / Client Credentials.
        if config.oauth is not None:
            origin, mcp_prefix = _public_origin_and_prefix(scope, config)
            resource_url = f"{origin}{mcp_prefix}"
            issuer_url = f"{origin}{mcp_prefix}"

            if path in well_known_pr_paths and method in ("GET", "OPTIONS"):
                await _send_json(
                    send,
                    200,
                    {
                        "resource": resource_url,
                        "authorization_servers": [issuer_url],
                        "bearer_methods_supported": ["header"],
                        "scopes_supported": ["mcp", "offline_access"],
                    },
                )
                return

            if path in well_known_as_paths and method in ("GET", "OPTIONS"):
                await _send_json(
                    send,
                    200,
                    {
                        "issuer": issuer_url,
                        "authorization_endpoint": f"{origin}{mcp_prefix}/oauth/authorize",
                        "token_endpoint": f"{origin}{mcp_prefix}/oauth/token",
                        "response_types_supported": ["code"],
                        "grant_types_supported": [
                            "authorization_code",
                            "refresh_token",
                            "client_credentials",
                        ],
                        "token_endpoint_auth_methods_supported": [
                            "client_secret_post",
                            "client_secret_basic",
                        ],
                        "code_challenge_methods_supported": ["S256"],
                        "scopes_supported": ["mcp", "offline_access"],
                    },
                )
                return

            if path in authorize_paths and method in ("GET", "POST"):
                if method == "GET":
                    qs = parse_qs(scope.get("query_string", b"").decode("utf-8", "replace"))
                    params = {k: (v[0] if v else "") for k, v in qs.items()}
                else:
                    try:
                        body_bytes = await _read_request_body(receive)
                    except ValueError:
                        await _send_json(send, 413, {"error": "invalid_request", "error_description": "Body too large"})
                        return
                    parsed_form = parse_qs(body_bytes.decode("utf-8", "replace"))
                    params = {k: (v[0] if v else "") for k, v in parsed_form.items()}

                client_id = params.get("client_id", "").strip()
                redirect_uri = params.get("redirect_uri", "").strip()
                response_type = params.get("response_type", "").strip()
                scope_str = params.get("scope", "mcp").strip() or "mcp"
                state = params.get("state", "")
                code_challenge = params.get("code_challenge", "").strip()
                code_challenge_method = params.get("code_challenge_method", "").strip()

                if not hmac.compare_digest(client_id.encode("utf-8"), config.oauth.client_id.encode("utf-8")):
                    await _send_json(send, 400, {"error": "unauthorized_client", "error_description": "Unknown client_id."})
                    return
                if not config.oauth.redirect_uri_allowed(redirect_uri):
                    await _send_json(
                        send,
                        400,
                        {"error": "invalid_request", "error_description": "Disallowed redirect_uri."},
                    )
                    return
                if response_type != "code":
                    await _send_json(
                        send,
                        400,
                        {"error": "unsupported_response_type", "error_description": "Expected response_type=code."},
                    )
                    return
                if not code_challenge or code_challenge_method != "S256":
                    await _send_json(
                        send,
                        400,
                        {"error": "invalid_request", "error_description": "PKCE S256 code_challenge is mandatory."},
                    )
                    return

                if method == "GET":
                    nonce = auth.create_csrf_nonce(
                        client_id=client_id,
                        redirect_uri=redirect_uri,
                        code_challenge=code_challenge,
                    )
                    html_bytes = _render_authorize_html(
                        action_path=path,
                        client_id=client_id,
                        redirect_uri=redirect_uri,
                        scope=scope_str,
                        state=state,
                        code_challenge=code_challenge,
                        code_challenge_method=code_challenge_method,
                        csrf_nonce=nonce,
                    )
                    await _send_bytes(send, 200, html_bytes)
                    return

                # POST approval submission
                issued_code = auth.approve_authorization_code(
                    csrf_nonce=params.get("csrf_nonce", ""),
                    approval_code=params.get("approval_code", ""),
                    client_id=client_id,
                    redirect_uri=redirect_uri,
                    code_challenge=code_challenge,
                    scope=scope_str,
                )
                if not issued_code:
                    audit.write_event(
                        event="oauth_authorize",
                        tool=path,
                        args_summary={"client_id": client_id, "redirect_uri": redirect_uri},
                        subject="unauthenticated",
                        exit_code=401,
                        status="unauthorized",
                        error="Invalid CSRF nonce or operator approval code",
                    )
                    nonce = auth.create_csrf_nonce(
                        client_id=client_id,
                        redirect_uri=redirect_uri,
                        code_challenge=code_challenge,
                    )
                    html_bytes = _render_authorize_html(
                        action_path=path,
                        client_id=client_id,
                        redirect_uri=redirect_uri,
                        scope=scope_str,
                        state=state,
                        code_challenge=code_challenge,
                        code_challenge_method=code_challenge_method,
                        csrf_nonce=nonce,
                        error="Approval failed: invalid operator approval code.",
                    )
                    await _send_bytes(send, 401, html_bytes)
                    return

                audit.write_event(
                    event="oauth_authorize",
                    tool=path,
                    args_summary={"client_id": client_id, "redirect_uri": redirect_uri, "scope": scope_str},
                    subject=f"oauth:{client_id}",
                    exit_code=0,
                    status="ok",
                )
                parsed_redir = urlsplit(redirect_uri)
                existing_q = parse_qs(parsed_redir.query, keep_blank_values=True)
                flat_q: list[tuple[str, str]] = [
                    (k, val) for k, vals in existing_q.items() for val in vals
                ]
                flat_q.append(("code", issued_code))
                if state:
                    flat_q.append(("state", state))
                target_location = urlunsplit(
                    (
                        parsed_redir.scheme,
                        parsed_redir.netloc,
                        parsed_redir.path,
                        urlencode(flat_q, quote_via=quote),
                        "",
                    )
                )
                await _send_bytes(
                    send,
                    302,
                    b"",
                    content_type=b"text/plain; charset=utf-8",
                    extra_headers=[(b"location", target_location.encode("utf-8"))],
                )
                return

            if path in token_paths and method == "POST":
                try:
                    body_bytes = await _read_request_body(receive)
                except ValueError:
                    await _send_json(send, 413, {"error": "invalid_request"})
                    return
                ctype = headers.get("content-type", "").lower()
                if "application/json" in ctype:
                    try:
                        loaded_body = json.loads(body_bytes.decode("utf-8") or "{}")
                        params = {str(k): str(v) for k, v in loaded_body.items() if v is not None}
                    except ValueError:
                        await _send_json(send, 400, {"error": "invalid_request"})
                        return
                else:
                    parsed_form = parse_qs(body_bytes.decode("utf-8", "replace"))
                    params = {k: (v[0] if v else "") for k, v in parsed_form.items()}

                basic = _extract_basic_auth(headers)
                client_id = basic[0] if basic else params.get("client_id", "").strip()
                client_secret = basic[1] if basic else params.get("client_secret", "").strip()
                grant_type = params.get("grant_type", "").strip()

                token_response: dict[str, Any] | None = None
                if grant_type == "authorization_code":
                    token_response = auth.exchange_authorization_code(
                        client_id=client_id,
                        client_secret=client_secret,
                        code=params.get("code", "").strip(),
                        redirect_uri=params.get("redirect_uri", "").strip(),
                        code_verifier=params.get("code_verifier", "").strip(),
                    )
                elif grant_type == "refresh_token":
                    token_response = auth.exchange_refresh_token(
                        client_id=client_id,
                        client_secret=client_secret,
                        refresh_token=params.get("refresh_token", "").strip(),
                    )
                elif grant_type == "client_credentials":
                    token_response = auth.exchange_client_credentials(
                        client_id=client_id,
                        client_secret=client_secret,
                        scope=params.get("scope", "mcp").strip(),
                    )
                else:
                    await _send_json(send, 400, {"error": "unsupported_grant_type"})
                    return

                if token_response is None:
                    audit.write_event(
                        event="oauth_token",
                        tool=path,
                        args_summary={"grant_type": grant_type, "client_id": client_id},
                        subject="unauthenticated",
                        exit_code=401,
                        status="unauthorized",
                        error="OAuth token exchange rejected",
                    )
                    await _send_json(
                        send,
                        401,
                        {"error": "invalid_grant", "error_description": "Invalid credentials or grant."},
                        extra_headers=[(b"www-authenticate", b'Bearer error="invalid_token"')],
                    )
                    return

                audit.write_event(
                    event="oauth_token",
                    tool=path,
                    args_summary={"grant_type": grant_type, "client_id": client_id},
                    subject=f"oauth:{client_id}",
                    exit_code=0,
                    status="ok",
                )
                await _send_json(send, 200, token_response)
                return

        # 3. Protected MCP endpoint (/mcp) and fail-closed default gate.
        subject = auth.verify_authorization_header(headers.get("authorization"))
        if subject is None:
            origin, mcp_prefix = _public_origin_and_prefix(scope, config)
            if config.oauth is not None:
                www_auth = (
                    f'Bearer realm="rig-gateway", '
                    f'resource_metadata="{origin}{mcp_prefix}/.well-known/oauth-protected-resource"'
                ).encode()
            else:
                www_auth = b'Bearer realm="rig-gateway"'
            audit.write_event(
                event="http_auth",
                tool=f"{method} {path}",
                args_summary={"path": path, "method": method},
                subject="unauthenticated",
                exit_code=401,
                status="unauthorized",
                error="Missing or invalid Bearer token",
            )
            await _send_json(
                send,
                401,
                {
                    "error": "unauthorized",
                    "error_description": "Authentication required (Bearer token or OAuth 2.0).",
                },
                extra_headers=[(b"www-authenticate", www_auth)],
            )
            return

        if path != "/mcp":
            await _send_json(send, 404, {"error": "not_found"})
            return

        ctx_token = CURRENT_AUTH_SUBJECT.set(subject)
        try:
            await inner_app(scope, receive, send)
        finally:
            CURRENT_AUTH_SUBJECT.reset(ctx_token)

    return app


def build_mobile_safe_http_app(
    mcp_server: Any,
    config: MobileSafeConfig,
    audit: AuditLogger,
    *,
    host: str = "127.0.0.1",
) -> Any:
    """Create a streamable-http ASGI app from *mcp_server* wrapped in mobile-safe auth."""
    import inspect

    app_factory = getattr(mcp_server, "streamable_http_app", None)
    if app_factory is None:
        raise RuntimeError("Installed MCP SDK does not expose streamable_http_app().")

    kwargs: dict[str, Any] = {}
    params = inspect.signature(app_factory).parameters
    if "host" in params:
        kwargs["host"] = host
    # Outer wrap_mobile_safe_asgi enforces strict Host validation with *.ts.net
    # subdomain support before any request reaches the MCP session manager.
    if "transport_security" in params:
        try:
            from mcp.server.transport_security import TransportSecuritySettings

            kwargs["transport_security"] = TransportSecuritySettings(
                enable_dns_rebinding_protection=False,
            )
        except ImportError:
            pass
    elif hasattr(mcp_server, "settings") and hasattr(mcp_server.settings, "transport_security"):
        try:
            from mcp.server.transport_security import TransportSecuritySettings

            mcp_server.settings.transport_security = TransportSecuritySettings(
                enable_dns_rebinding_protection=False,
            )
        except Exception:  # noqa: BLE001
            pass

    inner = app_factory(**kwargs)
    return wrap_mobile_safe_asgi(inner, config, audit)
