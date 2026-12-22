<#
.SYNOPSIS
    Przygotowuje Windows do miesiecy pracy bez czlowieka i zamyka zdalny pulpit przed internetem.

.DESCRIPTION
    Wymaga PowerShella uruchomionego jako administrator. Mozna uruchamiac dowolnie wiele razy.

        powershell -ExecutionPolicy Bypass -File deploy\windows\harden.ps1

    Z dopiskiem -WhatIf pokazuje, co by zmienil, i niczego nie zmienia (i nie wymaga administratora).

    Zmienia ustawienia calego komputera: brak usypiania, zegar poprawiany co najmniej co 1024 sekundy,
    aktualizacje Windows tylko za zgoda czlowieka, brak okien o bledach programow, rozlaczona sesja
    nie jest zamykana, hasla nie wygasaja.

    Na koncu zostawia zdalny pulpit tylko dla sieci Tailscale (adresy 100.64.0.0/10). Pomija ten krok,
    dopoki nie widac, ze polaczenie przez Tailscale dziala, zeby nie odciac Cie od serwera.
#>
[CmdletBinding(SupportsShouldProcess)]
param()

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

function Write-Registry([string] $Key, [hashtable] $Numbers) {
    foreach ($name in $Numbers.Keys | Sort-Object) {
        Invoke-Program reg.exe @('add', $Key, '/v', $name, '/t', 'REG_DWORD', '/d', $Numbers[$name], '/f')
    }
}

Write-Step 'Sprawdzam uprawnienia'
$level = whoami.exe /groups /fo csv /nh
if (-not $WhatIfPreference -and -not ($level -match 'S-1-16-(12288|16384)')) {
    throw 'Ten skrypt zmienia ustawienia calego Windows. Otworz PowerShell jako administrator i uruchom go jeszcze raz.'
}

Write-Step 'Zasilanie: komputer nigdy nie zasypia'
foreach ($timeout in 'standby-timeout-ac', 'standby-timeout-dc', 'hibernate-timeout-ac', 'hibernate-timeout-dc') {
    Invoke-Program powercfg.exe @('/change', $timeout, '0')
}

Write-Step 'Zegar: poprawiany co najmniej co 1024 sekundy'
# powers of two; a computer outside a domain would otherwise wait up to 2^15 seconds, which is nine hours
Write-Registry 'HKLM\SYSTEM\CurrentControlSet\Services\W32Time\Config' @{ MinPollInterval = 6; MaxPollInterval = 10 }
# with its own triggers Windows stops this service again right after the start of such a computer
Invoke-Program sc.exe @('triggerinfo', 'w32time', 'start/networkon', 'stop/networkoff')
Set-Service -Name W32Time -StartupType Automatic
Start-Service -Name W32Time
$servers = '0.pool.ntp.org,0x8 1.pool.ntp.org,0x8 time.windows.com,0x8'
Invoke-Program w32tm.exe @('/config', "/manualpeerlist:$servers", '/syncfromflags:manual', '/update')
try { Invoke-Program w32tm.exe @('/resync') }
catch { Write-Host 'Serwery czasu teraz nie odpowiedzialy. Windows bedzie probowal dalej sam.' -ForegroundColor Yellow }

Write-Step 'Windows Update: nic nie instaluje sie i nie restartuje samo'
# 7 = ask before the installation and before the restart, known only to Windows Server; 2 = ask before the download
$isServer = (Get-CimInstance -ClassName Win32_OperatingSystem).ProductType -ne 1
Write-Registry 'HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU' @{
    AUOptions = if ($isServer) { 7 } else { 2 }
    NoAutoRebootWithLoggedOnUsers = 1
    NoAutoUpdate = 0
}

Write-Step 'Bledy programow nie otwieraja okien, ktore czekaja na klikniecie'
Write-Registry 'HKLM\SOFTWARE\Microsoft\Windows\Windows Error Reporting' @{ DontShowUI = 1 }

Write-Step 'Rozlaczona sesja zdalnego pulpitu dziala dalej bez limitu czasu'
Write-Registry 'HKLM\SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services' @{ MaxDisconnectionTime = 0 }

