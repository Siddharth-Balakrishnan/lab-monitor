#ifndef AppVersion
  #define AppVersion "0.6.2-dev"
#endif
[Setup]
AppName=Lab Monitor
AppVersion={#AppVersion}
DefaultDirName={autopf}\LabMonitor
DefaultGroupName=Lab Monitor
OutputBaseFilename=LabMonitorSetup-{#AppVersion}-x64
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\LabMonitorCLI\lab-monitor.exe

[Files]
Source: "..\..\dist\LabMonitorCLI\*"; DestDir: "{app}\LabMonitorCLI"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "..\..\dist\LabMonitorService\*"; DestDir: "{app}\LabMonitorService"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "Test-Connection.ps1"; Flags: dontcopy
Source: "Read-DeviceId.ps1"; Flags: dontcopy
Source: "New-DeviceId.ps1"; Flags: dontcopy

[UninstallRun]
Filename: "{app}\LabMonitorService\lab-monitor-service.exe"; Parameters: "stop"; Flags: runhidden waituntilterminated
Filename: "{app}\LabMonitorService\lab-monitor-service.exe"; Parameters: "remove"; Flags: runhidden waituntilterminated

[Code]
var
  ConfigPage: TInputQueryWizardPage;
  CredentialPage: TInputFileWizardPage;
  CaPage: TInputFileWizardPage;
  UseHostname: TNewCheckBox;
  TestButton: TNewButton;
  DeviceId: String;
  Configured: Boolean;
  PostReport: AnsiString;

procedure TestClick(Sender: TObject);
var ResultCode: Integer; Report: String; Output: AnsiString; Credential: String;
begin
  Credential := CredentialPage.Values[0];
  Report := ExpandConstant('{tmp}\lab-monitor-test.txt');
  ExtractTemporaryFile('Test-Connection.ps1');
  if Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\Test-Connection.ps1') + '" -Lab "' + ConfigPage.Values[0] + '" -Url "' + ConfigPage.Values[1] + '" -DeviceId "' + DeviceId + '" -CredentialFile "' + Credential + '" -CaBundle "' + CaPage.Values[0] + '" -OutputFile "' + Report + '"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then begin
    if LoadStringFromFile(Report, Output) then
      MsgBox('Device UUID: ' + DeviceId + #13#10 + Output, mbInformation, MB_OK)
    else MsgBox('Connection test report could not be read.', mbError, MB_OK);
  end
  else MsgBox('Connection test could not run. Review the entered settings.', mbError, MB_OK);
end;

procedure InitializeWizard;
var Existing: String; ResultCode: Integer; DeviceIdText: AnsiString;
begin
  Configured := False;
  Existing := ExpandConstant('{commonappdata}\LabMonitor\config.json');
  if FileExists(Existing) then begin
    { Extract existing UUID without putting credentials on a command line. }
    ExtractTemporaryFile('Read-DeviceId.ps1');
    Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
      '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\Read-DeviceId.ps1') + '" -ConfigFile "' + Existing + '" -OutputFile "' + ExpandConstant('{tmp}\existing-device-id.txt') + '"',
      '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    if not LoadStringFromFile(ExpandConstant('{tmp}\existing-device-id.txt'), DeviceIdText) then
      RaiseException('Existing device UUID could not be read');
    DeviceId := DeviceIdText;
    DeviceId := Trim(DeviceId);
  end else begin
    ExtractTemporaryFile('New-DeviceId.ps1');
    if Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
      '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\New-DeviceId.ps1') + '" -OutputFile "' + ExpandConstant('{tmp}\new-device-id.txt') + '"',
      '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then begin
      if not LoadStringFromFile(ExpandConstant('{tmp}\new-device-id.txt'), DeviceIdText) then
        RaiseException('Unable to generate device UUID');
      DeviceId := DeviceIdText;
    end else
      RaiseException('Unable to generate device UUID');
    DeviceId := Trim(DeviceId);
  end;
  ConfigPage := CreateInputQueryPage(wpSelectDir, 'Laboratory configuration', 'Configure this computer', 'Provision this device UUID on its laboratory node before supplying its enrollment credential: ' + DeviceId);
  ConfigPage.Add('Laboratory ID:', False);
  ConfigPage.Add('Heartbeat node URL:', False);
  ConfigPage.Add('Display name (optional):', False);
  ConfigPage.Values[2] := GetEnv('COMPUTERNAME');
  UseHostname := TNewCheckBox.Create(WizardForm);
  UseHostname.Parent := ConfigPage.Surface;
  UseHostname.Top := ConfigPage.Edits[2].Top + ConfigPage.Edits[2].Height + ScaleY(10);
  UseHostname.Caption := 'Use existing system hostname as display name';
  UseHostname.Checked := True;
  CredentialPage := CreateInputFilePage(ConfigPage.ID, 'Enrollment credential', 'Select the per-device credential file', 'The file must belong to the UUID shown on the previous page.');
  CredentialPage.Add('Credential file:', 'Credential files|*.*', '.txt');
  CaPage := CreateInputFilePage(CredentialPage.ID, 'Trusted node CA', 'Select the development or college CA bundle', 'TLS verification stays enabled. The root certificate must already be trusted by Windows for this pre-install test.');
  CaPage.Add('CA certificate PEM (optional):', 'PEM certificates|*.pem;*.crt', '.pem');
  TestButton := TNewButton.Create(WizardForm);
  TestButton.Parent := CaPage.Surface;
  TestButton.Top := CaPage.Edits[0].Top + CaPage.Edits[0].Height + ScaleY(15);
  TestButton.Caption := 'Test Connection';
  TestButton.OnClick := @TestClick;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var ResultCode: Integer; NameArg, CaArg, Target, Cli, ServiceExe, ActualId: String;
begin
  if CurStep = ssInstall then begin
    ServiceExe := ExpandConstant('{app}\LabMonitorService\lab-monitor-service.exe');
    if FileExists(ServiceExe) then Exec(ServiceExe, 'stop', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Exit;
  end;
  if CurStep <> ssPostInstall then Exit;
  Target := ExpandConstant('{commonappdata}\LabMonitor');
  ForceDirectories(Target);
  Cli := ExpandConstant('{app}\LabMonitorCLI\lab-monitor.exe');
  ServiceExe := ExpandConstant('{app}\LabMonitorService\lab-monitor-service.exe');
  if not FileExists(Target + '\config.json') then begin
    ActualId := DeviceId;
    CaArg := '';
    if (CaPage.Values[0] <> '') then begin
      if not FileCopy(CaPage.Values[0], Target + '\node-ca.pem', False) then begin
        MsgBox('CA bundle copy failed. Service was not started.', mbError, MB_OK); Exit;
      end;
      CaArg := ' --ca-bundle "' + Target + '\node-ca.pem"';
    end;
    if UseHostname.Checked then NameArg := '' else NameArg := ' --name "' + ConfigPage.Values[2] + '"';
    if not Exec(Cli, '--data-dir "' + Target + '" config init --lab "' + ConfigPage.Values[0] + '" --node-url "' + ConfigPage.Values[1] + '" --credential-file "' + Target + '\credential" --device-id "' + ActualId + '"' + NameArg + CaArg, '', SW_HIDE, ewWaitUntilTerminated, ResultCode) or (ResultCode <> 0) then begin
      MsgBox('Configuration failed. Service was not started.', mbError, MB_OK); Exit;
    end;
  end;
  if not FileExists(Target + '\credential') and not FileCopy(CredentialPage.Values[0], Target + '\credential', False) then begin
    MsgBox('Credential copy failed. Service was not started.', mbError, MB_OK); Exit;
  end;
  if not Exec(ExpandConstant('{sys}\icacls.exe'), '"' + Target + '" /inheritance:r /grant:r "SYSTEM:(OI)(CI)F" "Administrators:(OI)(CI)F" "LOCAL SERVICE:(OI)(CI)M"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) or (ResultCode <> 0) then begin MsgBox('Storage ACL setup failed.', mbError, MB_OK); Exit; end;
  if not Exec(ExpandConstant('{sys}\icacls.exe'), '"' + Target + '\credential" /inheritance:r /grant:r "SYSTEM:F" "Administrators:F" "LOCAL SERVICE:R"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) or (ResultCode <> 0) then begin MsgBox('Credential ACL setup failed.', mbError, MB_OK); Exit; end;
  if not FileExists(ExpandConstant('{commonappdata}\LabMonitor\config.json')) then Exit;
  Exec(ServiceExe, 'remove', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  if not Exec(ServiceExe, '--startup auto --username "NT AUTHORITY\LocalService" install', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) or (ResultCode <> 0) then begin
    MsgBox('Service registration failed. Review installation logs.', mbError, MB_OK); Exit;
  end;
  Exec(ExpandConstant('{sys}\sc.exe'), 'failure LabMonitorAgent reset= 86400 actions= restart/5000/restart/5000', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  if Exec(ServiceExe, 'start', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) and (ResultCode = 0) then begin
    Configured := True;
    Sleep(4000);
    if not Exec(Cli, '--data-dir "' + Target + '" service status', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) or (ResultCode <> 0) then
      Configured := False;
    Exec(Cli, '--data-dir "' + Target + '" test --json --output "' + ExpandConstant('{tmp}\lab-monitor-post-test.json') + '"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    if not LoadStringFromFile(ExpandConstant('{tmp}\lab-monitor-post-test.json'), PostReport) then
      PostReport := 'Post-install diagnostics unavailable';
    MsgBox('Post-install diagnostics:' + #13#10 + PostReport, mbInformation, MB_OK);
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpFinished then begin
    if Configured then WizardForm.FinishedLabel.Caption := 'Lab Monitor service installed and started. Device UUID: ' + DeviceId + '. Historical data is preserved in ProgramData. Run lab-monitor.exe test --verbose to review diagnostics.'
    else WizardForm.FinishedLabel.Caption := 'Binaries installed. Service setup needs review. Historical data is preserved in ProgramData.';
  end;
end;
