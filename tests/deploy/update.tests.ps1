# update.ps1 against real git repositories; install.ps1 is a stand-in that says which version of it ran.

$GitSettings = Join-Path $Scratch 'gitconfig'
New-Item -ItemType Directory -Force -Path $Scratch | Out-Null
# a fresh server knows no name and no address of its owner, and git must not need them
Set-Content -LiteralPath $GitSettings -Value "[user]`n useConfigOnly = true`n[init]`n defaultBranch = main"
$env:GIT_CONFIG_GLOBAL = $GitSettings
$env:GIT_CONFIG_NOSYSTEM = '1'

function Invoke-Git([string] $Directory, [string[]] $Arguments) {
    $ErrorActionPreference = 'Continue'
    $said = & git -C $Directory -c user.name=lead -c user.email=lead@example.invalid @Arguments 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) { throw "git $Arguments`: $said" }
    $said.Trim()
}

function Publish-Version([string] $Name, [int] $InstallExit = 0, [scriptblock] $Change = {}) {
    <# The lead commits and pushes a version of the desk. #>
    $lead = Join-Path $FakeWorld.Home 'lead'
    $installer = '[CmdletBinding(SupportsShouldProcess)] param([switch] $Stop, [switch] $NoStart, [switch] $Force)', (
        "`$call = `"install $Name stop=`$Stop nostart=`$NoStart force=`$Force whatif=`$WhatIfPreference`"; `$FakeCalls.Add(`$call)"),
    'Set-ExitCode $call',
    "if (`$Stop) { if (`$FakeWorld.Open -eq '0' -or `$Force) { exit 0 } else { exit 1 } }",
    "exit $InstallExit"
    Set-Content -LiteralPath (Join-Path $lead 'deploy\windows\install.ps1') -Value $installer
    Set-Content -LiteralPath (Join-Path $lead 'version.txt') -Value $Name
    Push-Location $lead
    try { & $Change } finally { Pop-Location }
    Invoke-Git $lead add, --all | Out-Null
    Invoke-Git $lead commit, --quiet, --message, "wersja $Name" | Out-Null
    Invoke-Git $lead push, --quiet, origin, main | Out-Null
}

function New-ClonedComputer([hashtable] $Changes = @{}) {
    <# The owner has version v1 from the server of the lead, with his own account in the settings. #>
    New-InstalledComputer $Changes
    $server = Join-Path $FakeWorld.Home 'server.git'
    $lead = Join-Path $FakeWorld.Home 'lead'
    Move-Item -LiteralPath $FakeWorld.Root -Destination $lead
    Set-Content -LiteralPath (Join-Path $lead '.gitignore') -Value '.venv/', '/var/', '.env'
    & git init --quiet --bare $server
    & git init --quiet $lead
    Invoke-Git $lead remote, add, origin, $server | Out-Null
    Publish-Version v1
    & git clone --quiet $server $FakeWorld.Root
    New-EmptyFile $FakeWorld.Python
    Edit-Setting 'login = 0 ' 'login = 5551 '
    $FakeCalls.Clear()
}

function Edit-Setting([string] $From, [string] $To, [string] $Directory = $FakeWorld.Root) {
    $file = Join-Path $Directory 'config\desk.toml'
    $text = [IO.File]::ReadAllText($file)
    Confirm-True ($text.Contains($From)) "the settings contain $From"
    [IO.File]::WriteAllText($file, $text.Replace($From, $To))
}

function Get-Version { (Get-Content -LiteralPath (Join-Path $FakeWorld.Root 'version.txt')) }
function Get-Setting { [IO.File]::ReadAllText((Join-Path $FakeWorld.Root 'config\desk.toml')) }

Test 'a new version replaces the old one after a backup and a stop' {
    New-ClonedComputer
    Publish-Version v2
    $run = Invoke-Script update.ps1
    Confirm-Equal 0 $run.Code $run.Text
    Confirm-Equal 'v2' (Get-Version)
    Confirm-Equal @(
        "python -m desk --config $(Join-Path $FakeWorld.Root 'config\desk.toml') backup"
        'install v1 stop=True nostart=False force=False whatif=False'
        'install v2 stop=False nostart=False force=False whatif=False'
    ) $FakeCalls
    Confirm-Text $run.Text 'wersja v2'
}

Test 'the settings of the owner survive, also when the new version touches the same file' {
    New-ClonedComputer
    Publish-Version v2 0 { Edit-Setting 'positions = 4' 'positions = 3' (Get-Location).Path }
    Confirm-Equal 0 (Invoke-Script update.ps1).Code
    Confirm-Equal 'v2' (Get-Version)
    Confirm-Text (Get-Setting) 'login = 5551 '
    Confirm-Text (Get-Setting) 'positions = 3'
}

Test 'when both changed the same line, the old version stays exactly as it was' {
    New-ClonedComputer
    $settings = Get-Setting
    Publish-Version v2 0 { Edit-Setting 'login = 0 ' 'login = 1 ' (Get-Location).Path }
    $run = Invoke-Script update.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'config/desk\.toml'
    Confirm-Equal 'v1' (Get-Version)
    Confirm-Equal $settings (Get-Setting) 'settings'
    Confirm-Equal ' M config/desk.toml' (Invoke-Git $FakeWorld.Root status, --porcelain).Insert(0, ' ').TrimEnd() 'state of the files'
    Confirm-Called '^install v1 stop=False nostart=False force=True'
}

Test 'a version that cannot be installed is taken back' {
    New-ClonedComputer
    $settings = Get-Setting
    Publish-Version v2 1 { Edit-Setting 'positions = 4' 'positions = 3' (Get-Location).Path }
    $run = Invoke-Script update.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'BLAD'
    Confirm-Equal 'v1' (Get-Version)
    Confirm-Equal $settings (Get-Setting) 'settings'
    Confirm-Order '^install v1 stop=True', '^install v2 stop=False', '^install v1 stop=False nostart=False force=True'
}

Test 'an update that is interrupted is taken back like one that failed' {
    foreach ($wasOff in $false, $true) {
        New-ClonedComputer $(if ($wasOff) { @{ Task = [pscustomobject]@{ State = 'Disabled' } } } else { @{} })
        $settings = Get-Setting
        Publish-Version v2 0 { Edit-Setting 'positions = 4' 'positions = 3' (Get-Location).Path }
        $text = Stop-ScriptAt '^install v2 stop=False' update.ps1
        Confirm-Order '^install v1 stop=True', '^install v2 stop=False', "^install v1 stop=False nostart=$wasOff force=True"
        Confirm-Equal 'v1' (Get-Version)
        Confirm-Equal $settings (Get-Setting) 'settings'
        Confirm-Text $text 'Zostala poprzednia wersja'
    }
}

Test 'when even the way back fails, the owner hears that he needs help' {
    New-ClonedComputer
    Publish-Version v2 0 { Edit-Setting 'login = 0 ' 'login = 1 ' (Get-Location).Path }
    # the old installer fails as well
    $old = Join-Path $FakeWorld.Root 'deploy\windows\install.ps1'
    Set-Content -LiteralPath $old -Value ((Get-Content -Raw -LiteralPath $old) -replace 'exit 0\s*$', 'exit 1')
    $run = Invoke-Script update.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'BLAD[\s\S]*potrzebna jest pomoc'

    # and a git that cannot put the files back, because something holds its lock since the installation
    New-ClonedComputer
    Publish-Version v2 1 {
        $lock = "New-Item -ItemType File -Path (Join-Path `$PSScriptRoot '..\..\.git\index.lock') | Out-Null"
        $new = Get-Content -Raw -LiteralPath 'deploy/windows/install.ps1'
        Set-Content -LiteralPath 'deploy/windows/install.ps1' -Value ($new -replace 'exit 1\s*$', "$lock; exit 1")
    }
    $run = Invoke-Script update.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'BLAD[\s\S]*system moze nie dzialac'
}

Test 'whatever may fail is tried before the desk is stopped' {
    New-ClonedComputer
    Publish-Version v2
    New-EmptyFile (Join-Path $FakeWorld.Root '.git\index.lock')  # left behind by a git that was killed
    $run = Invoke-Script update.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'BLAD'
    Confirm-NotCalled '^install'
}

Test 'files of a version that was taken back do not stay behind' {
    New-ClonedComputer
    Publish-Version v2 1 { Set-Content -LiteralPath 'new-module.py' -Value 'x = 1' }
    Confirm-Equal 1 (Invoke-Script update.ps1).Code
    Confirm-True (-not (Test-Path -LiteralPath (Join-Path $FakeWorld.Root 'new-module.py'))) 'the new file is gone'
}

Test 'without news nothing is touched' {
    New-ClonedComputer
    $run = Invoke-Script update.ps1
    Confirm-Equal 0 $run.Code $run.Text
    Confirm-Text $run.Text 'najnowsz'
    Confirm-True ($run.Text -notmatch 'UWAGA') 'no warning about a desk that is on'
    Confirm-NotCalled '.'
}

Test 'open positions postpone the update' {
    New-ClonedComputer @{ Open = '1' }
    Publish-Version v2
    Confirm-Equal 1 (Invoke-Script update.ps1).Code
    Confirm-Equal 'v1' (Get-Version)
    Confirm-NotCalled 'stop=False'

    Confirm-Equal 0 (Invoke-Script update.ps1 @{ Force = $true }).Code
    Confirm-Equal 'v2' (Get-Version)
    Confirm-Called '^install v2 stop=False nostart=False force=True'
}

Test 'a desk that is off stays off, and the owner hears it: maybe only the last update was interrupted' {
    New-ClonedComputer @{ Task = [pscustomobject]@{ State = 'Disabled' } }
    Confirm-Text (Invoke-Script update.ps1).Text 'najnowsz[\s\S]*UWAGA: system jest wylaczony'

    Publish-Version v2
    $run = Invoke-Script update.ps1
    Confirm-Equal 0 $run.Code $run.Text
    Confirm-Text $run.Text 'GOTOWE[\s\S]*UWAGA: system jest wylaczony'
    Confirm-Called '^install v2 stop=False nostart=True'

    New-ClonedComputer @{ Task = [pscustomobject]@{ State = 'Disabled' } }
    Publish-Version v2 1
    Confirm-Equal 1 (Invoke-Script update.ps1).Code
    Confirm-Order '^install v2 ', '^install v1 stop=False nostart=True'
}

Test 'without a connection the desk goes on undisturbed' {
    New-ClonedComputer
    Rename-Item -LiteralPath (Join-Path $FakeWorld.Home 'server.git') -NewName 'gone.git'
    $run = Invoke-Script update.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'BLAD'
    Confirm-NotCalled '.'
}

Test 'without a backup there is no update' {
    New-ClonedComputer @{ BackupExit = 1 }
    Publish-Version v2
    Confirm-Equal 1 (Invoke-Script update.ps1).Code
    Confirm-Equal 'v1' (Get-Version)
    Confirm-NotCalled '^install'
}

Test 'histories that went different ways are left for a person' {
    New-ClonedComputer
    Publish-Version v2
    Invoke-Git $FakeWorld.Root commit, --quiet, --all, --message, 'zmiana na serwerze' | Out-Null
    $run = Invoke-Script update.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Equal 'v1' (Get-Version)
    Confirm-NotCalled '.'
}

Test 'git is not allowed to ask for a password' {
    New-ClonedComputer
    $env:GIT_TERMINAL_PROMPT = '1'
    Invoke-Script update.ps1 | Out-Null
    Confirm-Equal '0' $env:GIT_TERMINAL_PROMPT
}

Test 'a project without git and a desk that is not installed are explained' {
    New-InstalledComputer
    $run = Invoke-Script update.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'ZIP'
    Confirm-Text $run.Text 'config\\desk\.toml'

    New-ClonedComputer
    $FakeWorld.Task = $null
    $run = Invoke-Script update.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'install\.ps1'
    Confirm-NotCalled '.'
}

Test 'a rehearsal of an update changes nothing' {
    New-ClonedComputer
    Publish-Version v2
    Invoke-Git $FakeWorld.Root fetch, --quiet | Out-Null
    $settings = Get-Setting
    $run = Invoke-Script update.ps1 @{ WhatIf = $true }
    Confirm-Equal 0 $run.Code $run.Text
    Confirm-Equal 'v1' (Get-Version)
    Confirm-Equal $settings (Get-Setting) 'settings'
    Confirm-NotCalled 'whatif=False|^python'
    Confirm-True ($run.Text -notmatch 'GOTOWE') 'no success is announced'

    # nor does a rehearsal that fails, on its way back
    $installer = Join-Path $FakeWorld.Root 'deploy\windows\install.ps1'
    Set-Content -LiteralPath $installer -Value ((Get-Content -Raw -LiteralPath $installer) -replace 'exit 0\s*$', 'exit 1')
    Confirm-Equal 1 (Invoke-Script update.ps1 @{ WhatIf = $true }).Code
    Confirm-Equal 'v1' (Get-Version)
    Confirm-Text (Get-Content -Raw -LiteralPath $installer) 'exit 1\s*$'
    Confirm-NotCalled 'whatif=False|^python'
}

Test 'a branch that disappeared from the server is not taken for the newest version' {
    New-ClonedComputer
    Invoke-Git (Join-Path $FakeWorld.Home 'server.git') config, receive.denyDeleteCurrent, ignore | Out-Null
    Invoke-Git (Join-Path $FakeWorld.Home 'lead') push, --quiet, origin, 'main:nowa', ':main' | Out-Null
    $run = Invoke-Script update.ps1
    Confirm-Equal 1 $run.Code $run.Text
    Confirm-True ($run.Text -notmatch 'najnowsz') 'no reassuring answer'
    Confirm-NotCalled '.'
}
