# Installs, updates and uninstalls the built installer. Only for a throw-away
# machine (CI): it writes to the current user's installed programs.
$ErrorActionPreference = 'Stop'
$version = (Get-Content version.json -Raw | ConvertFrom-Json).version
$setup = (Resolve-Path "installer_output\Bytehound_Setup_$version.exe").Path
$app = Join-Path $env:RUNNER_TEMP 'My Tools\Bytehound'

function Install([string[]]$extra) {
    $arguments = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/CURRENTUSER') + $extra
    # Not -Wait: it also waits for the app that Setup starts after an update.
    $p = Start-Process -FilePath $setup -ArgumentList $arguments -PassThru
    $null = $p.Handle          # keeps ExitCode readable
    if (-not $p.WaitForExit(300000)) { throw 'Setup did not finish within 5 minutes' }
    if ($p.ExitCode -ne 0) { throw "Setup failed with exit code $($p.ExitCode)" }
}
function Assert([bool]$ok, [string]$what) {
    if (-not $ok) { throw "FAILED: $what" }
    Write-Host "OK  $what"
}

Install @("/DIR=`"$app`"")
Assert (Test-Path "$app\Bytehound.exe") 'installed'
foreach ($f in 'version.json', 'LICENSE.txt', 'THIRD_PARTY_NOTICES.txt', 'licenses\LGPL-3.0.txt') {
    Assert (Test-Path "$app\$f") "$f is installed"
}
& "$PSScriptRoot\ci_selftest.ps1" -Exe "$app\Bytehound.exe"

# A file of the user, and one left over from an older version.
Set-Content "$app\my config.csv" 'mine'
Set-Content "$app\_internal\old_version.dll" 'stale'

# The update the app itself starts: same folder, and the app comes back.
Install @('/RELAUNCH=1')
Assert (Test-Path "$app\my config.csv") "update keeps the user's file"
Assert (-not (Test-Path "$app\_internal\old_version.dll")) 'update removes stale program files'
Start-Sleep -Seconds 5
$running = @(Get-Process Bytehound -ErrorAction SilentlyContinue)
Assert ($running.Count -gt 0) 'app is started again after the update'
$running | Stop-Process -Force
Start-Sleep -Seconds 2

$u = Start-Process -FilePath "$app\unins000.exe" -ArgumentList '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART' -PassThru -Wait
for ($i = 0; $i -lt 30 -and (Test-Path "$app\_internal"); $i++) { Start-Sleep -Seconds 1 }
Assert (-not (Test-Path "$app\Bytehound.exe")) 'uninstalled'
Assert (-not (Test-Path "$app\_internal")) 'program files removed'
Assert (Test-Path "$app\my config.csv") "uninstall keeps the user's file"
