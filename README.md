# AdGuardify

Set up free public AdGuard DNS for a Windows PC or follow the router guide to enable DNS ad blocking for devices on your home network. AdGuardify is an independent project.

## Windows quick start

Download or clone this repository and open PowerShell in the project folder. Windows PowerShell 5.1 or PowerShell 7 on Windows can run the script.

```powershell
.\AdGuardify.ps1
```

The read-only check shows active interfaces, their reported DNS servers, and the results of a normal DNS lookup and three advertising domain lookups. The DNS table distinguishes these sources:

- **Static on PC** means Windows has a per-adapter manual DNS setting for that IP family.
- **Automatic** means Windows reports DNS servers without a manual override for that family. IPv6 automatic DNS can come from router advertisements or DHCPv6.
- **DHCP lease** lists the IPv4 DNS servers recorded in the adapter's DHCP lease, alongside the DHCP server's address. This is useful even if the PC overrides those servers. A DHCP lease listing public AdGuard DNS shows what the DHCP server supplied to this adapter. If the lease only lists your router's address, check the router's forwarding settings to identify its upstream resolver.

The profile column recognizes AdGuard's public DNS addresses. Look for a successful `example.com` lookup and `Blocked (0.0.0.0)` on the advertising domains. A timeout or lookup error is inconclusive. These probes test Windows DNS on this PC. They cannot show which resolver answered each query or what another device, browser, or VPN uses.

If you want to change the PC's DNS, pick the index of the active Ethernet or Wi-Fi adapter from the output. In PowerShell opened as Administrator, replace `12` with that index:

```powershell
.\AdGuardify.ps1 -InterfaceIndex 12 -Profile Default -WhatIf
.\AdGuardify.ps1 -InterfaceIndex 12 -Profile Default
.\AdGuardify.ps1
```

Use `-Profile Family` for AdGuard's public Family Protection DNS, which adds adult content filtering and SafeSearch. The script sets static DNS for enabled IPv4 and IPv6 bindings on the selected adapter. A Wi-Fi adapter can use the new DNS on other Wi-Fi networks, including networks that require their own DNS for sign-in or internal names. If you rely on local DNS or split DNS, verify that those names still resolve.

Each change saves the previous static or automatic DNS configuration in `%LOCALAPPDATA%\AdGuardify\backups`. To undo a change, use the path printed by that run:

```powershell
.\AdGuardify.ps1 -RestoreFrom 'C:\path\from\output.json' -WhatIf
.\AdGuardify.ps1 -RestoreFrom 'C:\path\from\output.json'
```

If you already use AdGuard DNS through your router, start with the read-only check. Use the setup command if you want the PC to use that profile directly.

Run `.\AdGuardify.ps1 -Verify | Format-Table -AutoSize -Wrap` for probes through the Windows resolver and direct probes of reported DNS addresses, DHCP lease offers, and active default gateways. `AdTest` is `Blocked` when all three ad domains are blocked, `Resolved` when all three resolve, `Partial` when some resolve and the rest are blocked or inconclusive, and `Inconclusive` when the remaining results cannot establish blocking. The Google SafeSearch alias is evidence of SafeSearch on the tested DNS path. A gateway may route traffic without answering DNS.

To include a router DNS address hidden by a static override, pass it explicitly. Replace the example link-local address and the adapter index after `%` with the values for your network:

```powershell
.\AdGuardify.ps1 -Verify -DnsServer '192.168.1.1', 'fe80::1%18' | Format-Table -AutoSize -Wrap
```

Use a client configured for automatic DNS to verify what devices actually use after a router change. Direct probes tell you how the queried resolver responded. If the public IPv6 resolvers show `Network unreachable`, check the router's local IPv6 DNS separately. A link-local router resolver can still answer and forward queries over IPv4.

Apply and restore show the saved and proposed DNS settings for each family that would change. Reapplying the same settings skips the write and backup.

## Home network

Use the [router guide](docs/router.md) to configure multiple devices. It includes [tested steps for the Telemach BiH ZTE ZXHN F6600P](docs/router.md#zte-zxhn-f6600p-telemach-bih), the SSH tool for OpenWrt and MikroTik RouterOS, and manual setup for other routers.

DNS filtering works at the domain level. Ads served from the same domain as the content may still load. Devices, VPNs, or browsers that select another resolver may use different filtering rules. AdGuardify uses the public resolver addresses and leaves encrypted DNS configuration to Windows or the router.

See [AdGuard's public DNS profiles](https://adguard-dns.io/en/public-dns.html) and the [Windows DNS commands](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/netsh-interface).
