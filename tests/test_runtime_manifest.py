"""The manifest is how management identifies *this* process.

Command-line matching killed the operator script performing the match. These
tests pin the record that replaces it: written atomically, readable without
guessing, and stale when the named process is gone.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rig_gateway import runtime  # noqa: E402


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="rig_manifest_"))
        self._env = dict(os.environ)
        os.environ["RIG_RUNTIME_MANIFEST"] = str(self.dir / "runtime.json")

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_write_then_read_round_trips_the_running_instance(self):
        path = runtime.write(host="100.64.0.1", port=8099, transport="streamable-http")
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["pid"], os.getpid())
        self.assertEqual(payload["schema"], runtime.SCHEMA)
        self.assertEqual(payload["port"], 8099)
        self.assertTrue(payload["written_at"])

    def test_write_is_atomic_and_leaves_no_temp_files(self):
        runtime.write(host="127.0.0.1", port=1, transport="stdio")
        leftovers = [p.name for p in self.dir.iterdir() if p.name != "runtime.json"]
        self.assertEqual(leftovers, [], f"atomic replace left {leftovers}")

    def test_status_matches_this_process(self):
        runtime.write(host="127.0.0.1", port=1, transport="stdio")
        state = runtime.status()
        self.assertTrue(state["present"])
        self.assertTrue(state["matches_this_process"])
        self.assertFalse(state["stale"])

    def test_status_marks_a_dead_pid_stale(self):
        (self.dir / "runtime.json").write_text(
            json.dumps({"schema": runtime.SCHEMA, "pid": 999999,
                        "written_at": "whenever"}), encoding="utf-8")
        state = runtime.status()
        self.assertTrue(state["present"])
        self.assertFalse(state["matches_this_process"])
        self.assertTrue(state["stale"])

    def test_corrupt_manifest_is_reported_not_raised(self):
        (self.dir / "runtime.json").write_text("{not json", encoding="utf-8")
        self.assertIsNone(runtime.read())
        state = runtime.status()
        self.assertFalse(state["present"])
        self.assertIn("note", state)

    def test_recycled_pid_with_mismatched_create_time_is_marked_stale(self):
        if runtime._process_create_time() is None:
            self.skipTest("psutil not installed in current interpreter")
        (self.dir / "runtime.json").write_text(
            json.dumps({
                "schema": runtime.SCHEMA,
                "pid": os.getpid(),
                "process_create_time": 1.0,
                "written_at": "whenever",
            }),
            encoding="utf-8",
        )
        state = runtime.status()
        self.assertTrue(state["present"])
        self.assertFalse(state["matches_this_process"])
        self.assertTrue(state["stale"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
