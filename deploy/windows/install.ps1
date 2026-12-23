<#
.SYNOPSIS
    Instaluje system (desk) dla biezacego uzytkownika Windows i wlacza go.

.DESCRIPTION
    Mozna uruchamiac dowolnie wiele razy: pierwszy raz, po zmianie .env albo config\desk.toml
    i zawsze wtedy, gdy cos trzeba naprawic. Nie pyta o zadne haslo i zadnego nie zapisuje.

    W zwyklym oknie PowerShell, w katalogu projektu:

        powershell -ExecutionPolicy Bypass -File deploy\windows\install.ps1

    Z dopiskiem -WhatIf pokazuje, co by zrobil, i niczego nie zmienia.

.PARAMETER Stop
    Tylko zatrzymuje system. Zostaje wylaczony, takze po restarcie komputera, do nastepnego
    uruchomienia tego skryptu.

.PARAMETER NoStart
    Instaluje wszystko, ale zostawia system wylaczony.

.PARAMETER Force
    Zatrzymuje system takze wtedy, gdy ma otwarte pozycje.
#>
[CmdletBinding(SupportsShouldProcess)]
param([switch] $Stop, [switch] $NoStart, [switch] $Force)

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

$UvVersion = '0.13.17'
$UvSha256 = '36f0b1614657755db8782842a627bc56f293a6275cfc5d14fa2d62b215646a55'
$OldestGoodUv = '0.12.4'  # older ones open a console window for pythonw.exe

$root = Split-Path (Split-Path $PSScriptRoot)
$config = Join-Path $root 'config\desk.toml'
$python = Join-Path $root '.venv\Scripts\python.exe'
$bin = Join-Path $env:USERPROFILE '.local\bin'  # where the installer of uv puts it, too
$uv = Join-Path $bin 'uv.exe'
$user = '{0}\{1}' -f [Environment]::UserDomainName, [Environment]::UserName

function Get-DeskProcess {
    # every process of the desk was started through a launcher in this directory and dies with it
    $launchers = Join-Path $root '.venv\Scripts\'
    Get-CimInstance -ClassName Win32_Process | Where-Object {
        $_.ExecutablePath -and $_.ExecutablePath.StartsWith($launchers, [StringComparison]::OrdinalIgnoreCase)
    }
}

function Get-OpenPositionCount {
    $ErrorActionPreference = 'Continue'
    @'
import sqlite3, sys
from pathlib import Path
from desk.config import ConfigError, load

try:
    database = load(Path(sys.argv[1])).state_dir / "desk.db"
except ConfigError as exc:
    sys.exit(f"BLAD: {exc}")
if not database.exists():
    print(0)
    sys.exit()
connection = sqlite3.connect(database.as_uri() + "?mode=rw", uri=True, timeout=15)
unfinished = "SELECT count(*) FROM intents WHERE state NOT IN ('CLOSED', 'REJECTED', 'ABANDONED')"
print(connection.execute(unfinished).fetchone()[0])
'@ | & $python - $config
}

function Assert-NothingOpen {
    if (-not (Test-Path -LiteralPath $python)) { return }  # not installed yet
    $open = Get-OpenPositionCount
    if ($LASTEXITCODE -ne 0) {
        throw 'Nie umiem sprawdzic, czy system ma otwarte pozycje. Popraw blad wypisany wyzej albo dodaj -Force.'
    }
    if ([int] $open) {
        throw ("System ma otwarte pozycje lub zlecenia w toku ($open) i musi ich pilnowac. " +
            'Poczekaj do konca sesji albo dodaj -Force: stop loss i take profit sa u brokera i dzialaja takze bez systemu.')
    }
}

function Test-Desk {
    <# Can this version work with these settings at all? If not, the reason is on the screen. #>
    $ErrorActionPreference = 'Continue'
    @'
import sys
from importlib import import_module
from desk.cli import PROCESSES, main

for module in ("desk.doctor", "desk.supervisor", *(module for _, module in PROCESSES.values())):
    import_module(module)
sys.exit(main(["--config", sys.argv[1], "status"]))
'@ | & $python - $config | Out-Null
    $LASTEXITCODE -eq 0
}

