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
SSH_PORT = 22226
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
    prompt = r"root@OpenWrt:[^\r\n]*# "
    guest.expect(prompt)
    for command in [
        "mkdir -p /etc/dropbear",
        f"echo {shlex.quote(key)} >/etc/dropbear/authorized_keys",
        "chmod 600 /etc/dropbear/authorized_keys",
        "uci add_list dhcp.lan.dhcp_option='42,192.168.1.10'",
        "uci commit dhcp",
        "/etc/init.d/dnsmasq restart",
    ]:
        guest.sendline(command)
        guest.expect(prompt)


def routeros_setup(guest, folder):
    guest.expect(r"(?i)login:", timeout=150)
    guest.sendline("admin")
    guest.expect(r"(?i)password:")
    guest.sendline("")
    prompt = r"\[admin@[^]\r\n]+\]\s*>"
    password = secrets.token_hex(18)
    while True:
        choice = guest.expect([r"(?i)software license[^\r\n]*(?:\?|:)", r"(?i)new password[^:\r\n]*:",
                               r"(?i)(?:repeat|confirm) [^:\r\n]*password[^:\r\n]*:", prompt])
        if choice == 0:
            guest.sendline("n")
        elif choice in (1, 2):
            guest.sendline(password)
        else:
            break

    handler = partial(SimpleHTTPRequestHandler, directory=str(folder))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for command in [
                "/ip/address/add address=10.0.2.20/24 interface=ether1",
                "/ip/service/enable ssh",
                f"/tool/fetch url=http://10.0.2.2:{server.server_port}/id_ed25519.pub dst-path=lab.pub",
                "/user/ssh-keys/import public-key-file=lab.pub user=admin",
                "/ip/dhcp-server/network/add address=192.168.88.0/24 gateway=192.168.88.1 dns-none=yes",
            ]:
                guest.sendline(command)
                guest.expect(prompt)
        finally:
            server.shutdown()
            thread.join()


def connect_test_key():
    for _ in range(20):
        result = subprocess.run(
            ["ssh-keyscan", "-T", "2", "-p", str(SSH_PORT), "127.0.0.1"],
            capture_output=True, text=True,
        )
        if result.stdout.strip():
            with (Path.home() / ".ssh" / "known_hosts").open("a", encoding="utf-8") as file:
                file.write(result.stdout)
            return
        time.sleep(1)
    raise RuntimeError("VM SSH port did not become ready.")


def round_trip(platform, folder):
    target, scope = ("root", "lan") if platform == "openwrt" else ("admin", "192.168.88.0/24")
    backup = folder / "backup.json"
    common = ["--platform", platform, "--host", f"{target}@127.0.0.1",
              "--port", str(SSH_PORT), "--scope", scope]

    def cli(action, *flags):
        return subprocess.check_output([sys.executable, "-B", str(ROOT / "router.py"),
                                        action, *common, *flags], text=True)

    original = json.loads(cli("check"))
    expected = (["42,192.168.1.10", "6,94.140.14.15,94.140.15.16"] if platform == "openwrt"
                else {"servers": ["94.140.14.15", "94.140.15.16"], "disabled": False})
    initial = ["42,192.168.1.10"] if platform == "openwrt" else {"servers": [], "disabled": True}
    assert original == initial, original
    assert json.loads(cli("plan", "--profile", "family")) == {"before": original, "after": expected}
    assert json.loads(cli("check")) == original
    assert "Saved and verified." in cli("apply", "--profile", "family", "--backup", str(backup))
    assert json.loads(cli("check")) == expected
    assert "Saved and verified." not in cli("apply", "--profile", "family", "--backup", str(backup))
    assert "Saved and verified." in cli("restore", "--backup", str(backup))
    assert json.loads(cli("check")) == original
    print(f"{platform}: verified plan, apply, repeat apply, and restore against firmware.")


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
        net, ip = ("192.168.1.0/24", "192.168.1.1") if platform == "openwrt" else ("10.0.2.0/24", "10.0.2.20")
        guest = pexpect.spawn(
            "qemu-system-x86_64",
            ["-m", "256", "-nographic", "-monitor", "none",
             "-drive", f"file={image},format=raw", "-nic",
             f"user,model=e1000,net={net},hostfwd=tcp:127.0.0.1:{SSH_PORT}-{ip}:22"],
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
