#Requires -Version 5.1
[CmdletBinding(SupportsShouldProcess, DefaultParameterSetName = 'Check')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Apply')]
    [ValidateSet('Default', 'Family')]
    [string] $Profile,

    [Parameter(Mandatory, ParameterSetName = 'Apply')]
    [uint32] $InterfaceIndex,

    [Parameter(Mandatory, ParameterSetName = 'Restore')]
    [string] $RestoreFrom,

    [Parameter(ParameterSetName = 'Check')]
    [switch] $Verify,

    [Parameter(ParameterSetName = 'Check')]
    [ipaddress[]] $DnsServer
)

$ErrorActionPreference = 'Stop'
$profiles = @{
    Default = @{ ipv4 = @('94.140.14.14', '94.140.15.15'); ipv6 = @('2a10:50c0::ad1:ff', '2a10:50c0::ad2:ff') }
    Family  = @{ ipv4 = @('94.140.14.15', '94.140.15.16'); ipv6 = @('2a10:50c0::bad1:ff', '2a10:50c0::bad2:ff') }
}
$stacks = @{ ipv4 = 'Tcpip'; ipv6 = 'Tcpip6' }
$families = @{ ipv4 = 'InterNetwork'; ipv6 = 'InterNetworkV6' }
$adDomains = 'doubleclick.net', 'googleadservices.com', 'pagead2.googlesyndication.com'

if ($DnsServer -and -not $Verify) { throw 'Use -DnsServer with -Verify.' }
foreach ($server in $DnsServer) {
    if ($server.IsIPv6LinkLocal -and $server.ScopeId -eq 0) {
        throw 'Include the adapter index with an IPv6 link-local DNS address, for example fe80::1%18.'
    }
}

function Get-DnsState($Adapter, [string] $Family) {
    $key = "HKLM:\SYSTEM\CurrentControlSet\Services\$($stacks[$Family])\Parameters\Interfaces\$($Adapter.InterfaceGuid)"
    $configured = if (Test-Path -LiteralPath $key) {
        (Get-ItemProperty -LiteralPath $key).NameServer
    }
    $addresses = @(([string] $configured -split '[,\s\x00]+') | Where-Object { $_ })
    [pscustomobject] @{ Family = $Family; Addresses = $addresses }
}

function Get-DnsProfile([string[]] $Addresses, [string] $Family) {
    if ($Addresses.Count -eq 0) { return '-' }
    foreach ($name in 'Default', 'Family') {
        $expected = $profiles[$name][$Family]
        if (@($Addresses | Where-Object { $_ -notin $expected }).Count -eq 0) {
            return "AdGuard $name"
        }
    }
    if (@($Addresses | Where-Object { $_ -in ($profiles.Default[$Family] + $profiles.Family[$Family]) }).Count -gt 0) {
        return 'Mixed DNS'
    }
    return 'Other'
}

function Format-DnsServer([ipaddress] $Address, [uint32] $InterfaceIndex) {
    if ($Address.IsIPv6LinkLocal -and $Address.ScopeId -eq 0) {
        return "$Address%$InterfaceIndex"
    }
    return $Address.ToString()
}

function Get-DnsConfiguration($Adapter) {
    $servers = Get-DnsClientServerAddress -InterfaceIndex $Adapter.ifIndex
    $ipv4Key = "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\$($Adapter.InterfaceGuid)"
    $lease = if (Test-Path -LiteralPath $ipv4Key) { Get-ItemProperty -LiteralPath $ipv4Key }

    foreach ($family in 'ipv4', 'ipv6') {
        $number = if ($family -eq 'ipv4') { 2 } else { 23 }
        $effective = @(($servers | Where-Object AddressFamily -eq $number).ServerAddresses |
            Where-Object { $_ -and $_ -notin @('fec0:0:0:ffff::1', 'fec0:0:0:ffff::2', 'fec0:0:0:ffff::3') } |
            ForEach-Object { Format-DnsServer $_ $Adapter.ifIndex })
        $static = (Get-DnsState $Adapter $family).Addresses
        $source = if ($static.Count -gt 0) { 'Static on PC' } elseif ($effective.Count -gt 0) { 'Automatic' } else { '-' }

        [pscustomobject] @{
            Adapter = $Adapter.Name
            'IP' = $family
            Source = $source
            'Reported DNS' = ($effective -join ', ')
            Profile = Get-DnsProfile $effective $family
        }
    }

    $offered = @(([string] $lease.DhcpNameServer -split '[,\s\x00]+') | Where-Object { $_ })
    if ($lease.EnableDHCP -eq 1 -and $lease.DhcpServer -and $offered.Count -gt 0) {
        [pscustomobject] @{
            Adapter = $Adapter.Name
            'IP' = 'ipv4'
            Source = "DHCP lease ($($lease.DhcpServer))"
            'Reported DNS' = ($offered -join ', ')
            Profile = Get-DnsProfile $offered 'ipv4'
        }
    }
}

