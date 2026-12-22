# install.ps1: from an empty server to a running desk, and safely again at any later moment.

$PinnedHash = if ((Get-Content -Raw (Join-Path $Repository 'deploy\windows\install.ps1')) -match "'([0-9a-f]{64})'") { $Matches[1] }

Test 'a fresh computer ends with a running desk' {
    New-Computer @{ Hash = $PinnedHash }
    $run = Invoke-Script install.ps1
    Confirm-Equal 0 $run.Code $run.Text
    Confirm-Order @(
        '^download https://github.com/astral-sh/uv/releases/download/[\d.]+/uv-x86_64-pc-windows-msvc\.zip$'
        '^uv sync .*--frozen --no-dev --managed-python$'
        '^icacls '
        '^Register-ScheduledTask Desk$'
        '^python -m desk --config .* doctor$'  # not at the same time as the desk: both open MetaTrader
        '^Start-ScheduledTask Desk$'
    )
    Confirm-Equal 'Running' $FakeWorld.Task.State
    Confirm-True (Test-Path -LiteralPath $FakeWorld.Uv) 'uv is in the directory where its own installer puts it'
    Confirm-Text $run.Text 'GOTOWE[\s\S]*http://127\.0\.0\.1:8000'
}

Test 'the panel is announced at the port from the settings' {
    New-InstalledComputer
    $config = Join-Path $FakeWorld.Root 'config\desk.toml'
    $settings = [IO.File]::ReadAllText($config)
    [IO.File]::WriteAllText($config, ($settings -replace 'port = 8000', 'port = 8123'))
    Confirm-Text (Invoke-Script install.ps1).Text 'http://127\.0\.0\.1:8123'
    [IO.File]::WriteAllText($config, ($settings -replace 'port = 8000', ''))
    Confirm-Text (Invoke-Script install.ps1).Text 'http://127\.0\.0\.1:8000'
}

Test 'the installation says for which user it is made' {
    New-InstalledComputer
    $run = Invoke-Script install.ps1
    Confirm-Text $run.Text ([regex]::Escape([Environment]::UserName))
}

Test 'the project is named by its full path, so the script works from any directory' {
    New-InstalledComputer
    Invoke-Script install.ps1 | Out-Null
    Confirm-Called ('^uv sync --directory ' + [regex]::Escape($FakeWorld.Root) + ' ')
}

Test 'a file that differs from the published uv is thrown away' {
    New-Computer @{ Hash = '0' * 64 }
    $run = Invoke-Script install.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'BLAD'
    Confirm-Text $run.Text 'sum'
    Confirm-True (-not (Test-Path -LiteralPath $FakeWorld.Uv)) 'nothing was unpacked'
    Confirm-NotCalled '^(uv|Register-ScheduledTask|icacls)'
}

Test 'a good uv is left alone' {
    New-InstalledComputer @{ UvVersion = '0.12.4' }
    Confirm-Equal 0 (Invoke-Script install.ps1).Code
    Confirm-NotCalled '^download'
}

Test 'a uv that would open a console window for the desk is replaced' {
    New-InstalledComputer @{ UvVersion = '0.12.3'; Hash = $PinnedHash }
    Confirm-Equal 0 (Invoke-Script install.ps1).Code
    Confirm-Called '^download'
}

Test 'versions are compared as numbers' {
    New-InstalledComputer @{ UvVersion = '0.9.30'; Hash = $PinnedHash }
    Invoke-Script install.ps1 | Out-Null
    Confirm-Called '^download'
}

Test 'the file for secrets is made from the example and closed for everybody else' {
    New-Computer @{ Hash = $PinnedHash }
    Invoke-Script install.ps1 | Out-Null
    $file = Join-Path $FakeWorld.Root '.env'
    Confirm-Equal (Get-Content -LiteralPath "$file.example") (Get-Content -LiteralPath $file)
    Confirm-Called ('^icacls ' + [regex]::Escape($file) + ' /inheritance:r /grant:r .*' + [regex]::Escape([Environment]::UserName) + ':F /q$')
}

