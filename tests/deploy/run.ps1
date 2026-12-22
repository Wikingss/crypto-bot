# Runs the tests of deploy/windows against a make-believe Windows (see harness.ps1):
#     powershell -NoProfile -ExecutionPolicy Bypass -File tests/deploy/run.ps1
. (Join-Path $PSScriptRoot 'harness.ps1')
try {
    foreach ($file in Get-ChildItem -LiteralPath $PSScriptRoot -Filter '*.tests.ps1' | Sort-Object Name) { . $file.FullName }
}
finally {
    Set-Location -LiteralPath $PSScriptRoot
    Remove-Item -LiteralPath $Scratch -Recurse -Force -ErrorAction SilentlyContinue
}
foreach ($failure in $Results.Failed) { "FAILED $failure" }
"$($Results.Passed) passed, $($Results.Failed.Count) failed in PowerShell $($PSVersionTable.PSVersion)"
if ($Results.Failed.Count -or -not $Results.Passed) { exit 1 }
exit 0
