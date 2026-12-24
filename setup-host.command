#!/usr/bin/env bash
# macOS Host launcher for rig-gateway (Install / Upgrade / Status / Export / Doctor / Funnel / Uninstall).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=deploy/macos/common.sh
source "$ROOT_DIR/deploy/macos/common.sh"

PY_EXE="$(rig_find_python "$ROOT_DIR" 0 || true)"
if [[ -z "$PY_EXE" ]]; then
    echo "Error: Python 3.10+ is required on macOS (install via Homebrew 'brew install python@3.12' or python.org)." >&2
    exit 1
fi

exec "$PY_EXE" "$ROOT_DIR/deploy/macos/macos_ops.py" host "$@"
