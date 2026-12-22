# Installs, starts, updates, hardens and removes the desk for real, always in the way its owner does it.
# This changes the settings of the whole computer, so it is only for a runner of GitHub, which is thrown
# away afterwards. Everything that can go wrong on the way is tested with stand-ins, see run.ps1.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
. (Join-Path $PSScriptRoot 'assertions.ps1')
if ($env:GITHUB_ACTIONS -ne 'true') { throw 'This changes the whole computer and is only for a runner of GitHub.' }

$repository = Split-Path (Split-Path $PSScriptRoot)
$server = Join-Path $env:RUNNER_TEMP 'server.git'
$lead = Join-Path $env:RUNNER_TEMP 'lead'
$root = Join-Path $env:RUNNER_TEMP 'moj desk'  # with a space, like the names of many users
$config = Join-Path $root 'config\desk.toml'
$python = Join-Path $root '.venv\Scripts\python.exe'
$shim = Join-Path $env:USERPROFILE '.local\bin\desk.exe'
$user = '{0}\{1}' -f [Environment]::UserDomainName, [Environment]::UserName

function Invoke-Program([string] $Program, [string[]] $Arguments) {
    <# Shows and returns what a program says. Its exit code stays in $LASTEXITCODE. Whoever asks gets no answer. #>
    $ErrorActionPreference = 'Continue'  # otherwise 5.1 takes the first line on stderr for a failure
    @(@() | & $Program @Arguments 2>&1 | ForEach-Object { Write-Host "$_"; "$_" }) -join "`n"
}

function Invoke-Script([string] $Name, [string[]] $Options = @(), [int[]] $Expected = 0) {
    <# Every script gets a PowerShell of its own, as on the computer of the owner. #>
    Write-Host "::group::$Name $Options"
    $file = Join-Path $root "deploy\windows\$Name"
    $said = Invoke-Program powershell.exe (@('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', $file) + $Options)
    Write-Host '::endgroup::'
    Confirm-True ($LASTEXITCODE -in $Expected) "$Name $Options ended with $Expected, it was $LASTEXITCODE"
    $said
}

function Invoke-Git([string] $Directory, [string[]] $Arguments) {
    $said = Invoke-Program git (@('-C', $Directory, '-c', 'user.name=lead', '-c', 'user.email=lead@example.invalid') + $Arguments)
    Confirm-True ($LASTEXITCODE -eq 0) "git $Arguments worked"
    $said
}

function Publish-Version([string] $Name, [scriptblock] $Change) {
    Push-Location -LiteralPath $lead
    try { & $Change } finally { Pop-Location }
    Invoke-Git $lead add, --all | Out-Null
    Invoke-Git $lead commit, --quiet, --message, $Name | Out-Null
    Invoke-Git $lead push, --quiet, origin, main | Out-Null
}

function Confirm-WayBack([string] $Reason) {
    Confirm-Text (Invoke-Script update.ps1 -Expected 1) "$Reason[\s\S]*Zostala poprzednia wersja"
    Confirm-Equal $good (Invoke-Git $root rev-parse, HEAD) 'version after the way back'
    Confirm-Equal $settings ([IO.File]::ReadAllText($config)) 'settings after the way back'
    Confirm-Equal $state (Get-DeskState) 'task after the way back'
    Confirm-DeskAlive
}

function Test-DeskAlive([string] $Status) { $Status -match 'znak zycia sprzed' -and $Status -notmatch 'nie zglosil|MILCZY' }

function Confirm-DeskAlive {
    <# The command desk means the desk it was installed with, also here, in the directory of another copy. #>
    if (-not $desktop) { return }  # then an update leaves it stopped
    Confirm-True (Test-DeskAlive (Invoke-Program $shim status)) 'every process has given a sign of life'
}

function Wait-Until([string] $What, [scriptblock] $Condition) {
    for ($attempt = 1; -not (& $Condition); $attempt += 1) {
        if ($attempt -gt 60) { throw "not true after two minutes: $What" }
        Start-Sleep -Seconds 2
    }
}

