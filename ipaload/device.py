"""Talk to the iPhone over USB (usbmuxd), Wi-Fi (Bonjour) or Tailscale (RemotePairing) using pymobiledevice3's CLI,
with ideviceinstaller (libimobiledevice) as a fallback for installing over USB."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys

ANSI = re.compile(r"\x1b\[[0-9;]*m")


_wifi: set[str] = set()  # devices this process reaches over Wi-Fi
_remote: dict[str, str] = {}  # ... and over Tailscale: UDID -> "ip:port"
last_error = ""  # why the last installed_apps() failed


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


class DeviceError(RuntimeError):
    pass


def use_wifi(udid: str) -> None:
    _wifi.add(udid.lower())


def use_remote(udid: str, address: str | None) -> None:
    """Route calls for `udid` through RemotePairing at `address` (None: stop doing so)."""
    if address:
        _remote[udid.lower()] = address
    else:
        _remote.pop(udid.lower(), None)


def is_wireless(udid: str) -> bool:
    return udid.lower() in _wifi or udid.lower() in _remote


def _target(udid: str) -> list[str]:
    address = _remote.get(udid.lower())
    if address:
        return ["--remotepairing-host", address, "--udid", udid]
    return (["--mobdev2"] if udid.lower() in _wifi else []) + ["--udid", udid]


def _pmd3() -> list[str]:
    exe = shutil.which("pymobiledevice3")
    if exe:
        return [exe]
    return [sys.executable, "-m", "pymobiledevice3"]


def list_devices() -> list[dict]:
    """[{UniqueDeviceID, DeviceName, ProductVersion, ProductType, ...}]"""
    try:
        out = subprocess.run(_pmd3() + ["usbmux", "list", "--usb"], capture_output=True, text=True, timeout=60)
    except FileNotFoundError as e:
        raise DeviceError("Chưa cài pymobiledevice3 (pip install pymobiledevice3)") from e
    if out.returncode != 0:
        detail = ANSI.sub("", out.stderr.strip() or out.stdout.strip())
        if "usbmuxd" in detail:
            raise DeviceError("Không kết nối được usbmuxd. Cài và chạy nó: "
                              "sudo apt install usbmuxd && sudo systemctl start usbmuxd")
        raise DeviceError(f"Không liệt kê được thiết bị:\n{detail}")
    return _parse_devices(out.stdout)


def list_wifi_devices() -> list[dict]:
    """Paired devices that answer on the local network right now."""
    try:
        out = subprocess.run(_pmd3() + ["bonjour", "mobdev2"], capture_output=True, text=True, timeout=60)
        return _parse_devices(out.stdout) if out.returncode == 0 else []
    except (OSError, subprocess.TimeoutExpired, DeviceError):
        return []


def _parse_devices(stdout: str) -> list[dict]:
    text = ANSI.sub("", stdout).strip()
    start = text.find("[")
    try:
        devices = json.loads(text[start:]) if start >= 0 else []
    except json.JSONDecodeError as e:
        raise DeviceError(f"Không đọc được danh sách thiết bị: {text[:300]}") from e
    return [d for d in devices if isinstance(d, dict) and d.get("UniqueDeviceID")]


def pick_device(udid: str | None, wifi: bool = True, tailscale_only: bool = False) -> dict:
    """The wanted device: over USB if it is plugged in, otherwise over Wi-Fi, then Tailscale."""
    if tailscale_only:
        devices = _tailscale_devices(udid)
        if len(devices) != 1:
            raise DeviceError("Không kết nối được qua Tailscale. Kiểm tra: ipaload tailscale status" if not devices
                              else "Có nhiều thiết bị, hãy chọn bằng --udid.")
        return devices[0]
    problem = None
    try:
        devices = list_devices()
    except DeviceError as e:  # usbmuxd may not even run when nothing is plugged in
        devices, problem = [], e
    if wifi and not any(not udid or d["UniqueDeviceID"].lower() == udid.lower() for d in devices):
        log("• Không có máy cắm USB, đang tìm qua Wi-Fi...")
        devices = list_wifi_devices()
        for d in devices:
            use_wifi(d["UniqueDeviceID"])
        if not any(not udid or d["UniqueDeviceID"].lower() == udid.lower() for d in devices):
            devices += _tailscale_devices(udid)
    if problem and not devices:
        raise problem
    if udid:
        for d in devices:
            if d["UniqueDeviceID"].lower() == udid.lower():
                return d
        raise DeviceError(f"Không thấy thiết bị {udid}. Hãy cắm cáp và bấm 'Tin cậy', "
                          "hoặc mở khoá máy và dùng cùng Wi-Fi (nếu đã bật bằng `ipaload wifi on`).")
    if not devices:
        raise DeviceError(
            "Không thấy iPhone/iPad nào. Kiểm tra: cáp, usbmuxd đang chạy, "
            "đã mở khoá máy và bấm 'Tin cậy máy tính này'.")
    if len(devices) > 1:
        names = ", ".join(f"{d.get('DeviceName')} ({d['UniqueDeviceID']})" for d in devices)
        raise DeviceError(f"Có nhiều thiết bị, hãy chọn bằng --udid: {names}")
    return devices[0]


def _tailscale_devices(udid: str | None) -> list[dict]:
    from . import tailscale

    out = []
    for u, e in tailscale.devices().items():
        if not udid or u.lower() == udid.lower():
            log(f"• Đang tìm {e['name']} qua Tailscale...")
            if tailscale.connect(u, scan=True) is not None:
                out.append({"UniqueDeviceID": u, "DeviceName": e["name"]})
    return out


def install(ipa_path: str, udid: str) -> None:
    cmd = _pmd3() + ["apps", "install", ipa_path, *_target(udid)]
    res = subprocess.run(cmd)
    if res.returncode == 0:
        return
    ideviceinstaller = shutil.which("ideviceinstaller")
    if ideviceinstaller and not is_wireless(udid):
        print("pymobiledevice3 cài thất bại, thử ideviceinstaller...", file=sys.stderr)
        # Newer ideviceinstaller uses "install", older uses "-i".
        for args in (["-u", udid, "install", ipa_path], ["-u", udid, "-i", ipa_path]):
            if subprocess.run([ideviceinstaller] + args).returncode == 0:
                return
    raise DeviceError("Cài app thất bại (xem log ở trên).")


def installed_apps(udid: str) -> dict[str, dict] | None:
    """User apps on the device, {bundle id: Info.plist-like dict}; None if unknown."""
    global last_error
    last_error = ""
    try:
        out = subprocess.run(_pmd3() + ["apps", "list", "-t", "User", *_target(udid)],
                             capture_output=True, text=True, timeout=120)
        text = ANSI.sub("", out.stdout)
        data = json.loads(text[text.index("{"):]) if out.returncode == 0 else None
        if data is None:
            last_error = ANSI.sub("", out.stderr.strip())[-400:]
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    return data if isinstance(data, dict) else None


def push_document(udid: str, bundle_id: str, local: str, name: str) -> None:
    """Copy a file into an app's Documents folder (visible in the Files app)."""
    res = subprocess.run(_pmd3() + ["apps", "push", "--documents", *_target(udid),
                                    bundle_id, local, f"/Documents/{name}"], capture_output=True, text=True)
    if res.returncode != 0:
        detail = ANSI.sub("", res.stderr.strip() or res.stdout.strip())
        raise DeviceError(f"Không chép được {name} vào {bundle_id}:\n{detail[-800:]}")


