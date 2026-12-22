"""Talk to the iPhone over USB (usbmuxd) using pymobiledevice3's CLI,
with ideviceinstaller (libimobiledevice) as a fallback for installing."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys

ANSI = re.compile(r"\x1b\[[0-9;]*m")


class DeviceError(RuntimeError):
    pass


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
    text = ANSI.sub("", out.stdout).strip()
    start = text.find("[")
    try:
        devices = json.loads(text[start:]) if start >= 0 else []
    except json.JSONDecodeError as e:
        raise DeviceError(f"Không đọc được danh sách thiết bị: {text[:300]}") from e
    return [d for d in devices if isinstance(d, dict) and d.get("UniqueDeviceID")]


def pick_device(udid: str | None) -> dict:
    devices = list_devices()
    if udid:
        for d in devices:
            if d["UniqueDeviceID"].lower() == udid.lower():
                return d
        raise DeviceError(f"Không thấy thiết bị {udid}. Đã cắm cáp và bấm 'Tin cậy' trên iPhone chưa?")
    if not devices:
        raise DeviceError(
            "Không thấy iPhone nào qua USB. Kiểm tra: cáp, usbmuxd đang chạy, "
            "đã mở khoá máy và bấm 'Tin cậy máy tính này'.")
    if len(devices) > 1:
        names = ", ".join(f"{d.get('DeviceName')} ({d['UniqueDeviceID']})" for d in devices)
        raise DeviceError(f"Có nhiều thiết bị, hãy chọn bằng --udid: {names}")
    return devices[0]


def install(ipa_path: str, udid: str) -> None:
    cmd = _pmd3() + ["apps", "install", ipa_path, "--udid", udid]
    res = subprocess.run(cmd)
    if res.returncode == 0:
        return
    ideviceinstaller = shutil.which("ideviceinstaller")
    if ideviceinstaller:
        print("pymobiledevice3 cài thất bại, thử ideviceinstaller...", file=sys.stderr)
        # Newer ideviceinstaller uses "install", older uses "-i".
        for args in (["-u", udid, "install", ipa_path], ["-u", udid, "-i", ipa_path]):
            if subprocess.run([ideviceinstaller] + args).returncode == 0:
                return
    raise DeviceError("Cài app thất bại (xem log ở trên).")
