# Set up AdGuard DNS on your router

1. Open your router's administration page using its app or the network's default gateway address. Save the current DNS settings or export the router configuration if your router offers that option.
2. Pick one profile. Use the same profile for both address families.

   | Profile | IPv4 | IPv6 |
   | --- | --- | --- |
   | Default | `94.140.14.14`, `94.140.15.15` | `2a10:50c0::ad1:ff`, `2a10:50c0::ad2:ff` |
   | Family Protection | `94.140.14.15`, `94.140.15.16` | `2a10:50c0::bad1:ff`, `2a10:50c0::bad2:ff` |

3. If the router allows you to set **LAN / DHCP DNS**, enter both IPv4 addresses there so clients receive them automatically. On networks that use local DNS for internal hostnames, keep distributing the local resolver and configure it to forward public lookups to the chosen AdGuard DNS servers instead.
4. If clients receive the router's address as their DNS server, look for **Internet / WAN DNS** or a DNS forwarding setting. Point it to the chosen servers and keep the router as the DNS server it advertises to clients. A WAN change only helps clients whose DNS the router forwards.
5. If IPv6 is enabled, look for IPv6 DNS under LAN, Router Advertisements (RDNSS), or DHCPv6. Use the matching IPv6 addresses or advertise the router if it forwards IPv6 clients' DNS through the chosen upstream. Check for ISP DNS still being advertised alongside the filtering resolvers.
6. Save, then reconnect a test device using automatic DNS so it picks up the new settings. Run the Windows read-only check to see which servers it received and whether Windows DNS blocks the sample advertising domains. A client with manually configured DNS cannot confirm what the router distributes. Guest networks may have separate settings.

If your router locks the DNS fields, use per-device setup on Windows or [AdGuard's instructions](https://adguard-dns.io/en/public-dns.html) for your device. To undo a router change, restore the previous values and reconnect your devices.