Test 'secrets that are already there stay, and are closed again' {
    New-InstalledComputer
    $file = Join-Path $FakeWorld.Root '.env'
    Set-Content -LiteralPath $file -Value 'ANTHROPIC_API_KEY=abc'
    $run = Invoke-Script install.ps1
    Confirm-Equal 'ANTHROPIC_API_KEY=abc' (Get-Content -LiteralPath $file)
    Confirm-Called '^icacls '
    Confirm-True ($run.Text -notmatch 'abc') 'the content is not printed'
}

Test 'the desk runs without a window, without a time limit and only once' {
    New-InstalledComputer
    Invoke-Script install.ps1 | Out-Null
    $task = $FakeWorld.Definition
    $config = Join-Path $FakeWorld.Root 'config\desk.toml'
    Confirm-Equal (Join-Path $FakeWorld.Root '.venv\Scripts\pythonw.exe') $task.Action.Execute
    Confirm-Equal "-m desk --config `"$config`" up" $task.Action.Argument
    Confirm-Equal $FakeWorld.Root $task.Action.WorkingDirectory
    Confirm-Equal ([TimeSpan]::Zero) $task.Settings.ExecutionTimeLimit 'limit (Windows stops a task after 72 hours by itself)'
    Confirm-Equal 'IgnoreNew' $task.Settings.MultipleInstances
    foreach ($name in 'AllowStartIfOnBatteries', 'DontStopIfGoingOnBatteries', 'DontStopOnIdleEnd', 'StartWhenAvailable') {
        Confirm-True $task.Settings[$name] $name
    }
    Confirm-Equal 4 $task.Settings.Priority 'priority (7, the default, is below normal)'
    Confirm-Equal 255 $task.Settings.RestartCount
    Confirm-Equal ([TimeSpan]::FromMinutes(1)) $task.Settings.RestartInterval
}

Test 'the desk belongs to the desktop of this user and needs no password' {
    New-InstalledComputer
    Invoke-Script install.ps1 | Out-Null
    $user = '{0}\{1}' -f [Environment]::UserDomainName, [Environment]::UserName
    Confirm-Equal $user $FakeWorld.Definition.Principal.UserId
    Confirm-Equal 'Interactive' $FakeWorld.Definition.Principal.LogonType
    Confirm-Equal 'Limited' $FakeWorld.Definition.Principal.RunLevel
    $logon = @($FakeWorld.Definition.Trigger | Where-Object { $_.ContainsKey('AtLogOn') })
    Confirm-Equal 1 $logon.Count 'number of logon triggers'
    Confirm-Equal $user $logon[0].User 'a trigger for any user needs an administrator'
}

Test 'a desk that died is started again within minutes, also when nobody logs on for months' {
    New-InstalledComputer
    Invoke-Script install.ps1 | Out-Null
    $clock = @($FakeWorld.Definition.Trigger | Where-Object { $_.ContainsKey('Once') })
    Confirm-Equal 1 $clock.Count 'number of time triggers'
    Confirm-Equal ([TimeSpan]::FromMinutes(5)) $clock[0].RepetitionInterval
    $wait = ($clock[0].At - (Get-Date)).TotalMinutes
    Confirm-True ($wait -gt 1 -and $wait -le 5) 'it begins soon, but does not race with the start by this script'
}

Test 'a running desk is stopped before its files are replaced' {
    New-InstalledComputer
    Confirm-Equal 0 (Invoke-Script install.ps1).Code
    Confirm-Order '^Disable-ScheduledTask', '^Stop-ScheduledTask', '^Stop-Process', '^uv sync', '^Register-', '^Start-ScheduledTask'
}

Test 'only processes of this desk are stopped' {
    New-InstalledComputer
    Invoke-Script install.ps1 | Out-Null
    Confirm-Equal @('Stop-Process 11', 'Stop-Process 12') @($FakeCalls -match '^Stop-Process')
}

Test 'a process that does not go away stops the installation' {
    New-InstalledComputer @{ Failing = @('Stop-Process') }
    $run = Invoke-Script install.ps1
    Confirm-Equal 1 $run.Code
    Confirm-NotCalled '^uv sync'
}

Test 'open positions are not left alone' {
    New-InstalledComputer @{ Open = '2' }
    $run = Invoke-Script install.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text '\b2\b'
    Confirm-Text $run.Text '-Force'
    Confirm-NotCalled '.'
}

Test 'an unreadable database is treated like an open position' {
    New-InstalledComputer @{ Open = 'broken' }
    $run = Invoke-Script install.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text '-Force'
    Confirm-NotCalled '.'
}

Test 'the owner may insist' {
    foreach ($open in '2', 'broken') {
        New-InstalledComputer @{ Open = $open }
        Confirm-Equal 0 (Invoke-Script install.ps1 @{ Force = $true }).Code
        Confirm-Called '^Stop-ScheduledTask'
    }
}

Test 'a failed installation brings back the desk that was running' {
    New-InstalledComputer @{ SyncExit = 2 }
    $run = Invoke-Script install.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'BLAD'
    Confirm-Order '^uv sync', '^Enable-ScheduledTask', '^Start-ScheduledTask'
    Confirm-Equal 'Running' $FakeWorld.Task.State
    Confirm-NotCalled '^Register-'
}

Test 'a failed installation leaves a desk off that was off' {
    New-InstalledComputer @{ SyncExit = 2; Task = [pscustomobject]@{ State = 'Disabled' } }
    Confirm-Equal 1 (Invoke-Script install.ps1).Code
    Confirm-NotCalled '^(Enable|Start)-'
}

Test 'problems found by the doctor are not a failed installation' {
    New-InstalledComputer @{ DoctorExit = 1 }
    $run = Invoke-Script install.ps1
    Confirm-Equal 0 $run.Code $run.Text
    Confirm-Text $run.Text 'BLAD  terminal'
    Confirm-Text $run.Text 'Lista powyzej[\s\S]*desk doctor'
    Confirm-Equal 'Running' $FakeWorld.Task.State

    New-InstalledComputer
    Confirm-True ((Invoke-Script install.ps1).Text -notmatch 'Lista powyzej') 'nothing is missing when the doctor is content'
}

Test 'a doctor that cannot run is a failed installation' {
    foreach ($code in 2, 3, -1073741819) {
        New-InstalledComputer @{ DoctorExit = $code }
        Confirm-Equal 1 (Invoke-Script install.ps1).Code "exit code $code"
        Confirm-Equal 'Running' $FakeWorld.Task.State 'the desk that was running'
    }
}

Test 'a program that writes to stderr has not failed' {
    New-InstalledComputer @{ Chatty = $true }
    Confirm-Equal 0 (Invoke-Script install.ps1).Code
}

Test 'a desk that ends right after its start is reported' {
    New-InstalledComputer @{ StateAfterStart = 'Ready'; TaskResult = 1 }
    $run = Invoke-Script install.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'desk up'
    Confirm-True ($run.Text -notmatch 'GOTOWE') 'no success is announced'
}

Test 'the command desk works in any directory' {
    New-InstalledComputer
    Invoke-Script install.ps1 | Out-Null
    $shim = Get-Content -LiteralPath (Join-Path $FakeWorld.Home '.local\bin\desk.cmd')
    $config = Join-Path $FakeWorld.Root 'config\desk.toml'
    Confirm-Equal @('@echo off', "`"$($FakeWorld.Python)`" -m desk --config `"$config`" %*") $shim
    Confirm-Called '^uv tool update-shell$'
}

