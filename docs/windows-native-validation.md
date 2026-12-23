# Native Windows 11 pilot validation

## Scope and prerequisites

Target: the user-confirmed Windows 11 Home Single Language build 26300, AMD Ryzen 7 6800H x86-64 test computer. No Windows build or install is yet validated. This checklist applies only after the development installer has been built on a native Windows x64 runner, its checksum verified, and the LAN node endpoint has been separately approved and activated. Use `LAB-TEST`; the device gets its own UUID and node credential. Never use central administrator credentials on an agent.

The installer bundle contains the PyInstaller CLI and SCM service distributions, so the target does not need Python, Docker, Git, Homebrew-like tooling, or an Internet connection. The runtime requires only the supported Windows OS facilities. Offline USB installation uses the same verified EXE and its detached SHA-256 file. The development EXE is not production-signed; do not treat a GitHub Actions checksum as a production signature.

## Development CA and TLS

The Ubuntu development host creates its CA and server key under a private configuration directory outside Git. `root-ca.key` and `node.key` must remain on the Ubuntu host; only `root-ca.pem`/`root-ca.cer` are trust material. Keep host-specific DNS/IP SAN values and source addresses out of public Git. Replace `node-test.lan.conf.example` placeholders using an approved stable LAN address, internal DNS name, server certificate, and actual Windows source address observed at the Ubuntu host.

Before running installer Test Connection, an administrator may import the development root into the Windows machine trust store so the PowerShell/SChannel test can verify TLS:

```powershell
Import-Certificate -FilePath C:\Secure\root-ca.cer -CertStoreLocation Cert:\LocalMachine\Root
```

The Lab Monitor HTTPX client also uses the explicit `tls_ca_file` configuration path (`--ca-bundle` in `config init`), so it verifies the same root independently of Python's bundled `certifi` roots. The installer copies the selected public CA PEM to ProgramData and points the configuration at that file. No verification bypass is allowed. After the pilot, remove only the exact development root by its thumbprint if it was added solely for this test:

```powershell
$root = Get-PfxCertificate C:\Secure\root-ca.cer
Remove-Item "Cert:\LocalMachine\Root\$($root.Thumbprint)"
```

Do not remove a root that is shared by other applications. Protect the ProgramData CA file from modification by unprivileged users; the installer applies the same restricted directory ACL as configuration and history.

## Verify/download development artifact

After the `windows-package` workflow completes on the feature branch, download the Actions artifact `LabMonitorSetup-0.6.2-x64-dev` from that run. The ZIP contains the installer and `SHA256SUMS.txt`. Verify on Ubuntu:

```sh
cd /path/to/downloaded/artifact
sha256sum -c SHA256SUMS.txt
```

Verify on Windows PowerShell:

```powershell
$expected = ((Get-Content .\SHA256SUMS.txt -Raw).Trim() -split '\s+')[0]
$actual = (Get-FileHash .\LabMonitorSetup-0.6.2-x64.exe -Algorithm SHA256).Hash.ToLower()
if ($actual -ne $expected) { throw 'Installer SHA-256 mismatch' }
```

Keep the workflow run URL, downloaded artifact, hash, runner OS, and build commit in the validation record. Do not publish it as a release or add it to the stable manifest.

## LAN connectivity checks (after explicit activation approval)

From the Windows computer, using the approved internal node FQDN:

```powershell
Resolve-DnsName node-test.<college-internal-zone>
Test-NetConnection node-test.<college-internal-zone> -Port 443
curl.exe --fail --cacert C:\Secure\root-ca.pem https://node-test.<college-internal-zone>/health
```

The hostname must match the certificate SAN. These checks prove DNS/TCP/TLS/health only; they do not prove device authentication. ICMP reachability is not a substitute. The node source allowlist must match the address the Ubuntu host actually observes, which may differ if the network routes/NATs clients.

## Native test sequence

Use a disposable test window and capture redacted results only. Never put a bearer credential, private key, full config, or machine history into screenshots.

1. Record Windows edition/build/architecture and verify the installer checksum. Install the development CA trust as above only with administrator approval.
2. Start the wizard. Confirm display name defaults to the current hostname `SAN`, without changing the OS hostname. Select `LAB-TEST`, approved HTTPS node URL, credential file, and CA PEM.
3. Read the generated device UUID from the wizard and provision that exact ID on the LAB-TEST node. Return to the wizard and run Test Connection. Confirm health, lab, auth, and node-central status separately.
4. Complete install. Verify `C:\Program Files\LabMonitor` binaries and `C:\ProgramData\LabMonitor` config, credential ACL, CA, JSONL, sync and session files. Run `lab-monitor.exe --version`, `test --verbose`, `doctor`, `status`, and `service status`.
5. Verify `LabMonitorAgent` is registered, automatic, running under LocalService, starts before login, and receives an actual acknowledged heartbeat. Confirm the device appears in central/dashboard and startup record exists at agent, node, central exactly once.
6. Restart only the Windows service. Compare local `events.jsonl` hash and event IDs; no false startup/shutdown should appear.
7. With the node reachable, perform a real reboot and verify service startup, boot-session behavior, shutdown notification, and synchronization.
8. Separately test normal full shutdown and power-on, Fast Startup enabled and disabled, sleep/resume, and hibernation/resume. Record whether events match the documented semantics; do not infer power-off time from a notification.
9. Stop the node service/network route (not the computer's network) and verify the agent stays active and stores genuine records locally. Restore the node and verify automatic one-copy synchronization without restarting the agent.
10. Upgrade to a genuinely newer verified development artifact. Confirm UUID, display name, lab, URL, credential, CA path, histories, sync/session state and service startup are preserved, with no same-boot fake power event.
11. Uninstall and reinstall only with separate approval. Confirm service and binaries are removed while ProgramData persists by default; reinstall with the preserved identity and confirm no false power events.

Native evidence must distinguish SCM `STOP` from genuine preshutdown and disclose cancellation ambiguity. Fast Startup, sleep/hibernate identity, shutdown cancellation, abrupt power loss, LocalService permissions, PyInstaller SCM hosting, and Inno behavior remain unverified until this procedure passes on the actual Windows machine.
