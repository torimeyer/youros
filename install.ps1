<#
.SYNOPSIS
    Installs yourOS on Windows (PowerShell 5.1 and PowerShell 7+).
#>
[CmdletBinding()]
param(
    [switch]$WithClaudeHooks,
    [switch]$WithoutAutoStart,
    [switch]$Help
)

$ErrorActionPreference = 'Stop'

if ($Help) {
    Write-Host @"
Usage: powershell -ExecutionPolicy Bypass -File .\install.ps1 [options]

Installs ostk (if missing), creates api\.venv, installs Python and Node
dependencies, builds the frontend in app\, seeds ~\.youros\settings.json,
creates the youros commands in ~\.local\bin, and sets up auto-start tasks.

Options:
  -WithClaudeHooks     Also install the user-global Claude Code agent hook.
  -WithoutAutoStart    Do not register Windows Scheduled Tasks for auto-start.
  -Help                Show this help message and exit.
"@
    exit 0
}

function Find-RepoRoot {
    if ($PSScriptRoot) {
        $ctl = Join-Path (Join-Path $PSScriptRoot 'scripts') 'youros_ctl.py'
        if (Test-Path $ctl) {
            return $PSScriptRoot
        }
    }
    $here = (Get-Location).Path
    $hereCtl = Join-Path (Join-Path $here 'scripts') 'youros_ctl.py'
    if (Test-Path $hereCtl) {
        return $here
    }
    return $null
}

$RepoRoot = Find-RepoRoot
if (-not $RepoRoot) {
    $gitCmd = Get-Command git -ErrorAction SilentlyContinue
    if (-not $gitCmd) {
        Write-Error "git is required to download yourOS. Install it first: winget install --id Git.Git -e"
        exit 1
    }
    $targetDir = if ($env:YOUROS_DIR) { $env:YOUROS_DIR } else { Join-Path $HOME 'youros' }
    $repoSlug = if ($env:YOUROS_REPO) { $env:YOUROS_REPO } else { 'torimeyer/youros' }
    if (-not (Test-Path $targetDir)) {
        Write-Host "Cloning yourOS into $targetDir..."
        & git clone "https://github.com/$repoSlug.git" $targetDir
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
    $forwardArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $targetDir 'install.ps1'))
    if ($WithClaudeHooks) { $forwardArgs += '-WithClaudeHooks' }
    if ($WithoutAutoStart) { $forwardArgs += '-WithoutAutoStart' }
    $psExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    if (-not (Test-Path $psExe)) { $psExe = 'pwsh' }
    & $psExe @forwardArgs
    exit $LASTEXITCODE
}

function Find-Python311 {
    $candidates = @()
    $pyCmd = Get-Command py -ErrorAction SilentlyContinue
    if ($pyCmd) {
        foreach ($tag in @('-3.14', '-3.13', '-3.12', '-3.11', '-3')) {
            $candidates += @{ Exe = $pyCmd.Source; Args = @($tag) }
        }
    }
    foreach ($name in @('python', 'python3')) {
        $cmds = Get-Command $name -All -ErrorAction SilentlyContinue
        foreach ($cmd in $cmds) {
            if ($cmd.Source -and ($cmd.Source -notmatch 'WindowsApps\\python')) {
                $candidates += @{ Exe = $cmd.Source; Args = @() }
            }
        }
    }
    foreach ($cand in $candidates) {
        try {
            $probe = & $cand.Exe @($cand.Args) -c "import sys, venv; print(int(sys.version_info >= (3, 11)))" 2>$null
            if ($LASTEXITCODE -eq 0 -and ($probe -join '').Trim() -eq '1') {
                return $cand
            }
        } catch {
            continue
        }
    }
    return $null
}

Write-Host ""
Write-Host "=== yourOS Installer ==="
Write-Host ""
Write-Host "Checking requirements..."

$missing = @()
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    $missing += "git (winget install --id Git.Git -e)"
}