function Get-DeskState { "$((Get-ScheduledTask -TaskName Desk).State)" }

function Get-FirewallState {
    Get-NetFirewallProfile -All | Sort-Object Name | ForEach-Object { "$($_.Name) $($_.Enabled)" }
    Get-NetFirewallRule -Group Desk -ErrorAction SilentlyContinue | ForEach-Object { $_.Name }
}

try {
    Invoke-Git $env:RUNNER_TEMP init, --quiet, --bare, --initial-branch=main, $server | Out-Null
    Invoke-Git $repository push, --quiet, $server, HEAD:refs/heads/main | Out-Null
    foreach ($copy in $lead, $root) { Invoke-Git $env:RUNNER_TEMP clone, --quiet, $server, $copy | Out-Null }

    Write-Host '== A rehearsal leaves nothing behind'
    foreach ($name in 'install.ps1', 'uninstall.ps1', 'harden.ps1') { Invoke-Script $name '-WhatIf' | Out-Null }
    Confirm-True (-not (Get-ScheduledTask -TaskName Desk -ErrorAction SilentlyContinue)) 'no task yet'
    foreach ($path in $python, $shim, (Join-Path $root '.env')) { Confirm-True (-not (Test-Path -LiteralPath $path)) "no $path yet" }

    Write-Host '== The installation, twice'
    Invoke-Script install.ps1 '-NoStart' | Out-Null
    Invoke-Program icacls.exe (Join-Path $root '.env'), '/grant', '*S-1-1-0:R' | Out-Null  # everybody may read the secrets
    Confirm-Equal 0 $LASTEXITCODE 'icacls'
    Confirm-Text (Invoke-Script install.ps1 '-NoStart') 'Jest: uv '

    Write-Host '== The doctor misses MetaTrader and the key for the AI, and nothing else'
    Push-Location -LiteralPath $env:SystemRoot  # the command desk works in every directory
    $said = Invoke-Program $shim doctor
    Pop-Location
    Confirm-Equal 1 $LASTEXITCODE 'exit code of the doctor'
    $failed = @([regex]::Matches($said, '(?m)^BLAD +(\w+)') | ForEach-Object { $_.Groups[1].Value })
    $wanted = 'terminal', 'build', 'account', 'server_time', 'symbols', 'spreads', 'sizing', 'history', 'foreign_positions', 'ai'
    # whether a runner reaches a time server and has a desktop says nothing about the desk
    Confirm-Equal $wanted @($failed | Where-Object { $_ -notin 'clock', 'session' }) 'failed checks'

    Write-Host '== The scheduled task, as Windows has understood it'
    $task = Get-ScheduledTask -TaskName Desk
    $wanted = [ordered]@{
        Enabled = $false; ExecutionTimeLimit = 'PT0S'; MultipleInstances = 'IgnoreNew'; Priority = 4
        RestartCount = 255; RestartInterval = 'PT1M'; StartWhenAvailable = $true; RunOnlyIfIdle = $false
        DisallowStartIfOnBatteries = $false; StopIfGoingOnBatteries = $false
    }
    foreach ($name in $wanted.Keys) { Confirm-Equal $wanted[$name] $task.Settings.$name $name }
    Confirm-Equal $false $task.Settings.IdleSettings.StopOnIdleEnd 'StopOnIdleEnd'
    Confirm-Equal @('Interactive', 'Limited') @($task.Principal.LogonType, $task.Principal.RunLevel) 'principal'
    Confirm-Equal @('MSFT_TaskLogonTrigger', 'MSFT_TaskTimeTrigger') @($task.Triggers | ForEach-Object { $_.CimClass.CimClassName }) 'triggers'
    Confirm-Equal @('PT5M', '') @($task.Triggers[1].Repetition.Interval, "$($task.Triggers[1].Repetition.Duration)") 'repetition without an end'

    Write-Host '== The files'
    $program = [IO.File]::ReadAllBytes($task.Actions[0].Execute)
    $header = [BitConverter]::ToInt32($program, 0x3C)
    Confirm-Equal 2 ([BitConverter]::ToUInt16($program, $header + 0x5C)) 'kind of program (2 = without a console window)'
    $rights = Get-Acl -LiteralPath (Join-Path $root '.env')
    Confirm-True $rights.AreAccessRulesProtected 'the file for secrets inherits no rights'
    $readers = @($rights.Access | ForEach-Object { "$($_.IdentityReference) $($_.FileSystemRights)" }) -join ', '
    Confirm-True ($readers -eq "$user FullControl") "only $user may read the secrets, not $readers"
    $path = foreach ($scope in 'Machine', 'User') { [Environment]::GetEnvironmentVariable('Path', $scope) -split ';' }
    Confirm-True ((Split-Path $shim) -in $path) 'a new window finds the command desk'

    Write-Host '== The desk at work'
    $said = Invoke-Script install.ps1 -Expected 0, 1
    $desktop = $LASTEXITCODE -eq 0
    if (-not $desktop) {
        # Windows starts the task only on the desktop of its user, and a runner may be a service without one
        Confirm-Text $said 'Bez pulpitu Windows'
        Confirm-Equal 0 (Get-Process -Id $PID).SessionId 'session of the runner (0 = without a desktop)'
        $action = $task.Actions[0]
        Start-Process -FilePath $action.Execute -ArgumentList $action.Arguments -WorkingDirectory $action.WorkingDirectory
    }
    Wait-Until 'every process has given a sign of life' {
        Test-DeskAlive (@(& $python -m desk --config $config status) -join "`n")
    }
    Confirm-True (Test-DeskAlive (Invoke-Program $shim status)) 'the command desk shows the desk that it was installed with'
    foreach ($address in '', 'api/overview') {
        $answer = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:8000/$address"
        Confirm-Equal 200 $answer.StatusCode "the panel at /$address"
    }
    $listeners = @(Get-NetTCPConnection -LocalPort 8000 -State Listen | ForEach-Object { $_.LocalAddress })
    Confirm-Equal '127.0.0.1' $listeners 'addresses of the panel'

    Write-Host '== Stopped means stopped'
    Invoke-Script install.ps1 '-Stop' | Out-Null
    $left = @(Get-CimInstance -ClassName Win32_Process | ForEach-Object { $_.CommandLine } | Where-Object { $_ -match ' -m desk ' })
    Confirm-Equal @() $left 'processes that are left'
    Confirm-Equal 'Disabled' (Get-DeskState) 'task'

    Write-Host '== A way back that does not need the internet'
    # without --offline this would prove nothing: for ten minutes uv believes what it has read at PyPI
    $uv = Join-Path (Split-Path $shim) 'uv.exe'
    Invoke-Program $uv sync, --directory, $root, --frozen, --no-dev, --managed-python, --offline, --reinstall-package, desk | Out-Null
    Confirm-Equal 0 $LASTEXITCODE 'uv builds the desk again from what it has kept'

    Write-Host '== A new version, and two that do not work'
    if ($desktop) { Invoke-Script install.ps1 | Out-Null }
    $state = Get-DeskState
    Add-Content -LiteralPath $config -Value '# zmiana wlasciciela'
    Publish-Version 'Wersja druga' {
        $settings = [IO.File]::ReadAllText((Join-Path $lead 'config\desk.toml'))
        [IO.File]::WriteAllText((Join-Path $lead 'config\desk.toml'), "# wersja druga`n$settings")
    }
    Confirm-Text (Invoke-Script update.ps1) 'Wersja druga[\s\S]*GOTOWE'
    $good = Invoke-Git $root rev-parse, HEAD
    Confirm-Equal (Invoke-Git $lead rev-parse, HEAD) $good 'installed version'
    $settings = [IO.File]::ReadAllText($config)
    Confirm-Text $settings '^# wersja druga[\s\S]*# zmiana wlasciciela'
    Confirm-Equal $state (Get-DeskState) 'task after the update'

    Publish-Version 'Wersja trzecia' {
        # it needs something that has never been on this computer
        $project = [IO.File]::ReadAllText((Join-Path $lead 'pyproject.toml')) -replace '(?m)^requires = \[', 'requires = ["wheel", '
        [IO.File]::WriteAllText((Join-Path $lead 'pyproject.toml'), $project)
    }
    $env:HTTPS_PROXY = 'http://127.0.0.1:9'  # nobody answers there: no internet, neither for the new version nor for the way back
    Confirm-WayBack 'Probuje bez internetu'
    Remove-Item -LiteralPath env:HTTPS_PROXY

    # Python ends with 1 here, like a doctor that only misses MetaTrader
    Publish-Version 'Wersja czwarta' { Set-Content -LiteralPath 'src\desk\collector.py' -Value 'import czegos_brakuje' }
    Confirm-WayBack 'nie daje sie uruchomic'

    Write-Host '== A Windows that runs for months'
    Confirm-Text (Invoke-Script harden.ps1) 'zdalny pulpit NIE jest zamkniety'
    $update = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU'
    $time = 'HKLM:\SYSTEM\CurrentControlSet\Services\W32Time'
    Confirm-Equal 7 (Get-ItemProperty -LiteralPath $update).AUOptions 'AUOptions'
    Confirm-Equal 1 (Get-ItemProperty -LiteralPath $update).NoAutoRebootWithLoggedOnUsers 'NoAutoRebootWithLoggedOnUsers'
    Confirm-Equal 1 (Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\Windows Error Reporting').DontShowUI 'DontShowUI'
    Confirm-Equal 0 (Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services').MaxDisconnectionTime 'MaxDisconnectionTime'
    Confirm-Equal 10 (Get-ItemProperty -LiteralPath "$time\Config").MaxPollInterval 'MaxPollInterval'
    Confirm-Equal @(2, 2) @(Get-ChildItem -LiteralPath "$time\TriggerInfo" | Get-ItemProperty | ForEach-Object { $_.Type }) 'triggers of the time service (2 = network)'
    Confirm-Equal @('Running', 'Automatic') @((Get-Service -Name W32Time).Status, (Get-Service -Name W32Time).StartType) 'time service'
    Confirm-Text (Invoke-Program w32tm.exe '/query', '/configuration') 'NtpServer: 0\.pool\.ntp\.org,0x8 1\.pool\.ntp\.org,0x8 time\.windows\.com,0x8'
    Confirm-Text (Invoke-Program net.exe accounts) 'Maximum password age \(days\): +Unlimited'

    Write-Host '== The remote desktop, with a program that answers like Tailscale'
    $tailscale = Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe'
    New-Item -ItemType Directory -Path (Split-Path $tailscale) | Out-Null
    Add-Type -OutputType ConsoleApplication -OutputAssembly $tailscale -TypeDefinition @'
public static class Tailscale {
    public static void Main(string[] words) {
        if (words[0] == "status")
            System.Console.WriteLine("{\"BackendState\":\"Running\",\"Self\":{\"TailscaleIPs\":[\"100.101.102.103\"]}}");
    }
}
'@
    $before = Get-FirewallState
    Confirm-Text (Invoke-Script harden.ps1) 'NIE jest zamkniety[\s\S]*Nikt nie jest teraz polaczony'
    Confirm-Equal $before (Get-FirewallState) 'firewall while nobody has come in that way'

    # the owner comes in that way: a connection inside this computer to a port that stands for the remote desktop
    $address = [Net.IPAddress]::Parse('100.101.102.103')
    Invoke-Program netsh.exe interface, ipv4, add, address, 'Loopback Pseudo-Interface 1', "$address", '255.255.0.0' | Out-Null
    Wait-Until "$address is ready" { Get-NetIPAddress -IPAddress "$address" -AddressState Preferred -ErrorAction SilentlyContinue }
    $listener = New-Object Net.Sockets.TcpListener $address, 0
    $listener.Start()
    $port = $listener.LocalEndpoint.Port
    $owner = New-Object Net.Sockets.TcpClient (New-Object Net.IPEndPoint $address, 0)
    $owner.Connect($address, $port)
    $session = $listener.AcceptTcpClient()
    Set-ItemProperty -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server\WinStations\RDP-Tcp' -Name PortNumber -Value $port

    Confirm-Text (Invoke-Script harden.ps1 -Expected 1) 'Sprawdzam, czy Ty nadal masz[\s\S]*znowu otwarty'
    Confirm-Equal $before (Get-FirewallState) 'firewall after nobody has pressed the key'

    foreach ($options in @('-Force'), @()) {  # the second time it is closed already, and nobody has to press a key
        Confirm-Text (Invoke-Script harden.ps1 $options) 'GOTOWE\. Zdalny pulpit[\s\S]*100\.101\.102\.103'
        $rules = @(Get-NetFirewallRule -Group Desk | Sort-Object Name)
        Confirm-Equal @('Desk-RDP-Allow-TCP', 'Desk-RDP-Allow-UDP', 'Desk-RDP-Block-TCP', 'Desk-RDP-Block-UDP') @($rules | ForEach-Object { $_.Name }) 'rules'
    }
    foreach ($rule in $rules) {
        $addresses = @((Get-NetFirewallAddressFilter -AssociatedNetFirewallRule $rule).RemoteAddress)
        if ($rule.Name -match 'Allow') { Confirm-Text "$addresses" '^100\.64\.0\.0/(10|255\.192\.0\.0)$' }
        else { Confirm-Equal @('0.0.0.1-100.63.255.255', '100.128.0.0-255.255.255.254') @($addresses -notmatch ':') "$($rule.Name)" }
        Confirm-Equal @('True', 'Inbound', "$port") @($rule.Enabled, $rule.Direction, (Get-NetFirewallPortFilter -AssociatedNetFirewallRule $rule).LocalPort) "$($rule.Name)"
    }
    Confirm-Equal @('True', 'True', 'True') @(Get-NetFirewallProfile -All | ForEach-Object { $_.Enabled }) 'firewall'
    Remove-NetFirewallRule -Group Desk
    Confirm-Equal @() @(Get-NetFirewallRule -Group Desk -ErrorAction SilentlyContinue) 'rules after the way back that harden.ps1 describes'
    $session.Close(); $owner.Close(); $listener.Stop()

    Write-Host '== The end'
    Invoke-Script uninstall.ps1 | Out-Null
    Confirm-True (-not (Get-ScheduledTask -TaskName Desk -ErrorAction SilentlyContinue)) 'the task is gone'
    foreach ($path in (Join-Path $root '.venv'), $shim) { Confirm-True (-not (Test-Path -LiteralPath $path)) "$path is gone" }
    foreach ($name in '.env', 'config\desk.toml', 'var\desk.db', 'var\backup') { Confirm-True (Test-Path -LiteralPath (Join-Path $root $name)) "$name stays" }
}
catch {
    Write-Host "::error::$($_.Exception.Message -replace "`n", '%0A')"
    Write-Host $_.ScriptStackTrace
    if (Test-Path -LiteralPath $shim) { Invoke-Program $shim status | Out-Null }
    foreach ($log in Get-ChildItem -Path (Join-Path $root 'var\logs\*.log') -ErrorAction SilentlyContinue) {
        Write-Host "::group::$($log.Name)"
        Get-Content -LiteralPath $log.FullName -Tail 80 | Write-Host
        Write-Host '::endgroup::'
    }
    exit 1
}
Write-Host 'Everything worked.'
exit 0
