# Runs the self-tests built into Bytehound.exe and fails if one fails.
param([Parameter(Mandatory)][string]$Exe)
$ErrorActionPreference = 'Stop'
$path = (Resolve-Path $Exe).Path
$template = (Resolve-Path 'app\resources\config_template').Path
foreach ($arguments in @('--selftest-finish', '--selftest-capture', '--selftest-merge', "--validate `"$template`"")) {
    $p = Start-Process -FilePath $path -ArgumentList $arguments -PassThru
    if (-not $p.WaitForExit(300000)) { $p.Kill(); throw "'$arguments' did not finish in 5 minutes" }
    if ($p.ExitCode -ne 0) { throw "'$arguments' failed with exit code $($p.ExitCode)" }
    Write-Host "OK  $arguments"
}

# The window opens and the app keeps running.
$p = Start-Process -FilePath $path -PassThru
if ($p.WaitForExit(15000)) { throw "Bytehound.exe exited by itself with code $($p.ExitCode)" }
$p.Kill()
Write-Host 'OK  main window started'
