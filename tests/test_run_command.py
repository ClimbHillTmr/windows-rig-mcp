"""Real process regressions, with an independent watchdog for old PIPE hangs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from rig_gateway import server


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="rig_command_test_")
        self.root = Path(self.temp.name)
        self.env = patch.dict(os.environ, {"RIG_ALLOW_TIER3": "1"})
        self.env.start()
        self.children = []

    def tearDown(self):
        for pid_file in self.root.glob("*.pid"):
            try:
                self.children.append(psutil.Process(int(pid_file.read_text())))
            except (ValueError, psutil.NoSuchProcess):
                pass
        for child in self.children:
            try:
                child.kill()
            except psutil.NoSuchProcess:
                pass
        psutil.wait_procs(self.children, timeout=2)
        self.env.stop()
        self.temp.cleanup()

    def command(self, name, source):
        script = self.root / (name + ".py")
        script.write_text(source, encoding="utf-8")
        args = [sys.executable, "-I", str(script)]
        if os.name == "nt":
            return subprocess.list2cmdline(args)
        import shlex
        return shlex.join(args)

    def run_bounded(self, command, **kwargs):
        """Isolate the gateway call so a regression cannot hang the test runner."""
        worker = self.root / "worker.py"
        result_file = self.root / "result.json"
        worker.write_text(
            "import sys,json\nfrom pathlib import Path\n"
            f"sys.path.insert(0,{str(ROOT)!r})\n"
            "from rig_gateway.server import run_command\n"
            f"result=run_command({command!r},**{kwargs!r})\n"
            f"Path({str(result_file)!r}).write_text(json.dumps(result),encoding='utf-8')\n",
            encoding="utf-8",
        )
        with (self.root / "worker.log").open("wb") as log:
            proc = subprocess.Popen([sys.executable, "-I", str(worker)],
                                    stdout=log, stderr=log, stdin=subprocess.DEVNULL)
            try:
                code = proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                parent = psutil.Process(proc.pid)
                self.children.extend(parent.children(recursive=True))
                proc.kill()
                proc.wait(timeout=2)
                self.fail("run_command exceeded independent 8s watchdog")
        self.assertEqual(code, 0, (self.root / "worker.log").read_text(errors="replace"))
        return json.loads(result_file.read_text(encoding="utf-8"))

    def test_stdout_stderr_and_nonzero_exit(self):
        command = self.command("normal", "import sys\nprint('OUT')\nprint('ERR',file=sys.stderr)\nsys.exit(7)\n")
        result = self.run_bounded(command, timeout_s=3)
        self.assertEqual(result["returncode"], 7)
        self.assertEqual(result["stdout"].strip(), "OUT")
        self.assertEqual(result["stderr"].strip(), "ERR")
        self.assertFalse(result["timed_out"])

    def test_timeout_reaps_child_and_preserves_partial_output(self):
        pid_file = self.root / "sleeper.pid"
        command = self.command("sleeper", "import os,time\nfrom pathlib import Path\n"
                               f"Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
                               "print('BEFORE_TIMEOUT',flush=True)\ntime.sleep(30)\n")
        result = self.run_bounded(command, timeout_s=1)
        self.assertTrue(result["timed_out"])
        self.assertLess(result["elapsed_s"], 4)
        self.assertIn("BEFORE_TIMEOUT", result["stdout"])
        self.assertIsNotNone(result["returncode"])
        self.assertEqual(result["cleanup_pending_pids"], [])
        self.assertFalse(psutil.pid_exists(int(pid_file.read_text())))

    def test_exited_parent_does_not_wait_for_inherited_output_handles(self):
        pid_file = self.root / "background.pid"
        command = self.command("background", "import subprocess,sys\nfrom pathlib import Path\n"
                               "p=subprocess.Popen([sys.executable,'-I','-c','import time; time.sleep(30)'])\n"
                               f"Path({str(pid_file)!r}).write_text(str(p.pid))\nprint('LAUNCHED',flush=True)\n")
        result = self.run_bounded(command, timeout_s=2)
        self.assertEqual(result["returncode"], 0)
        self.assertFalse(result["timed_out"])
        self.assertLess(result["elapsed_s"], 2)
        self.assertIn("LAUNCHED", result["stdout"])
        self.assertTrue(psutil.pid_exists(int(pid_file.read_text())))

    def test_stdin_is_eof(self):
        command = self.command("stdin", "import sys\nprint('EOF' if not sys.stdin.read() else 'INPUT')\n")
        result = self.run_bounded(command, timeout_s=2)
        self.assertEqual(result["stdout"].strip(), "EOF")
        self.assertFalse(result["timed_out"])

    def test_output_is_bounded_and_invalid_bytes_do_not_drop_result(self):
        command = self.command("output", "import os\nos.write(1,b'x'*100000+b'TAIL')\nos.write(2,b'\\xff\\x81\\xfe')\n")
        result = self.run_bounded(command, timeout_s=3)
        self.assertEqual(result["returncode"], 0)
        self.assertEqual(len(result["stdout"]), 8000)
        self.assertTrue(result["stdout"].endswith("TAIL"))
        self.assertTrue(result["stdout_truncated"])
        self.assertTrue(result["stderr"])

    def test_legacy_timeout_is_honoured(self):
        command = self.command("legacy", "import time\nprint('LEGACY',flush=True)\ntime.sleep(30)\n")
        result = self.run_bounded(command, timeout=1)
        self.assertEqual(result["timeout_s"], 1)
        self.assertTrue(result["timed_out"])
        self.assertLess(result["elapsed_s"], 4)

    def test_default_timeout(self):
        result = self.run_bounded("echo DEFAULT")
        self.assertEqual(result["timeout_s"], 60)
        self.assertFalse(result["timed_out"])

    def test_invalid_or_conflicting_timeout_never_starts_process(self):
        for kwargs in ({"timeout_s": 0}, {"timeout": -1}, {"timeout_s": True},
                       {"timeout_s": 1, "timeout": 2}):
            with self.subTest(kwargs=kwargs), patch("subprocess.Popen") as popen:
                with self.assertRaises(server.Denied):
                    server.run_command("echo DENIED", **kwargs)
                popen.assert_not_called()

    def test_tier3_gate_still_precedes_execution(self):
        with patch.dict(os.environ, {"RIG_ALLOW_TIER3": "0"}), patch("subprocess.Popen") as popen:
            with self.assertRaises(server.Denied):
                server.run_command("echo DENIED")
            popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
