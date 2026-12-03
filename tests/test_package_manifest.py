"""The release manifest must describe shippable files, never local-only presets."""
from __future__ import annotations

import importlib.util
from pathlib import Path


def load_manifest_module():
    path = Path(__file__).resolve().parents[1] / "deploy" / "New-PackageManifest.py"
    spec = importlib.util.spec_from_file_location("new_package_manifest", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_local_only_deployment_files_are_excluded(tmp_path):
    (tmp_path / "rig_gateway").mkdir()
    (tmp_path / "rig_gateway" / "server.py").write_text("x", encoding="utf-8")
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "Deploy-OnRig.ps1").write_text("x", encoding="utf-8")
    (tmp_path / "deploy" / "Deploy-Local-Rig.ps1").write_text("secret", encoding="utf-8")
    (tmp_path / "deploy" / "Recover-RigGateway.ps1").write_text("secret", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("x", encoding="utf-8")

    module = load_manifest_module()
    names = {path.name for path in module.package_files(tmp_path)}
    assert "server.py" in names
    assert "Deploy-OnRig.ps1" in names
    assert "Deploy-Local-Rig.ps1" not in names
    assert "Recover-RigGateway.ps1" not in names
