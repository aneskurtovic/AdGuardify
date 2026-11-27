$ErrorActionPreference = 'Stop'

if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted') {
    throw 'This test changes DNS and is intended for a disposable GitHub-hosted runner.'
}

& (Join-Path $PSScriptRoot 'DnsVerify.ps1')

$script = Join-Path $PSScriptRoot '..\AdGuardify.ps1'
$routedIndexes = @(Get-NetRoute -DestinationPrefix '0.0.0.0/0').InterfaceIndex
$adapter = Get-NetAdapter -Physical | Where-Object {
    $_.Status -eq 'Up' -and $_.ifIndex -in $routedIndexes
} | Select-Object -First 1
if (-not $adapter) { throw 'The runner has no connected hardware adapter with an IPv4 gateway.' }

$index = $adapter.ifIndex
$key = "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\$($adapter.InterfaceGuid)"
$lease = Get-ItemProperty -LiteralPath $key
if ($lease.EnableDHCP -ne 1 -or -not $lease.DhcpNameServer -or ([string] $lease.NameServer).Trim([char] 0)) {
    throw 'The runner adapter must start with DNS from an IPv4 DHCP lease.'
}

function Get-ServerList([int] $Family) {
    (Get-DnsClientServerAddress -InterfaceIndex $index -AddressFamily $Family).ServerAddresses -join ','
}

function Assert-Servers([int] $Family, [string] $Expected) {
    $actual = Get-ServerList $Family
    if ($actual -ne $Expected) {
        throw "Expected DNS '$Expected' for address family $Family. Windows reports '$actual'."
    }
}

$ipv6 = @(Get-NetAdapterBinding -Name $adapter.Name -ComponentID ms_tcpip6 |
    Where-Object { $_.Name -eq $adapter.Name -and $_.Enabled }).Count -gt 0
if (-not $ipv6) { throw 'The runner adapter must have IPv6 enabled.' }

$initial4 = Get-ServerList 2
$initial6 = Get-ServerList 23
if (-not $initial4) { throw 'The runner has no initial IPv4 DNS servers.' }

$originalAppData = $env:LOCALAPPDATA
$env:LOCALAPPDATA = Join-Path $env:RUNNER_TEMP "AdGuardify-$([guid]::NewGuid())"
$directory = Join-Path $env:LOCALAPPDATA 'AdGuardify\backups'
$originalBackup = $null
try {
    & $script -InterfaceIndex $index -Profile Default
    $originalBackup = (Get-ChildItem -LiteralPath $directory -Filter '*.json').FullName
    Assert-Servers 2 '94.140.14.14,94.140.15.15'
    Assert-Servers 23 '2a10:50c0::ad1:ff,2a10:50c0::ad2:ff'
    Write-Host 'Applied Default over automatic DNS.'

    & $script -InterfaceIndex $index -Profile Default
    if (@(Get-ChildItem -LiteralPath $directory -Filter '*.json').Count -ne 1) {
        throw 'Reapplying a matching profile created an unnecessary backup.'
    }

    function netsh.exe {
        if ($args[1] -eq 'ipv6' -and $args -contains 'address=2a10:50c0::bad1:ff') {
            Assert-Servers 2 '94.140.14.15,94.140.15.16'
            throw 'Injected second-family write failure.'
        }
        & "$env:SystemRoot\System32\netsh.exe" @args
    }
    try {
        & $script -InterfaceIndex $index -Profile Family
        throw 'Expected an injected write failure.'
    } catch {
        if ($_.Exception.Message -ne 'Injected second-family write failure.') { throw }
    } finally {
        Remove-Item Function:\netsh.exe
    }
    Assert-Servers 2 '94.140.14.14,94.140.15.15'
    Assert-Servers 23 '2a10:50c0::ad1:ff,2a10:50c0::ad2:ff'
    Write-Host 'Rolled back IPv4 after a simulated IPv6 write failure.'

    $existingBackups = @(Get-ChildItem -LiteralPath $directory -Filter '*.json').FullName
    & $script -InterfaceIndex $index -Profile Family
    $staticBackup = (Get-ChildItem -LiteralPath $directory -Filter '*.json' |
        Where-Object FullName -notin $existingBackups).FullName
    Assert-Servers 2 '94.140.14.15,94.140.15.16'
    Assert-Servers 23 '2a10:50c0::bad1:ff,2a10:50c0::bad2:ff'
    Write-Host 'Applied Family over static DNS.'

    & $script -RestoreFrom $staticBackup
    Assert-Servers 2 '94.140.14.14,94.140.15.15'
    Assert-Servers 23 '2a10:50c0::ad1:ff,2a10:50c0::ad2:ff'
    Write-Host 'Restored the previous static DNS profile.'
} finally {
    try {
        if ($originalBackup) {
            & $script -RestoreFrom $originalBackup
            Assert-Servers 2 $initial4
            Assert-Servers 23 $initial6
            if (([string] (Get-ItemProperty -LiteralPath $key).NameServer).Trim([char] 0)) {
                throw 'The original DNS servers were restored but IPv4 DNS is still static.'
            }
            Write-Host 'Restored automatic IPv4 DNS and the original IPv6 DNS.'
        }
    } finally {
        $env:LOCALAPPDATA = $originalAppData
    }
}
