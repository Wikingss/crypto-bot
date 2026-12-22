<#
.SYNOPSIS
    Pobiera nowa wersje systemu i wlacza ja. Gdy cos sie nie uda, wraca do poprzedniej.

.DESCRIPTION
    Kolejno: nowa wersja z serwera git, kopia bazy danych, zatrzymanie, podmiana plikow, install.ps1.
    Zmiany zrobione tutaj w plikach projektu, np. w config\desk.toml, zostaja. Nie pyta o haslo.

        powershell -ExecutionPolicy Bypass -File deploy\windows\update.ps1

    Z dopiskiem -WhatIf pokazuje, co by zrobil, i niczego nie zmienia.

.PARAMETER Force
    Aktualizuje takze wtedy, gdy system ma otwarte pozycje.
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
$install = Join-Path $PSScriptRoot 'install.ps1'
$env:GIT_TERMINAL_PROMPT = '0'  # without a stored login git shall fail and not ask

function Get-GitAnswer([string[]] $Arguments) {
    $ErrorActionPreference = 'Continue'
    & git -C $root @Arguments
    if ($LASTEXITCODE -ne 0) { throw "git $Arguments zakonczyl sie bledem $LASTEXITCODE." }
}

Write-Step 'Sprawdzam, czy jest nowa wersja'
$task = Get-ScheduledTask -TaskName Desk -ErrorAction SilentlyContinue
if (-not $task) { throw 'System nie jest zainstalowany. Uruchom najpierw install.ps1.' }
if (-not (Test-Path -LiteralPath (Join-Path $root '.git'))) {
    throw ("Ten projekt nie pochodzi z git (np. byl pobrany jako ZIP), wiec aktualizuje sie go recznie: " +
        "uruchom install.ps1 -Stop, rozpakuj nowa wersje na stare pliki, zachowujac swoj config\desk.toml, i uruchom install.ps1.")
}
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw 'Brak programu git: https://git-scm.com/download/win' }

Invoke-Program git @('-C', $root, 'fetch', '--prune')
$before = Get-GitAnswer 'rev-parse', 'HEAD'
$after = Get-GitAnswer 'rev-parse', '@{upstream}'
$wasOff = $task.State -eq 'Disabled'  # by the owner, or by an update that was interrupted
$reminder = if ($wasOff) { "UWAGA: system jest wylaczony. Wlaczysz go, uruchamiajac install.ps1." }
if ($before -eq $after) {
    Write-Host 'Masz juz najnowsza wersje.' -ForegroundColor Green
    if ($wasOff) { Write-Host $reminder -ForegroundColor Yellow }
    exit 0
}
& git -C $root merge-base --is-ancestor $before $after
if ($LASTEXITCODE -ne 0) {
    throw 'Wersja na tym komputerze i wersja na serwerze poszly w rozne strony. Potrzebna jest pomoc, niczego nie zmienilem.'
}
Get-GitAnswer 'log', '--format=%cs %s', "$before..$after"

Write-Step 'Kopia bazy danych'
$config = Join-Path $root 'config\desk.toml'
Invoke-Program (Join-Path $root '.venv\Scripts\python.exe') @('-m', 'desk', '--config', $config, 'backup') -ShowOutput

Write-Step 'Zapamietuje zmiany zrobione na tym komputerze'
$edits = if (-not $WhatIfPreference) { Get-GitAnswer 'stash', 'create' }

& $install -Stop -Force:$Force -WhatIf:$WhatIfPreference
if ($LASTEXITCODE -ne 0) { exit 1 }  # it has said why, and the files are still the old ones

$settled = $false
try {
    Write-Step 'Podmieniam pliki'
    Invoke-Program git @('-C', $root, 'merge', '--ff-only', '--autostash', '@{upstream}')
    $clash = Get-GitAnswer 'diff', '--name-only', '--diff-filter=U'  # git reports success all the same
    if ($clash) { throw "nowa wersja zmienia te same linie, ktore zmieniono tutaj, w pliku: $clash" }
    & $install -NoStart:$wasOff -Force:$Force -WhatIf:$WhatIfPreference
    if ($LASTEXITCODE -ne 0) { throw 'instalacja zakonczyla sie bledem, opis jest wyzej' }
    $settled = $true
}
catch { Write-Host "`nNowa wersja nie dziala: $($_.Exception.Message)" -ForegroundColor Red }
finally {
    if (-not $settled) {  # not in "catch", which does not run after Ctrl+C
        Write-Step 'Wracam do poprzedniej wersji. Dopoki to sie nie uda, system moze nie dzialac'
        Invoke-Program git @('-C', $root, 'reset', '--hard', $before)
        if ($edits) { Invoke-Program git @('-C', $root, 'stash', 'apply', $edits) }
        & $install -NoStart:$wasOff -Force -WhatIf:$WhatIfPreference
        if ($LASTEXITCODE -ne 0) { throw 'Poprzednia wersja tez nie dziala. Opis jest wyzej, potrzebna jest pomoc.' }
        Write-Host "`nBLAD. Aktualizacja sie nie udala. Zostala poprzednia wersja, razem z Twoimi ustawieniami." -ForegroundColor Red
    }
}
if (-not $settled) { exit 1 }
if ($WhatIfPreference) { exit 0 }

Write-Host "`nGOTOWE. Nowa wersja jest zainstalowana." -ForegroundColor Green
if ($wasOff) { Write-Host $reminder -ForegroundColor Yellow }
exit 0
