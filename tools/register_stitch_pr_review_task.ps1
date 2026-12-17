param(
    [string]$TaskName = 'HUGUR Stitch PR Review Sync',
    [string]$At = '09:30'
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$scriptPath = Join-Path $PSScriptRoot 'stitch_pr_review_sync.py'
if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
    throw 'Stitch PR review sync script is missing.'
}

$pythonPath = (Get-Command python -ErrorAction Stop).Source
$action = New-ScheduledTaskAction `
    -Execute $pythonPath `
    -Argument ('"' + $scriptPath + '" --generate-insights') `
    -WorkingDirectory $repoRoot
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 15) `
    -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal `
    -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) `
    -LogonType Interactive `
    -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description 'Refresh GitHub PR review metadata and request Stitch Loop insights.' `
    -Force | Out-Null

$task = Get-ScheduledTask -TaskName $TaskName
$info = Get-ScheduledTaskInfo -TaskName $TaskName
Write-Output "Registered $($task.TaskName); next run: $($info.NextRunTime)"
