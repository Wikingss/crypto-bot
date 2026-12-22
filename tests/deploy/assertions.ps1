# For the tests with stand-ins (harness.ps1) and for the real run (on-windows.ps1).

function Confirm-Equal($Expected, $Actual, [string] $What = 'value') {
    $wanted = @($Expected) -join "`n        "
    $got = @($Actual) -join "`n        "
    if ($wanted -cne $got) { throw "$What`: expected`n        $wanted`n      but got`n        $got" }
}

function Confirm-True([bool] $Condition, [string] $What) {
    if (-not $Condition) { throw "not true: $What" }
}

function Confirm-Text([string] $Text, [string] $Pattern) {
    if ($Text -notmatch $Pattern) { throw "no '$Pattern' in: $Text" }
}
