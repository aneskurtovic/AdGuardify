"""Boot a vendor firmware disk in QEMU and exercise the router CLI over SSH."""

from functools import partial
import gzip
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
from urllib.request import urlopen
from zipfile import ZipFile

import pexpect

IMAGES = {
    "openwrt": (
        "https://downloads.openwrt.org/releases/25.12.5/targets/x86/64/"
        "openwrt-25.12.5-x86-64-generic-ext4-combined.img.gz",
        "23e2538e8ab0eb52dfed1c65d608ecdb71ffd432dd54885da138ae67cd9e4461",
    ),
    "routeros": (
        "https://download.mikrotik.com/routeros/7.24.7/chr-7.24.7.img.zip",
        "fc690ac62f0244586baafeb6fc886f277a371ec31b6e7cccb61d237e848cdb6e",
    ),
}
LAB_ROUTER = "192.168.219.1"
LAB_HOST = "192.168.219.2"
LAB_SUBNET = "192.168.219.0/24"
ROOT = Path(__file__).resolve().parent.parent


def download(platform, folder):
    url, expected = IMAGES[platform]
    archive = folder / url.rsplit("/", 1)[-1]
    with urlopen(url, timeout=45) as response, archive.open("wb") as file:
        shutil.copyfileobj(response, file)
    with archive.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != expected:
            raise RuntimeError(f"Image checksum changed for {platform}.")
    image = folder / "router.img"
    with image.open("wb") as file:
        if platform == "openwrt":
            with gzip.open(archive) as source:
                shutil.copyfileobj(source, file)
        else:
            with ZipFile(archive) as zip_file, zip_file.open("chr-7.24.7.img") as source:
                shutil.copyfileobj(source, file)
    return image


def openwrt_setup(guest, key):
    guest.expect(r"Please press Enter to activate this console", timeout=120)
    guest.sendline("")
    prompt = r"root@[^:\r\n]+:[^\r\n]*# "
    guest.expect(prompt)
    guest.sendline("until ubus -t 2 call network.interface.lan status >/dev/null 2>&1; do sleep 1; done; printf '\\nAGF_%s\\n' READY")
    guest.expect(r"[\r\n]AGF_READY[\r\n]", timeout=90)
    for command in [
        "mkdir -p /etc/dropbear",
        f"echo {shlex.quote(key)} >/etc/dropbear/authorized_keys",
        "chmod 600 /etc/dropbear/authorized_keys",
        f"uci set network.lan.ipaddr='{LAB_ROUTER}/24' && uci commit network && /etc/init.d/network reload",
        "uci add_list dhcp.lan.dhcp_option='42,192.168.219.10'",
        "uci commit dhcp",
        "/etc/init.d/dropbear restart",
        "/etc/init.d/dnsmasq restart",
        f"ip -4 address show br-lan | grep -F '{LAB_ROUTER}/24'",
    ]:
        guest.sendline(f"( {command} ); printf '\\nAGF_STATUS_%s\\n' $?")
        guest.expect(r"[\r\n]AGF_STATUS_(\d+)[\r\n]")
        if guest.match.group(1) != "0":
            raise RuntimeError(f"OpenWrt console setup failed: {command}")


