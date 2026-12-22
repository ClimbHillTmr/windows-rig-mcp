"""Regression tests for one-click Windows PC deployment upgrades."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "skills" / "rig-remote-ops" / "scripts"))


class PureAsciiScriptGuardTests(unittest.TestCase):
    """Windows PowerShell 5.1 reads BOM-less .ps1 files in the OEM/ANSI codepage.

    Keeping every shipped .ps1 and .cmd pure ASCII guarantees identical parsing on
    Chinese (CP936), Japanese (CP932), and Western Windows installations.
    """

    def test_all_shipped_powershell_and_cmd_files_are_pure_ascii(self):
        offenders = []
        for pattern in ("*.cmd", "deploy/*.ps1", "deploy/*.cmd", "deploy/operator-panel/*.ps1",
                        "deploy/operator-panel/*.cmd", "tests/*.ps1"):
            for path in sorted(ROOT.glob(pattern)):
                data = path.read_bytes()
                non_ascii = [i for i, b in enumerate(data) if b > 127]
                if non_ascii:
                    offenders.append(f"{path.relative_to(ROOT)} ({len(non_ascii)} non-ASCII bytes)")
        self.assertEqual(offenders, [], f"Non-ASCII bytes in scripts break PS 5.1: {offenders}")


class SetupConnectionUpgradeTests(unittest.TestCase):
    def setUp(self):
        import setup_connection

        self.conn = setup_connection
        self.record = {
            "host": "100.64.0.42",
            "port": 8100,
            "tier": 2,
            "hostname": "DESKTOP-RIG",
            "sandbox": r"C:\Users\admin\Desktop\TestSim",
        }

    def test_decode_record_tolerates_surrounding_quotes_and_whitespace(self):
        code = self.conn.encode_record(self.record)
        for noisy in (f"  {code}\r\n", f'"{code}"', f"  '{code}'  "):
            self.assertEqual(self.conn.decode_record(noisy), self.record)

    def test_cursor_gemini_and_vscode_registration_merges_without_clobbering(self):
        import argparse
        import tempfile

        args = argparse.Namespace(codex_entry="rig-gateway")
        endpoint = "http://127.0.0.1:8099/mcp"
        prior = "http://127.0.0.1:8099/mcp"
        with tempfile.TemporaryDirectory(prefix="rig_client_cfg_") as td:
            base = Path(td)
            cursor_dir = base / "cursor"
            cursor_dir.mkdir()
            (cursor_dir / "mcp.json").write_text(
                json.dumps({"mcpServers": {"existing": {"type": "http", "url": prior}}}),
                encoding="utf-8",
            )
            self.conn.connect_cursor(args, endpoint, home=cursor_dir)
            cursor_cfg = json.loads((cursor_dir / "mcp.json").read_text(encoding="utf-8"))
            self.assertIn("existing", cursor_cfg["mcpServers"])
            self.assertEqual(cursor_cfg["mcpServers"]["rig-gateway"], {"type": "http", "url": endpoint})

            gemini_dir = base / "gemini"
            gemini_dir.mkdir()
            (gemini_dir / "settings.json").write_text(
                json.dumps({"theme": "Default", "mcpServers": {"other": {"httpUrl": prior}}}),
                encoding="utf-8",
            )
            self.conn.connect_gemini(args, endpoint, home=gemini_dir)
            gemini_cfg = json.loads((gemini_dir / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(gemini_cfg["theme"], "Default")
            self.assertIn("other", gemini_cfg["mcpServers"])
            self.assertEqual(gemini_cfg["mcpServers"]["rig-gateway"], {"httpUrl": endpoint})

            vscode_dir = base / "vscode"
            self.conn.connect_vscode(args, endpoint, config_dir=vscode_dir)
            vscode_cfg = json.loads((vscode_dir / "mcp.json").read_text(encoding="utf-8"))
            self.assertEqual(vscode_cfg["servers"]["rig-gateway"], {"type": "http", "url": endpoint})


class SdkOptionalImportTests(unittest.TestCase):
    def test_tier_inventory_builds_even_when_sdk_is_stubbed(self):
        from rig_gateway.server import build

        tier1 = {t.name for t in asyncio.run(build(False, False).list_tools())}
        tier2 = {t.name for t in asyncio.run(build(True, False).list_tools())}
        tier3 = {t.name for t in asyncio.run(build(False, True).list_tools())}
        self.assertEqual(len(tier1), 6)
        self.assertEqual(len(tier2), 13)
        self.assertEqual(len(tier3), 16)


@unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "Windows PowerShell required")
class PowerShellDeploymentHelperTests(unittest.TestCase):
    def test_powershell_connection_code_matches_python_encoder_byte_for_byte(self):
        import setup_connection

        record = {
            "host": "100.64.0.42",
            "port": 8100,
            "tier": 2,
            "hostname": "DESKTOP-RIG",
            "sandbox": r"C:\Users\admin\Desktop\TestSim",
        }
        expected = setup_connection.encode_record(record)
        common = str(ROOT / "deploy" / "DeploymentCommon.ps1")
        ps_cmd = (
            f". '{common}'; "
            "$rec = [pscustomobject]@{host='100.64.0.42';port=8100;tier=2;"
            "hostname='DESKTOP-RIG';sandbox='C:\\Users\\admin\\Desktop\\TestSim'}; "
            "Write-Output (ConvertTo-RigConnectionCode $rec)"
        )
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
            capture_output=True, text=True, check=True, timeout=15,
        )
        self.assertEqual(proc.stdout.strip(), expected)

    def test_windows_apps_stub_is_rejected_and_real_python_is_found(self):
        common = str(ROOT / "deploy" / "DeploymentCommon.ps1")
        ps_cmd = (
            f". '{common}'; "
            "if (-not (Test-RigWindowsAppsStub 'C:\\Users\\u\\AppData\\Local\\Microsoft\\WindowsApps\\python.exe')) { throw 'stub accepted' }; "
            f"$cand = Test-RigPythonCandidate -Exe '{sys.executable}'; "
            "if (-not $cand) { throw 'current python rejected' }; "
            "Write-Output $cand"
        )
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
            capture_output=True, text=True, check=True, timeout=15,
        )
        self.assertTrue(Path(proc.stdout.strip()).exists())


if __name__ == "__main__":
    unittest.main()
