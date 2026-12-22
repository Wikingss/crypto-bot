# A make-believe Windows for the tests of deploy/windows: a sandbox directory, stand-ins for every
# command that would change the computer.
#
# A function wins over a cmdlet or a program of the same name, and an alias may be named after a full
# path, so the scripts run unchanged. Works in Windows PowerShell 5.1 and in PowerShell 7 anywhere.
param([hashtable] $FakeWorld = @{}, $FakeCalls = (New-Object 'Collections.Generic.List[string]'))
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ErrorView = 'NormalView'  # errors look in PowerShell 7 as they do in 5.1, so both find the same faults
. (Join-Path $PSScriptRoot 'assertions.ps1')

$Repository = Split-Path (Split-Path $PSScriptRoot)
$Scratch = Join-Path ([IO.Path]::GetTempPath()) ('desk tests ' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
$Results = @{ Passed = 0; Failed = New-Object 'Collections.Generic.List[string]' }

# --- the tests -----------------------------------------------------------------------------------

function Test([string] $Name, [scriptblock] $Body) {
    try {
        & $Body
        $Results.Passed += 1
    }
    catch {
        $where = @($_.ScriptStackTrace -split "`n" -match '\.tests\.ps1')[0] -replace '^.*[\\/]'
        $Results.Failed.Add("$Name`n      $($_.Exception.Message) ($where)")
    }
}

function Confirm-Called([string] $Pattern) {
    if (-not ($FakeCalls -match $Pattern)) { throw "no call '$Pattern' in: $($FakeCalls -join ' | ')" }
}

function Confirm-NotCalled([string] $Pattern) {
    $found = @($FakeCalls -match $Pattern)
    if ($found) { throw "unwanted call: $($found -join ' | ')" }
}

function Confirm-Order([string[]] $Patterns) {
    $from = 0
    foreach ($pattern in $Patterns) {
        while ($from -lt $FakeCalls.Count -and $FakeCalls[$from] -notmatch $pattern) { $from += 1 }
        if ($from -ge $FakeCalls.Count) { throw "'$pattern' is missing or too early in: $($FakeCalls -join ' | ')" }
        $from += 1
    }
}

# --- the sandbox ----------------------------------------------------------------------------------

function New-Computer([hashtable] $Changes = @{}) {
    <# A fresh computer with the repository on it. Nothing is installed unless a test says so. #>
    $home1 = Join-Path $Scratch ([Guid]::NewGuid().ToString('N').Substring(0, 8))
    $root = Join-Path $home1 'moj desk'
    New-Item -ItemType Directory -Force -Path (Join-Path $root 'deploy\windows'), (Join-Path $root 'config') | Out-Null
    Copy-Item -Path (Join-Path $Repository 'deploy\windows\*.ps1') -Destination (Join-Path $root 'deploy\windows')
    Copy-Item -LiteralPath (Join-Path $Repository 'config\desk.toml') -Destination (Join-Path $root 'config')
    foreach ($name in '.env.example', 'pyproject.toml') {
        Copy-Item -LiteralPath (Join-Path $Repository $name) -Destination $root
    }

    $temporary = Join-Path $home1 'temp'
    New-Item -ItemType Directory -Path $temporary | Out-Null
    $env:TMP = $env:TEMP = $env:TMPDIR = $temporary
    $env:USERPROFILE = $home1
    $env:PROCESSOR_ARCHITECTURE = 'AMD64'
    $env:ProgramFiles = Join-Path $home1 'Program Files'

    $FakeCalls.Clear()
    $FakeWorld.Clear()
    $defaults = @{
        Root = $root; Home = $home1
        Uv = Join-Path $home1 '.local\bin\uv.exe'; UvVersion = '0.13.17'; Hash = ''; SyncExit = 0; Internet = $true
        Python = Join-Path $root '.venv\Scripts\python.exe'; BackupExit = 0
        DoctorExit = 0; Starts = $true; Silent = ''
        Open = @('0')  # open positions: one answer for every question, the last one stays
        Task = $null; StateAfterStart = 'Running'; StartsMeanwhile = $false; TaskResult = 0; Processes = @()
        Elevated = $true; Account = 'S-1-5-21-1-2-3-500'; ProductType = 3
        NetworkDrives = @('X:')  # does not matter to a desk on another drive
        Failing = @(); Chatty = $false
        Tailscale = $null; RdpPort = 3389; Connections = @(); Firewall = @{}; Key = 'T'
        Profiles = @{ Domain = 'True'; Private = 'True'; Public = 'True' }; Policy = @{}
        Hangs = ''; Reached = $null
    }
    foreach ($key in $defaults.Keys) { $FakeWorld[$key] = $defaults[$key] }
    foreach ($key in $Changes.Keys) { $FakeWorld[$key] = $Changes[$key] }

    Set-FakeProgram
    if ($FakeWorld.Tailscale) { New-EmptyFile (Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe') }
}

function Set-FakeProgram {
    Set-Alias -Scope Global -Name $FakeWorld.Uv -Value Invoke-FakeUv
    Set-Alias -Scope Global -Name $FakeWorld.Python -Value Invoke-FakePython
    Set-Alias -Scope Global -Name (Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe') -Value Invoke-FakeTailscale
}

function New-EmptyFile([string] $Path) {
    New-Item -ItemType File -Force -Path $Path | Out-Null
}

function New-InstalledComputer([hashtable] $Changes = @{}) {
    <# The desk is installed and running: supervisor and trader, next to somebody else's Python. #>
    New-Computer $Changes
    New-EmptyFile $FakeWorld.Uv
    New-EmptyFile $FakeWorld.Python
    New-EmptyFile (Join-Path $FakeWorld.Root 'var\desk.db')
    if (-not $Changes.ContainsKey('Task')) { $FakeWorld.Task = [pscustomobject]@{ State = 'Running' } }
    $FakeWorld.Processes = @(
        [pscustomobject]@{ ProcessId = 11; ExecutablePath = Join-Path $FakeWorld.Root '.venv\Scripts\pythonw.exe' }
        [pscustomobject]@{ ProcessId = 12; ExecutablePath = Join-Path $FakeWorld.Root '.VENV\Scripts\pythonw.exe' }
        [pscustomobject]@{ ProcessId = 13; ExecutablePath = Join-Path $FakeWorld.Home 'other\.venv\Scripts\python.exe' }
        [pscustomobject]@{ ProcessId = 14; ExecutablePath = $null }
    )
}

function Invoke-Script([string] $Name, [hashtable] $Parameters = @{}) {
    Remove-Variable -Name LASTEXITCODE -Scope Global -ErrorAction SilentlyContinue  # as in a new window
    $text = & (Join-Path $FakeWorld.Root "deploy\windows\$Name") @Parameters *>&1 | Out-String -Width 500
    [pscustomobject]@{ Code = $LASTEXITCODE; Text = $text }
}

function Stop-ScriptAt([string] $Call, [string] $Name) {
    <# The owner presses Ctrl+C at this call of the script. Returns what he can read afterwards. #>
    $FakeWorld.Hangs = $Call
    $FakeWorld.Reached = New-Object Threading.ManualResetEvent $false
    $shell = [PowerShell]::Create().AddScript({
            param($Harness, $World, $Calls, $Script)
            . $Harness $World $Calls
            Set-FakeProgram
            & $Script
        })
    $script = Join-Path $FakeWorld.Root "deploy\windows\$Name"
    foreach ($one in (Join-Path $PSScriptRoot 'harness.ps1'), $FakeWorld, $FakeCalls, $script) { $shell.AddArgument($one) | Out-Null }
    try {
        $shell.BeginInvoke() | Out-Null
        Confirm-True ($FakeWorld.Reached.WaitOne(30000)) "$Name got to $Call"
        $shell.Stop()
        $shell.Streams.Information -join "`n"
    }
    finally { $shell.Dispose() }
}

function Get-Tree {
    <# Every file of the make-believe computer with its content, to prove that nothing changed. #>
    Get-ChildItem -LiteralPath $FakeWorld.Home -Recurse -Force -File | Sort-Object FullName |
        ForEach-Object { '{0} {1}' -f $_.FullName, (Microsoft.PowerShell.Utility\Get-FileHash -LiteralPath $_.FullName).Hash }
}

# --- programs -------------------------------------------------------------------------------------

function Set-ExitCode([string] $Call, [int] $Code = 0) {
    # what 5.1 makes of the stderr of a program whose output is redirected
    if ($FakeWorld.Chatty) { Write-Error "stderr of $Call" -ErrorAction $ErrorActionPreference }
    if ($FakeWorld.Hangs -and $Call -match $FakeWorld.Hangs) {
        $FakeWorld.Hangs = ''
        $FakeWorld.Reached.Set() | Out-Null
        Microsoft.PowerShell.Utility\Start-Sleep -Seconds 60
    }
    $broken = @($FakeWorld.Failing | Where-Object { $Call -match $_ })
    $global:LASTEXITCODE = if ($broken) { 5 } else { $Code }
}

function Invoke-FakeUv {
    $call = "uv $args"
    if ($call -eq 'uv --version') {
        $global:LASTEXITCODE = 0
        return "uv $($FakeWorld.UvVersion) (0123456789 2026-12-16 x86_64-pc-windows-msvc)"
    }
    $FakeCalls.Add($call)
    $exit = 0
    if ($call -match '^uv sync') {
        $exit = if ($FakeWorld.Internet -or $call -match ' --offline$') { $FakeWorld.SyncExit } else { 1 }
        if (-not $exit) {
            New-EmptyFile $FakeWorld.Python
            New-EmptyFile (Join-Path $FakeWorld.Root '.venv\Scripts\pythonw.exe')
            Set-Content -LiteralPath (Join-Path $FakeWorld.Root '.venv\Scripts\desk.exe') -Value "launcher for $($FakeWorld.Python)"
        }
    }
    Set-ExitCode $call $exit
}

function Invoke-FakePython {
    $code = @($input) -join "`n"
    if ($code -match 'FROM intents') {
        $answer, $rest = $FakeWorld.Open
        if ($rest) { $FakeWorld.Open = @($rest) }
        $global:LASTEXITCODE = if ($answer -eq 'broken') { 1 } else { 0 }
        return $answer
    }
    if ($code -match 'import_module\(') {
        $FakeCalls.Add('does it start')
        'Stan z 22.12.2026'  # nobody wants to read this before the first start
        $global:LASTEXITCODE = if ($FakeWorld.Starts) { 0 } else { 1 }
        return
    }
    if ($code -match 'beats\(') {
        $FakeCalls.Add("signs of life since $($args[2])")
        $global:LASTEXITCODE = if ($FakeWorld.Silent -eq 'broken') { 1 } else { 0 }
        return $FakeWorld.Silent
    }
    $call = "python $args"
    $FakeCalls.Add($call)
    $exit = 0
    if ($call -match ' doctor$') {
        $exit = $FakeWorld.DoctorExit
        'BLAD  terminal           brak programu'
        if ($FakeWorld.StartsMeanwhile) { $FakeWorld.Task.State = 'Running' }  # by its second trigger
    }
    if ($call -match ' backup$') { $exit = $FakeWorld.BackupExit }
    Set-ExitCode $call $exit
}

function Invoke-FakeTailscale {
    $call = "tailscale $args"
    if ($call -match '^tailscale status') {
        $global:LASTEXITCODE = if ($FakeWorld.Tailscale -eq 'broken') { 1 } else { 0 }
        return $FakeWorld.Tailscale
    }
    $FakeCalls.Add($call)
    Set-ExitCode $call
}

function whoami.exe {
    $global:LASTEXITCODE = 0
    if ($args -contains '/user') { return "`"serwer\ktos`",`"$($FakeWorld.Account)`"" }
    $level = if ($FakeWorld.Elevated) { 'S-1-16-12288' } else { 'S-1-16-8192' }
    '"Everyone","Well-known group","S-1-1-0","Mandatory group"'
    '"BUILTIN\Administrators","Alias","S-1-5-32-544","Group used for deny only"'
    "`"Mandatory Label\Level`",`"Label`",`"$level`",`"`""
}

function choice.exe {
    $call = "choice $args"
    $FakeCalls.Add($call)
    Set-ExitCode $call $(if ($FakeWorld.Key -eq 'T') { 1 } else { 2 })  # nobody there counts as the second choice
}

foreach ($program in 'icacls.exe', 'net.exe', 'powercfg.exe', 'reg.exe', 'sc.exe', 'w32tm.exe') {
    $short = $program -replace '\.exe$'
    Set-Item -Path "function:$program" -Value ([scriptblock]::Create(
            "`$call = `"$short `$args`"; `$FakeCalls.Add(`$call); 'raw output of $short'; Set-ExitCode `$call"))
}

# --- cmdlets --------------------------------------------------------------------------------------

function Get-FileHash([string] $LiteralPath, [string] $Algorithm) {
    Confirm-True (Test-Path -LiteralPath $LiteralPath) "the file to check exists: $LiteralPath"
    @{ Hash = $FakeWorld.Hash; Algorithm = $Algorithm }
}

function Invoke-WebRequest([string] $Uri, [string] $OutFile, [switch] $UseBasicParsing) {
    Confirm-True $UseBasicParsing 'a server without a browser needs -UseBasicParsing in 5.1'
    $FakeCalls.Add("download $Uri")
    $content = Join-Path $FakeWorld.Home 'archive'
    foreach ($name in 'uv.exe', 'uvw.exe', 'uvx.exe') { New-EmptyFile (Join-Path $content $name) }
    Compress-Archive -Path (Join-Path $content '*') -DestinationPath "$OutFile.tmp.zip"
    Move-Item -LiteralPath "$OutFile.tmp.zip" -Destination $OutFile -Force
    Remove-Item -LiteralPath $content -Recurse
}

function Start-Sleep([int] $Seconds) { $FakeCalls.Add("Start-Sleep $Seconds") }

function Get-CimInstance([string] $ClassName, [string] $Filter) {
    switch ($ClassName) {
        'Win32_LogicalDisk' {
            Confirm-Equal 'DriveType=4' $Filter 'only drives of other computers'
            foreach ($drive in $FakeWorld.NetworkDrives) { [pscustomobject]@{ DeviceID = $drive } }
        }
        'Win32_Process' { $FakeWorld.Processes }
        'Win32_OperatingSystem' { [pscustomobject]@{ ProductType = $FakeWorld.ProductType } }
        default { throw "no stand-in for $ClassName" }
    }
}

function Stop-Process {
    [CmdletBinding()] param([int[]] $Id, [switch] $Force)
    Confirm-True $Force 'a background process needs -Force'
    foreach ($one in $Id) { $FakeCalls.Add("Stop-Process $one") }
    if ('Stop-Process' -notin $FakeWorld.Failing) {
        $FakeWorld.Processes = @($FakeWorld.Processes | Where-Object { $_.ProcessId -notin $Id })
    }
}

function Set-Service {
    [CmdletBinding(SupportsShouldProcess)] param([string] $Name, [string] $StartupType)
    if ($PSCmdlet.ShouldProcess($Name)) { $FakeCalls.Add("Set-Service $Name $StartupType") }
}

function Start-Service {
    [CmdletBinding(SupportsShouldProcess)] param([string] $Name)
    if ($PSCmdlet.ShouldProcess($Name)) { $FakeCalls.Add("Start-Service $Name") }
}

function Get-ItemProperty([string] $Path) {
    Confirm-Text $Path 'RDP-Tcp$'
    [pscustomobject]@{ PortNumber = $FakeWorld.RdpPort }
}

# The real ones are functions of a module, and those do not see the error preference of the calling
# script: after "access denied" the script simply goes on, unless it passes -ErrorAction Stop.
New-Module -Name 'Desk.StandIns' -ArgumentList $FakeWorld, $FakeCalls -ScriptBlock {
    param([hashtable] $World, $Calls)
    $ErrorActionPreference = 'Continue'

    function Test-Failure([string] $Command) {
        $Calls.Add($Command)
        $World.Failing -contains ($Command -split ' ')[0]
    }

    $Refused = @{ Message = 'Odmowa dostepu.'; ErrorId = 'HRESULT 0x80070005'; Category = 'PermissionDenied' }

    function New-ScheduledTaskAction {
        [CmdletBinding()] param([string] $Execute, [string] $Argument, [string] $WorkingDirectory)
        @{} + $PSBoundParameters
    }

    function New-ScheduledTaskTrigger {
        [CmdletBinding()] param([switch] $AtLogOn, [string] $User, [switch] $Once, $At, [TimeSpan] $RepetitionInterval)
        @{} + $PSBoundParameters
    }

    function New-ScheduledTaskPrincipal {
        [CmdletBinding()] param([string] $UserId, [string] $LogonType, [string] $RunLevel)
        @{} + $PSBoundParameters
    }

    function New-ScheduledTaskSettingsSet {
        [CmdletBinding()] param(
            [TimeSpan] $ExecutionTimeLimit, [string] $MultipleInstances, [int] $RestartCount,
            [TimeSpan] $RestartInterval, [int] $Priority, [switch] $StartWhenAvailable,
            [switch] $AllowStartIfOnBatteries, [switch] $DontStopIfGoingOnBatteries, [switch] $DontStopOnIdleEnd,
            [switch] $Disable
        )
        @{} + $PSBoundParameters
    }

    function Register-ScheduledTask {
        [CmdletBinding()] param(
            [string] $TaskName, [string] $Description, $Action, $Trigger, $Principal, $Settings, [switch] $Force
        )
        if (Test-Failure "Register-ScheduledTask $TaskName") { Write-Error @Refused; return }
        $off = $Settings.ContainsKey('Disable') -and $Settings.Disable
        $World.Task = [pscustomobject]@{ State = $(if ($off) { 'Disabled' } else { 'Ready' }) }
        $World.Definition = @{} + $PSBoundParameters
        $World.Task
    }

    function Get-ScheduledTask {
        [CmdletBinding()] param([string] $TaskName)
        if ($World.Task) { return $World.Task }
        Write-Error "No MSFT_ScheduledTask objects found with property 'TaskName' equal to '$TaskName'."
    }

    function Get-ScheduledTaskInfo {
        [CmdletBinding()] param([string] $TaskName)
        [pscustomobject]@{ TaskName = $TaskName; LastTaskResult = $World.TaskResult }
    }

    function Disable-ScheduledTask {
        [CmdletBinding()] param([string] $TaskName)
        if (Test-Failure "Disable-ScheduledTask $TaskName") { Write-Error @Refused; return }
        $World.Task.State = 'Disabled'
        $World.Task
    }

    function Enable-ScheduledTask {
        [CmdletBinding()] param([string] $TaskName)
        if (Test-Failure "Enable-ScheduledTask $TaskName") { Write-Error @Refused; return }
        $World.Task.State = 'Ready'
        $World.Task
    }

    function Start-ScheduledTask {
        [CmdletBinding()] param([string] $TaskName)
        if (Test-Failure "Start-ScheduledTask $TaskName") { Write-Error @Refused; return }
        if ($World.Task.State -eq 'Disabled') { Write-Error 'The task is disabled.'; return }
        if ($World.Task.State -eq 'Running') { Write-Error 'An instance of this task is already running.'; return }
        $World.Task.State = $World.StateAfterStart
    }

    function Stop-ScheduledTask {
        [CmdletBinding()] param([string] $TaskName)
        if (Test-Failure "Stop-ScheduledTask $TaskName") { Write-Error @Refused }
    }

    function Unregister-ScheduledTask {
        [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'High')] param([string] $TaskName)
        if (Test-Failure "Unregister-ScheduledTask $TaskName") { Write-Error @Refused; return }
        if (-not ($PSBoundParameters.ContainsKey('Confirm') -and -not $PSBoundParameters.Confirm)) {
            throw 'the real one would wait for an answer here'
        }
        $World.Task = $null
    }

    function Set-NetFirewallProfile {
        [CmdletBinding()] param([string[]] $Name, [string] $Enabled, [switch] $All)
        if ($All) { $Name = 'Domain', 'Private', 'Public' }
        if (Test-Failure "Set-NetFirewallProfile $Name $Enabled") { Write-Error @Refused; return }
        foreach ($one in $Name) { $World.Profiles[$one] = $Enabled }
    }

    function Get-NetFirewallProfile {
        [CmdletBinding()] param([switch] $All, [string] $PolicyStore)
        if (-not $All) { throw 'which one?' }
        foreach ($one in $World.Profiles.Keys) {
            $state = @{ Name = $one; Enabled = $World.Profiles[$one]; AllowInboundRules = 'True'; AllowLocalFirewallRules = 'True' }
            if ($PolicyStore -eq 'ActiveStore') { foreach ($key in $World.Policy.Keys) { $state[$key] = $World.Policy[$key] } }
            [pscustomobject] $state
        }
    }

    function Get-NetFirewallRule {
        [CmdletBinding()] param([string] $Group)
        $found = @($World.Firewall.Values | Where-Object { $_.Group -eq $Group })
        if ($found) { return $found }
        Write-Error "No MSFT_NetFirewallRule objects found with property 'RuleGroup' equal to '$Group'."
    }

    function Get-NetFirewallPortFilter {
        [CmdletBinding()] param([Parameter(ValueFromPipeline)] $AssociatedNetFirewallRule)
        process { [pscustomobject]@{ LocalPort = "$($AssociatedNetFirewallRule.LocalPort)" } }
    }

    function Remove-NetFirewallRule {
        [CmdletBinding()] param([Parameter(ValueFromPipeline)] $InputObject)
        process {
            if (Test-Failure "Remove-NetFirewallRule $($InputObject.Name)") { Write-Error @Refused; return }
            $World.Firewall.Remove($InputObject.Name)
        }
    }

    function New-NetFirewallRule {
        [CmdletBinding()] param(
            [string] $Name, [string] $DisplayName, [string] $Group, [string] $Direction, [string] $Action,
            [string] $Protocol, [int] $LocalPort, [string[]] $RemoteAddress
        )
        if (Test-Failure "New-NetFirewallRule $Name") { Write-Error @Refused; return }
        if ($World.Firewall.ContainsKey($Name)) { Write-Error 'Cannot create a file when that file already exists.'; return }
        $World.Firewall[$Name] = [pscustomobject](@{ Enabled = 'True' } + $PSBoundParameters)
        $World.Firewall[$Name]
    }

    function Get-NetTCPConnection {
        [CmdletBinding()] param([int] $LocalPort, [string] $State)
        if ($LocalPort -ne $World.RdpPort -or $State -ne 'Established') { throw "unexpected question: $LocalPort $State" }
        foreach ($connection in $World.Connections) {
            $from, $to = $connection -split ' -> '
            [pscustomobject]@{ RemoteAddress = $from; LocalAddress = $to }
        }
        if ($World.Connections) { return }
        Write-Error 'No matching MSFT_NetTCPConnection objects found by CIM query.'
    }

    Export-ModuleMember -Function *-*Scheduled*, *-Net*
} | Import-Module -Global -Force