def set_wifi_connections(udid: str, on: bool) -> None:
    """Let this computer reach the device over Wi-Fi. The device must be on USB."""
    res = subprocess.run(_pmd3() + ["lockdown", "wifi-connections", "on" if on else "off", "--udid", udid],
                         capture_output=True, text=True)
    if res.returncode != 0:
        detail = ANSI.sub("", res.stderr.strip() or res.stdout.strip())
        raise DeviceError(f"Không đổi được thiết lập Wi-Fi của máy:\n{detail[-800:]}")


def remote_pair(udid: str) -> None:
    """Create the RemotePairing record used over Tailscale. No prompt: the device already trusts us."""
    res = subprocess.run(_pmd3() + ["lockdown", "remotepairing", "--pair", *_target(udid)],
                         capture_output=True, text=True)
    if res.returncode != 0:
        detail = ANSI.sub("", res.stderr.strip() or res.stdout.strip())
        raise DeviceError(f"Không ghép đôi được. Mở khoá máy, cắm cáp rồi thử lại.\n{detail[-800:]}")


def remote_pairing_ports() -> list[int]:
    """RemotePairing ports announced on the local network (empty away from home)."""
    try:
        out = subprocess.run(_pmd3() + ["bonjour", "remotepairing"], capture_output=True, text=True, timeout=60)
        text = ANSI.sub("", out.stdout)
        return sorted({int(a["port"]) for a in json.loads(text[text.index("["):])})
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        return []
