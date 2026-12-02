# Prints the addresses to open the dashboard at. Used by start-dashboard.cmd and setup.ps1.
# The Tailscale name is read from Tailscale itself: it can differ from the computer name
# (for example "lab-orenm2-1" when an old machine in the account already uses "lab-orenm2").
param([int]$Port = 8080)

$ips = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
         Where-Object { $_.IPAddress -notmatch '^(127\.|169\.254\.)' } | ForEach-Object IPAddress)
foreach ($ip in $ips) {
  if ($ip -notlike '100.*') { Write-Host ("  Same network:   http://{0}:{1}" -f $ip, $Port) }
}

$tsExe = Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe'
$name = $null; $tsIp = $null
if (Test-Path $tsExe) {
  try {
    $st = & $tsExe status --json 2>$null | ConvertFrom-Json
    if ($st.BackendState -eq 'Running') {
      $name = ($st.Self.DNSName -split '\.')[0]
      $tsIp = @($st.Self.TailscaleIPs | Where-Object { $_ -like '100.*' })[0]
    }
  } catch { }
}
if ($tsIp) {
  Write-Host ("  From anywhere:  http://{0}:{1}   or   http://{2}:{1}   (Tailscale on the viewing computer)" -f $name, $Port, $tsIp)
} else {
  Write-Host '  From anywhere:  Tailscale is not connected on this NUC - open Tailscale and log in'
}
