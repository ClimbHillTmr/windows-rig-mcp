"""Generate manifest.sha256 for a release package.

The manifest describes the bytes shipped in the release ZIP, so the installer
can verify what arrived without keeping a hand-edited hash table in
Deploy-OnRig.ps1. A source checkout has no manifest; in that case Deploy-OnRig
skips per-file verification and the release ZIP checksum remains the boundary.
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

PATTERNS = (
    "rig_gateway/*.py",
    "pyproject.toml",
    "README.md",
    "README.en.md",
    "LICENSE",
    "*.cmd",
    "*.command",
    "deploy/*.ps1",
    "deploy/*.cmd",
    "deploy/*.py",
    "deploy/macos/*.py",
    "deploy/macos/*.sh",
    "deploy/operator-panel/*",
    "skills/rig-remote-ops/SKILL.md",
    "skills/rig-remote-ops/scripts/*.py",
)


SKIP_NAMES = ("Deploy-Local-", "Recover-RigGateway.", "oneclick.settings.")


def package_files(root: Path) -> list[Path]:
    seen: set[Path] = set()
    files: list[Path] = []
    for pattern in PATTERNS:
        for path in sorted(root.glob(pattern)):
            if not path.is_file() or path.name == "manifest.sha256":
                continue
            if any(path.name.startswith(prefix) for prefix in SKIP_NAMES):
                continue
            resolved = path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            files.append(path)
    return files


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    files = package_files(root)
    if not files:
        raise SystemExit(f"No package files found under {root}")
    lines = []
    for path in files:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        relative = path.relative_to(root).as_posix()
        lines.append(f"{digest}  {relative}")
    (root / "manifest.sha256").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"Wrote {root / 'manifest.sha256'} ({len(lines)} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
