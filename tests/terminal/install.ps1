# Installs MetaTrader 5 from its publisher. Only for a runner of GitHub, which is thrown away afterwards.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
if ($env:GITHUB_ACTIONS -ne 'true') { throw 'This is only for a runner of GitHub.' }

$setup = Join-Path $env:RUNNER_TEMP 'mt5setup.exe'
Invoke-WebRequest -UseBasicParsing -Uri 'https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe' -OutFile $setup
$signature = Get-AuthenticodeSignature -LiteralPath $setup
Write-Host "$($signature.Status): $($signature.SignerCertificate.Subject)"
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'MetaQuotes') { throw 'not signed by MetaQuotes' }

# with /auto it installs without questions and does not start the terminal
$clock = [Diagnostics.Stopwatch]::StartNew()
$installer = Start-Process -FilePath $setup -ArgumentList '/auto' -PassThru
if (-not $installer.WaitForExit(6 * 60 * 1000)) { throw 'the installer has not ended in six minutes' }
$terminal = Join-Path $env:ProgramFiles 'MetaTrader 5\terminal64.exe'
while (-not (Test-Path -LiteralPath $terminal) -and $clock.Elapsed.TotalMinutes -lt 6) { Start-Sleep -Seconds 2 }
Start-Sleep -Seconds 5
Write-Host "installed after $([int] $clock.Elapsed.TotalSeconds) s, version $((Get-Item -LiteralPath $terminal).VersionInfo.FileVersion)"
Get-Process | Where-Object { $_.ProcessName -match 'mt5|terminal64|metaeditor' } | Format-Table Id, ProcessName, MainWindowTitle | Out-String | Write-Host
