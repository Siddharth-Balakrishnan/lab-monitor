"""Build an offline Intel macOS bundle on a native Intel host only.

This deliberately does not publish a stable release or sign with a production key.
"""
from __future__ import annotations

import argparse
import json
import platform
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build(version: str, output: Path) -> Path:
    if platform.system() != "Darwin" or platform.machine() != "x86_64":
        raise RuntimeError("A native Intel macOS build host is required")
    if sys.version_info[:2] != (3, 12):
        raise RuntimeError("Python 3.12 is required")
    stage = output / f"lab-monitor-{version}"
    if stage.exists():
        raise RuntimeError("Build stage already exists")
    wheelhouse = stage / "wheelhouse"
    wheelhouse.mkdir(parents=True)
    subprocess.run(["uv", "build", "--wheel"], cwd=ROOT, check=True)
    wheel = ROOT / "dist" / f"lab_monitor-{version}-py3-none-any.whl"
    if not wheel.is_file():
        raise RuntimeError("Matching application wheel missing")
    shutil.copy2(wheel, wheelhouse / wheel.name)
    subprocess.run([sys.executable, "-m", "pip", "download", "--dest", str(wheelhouse), "--only-binary=:all:", "--python-version", "3.12", "--implementation", "cp", "--abi", "cp312", "--platform", "macosx_10_15_x86_64", str(wheel) + "[installer]"], cwd=ROOT, check=True)
    for source, target in (("install.sh", "system-install.sh"), ("uninstall.sh", "system-uninstall.sh"), ("edu.rit.labmonitor.agent.plist", "edu.rit.labmonitor.agent.plist")):
        shutil.copy2(ROOT / "installers/macos" / source, stage / target)
    shutil.copy2(ROOT / "distribution/bundle-install.sh", stage / "install.sh")
    shutil.copytree(ROOT / "assets/terminal", stage / "branding")
    (stage / "release-info.json").write_text(json.dumps({"version": version, "python": "3.12", "platform": "macos-intel"}) + "\n")
    artifact = output / f"lab-monitor-{version}-macos-intel.tar.gz"
    if artifact.exists():
        raise RuntimeError("Versioned artifact already exists")
    with tarfile.open(artifact, "w:gz") as archive:
        archive.add(stage, arcname=stage.name)
    return artifact


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(build(args.version, args.output))
