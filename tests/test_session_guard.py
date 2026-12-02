"""Desktop tools must refuse a non-interactive session by name.

Before this guard the tools reached pyautogui (or a vendor API) and failed
somewhere that described the symptom, not the cause. These tests assert the
refusal names the session and happens before any desktop import.
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rig_gateway import server  # noqa: E402

_SESSION_ZERO = {
    "platform": "Windows 10", "machine": "RIG", "user": "NT AUTHORITY\\SYSTEM",
    "session_id": 0, "session_name": "Services", "session_state": "active",
    "interactive": False, "integrity": "system", "elevated": True,
}


class SessionGuardTests(unittest.TestCase):
    def setUp(self):
        self._env = dict(os.environ)
        os.environ["RIG_ALLOW_TIER3"] = "1"

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)

    def _assert_refused(self, callable_, *args, **kwargs):
        with mock.patch("rig_gateway.server.identity", return_value=_SESSION_ZERO):
            with self.assertRaises(server.Denied) as caught:
                callable_(*args, **kwargs)
        message = str(caught.exception)
        self.assertIn("SESSION_NOT_INTERACTIVE", message)
        self.assertIn("session 0", message)
        self.assertIn("NT AUTHORITY\\SYSTEM", message)

    def test_capture_screen_refuses_session_zero(self):
        self._assert_refused(server.capture_screen, quality=50, monitor=1)

    def test_type_text_refuses_session_zero(self):
        self._assert_refused(server.type_text, text="hello")

    def test_press_keys_refuses_session_zero(self):
        self._assert_refused(server.press_keys, keys="win,r")

    def test_guard_reports_the_session_instead_of_importing_pyautogui(self):
        """The refusal must come first: pyautogui may be absent on a server install."""
        with mock.patch("rig_gateway.server.identity", return_value=_SESSION_ZERO):
            with mock.patch.dict(sys.modules, {"pyautogui": None}):
                with self.assertRaises(server.Denied) as caught:
                    server.capture_screen(monitor=1)
        self.assertIn("SESSION_NOT_INTERACTIVE", str(caught.exception))

    def test_interactive_identity_passes_the_guard(self):
        interactive = dict(_SESSION_ZERO, session_id=1, session_name="Console",
                           interactive=True, user="RIG\\admin")
        with mock.patch("rig_gateway.server.identity", return_value=interactive):
            self.assertEqual(server._require_interactive("probe")["session_id"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
