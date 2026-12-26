<#
.SYNOPSIS
    Starts yourOS on Windows (PowerShell 5.1 and PowerShell 7+).
#>
[CmdletBinding()]
param(
    [switch]$NoBrowser,
    [int]$WaitSeconds = 90,
    [switch]$Help
)

$ErrorActionPreference = 'Stop'

if ($Help) {
    Write-Host @"
Usage: powershell -ExecutionPolicy Bypass -File .\start.ps1 [options]

Prepares the workspace, builds the frontend if missing, starts the yourOS
backend, and opens the browser once healthy.

Options:
  -NoBrowser           Start the server without opening a browser window.
  -WaitSeconds <int>   Seconds to wait for the backend to answer (default 90).
  -Help                Show this help message and exit.
"@
    exit 0
}

$RepoRoot = $PSScriptRoot
if (-not $RepoRoot) { $RepoRoot = (Get-Location).Path }

$ApiDir = Join-Path $RepoRoot 'api'
$VenvScripts = Join-Path (Join-Path $ApiDir '.venv') 'Scripts'
$VenvPython = Join-Path $VenvScripts 'python.exe'
$VenvPythonW = Join-Path $VenvScripts 'pythonw.exe'
$CtlScript = Join-Path (Join-Path $RepoRoot 'scripts') 'youros_ctl.py'

if (-not (Test-Path $VenvPython)) {
    Write-Error "Python environment not found at $VenvPython. Run .\install.ps1 first."
    exit 1
}

$LocalBin = Join-Path (Join-Path $HOME '.local') 'bin'
if (Test-Path $LocalBin) {
    $env:PATH = "$LocalBin;$env:PATH"
}

& $VenvPython -X utf8 $CtlScript prepare

$DistIndex = Join-Path (Join-Path (Join-Path $RepoRoot 'app') 'dist') 'index.html'
if (-not (Test-Path $DistIndex)) {
    Write-Host "Building the frontend (first time only)..."
    Push-Location (Join-Path $RepoRoot 'app')
    try {
        & npm run build
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    } finally {
        Pop-Location
    }
}

& $VenvPython -X utf8 $CtlScript tasks-registered *> $null
$tasksRegistered = ($LASTEXITCODE -eq 0)

if ($tasksRegistered) {
    & $VenvPython -X utf8 $CtlScript start-tasks --wait $WaitSeconds
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} else {
    $dataDir = if ($env:YOUROS_HOME) { $env:YOUROS_HOME } else { Join-Path $HOME '.youros' }
    $hasCert = (Test-Path (Join-Path $dataDir 'localhost.crt')) -and (Test-Path (Join-Path $dataDir 'localhost.key'))
    $scheme = if ($hasCert) { 'https' } else { 'http' }
    $healthUrl = "${scheme}://127.0.0.1:8000/api/health"

    $alreadyUp = $false
    try {
        $resp = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 $healthUrl
        if ($resp.StatusCode -eq 200 -and ($resp.Content -match 'myos-api')) {
            $alreadyUp = $true
        }
    } catch { }

    if ($alreadyUp) {
        Write-Host "yourOS is already running."
    } else {
        $logDir = Join-Path $dataDir 'logs'
        if (-not (Test-Path $logDir)) {
            New-Item -ItemType Directory -Path $logDir -Force | Out-Null
        }
        $runner = if (Test-Path $VenvPythonW) { $VenvPythonW } else { $VenvPython }
        Start-Process -FilePath $runner `
            -ArgumentList '-X', 'utf8', 'run_server.py', '--host', '127.0.0.1', '--port', '8000', '--no-access-log' `
            -WorkingDirectory $ApiDir -WindowStyle Hidden

        $deadline = (Get-Date).AddSeconds($WaitSeconds)
        $ready = $false
        while ((Get-Date) -lt $deadline) {
            try {
                $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 $healthUrl
                if ($r.StatusCode -eq 200 -and ($r.Content -match 'myos-api')) {
                    $ready = $true
                    break
                }
            } catch { }
            Start-Sleep -Seconds 1
        }
        if (-not $ready) {
            $logFile = Join-Path $logDir 'backend.log'
            Write-Error "yourOS did not answer within $WaitSeconds seconds. Check $logFile."
            exit 1
        }
        Write-Host "yourOS is running."
    }
}

if (-not $NoBrowser) {
    & $VenvPython -X utf8 $CtlScript open-when-ready --detach
}

exit 0
