$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot '..\AdGuardify.ps1'

function Get-NetAdapter {
    [pscustomobject] @{ Name = 'Test Wi-Fi'; ifIndex = 18; Status = 'Up'; InterfaceGuid = '{00000000-0000-0000-0000-000000000000}' }
}

function Get-DnsClientServerAddress([uint32] $InterfaceIndex) {
    [pscustomobject] @{ AddressFamily = 23; ServerAddresses = @('fe80::1') }
}

function Get-NetRoute {
    [CmdletBinding()]
    param([string[]] $DestinationPrefix)

    [pscustomobject] @{ NextHop = '192.168.1.1'; InterfaceIndex = 18; InterfaceAlias = 'Test Wi-Fi' }
}

function Resolve-DnsName([string] $Name, [string] $Server, [string] $Type, [switch] $DnsOnly, [switch] $NoHostsFile, [switch] $QuickTimeout) {
    $answer = '192.0.2.1'
    if ($Name -notin @('example.com', 'www.google.com')) {
        switch ($Server) {
            '192.168.1.1' {
                if ($Name -ne 'pagead2.googlesyndication.com') { $answer = '0.0.0.0' }
            }
            'fe80::1%18' { $answer = '0.0.0.0' }
            'fe80::1%19' {
                if ($Name -eq 'pagead2.googlesyndication.com') { throw 'Simulated lookup failure' }
                $answer = '0.0.0.0'
            }
        }
    }
    [pscustomobject] @{ Type = 'A'; IPAddress = $answer }
}

$result = @(& $script -Verify -DnsServer 'fe80::1%18', 'fe80::1%19')
$expected = @{ Windows = 'Resolved'; '192.168.1.1' = 'Partial'; 'fe80::1%18' = 'Blocked'; 'fe80::1%19' = 'Inconclusive' }
foreach ($address in $expected.Keys) {
    $row = @($result | Where-Object Resolver -eq $address)
    if ($row.Count -ne 1 -or $row[0].AdTest -ne $expected[$address]) {
        throw "Expected one $($expected[$address]) result for $address."
    }
}
$shared = $result | Where-Object Resolver -eq 'fe80::1%18'
if ($shared.Source -notlike '*Automatic*' -or $shared.Source -notlike '*Explicit DNS server*') {
    throw 'Expected the scoped link-local address to appear once with both sources.'
}

try {
    & $script -Verify -DnsServer 'fe80::1'
    throw 'Accepted a link-local address without an interface index.'
} catch {
    if ($_.Exception.Message -notlike 'Include the adapter index*') { throw }
}
