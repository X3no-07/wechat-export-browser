# 定时自动导出：每小时跑一次 auto_export.py（只导新增）
# 用法：改好下面三个路径后，右键用 PowerShell 跑一次，就会建任务。
# 任务名：WeChatAutoExport，触发器：每小时一次，允许用电池。
# 想改频率，改 $trigger 的 RepetitionInterval；想停掉，在任务计划程序里禁用它。

$taskName = "WeChatAutoExport"
# 下面三行改成你自己的路径（不要带中文引号之外的多余空格）
$scriptDir = "C:\path\to\wechat-export"
$script = "$scriptDir\auto_export.py"
$pythonw = "C:\Program Files\Python38\pythonw.exe"
if (-not (Test-Path $pythonw)) { $pythonw = (Get-Command pythonw.exe).Source }

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$script`"" -WorkingDirectory $scriptDir
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Days 365)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
  Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
}
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal | Out-Null
Write-Output "created $taskName -> $pythonw $script (hourly)"
Write-Output "日志在 $scriptDir\auto_export.log，失败会在里面写原因"
