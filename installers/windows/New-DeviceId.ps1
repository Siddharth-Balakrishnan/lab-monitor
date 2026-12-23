param([Parameter(Mandatory=$true)][string]$OutputFile)
$id = [Guid]::NewGuid().ToString('D').ToLowerInvariant()
[System.IO.File]::WriteAllText($OutputFile, $id, [System.Text.Encoding]::ASCII)
