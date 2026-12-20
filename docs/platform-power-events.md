# Platform power-session and shutdown design

The Phase 1 Linux adapter and logind watcher are implemented and covered by simulated tests. Genuine reboot/poweroff delivery has not yet been validated on a Linux VM or target machine. Windows and macOS adapters remain unimplemented.

| Platform | Boot identity candidate | Genuine shutdown notification | Normal service stop handling | Gate |
| --- | --- | --- | --- | --- |
| Linux Ubuntu/Debian x86_64 | `/proc/sys/kernel/random/boot_id` | `org.freedesktop.login1.Manager.PrepareForShutdown(true)` with a **delay inhibitor** acquired in advance | systemd stop/restart/`ExecStop` never alone means shutdown | Test on target systemd/logind versions, including reboot, poweroff, cancel, suspend, and service restart |
| Windows 10/11 x86_64 | Native OS boot-time/boot-session source, validated against service restart, fast startup and hibernate | SCM `SERVICE_CONTROL_PRESHUTDOWN` (or `SERVICE_CONTROL_SHUTDOWN` with documented time budget) | `SERVICE_CONTROL_STOP` means service stop only | Validate boot identity under Fast Startup and actual SCM notifications in native VM/hardware |
| macOS Intel x86_64 | Native boot-time/session token, validated against launchd restart and sleep | **Unresolved native hook:** require a proven system-context shutdown indication distinct from launchd stop | SIGTERM alone is ambiguous and must not record shutdown | Prototype on Intel macOS; document supported OS versions, real shutdown/restart capture, and fallback behavior before claiming support |

## Linux

`PrepareForShutdown(true)` is intended for shutdown/reboot preparation, but observing it without a delay inhibitor is racy. Acquire a `shutdown` delay lock via logind's D-Bus `Inhibit()` while running; on the signal append and `fsync` the shutdown event, attempt only bounded network sync, and release the lock. Logind's configured delay maximum is an upper bound; choose a shorter internal deadline. Do not treat `PrepareForSleep` as shutdown. If logind is absent or the lock cannot be held, preserve data and report degraded confirmed-shutdown capture; do not use a generic SIGTERM fallback. `/proc/.../boot_id` should be checked for availability and stable behavior in tests. A small D-Bus integration dependency may be justified in Phase 1 if no reliable standard-library route exists; document it before adding.

Sources: [logind D-Bus signals](https://www.freedesktop.org/software/systemd/man/255/org.freedesktop.login1.html), [inhibitor locks](https://wiki.freedesktop.org/Software/systemd/inhibit/), [systemd service stop/restart semantics](https://www.freedesktop.org/software/systemd/man/255/systemd.service.html).

### Canceled shutdown requests: proposed correction path

The current agent writes a `shutdown` when it receives `PrepareForShutdown(true)` and has a delay inhibitor. If a native shutdown request can later be canceled and logind sends `PrepareForShutdown(false)`, the historical `shutdown` may be wrong. This remains unverified on real target Linux systems. The agent logs the cancellation/reset signal and reacquires its inhibitor, but it does **not** delete or rewrite the event.

If a disposable-VM test reproduces this, a minimal append-only correction is a separate `corrections.jsonl` record with `schema_version`, unique `correction_id`, `target_event_id`, `kind: "invalidate_shutdown"`, UTC `recorded_at`, and reason/evidence. Agent, node, and central would forward and store that record durably and status/history readers would apply it while retaining the original shutdown line. This avoids mislabeling a service restart as a new startup. It does not alter the version 1 power-event schema, but older receivers would not understand corrections and could continue showing an incorrect shutdown until upgraded. Implementing correction transport and reader semantics requires an explicit compatibility review and approval; Phase 3 does not add a new event type or API.

## Windows

Implement a Windows Service using a native service-control bridge (for example a small platform-specific dependency if needed). Accept preshutdown only after registering with SCM. Preshutdown is emitted by the OS and is distinct from ordinary service stop; it has a configured timeout and can hold up shutdown, so local persistence comes first and upload retries consume only a short budget. Test poweroff, restart, service restart, software update, abrupt power loss, Fast Startup, and hibernate. Determine whether boot-session identity needs a Windows-specific API rather than `psutil.boot_time()` alone. Build EXE/MSI and validate installer on Windows; Linux CI cannot establish this.

Sources: [Microsoft service controls](https://learn.microsoft.com/en-us/windows/win32/Services/about-services), [preshutdown timeout](https://learn.microsoft.com/en-us/windows/win32/api/winsvc/ns-winsvc-service_preshutdown_info), [service control handler guidance](https://learn.microsoft.com/en-us/windows/desktop/Services/service-control-handler-function).

## macOS Intel

Use a system LaunchDaemon for automatic background start independent of login. A LaunchDaemon's SIGTERM can mean update/stop or machine shutdown, so it cannot by itself prove a shutdown. Apple's `kIOMessageSystemWillPowerOff` is **not delivered to user-space notification clients**, and `NSWorkspace.willPowerOffNotification` is a workspace notification associated with a logged-in graphical session, not an established system LaunchDaemon hook. The Phase 6 prototype must find and validate a native system-context signal or helper that reliably distinguishes shutdown from service stop on supported Intel macOS versions. If none is available, report confirmed-shutdown capture as a product limitation rather than recording false shutdowns; recovery still records unexpected session endings with unknown exact time. This is a feasibility gate, not a claim of completed macOS support.

Sources: [Apple LaunchDaemon context](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/DesigningDaemons.html), [IOKit notification restriction](https://developer.apple.com/documentation/iokit/kiomessagesystemwillpoweroff), [NSWorkspace notification](https://developer.apple.com/documentation/AppKit/NSWorkspace/willPowerOffNotification).

### Phase 5 Windows implementation status

The Windows adapter now derives a kernel boot epoch with `psutil.boot_time()` and persists an independent power-session UUID. A confirmed SCM preshutdown closes the current session. If the service starts again with the same kernel epoch, it creates a fresh user-visible session with the observation timestamp (`agent_clock`), handling the Fast Startup design where the kernel session is hibernated. A changed kernel epoch uses the OS boot estimate (`os_boot_time`). Service restarts, sleep, and normal hibernation should retain the same UUID. This policy is covered by portable tests only; `psutil.boot_time()` stability across sleep and wall-clock changes must be checked natively.

The pywin32 service accepts `SERVICE_CONTROL_PRESHUTDOWN` and persists before bounded network sync. `SERVICE_CONTROL_STOP` only stops the service. Windows preshutdown cancellation remains ambiguous and no correction record is implemented; inspect native evidence before claiming reliable normal-shutdown history. Microsoft documents that preshutdown handling delays shutdown until the service finishes or times out: [service controls](https://learn.microsoft.com/en-us/windows/win32/services/service-control-handler-function). Microsoft also documents Fast Startup as a form of shutdown that saves the kernel session: [system power states](https://learn.microsoft.com/en-us/windows/win32/power/system-power-states). The separate local `windows-power-state.json` is mutable session metadata, while historical power events remain in append-only `events.jsonl`.

The shared diagnostics interface applies to Linux and Windows; future macOS LaunchDaemon installation must provide the same pre-install connection test, post-install service status, real heartbeat acknowledgment check, and JSON diagnostic results. macOS implementation remains Phase 6.
