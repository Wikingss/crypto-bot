# harden.ps1: a Windows that runs for months without a person, and a remote desktop that the internet
# cannot reach. Its worst possible mistake is to lock out the owner.

function New-TailscaleStatus([string] $State = 'Running', [string] $KeyExpiry = '') {
    $self = [ordered]@{ HostName = 'serwer'; TailscaleIPs = @('100.101.102.103', 'fd7a:115c:a1e0::1'); Online = $true }
    if ($KeyExpiry) { $self.KeyExpiry = $KeyExpiry }
    @{ Version = '1.106.7'; BackendState = $State; Self = $self; Peer = $null } | ConvertTo-Json -Depth 4
}

function ConvertTo-Number([string] $Address) {
    $bytes = [Net.IPAddress]::Parse($Address).GetAddressBytes()
    [Array]::Reverse($bytes)
    [BitConverter]::ToUInt32($bytes, 0)
}

function Test-Blocked([string] $Address, [string[]] $Ranges) {
    foreach ($range in $Ranges -notmatch ':') {
        $from, $to = $range -split '-'
        if ((ConvertTo-Number $from) -le (ConvertTo-Number $Address) -and (ConvertTo-Number $Address) -le (ConvertTo-Number $to)) { return $true }
    }
    $false
}

function Confirm-RemoteDesktopUntouched($Run) {
    Confirm-Equal 0 $Run.Code $Run.Text
    Confirm-NotCalled 'NetFirewall|^tailscale'
    Confirm-Text $Run.Text 'UWAGA.*zdalny pulpit'
}

Test 'without administrator rights nothing is changed' {
    New-Computer @{ Elevated = $false }
    $run = Invoke-Script harden.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'administrator'
    Confirm-NotCalled '.'
}

Test 'the computer never falls asleep' {
    New-Computer
    Confirm-Equal 0 (Invoke-Script harden.ps1).Code
    foreach ($name in 'standby-timeout-ac', 'standby-timeout-dc', 'hibernate-timeout-ac', 'hibernate-timeout-dc') {
        Confirm-Called "^powercfg /change $name 0$"
    }
}

Test 'the clock is corrected at least every 1024 seconds, also outside a domain' {
    New-Computer
    Invoke-Script harden.ps1 | Out-Null
    $key = [regex]::Escape('HKLM\SYSTEM\CurrentControlSet\Services\W32Time\Config')
    Confirm-Called "^reg add $key /v MaxPollInterval /t REG_DWORD /d 10 /f$"
    Confirm-Called "^reg add $key /v MinPollInterval /t REG_DWORD /d 6 /f$"
    Confirm-Order @(
        '^sc triggerinfo w32time start/networkon stop/networkoff$'
        '^Set-Service W32Time Automatic$'
        '^Start-Service W32Time$'
        '^w32tm /config /manualpeerlist:.*pool\.ntp\.org,0x8 .*/syncfromflags:manual /update$'
        '^w32tm /resync$'
    )
}

Test 'a time server that does not answer at the moment is no failure' {
    New-Computer @{ Failing = @('^w32tm /resync') }
    $run = Invoke-Script harden.ps1
    Confirm-Equal 0 $run.Code $run.Text
    Confirm-Called '^reg add .*WindowsUpdate'
}

Test 'updates wait for the owner, in the way each kind of Windows knows' {
    foreach ($case in @(3, 7), @(2, 7), @(1, 2)) {
        New-Computer @{ ProductType = $case[0] }
        Invoke-Script harden.ps1 | Out-Null
        $key = [regex]::Escape('HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU')
        Confirm-Called "^reg add $key /v AUOptions /t REG_DWORD /d $($case[1]) /f$"
        Confirm-Called "^reg add $key /v NoAutoRebootWithLoggedOnUsers /t REG_DWORD /d 1 /f$"
        Confirm-Called "^reg add $key /v NoAutoUpdate /t REG_DWORD /d 0 /f$"
    }
}

Test 'nothing waits for a click, ends the session or lets the password expire' {
    New-Computer
    Invoke-Script harden.ps1 | Out-Null
    Confirm-Called '^reg add HKLM\\SOFTWARE\\Microsoft\\Windows\\Windows Error Reporting /v DontShowUI /t REG_DWORD /d 1 /f$'
    Confirm-Called '^reg add HKLM\\SOFTWARE\\Policies\\Microsoft\\Windows NT\\Terminal Services /v MaxDisconnectionTime /t REG_DWORD /d 0 /f$'
    Confirm-Called '^net accounts /maxpwage:unlimited$'
}

Test 'without a working Tailscale the remote desktop stays as it is' {
    foreach ($status in $null, 'broken', (New-TailscaleStatus 'Stopped'), (New-TailscaleStatus 'NeedsLogin')) {
        New-Computer @{ Tailscale = $status }
        Confirm-RemoteDesktopUntouched (Invoke-Script harden.ps1)
    }
}

Test 'an owner who is connected around Tailscale is not cut off' {
    foreach ($address in '203.0.113.7', '192.168.1.5', '100.63.255.255', '100.128.0.1', '10.100.64.1', 'fd7a:115c:a1e0::2') {
        New-Computer @{ Tailscale = New-TailscaleStatus; Connections = @($address) }
        $run = Invoke-Script harden.ps1
        Confirm-RemoteDesktopUntouched $run
        Confirm-Text $run.Text '100\.101\.102\.103'
    }
}

