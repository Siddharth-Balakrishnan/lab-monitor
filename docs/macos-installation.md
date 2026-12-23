# macOS installation preparation — Apple Silicon and Intel

## Current state and hardware facts

Phase 6 prepared an Intel x86_64 adapter, system LaunchDaemon, offline installer path, and portable tests. This is not a validated macOS release, and no macOS artifact is published in the stable manifest. The available Mac laboratory validation computer is an Apple M1 (`arm64`) running macOS 26.5.1, build 25F80, hostname `admin-pc`. The user confirmed college-LAN reachability from Ubuntu and SSH access. This Apple Silicon computer is the primary future native validation target. The user also confirmed a Windows 11 Home Single Language test computer, build 26300, AMD Ryzen 7 6800H, x86-64; Windows remains a separate gate.

The revised macOS target includes both Apple Silicon arm64 and Intel x86_64. Produce separate signed artifacts named `lab-monitor-VERSION-macos-arm64.tar.gz` and `lab-monitor-VERSION-macos-x64.tar.gz`. ARM64 must run natively without Rosetta. Neither target computer may need Docker, Python, Homebrew, Git, or other development tooling. Each offline artifact must carry its architecture-native Python runtime, compatible dependencies, release verifier, LaunchDaemon files, diagnostics, and RIT-branded terminal installer. These are future requirements: the current implementation/build preparation remains Intel-only and does not satisfy them.

The supported macOS version range is undetermined. The reported macOS 26.5.1 host is a hardware fact, not a compatibility claim. Declare a minimum version only after each architecture's runtime, dependency wheels, signing verification, and LaunchDaemon behavior pass native tests on that version. Apple Silicon does not resolve the shutdown-detection blocker.

## Existing paths and contracts

Persistent data: `/Library/Application Support/LabMonitor/`. Binaries: `/Library/LabMonitor/`. Service: `/Library/LaunchDaemons/edu.rit.labmonitor.agent.plist`, running as `_labmonitor`. The prepared system installer requires administrator rights and is intended to preserve data, UUID, credential, and JSONL records on upgrade/uninstall. The existing bundle installs its wheelhouse with `pip --no-index`; native runtime packaging is not yet self-contained on either architecture.

Preserve the shared event schema, stable device identity, local append-only history, device authentication, HTTPS validation, heartbeat, retry, and synchronization contracts. The service must run before login. Service stop, upgrade, user logout, sleep/wake, and agent crash must not be misclassified as machine shutdown. Normal hibernation/sleep must not create false power events. No exact shutdown timestamp may be invented.

## Bootstrap and release work required after approval

Extend POSIX bootstrap selection to native `Darwin:arm64` and `Darwin:x86_64`, choose only the matching signed manifest artifact, and reject architecture mismatches. Preserve signature and checksum verification and `/dev/tty` interaction. The current bootstrap recognizes Intel only and relies on Python/OpenSSL assumptions that do not meet the new self-contained requirement. Do not weaken verification to accommodate Apple-provided LibreSSL; package or otherwise provide a trusted compatible verifier through an authenticated release mechanism, then test it on both architectures.

Build arm64 and x86_64 artifacts on matching native runners or workstations. Check CI runner availability for each architecture before making workflow claims. Build, signature, native install, offline operation, LaunchDaemon, upgrade/removal, and power-event evidence must be recorded separately per architecture. Until those gates pass, stable manifests must advertise neither macOS artifact.

## Native validation plan

Run first on the M1 Apple Silicon host, with explicit approval for installation and power operations; repeat architecture-specific compatibility checks on real Intel hardware when available:

1. Verify the bundle architecture, embedded Python and libraries, signed archive, and dependencies offline; confirm no Rosetta, Homebrew, Python, Docker, or Git is used.
2. Install before user login; verify LaunchDaemon registration, `_labmonitor` execution, restricted permissions, and one genuine startup.
3. Check `lab-monitor test --verbose`, service status, actual heartbeat acknowledgment, node receipt, central forwarding, and dashboard visibility over college-LAN TLS.
4. Verify service restart and upgrade do not create power events and preserve UUID, config, credential, event history, synchronization state, and session state.
5. Test user logout, sleep/wake, hibernation/deep sleep, restart, and normal shutdown distinctly.
6. With approval, test offline shutdown/restart and reconnection; confirm local retention and one-time synchronization.
7. Abruptly power off a disposable test environment and assess recovery without fabricating exact power-off time.
8. Uninstall with history/config preservation; verify locking, interrupted-write recovery, and launchd crash recovery.

## Shutdown release gate

No authoritative system-context shutdown signal or retrospective record has been validated. The current adapter does not treat SIGTERM or a new boot alone as proof of normal or unexpected shutdown. Investigate OS-provided evidence and validate it on Apple Silicon; repeat on Intel if support is claimed there. Until then, leave a previous session's ending unconfirmed. This remains a release-blocking limitation for confirmed-shutdown support.
