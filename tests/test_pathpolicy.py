"""Tests for the write-sandbox and restricted-read path policy.

These are the security boundary, so they are adversarial rather than happy-path:
a test that only proves "the allowed path worked" cannot catch a containment
regression. Every case below is an attempt to escape an approved root.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rig_gateway.pathpolicy import (  # noqa: E402
    PathDenied,
    describe_policy,
    is_contained,
    resolve_allowed_read_path,
    resolve_read_path,
    resolve_write_path,
)

WIN_ROOT = r"C:\approved\root"
POSIX_ROOT = "/approved/root"


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 drive-letter path semantics")
class ContainmentTests(unittest.TestCase):
    def test_prefix_is_not_containment(self):
        """The bug this whole module exists to prevent."""
        self.assertFalse(is_contained(r"C:\approved\rootX", WIN_ROOT))
        self.assertFalse(is_contained(r"C:\approved\root2\sub", WIN_ROOT))
        self.assertTrue(is_contained(r"C:\approved\root\sub\file.txt", WIN_ROOT))

    def test_root_itself_is_contained(self):
        self.assertTrue(is_contained(WIN_ROOT, WIN_ROOT))

    def test_normalisation(self):
        self.assertTrue(is_contained(r"C:\approved\root\sub\..\ok.txt", WIN_ROOT))
        self.assertFalse(is_contained(r"C:\approved\root\..\escape.txt", WIN_ROOT))

    def test_other_drive_rejected(self):
        self.assertFalse(is_contained(r"D:\approved\root\a.txt", WIN_ROOT))

    def test_empty_inputs_rejected(self):
        self.assertFalse(is_contained("", WIN_ROOT))
        self.assertFalse(is_contained(WIN_ROOT, ""))


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 drive-letter and NTFS junction semantics")
class WritePathTests(unittest.TestCase):
    def test_reparse_point_is_refused_before_creating_a_file(self):
        import _winapi

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "data"
            directory.mkdir()
            junction = root / "alias"
            _winapi.CreateJunction(str(directory), str(junction))
            with self.assertRaisesRegex(PathDenied, "reparse point"):
                resolve_write_path(str(junction / "new.txt"), str(root))

    def assert_allowed(self, path: str) -> None:
        resolve_write_path(path, WIN_ROOT)  # must not raise

    def assert_denied(self, path: str) -> None:
        with self.assertRaises(PathDenied, msg=f"should have denied {path!r}"):
            resolve_write_path(path, WIN_ROOT)

    def test_allows_paths_inside_root(self):
        for path in (WIN_ROOT, WIN_ROOT + r"\a.txt", WIN_ROOT + r"\sub\dir\deep\file.bin"):
            with self.subTest(path=path):
                self.assert_allowed(path)

    def test_denies_sibling_prefix(self):
        for path in (r"C:\approved\rootX\a.txt", r"C:\approved\root2", r"C:\approved\root-2\x"):
            with self.subTest(path=path):
                self.assert_denied(path)

    def test_denies_escape_attempts(self):
        for path in (r"C:\approved\root\..\..\Windows\Temp\x",
                     r"C:\Windows\System32\drivers\etc\hosts",
                     r"..\..\sneaky.txt"):
            with self.subTest(path=path):
                self.assert_denied(path)

    def test_denies_ambiguous_forms(self):
        for path in (r"\\server\share\x", r"//server/share/x", r"C:relative.txt"):
            with self.subTest(path=path):
                self.assert_denied(path)

    def test_fails_closed_without_configured_root(self):
        """Unconfigured sandbox must refuse writes, not allow them."""
        for path in (WIN_ROOT + r"\a.txt", r"C:\Windows\x"):
            with self.subTest(path=path):
                with self.assertRaises(PathDenied):
                    resolve_write_path(path, "")

    def test_error_message_names_the_boundary(self):
        with self.assertRaises(PathDenied) as ctx:
            resolve_write_path(r"C:\Windows\x", WIN_ROOT)
        message = str(ctx.exception)
        self.assertIn(repr(WIN_ROOT).strip("'"), message)
        self.assertIn("sandbox root", message)


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 path normalisation")
class ReadPathTests(unittest.TestCase):
    def test_reads_are_not_sandboxed(self):
        self.assertEqual(resolve_read_path(r"C:\Windows\System32"), r"C:\Windows\System32")

    def test_reads_still_reject_ambiguous_forms(self):
        with self.assertRaises(PathDenied):
            resolve_read_path(r"C:file.txt")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX / macOS path and symlink semantics")
class PosixPathPolicyTests(unittest.TestCase):
    def test_posix_prefix_is_not_containment(self):
        self.assertFalse(is_contained("/approved/rootX", POSIX_ROOT))
        self.assertFalse(is_contained("/approved/root2/sub", POSIX_ROOT))
        self.assertTrue(is_contained("/approved/root/sub/file.txt", POSIX_ROOT))
        self.assertTrue(is_contained(POSIX_ROOT, POSIX_ROOT))

    def test_posix_normalisation_and_traversal(self):
        self.assertTrue(is_contained("/approved/root/sub/../ok.txt", POSIX_ROOT))
        self.assertFalse(is_contained("/approved/root/../escape.txt", POSIX_ROOT))
        self.assertFalse(is_contained("relative/path.txt", POSIX_ROOT))

    def test_posix_write_confinement_and_symlink_escape_refused(self):
        with tempfile.TemporaryDirectory(prefix="rig_posix_policy_") as tmp:
            outside = Path(tempfile.mkdtemp(prefix="rig_posix_out_"))
            try:
                root = Path(tmp)
                allowed = resolve_write_path(str(root / "sub" / "ok.txt"), str(root))
                self.assertEqual(allowed, str(root / "sub" / "ok.txt"))

                escape_link = root / "alias"
                os.symlink(outside, escape_link)
                with self.assertRaisesRegex(PathDenied, "symlink"):
                    resolve_write_path(str(escape_link / "new.txt"), str(root))

                for bad in (
                    str(root) + "X/a.txt",
                    str(root / ".." / "escape.txt"),
                    "/etc/hosts",
                    "//server/share/x",
                    r"\\server\share\x",
                    "C:relative.txt",
                    str(root / "bad\x00.txt"),
                ):
                    with self.subTest(bad=bad):
                        with self.assertRaises(PathDenied):
                            resolve_write_path(bad, str(root))
            finally:
                import shutil

                shutil.rmtree(outside, ignore_errors=True)

    def test_posix_restricted_read_allowlist_blocks_traversal_and_symlinks(self):
        with tempfile.TemporaryDirectory(prefix="rig_ro_root_") as tmp:
            outside = Path(tempfile.mkdtemp(prefix="rig_ro_out_"))
            try:
                root = Path(tmp)
                good = root / "notes.md"
                good.write_text("safe", encoding="utf-8")
                secret = outside / "secret.txt"
                secret.write_text("nope", encoding="utf-8")
                link = root / "leak.txt"
                os.symlink(secret, link)

                self.assertEqual(
                    resolve_allowed_read_path(str(good), [str(root)], must_exist=True),
                    str(good),
                )
                for forbidden in (
                    str(secret),
                    str(root / ".." / outside.name / "secret.txt"),
                    "notes.md",  # relative path refused
                    str(link),   # symlink escape refused
                ):
                    with self.subTest(forbidden=forbidden):
                        with self.assertRaises(PathDenied):
                            resolve_allowed_read_path(forbidden, [str(root)], must_exist=True)
            finally:
                import shutil

                shutil.rmtree(outside, ignore_errors=True)


class PolicyReportTests(unittest.TestCase):
    def test_report_states_the_boundary(self):
        active = WIN_ROOT if sys.platform == "win32" else POSIX_ROOT
        report = describe_policy(active)
        self.assertTrue(report["writes_confined_to_root"])
        self.assertEqual(report["sandbox_root"], active)

    def test_report_is_honest_when_unconfigured(self):
        report = describe_policy("")
        self.assertFalse(report["writes_confined_to_root"])
        self.assertIn("unset", report["sandbox_root"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