$nodeCmd = Get-Command node -ErrorAction SilentlyContinue
if (-not $nodeCmd) {
    $missing += "Node.js 22.12 or newer (or 20.19+; winget install --id OpenJS.NodeJS.LTS -e)"
} else {
    $nodeVer = (& node -v 2>$null) -replace '^v', ''
    $nodeParts = $nodeVer -split '\.'
    $nodeMajor = 0
    $nodeMinor = 0
    [void][int]::TryParse($nodeParts[0], [ref]$nodeMajor)
    if ($nodeParts.Count -ge 2) {
        [void][int]::TryParse($nodeParts[1], [ref]$nodeMinor)
    }
    $nodeOk = ($nodeMajor -gt 22) -or ($nodeMajor -eq 22 -and $nodeMinor -ge 12) -or ($nodeMajor -eq 20 -and $nodeMinor -ge 19)
    if (-not $nodeOk) {
        $missing += "Node.js 22.12 or newer (or 20.19+; found v$nodeVer)"
    }
}

if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
    $missing += "npm (ships with Node.js)"
}

$BasePython = Find-Python311
if (-not $BasePython) {
    $missing += "Python 3.11 or newer with venv (winget install --id Python.Python.3.13 -e)"
}

if ($missing.Count -gt 0) {
    Write-Host ""
    Write-Host "Missing prerequisites:" -ForegroundColor Red
    foreach ($item in $missing) {
        Write-Host "  - $item"
    }
    Write-Host ""
    Write-Host "Install the missing tools, reopen PowerShell, and run install.ps1 again."
    exit 1
}

Write-Host "All requirements met." -ForegroundColor Green
Write-Host ""

$CtlScript = Join-Path (Join-Path $RepoRoot 'scripts') 'youros_ctl.py'

# Refresh PATH with ~/.local/bin for this session so ostk checks work immediately.
$LocalBin = Join-Path (Join-Path $HOME '.local') 'bin'
if (Test-Path $LocalBin) {
    $env:PATH = "$LocalBin;$env:PATH"
}

Write-Host "Checking ostk..."
& $BasePython.Exe @($BasePython.Args) -X utf8 $CtlScript install-ostk --if-missing
if ($LASTEXITCODE -ne 0) {
    Write-Host "Continuing without ostk (chat, tasks, and settings still work)." -ForegroundColor Yellow
}

$ApiDir = Join-Path $RepoRoot 'api'
$VenvDir = Join-Path $ApiDir '.venv'
$VenvPython = Join-Path (Join-Path $VenvDir 'Scripts') 'python.exe'

if (-not (Test-Path $VenvPython)) {
    Write-Host "Creating Python environment in api\.venv..."
    & $BasePython.Exe @($BasePython.Args) -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

Write-Host "Installing backend packages..."
& $VenvPython -m pip install --upgrade pip --quiet
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& $VenvPython -m pip install -r (Join-Path $ApiDir 'requirements.txt') --quiet
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$AppDir = Join-Path $RepoRoot 'app'
Write-Host "Installing frontend packages and building the app..."
Push-Location $AppDir
try {
    $lockFile = Join-Path $AppDir 'package-lock.json'
    if (Test-Path $lockFile) {
        & npm ci --silent
        if ($LASTEXITCODE -ne 0) {
            & npm install --silent
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        }
    } else {
        & npm install --silent
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
    & npm run build
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

& $VenvPython -X utf8 $CtlScript seed-config
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $VenvPython -X utf8 $CtlScript link-needles
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $VenvPython -X utf8 $CtlScript install-commands
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if (-not $WithoutAutoStart) {
    & $VenvPython -X utf8 $CtlScript register-tasks
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

$wantHooks = $WithClaudeHooks.IsPresent -or ($env:YOUROS_INSTALL_CLAUDE_HOOKS -eq '1')
if ($wantHooks) {
    & $VenvPython -X utf8 $CtlScript install-claude-hooks
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

Write-Host ""
Write-Host "yourOS is installed. Open a new PowerShell window and run: youros" -ForegroundColor Green
exit 0