function Confirm-DnsState($State) {
    if ($State.Family -notin @('ipv4', 'ipv6') -or $null -eq $State.Addresses) {
        throw 'Invalid DNS state.'
    }
    foreach ($address in $State.Addresses) {
        $parsed = $null
        if (-not [ipaddress]::TryParse($address, [ref] $parsed) -or
            $parsed.AddressFamily.ToString() -ne $families[$State.Family]) {
            throw "Invalid $($State.Family) address in DNS state."
        }
    }
}

function Format-DnsState($State) {
    if ($State.Addresses.Count -eq 0) { return 'Automatic' }
    return (@($State.Addresses | ForEach-Object { ([ipaddress] $_).ToString() }) -join ', ')
}

function Invoke-Netsh([string[]] $CommandArguments) {
    $output = & netsh.exe @CommandArguments
    if ($LASTEXITCODE -ne 0) {
        throw "Windows rejected the DNS change. $($output -join ' ')"
    }
}

function Set-DnsState($Adapter, $State) {
    $family = $State.Family
    $target = "name=$($Adapter.ifIndex)"
    $addresses = @($State.Addresses)
    if ($addresses.Count -eq 0) {
        Invoke-Netsh @('interface', $family, 'set', 'dnsservers', $target, 'source=dhcp')
    } else {
        Invoke-Netsh @('interface', $family, 'set', 'dnsservers', $target, 'source=static', "address=$($addresses[0])", 'validate=no')
        for ($i = 1; $i -lt $addresses.Count; $i++) {
            Invoke-Netsh @('interface', $family, 'add', 'dnsservers', $target, "address=$($addresses[$i])", "index=$($i + 1)", 'validate=no')
        }
    }

    $actual = Get-DnsState $Adapter $family
    if ((Format-DnsState $State) -ne (Format-DnsState $actual)) {
        throw "Windows did not save the expected $family DNS settings."
    }
}

function Get-DnsProbe([string] $Domain, [string] $Server) {
    $params = @{ Name = $Domain; Type = 'A'; DnsOnly = $true; NoHostsFile = $true; QuickTimeout = $true }
    if ($Server) { $params.Server = $Server }
    try {
        $records = @(Resolve-DnsName @params)
        return [pscustomobject] @{
            Addresses = @($records | Where-Object Type -eq A | ForEach-Object IPAddress)
            Aliases = @($records | Where-Object Type -eq CNAME | ForEach-Object NameHost)
            Error = $null
        }
    } catch {
        return [pscustomobject] @{ Addresses = @(); Aliases = @(); Error = $_.FullyQualifiedErrorId.Split(',')[0] }
    }
}

function Format-DnsProbe($Probe) {
    if ($Probe.Error) { return $Probe.Error }
    if ($Probe.Addresses.Count -eq 0) { return 'No A record' }
    if (@($Probe.Addresses | Where-Object { $_ -ne '0.0.0.0' }).Count -eq 0) { return 'Blocked (0.0.0.0)' }
    return $Probe.Addresses -join ', '
}

function Test-DnsResolver([string] $Server, [string] $Source) {
    $normal = Get-DnsProbe 'example.com' $Server
    $works = @($normal.Addresses | Where-Object { $_ -ne '0.0.0.0' }).Count -gt 0
    $adResult = 'Inconclusive'
    $familyResult = 'Inconclusive'
    if ($works) {
        $blocked = 0
        $resolved = 0
        foreach ($domain in $adDomains) {
            $ad = Get-DnsProbe $domain $Server
            if ((Format-DnsProbe $ad) -eq 'Blocked (0.0.0.0)') { $blocked++ }
            elseif ($ad.Addresses.Count -gt 0) { $resolved++ }
        }
        if ($blocked -eq $adDomains.Count) { $adResult = 'Blocked' }
        elseif ($resolved -eq $adDomains.Count) { $adResult = 'Resolved' }
        elseif ($resolved -gt 0) { $adResult = 'Partial' }
        $google = Get-DnsProbe 'www.google.com' $Server
        if (@($google.Aliases | Where-Object { $_.TrimEnd('.') -eq 'forcesafesearch.google.com' }).Count -gt 0) {
            $familyResult = 'SafeSearch alias observed'
        } elseif ($google.Addresses.Count -gt 0) {
            $familyResult = 'SafeSearch alias absent'
        }
    }
    [pscustomobject] @{
        Resolver = if ($Server) { $Server } else { 'Windows' }
        Control = if ($works) { 'Resolved' } elseif ($normal.Error -eq '10051') { 'Network unreachable' } else { Format-DnsProbe $normal }
        AdTest = $adResult
        FamilyTest = $familyResult
        Source = $Source
    }
}

