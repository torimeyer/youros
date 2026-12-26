<#
.SYNOPSIS
    Stops yourOS on Windows (PowerShell 5.1 and PowerShell 7+).
#>
[CmdletBinding()]
param(
    [int]$Port = 8000,
    [int]$FrontendPort = 3010,
    [switch]$Help
)

$ErrorActionPreference = 'Stop'

if ($Help) {
    Write-Host @"
Usage: powershell -ExecutionPolicy Bypass -File .\stop.ps1 [options]

Stops yourOS Scheduled Tasks (if registered) and any verified yourOS backend
or frontend processes on the configured ports without touching foreign apps.

Options:
  -Port <int>           Backend port (default 8000).
  -FrontendPort <int>   Frontend dev port (default 3010).
  -Help                 Show this help message and exit.
"@
    exit 0
}

$RepoRoot = $PSScriptRoot
if (-not $RepoRoot) { $RepoRoot = (Get-Location).Path }

$CtlScript = Join-Path (Join-Path $RepoRoot 'scripts') 'youros_ctl.py'
$VenvPython = Join-Path (Join-Path (Join-Path (Join-Path $RepoRoot 'api') '.venv') 'Scripts') 'python.exe'

if (Test-Path $VenvPython) {
    & $VenvPython -X utf8 $CtlScript stop --port $Port --frontend-port $FrontendPort
    exit $LASTEXITCODE
}

$pyCmd = Get-Command py -ErrorAction SilentlyContinue
if ($pyCmd) {
    & $pyCmd.Source -3 -X utf8 $CtlScript stop --port $Port --frontend-port $FrontendPort
    exit $LASTEXITCODE
}

$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if ($pythonCmd) {
    & $pythonCmd.Source -X utf8 $CtlScript stop --port $Port --frontend-port $FrontendPort
    exit $LASTEXITCODE
}

Write-Error "Python was not found to run scripts\youros_ctl.py stop."
exit 1
