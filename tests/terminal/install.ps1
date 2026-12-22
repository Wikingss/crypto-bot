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

Start-Process -FilePath $setup -ArgumentList '/auto'
$terminal = Join-Path $env:ProgramFiles 'MetaTrader 5\terminal64.exe'
$clock = [Diagnostics.Stopwatch]::StartNew()
while (-not (Get-Process -Name terminal64 -ErrorAction SilentlyContinue)) {
    if ($clock.Elapsed.TotalMinutes -gt 6) {
        Get-Process | Sort-Object ProcessName | Format-Table Id, ProcessName, MainWindowTitle | Out-String | Write-Host
        if (-not (Test-Path -LiteralPath $terminal)) { throw 'no terminal after six minutes' }
        Start-Process -FilePath $terminal
        break
    }
    Start-Sleep -Seconds 2
}
Write-Host "terminal after $([int] $clock.Elapsed.TotalSeconds) s, version $((Get-Item -LiteralPath $terminal).VersionInfo.FileVersion)"
Start-Sleep -Seconds 30  # it finds servers and may open an account by itself
Get-Process | Where-Object { $_.MainWindowTitle } | Format-Table Id, ProcessName, MainWindowTitle | Out-String | Write-Host
