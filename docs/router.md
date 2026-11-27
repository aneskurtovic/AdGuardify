# Set up AdGuard DNS on your router

Use the [ZTE ZXHN F6600P steps](#zte-zxhn-f6600p-telemach-bih) for the Telemach BiH router, the SSH tool for OpenWrt or MikroTik RouterOS, or the [manual setup](#manual-setup) for other routers.

## ZTE ZXHN F6600P (Telemach BiH)

These menu labels were checked on firmware `V9.0.12P28N3B`. The router can hand out AdGuard DNS over DHCPv4 and also filter through its own DNS relay. Configure both paths if the router is still advertised as a resolver.

1. Connect to the router's network and open its default gateway in your browser (`http://192.168.1.1/` on the tested network). Check the router label for its web login. If the first sign-in asks you to choose a new password, complete that step in the browser. If the login or DNS fields are unavailable, contact Telemach support. [Telemach BiH support](https://telemach.ba/podrska/kontakt/kontaktirajte-nas/)
2. Open **Local Network → LAN → IPv4 → DHCP Server**. Record the current **ISP DNS** setting and any custom DNS addresses. Set **ISP DNS** to **Off**, enter `94.140.14.14` as **Primary DNS** and `94.140.15.15` as **Secondary DNS**, and click **Apply**. This controls what clients receive in their IPv4 DHCP lease.
3. Open **Local Network → DNS** and expand **DNS**. Record the current server values. Set **IPv4 DNS Server1** and **IPv4 DNS Server2** to the same two addresses and click **Apply**. This setting covered queries sent to the router's IPv4 address and to its IPv6 link-local address on the tested firmware.
4. Leave the public IPv6 DNS fields empty when the network has no working IPv6 internet route. The router can still answer queries over its local IPv6 address and forward them to the IPv4 upstreams. If your network has IPv6 internet service, verify every advertised resolver and use the matching profile if you configure IPv6 DNS separately.
5. Reconnect a device using automatic DNS. In Windows, run the checks below. The **DHCP lease** row should show both AdGuard IPv4 addresses, a normal domain should resolve, and the ad samples should be blocked. In `-Verify`, check any router resolver listed under **Resolver** individually. If a previously queried ad domain still resolves through the router immediately after applying, retry after its cached answer expires.

   ```powershell
   .\AdGuardify.ps1
   .\AdGuardify.ps1 -Verify | Format-Table -AutoSize -Wrap
   ```

   If the test PC has static AdGuard DNS, the **DHCP lease** row can still verify the router's IPv4 offer. Pass router DNS addresses explicitly if the static settings hide them. Replace the addresses and interface index with those from your network:

   ```powershell
   .\AdGuardify.ps1 -Verify -DnsServer '192.168.1.1', 'fe80::1%18' | Format-Table -AutoSize -Wrap
   ```

   Expect `Blocked` in **AdTest** on each filtering path. `Partial` means some test domains still resolve. Use a device with automatic DNS to verify the normal client path. Repeat on guest Wi-Fi if it uses a separate DHCP scope.

To roll back, restore the recorded values on both pages and reconnect your test device. For the tested router, the previous settings were **ISP DNS On** and `0.0.0.0` in both **IPv4 DNS Server** fields.

## OpenWrt and MikroTik RouterOS

`router.py` manages the IPv4 DNS servers that one DHCP scope advertises to clients. It needs Python 3.9 or later and OpenSSH. Use an SSH key with an account authorized to configure DHCP and verify the router's SSH host key before running the tool. Use a computer on the LAN.

| Platform | SSH destination example | Scope example |
| --- | --- | --- |
| `openwrt` | `root@192.168.1.1` | `lan` (named dnsmasq DHCP section) |
| `routeros` | `admin@192.168.88.1` | `192.168.88.0/24` (existing DHCP network) |

Run a read-only discovery and preview first, then apply and keep the backup somewhere private. The commands below use OpenWrt. For RouterOS, substitute the platform, SSH destination, and scope from your own configuration.

```text
python router.py check --platform openwrt --host root@192.168.1.1 --scope lan
python router.py plan --platform openwrt --host root@192.168.1.1 --scope lan --profile default
python router.py apply --platform openwrt --host root@192.168.1.1 --scope lan --profile default --backup router-dns.json
python router.py restore --platform openwrt --host root@192.168.1.1 --scope lan --backup router-dns.json
```

`--profile family` selects Family Protection. Both profiles set DHCPv4 option 6. OpenWrt restarts dnsmasq when it applies or restores the change, which can briefly interrupt router-provided DNS. After apply or restore, reconnect a device using automatic DNS so it renews its lease and run `AdGuardify.ps1 -Verify` from Windows to verify the result.

Clients will use the public resolvers directly, which can affect local hostnames. If you need the router to resolve internal names, use the forwarding setup below. Configure IPv6 DNS separately if the router advertises it over IPv6. See the [OpenWrt DHCP documentation](https://openwrt.org/docs/guide-user/base-system/dhcp_configuration) and [MikroTik DHCP server documentation](https://manual.mikrotik.com/docs/network-management/dhcp/server/).

## Manual setup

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
