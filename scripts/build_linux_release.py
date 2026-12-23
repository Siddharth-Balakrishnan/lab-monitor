"""Build a Python 3.12 Linux x64 agent+node offline bundle and signed manifests."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from installer.release import sha256, sign

ROOT = Path(__file__).resolve().parents[1]


def pip_download_command() -> list[str]:
    """Choose a build-side pip even when the project venv omits pip."""
    candidates = [[sys.executable, '-m', 'pip']]
    if Path('/usr/bin/python3').is_file():
        candidates.append(['/usr/bin/python3', '-m', 'pip'])
    pip3 = shutil.which('pip3')
    if pip3:
        candidates.append([pip3])
    for command in candidates:
        probe = subprocess.run([*command, '--version'], capture_output=True, text=True)
        if probe.returncode == 0:
            return command
    raise RuntimeError('A build-side pip is required to download release wheels')


def runtime_root(python: Path) -> Path:
    executable = python.resolve(strict=True)
    probe = subprocess.run([str(executable), '-c', 'import platform,sys; assert sys.version_info[:2] == (3,12); assert platform.machine() == "x86_64"'], capture_output=True, text=True)
    if probe.returncode:
        raise ValueError('Python runtime must be a working Python 3.12 x86_64 interpreter')
    root = executable.parent.parent
    if not (root / 'lib' / 'python3.12').is_dir():
        raise ValueError('Python runtime must include its standard library')
    for item in root.rglob('*'):
        if item.is_symlink():
            try:
                item.resolve(strict=True).relative_to(root)
            except (OSError, ValueError) as exc:
                raise ValueError('Python runtime contains a missing or escaping symlink') from exc
    return root


def build(version: str, base_url: str, key: Path, output: Path, python_runtime: Path | None = None) -> Path:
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
    subprocess.run([*pip_download_command(), 'download', '--dest', str(wheelhouse), '--only-binary=:all:', '--python-version', '3.12', '--implementation', 'cp', '--abi', 'cp312', '--platform', 'manylinux2014_x86_64', str(wheel) + '[linux,installer,node]'], cwd=ROOT, check=True)
    shutil.copy2(ROOT / 'installers/linux/install.sh', bundle / 'system-install.sh')
    shutil.copy2(ROOT / 'installers/linux/uninstall.sh', bundle / 'system-uninstall.sh')
    shutil.copy2(ROOT / 'installers/linux/lab-monitor.service', bundle / 'lab-monitor.service')
    for name in ('install-node.sh', 'uninstall-node.sh', 'lab-monitor-node.service', 'relocate_config.py'):
        shutil.copy2(ROOT / 'installers/linux' / name, bundle / name)
    shutil.copy2(ROOT / 'distribution/bundle-install.sh', bundle / 'install.sh')
    shutil.copytree(ROOT / 'assets/terminal', bundle / 'branding')
    if python_runtime is None:
        python_runtime = Path(subprocess.check_output(['uv', 'python', 'find', '3.12'], cwd=ROOT, text=True).strip())
    runtime = runtime_root(python_runtime)
    # Dereference only after runtime_root has verified every link stays inside
    # the trusted runtime tree. The release extractor intentionally rejects
    # archive symlinks, so a portable bundle must contain regular files only.
    shutil.copytree(runtime, bundle / 'runtime', symlinks=False)
    relocated_python = bundle / 'runtime' / 'bin' / 'python3.12'
    subprocess.run([str(relocated_python), '-c', 'import ssl,venv,sys; assert sys.version_info[:2] == (3,12)'], check=True)
    runtime_info = subprocess.check_output([str(relocated_python), '-c', 'import platform,ssl,sys; print("%s|%s|%s" % (sys.version.split()[0], platform.machine(), ssl.OPENSSL_VERSION))'], text=True).strip()
    (bundle / 'release-info.json').write_text(json.dumps({'version': version, 'python': '3.12', 'python_runtime': runtime_info, 'runtime_path': 'runtime/bin/python3.12', 'minimum_glibc': '2.17', 'platform': 'linux-x64'}, sort_keys=True) + '\n')
    release_dir.mkdir(parents=True)
    artifact = release_dir / f'lab-monitor-{version}-linux-x64.tar.gz'
    with tarfile.open(artifact, 'w:gz') as archive:
        archive.add(bundle, arcname=bundle.name)
    manifest = {'schema_version': 1, 'version': version, 'minimum_runtime': {'python': 'bundled 3.12', 'service_manager': 'systemd', 'glibc': '2.17'}, 'supported_modes': ['agent', 'heartbeat-node', 'agent-and-heartbeat-node'], 'artifacts': [{'name': artifact.name, 'os': 'linux', 'architecture': 'x86_64', 'size': artifact.stat().st_size, 'sha256': sha256(artifact), 'url': f'{base_url}/releases/{version}/{artifact.name}'}], 'signature_algorithm': 'Ed25519'}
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
    parser.add_argument('--python-runtime', type=Path, help='working Python 3.12 x86_64 runtime to bundle (defaults to uv python find 3.12)')
    args = parser.parse_args()
    print(build(args.version, args.base_url.rstrip('/'), args.signing_key, args.output, args.python_runtime))
