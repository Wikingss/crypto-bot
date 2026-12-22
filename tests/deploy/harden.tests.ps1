# harden.ps1: a Windows that runs for months without a person, and a remote desktop that the internet
# cannot reach. Its worst possible mistake is to lock out the owner.

function New-TailscaleStatus([string] $State = 'Running', [string] $KeyExpiry = '') {
    $self = [ordered]@{ HostName = 'serwer'; TailscaleIPs = @('100.101.102.103', 'fd7a:115c:a1e0::1'); Online = $true }
    if ($KeyExpiry) { $self.KeyExpiry = $KeyExpiry }
    @{ Version = '1.106.7'; BackendState = $State; Self = $self; Peer = $null } | ConvertTo-Json -Depth 4
}

$FromHome = '100.64.0.1 -> 100.101.102.103'  # the computer of the owner, through Tailscale, to this one

function New-Server([hashtable] $Changes = @{}) {
    <# Tailscale works, and the owner sits at the other end of it. #>
    $world = @{ Tailscale = New-TailscaleStatus; Connections = @($FromHome) }
    foreach ($key in $Changes.Keys) { $world[$key] = $Changes[$key] }
    New-Computer $world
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
    Confirm-Text $Run.Text 'UWAGA: zdalny pulpit NIE jest zamkniety przed internetem'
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
        New-Server @{ Tailscale = $status }
        Confirm-RemoteDesktopUntouched (Invoke-Script harden.ps1)
    }
}

Test 'nothing is closed until somebody has come in by the way that stays open' {
    foreach ($connections in
        @(),  # at the console of the provider, or a question to Windows that failed
        @('203.0.113.7 -> 198.51.100.2'), @('192.168.1.5 -> 192.168.1.2'),
        @('100.64.0.9 -> 100.64.0.2'),  # some providers use these addresses in networks of their own
        @('100.63.255.255 -> 100.101.102.103'), @('100.128.0.1 -> 100.101.102.103'), @('10.100.64.1 -> 100.101.102.103'),
        @('fd7a:115c:a1e0::2 -> fd7a:115c:a1e0::1')  # through Tailscale, but by the addresses that will be closed
    ) {
        foreach ($force in $false, $true) {
            New-Server @{ Connections = $connections }
            $run = Invoke-Script harden.ps1 @{ Force = $force }
            Confirm-RemoteDesktopUntouched $run
            Confirm-Text $run.Text 'Polacz sie.* 100\.101\.102\.103'
        }
    }
}

Test 'a way in that will close by itself on a known day is not made the only one' {
    New-Server @{ Tailscale = New-TailscaleStatus 'Running' '2027-06-20T12:00:00Z' }
    $run = Invoke-Script harden.ps1 @{ Force = $true }
    Confirm-RemoteDesktopUntouched $run
    Confirm-Text $run.Text '2027-06-20[\s\S]*https://login\.tailscale\.com/admin/machines.*Disable key expiry'
}