Test 'stopping only stops, and lasts' {
    New-InstalledComputer
    $run = Invoke-Script install.ps1 @{ Stop = $true }
    Confirm-Equal 0 $run.Code $run.Text
    Confirm-Equal 'Disabled' $FakeWorld.Task.State
    Confirm-NotCalled '^(uv|download|icacls|python|Register|Enable|Start)'
    Confirm-Text $run.Text 'install\.ps1'
}

Test 'stopping a desk that is not installed is no error' {
    New-Computer
    Confirm-Equal 0 (Invoke-Script install.ps1 @{ Stop = $true }).Code
    Confirm-NotCalled '.'
}

Test 'stopping respects open positions too' {
    New-InstalledComputer @{ Open = '1' }
    Confirm-Equal 1 (Invoke-Script install.ps1 @{ Stop = $true }).Code
    Confirm-Equal 'Running' $FakeWorld.Task.State
}

Test 'an installation without a start stays off after a restart of the computer' {
    New-InstalledComputer
    $run = Invoke-Script install.ps1 @{ NoStart = $true }
    Confirm-Equal 0 $run.Code $run.Text
    Confirm-Equal 'Disabled' $FakeWorld.Task.State
    Confirm-Called '^python .* doctor$'
    Confirm-NotCalled '^(Enable|Start)-ScheduledTask'
    Confirm-Text $run.Text 'system zostaje wylaczony'
    Confirm-True ($run.Text -notmatch 'System dziala') 'nobody is told that it works'
}

