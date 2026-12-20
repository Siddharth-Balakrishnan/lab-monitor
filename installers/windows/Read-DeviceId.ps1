param([string]$ConfigFile,[string]$OutputFile)
$cfg = Get-Content -LiteralPath $ConfigFile -Raw | ConvertFrom-Json
$uuid = [Guid]::Parse($cfg.device_id).ToString()
[System.IO.File]::WriteAllText($OutputFile,$uuid)
