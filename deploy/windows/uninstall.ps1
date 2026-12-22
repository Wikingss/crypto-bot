<#
.SYNOPSIS
    Usuwa program (desk) z konta biezacego uzytkownika. Baza, notowania, ustawienia i klucze zostaja.

.DESCRIPTION
        powershell -ExecutionPolicy Bypass -File deploy\windows\uninstall.ps1

    Z dopiskiem -WhatIf pokazuje, co by usunal, i niczego nie zmienia.

.PARAMETER Force
    Usuwa program takze wtedy, gdy sa otwarte pozycje. Nikt ich potem nie zamknie na koniec dnia:
    trzeba to zrobic recznie w MetaTrader 5.
#>
[CmdletBinding(SupportsShouldProcess)]
param([switch] $Force)

# --- the same in every script of this directory, compared by tests/test_deploy.py
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # its progress bar makes a download in 5.1 many times slower
# commands of the scheduler and the firewall do not see the preference above and would only print their errors
$PSDefaultParameterValues = @{ '*:ErrorAction' = 'Stop' }
$step = 'Poczatek'

trap {
    Write-Host "`nBLAD. Krok: $step`n$($_.Exception.Message)" -ForegroundColor Red
    if ($_.FullyQualifiedErrorId -match '0x80070005') {
        Write-Host 'Brak uprawnien: otworz PowerShell jako administrator i uruchom ten skrypt jeszcze raz.' -ForegroundColor Red
    }
    exit 1
}

function Write-Step([string] $Text) {
    $script:step = $Text
    Write-Host "`n$Text" -ForegroundColor Cyan
}

function Invoke-Program {
    [CmdletBinding(SupportsShouldProcess)]
    param([string] $Program, [string[]] $Arguments, [switch] $ShowOutput, [int[]] $Accept = 0)
    $name = Split-Path $Program -Leaf
    if (-not $PSCmdlet.ShouldProcess("$Arguments", $name)) { return }
    $ErrorActionPreference = 'Continue'  # otherwise 5.1 may take the first line on stderr for a failure
    $said = ''
    if ($ShowOutput) { & $Program @Arguments }
    else { $said = (& $Program @Arguments 2>&1 | ForEach-Object { "$_" }) -join "`n" }  # without the frame of an error
    if ($LASTEXITCODE -notin $Accept) { throw "$name zakonczyl sie bledem $LASTEXITCODE.`n$said" }
}
# ---

$root = Split-Path (Split-Path $PSScriptRoot)

& (Join-Path $PSScriptRoot 'install.ps1') -Stop -Force:$Force -WhatIf:$WhatIfPreference
if ($LASTEXITCODE -ne 0) { exit 1 }  # it has said why

Write-Step 'Usuwam zadanie Desk, biblioteki i polecenie desk'
$task = Get-ScheduledTask -TaskName Desk -ErrorAction SilentlyContinue
if ($task -and $PSCmdlet.ShouldProcess('Desk', 'Unregister-ScheduledTask')) {
    Unregister-ScheduledTask -TaskName Desk -Confirm:$false
}
foreach ($path in (Join-Path $root '.venv'), (Join-Path $env:USERPROFILE '.local\bin\desk.exe')) {
    if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Recurse -Force }
}
if ($WhatIfPreference) { exit 0 }

Write-Host "`nUsuniete. W $root zostaly:" -ForegroundColor Green
Write-Host "  $(Join-Path $root 'var')  baza, dziennik i kopie zapasowe"
Write-Host "  $(Join-Path $root 'data')  historia notowan"
Write-Host "  $(Join-Path $root '.env') i $(Join-Path $root 'config')  klucze i ustawienia"
Write-Host 'Zeby skasowac takze to, usun caly ten katalog.'
Write-Host "Poza nim zostaja: program uv z Pythonem (w $env:USERPROFILE) i ustawienia Windows z harden.ps1."
exit 0
