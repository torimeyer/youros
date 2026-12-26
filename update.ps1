<#
.SYNOPSIS
    Safely updates yourOS on Windows without touching personal data (PowerShell 5.1 and 7+).
#>
[CmdletBinding()]
param(
    [switch]$Yes,
    [switch]$Help
)

$ErrorActionPreference = 'Stop'

if ($Help) {
    Write-Host @"
Usage: powershell -ExecutionPolicy Bypass -File .\update.ps1 [options]

Pulls the latest yourOS changes, refreshes dependencies and the frontend build,
and restarts background tasks if configured. Personal data in ~\.youros is never touched.

Options:
  -Yes     Answer yes to prompts automatically.
  -Help    Show this help message and exit.
"@
    exit 0
}

$RepoRoot = $PSScriptRoot
if (-not $RepoRoot) { $RepoRoot = (Get-Location).Path }

$installPs1 = Join-Path $RepoRoot 'install.ps1'
$apiDir = Join-Path $RepoRoot 'api'
$appDir = Join-Path $RepoRoot 'app'
if (-not ((Test-Path $installPs1) -and (Test-Path $apiDir) -and (Test-Path $appDir))) {
    Write-Error "Run update.ps1 from inside your yourOS folder."
    exit 1
}

Write-Host ""
Write-Host "=== yourOS Safe Update ==="
Write-Host ""

Push-Location $RepoRoot
try {
    & git fetch --quiet
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Could not reach GitHub. Check your internet connection and try again."
        exit 1
    }

    $localSha = (& git rev-parse HEAD 2>$null).Trim()
    $remoteSha = (& git rev-parse '@{u}' 2>$null).Trim()
    if (-not $remoteSha) {
        Write-Host "No upstream branch configured. Refreshing local installation..." -ForegroundColor Yellow
    } elseif ($localSha -eq $remoteSha) {
        Write-Host "Already up to date." -ForegroundColor Green
    } else {
        $dirty = & git status --porcelain
        $stashed = $false
        if ($dirty) {
            if (-not $Yes) {
                $reply = Read-Host "You have local code changes. Stash them before updating? [y/N]"
                if ($reply -notin @('y', 'Y', 'yes', 'YES')) {
                    Write-Host "Update cancelled. Your files are unchanged."
                    exit 0
                }
            }
            $stamp = Get-Date -Format 'yyyy-MM-dd_HH-mm-ss'
            & git stash push -u -m "youros safe-update auto stash $stamp"
            if ($LASTEXITCODE -ne 0) {
                Write-Error "Could not stash local changes. Update cancelled."
                exit 1
            }
            $stashed = $true
        }

        & git pull --ff-only
        if ($LASTEXITCODE -ne 0) {
            Write-Error "Could not pull cleanly."
            exit 1
        }

        if ($stashed) {
            & git stash pop 2>$null
            if ($LASTEXITCODE -ne 0) {
                $backup = Join-Path $HOME ("youros-stash-backup-" + (Get-Date -Format 'yyyy-MM-dd_HH-mm-ss') + ".patch")
                & git stash show -p --include-untracked | Out-File -FilePath $backup -Encoding utf8
                Write-Host "Could not automatically reapply stashed changes; kept stash and saved patch to $backup." -ForegroundColor Yellow
            }
        }
    }

    $CtlScript = Join-Path (Join-Path $RepoRoot 'scripts') 'youros_ctl.py'
    $VenvPython = Join-Path (Join-Path (Join-Path $apiDir '.venv') 'Scripts') 'python.exe'
    $hadAutoStart = $false
    if (Test-Path $VenvPython) {
        & $VenvPython -X utf8 $CtlScript tasks-registered *> $null
        $hadAutoStart = ($LASTEXITCODE -eq 0)
    }

    $installArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $installPs1)
    if (-not $hadAutoStart) {
        $installArgs += '-WithoutAutoStart'
    }
    $psExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    if (-not (Test-Path $psExe)) { $psExe = 'pwsh' }
    & $psExe @installArgs
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    if ($hadAutoStart -and (Test-Path $VenvPython)) {
        & $VenvPython -X utf8 $CtlScript restart-tasks
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }

    Write-Host ""
    Write-Host "=== Update complete! ===" -ForegroundColor Green
    exit 0
} finally {
    Pop-Location
}
