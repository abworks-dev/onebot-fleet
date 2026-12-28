param([ValidateSet("enable","disable","notify")][string]$Action,[string]$First,[string]$Second)
$ErrorActionPreference = 'Stop'
if ($Action -eq 'notify') {
    $messages = @{
        login='登录已失效，请在面板内扫码。'
        conflict='端口或账号池被占用，已暂停自动接管。'
        stopped='服务停止，请检查账号状态。'
        waiting='客户端启动后尚未上线。'
        offline='连接中断，正在尝试恢复。'
        held='账号或投递保护生效，请核对状态。'
        stalled='服务心跳异常，保留原进程以避免重复连接。'
        delivery='投递未确认，请先核对，避免重复发送。'
        exhausted='已连续尝试三次，暂停自动重启。'
        restored='连接已恢复。'
        test='桌面提醒测试成功。'
    }
    if (-not $messages.ContainsKey($First)) {exit 2}
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    $tray=New-Object System.Windows.Forms.NotifyIcon
    try {
        $tray.Icon=[System.Drawing.SystemIcons]::Information
        $tray.Visible=$true
        $tray.ShowBalloonTip(6500,"OneBot Fleet · $([int]$Second)",$messages[$First],[System.Windows.Forms.ToolTipIcon]::Info)
        Start-Sleep -Seconds 8
    } finally { $tray.Dispose() }
    exit 0
}
$expected=Join-Path ([Environment]::GetFolderPath('Startup')) 'OneBot Fleet.lnk'
if ($Second -ne $expected) {exit 3}
$path=Join-Path $PSScriptRoot 'watch.py'
if (-not (Test-Path -LiteralPath $path) -or -not (Test-Path -LiteralPath $First)) {exit 4}
$ws=New-Object -ComObject WScript.Shell
$shortcut=$ws.CreateShortcut($expected)
if ((Test-Path -LiteralPath $expected) -and $shortcut.Description -ne 'OneBot Fleet local supervisor') {exit 5}
if ($Action -eq 'disable') {
    if(Test-Path -LiteralPath $expected){Remove-Item -LiteralPath $expected -Force}
} else {
    $shortcut.TargetPath=$First
    $shortcut.Arguments='-I -B "'+$path+'"'
    $shortcut.Description='OneBot Fleet local supervisor'
    $shortcut.WorkingDirectory=$PSScriptRoot
    $shortcut.WindowStyle=7
    $shortcut.Save()
}
