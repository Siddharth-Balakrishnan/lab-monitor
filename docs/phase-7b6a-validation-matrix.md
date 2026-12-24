# Phase 7B.6A isolated installer validation record

Baseline from clean `main` `cc9c823f`: 192 pytest cases passed. The preparation branch adds three origin-boundary cases, bringing the complete suite to **195 passed** with the same 26 existing Starlette/httpx deprecation warnings. No native installation was performed on the personal laptop or any laboratory/server computer. `virsh list --all` showed no VM. A local Ubuntu 26.04 ISO exists, but Ubuntu 24.04 is the intended deployment target; no bootable disposable 24.04 VM was provisioned by this phase.

| Requirement | Evidence on this branch | Remaining native gate |
|---|---|---|
| Agent, heartbeat and sequential combined modes | `tests/test_phase5b.py`, `tests/test_linux_install_lifecycle.py`, and installer source checks; all three advertised in signed Linux manifest | Actual Ubuntu 24.04 systemd install/retry/upgrade/uninstall in disposable VM, then approved pilot |
| Signed bootstrap, invalid signature, no preinstalled Python | `test_signed_curl_to_sh_bootstrap_fixture` uses loopback HTTP fixture, valid disposable Ed25519 key, then bad signature; source bootstrap has no Python dependency before extraction | Verify operator-pinned bootstrap key and curl/openssl on target; do not publish development key |
| Bundled runtime and dependencies | Existing 0.6.8 signed archive verified; safe extraction to temporary directory; Docker `python:3.12-slim` with `--network none` installed `lab-monitor[linux,installer,node]==0.6.8` from wheelhouse and both CLIs returned 0.6.8 | Native runtime execution under restricted service identities and glibc compatibility on Ubuntu 24.04 |
| Stable identity, enrollment code scope/expiry/revocation, node key/CSR and certificate | `tests/test_node_enrollment.py`, `tests/test_device_enrollment.py`, `tests/test_phase5b.py`; file-backed isolated fixtures | Complete real service install with approved central HTTPS, LAN node certificate SAN and restricted storage |
| Failed/repeated install, upgrade/uninstall data retention | Source/unit tests in `test_linux_install_lifecycle.py` and `test_phase5b.py` | Native interrupted installation, same-boot reinstall, binary rollback and preserved JSONL hashes |
| Offline events and sync | Existing agent/node/central integration tests from prior phases | Approved node outage on native Ubuntu 24.04 hardware; compare all three tiers |
| Certificate renewal, supervisor reload and CRL recovery | Isolated cryptography/worker tests in `test_node_enrollment.py` and `test_device_enrollment.py` | Native supervisor restart and renewal around expiry, prolonged outage, stale/invalid CRL |
| Network interruption and hostname failure | Portable transport/discovery tests; no network topology changed | Cross-machine DNS/mDNS, Docker bridge self-resolution, IPv4/IPv6 TLS hostname validation |
| Production central deployment configuration | New Compose route/bind tests, `docker compose config --quiet`, and `nginx -t` in disposable `nginx:alpine` container | CAI host port/Nginx/tunnel compatibility and live trusted proxy behavior, operator only |

The isolated Docker test was **not** a systemd or native VM installation. It had networking disabled and wrote only to a temporary container filesystem; no host service, Docker volume or pilot container was changed. The Nginx syntax test used a disposable container without published ports. The development signing key and certificate fixtures are separate from any future production material.

Before approving a native installation, provide a disposable Ubuntu 24.04 x86_64 VM or separately approve one real pilot machine. The operator should execute the steps in `docs/phase-7b6a-operator-runbook.md`, collect service/permission/TLS evidence, and stop on failures without deleting event history.