Test 'through Tailscale the door to everybody else is closed' {
    # strangers knock at the port of a public server all the time, which must not prevent the lock
    foreach ($connections in @($FromHome), @('203.0.113.7 -> 198.51.100.2', '100.127.255.254 -> 100.101.102.103')) {
        New-Server @{ Connections = $connections }
        $run = Invoke-Script harden.ps1
        Confirm-Equal 0 $run.Code $run.Text
        Confirm-Text $run.Text 'GOTOWE. Zdalny pulpit.*100\.101\.102\.103'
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

Test 'the way through Tailscale is made safe before the other one is closed, and tried afterwards' {
    New-Server
    Invoke-Script harden.ps1 | Out-Null
    Confirm-Order @(
        '^tailscale set --unattended$', 'New-NetFirewallRule .*Allow', 'New-NetFirewallRule .*Block'
        '^Set-NetFirewallProfile Domain Private Public True$'
        '^choice /c TN /t 120 /d N /m '  # nobody there counts as N
    )
}

Test 'a door that has shut out its owner opens again by itself' {
    New-Server @{ Key = ''; Profiles = @{ Domain = 'True'; Private = 'False'; Public = 'False' } }
    $run = Invoke-Script harden.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'znowu otwarty[\s\S]*BLAD[\s\S]*Nikt nie nacisnal T'
    Confirm-True ($run.Text -notmatch 'GOTOWE') 'no success is announced'
    Confirm-Equal 0 $FakeWorld.Firewall.Count 'rules that are left'
    # a rule that nobody remembers may count again as soon as the firewall is switched on
    Confirm-Equal @('True', 'False', 'False') @($FakeWorld.Profiles.Domain, $FakeWorld.Profiles.Private, $FakeWorld.Profiles.Public) 'firewall'
}

Test 'without a person at the keyboard the owner may vouch for the connection' {
    New-Server @{ Key = '' }
    $run = Invoke-Script harden.ps1 @{ Force = $true }
    Confirm-Equal 0 $run.Code $run.Text
    Confirm-Equal 4 $FakeWorld.Firewall.Count 'rules'
    Confirm-NotCalled '^choice'
}

Test 'a script that is interrupted while the door is tried opens it again' {
    New-Server @{ Profiles = @{ Domain = 'True'; Private = 'True'; Public = 'False' } }
    Confirm-Text (Stop-ScriptAt '^choice' harden.ps1) 'znowu otwarty'
    Confirm-Equal 0 $FakeWorld.Firewall.Count 'rules that are left'
    Confirm-Equal 'False' $FakeWorld.Profiles.Public 'the firewall that was off'
}

Test 'when even opening fails, the owner is told how to get in and what to type' {
    New-Server @{ Key = ''; Failing = @('Remove-NetFirewallRule') }
    $run = Invoke-Script harden.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'Remove-NetFirewallRule -Group Desk'
    Confirm-True ($run.Text -notmatch 'znowu otwarty') 'no false comfort'
}

Test 'a door that an earlier run has closed is not called open' {
    New-Server
    Invoke-Script harden.ps1 | Out-Null
    $rules = $FakeWorld.Firewall.Values | Sort-Object Name | ConvertTo-Json
    foreach ($changes in @{ Connections = @() }, @{ Tailscale = New-TailscaleStatus 'Running' '2027-06-20T12:00:00Z' }) {
        foreach ($key in $changes.Keys) { $FakeWorld[$key] = $changes[$key] }
        $run = Invoke-Script harden.ps1
        Confirm-Equal 0 $run.Code $run.Text
        Confirm-Text $run.Text 'UWAGA: zdalny pulpit jest juz zamkniety'
        Confirm-True ($run.Text -notmatch 'NIE jest zamkniety') 'no false alarm'
        Confirm-Equal $rules ($FakeWorld.Firewall.Values | Sort-Object Name | ConvertTo-Json) 'rules'
    }
}

Test 'a door that no longer keeps anybody out is not called closed' {
    $changes = @{
        'another port' = { $FakeWorld.RdpPort = 3390 }
        'the firewall switched off' = { $FakeWorld.Profiles.Public = 'False' }
        'the rule switched off' = { $FakeWorld.Firewall['Desk-RDP-Block-TCP'].Enabled = 'False' }
        'the rule removed' = { $FakeWorld.Firewall.Remove('Desk-RDP-Block-TCP') }
        'a group policy' = { $FakeWorld.Policy = @{ AllowLocalFirewallRules = 'False' } }
    }
    foreach ($change in $changes.Keys) {
        New-Server
        Invoke-Script harden.ps1 | Out-Null
        & $changes[$change]
        $FakeWorld.Connections = @()
        $text = (Invoke-Script harden.ps1).Text
        Confirm-True ($text -match 'UWAGA: zdalny pulpit NIE jest zamkniety') "after this change it is open: $change"

        # and it has to be tried again
        $FakeWorld.Connections = @($FromHome)
        $FakeWorld.Key = ''
        Confirm-Equal 1 (Invoke-Script harden.ps1).Code $change
        Confirm-Equal 0 $FakeWorld.Firewall.Count 'rules that are left'
    }
}

Test 'a door that was closed already does not open because nobody presses a key' {
    New-Server
    Invoke-Script harden.ps1 | Out-Null
    $FakeCalls.Clear()
    $FakeWorld.Key = ''
    $run = Invoke-Script harden.ps1  # months later, for instance to repair the clock
    Confirm-Equal 0 $run.Code $run.Text
    Confirm-Text $run.Text 'GOTOWE. Zdalny pulpit'
    Confirm-Equal 4 $FakeWorld.Firewall.Count 'rules'
    Confirm-NotCalled '^choice'  # whoever is here has come in although it was closed
}

Test 'a Tailscale that cannot run without a user closes nothing' {
    New-Server @{ Failing = @('^tailscale set') }
    Confirm-Equal 1 (Invoke-Script harden.ps1).Code
    Confirm-NotCalled 'NetFirewall'
}

Test 'another port of the remote desktop is respected' {
    New-Server @{ RdpPort = 33890 }
    Invoke-Script harden.ps1 | Out-Null
    Confirm-Equal @(33890) @($FakeWorld.Firewall.Values.LocalPort | Select-Object -Unique)
}

Test 'running it again changes nothing in the result' {
    New-Server
    Invoke-Script harden.ps1 | Out-Null
    $first = $FakeWorld.Firewall.Values | Sort-Object Name | ConvertTo-Json
    $FakeWorld.RdpPort = 3390
    Confirm-Equal 0 (Invoke-Script harden.ps1).Code
    $FakeWorld.RdpPort = 3389
    $run = Invoke-Script harden.ps1
    Confirm-Equal 0 $run.Code $run.Text
    Confirm-Equal $first ($FakeWorld.Firewall.Values | Sort-Object Name | ConvertTo-Json) 'rules'
}

Test 'a firewall that refuses is noticed, and nothing is left half closed' {
    foreach ($command in 'New-NetFirewallRule', 'Set-NetFirewallProfile') {
        New-Server @{ Failing = @($command) }
        $run = Invoke-Script harden.ps1
        Confirm-Equal 1 $run.Code "$command refused"
        Confirm-Text $run.Text 'BLAD[\s\S]*Odmowa dostepu'
        Confirm-Equal 0 $FakeWorld.Firewall.Count 'rules that are left'
    }
}

Test 'a door that a group policy keeps open is not called closed' {
    # such a policy wins over everything that is set on the computer itself, and nothing reports an error
    foreach ($name in 'Enabled', 'AllowLocalFirewallRules', 'AllowInboundRules') {
        New-Server @{ Policy = @{ $name = 'False' } }
        $run = Invoke-Script harden.ps1 @{ Force = $true }
        Confirm-Equal 1 $run.Code "$name is off"
        Confirm-Text $run.Text 'zasady grupy'
        Confirm-True ($run.Text -notmatch 'GOTOWE') 'no success is announced'
        Confirm-Equal 0 $FakeWorld.Firewall.Count 'rules that are left'
    }
}

Test 'the first failure ends the script before the remote desktop is touched' {
    New-Server @{ Failing = @('^powercfg') }
    $run = Invoke-Script harden.ps1
    Confirm-Equal 1 $run.Code
    Confirm-Text $run.Text 'powercfg'
    Confirm-NotCalled '^reg|NetFirewall|^tailscale'
}

Test 'a rehearsal hardens nothing, and needs no administrator' {
    foreach ($elevated in $true, $false) {
        New-Server @{ Elevated = $elevated }
        $run = Invoke-Script harden.ps1 @{ WhatIf = $true }
        Confirm-Equal 0 $run.Code $run.Text
        Confirm-NotCalled '.'
    }
    New-Computer
    Confirm-True ((Invoke-Script harden.ps1 @{ WhatIf = $true }).Text -notmatch 'gotowe') 'nothing is called ready'
    Confirm-Text (Invoke-Script harden.ps1).Text 'Pozostale ustawienia sa gotowe'
}
