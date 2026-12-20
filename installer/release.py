"""Signed immutable release metadata and archive verification."""
from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import urlparse
import subprocess
import tarfile
from pathlib import Path
from typing import Any


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def sign(path: Path, key: Path, signature: Path) -> None:
    subprocess.run(['openssl', 'pkeyutl', '-sign', '-rawin', '-inkey', str(key), '-in', str(path), '-out', str(signature)], check=True, capture_output=True)


def verify_signature(path: Path, signature: Path, public_key: Path) -> None:
    result = subprocess.run(['openssl', 'pkeyutl', '-verify', '-rawin', '-pubin', '-inkey', str(public_key), '-in', str(path), '-sigfile', str(signature)], capture_output=True)
    if result.returncode:
        raise ValueError('release signature verification failed')


def validate_manifest(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or data.get('schema_version') != 1 or not isinstance(data.get('version'), str) or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', data['version']):
        raise ValueError('invalid release manifest')
    artifacts = data.get('artifacts')
    if not isinstance(artifacts, list) or not artifacts:
        raise ValueError('empty release artifacts')
    for artifact in artifacts:
        if not isinstance(artifact, dict) or not all(key in artifact for key in ('name','os','architecture','size','sha256','url')):
            raise ValueError('invalid artifact')
        parsed = urlparse(artifact['url'])
        if Path(artifact['name']).name != artifact['name'] or '..' in artifact['name'] or not re.fullmatch(r'[0-9a-f]{64}', artifact['sha256']) or type(artifact['size']) is not int or artifact['size'] < 1 or (parsed.scheme != 'https' and not (parsed.scheme == 'http' and parsed.hostname in {'127.0.0.1','localhost','::1'})):
            raise ValueError('unsafe artifact')
    return data


def verify_artifact(manifest: dict[str, Any], path: Path) -> None:
    entries = [item for item in manifest['artifacts'] if item['name'] == path.name]
    if len(entries) != 1 or path.stat().st_size != entries[0]['size'] or sha256(path) != entries[0]['sha256']:
        raise ValueError('release artifact integrity failed')


def safe_extract(archive: Path, destination: Path) -> None:
    with tarfile.open(archive, 'r:gz') as source:
        for member in source.getmembers():
            path = Path(member.name)
            if path.is_absolute() or '..' in path.parts or member.issym() or member.islnk() or member.isdev():
                raise ValueError('unsafe archive member')
        source.extractall(destination, filter='data')