Write-Step 'Hasla nie wygasaja'
# after the usual 42 days a restart would stop at "change your password" instead of logging on by itself
Invoke-Program net.exe @('accounts', '/maxpwage:unlimited')

Write-Step 'Zdalny pulpit: tylko przez Tailscale'
$tailscale = Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe'
$status = $null
if (Test-Path -LiteralPath $tailscale) {
    try { $status = & $tailscale status --json --peers=false | Out-String | ConvertFrom-Json } catch { $status = $null }
}
$port = (Get-ItemProperty -Path 'HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server\WinStations\RDP-Tcp').PortNumber
$guests = @(Get-NetTCPConnection -LocalPort $port -State Established -ErrorAction SilentlyContinue | ForEach-Object { $_.RemoteAddress })

$obstacle = ''
if (-not $status -or $status.BackendState -ne 'Running') {
    $obstacle = 'Tailscale nie jest zainstalowany albo nie jest polaczony (https://tailscale.com/download/windows).'
}
elseif ($guests -and -not ($guests -match '^100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.')) {
    # strangers knock here all day, so what counts is whether anybody at all got in through Tailscale
    $obstacle = "Nikt nie jest teraz polaczony przez Tailscale. Polacz sie ze zdalnym pulpitem pod adresem $($status.Self.TailscaleIPs[0])."
}
if ($obstacle) {
    Write-Host "UWAGA: zdalny pulpit NIE jest zamkniety przed internetem. $obstacle" -ForegroundColor Yellow
    if (-not $WhatIfPreference) { Write-Host 'Pozostale ustawienia sa gotowe. Popraw to i uruchom ten skrypt jeszcze raz.' }
    exit 0
}

Invoke-Program $tailscale @('set', '--unattended')  # or it disconnects when nobody is logged on
if ($PSCmdlet.ShouldProcess("port $port", 'New-NetFirewallRule')) {
    Get-NetFirewallRule -Group 'Desk' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    # without 0.0.0.0, 255.255.255.255, :: and ::1, which Windows does not take and nobody can connect from
    $everybodyElse = '0.0.0.1-100.63.255.255', '100.128.0.0-255.255.255.254', '::2-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff'
    foreach ($protocol in 'TCP', 'UDP') {
        $rule = @{ Group = 'Desk'; Direction = 'Inbound'; Protocol = $protocol; LocalPort = $port }
        New-NetFirewallRule @rule -Name "Desk-RDP-Allow-$protocol" -Action Allow -RemoteAddress '100.64.0.0/10' `
            -DisplayName "Desk: zdalny pulpit przez Tailscale ($protocol)" | Out-Null
        # a blocking rule beats every rule that allows, also those made by Windows or by the provider
        New-NetFirewallRule @rule -Name "Desk-RDP-Block-$protocol" -Action Block -RemoteAddress $everybodyElse `
            -DisplayName "Desk: zdalny pulpit zamkniety dla reszty ($protocol)" | Out-Null
    }
    Set-NetFirewallProfile -All -Enabled True
}
if ($WhatIfPreference) { exit 0 }

$address = $status.Self.TailscaleIPs[0]
Write-Host "`nGOTOWE. Zdalny pulpit dziala teraz tylko przez Tailscale, pod adresem $address." -ForegroundColor Green
if ($status.Self.PSObject.Properties['KeyExpiry']) {
    Write-Host ("UWAGA: klucz tego komputera w Tailscale wygasa $(([datetime] $status.Self.KeyExpiry).ToString('yyyy-MM-dd')) i wtedy " +
        "stracisz do niego dostep. Wylacz to: https://login.tailscale.com/admin/machines, ten komputer, Disable key expiry.") -ForegroundColor Yellow
}
Write-Host 'Gdyby trzeba bylo cofnac ostatni krok (w konsoli dostawcy serwera): Remove-NetFirewallRule -Group Desk'
Write-Host 'Aktualizacje Windows instaluj odtad sam, najlepiej w sobote, i po nich uruchom komputer ponownie.'
exit 0
