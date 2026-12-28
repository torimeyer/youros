<#
.SYNOPSIS
    Uninstalls yourOS on Windows (PowerShell 5.1 and PowerShell 7+).
#>
[CmdletBinding()]
param(
    [switch]$Purge,
    [switch]$Yes,
    [switch]$Help
)

$ErrorActionPreference = 'Stop'

if ($Help) {
    Write-Host @"
Usage: powershell -ExecutionPolicy Bypass -File .\uninstall.ps1 [options]

Stops running yourOS processes, removes api\.venv, app\node_modules, app\dist,
.mcp.json, scheduled tasks, and youros*.cmd launchers while preserving ~\.youros
by default.

Options:
  -Purge    Also remove ~\.youros, ostk.exe, ~\.cache\ostk, and localhost cert trust.
  -Yes      Skip confirmation prompts.
  -Help     Show this help message and exit.
"@
    exit 0
}

$RepoRoot = $PSScriptRoot
if (-not $RepoRoot) { $RepoRoot = (Get-Location).Path }

$CtlScript = Join-Path (Join-Path $RepoRoot 'scripts') 'youros_ctl.py'
$VenvDir = Join-Path (Join-Path $RepoRoot 'api') '.venv'

function Find-NonVenvPython {
    param([string]$ExcludedVenv)

    $cfg = Join-Path $ExcludedVenv 'pyvenv.cfg'
    if (Test-Path $cfg) {
        foreach ($line in (Get-Content $cfg -ErrorAction SilentlyContinue)) {
            if ($line -match '^\s*home\s*=\s*(.+)$') {
                $homeDir = $Matches[1].Trim()
                $pyExe = Join-Path $homeDir 'python.exe'
                if (Test-Path $pyExe) {
                    return @{ Exe = $pyExe; Args = @() }
                }
            }
        }
    }

    $pyCmd = Get-Command py -ErrorAction SilentlyContinue
    if ($pyCmd) {
        foreach ($tag in @('-3.14', '-3.13', '-3.12', '-3.11', '-3')) {
            try {
                $ok = & $pyCmd.Source $tag -c "import sys; print(int(sys.version_info >= (3, 11)))" 2>$null
                if ($LASTEXITCODE -eq 0 -and ($ok -join '').Trim() -eq '1') {
                    return @{ Exe = $pyCmd.Source; Args = @($tag) }
                }
            } catch {
                continue
            }
        }
    }

    $normVenv = [System.IO.Path]::GetFullPath($ExcludedVenv).ToLowerInvariant()
    foreach ($name in @('python', 'python3')) {
        $cmds = Get-Command $name -All -ErrorAction SilentlyContinue
        foreach ($cmd in $cmds) {
            if (-not $cmd.Source -or ($cmd.Source -match 'WindowsApps\\python')) {
                continue
            }
            $normExe = [System.IO.Path]::GetFullPath($cmd.Source).ToLowerInvariant()
            if ($normExe.StartsWith($normVenv)) {
                continue
            }
            try {
                $ok = & $cmd.Source -c "import sys; print(int(sys.version_info >= (3, 11)))" 2>$null
                if ($LASTEXITCODE -eq 0 -and ($ok -join '').Trim() -eq '1') {
                    return @{ Exe = $cmd.Source; Args = @() }
                }
            } catch {
                continue
            }
        }
    }
    return $null
}

$BasePython = Find-NonVenvPython -ExcludedVenv $VenvDir
if (-not $BasePython) {
    Write-Error "Could not find a system Python 3.11+ outside api\.venv to run uninstall."
    exit 1
}

$ctlArgs = @('-X', 'utf8', $CtlScript, 'uninstall')
if ($Purge) { $ctlArgs += '--purge' }
if ($Yes) { $ctlArgs += '--yes' }

& $BasePython.Exe @($BasePython.Args) @ctlArgs
exit $LASTEXITCODE
