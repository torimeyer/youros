<#
.SYNOPSIS
    Validates Windows PowerShell scripts in both PowerShell 5.1 and PowerShell 7+.
#>
$ErrorActionPreference = 'Stop'

$ScriptDir = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
$RepoRoot = Split-Path -Parent $ScriptDir

$script:PassCount = 0
$script:FailCount = 0

function Assert-Check {
    param(
        [string]$Name,
        [bool]$Condition,
        [string]$Detail = ''
    )
    if ($Condition) {
        Write-Host "  PASS  $Name" -ForegroundColor Green
        $script:PassCount += 1
    } else {
        Write-Host "  FAIL  $Name" -ForegroundColor Red
        if ($Detail) {
            Write-Host "        $Detail" -ForegroundColor Yellow
        }
        $script:FailCount += 1
    }
}

Write-Host ""
Write-Host "=== Windows PowerShell installer and lifecycle checks ==="
Write-Host ""

$requiredFiles = @(
    'install.ps1',
    'start.ps1',
    'stop.ps1',
    'update.ps1',
    'uninstall.ps1',
    'tests\test_install_windows.ps1',
    'scripts\youros_ctl.py',
    'scripts\ci_chat_smoke.py',
    'scripts\build-frontend-atomic.mjs',
    'scripts\run-vitest.mjs',
    '.claude\hooks\register_agent.py',
    'settings.default.json'
)

foreach ($rel in $requiredFiles) {
    $full = Join-Path $RepoRoot $rel
    Assert-Check "Required file exists: $rel" (Test-Path $full)
}

$psScripts = @(
    'install.ps1',
    'start.ps1',
    'stop.ps1',
    'update.ps1',
    'uninstall.ps1',
    'tests\test_install_windows.ps1'
)

foreach ($rel in $psScripts) {
    $full = Join-Path $RepoRoot $rel
    if (-not (Test-Path $full)) {
        Assert-Check "PowerShell syntax valid: $rel" $false "Missing file"
        continue
    }

    $tokens = $null
    $parseErrors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($full, [ref]$tokens, [ref]$parseErrors)
    $errMsg = if ($parseErrors -and $parseErrors.Count -gt 0) {
        ($parseErrors | ForEach-Object { $_.Message }) -join '; '
    } else {
        ''
    }
    Assert-Check "PowerShell syntax valid: $rel" (($null -ne $ast) -and ($parseErrors.Count -eq 0)) $errMsg

    # Ensure PowerShell 5.1 compatibility: forbid PS 7+ pipeline chains and multi-arg Join-Path.
    $raw = Get-Content -Path $full -Raw -Encoding UTF8
    $hasChain = $false
    foreach ($tok in $tokens) {
        if ($tok.Kind -eq 'AndAnd' -or $tok.Kind -eq 'OrOr' -or $tok.Kind -eq 'QuestionQuestion' -or $tok.Kind -eq 'QuestionQuestionEquals') {
            $hasChain = $true
            break
        }
    }
    Assert-Check "PS 5.1 compatible operators: $rel" (-not $hasChain) "Found PS 7+ operator"

    $badJoinPath = $false
    $cmdAsts = $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.CommandAst] }, $true)
    foreach ($cmdAst in $cmdAsts) {
        if ($cmdAst.GetCommandName() -eq 'Join-Path') {
            $posCount = 0
            $skipNext = $false
            for ($i = 1; $i -lt $cmdAst.CommandElements.Count; $i++) {
                $elem = $cmdAst.CommandElements[$i]
                if ($skipNext) { $skipNext = $false; continue }
                if ($elem -is [System.Management.Automation.Language.CommandParameterAst]) {
                    if ($null -eq $elem.Argument -and $elem.ParameterName -in @('Path', 'ChildPath', 'AdditionalChildPath')) {
                        $skipNext = $true
                    }
                    if ($elem.ParameterName -eq 'AdditionalChildPath') {
                        $badJoinPath = $true
                    }
                    continue
                }
                $posCount += 1
            }
            if ($posCount -gt 2) {
                $badJoinPath = $true
            }
        }
    }
    Assert-Check "PS 5.1 compatible Join-Path calls: $rel" (-not $badJoinPath) "Found Join-Path with >2 positional args or -AdditionalChildPath"

    if ($rel -ne 'tests\test_install_windows.ps1') {
        # Write-Host text is on its own stream, so capture every stream.
        $helpOut = & $full -Help *>&1
        Assert-Check "Supports -Help: $rel" ($LASTEXITCODE -eq 0 -and (($helpOut -join "`n") -match 'Usage:'))
        Assert-Check "No em-dash in script: $rel" ($raw -notmatch [char]0x2014)
    }
}

# Verify workflow references exist in repo.
$workflowPath = Join-Path (Join-Path (Join-Path $RepoRoot '.github') 'workflows') 'windows.yml'
$workflowText = Get-Content -Path $workflowPath -Raw -Encoding UTF8
foreach ($ref in @('install.ps1', 'stop.ps1', 'uninstall.ps1', 'tests/test_install_windows.ps1', 'scripts\ci_chat_smoke.py')) {
    Assert-Check "Workflow references $ref" ($workflowText.Contains($ref))
}

# Verify uninstall.ps1 avoids running from api\.venv.
$uninstallText = Get-Content -Path (Join-Path $RepoRoot 'uninstall.ps1') -Raw -Encoding UTF8
Assert-Check "uninstall.ps1 resolves non-venv Python" ($uninstallText -match 'Find-NonVenvPython')

# Verify scripts/youros_ctl.py uses os-tack/ostk.ai.
$ctlText = Get-Content -Path (Join-Path (Join-Path $RepoRoot 'scripts') 'youros_ctl.py') -Raw -Encoding UTF8
Assert-Check "youros_ctl.py uses os-tack/ostk.ai" ($ctlText.Contains('os-tack/ostk.ai'))

Write-Host ""
Write-Host "Results: $($script:PassCount) passed, $($script:FailCount) failed."
if ($script:FailCount -gt 0) {
    exit 1
}
exit 0
