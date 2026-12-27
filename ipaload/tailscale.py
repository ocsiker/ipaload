"""`ipaload tailscale`: reach a device on another Wi-Fi network through Tailscale.

iOS resets the classic lockdown port (62078) over a VPN, so this uses RemotePairing,
which needs its own pairing (promptless over USB or the home Wi-Fi). Its port is often
49152 but not always, and Bonjour does not cross the VPN, so the port is learned at
home and remembered.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import socket
import subprocess
import time

from . import device
from .storage import config_dir, load_config, read_json, save_config, write_json

DEFAULT_PORT = 49152
SCAN = range(49152, 65536)  # where iOS puts the service
LOCKDOWN = 62078  # not usable over a VPN, but iOS still answers (with a reset) when it is awake
# Unattended scans: often when the device answers, rarely when it is silent (asleep, or on cellular).
SCAN_EVERY, SCAN_EVERY_SILENT = 30 * 60, 3 * 3600


def devices() -> dict[str, dict]:
    """{UDID: {"ip", "port", "name"}} for the devices the user has set up."""
    return load_config().get("tailscale_devices", {})


def _save(udid: str, entry: dict | None) -> None:
    cfg = load_config()
    known = cfg.setdefault("tailscale_devices", {})
    if entry is None:
        known.pop(udid, None)
    else:
        known[udid] = entry
    save_config(cfg)


def ios_peers() -> list[dict]:
    """iPhones/iPads in the tailnet: [{"name", "ip", "online"}]."""
    if not shutil.which("tailscale"):
        raise SystemExit("Máy này chưa cài Tailscale: https://tailscale.com/download/linux")
    res = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=20)
    try:
        data = json.loads(res.stdout)
    except ValueError:
        data = {}
    if data.get("BackendState") != "Running":
        raise SystemExit("Tailscale trên máy này chưa chạy hoặc chưa đăng nhập. Chạy: sudo tailscale up")
    out = []
    for p in (data.get("Peer") or {}).values():
        ip = next((a for a in p.get("TailscaleIPs") or [] if ":" not in a), None)
        if p.get("OS") == "iOS" and ip:
            name = (p.get("DNSName") or "").split(".")[0] or p.get("HostName")
            out.append({"name": name, "ip": ip, "online": bool(p.get("Online"))})
    return out


def _choose_peer(peers: list[dict], device_name: str) -> dict:
    if not peers:
        raise SystemExit("Không thấy iPhone/iPad nào trong tailnet. Cài Tailscale trên máy, đăng nhập cùng tài khoản và bật lên.")
    if len(peers) == 1:
        return peers[0]
    device.log(f"\nTrong Tailscale, máy nào là {device_name}?")
    for i, p in enumerate(peers, 1):
        device.log(f"  [{i}] {p['name']}  {p['ip']}  {'đang bật' if p['online'] else 'đang tắt'}")
    ans = input("Chọn số (Enter để huỷ): ").strip()
    if not ans.isdigit() or not 1 <= int(ans) <= len(peers):
        raise SystemExit("Đã huỷ.")
    return peers[int(ans) - 1]


def open_ports(ip: str, ports, timeout: float = 3, limit: int = 400) -> list[int]:
    """The ports among `ports` that accept a TCP connection."""

    async def main() -> list[int]:
        gate = asyncio.Semaphore(limit)

        async def probe(port: int) -> int | None:
            async with gate:
                try:
                    _, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout)
                except (OSError, asyncio.TimeoutError):
                    return None
                writer.close()
                return port

        return [p for p in await asyncio.gather(*map(probe, ports)) if p]

    return asyncio.run(main())


def answers(ip: str, port: int, timeout: float = 4) -> bool:
    """Whether the device reacts at all, even by refusing the connection."""
    try:
        socket.create_connection((ip, port), timeout).close()
    except ConnectionError:
        return True
    except OSError:
        return False
    return True


def _scan_due(udid: str, ip: str) -> bool:
    """Limit unattended scans, which keep the device's radio busy for a minute or two."""
    path = config_dir() / "tailscale-scan.json"
    last = read_json(path, {}) or {}
    every = SCAN_EVERY if answers(ip, LOCKDOWN) else SCAN_EVERY_SILENT
    if 0 <= time.time() - last.get(udid, 0) < every:
        return False
    write_json(path, {**last, udid: time.time()})
    return True


