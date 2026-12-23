# Offline USB installation

Copy `manifest.json`, `release-signature`, `checksums.sha256`, and `lab-monitor-VERSION-linux-x64.tar.gz` from one immutable version directory to USB. Obtain the production Ed25519 public key through an independent trusted channel. Verify **before extraction** using only standard tools available on the administrator workstation:

```sh
openssl pkeyutl -verify -rawin -pubin -inkey /secure/release-public.pem -in /media/usb/0.5.1/manifest.json -sigfile /media/usb/0.5.1/release-signature
cd /media/usb/0.5.1
sha256sum -c checksums.sha256
```

Confirm the archive name and digest in `manifest.json` match `checksums.sha256`; the checksum file itself is not a signature. The source package also supplies `scripts/verify_release.py` for a combined check. After verification, extract into a private temporary directory and run `sh lab-monitor-0.5.1/install.sh`. The Linux x86_64 bundle supplies Python 3.12 and all package wheels; the target needs systemd, standard OS shared libraries, and administrator rights. New enrollment requires an online authenticated central/node path; an already-enrolled machine can install from verified USB material while offline when its protected configuration/credential are preserved locally. Do not put enrollment codes or device credentials on shared USB media. The archive includes all Python dependency wheels; pip runs with `--no-index`. The installer may proceed while the node is unreachable and will retain local history for later synchronization. Never put the production release private key or central administrator credential on USB media distributed to monitored computers.
# macOS preparation

Future macOS USB bundles must be separate signed artifacts: `lab-monitor-VERSION-macos-arm64.tar.gz` and `lab-monitor-VERSION-macos-x64.tar.gz`. Transfer the matching signed manifest, detached signature, and independently trusted public key. Verify authenticity and SHA-256 before extraction. Each package must include its native runtime and dependencies for genuinely offline installation, with no target-host Python, Rosetta, Homebrew, Docker, or Git requirement. No macOS artifact has been released or native-tested; the existing Intel-only bundle preparation does not meet this revised requirement.

## Windows development installer

The Windows x64 Actions artifact is a self-contained Inno Setup executable containing onedir PyInstaller CLI and service builds. Copy the verified installer and `SHA256SUMS.txt` to controlled USB storage. Verify the checksum on the target before running it. Keep the per-device credential and internal CA root on separate restricted media/files; the installer does not embed credentials or production signing keys. The current development artifact is unsigned and is not a public release.
