"""Manage the IPv4 DNS addresses advertised by supported routers over SSH."""

import argparse
import ipaddress
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys


PROFILES = {
    "default": ["94.140.14.14", "94.140.15.15"],
    "family": ["94.140.14.15", "94.140.15.16"],
}


class RouterError(Exception):
    pass


def connect(args):
    if not re.fullmatch(r"[A-Za-z0-9_.@:%\[\]-]+", args.host) or args.host.startswith("-"):
        raise RouterError("Use an SSH hostname, address, or user@host.")

    def run(command):
        result = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
             "-o", "ConnectTimeout=8", "-p", str(args.port),
             "--", args.host, command],
            capture_output=True, text=True, timeout=40,
        )
        if result.returncode:
            raise RouterError(result.stderr.strip() or result.stdout.strip() or "SSH command failed.")
        return result.stdout

    return run


def dns_option(value):
    return value.split(",", 1)[0] in {"6", "option:dns-server"}


class OpenWrt:
    def __init__(self, run, scope):
        if not re.fullmatch(r"[A-Za-z0-9_]+", scope):
            raise RouterError("Use a named OpenWrt DHCP section, such as lan.")
        self.run = run
        self.section = f"dhcp.{scope}"
        self.option = f"{self.section}.dhcp_option"

    def read(self):
        output = self.run(
            "test -r /etc/openwrt_release && "
            'test -z "$(uci changes dhcp)" && '
            f"uci show {self.section}"
        )
        data = {}
        for line in output.splitlines():
            key, separator, value = line.partition("=")
            if separator:
                data[key] = shlex.split(value)
        if data.get(self.section) != ["dhcp"] or data.get(f"{self.section}.ignore") == ["1"]:
            raise RouterError("Select an enabled OpenWrt DHCP pool.")
        for option in data.get(f"{self.section}.dhcp_option_force", []):
            if dns_option(option) or option.startswith("tag:"):
                raise RouterError("Review the pool's forced or tagged DHCP options first.")
        options = data.get(self.option, [])
        if any(option.startswith("tag:") for option in options):
            raise RouterError("Review the pool's tagged DHCP options first.")
        return options

    def desired(self, previous, servers):
        option = "6," + ",".join(servers)
        current = [value for value in previous if dns_option(value)]
        if current == [option]:
            return previous
        return [value for value in previous if not dns_option(value)] + [option]

    def write(self, values):
        if not isinstance(values, list) or any(not isinstance(value, str) or "\n" in value for value in values):
            raise RouterError("Invalid OpenWrt DHCP options in backup.")
        commands = [
            'test -z "$(uci changes dhcp)"',
            f"trap 'uci -q revert {self.option} || true' EXIT",
            f"if uci -q get {self.option} >/dev/null; then uci delete {self.option}; fi",
        ]
        commands.extend(f"uci add_list {shlex.quote(f'{self.option}={value}')}" for value in values)
        commands.extend(["uci commit dhcp", "/etc/init.d/dnsmasq restart"])
        self.run("set -e\n" + "\n".join(commands))