Test 'through Tailscale the door to everybody else is closed' {
    # strangers knock at the port of a public server all the time, which must not prevent the lock
    foreach ($connections in @('100.64.0.1'), @('100.127.255.254', '203.0.113.7', '198.51.100.9'), @()) {
        New-Computer @{ Tailscale = New-TailscaleStatus; Connections = $connections }
        $run = Invoke-Script harden.ps1
        Confirm-Equal 0 $run.Code $run.Text
        foreach ($protocol in 'TCP', 'UDP') {
            $rules = @($FakeWorld.Firewall.Values | Where-Object { $_.Protocol -eq $protocol })
            $allow = @($rules | Where-Object { $_.Action -eq 'Allow' })
            $block = @($rules | Where-Object { $_.Action -eq 'Block' })
            Confirm-Equal @(1, 1) @($allow.Count, $block.Count) "rules for $protocol"
            foreach ($rule in $rules) { Confirm-Equal @(3389, 'Inbound') @($rule.LocalPort, $rule.Direction) }
            Confirm-Equal '100.64.0.0/10' $allow[0].RemoteAddress
            foreach ($address in '0.0.0.1', '10.0.0.1', '100.63.255.255', '100.128.0.0', '203.0.113.7', '255.255.255.254') {
                Confirm-True (Test-Blocked $address $block[0].RemoteAddress) "$address is blocked"
            }
            foreach ($address in '100.64.0.0', '100.101.102.103', '100.127.255.255') {
                Confirm-True (-not (Test-Blocked $address $block[0].RemoteAddress)) "$address is not blocked"
            }
            # Windows refuses a range that contains :: or ::1
            Confirm-Equal '::2-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff' ($block[0].RemoteAddress -match ':')
        }
    }
}

Test 'the way through Tailscale is made safe before the other one is closed' {
    New-Computer @{ Tailscale = New-TailscaleStatus }
    Invoke-Script harden.ps1 | Out-Null
    Confirm-Order '^tailscale set --unattended$', 'New-NetFirewallRule .*Allow', 'New-NetFirewallRule .*Block', '^Set-NetFirewallProfile True all=True$'
}

Test 'a Tailscale that cannot run without a user closes nothing' {
    New-Computer @{ Tailscale = New-TailscaleStatus; Failing = @('^tailscale set') }
    Confirm-Equal 1 (Invoke-Script harden.ps1).Code
    Confirm-NotCalled 'NetFirewall'
}

Test 'another port of the remote desktop is respected' {
    New-Computer @{ Tailscale = New-TailscaleStatus; RdpPort = 33890 }
    Invoke-Script harden.ps1 | Out-Null
    Confirm-Equal @(33890) @($FakeWorld.Firewall.Values.LocalPort | Select-Object -Unique)
}

Test 'running it again changes nothing in the result' {
    New-Computer @{ Tailscale = New-TailscaleStatus }
    Invoke-Script harden.ps1 | Out-Null
    $first = $FakeWorld.Firewall.Values | Sort-Object Name | ConvertTo-Json
    $FakeWorld.RdpPort = 3390
    Confirm-Equal 0 (Invoke-Script harden.ps1).Code
    $FakeWorld.RdpPort = 3389
    $run = Invoke-Script harden.ps1
    Confirm-Equal 0 $run.Code $run.Text
    Confirm-Equal $first ($FakeWorld.Firewall.Values | Sort-Object Name | ConvertTo-Json) 'rules'
}

Test 'a firewall that refuses is noticed' {
    foreach ($command in 'New-NetFirewallRule', 'Set-NetFirewallProfile') {
        New-Computer @{ Tailscale = New-TailscaleStatus; Failing = @($command) }
        $run = Invoke-Script harden.ps1
        Confirm-Equal 1 $run.Code "$command refused"
        Confirm-Text $run.Text 'BLAD'
    }
}

Test 'a key of Tailscale that will expire is announced with its date' {
    New-Computer @{ Tailscale = New-TailscaleStatus 'Running' '2027-06-20T12:00:00Z' }
    $run = Invoke-Script harden.ps1
    Confirm-Equal 0 $run.Code $run.Text
    Confirm-Text $run.Text '2027-06-20'

    New-Computer @{ Tailscale = New-TailscaleStatus }
    Confirm-True ((Invoke-Script harden.ps1).Text -notmatch 'klucz tego komputera') 'no warning without an expiry'
}

Test 'the first failure ends the script before the remote desktop is touched' {
    New-Computer @{ Tailscale = New-TailscaleStatus; Failing = @('^powercfg') }
    $run = Invoke-Script harden.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'powercfg'
    Confirm-NotCalled '^reg|NetFirewall|^tailscale'
}

Test 'a rehearsal hardens nothing, and needs no administrator' {
    foreach ($elevated in $true, $false) {
        New-Computer @{ Tailscale = New-TailscaleStatus; Elevated = $elevated }
        $run = Invoke-Script harden.ps1 @{ WhatIf = $true }
        Confirm-Equal 0 $run.Code $run.Text
        Confirm-NotCalled '.'
    }
    New-Computer
    Confirm-True ((Invoke-Script harden.ps1 @{ WhatIf = $true }).Text -notmatch 'gotowe') 'nothing is called ready'
    Confirm-Text (Invoke-Script harden.ps1).Text 'Pozostale ustawienia sa gotowe'
}
