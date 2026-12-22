# Windows x86-64 package preparation and installation

**Status:** Windows source adapter, SCM service, packaging specifications, and Inno Setup source are prepared. The manual Windows Actions workflow successfully built the 0.6.2 x64 development installer on 22/12/2026 (run `51019552116`) and its downloaded SHA-256 matched. This confirms packaging only; there has been no physical Windows installation or power/service validation. Do not treat this as production-ready.

## Build on Windows 10/11 x86-64

Install Python 3.12 x64, Inno Setup 6, and a Windows build toolchain. In a clean checkout or source copy (no Git operation is required):

```powershell
powershell -ExecutionPolicy Bypass -File installers\windows\build.ps1
ISCC.exe /DAppVersion=0.6.2 installers\windows\LabMonitor.iss
```

`build.ps1` builds two onedir PyInstaller distributions: a console CLI and a no-console SCM service. The split keeps normal service operation free of a console while allowing command-line administration. Inno Setup produces `installers\windows\Output\LabMonitorSetup-0.6.2-x64.exe`; the manual GitHub Actions workflow uploads it as `LabMonitorSetup-0.6.2-x64-dev` with `SHA256SUMS.txt`. This is a development artifact, not Authenticode or production release signing. `/download/windows` remains unavailable. Linux compilation does not verify Windows executables; native SCM/install and power behavior still require the actual Windows 11 test computer.

Verified artifact from [Actions run 51019552116](https://github.com/Siddharth-Balakrishnan/lab-monitor/actions/runs/51019552116): 26,139,403 bytes, SHA-256 `c7ef06d9f1c1d60af7f499cda95a0593ff378460b862f516cb51cdb2021850d7`. The locally downloaded copy is outside the repository under `~/.local/share/lab-monitor/windows-dev/51019552116/payload/`. Check it with `sha256sum -c SHA256SUMS.txt` on Linux or the PowerShell command in `docs/windows-native-validation.md`. The Actions artifact expires after 14 days; preserve the local verified copy for the approved test window. It is not production-signed.

## Enrollment and install

1. On the laboratory node, provision a device with `lab-monitor-node add-device --device-id UUID --token-file PRIVATE_PATH` after the installer displays its generated UUID. Each machine receives its own credential. The installer preserves an existing UUID on upgrade.
2. Enter the lab ID, HTTPS node URL, optional display name, credential file, and optional trusted CA PEM in the wizard. For the LAN pilot use `LAB-TEST`. The existing hostname is the default display name. The wizard does not change the Windows hostname.
3. Click **Test Connection**. The test checks the file, DNS, TCP, TLS/health, lab membership, device authentication, and the node's central forwarding report without sending a heartbeat or historical event. It may be repeated after correcting settings. A central outage produces a warning. Network failure does not prevent offline installation.
4. The installer copies binaries to `C:\Program Files\LabMonitor` and keeps config, credential, JSONL history, sync state, and logs in `C:\ProgramData\LabMonitor`. It registers `LabMonitorAgent` for automatic start under `NT AUTHORITY\LocalService`, grants that account directory modify access, and restricts the credential to SYSTEM, Administrators, and LocalService read access. Check the final service summary and run `lab-monitor.exe test --verbose` after install.

The installer does not pass the credential value on command lines or put it in diagnostic output. Protect the source credential file as well. The PowerShell pre-install Test Connection requires the development/college root in the Windows LocalMachine trust store; the agent's bundled HTTPX uses the separately selected PEM file configured via `tls_ca_file`. Certificate verification remains enabled. See [Phase 7A.2 LAN and Windows preparation](phase-7a2-lan-windows-preparation.md) for CA handling and LAN activation. Local HTTP is allowed only for loopback testing.

## Upgrade and removal

An upgrade retains the existing `config.json` and credential file, thus preserving UUID, lab, name, node URL, session state, sync state, and history. The service is stopped/registered/started without recording a power event. The uninstaller removes service registration and binaries and preserves `C:\ProgramData\LabMonitor` by default. Data deletion is a separate explicit administrator action. Check ACLs and service registration in the native validation plan.

## Administration

The packaged CLI supports `--version`, `status`, `config show`, `config set-name`, `events list`, `events export`, `doctor`, `test [--verbose|--json]`, `sync`, and `service status`. `sync` leaves a restricted request marker for the running service; it does not launch a second agent. `doctor` performs local checks; `test` adds bounded network checks and returns a nonzero exit for failures. The node diagnostic endpoint is authenticated with the per-device token and is read only.

A native Windows build must establish that PyInstaller correctly hosts pywin32 through SCM, Inno Setup compiles, LocalService permissions suffice, the CLI/test button works, service recovery occurs, and both installed executables operate without Python installed on the target. None of those has been verified on this Linux host.