function Get-SilentPart([long] $Since) {
    <# Waits for a sign of life from every process of the desk. Returns the names of those that gave none. #>
    $ErrorActionPreference = 'Continue'
    @'
import sys, time
from datetime import UTC, datetime
from pathlib import Path
from desk.board import beats
from desk.config import load
from desk.reports import LABELS
from desk.store.db import Database

since, patience = datetime.fromtimestamp(int(sys.argv[2]), UTC), time.monotonic() + int(sys.argv[3])
with Database(load(Path(sys.argv[1])).state_dir / "desk.db") as db:
    while True:
        last = beats(db)
        silent = [label for name, label in LABELS.items() if name not in last or last[name].time < since]
        if not silent or time.monotonic() > patience:
            break
        time.sleep(2)
print(", ".join(silent))
'@ | & $python - $config $Since 180
}

Write-Step 'Sprawdzam komputer'
if ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64') {
    throw 'Potrzebny jest 64-bitowy Windows na procesorze Intel lub AMD i zwykly (nie 32-bitowy) PowerShell.'
}
$elsewhere = Get-CimInstance -ClassName Win32_LogicalDisk -Filter 'DriveType=4' | Where-Object {
    $root.StartsWith($_.DeviceID, [StringComparison]::OrdinalIgnoreCase)  # a letter that belongs to another computer
}
if ($elsewhere -or $root -match '^\\\\|OneDrive') {
    throw "Projekt lezy w $root. Baza danych nie moze lezec w OneDrive ani na dysku sieciowym. Przenies projekt, np. do C:\desk."
}
Write-Host "Projekt: $root`nUzytkownik: $user"
# the built-in Administrator (-500) has these rights in every window, other users only in one opened for that
$elevated = (whoami.exe /groups /fo csv /nh) -match 'S-1-16-12288' -and (whoami.exe /user /fo csv /nh) -notmatch '-500"$'

if (-not $Force) { Assert-NothingOpen }

$task = Get-ScheduledTask -TaskName Desk -ErrorAction SilentlyContinue
$owed = $false  # a desk that was on has been stopped and is not back yet

