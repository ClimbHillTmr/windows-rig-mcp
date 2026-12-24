"""Shared path policy for the rig gateway.

The rule: **any** path that can cause a write, delete, or move must resolve
inside the approved sandbox root. Read-only paths are unrestricted by default
in the standard private-network profile, and strictly confined to explicit
allowed roots in the ``mobile-safe`` profile.

Two things this module is careful about, both learned the hard way:

1. ``startswith`` is not containment. ``C:\\rootX`` starts with ``C:\\root``
   (and ``/srv/rootX`` starts with ``/srv/root``). Every check resolves the
   path and compares *path components*.

2. The server runs on the filesystem it checks. Reject Windows reparse points
   and POSIX symlinks along restricted paths so links inside an approved
   directory cannot escape outside it.
"""
from __future__ import annotations

import ntpath
import os
import posixpath
import re
import stat
import sys
from collections.abc import Sequence
from pathlib import Path

ENV_VAR = "RIG_SANDBOX_ROOT"
_WIN32 = sys.platform == "win32"


def active_root() -> str:
    """The sandbox root in force *now*.

    Read from the environment on every call rather than cached at import. A
    cached copy is a second source of truth: the module that enforces the bound
    and the tool that reports it could then disagree, and `host_status` would be
    describing a policy that is not the one being applied. Resolution is
    cheap (a dict lookup) and the alternative is a silent divergence.
    """
    return os.environ.get(ENV_VAR, "").strip()


# Kept for callers that imported the old constant. Do not use in new code;
# prefer active_root(), which cannot go stale.
DEFAULT_ROOT = active_root()

# Drive-relative and UNC forms bypass naive prefix checks; reject them outright.
# Match a bare drive letter with nothing after it (C:, C:file.txt) but NOT a
# proper absolute path (C:\dir\file) -- the backslash after the colon is fine.
_SUSPECT = re.compile(r"^(\\\\|//|[\w]:($|[^\\/]))", re.IGNORECASE)
_WIN_DRIVE_ABS = re.compile(r"^[A-Za-z]:[\\/]")


def _is_ambiguous(raw: str) -> bool:
    """True for UNC, drive-relative, NUL-byte, and cross-OS ambiguous paths.

    Checks the raw input before normalisation, because ``ntpath.abspath``
    silently rewrites ``C:file.txt`` to ``C:\\file.txt`` -- resolving a
    drive-relative path against the wrong root instead of refusing it.
    """
    if not isinstance(raw, str) or "\x00" in raw:
        return True
    stripped = raw.strip()
    if not stripped:
        return True
    if _WIN32:
        text = stripped.replace("/", "\\")
        if text.startswith("\\\\"):
            return True
        return bool(_SUSPECT.match(text))
    # POSIX / macOS: reject UNC/double-slash roots, Windows drive-letter forms,
    # and backslash-separated traversal strings.
    if stripped.startswith(("\\\\", "//")) or "\\" in stripped:
        return True
    if _SUSPECT.match(stripped) or _WIN_DRIVE_ABS.match(stripped):
        return True
    return False


class PathDenied(ValueError):
    """Raised when a path falls outside an approved sandbox or read allowlist."""


def _norm(path: str) -> str:
    if _WIN32:
        return ntpath.normpath((path or "").replace("/", "\\")).rstrip("\\") or "\\"
    cleaned = (path or "").strip()
    if not cleaned:
        return ""
    normed = posixpath.normpath(cleaned)
    if normed.startswith("//"):
        return "//" + normed.lstrip("/")
    return normed.rstrip("/") or "/"


def is_contained(candidate: str, root: str) -> bool:
    """True iff *candidate* is *root* or lies beneath it, component-wise."""
    if not candidate or not root:
        return False
    if _is_ambiguous(candidate) or _is_ambiguous(root):
        return False
    cand, base = _norm(candidate), _norm(root)
    if _WIN32:
        try:
            rel = ntpath.relpath(cand, base)
        except ValueError:  # different drives
            return False
        if rel == os.curdir:
            return True
        return not rel.startswith("..") and not ntpath.isabs(rel)

    if not posixpath.isabs(cand) or not posixpath.isabs(base):
        return False
    try:
        rel = posixpath.relpath(cand, base)
    except ValueError:
        return False
    if rel == ".":
        return True
    return rel != ".." and not rel.startswith("../") and not posixpath.isabs(rel)


