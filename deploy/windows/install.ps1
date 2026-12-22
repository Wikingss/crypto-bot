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
    if ($ShowOutput) { & $Program @Arguments } else { $said = & $Program @Arguments 2>&1 | Out-String }
    if ($LASTEXITCODE -notin $Accept) { throw "$name zakonczyl sie bledem $LASTEXITCODE. $said" }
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

Write-Step 'Sprawdzam komputer'
if ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64') {
    throw 'Potrzebny jest 64-bitowy Windows na procesorze Intel lub AMD i zwykly (nie 32-bitowy) PowerShell.'
}
if ($root -match '^\\\\|OneDrive') {
    throw "Projekt lezy w $root. Baza danych nie moze lezec w OneDrive ani na dysku sieciowym. Przenies projekt, np. do C:\desk."
}
Write-Host "Projekt: $root`nUzytkownik: $user"

if (-not $Force -and (Test-Path -LiteralPath $python)) {
    $open = Get-OpenPositionCount
    if ($LASTEXITCODE -ne 0) {
        throw 'Nie umiem sprawdzic, czy system ma otwarte pozycje. Popraw blad wypisany wyzej albo dodaj -Force.'
    }
    if ([int] $open) {
        throw ("System ma otwarte pozycje lub zlecenia w toku ($open) i musi ich pilnowac. " +
            'Poczekaj do konca sesji albo dodaj -Force: stop loss i take profit sa u brokera i dzialaja takze bez systemu.')
    }
}

$task = Get-ScheduledTask -TaskName Desk -ErrorAction SilentlyContinue
$wasOn = $task -and $task.State -ne 'Disabled'

try {
    Write-Step 'Zatrzymuje system, jesli dziala'
    if ($task -and $PSCmdlet.ShouldProcess('Desk', 'Disable-ScheduledTask, Stop-ScheduledTask')) {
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

    if ($Stop) {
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
    Invoke-Program $uv @('sync', '--directory', $root, '--frozen', '--no-dev', '--managed-python') -ShowOutput

    Write-Step 'Plik .env na klucze, do odczytu tylko dla tego uzytkownika'
    $secrets = Join-Path $root '.env'
    if (-not (Test-Path -LiteralPath $secrets)) { Copy-Item -LiteralPath "$secrets.example" -Destination $secrets }
    Invoke-Program icacls.exe @($secrets, '/inheritance:r', '/grant:r', "${user}:F", '/q')

    Write-Step 'Polecenie desk'
    $command = "`"$python`" -m desk --config `"$config`""
    Set-Content -LiteralPath (Join-Path $bin 'desk.cmd') -Encoding Oem -Value '@echo off', "$command %*"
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
    Write-Step 'Sprawdzenie calosci (desk doctor, do 2 minut)'
    Invoke-Program $python @('-m', 'desk', '--config', $config, 'doctor') -ShowOutput -Accept 0, 1
    $healthy = $WhatIfPreference -or $LASTEXITCODE -eq 0
}
catch {
    if ($wasOn) {
        Write-Host "`nCos poszlo nie tak. Wlaczam z powrotem to, co dzialalo." -ForegroundColor Yellow
        Enable-ScheduledTask -TaskName Desk -ErrorAction Continue | Out-Null
        Start-ScheduledTask -TaskName Desk -ErrorAction Continue
    }
    throw
}

if (-not $NoStart -and $PSCmdlet.ShouldProcess('Desk', 'Start-ScheduledTask')) {
    Write-Step 'Wlaczam system i czekam, czy dziala dalej'
    Start-ScheduledTask -TaskName Desk
    Start-Sleep -Seconds 10
    if ((Get-ScheduledTask -TaskName Desk).State -ne 'Running') {
        throw ("System nie dziala (kod $((Get-ScheduledTaskInfo -TaskName Desk).LastTaskResult)). " +
            'Otworz nowe okno PowerShell i wpisz: desk up. Wypisze przyczyne. ' +
            'Bez pulpitu Windows (np. przez SSH) system rusza dopiero po zalogowaniu na pulpit.')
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
Write-Host 'Po kazdej zmianie w .env albo config\desk.toml uruchom ten skrypt jeszcze raz.'
exit 0
