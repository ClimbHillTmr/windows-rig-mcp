"""The session identity must be readable, or the wrong session is undiagnosable.

The deployment once ran as SYSTEM in session 0 for weeks. Every status tool said
the host was healthy; a printer API said "no printer" and read like a driver
fault. These tests pin the facts that distinguish those two machines.
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rig_gateway.context import identity  # noqa: E402

_REQUIRED = ("machine", "user", "session_id", "session_name", "session_state",
             "interactive", "integrity", "elevated", "platform")


class IdentityShapeTests(unittest.TestCase):
    def test_reports_every_field_callers_reason_about(self):
        result = identity()
        for key in _REQUIRED:
            self.assertIn(key, result, f"identity() lost {key}")

    def test_interactive_is_a_real_bool(self):
        """Callers branch on this; a truthy string would be a value, not a flag."""
        self.assertIsInstance(identity()["interactive"], bool)

    def test_recomputed_not_cached(self):
        """A cached session is a second source of truth; the object must be fresh."""
        first = identity()
        second = identity()
        self.assertIsNot(first, second)


@unittest.skipUnless(os.name == "nt", "session APIs are Windows-only")
class WindowsSessionTests(unittest.TestCase):
    def test_session_id_is_an_int(self):
        self.assertIsInstance(identity()["session_id"], int)

    def test_session_name_is_text_not_a_control_byte(self):
        """WTSWinStationName is info class 6; class 4 (SessionId) decodes to '\\x01'."""
        name = identity()["session_name"]
        if name is not None:
            self.assertTrue(name.isprintable(), f"implausible session name {name!r}")

    def test_integrity_is_known(self):
        self.assertIn(identity()["integrity"], ("medium", "high", "system", "protected", "unknown"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
