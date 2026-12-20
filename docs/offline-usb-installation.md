# Offline USB installation

Copy `manifest.json`, `release-signature`, `checksums.sha256`, and `lab-monitor-VERSION-linux-x64.tar.gz` from one immutable version directory to USB. Obtain the production Ed25519 public key through an independent trusted channel. Verify **before extraction** using only standard tools available on the administrator workstation:

```sh
openssl pkeyutl -verify -rawin -pubin -inkey /secure/release-public.pem -in /media/usb/0.5.1/manifest.json -sigfile /media/usb/0.5.1/release-signature
cd /media/usb/0.5.1
sha256sum -c checksums.sha256
```

Confirm the archive name and digest in `manifest.json` match `checksums.sha256`; the checksum file itself is not a signature. The source package also supplies `scripts/verify_release.py` for a combined check. After verification, extract into a private temporary directory and run `sh lab-monitor-0.5.1/install.sh`. Have Python 3.12, venv, pip, systemd, and the per-device credential file ready. The archive includes all Python dependency wheels; pip runs with `--no-index`. The installer may proceed while the node is unreachable and will retain local history for later synchronization. Never put the production release private key or central administrator credential on USB media distributed to monitored computers.
# Intel macOS preparation

An approved future `lab-monitor-VERSION-macos-intel.tar.gz` can be transferred by USB along with its signed manifest, detached signature, and trusted public key. Verify the signature and SHA-256 digest before extracting or invoking the installer. The bundle will require a preinstalled Python 3.12 runtime with venv/pip and a compatible local wheelhouse. No macOS USB package has been released or native-tested in Phase 6.
