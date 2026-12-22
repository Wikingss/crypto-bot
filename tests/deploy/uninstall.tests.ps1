# uninstall.ps1: the program goes, everything that belongs to the owner stays.

function New-UsedComputer([hashtable] $Changes = @{}) {
    New-InstalledComputer $Changes
    foreach ($name in '.env', 'data/bars/XAUUSD.parquet', 'var/backup/desk.db') { New-EmptyFile (Join-Path $FakeWorld.Root $name) }
    New-EmptyFile (Join-Path $FakeWorld.Home '.local\bin\desk.exe')
}

Test 'the program is removed and the property of the owner stays' {
    New-UsedComputer
    $run = Invoke-Script uninstall.ps1
    Confirm-Equal 0 $run.Code $run.Text
    Confirm-Order '^Disable-ScheduledTask', '^Stop-ScheduledTask', '^Stop-Process', '^Unregister-ScheduledTask Desk$'
    Confirm-True ($null -eq $FakeWorld.Task) 'the task is gone'
    Confirm-True (-not (Test-Path -LiteralPath (Join-Path $FakeWorld.Root '.venv'))) 'the libraries are gone'
    Confirm-True (-not (Test-Path -LiteralPath (Join-Path $FakeWorld.Home '.local\bin\desk.exe'))) 'the command is gone'
    foreach ($name in '.env', 'config/desk.toml', 'data/bars/XAUUSD.parquet', 'var/desk.db', 'var/backup/desk.db') {
        Confirm-True (Test-Path -LiteralPath (Join-Path $FakeWorld.Root $name)) "$name stays"
    }
    Confirm-True (Test-Path -LiteralPath $FakeWorld.Uv) 'uv may serve other programs'
    Confirm-Text $run.Text ([regex]::Escape((Join-Path $FakeWorld.Root 'var')))
    Confirm-Text $run.Text 'uv'  # nobody is told that nothing else is left
}

Test 'removing twice is no error' {
    New-UsedComputer
    Invoke-Script uninstall.ps1 | Out-Null
    $FakeCalls.Clear()
    $run = Invoke-Script uninstall.ps1
    Confirm-Equal 0 $run.Code $run.Text
    Confirm-NotCalled '.'
}

Test 'a desk with open positions is not removed' {
    New-UsedComputer @{ Open = '1' }
    $before = Get-Tree
    $run = Invoke-Script uninstall.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text '-Force'
    Confirm-Equal $before (Get-Tree) 'files'
    Confirm-Equal 'Running' $FakeWorld.Task.State

    Confirm-Equal 0 (Invoke-Script uninstall.ps1 @{ Force = $true }).Code
    Confirm-True ($null -eq $FakeWorld.Task) 'the owner may insist'
}

Test 'a scheduler that refuses is noticed' {
    New-UsedComputer @{ Failing = @('Unregister-ScheduledTask') }
    $run = Invoke-Script uninstall.ps1
    Confirm-Equal 1 $run.Code
    Confirm-True (Test-Path -LiteralPath $FakeWorld.Python) 'nothing is removed under a task that still runs it'
}

Test 'a rehearsal removes nothing' {
    New-UsedComputer
    $before = Get-Tree
    $run = Invoke-Script uninstall.ps1 @{ WhatIf = $true }
    Confirm-Equal 0 $run.Code $run.Text
    Confirm-Equal $before (Get-Tree) 'files'
    Confirm-NotCalled '.'
}
