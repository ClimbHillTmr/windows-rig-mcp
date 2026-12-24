#!/usr/bin/env bash
# launchd LaunchAgent runner for rig-gateway on macOS.
# Rotates startup-logs (keeps newest 40), waits for non-loopback bind IPs if
# configured, and execs the isolated .venv Python process so launchd tracks the
# real gateway PID directly.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

ROOT="${RIG_ROOT:-$DEFAULT_ROOT}"
BIND_IP="${RIG_BIND_IP:-127.0.0.1}"
PORT="${RIG_PORT:-8099}"
PROFILE="${RIG_PROFILE:-standard}"
TIER="${RIG_TIER:-1}"
SANDBOX_ROOT="${RIG_SANDBOX_ROOT:-}"
MOBILE_CONFIG="${RIG_MOBILE_CONFIG:-}"
AUDIT_LOG="${RIG_AUDIT_LOG:-}"

export RIG_AUTOSTART_MODE="${RIG_AUTOSTART_MODE:-launchd}"
export RIG_AUTOSTART_TASK="${RIG_AUTOSTART_TASK:-com.rig-gateway.agent}"

if [[ "$PROFILE" == "standard" ]]; then
    if [[ "$TIER" -ge 2 ]] && [[ -z "$SANDBOX_ROOT" ]]; then
        echo "Tier 2/3 requires RIG_SANDBOX_ROOT; refusing to use installation root." >&2
        exit 1
    fi
    if [[ "$TIER" == "3" ]] && [[ "${RIG_ALLOW_TIER3:-0}" != "1" ]]; then
        echo "Tier 3 requires RIG_ALLOW_TIER3=1 in LaunchAgent environment." >&2
        exit 1
    fi
    if [[ -n "$SANDBOX_ROOT" ]]; then
        mkdir -p "$SANDBOX_ROOT"
        export RIG_SANDBOX_ROOT="$SANDBOX_ROOT"
    fi
fi

LOG_DIR="$ROOT/startup-logs"
mkdir -p "$LOG_DIR"

# Keep newest 40 log files (matching Windows Run-Task.ps1 log rotation).
python3_or_fallback=""
if [[ -x "$ROOT/.venv/bin/python" ]]; then
    python3_or_fallback="$ROOT/.venv/bin/python"
else
    # shellcheck source=common.sh
    source "$SCRIPT_DIR/common.sh"
    python3_or_fallback="$(rig_find_python "$ROOT" 0 || true)"
fi

if [[ -z "$python3_or_fallback" ]]; then
    echo "No runnable Python 3.10+ interpreter found for rig-gateway under $ROOT" >&2
    exit 1
fi

"$python3_or_fallback" - "$LOG_DIR" <<'PY'
import pathlib, sys
log_dir = pathlib.Path(sys.argv[1])
logs = sorted(log_dir.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
for stale in logs[40:]:
    try:
        stale.unlink()
    except OSError:
        pass
PY

STAMP="$(date +%Y%m%d-%H%M%S)"
OUT_LOG="$LOG_DIR/$STAMP.stdout.log"
ERR_LOG="$LOG_DIR/$STAMP.stderr.log"
printf 'mode=%s profile=%s tier=%s bind=%s port=%s task=%s\n' \
    "$RIG_AUTOSTART_MODE" "$PROFILE" "$TIER" "$BIND_IP" "$PORT" "$RIG_AUTOSTART_TASK" >"$ERR_LOG"

# Wait for non-loopback bind interface (e.g., Tailscale utun) up to 120s at login.
if [[ "$BIND_IP" != 127.* ]] && [[ "$BIND_IP" != "::1" ]] && [[ "$BIND_IP" != "localhost" ]]; then
    ready=0
    for _ in $(seq 1 24); do
        if ifconfig 2>/dev/null | grep -Fq "inet $BIND_IP "; then
            ready=1
            break
        fi
        sleep 5
    done
    if [[ "$ready" != "1" ]]; then
        echo "Bind address $BIND_IP did not appear within 120 seconds." >>"$ERR_LOG"
        exit 1
    fi
fi

ARGS=(-m rig_gateway.server --transport streamable-http --host "$BIND_IP" --port "$PORT" --profile "$PROFILE")
if [[ "$PROFILE" == "mobile-safe" ]]; then
    [[ -n "$MOBILE_CONFIG" ]] && ARGS+=(--mobile-config "$MOBILE_CONFIG")
    [[ -n "$AUDIT_LOG" ]] && ARGS+=(--audit-log "$AUDIT_LOG")
else
    if [[ "$TIER" == "2" ]]; then
        ARGS+=(--enable-tier2)
    elif [[ "$TIER" == "3" ]]; then
        ARGS+=(--enable-tier3)
    fi
fi

cd "$ROOT"
exec "$python3_or_fallback" "${ARGS[@]}" >>"$OUT_LOG" 2>>"$ERR_LOG"
