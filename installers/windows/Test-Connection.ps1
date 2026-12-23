param([Parameter(Mandatory=$true)][string]$Lab,[Parameter(Mandatory=$true)][string]$Url,[Parameter(Mandatory=$true)][string]$DeviceId,[Parameter(Mandatory=$true)][string]$CredentialFile,[Parameter(Mandatory=$true)][string]$OutputFile,[string]$CaBundle='')
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$results = [System.Collections.Generic.List[string]]::new()
function Add($state,$name,$message) { $results.Add("$state $name - $message") }
try {
  if (-not (Test-Path -LiteralPath $CredentialFile)) { throw 'Credential file missing' }
  $token = (Get-Content -LiteralPath $CredentialFile -Raw).Trim()
  if (-not $token) { throw 'Credential file empty' }
  Add 'PASS' 'credential' 'Credential file readable'
} catch { Add 'FAIL' 'credential' 'Credential file unavailable'; $token = '' }
if ($CaBundle) {
  if (Test-Path -LiteralPath $CaBundle) { Add 'PASS' 'tls-ca-bundle' 'Selected CA bundle is readable' }
  else { Add 'FAIL' 'tls-ca-bundle' 'Selected CA bundle is unavailable' }
}
try {
  $uri = [Uri]$Url
  if ($uri.Scheme -ne 'https' -and -not ($uri.Scheme -eq 'http' -and $uri.Host -in @('localhost','127.0.0.1','::1'))) { throw 'HTTPS required outside loopback' }
  [System.Net.Dns]::GetHostAddresses($uri.Host) | Out-Null
  Add 'PASS' 'dns' 'Node hostname resolved'
} catch { Add 'FAIL' 'dns' 'Invalid URL or DNS resolution failed'; $results | Set-Content -LiteralPath $OutputFile; exit 1 }
try {
  $port = if ($uri.IsDefaultPort) { if ($uri.Scheme -eq 'https') {443} else {80} } else {$uri.Port}
  $tcp = [System.Net.Sockets.TcpClient]::new()
  $task = $tcp.ConnectAsync($uri.Host,$port)
  if (-not $task.Wait(3000)) { throw 'timeout' }
  $tcp.Dispose()
  Add 'PASS' 'tcp' 'Node TCP port reachable'
} catch { Add 'FAIL' 'tcp' 'Node TCP port unreachable'; $results | Set-Content -LiteralPath $OutputFile; exit 1 }
try {
  $health = Invoke-RestMethod -Uri ($Url.TrimEnd('/') + '/health') -TimeoutSec 3
  if ($health.status -ne 'ok' -or $health.laboratory_id -ne $Lab) { throw 'lab mismatch' }
  Add 'PASS' 'health-and-tls' 'Node health and TLS verification succeeded'
} catch { Add 'FAIL' 'health-and-tls' 'Node health, laboratory membership, or TLS verification failed'; $results | Set-Content -LiteralPath $OutputFile; exit 1 }
if ($token) {
  try {
    $result = Invoke-RestMethod -Uri ($Url.TrimEnd('/') + "/api/v1/diagnostics/device/$DeviceId") -Headers @{Authorization="Bearer $token"} -TimeoutSec 3
    if ($result.device_id -ne $DeviceId -or $result.laboratory_id -ne $Lab) { throw 'identity mismatch' }
    Add 'PASS' 'device-auth' 'Device enrollment accepted'
    if ($result.central_configured -and $result.last_successful_forward_at -and $result.pending_central_events -eq 0) { Add 'PASS' 'central' 'Central forwarding recently succeeded' }
    else { Add 'WARNING' 'central' 'Central forwarding unconfigured, pending, or not yet confirmed' }
  } catch { Add 'FAIL' 'device-auth' 'Device enrollment rejected or diagnostic endpoint unavailable' }
}
$results | Set-Content -LiteralPath $OutputFile
