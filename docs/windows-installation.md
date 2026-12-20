# Windows x86-64 package preparation and installation

**Status:** Windows source adapter, SCM service, packaging specifications, and Inno Setup source are prepared. No native Windows build or install has been run. Do not treat this as production-ready.

## Build on Windows 10/11 x86-64

Install Python 3.12 x64, Inno Setup 6, and a Windows build toolchain. In a clean checkout or source copy (no Git operation is required):

```powershell
powershell -ExecutionPolicy Bypass -File installers\windows\build.ps1
ISCC.exe installers\windows\LabMonitor.iss
```

Phase 5B reserves `LabMonitorSetup-VERSION-x64.exe` and the public `/download/windows` route, which remains unavailable until a native Windows build and validation are approved. `build.ps1` builds two onedir PyInstaller distributions: a console CLI and a no-console SCM service. The split keeps normal service operation free of a console while allowing command-line administration. Inno Setup should produce `LabMonitorSetup-x64.exe`. Build and inspect the EXE on Windows; Linux compilation does not verify it. Pin/package versions for a release once the first native build succeeds.

## Enrollment and install

1. On the laboratory node, provision a device with `lab-monitor-node add-device --device-id UUID --token-file PRIVATE_PATH` after the installer displays its generated UUID. Each machine receives its own credential. The installer preserves an existing UUID on upgrade.
2. Enter the lab ID, HTTPS node URL, optional display name, and credential file in the wizard. The existing hostname is the default display name. The wizard does not change the Windows hostname.
3. Click **Test Connection**. The test checks the file, DNS, TCP, TLS/health, lab membership, device authentication, and the node's central forwarding report without sending a heartbeat or historical event. It may be repeated after correcting settings. A central outage produces a warning. Network failure does not prevent offline installation.
4. The installer copies binaries to `C:\Program Files\LabMonitor` and keeps config, credential, JSONL history, sync state, and logs in `C:\ProgramData\LabMonitor`. It registers `LabMonitorAgent` for automatic start under `NT AUTHORITY\LocalService`, grants that account directory modify access, and restricts the credential to SYSTEM, Administrators, and LocalService read access. Check the final service summary and run `lab-monitor.exe test --verbose` after install.

The installer does not pass the credential value on command lines or put it in diagnostic output. Protect the source credential file as well. Internal CA roots must be provisioned into the Windows trust store by the administrator so TLS verification remains enabled. Local HTTP is allowed only for loopback testing.

## Upgrade and removal

An upgrade retains the existing `config.json` and credential file, thus preserving UUID, lab, name, node URL, session state, sync state, and history. The service is stopped/registered/started without recording a power event. The uninstaller removes service registration and binaries and preserves `C:\ProgramData\LabMonitor` by default. Data deletion is a separate explicit administrator action. Check ACLs and service registration in the native validation plan.

## Administration

The packaged CLI supports `--version`, `status`, `config show`, `config set-name`, `events list`, `events export`, `doctor`, `test [--verbose|--json]`, `sync`, and `service status`. `sync` leaves a restricted request marker for the running service; it does not launch a second agent. `doctor` performs local checks; `test` adds bounded network checks and returns a nonzero exit for failures. The node diagnostic endpoint is authenticated with the per-device token and is read only.

A native Windows build must establish that PyInstaller correctly hosts pywin32 through SCM, Inno Setup compiles, LocalService permissions suffice, the CLI/test button works, service recovery occurs, and both installed executables operate without Python installed on the target. None of those has been verified on this Linux host.
