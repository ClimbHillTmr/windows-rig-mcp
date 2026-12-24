#!/usr/bin/env bash
# Shared Python 3.10+ and Tailscale CLI discovery for macOS rig-gateway launchers.
set -euo pipefail

rig_test_python() {
    local exe="$1"
    local require_pip="${2:-0}"
    if [[ -z "$exe" ]] || [[ ! -x "$exe" ]] || [[ "$exe" == *"/.gemini/python-runtime/"* ]]; then
        return 1
    fi
    local probe="import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"
    if [[ "$require_pip" == "1" ]]; then
        probe="import sys, pip; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"
    fi
    "$exe" -c "$probe" >/dev/null 2>&1
}

rig_find_python() {
    local root="${1:-}"
    local ignore_venv="${2:-0}"

    if [[ "$ignore_venv" != "1" ]] && [[ -n "$root" ]] && [[ -x "$root/.venv/bin/python" ]]; then
        if rig_test_python "$root/.venv/bin/python" 1; then
            printf '%s\n' "$root/.venv/bin/python"
            return 0
        fi
    fi

    if [[ -n "${RIG_PYTHON:-}" ]] && rig_test_python "$RIG_PYTHON" 0; then
        printf '%s\n' "$RIG_PYTHON"
        return 0
    fi

    local candidates=()
    local cmd
    for name in python3.13 python3.12 python3.11 python3.10 python3 python; do
        cmd="$(command -v "$name" 2>/dev/null || true)"
        [[ -n "$cmd" ]] && candidates+=("$cmd")
    done

    candidates+=(
        "/opt/homebrew/bin/python3.13"
        "/opt/homebrew/bin/python3.12"
        "/opt/homebrew/bin/python3.11"
        "/opt/homebrew/bin/python3.10"
        "/opt/homebrew/bin/python3"
        "/usr/local/bin/python3.13"
        "/usr/local/bin/python3.12"
        "/usr/local/bin/python3.11"
        "/usr/local/bin/python3.10"
        "/usr/local/bin/python3"
        "/opt/anaconda3/bin/python"
        "$HOME/miniconda3/bin/python"
        "$HOME/anaconda3/bin/python"
        "$HOME/.pyenv/shims/python3"
    )

    local fw
    for fw in /Library/Frameworks/Python.framework/Versions/3.*/bin/python3; do
        [[ -x "$fw" ]] && candidates+=("$fw")
    done

    local cand
    for cand in "${candidates[@]}"; do
        if rig_test_python "$cand" 0; then
            printf '%s\n' "$cand"
            return 0
        fi
    done

    return 1
}