def routeros_setup(guest, folder):
    guest.expect(r"(?i)login:", timeout=150)
    guest.sendline("admin")
    guest.expect(r"(?i)password:")
    guest.sendline("")
    password = secrets.token_hex(18)
    guest.expect(r"(?i)software license[^\r\n]*\?")
    guest.sendline("n")
    guest.expect(r"(?i)new password\s*>")
    guest.logfile_read = None
    guest.sendline(password)
    guest.expect(r"(?i)repeat new password\s*>")
    guest.sendline(password)
    guest.expect(r"(?i)password changed")
    guest.logfile_read = sys.stdout
    guest.expect(r"\[admin@[^]\r\n]+\]\s*>")

    handler = partial(SimpleHTTPRequestHandler, directory=str(folder))
    with ThreadingHTTPServer((LAB_HOST, 0), handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for command in [
                f"/ip/address/add address={LAB_ROUTER}/24 interface=ether1",
                "/ip/service/enable ssh",
                f"/tool/fetch url=http://{LAB_HOST}:{server.server_port}/id_ed25519.pub dst-path=lab.pub",
                "/user/ssh-keys/import public-key-file=lab.pub user=admin",
                "/ip/pool/add name=lab ranges=192.168.219.50-192.168.219.70",
                f"/ip/dhcp-server/network/add address={LAB_SUBNET} gateway={LAB_ROUTER} dns-none=yes",
                "/ip/dhcp-server/add name=lab interface=ether1 address-pool=lab disabled=no",
            ]:
                guest.sendline(f':do {{ {command}; :put ("AGF" . "_DONE") }} on-error={{:put ("AGF" . "_ERROR")}}')
                if guest.expect([r"[\r\n]AGF_DONE[\r\n]", r"[\r\n]AGF_ERROR[\r\n]"]) != 0:
                    raise RuntimeError(f"RouterOS console setup failed: {command}")
        finally:
            server.shutdown()
            thread.join()


def connect_test_key():
    for _ in range(20):
        result = subprocess.run(
            ["ssh-keyscan", "-T", "2", LAB_ROUTER],
            capture_output=True, text=True,
        )
        if result.stdout.strip():
            with (Path.home() / ".ssh" / "known_hosts").open("a", encoding="utf-8") as file:
                file.write(result.stdout)
            return
        time.sleep(1)
    raise RuntimeError("VM SSH port did not become ready.")


def round_trip(platform, folder):
    target, scope = ("root", "lan") if platform == "openwrt" else ("admin", LAB_SUBNET)
    backup = folder / "backup.json"
    common = ["--platform", platform, "--host", f"{target}@{LAB_ROUTER}", "--scope", scope]
    client_script = folder / "print-dhcp-dns"
    client_script.write_text('#!/bin/sh\nif [ "$1" = bound ]; then echo "DNS=$dns"; fi\n')
    client_script.chmod(0o700)

    def cli(action, *flags):
        return subprocess.check_output([sys.executable, "-B", str(ROOT / "router.py"),
                                        action, *common, *flags], text=True)

    def client_dns():
        output = subprocess.check_output(
            ["sudo", "ip", "netns", "exec", "agf-client", "udhcpc", "-n", "-q", "-t", "4",
             "-T", "2", "-i", "eth0", "-s", str(client_script)], text=True,
        )
        return next(line[4:].split() for line in output.splitlines() if line.startswith("DNS="))

    original = json.loads(cli("check"))
    expected = (["42,192.168.219.10", "6,94.140.14.15,94.140.15.16"] if platform == "openwrt"
                else {"servers": ["94.140.14.15", "94.140.15.16"], "disabled": False})
    initial = ["42,192.168.219.10"] if platform == "openwrt" else {"servers": [], "disabled": True}
    initial_dns = [LAB_ROUTER] if platform == "openwrt" else []
    assert original == initial, original
    assert client_dns() == initial_dns
    assert json.loads(cli("plan", "--profile", "family")) == {"before": original, "after": expected}
    assert json.loads(cli("check")) == original
    assert "Saved and verified." in cli("apply", "--profile", "family", "--backup", str(backup))
    assert json.loads(cli("check")) == expected
    assert client_dns() == ["94.140.14.15", "94.140.15.16"]
    assert "Saved and verified." not in cli("apply", "--profile", "family", "--backup", str(backup))
    assert "Saved and verified." in cli("restore", "--backup", str(backup))
    assert json.loads(cli("check")) == original
    assert client_dns() == initial_dns
    print(f"{platform}: verified plan, apply, repeat apply, restore, and real DHCP leases.")


def main(platform):
    if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise RuntimeError("Run this test on a disposable GitHub-hosted runner.")
    keys = Path.home() / ".ssh"
    keys.mkdir(mode=0o700, exist_ok=True)
    keyfile = keys / "id_ed25519"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(keyfile)], check=True)
    with TemporaryDirectory() as temporary:
        folder = Path(temporary)
        image = download(platform, folder)
        public_key = keyfile.with_suffix(".pub")
        key_share = folder / "public-key"
        key_share.mkdir()
        shutil.copy(public_key, key_share)
        guest = pexpect.spawn(
            "qemu-system-x86_64",
            ["-m", "256", "-nographic", "-monitor", "none",
             "-drive", f"file={image},format=raw", "-nic",
             "tap,model=e1000,ifname=agf-tap,script=no,downscript=no"],
            encoding="utf-8", codec_errors="replace", timeout=35,
        )
        guest.logfile_read = sys.stdout
        try:
            if platform == "openwrt":
                openwrt_setup(guest, public_key.read_text().strip())
            else:
                routeros_setup(guest, key_share)
            connect_test_key()
            round_trip(platform, folder)
        finally:
            guest.close(force=True)


if __name__ == "__main__":
    if sys.argv[1:] not in (["openwrt"], ["routeros"]):
        raise SystemExit("Usage: router_vm.py {openwrt,routeros}")
    main(sys.argv[1])