def _reject_links_within_root(absolute: str, abs_root: str, *, kind: str) -> None:
    """Reject reparse points (Windows) or symlinks/realpath escapes (POSIX)."""
    if _WIN32:
        target = Path(absolute)
        for part in (*reversed(target.parents), target):
            try:
                attributes = part.lstat().st_file_attributes
            except FileNotFoundError:
                break  # New file or directory beneath the checked prefix.
            if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise PathDenied(f"{kind} path crosses a reparse point: {part}")
        return

    root_path = Path(abs_root)
    target_path = Path(absolute)
    if root_path.is_symlink():
        raise PathDenied(f"{kind} root cannot be a symbolic link: {root_path}")
    try:
        rel_parts = target_path.relative_to(root_path).parts
    except ValueError as exc:
        raise PathDenied(f"Path {absolute!r} is outside root {abs_root!r}.") from exc

    cursor = root_path
    for part in rel_parts:
        cursor = cursor / part
        try:
            st = cursor.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(st.st_mode):
            raise PathDenied(f"{kind} path crosses a symlink: {cursor}")

    # Defense-in-depth: resolve OS-level parent aliases (such as /var -> /private/var
    # on macOS) on both sides and confirm canonical containment still holds.
    if root_path.exists():
        real_root = _norm(os.path.realpath(abs_root))
        real_target = _norm(os.path.realpath(absolute))
        if not is_contained(real_target, real_root):
            raise PathDenied(
                f"{kind} path {absolute!r} resolves to {real_target!r}, outside {real_root!r}."
            )


def resolve_write_path(path: str, root: str | None = None, *, must_exist: bool = False) -> str:
    """Return the absolute path for a write, or raise PathDenied.

    Call this immediately before *every* mutating operation. Do not cache the
    result across calls -- that is how TOCTOU bugs get in. ``root`` defaults to
    the live environment value; pass it explicitly only in tests.
    """
    root = active_root() if root is None else root
    if not root:
        raise PathDenied(
            "No sandbox root configured. Set RIG_SANDBOX_ROOT to the single "
            "directory this gateway is allowed to modify.")
    if _is_ambiguous(path):
        raise PathDenied(f"Path {path!r} uses a drive-relative, UNC, or invalid form; use an absolute path.")
    if _is_ambiguous(root):
        raise PathDenied(f"Configured sandbox root {root!r} is invalid; use an absolute native path.")

    if _WIN32:
        abs_root = _norm(root)
        absolute = _norm(ntpath.abspath(_norm(path)))
    else:
        if not posixpath.isabs(root):
            raise PathDenied(f"Sandbox root {root!r} must be an absolute path.")
        abs_root = _norm(posixpath.abspath(root))
        absolute = _norm(posixpath.abspath(path))

    if not is_contained(absolute, abs_root):
        raise PathDenied(
            f"Path {path!r} normalises to {absolute!r}, which is outside the sandbox "
            f"root {abs_root!r}. Writes are confined to that root by policy.")
    _reject_links_within_root(absolute, abs_root, kind="Write")
    if must_exist and not os.path.exists(absolute):
        raise PathDenied(f"Path {absolute!r} does not exist.")
    return absolute


def resolve_read_path(path: str) -> str:
    """Normalise a read path. Unrestricted, but still absolute and explicit."""
    if _is_ambiguous(path):
        raise PathDenied(f"Path {path!r} uses a drive-relative, UNC, or invalid form; use an absolute path.")
    if _WIN32:
        return _norm(ntpath.abspath(_norm(path)))
    return _norm(posixpath.abspath(path))


def resolve_allowed_read_path(
    path: str,
    allowed_roots: Sequence[str],
    *,
    must_exist: bool = False,
) -> str:
    """Resolve *path* only if it stays within at least one *allowed_roots* entry.

    Used by ``--profile mobile-safe`` so public/mobile callers cannot read outside
    explicitly whitelisted directories or traverse symlinks out of them.
    """
    roots = [r.strip() for r in allowed_roots if isinstance(r, str) and r.strip()]
    if not roots:
        raise PathDenied(
            "No allowed read roots configured. Set allowed_read_roots (or "
            "RIG_MOBILE_READ_ROOTS) before reading files in mobile-safe mode."
        )
    if _is_ambiguous(path):
        raise PathDenied(f"Path {path!r} uses an ambiguous or invalid form; supply an explicit absolute path.")

    pathmod = ntpath if _WIN32 else posixpath
    raw_norm = _norm(path)
    if not pathmod.isabs(raw_norm):
        raise PathDenied(
            f"Relative path {path!r} is refused in restricted read mode; supply an explicit absolute path."
        )
    absolute = _norm(pathmod.abspath(raw_norm))

    last_link_error: PathDenied | None = None
    for raw_root in roots:
        if _is_ambiguous(raw_root):
            continue
        norm_root = _norm(raw_root)
        if not pathmod.isabs(norm_root):
            continue
        abs_root = _norm(pathmod.abspath(norm_root))
        if not is_contained(absolute, abs_root):
            continue
        try:
            _reject_links_within_root(absolute, abs_root, kind="Read")
        except PathDenied as exc:
            last_link_error = exc
            continue
        if must_exist and not os.path.exists(absolute):
            raise PathDenied(f"Path {absolute!r} does not exist.")
        return absolute

    if last_link_error is not None:
        raise last_link_error
    raise PathDenied(
        f"Path {path!r} normalises to {absolute!r}, which is outside all allowed read roots."
    )


def describe_policy(root: str | None = None) -> dict:
    """Report the live policy. Callers show this instead of asserting safety."""
    root = active_root() if root is None else root
    return {
        "sandbox_root": root or "(unset -- all writes will be refused)",
        "writes_confined_to_root": bool(root),
        "reads_unrestricted": True,
        "rule": "component-wise containment; a prefix match is not containment",
    }