if ($PSCmdlet.ParameterSetName -eq 'Check') {
    $active = @(Get-NetAdapter | Where-Object Status -eq 'Up')
    $active | Select-Object Name, ifIndex, HardwareInterface | Format-Table -AutoSize | Out-Host
    $configuration = @($active | ForEach-Object { Get-DnsConfiguration $_ })
    $configuration | Format-Table -AutoSize -Wrap | Out-Host
    if ($Verify) {
        $targets = [ordered] @{}
        foreach ($row in $configuration) {
            foreach ($server in ($row.'Reported DNS' -split ', ' | Where-Object { $_ })) {
                $label = "$($row.Adapter): $($row.Source)"
                $targets[$server] = @($targets[$server] | Where-Object { $_ }) + $label
            }
        }
        foreach ($route in (Get-NetRoute -DestinationPrefix '0.0.0.0/0', '::/0' -ErrorAction SilentlyContinue)) {
            if ($route.NextHop -in @('0.0.0.0', '::') -or $route.InterfaceIndex -notin $active.ifIndex) { continue }
            $server = Format-DnsServer $route.NextHop $route.InterfaceIndex
            $targets[$server] = @($targets[$server] | Where-Object { $_ }) + "$($route.InterfaceAlias): gateway"
        }
        foreach ($address in $DnsServer) {
            $server = $address.ToString()
            $targets[$server] = @($targets[$server] | Where-Object { $_ }) + 'Explicit DNS server'
        }
        Test-DnsResolver '' 'System lookup'
        foreach ($target in $targets.GetEnumerator()) {
            Test-DnsResolver $target.Key (($target.Value | Select-Object -Unique) -join '; ')
        }
        return
    }
    foreach ($domain in (@('example.com') + $adDomains)) {
        [pscustomobject] @{ Domain = $domain; Result = Format-DnsProbe (Get-DnsProbe $domain) }
    }
    return
}

$physical = @(Get-NetAdapter -Physical)
if ($PSCmdlet.ParameterSetName -eq 'Apply') {
    $adapter = $physical | Where-Object ifIndex -eq $InterfaceIndex
    if (-not $adapter -or $adapter.Status -ne 'Up') {
        throw 'Choose the index of a connected physical adapter from the read-only check.'
    }

    $bindings = @(Get-NetAdapterBinding -Name $adapter.Name | Where-Object {
        $_.Name -eq $adapter.Name -and $_.Enabled
    })
    $selectedFamilies = @(
        if ($bindings.ComponentID -contains 'ms_tcpip') { 'ipv4' }
        if ($bindings.ComponentID -contains 'ms_tcpip6') { 'ipv6' }
    )
    if ($selectedFamilies.Count -eq 0) {
        throw 'The selected adapter has no enabled IP bindings.'
    }

    $desired = @(foreach ($family in $selectedFamilies) {
        [pscustomobject] @{ Family = $family; Addresses = $profiles[$Profile][$family] }
    })
    $action = "Back up DNS settings and apply the $Profile AdGuard DNS profile"
} else {
    $backup = Get-Content -LiteralPath $RestoreFrom -Raw | ConvertFrom-Json
    if ($backup.Version -ne 1 -or -not $backup.AdapterGuid -or -not $backup.Dns) {
        throw 'Expected an AdGuardify DNS backup.'
    }
    $adapter = $physical | Where-Object { [string] $_.InterfaceGuid -eq $backup.AdapterGuid }
    if (-not $adapter) {
        throw 'The physical adapter from the backup was not found on this computer.'
    }
    $desired = @($backup.Dns)
    if ($desired.Count -gt 2 -or @($desired.Family | Select-Object -Unique).Count -ne $desired.Count) {
        throw 'Invalid DNS address families in backup.'
    }
    $action = 'Back up current DNS settings and restore the saved settings'
}

foreach ($state in $desired) { Confirm-DnsState $state }
$previous = @(foreach ($state in $desired) { Get-DnsState $adapter $state.Family })
foreach ($state in $previous) { Confirm-DnsState $state }
$changes = @(for ($i = 0; $i -lt $desired.Count; $i++) {
    $before = Format-DnsState $previous[$i]
    $after = Format-DnsState $desired[$i]
    if ($before -ne $after) {
        Write-Host "$($desired[$i].Family): $before -> $after"
        $i
    }
})
if ($changes.Count -eq 0) {
    Write-Host "DNS settings already match on $($adapter.Name)."
    return
}
if (-not $PSCmdlet.ShouldProcess("$($adapter.Name) (index $($adapter.ifIndex))", $action)) { return }

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Open PowerShell as Administrator to apply or restore DNS settings.'
}

$backupDir = Join-Path $env:LOCALAPPDATA 'AdGuardify\backups'
New-Item -ItemType Directory -Path $backupDir -Force | Out-Null
$backupPath = Join-Path $backupDir "$([guid]::NewGuid()).json"
[pscustomobject] @{ Version = 1; AdapterGuid = [string] $adapter.InterfaceGuid; Dns = $previous } |
    ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $backupPath -Encoding UTF8
Write-Host "DNS backup saved to $backupPath"

$attempted = [System.Collections.Generic.List[object]]::new()
try {
    foreach ($i in $changes) {
        $attempted.Add($previous[$i])
        Set-DnsState $adapter $desired[$i]
    }
} catch {
    $changeError = $_
    foreach ($state in $attempted) {
        try { Set-DnsState $adapter $state }
        catch { Write-Warning "Could not roll back $($state.Family). Restore from $backupPath. $_" }
    }
    throw $changeError
}

Write-Host 'DNS settings saved. Run .\AdGuardify.ps1 to check Windows DNS resolution.'
