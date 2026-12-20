"""Build a Python 3.12 Linux x64 offline bundle and signed manifests."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from installer.release import sha256, sign

ROOT = Path(__file__).resolve().parents[1]


def build(version: str, base_url: str, key: Path, output: Path) -> Path:
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version):
        raise ValueError('invalid release version')
    if not key.is_file():
        raise ValueError('signing key missing')
    subprocess.run(['uv', 'build'], cwd=ROOT, check=True)
    wheel = ROOT / 'dist' / f'lab_monitor-{version}-py3-none-any.whl'
    if not wheel.is_file():
        raise ValueError('matching wheel missing')
    release_dir = output / version
    if release_dir.exists():
        raise ValueError('immutable version directory already exists')
    stage = output / f'.stage-{version}'
    if stage.exists():
        shutil.rmtree(stage)
    bundle = stage / f'lab-monitor-{version}'
    wheelhouse = bundle / 'wheelhouse'
    wheelhouse.mkdir(parents=True)
    shutil.copy2(wheel, wheelhouse / wheel.name)
    subprocess.run(['python3', '-m', 'pip', 'download', '--dest', str(wheelhouse), '--only-binary=:all:', '--python-version', '3.12', '--implementation', 'cp', '--abi', 'cp312', '--platform', 'manylinux2014_x86_64', str(wheel) + '[linux,installer]'], cwd=ROOT, check=True)
    shutil.copy2(ROOT / 'installers/linux/install.sh', bundle / 'system-install.sh')
    shutil.copy2(ROOT / 'installers/linux/uninstall.sh', bundle / 'system-uninstall.sh')
    shutil.copy2(ROOT / 'installers/linux/lab-monitor.service', bundle / 'lab-monitor.service')
    shutil.copy2(ROOT / 'distribution/bundle-install.sh', bundle / 'install.sh')
    shutil.copytree(ROOT / 'assets/terminal', bundle / 'branding')
    (bundle / 'release-info.json').write_text(json.dumps({'version': version, 'python': '3.12', 'platform': 'linux-x64'}, sort_keys=True) + '\n')
    release_dir.mkdir(parents=True)
    artifact = release_dir / f'lab-monitor-{version}-linux-x64.tar.gz'
    with tarfile.open(artifact, 'w:gz') as archive:
        archive.add(bundle, arcname=bundle.name)
    manifest = {'schema_version': 1, 'version': version, 'minimum_runtime': {'python': '3.12', 'service_manager': 'systemd'}, 'artifacts': [{'name': artifact.name, 'os': 'linux', 'architecture': 'x86_64', 'size': artifact.stat().st_size, 'sha256': sha256(artifact), 'url': f'{base_url}/releases/{version}/{artifact.name}'}], 'signature_algorithm': 'Ed25519'}
    manifest_path = release_dir / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest, sort_keys=True, separators=(',', ':')) + '\n')
    sign(manifest_path, key, release_dir / 'release-signature')
    (release_dir / 'checksums.sha256').write_text(f'{sha256(artifact)}  {artifact.name}\n')
    stable = output / 'stable.json'
    stable.write_text(json.dumps({'schema_version': 1, 'version': version, 'manifest_url': f'{base_url}/releases/{version}/manifest.json', 'manifest_signature_url': f'{base_url}/releases/{version}/release-signature'}, sort_keys=True, separators=(',', ':')) + '\n')
    sign(stable, key, output / 'stable.json.sig')
    shutil.rmtree(stage)
    return artifact


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--version', required=True)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--signing-key', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=ROOT / 'distribution/releases')
    args = parser.parse_args()
    print(build(args.version, args.base_url.rstrip('/'), args.signing_key, args.output))
