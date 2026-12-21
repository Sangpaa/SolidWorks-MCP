# Raise the Windows commit limit so SolidWorks' high-water heap does not hit
# "Windows resources are very low".
#
# Why: SolidWorks keeps the memory it once used committed (reused inside its own
# heap, never returned to Windows). Most of it is not in RAM (22 GB committed,
# 4.9 GB in RAM on 2026-12-18), so backing it with page file costs disk space,
# not speed. The limit is RAM + page file; an automatic page file here was
# 9.3 GB, giving 40.9 GB.
#
# Run in an elevated PowerShell (Run as administrator), then reboot:
#   powershell -ExecutionPolicy Bypass -File scripts\set_pagefile.ps1
# Undo: System > Advanced system settings > Performance > Advanced > Virtual
# memory > "Automatically manage paging file size".

param([int]$InitialMB = 32768, [int]$MaximumMB = 65536, [string]$Path = 'C:\pagefile.sys')

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { Write-Error 'Run this in an elevated PowerShell (Run as administrator).'; exit 1 }

$drive = (Split-Path $Path -Qualifier).TrimEnd(':')
$freeMB = [math]::Floor((Get-PSDrive $drive).Free / 1MB)
if ($freeMB -lt $MaximumMB + 20480) { Write-Error "Only $freeMB MB free on $($drive): keep 20 GB spare beyond the page file."; exit 1 }

$cs = Get-CimInstance Win32_ComputerSystem
if ($cs.AutomaticManagedPagefile) { Set-CimInstance -InputObject $cs -Property @{ AutomaticManagedPagefile = $false } }

$pf = Get-CimInstance Win32_PageFileSetting | Where-Object { $_.Name -ieq $Path }
if (-not $pf) { $pf = New-CimInstance -ClassName Win32_PageFileSetting -Property @{ Name = $Path } }
Set-CimInstance -InputObject $pf -Property @{ InitialSize = [uint32]$InitialMB; MaximumSize = [uint32]$MaximumMB }

Get-CimInstance Win32_PageFileSetting | Select-Object Name, InitialSize, MaximumSize | Format-Table
Write-Host "Set. Reboot for it to take effect; afterwards the commit limit is about RAM + $([math]::Round($InitialMB/1024)) GB."