Test 'a rehearsal changes nothing' {
    foreach ($parameters in @{ WhatIf = $true }, @{ WhatIf = $true; Stop = $true }, @{ WhatIf = $true; NoStart = $true }) {
        New-Computer
        $before = Get-Tree
        $run = Invoke-Script install.ps1 $parameters
        Confirm-Equal 0 $run.Code $run.Text
        Confirm-NotCalled '.'
        Confirm-Equal $before (Get-Tree) 'files'

        New-InstalledComputer
        $before = Get-Tree
        $run = Invoke-Script install.ps1 $parameters
        Confirm-Equal 0 $run.Code $run.Text
        Confirm-NotCalled '.'
        Confirm-Equal $before (Get-Tree) 'files of an installed desk'
        Confirm-Equal 'Running' $FakeWorld.Task.State
        Confirm-True ($run.Text -notmatch 'GOTOWE') 'no success is announced'
    }
}

Test 'computers on which MetaTrader and SQLite cannot work are refused' {
    New-Computer
    $env:PROCESSOR_ARCHITECTURE = 'ARM64'
    $run = Invoke-Script install.ps1
    Confirm-Equal 1 $run.Code
    Confirm-NotCalled '.'

    New-Computer
    $FakeWorld.Root = Join-Path $FakeWorld.Home 'OneDrive - Dom\desk'
    New-Item -ItemType Directory -Path $FakeWorld.Root -Force | Out-Null
    Copy-Item -Path (Join-Path $FakeWorld.Home 'moj desk\*') -Destination $FakeWorld.Root -Recurse
    $run = Invoke-Script install.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'OneDrive'
    Confirm-NotCalled '.'
}

Test 'the first failing program ends the installation with its name' {
    New-InstalledComputer @{ Failing = @('^icacls') }
    $run = Invoke-Script install.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'icacls'
    Confirm-NotCalled '^Register-'
}

Test 'a scheduler that refuses is noticed, although its commands only print the error' {
    foreach ($command in 'Disable-ScheduledTask', 'Stop-ScheduledTask') {
        New-InstalledComputer @{ Failing = @($command) }
        $run = Invoke-Script install.ps1
        Confirm-Equal 1 $run.Code "$command refused"
        Confirm-Text $run.Text 'jako administrator'
        Confirm-NotCalled '^uv sync'
    }
    foreach ($command in 'Register-ScheduledTask', 'Start-ScheduledTask') {
        New-Computer @{ Hash = $PinnedHash; Failing = @($command) }
        $run = Invoke-Script install.ps1
        Confirm-Equal 1 $run.Code "$command refused"
        Confirm-Text $run.Text 'Odmowa dostepu'
        Confirm-True ($run.Text -notmatch 'GOTOWE') 'no success is announced'
    }
}
