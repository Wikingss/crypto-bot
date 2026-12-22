# Reads every script without running it: first with the parser of this PowerShell, then with PSScriptAnalyzer.
#     powershell -NoProfile -ExecutionPolicy Bypass -File tests/deploy/analyze.ps1
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Import-Module -Name PSScriptAnalyzer -RequiredVersion 1.25.0  # it has the profiles that analyzer.psd1 names

$scripts = Join-Path (Split-Path (Split-Path $PSScriptRoot)) 'deploy\windows'
$findings = @(
    foreach ($file in Get-ChildItem -LiteralPath $scripts, $PSScriptRoot -Filter '*.ps1') {
        $problems = $null
        [Management.Automation.Language.Parser]::ParseFile($file.FullName, [ref] $null, [ref] $problems) | Out-Null
        foreach ($problem in $problems) { "$($file.Name):$($problem.Extent.StartLineNumber) $($problem.Message)" }
    }
    foreach ($found in Invoke-ScriptAnalyzer -Path $scripts -Settings (Join-Path $PSScriptRoot 'analyzer.psd1')) {
        "$($found.ScriptName):$($found.Line) $($found.RuleName) $($found.Message)"
    }
)
$findings
"$($findings.Count) findings in PowerShell $($PSVersionTable.PSVersion)"
exit [int] [bool] $findings