class RouterOS:
    def __init__(self, run, scope):
        self.run = run
        network = ipaddress.IPv4Network(scope)
        self.query = (
            f':local rows [/ip/dhcp-server/network/find where address="{network}"]; '
            ':if ([:len $rows] != 1) do={:error "Expected exactly one DHCP network"}; '
        )

    def read(self):
        output = self.run(self.query + (
            ':put ("ADGUARDIFY-DNS=" . [:tostr [/ip/dhcp-server/network/get $rows dns-server]]); '
            ':local dnsNone [:tostr [/ip/dhcp-server/network/get $rows dns-none]]; '
            ':if ($dnsNone = "true" || $dnsNone = "yes") do={:put "ADGUARDIFY-NONE=yes"} '
            'else={:put "ADGUARDIFY-NONE=no"}; '
            ':put ("ADGUARDIFY-OPTIONS=" . [:tostr [/ip/dhcp-server/network/get $rows dhcp-option]]); '
        ))
        fields = dict(line.strip().split("=", 1) for line in output.splitlines()
                      if line.startswith("ADGUARDIFY-") and "=" in line)
        if fields.keys() != {"ADGUARDIFY-DNS", "ADGUARDIFY-NONE", "ADGUARDIFY-OPTIONS"}:
            raise RouterError("RouterOS did not return the DHCP network settings.")
        if fields["ADGUARDIFY-OPTIONS"]:
            raise RouterError("Review the network's custom DHCP options first.")
        disabled = fields["ADGUARDIFY-NONE"]
        if disabled not in {"true", "yes", "false", "no", ""}:
            raise RouterError(f"RouterOS returned an unknown dns-none state: {disabled!r}.")
        addresses = re.split("[,;]", fields["ADGUARDIFY-DNS"]) if fields["ADGUARDIFY-DNS"] else []
        return {
            "servers": [str(ipaddress.IPv4Address(address)) for address in addresses],
            "disabled": disabled in {"true", "yes"},
        }

    def desired(self, previous, servers):
        return {"servers": servers, "disabled": False}

    def write(self, values):
        if not isinstance(values, dict) or type(values.get("disabled")) is not bool or not isinstance(values.get("servers"), list):
            raise RouterError("Invalid RouterOS DNS setting in backup.")
        addresses = ",".join(str(ipaddress.IPv4Address(address)) for address in values["servers"])
        disabled = "yes" if values["disabled"] else "no"
        self.run(self.query + f'/ip/dhcp-server/network/set $rows dns-server="{addresses}" dns-none={disabled}')


def change(router, previous, target):
    try:
        router.write(target)
        if router.read() != target:
            raise RouterError("The router did not return the expected DNS configuration.")
    except (RouterError, subprocess.SubprocessError, OSError) as error:
        try:
            try:
                current = router.read()
            except (RouterError, ValueError, subprocess.SubprocessError, OSError):
                current = None
            if current != previous:
                router.write(previous)
            if router.read() != previous:
                raise RouterError("Rollback could not be verified.")
        except (RouterError, subprocess.SubprocessError, OSError) as recovery:
            raise RouterError(f"{error} Automatic rollback failed: {recovery}") from error
        raise RouterError(f"{error} The previous configuration was verified after rollback.") from error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "plan", "apply", "restore"))
    parser.add_argument("--platform", required=True, choices=("openwrt", "routeros"))
    parser.add_argument("--host", required=True, help="SSH host or user@host with a trusted host key")
    parser.add_argument("--port", type=int, default=22, metavar="PORT")
    parser.add_argument("--scope", required=True, help="OpenWrt section (lan) or RouterOS IPv4 network CIDR")
    parser.add_argument("--profile", choices=PROFILES)
    parser.add_argument("--backup", type=Path, help="New backup file for apply or existing backup for restore")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.action in {"plan", "apply"} and not args.profile:
        parser.error("--profile is required for plan and apply")
    if args.action in {"apply", "restore"} and not args.backup:
        parser.error("--backup is required for apply and restore")

    try:
        implementation = {"openwrt": OpenWrt, "routeros": RouterOS}[args.platform]
        router = implementation(connect(args), args.scope)
        identity = {"version": 1, "platform": args.platform, "host": args.host,
                    "port": args.port, "scope": args.scope}
        before = router.read()
        if args.action == "check":
            print(json.dumps(before, indent=2))
            return 0
        if args.action == "restore":
            backup = json.loads(args.backup.read_text(encoding="utf-8"))
            if any(backup.get(key) != value for key, value in identity.items()):
                raise RouterError("This backup belongs to a different router or DHCP scope.")
            target = backup["before"]
            if before not in (backup["after"], target):
                raise RouterError("The router changed since this backup was created. Review the settings manually.")
        else:
            target = router.desired(before, PROFILES[args.profile])
        print(json.dumps({"before": before, "after": target}, indent=2))
        if args.action == "plan" or before == target:
            return 0
        if args.action == "apply":
            with args.backup.open("x", encoding="utf-8") as file:
                json.dump({**identity, "before": before, "after": target}, file, indent=2)
                file.write("\n")
        change(router, before, target)
        print("Saved and verified. Renew a client lease to pick up the DNS servers.")
        return 0
    except (RouterError, ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError) as error:
        print(f"AdGuardify: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