try {
    Write-Step 'Zatrzymuje system, jesli dziala'
    if ($task -and $PSCmdlet.ShouldProcess('Desk', 'Disable-ScheduledTask, Stop-ScheduledTask')) {
        $owed = $task.State -ne 'Disabled'
        Disable-ScheduledTask -TaskName Desk | Out-Null  # or the scheduler starts it again within minutes
        Stop-ScheduledTask -TaskName Desk
    }
    $running = @(Get-DeskProcess)
    if ($running -and $PSCmdlet.ShouldProcess("$($running.ProcessId)", 'Stop-Process')) {
        for ($attempt = 1; $running; $attempt += 1) {
            if ($attempt -gt 15) { throw 'System nie daje sie zatrzymac. Uruchom komputer ponownie i sprobuj jeszcze raz.' }
            Stop-Process -Id $running.ProcessId -Force -ErrorAction SilentlyContinue
            Start-Sleep -Seconds 2  # Windows frees the files of a killed program with a delay
            $running = @(Get-DeskProcess)
        }
    }
    if (-not $Force) { Assert-NothingOpen }  # once more: it may have sent an order since the first question
    $stopped = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()

    if ($Stop) {
        $owed = $false
        if (-not $WhatIfPreference) {
            Write-Host "`nSystem jest wylaczony. Wlaczysz go, uruchamiajac install.ps1 bez -Stop." -ForegroundColor Green
        }
        exit 0
    }

    Write-Step 'Program uv, ktory instaluje Pythona i biblioteki'
    $found = ''
    if (Test-Path -LiteralPath $uv) { $found = try { & $uv --version } catch { '' } }
    if ($found -match '^uv (\d+\.\d+\.\d+)' -and [version] $Matches[1] -ge [version] $OldestGoodUv) {
        Write-Host "Jest: $found"
    }
    elseif ($PSCmdlet.ShouldProcess($bin, "Pobranie uv $UvVersion")) {
        $archive = Join-Path ([IO.Path]::GetTempPath()) "uv-$UvVersion.zip"
        $source = "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip"
        Invoke-WebRequest -UseBasicParsing -Uri $source -OutFile $archive
        if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $UvSha256) {
            Remove-Item -LiteralPath $archive
            throw 'Pobrany plik ma inna sume kontrolna niz opublikowana. Nie uzylem go. Sprobuj jeszcze raz pozniej.'
        }
        Expand-Archive -LiteralPath $archive -DestinationPath $bin -Force
        Remove-Item -LiteralPath $archive
    }

    Write-Step 'Python 3.13 i biblioteki (za pierwszym razem kilka minut)'
    $sync = 'sync', '--directory', $root, '--frozen', '--no-dev', '--managed-python'
    try { Invoke-Program $uv $sync -ShowOutput }
    catch {
        # uv asks the internet even for the way back to a version whose every file is still here
        Write-Host 'Nie udalo sie. Probuje bez internetu, z tego, co juz jest na tym komputerze.' -ForegroundColor Yellow
        Invoke-Program $uv ($sync + '--offline') -ShowOutput
    }

    # here and not by the doctor, who ends with 1 also when only MetaTrader is missing
    Write-Step 'Sprawdzam, czy ta wersja dziala z tymi ustawieniami'
    if (-not $WhatIfPreference -and -not (Test-Desk)) {
        throw 'System w tej wersji i z tymi ustawieniami nie daje sie uruchomic. Przyczyna jest wypisana wyzej.'
    }

    Write-Step 'Plik .env na klucze, do odczytu tylko dla tego uzytkownika'
    $secrets = Join-Path $root '.env'
    if (-not (Test-Path -LiteralPath $secrets)) { Copy-Item -LiteralPath "$secrets.example" -Destination $secrets }
    Invoke-Program icacls.exe @($secrets, '/reset', '/q')  # or those keep their rights who once got them by name
    Invoke-Program icacls.exe @($secrets, '/inheritance:r', '/grant:r', "${user}:F", '/q')

    Write-Step 'Polecenie desk'
    if ($PSCmdlet.ShouldProcess($bin, 'Copy-Item desk.exe')) {
        # this launcher knows the full path of its Python. A .cmd file is read in the code page of the computer, and
        # that of an English Windows lacks Polish letters
        Copy-Item -LiteralPath (Join-Path $root '.venv\Scripts\desk.exe') -Destination (Join-Path $bin 'desk.exe') -Force
    }
    Invoke-Program $uv @('tool', 'update-shell')

    Write-Step 'Zadanie Desk w Harmonogramie zadan'
    $settings = @{
        ExecutionTimeLimit = [TimeSpan]::Zero  # by default Windows ends a task after 72 hours
        MultipleInstances = 'IgnoreNew'
        RestartCount = 255; RestartInterval = New-TimeSpan -Minutes 1
        StartWhenAvailable = $true
        AllowStartIfOnBatteries = $true; DontStopIfGoingOnBatteries = $true; DontStopOnIdleEnd = $true
        Priority = 4  # normal; the default of 7 is below normal
        Disable = $NoStart
    }
    $definition = @{
        TaskName = 'Desk'
        Description = 'Uruchamia system desk po zalogowaniu i pilnuje, zeby dzialal.'
        # pythonw.exe has no window that somebody could close; MetaTrader needs the desktop of a logged-on user
        Action = New-ScheduledTaskAction -Execute (Join-Path $root '.venv\Scripts\pythonw.exe') `
            -Argument "-m desk --config `"$config`" up" -WorkingDirectory $root
        Principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
        Trigger = @(
            New-ScheduledTaskTrigger -AtLogOn -User $user
            # the restart above does not cover every way to die, and the next logon may be months away
            New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) -RepetitionInterval (New-TimeSpan -Minutes 5)
        )
        Settings = New-ScheduledTaskSettingsSet @settings
    }
    if ($PSCmdlet.ShouldProcess('Desk', 'Register-ScheduledTask')) {
        Register-ScheduledTask @definition -Force | Out-Null
    }

    # before the start, because the doctor and the desk would open MetaTrader at the same moment
    Write-Step 'Sprawdzenie calosci (desk doctor, kilka minut)'
    Invoke-Program $python @('-m', 'desk', '--config', $config, 'doctor') -ShowOutput -Accept 0, 1
    $healthy = $WhatIfPreference -or $LASTEXITCODE -eq 0

    if (-not $NoStart -and $PSCmdlet.ShouldProcess('Desk', 'Start-ScheduledTask')) {
        Write-Step 'Wlaczam system i czekam, az odezwie sie kazda jego czesc (do 3 minut)'
        # after a long check its second trigger may have been faster
        if ((Get-ScheduledTask -TaskName Desk).State -ne 'Running') { Start-ScheduledTask -TaskName Desk }
        $owed = $false
        Start-Sleep -Seconds 10
        if ((Get-ScheduledTask -TaskName Desk).State -ne 'Running') {
            throw ("System nie dziala (kod $((Get-ScheduledTaskInfo -TaskName Desk).LastTaskResult)). " +
                'Otworz nowe okno PowerShell i wpisz: desk up. Wypisze przyczyne. ' +
                'Bez pulpitu Windows (np. przez SSH) system rusza dopiero po zalogowaniu na pulpit.')
        }
        $silent = Get-SilentPart $stopped
        if ($LASTEXITCODE -ne 0) { throw 'System jest wlaczony, ale nie umiem sprawdzic, czy pracuje. Przyczyna jest wypisana wyzej.' }
        if ($silent) {
            throw "System jest wlaczony, ale nie pracuje caly. Nie odezwaly sie: $silent. Przyczyna jest w plikach w var\logs."
        }
    }
    $owed = $false
}
finally {
    # not "catch", which does not run after Ctrl+C. Deeds before words, because the first word may end such a block
    if ($owed) {
        try {
            Enable-ScheduledTask -TaskName Desk | Out-Null
            Start-ScheduledTask -TaskName Desk
            Write-Host "`nNie udalo sie. System jest znowu wlaczony, tak jak przedtem." -ForegroundColor Yellow
        }
        catch {
            if (Get-ScheduledTask -TaskName Desk -ErrorAction SilentlyContinue | Where-Object { $_.State -eq 'Running' }) {
                Write-Host "`nSystem dziala dalej, tak jak przedtem." -ForegroundColor Yellow  # it could not even be switched off
            }
            else { Write-Host "`nSystem jest wylaczony i nie daje sie wlaczyc z powrotem: $($_.Exception.Message)" -ForegroundColor Red }
        }
    }
}
if ($WhatIfPreference) { exit 0 }

