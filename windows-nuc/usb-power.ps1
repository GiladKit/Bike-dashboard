<#
=============================================================================
 usb-power.ps1 - stop Windows from switching USB devices off to save power

 Windows can suspend USB ports and devices it thinks are idle, and a camera or a USB-serial GPS that
 is switched off that way drops out of the dashboard. This turns that off for every USB device:
   1. "USB selective suspend" in the current power plan (on mains and on battery)
   2. "Allow the computer to turn off this device to save power" on every USB hub and device

 Run it once (it asks for administrator permission):
     powershell -ExecutionPolicy Bypass -File .\usb-power.ps1
 Undo (Windows defaults again):
     powershell -ExecutionPolicy Bypass -File .\usb-power.ps1 -Undo
 Re-running it is safe. Run it again after plugging a camera or hub into a new port.
=============================================================================
#>
param([switch]$Undo)
$ErrorActionPreference = 'Stop'

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
         ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
  $extra = if ($Undo) { ' -Undo' } else { '' }
  Start-Process powershell -Verb RunAs -ArgumentList "-NoProfile -ExecutionPolicy Bypass -NoExit -File `"$PSCommandPath`"$extra"
  exit
}

# 1. USB selective suspend: 0 = disabled, 1 = enabled (the Windows default)
$USB_GROUP   = '2a737441-1930-4402-8d77-b2bebba308a3'     # "USB settings"
$USB_SUSPEND = '48e6b7a6-50f5-4782-a5d4-53bb8f07e226'     # "USB selective suspend setting"
$value = if ($Undo) { 1 } else { 0 }
powercfg /SETACVALUEINDEX SCHEME_CURRENT $USB_GROUP $USB_SUSPEND $value
powercfg /SETDCVALUEINDEX SCHEME_CURRENT $USB_GROUP $USB_SUSPEND $value
powercfg /SETACTIVE SCHEME_CURRENT
Write-Host ("USB selective suspend: " + $(if ($Undo) { 'enabled (default)' } else { 'disabled' }))

# 2. "Allow the computer to turn off this device to save power" (Device Manager, Power Management tab)
$n = 0
Get-CimInstance -Namespace root\wmi -ClassName MSPower_DeviceEnable -ErrorAction SilentlyContinue |
  Where-Object { $_.InstanceName -like 'USB*' } |
  ForEach-Object {
    try { Set-CimInstance -InputObject $_ -Property @{ Enable = [bool]$Undo }; $n++ } catch { }
  }
Write-Host ("'Allow the computer to turn off this device': " + $(if ($Undo) { 'on' } else { 'off' }) +
            " for $n USB devices and hubs")
Write-Host ''
Write-Host 'Done. Unplug and re-plug the cameras (or restart the NUC) so they pick up the change.'
