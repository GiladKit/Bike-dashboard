<#
=============================================================================
 setup.ps1 - set up the bike dashboard on the Windows NUC
 (the Windows version of pi/install.sh)

 Run it from this folder in PowerShell:
     powershell -ExecutionPolicy Bypass -File .\setup.ps1
 Options (combine as you like):
     -Firewall          let the Mac (same network, or Tailscale) open the dashboard; asks for admin once
     -Autostart         start the dashboard by itself every time you log in (Task Scheduler)
     -RemoveAutostart   undo -Autostart
     -NoSetup           skip choosing cameras and GPS (keep settings.json as it is)

 What it does:
   1. Checks Python, ffmpeg and the two Python packages (offers to install what is missing)
   2. Shows a picture from each camera so you can pick FRONT and REAR (saved by USB port)
   3. Finds the GPS (or ESP32) COM port and its baud rate; writes settings.json
   4. Optional: firewall rule for port 8080, and autostart at log-on
 Re-running it is safe.
=============================================================================
#>
param([switch]$Firewall, [switch]$Autostart, [switch]$RemoveAutostart, [switch]$NoSetup)
$ErrorActionPreference = 'Stop'
$App = $PSScriptRoot
$TaskName = 'Bike Dashboard'
function Say($t)  { Write-Host "`n==> $t" -ForegroundColor Cyan }
function Warn($t) { Write-Host "[!] $t" -ForegroundColor Yellow }

# ------------------------------------------------------------------ 1. Python
Say 'Checking Python'
if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
  Warn 'Python not found. Install Python 3.11 or newer from https://www.python.org/downloads/windows/'
  Warn 'then open a new PowerShell window and run this script again.'
  exit 1
}
$python  = (& py -3 -c "import sys; print(sys.executable)").Trim()
$pythonw = Join-Path (Split-Path $python) 'pythonw.exe'
Write-Host "Python: $python"

# ------------------------------------------------------------------ 2. ffmpeg
Say 'Checking ffmpeg'
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
  Warn 'ffmpeg not found.'
  if (Get-Command winget -ErrorAction SilentlyContinue) {
    $a = Read-Host 'Install it now with winget (package Gyan.FFmpeg)? [Y/n]'
    if ($a -notmatch '^[nN]') {
      winget install --id Gyan.FFmpeg -e
      Warn 'ffmpeg installed. Close this window, open a NEW PowerShell window and run setup.ps1 again.'
      exit 0
    }
  }
  Warn 'Install ffmpeg (https://www.gyan.dev/ffmpeg/builds/) and run this script again.'
  exit 1
}
Write-Host ((& ffmpeg -hide_banner -version | Select-Object -First 1))

# ------------------------------------------------------------------ 3. Python packages
Say 'Checking Python packages (aiohttp, pyserial)'
& py -3 -c "import aiohttp, serial" 2>$null
if ($LASTEXITCODE -ne 0) {
  & py -3 -m pip install --user -r (Join-Path $App 'requirements.txt')
  if ($LASTEXITCODE -ne 0) { Warn 'pip install failed (see above).'; exit 1 }
}
Write-Host 'packages OK'

# ------------------------------------------------------------------ 4. cameras + GPS
if (-not $NoSetup) {
  $running = Get-NetTCPConnection -LocalPort 8080 -State Listen -ErrorAction SilentlyContinue
  if ($running) { Warn 'The dashboard is running and holds the cameras. Stop it first (close its window, or: Stop-ScheduledTask "Bike Dashboard").' }
  Say 'Choosing FRONT and REAR camera, finding the GPS'
  Write-Host 'A picture from each camera opens. Note which number is the front one.'
  & py -3 (Join-Path $App 'server.py') --setup
  if ($LASTEXITCODE -ne 0) { exit 1 }
}

$port = 8080
$settingsFile = Join-Path $App 'settings.json'
if (Test-Path $settingsFile) {
  $p = (Get-Content $settingsFile -Raw | ConvertFrom-Json).port
  if ($p) { $port = [int]$p }
}

# ------------------------------------------------------------------ 5. firewall
if ($Firewall) {
  Say "Allowing devices on this network and on Tailscale to open the dashboard (TCP $port) and its video (8189)"
  # LocalSubnet = devices on the same Wi-Fi/LAN; 100.64.0.0/10 and fd7a:115c:a1e0::/48 = Tailscale
  # (IPv4 and IPv6). Nobody else.
  $mtx = Join-Path $App 'mediamtx\mediamtx.exe'
  $who = '-Action Allow -Profile Any -RemoteAddress LocalSubnet,100.64.0.0/10,fd7a:115c:a1e0::/48'
  $cmd = @"
Remove-NetFirewallRule -DisplayName 'Bike dashboard' -ErrorAction SilentlyContinue
Remove-NetFirewallRule -DisplayName 'Bike dashboard video' -ErrorAction SilentlyContinue
New-NetFirewallRule -DisplayName 'Bike dashboard' -Direction Inbound -Protocol TCP -LocalPort $port $who | Out-Null
New-NetFirewallRule -DisplayName 'Bike dashboard video' -Direction Inbound -Protocol UDP -LocalPort 8189 -Program '$mtx' $who | Out-Null
New-NetFirewallRule -DisplayName 'Bike dashboard video' -Direction Inbound -Protocol TCP -LocalPort 8189 -Program '$mtx' $who | Out-Null
"@
  $admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
            [Security.Principal.WindowsBuiltInRole]::Administrator)
  if ($admin) { Invoke-Expression $cmd }
  else {
    Write-Host 'Windows will ask for administrator permission.'
    $enc = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($cmd))
    Start-Process powershell -Verb RunAs -Wait -ArgumentList '-NoProfile', '-EncodedCommand', $enc
  }
  $n = @(Get-NetFirewallRule -DisplayName 'Bike dashboard', 'Bike dashboard video' -ErrorAction SilentlyContinue).Count
  if ($n -ge 3) {
    Write-Host "Firewall rules in place: TCP $port (dashboard) and UDP/TCP 8189 (video), local network + Tailscale only."
  } else { Warn "Only $n of 3 firewall rules were added." }
}

# ------------------------------------------------------------------ 6. autostart
if ($RemoveAutostart) {
  Say 'Removing autostart'
  Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
  Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
  Write-Host 'Autostart removed.'
}
if ($Autostart) {
  Say "Starting the dashboard at every log-on (Task Scheduler task '$TaskName')"
  $action   = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$App\server.py`"" -WorkingDirectory $App
  $trigger  = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
  $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
                -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
                -MultipleInstances IgnoreNew
  Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "Bike dashboard: two cameras + GPS, web GUI on port $port" -Force | Out-Null
  Start-ScheduledTask -TaskName $TaskName
  Write-Host 'Autostart registered and started (runs hidden; log in logs\server.log).'
  if (-not (Get-NetFirewallRule -DisplayName 'Bike dashboard' -ErrorAction SilentlyContinue)) {
    Warn 'The hidden autostart (pythonw.exe) needs the firewall rule for the Mac to connect: run  .\setup.ps1 -NoSetup -Firewall'
  }
}

# ------------------------------------------------------------------ done
Say 'Done'
& (Join-Path $App 'show-addresses.ps1') -Port $port
Write-Host "On this NUC:      http://localhost:$port"
Write-Host 'Start by hand:    double-click start-dashboard.cmd   (or:  py server.py)'
Write-Host "Status:           http://localhost:$port/api/status"
Write-Host "Log:              $App\logs\server.log"