$port = if ((Get-Content -Raw -LiteralPath $config) -match '(?m)^\s*port\s*=\s*(\d+)') { $Matches[1] } else { 8000 }
if ($NoStart) { Write-Host "`nZainstalowane, system zostaje wylaczony. Wlaczysz go, uruchamiajac install.ps1." -ForegroundColor Green }
else { Write-Host "`nGOTOWE. System dziala i sam wystartuje po kazdym zalogowaniu. Panel: http://127.0.0.1:$port" -ForegroundColor Green }
if (-not $healthy) {
    Write-Host ("Lista powyzej pokazuje, czego jeszcze brakuje. Przed pierwszym logowaniem w MetaTrader 5 to normalne: " +
        "system czeka i niczego nie wysyla.`nPo poprawkach otworz nowe okno PowerShell i wpisz: desk doctor") -ForegroundColor Yellow
}
if ($elevated) {
    Write-Host ('UWAGA: to okno ma prawa administratora, a system pracuje bez nich. Jesli sprawdzenie otworzylo MetaTrader 5, zamknij go: ' +
        'system nie polaczy sie z programem otwartym stad, otworzy go sobie sam.') -ForegroundColor Yellow
}
Write-Host 'Po kazdej zmianie w .env albo config\desk.toml uruchom ten skrypt jeszcze raz.'
exit 0
