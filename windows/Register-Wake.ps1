#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Binding,
    [Parameter(Mandatory=$true)][string]$Python,
    [ValidateRange(1,60)][int]$IntervalMinutes = 3,
    [ValidateRange(15,600)][int]$FirstDelaySeconds = 30
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$entry = Join-Path $root 'watch.py'
$file = (Resolve-Path -LiteralPath $Binding).Path
$py = (Resolve-Path -LiteralPath $Python).Path
$pyw = (Resolve-Path -LiteralPath (Join-Path (Split-Path -Parent $py) 'pythonw.exe')).Path
$config = Get-Content -Encoding UTF8 -LiteralPath $file -Raw | ConvertFrom-Json
$name = $config.task
if ($name -notmatch '^Automation02-[a-zA-Z0-9-]+$') { throw 'Invalid task name' }
if (Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue) {
    throw 'Existing task will not be replaced'
}
$sha = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant()
$signature = Get-AuthenticodeSignature -LiteralPath $config.agy
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.GetNameInfo('SimpleName',$false) -ne 'Google LLC') {
    throw 'Expected Google LLC signature'
}
$check = & $py -E -s -B -X utf8 $entry preflight --binding $file
if ($LASTEXITCODE -ne 0 -or (($check -join [Environment]::NewLine) | ConvertFrom-Json).phase -ne 'waiting') { throw 'Preflight failed' }
$argv = '-E -s -B -X utf8 "{0}" tick --binding "{1}" --pin {2}' -f $entry,$file,$sha
$action = New-ScheduledTaskAction -Execute $pyw -Argument $argv -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddSeconds($FirstDelaySeconds) -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes)
$who = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $who -LogonType Interactive -RunLevel Limited
$options = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 20)
$definition = New-ScheduledTask -Action $action -Trigger $trigger -Settings $options -Principal $principal -Description 'Automation 0.2: verify the single pinned Antigravity handoff. Stop after receipt or conflict.'
Register-ScheduledTask -TaskName $name -TaskPath '\' -InputObject $definition | Out-Null
$task = Get-ScheduledTask -TaskName $name -TaskPath '\'
if ($task.Actions.Execute -ne $pyw -or $task.Actions.Arguments -ne $argv) {
    Disable-ScheduledTask -InputObject $task | Out-Null
    throw 'Task action mismatch'
}
$task | Get-ScheduledTaskInfo | Select-Object TaskName,NextRunTime,LastTaskResult