def connect(udid: str, scan: bool = False, unattended: bool = False) -> dict | None:
    """Reach `udid` through Tailscale. Returns its apps and routes later calls there, or None.

    `scan` looks for a new port (it can change when the device restarts) if the known ones fail.
    """
    entry = devices().get(udid)
    if not entry:
        return None
    ip = entry["ip"]
    # The pairing record proves which device answers, so trying a wrong port is harmless.
    ports = dict.fromkeys([entry.get("port") or DEFAULT_PORT, DEFAULT_PORT, *device.remote_pairing_ports()])
    found = open_ports(ip, ports)
    apps = _try(udid, entry, found)
    if apps is None and scan and (not unattended or _scan_due(udid, ip)):
        device.log("• Đang dò cổng trên iPhone/iPad qua Tailscale (tối đa khoảng 2 phút)...")
        apps = _try(udid, entry, [p for p in open_ports(ip, SCAN) if p not in found])
    if apps is None:
        device.use_remote(udid, None)
    return apps


def _try(udid: str, entry: dict, ports: list[int]) -> dict | None:
    for port in ports:
        device.use_remote(udid, f"{entry['ip']}:{port}")
        apps = device.installed_apps(udid)
        if apps is not None:
            if entry.get("port") != port:
                _save(udid, {**entry, "port": port})
            return apps
    return None


def on(args) -> None:
    peers = ios_peers()
    dev = device.pick_device(args.udid)
    udid, name = dev["UniqueDeviceID"], dev.get("DeviceName") or "iPhone"
    print(f"[1/3] Ghép đôi với {name}...", flush=True)
    device.remote_pair(udid)
    if args.ip:
        peer = {"name": name, "ip": args.ip, "online": True}
    else:
        peer = _choose_peer(peers, name)
    print(f"[2/3] Địa chỉ Tailscale: {peer['ip']} ({peer['name']})")
    _save(udid, {"ip": peer["ip"], "port": devices().get(udid, {}).get("port"), "name": name})
    print("[3/3] Kết nối thử qua Tailscale...", flush=True)
    apps = connect(udid, scan=True)
    if apps is None:
        raise SystemExit(f"❌ Đã ghép đôi nhưng chưa kết nối được tới {peer['ip']}.{_hint(peer)}\n"
                         "   Kiểm tra lại: ipaload tailscale status")
    print(f"✅ Kết nối được {name} qua Tailscale (đọc được {len(apps)} app, cổng {devices()[udid]['port']}).\n"
          "   Thử gia hạn thật: chuyển máy sang Wi-Fi khác rồi chạy `ipaload renew --all --udid " + udid + "`")


def _hint(peer: dict | None) -> str:
    if peer and not peer["online"]:
        return " Tailscale trên máy đó đang tắt."
    return " Mở khoá máy, bật Tailscale, và kết nối một Wi-Fi bất kỳ (chỉ dùng 4G/5G thì không được)."


def off(args) -> None:
    udids = [u for u in devices() if not args.udid or u.lower() == args.udid.lower()]
    if len(udids) != 1:
        raise SystemExit("Có nhiều thiết bị, hãy chọn bằng --udid: " + ", ".join(udids) if udids
                         else "Chưa bật Tailscale cho thiết bị nào.")
    _save(udids[0], None)
    print(f"Đã tắt gia hạn qua Tailscale cho {udids[0]}.")


def status(args) -> None:
    known = {u: e for u, e in devices().items() if not args.udid or u.lower() == args.udid.lower()}
    if not known:
        print("Chưa bật Tailscale cho thiết bị nào. Cắm cáp (hoặc cùng Wi-Fi) rồi chạy: ipaload tailscale on")
        return
    peers = {p["ip"]: p for p in ios_peers()}
    for udid, e in known.items():
        print(f"Đang kết nối {e['name']} ({e['ip']})...", flush=True)
        if connect(udid, scan=True) is not None:
            print(f"✅ {e['name']}: kết nối được qua Tailscale (cổng {devices()[udid]['port']})")
        elif e["ip"] not in peers:
            print(f"❌ {e['name']}: {e['ip']} không còn trong tailnet. Chạy lại `ipaload tailscale on`.")
        else:
            print(f"❌ {e['name']}: không kết nối được.{_hint(peers[e['ip']])}")
            if device.last_error:
                print(f"   Chi tiết: {device.last_error}")
