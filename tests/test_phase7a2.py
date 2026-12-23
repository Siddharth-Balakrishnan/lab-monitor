from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

import pytest

from scripts.render_lan_vhosts import render


def test_lan_vhost_renderer_substitutes_source_restrictions(tmp_path: Path):
    names = {"linux": "linux-node.lab.internal", "mac": "mac-node.lab.internal", "test": "win-node.lab.internal"}
    sources = {"linux": "10.1.1.11", "mac": "10.1.2.12", "test": "10.1.3.13"}
    files = render(
        listen_address="10.1.0.5",
        names=names,
        sources=sources,
        cert="/etc/ssl/certs/lm-fullchain.pem",
        key="/etc/ssl/private/lm.key",
        output_dir=tmp_path / "nginx",
    )
    assert len(files) == 3
    for lab, port in (("linux", 8201), ("mac", 8202), ("test", 8203)):
        content = (tmp_path / "nginx" / f"lab-monitor-node-{lab}.conf").read_text(encoding="utf-8")
        assert f"listen 10.1.0.5:443 ssl;" in content
        assert f"server_name {names[lab]};" in content
        assert f"allow {sources[lab]};" in content and "deny all;" in content
        assert f"proxy_pass http://127.0.0.1:{port};" in content
        assert ".lab.example.edu" not in content and "192.0.2." not in content


def test_lan_vhost_renderer_rejects_unsafe_certificate_path(tmp_path: Path):
    names = {"linux": "l.example.edu", "mac": "m.example.edu", "test": "t.example.edu"}
    sources = {key: "10.0.0.1" for key in names}
    with pytest.raises(argparse.ArgumentTypeError, match="safe path"):
        render(listen_address="10.0.0.2", names=names, sources=sources, cert="/tmp/x;include", key="/tmp/key", output_dir=tmp_path)


def test_dev_ca_script_refuses_repository_output(tmp_path: Path):
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["bash", str(root / "scripts/create_dev_lan_ca.sh"), "--output-dir", str(root / "tests" / "forbidden-ca"), "--ip-san", "192.0.2.1", "--dns-sans", "node.example.edu"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "Refusing to place" in result.stderr
    assert not (root / "tests" / "forbidden-ca").exists()
