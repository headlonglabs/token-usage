#Requires -Version 7
# Adds three scheduled tasks for the current user, in the Task Scheduler folder HeadlongLabs. Run again to update them; -Remove deletes them.
param([switch]$Remove)
$ErrorActionPreference = 'Stop'
$names = 'Token usage server', 'Token usage daily scan', 'Token usage popup'
$folder = '\HeadlongLabs\'
if ($Remove) {
    Unregister-ScheduledTask -TaskPath $folder -TaskName $names -Confirm:$false
    return
}
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$python = Join-Path (Split-Path (Get-Command python).Source) 'pythonw.exe'  # No console window.
$common = @{ AllowStartIfOnBatteries = $true; DontStopIfGoingOnBatteries = $true; StartWhenAvailable = $true; MultipleInstances = 'IgnoreNew' }
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -Force -TaskPath $folder -TaskName $names[0] -Principal $principal `
    -Description 'Serves the token usage dashboard at http://127.0.0.1:5480/' `
    -Action (New-ScheduledTaskAction -Execute $python -Argument 'server.py' -WorkingDirectory $PSScriptRoot) `
    -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $user) `
    -Settings (New-ScheduledTaskSettingsSet @common -ExecutionTimeLimit ([timespan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1))

Register-ScheduledTask -Force -TaskPath $folder -TaskName $names[1] -Principal $principal `
    -Description 'Saves token usage to data\history.json before old logs are deleted' `
    -Action (New-ScheduledTaskAction -Execute $python -Argument 'collector.py' -WorkingDirectory $PSScriptRoot) `
    -Trigger (New-ScheduledTaskTrigger -Daily -At '9:00 AM') `
    -Settings (New-ScheduledTaskSettingsSet @common -ExecutionTimeLimit (New-TimeSpan -Minutes 10))

Register-ScheduledTask -Force -TaskPath $folder -TaskName $names[2] -Principal $principal `
    -Description 'Shows the current limits when Ctrl+Alt+Y is pressed' `
    -Action (New-ScheduledTaskAction -Execute $python -Argument 'popup.py' -WorkingDirectory $PSScriptRoot) `
    -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $user) `
    -Settings (New-ScheduledTaskSettingsSet @common -ExecutionTimeLimit ([timespan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1))
