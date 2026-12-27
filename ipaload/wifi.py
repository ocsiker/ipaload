"""`ipaload wifi`: reach a device over Wi-Fi after setting it up once over USB."""

from __future__ import annotations

from pathlib import Path

from . import device
from .storage import load_config, save_config, write_private


def enabled() -> list[str]:
    """UDIDs the user has switched Wi-Fi renewal on for."""
    return load_config().get("wifi_devices", [])


def _pair_dir() -> Path:
    """Where pymobiledevice3 looks for pairing records of its own."""
    from pymobiledevice3.common import get_home_folder

    return get_home_folder()


def _keep_pair_record(udid: str) -> None:
    """Copy the pairing record out of usbmuxd: distributions stop usbmuxd when the cable is
    unplugged, and its own copy may be readable by root only."""
    from .auto import read_pair_record

    path = _pair_dir() / f"{udid}.plist"
    write_private(path, read_pair_record(udid))


def on(args) -> None:
    dev = device.pick_device(args.udid, wifi=False)
    udid, name = dev["UniqueDeviceID"], dev.get("DeviceName") or "iPhone"
    device.set_wifi_connections(udid, True)
    _keep_pair_record(udid)
    cfg = load_config()
    cfg["wifi_devices"] = sorted({*cfg.get("wifi_devices", []), udid})
    save_config(cfg)
    print(f"✅ Đã bật Wi-Fi cho {name}. Rút cáp, để máy mở khoá và cùng mạng với máy tính, rồi kiểm tra: "
          "ipaload wifi status")


def off(args) -> None:
    udids = [u for u in enabled() if not args.udid or u.lower() == args.udid.lower()]
    if len(udids) != 1:
        raise SystemExit("Có nhiều thiết bị, hãy chọn bằng --udid: " + ", ".join(udids) if udids
                         else "Chưa bật Wi-Fi cho thiết bị nào.")
    cfg = load_config()
    cfg["wifi_devices"] = [u for u in enabled() if u != udids[0]]
    save_config(cfg)
    print(f"Đã tắt gia hạn qua Wi-Fi cho {udids[0]}. Gia hạn khi cắm cáp vẫn hoạt động.")


def status(args) -> None:
    wanted = enabled()
    if not wanted:
        print("Chưa bật Wi-Fi cho thiết bị nào. Cắm cáp rồi chạy: ipaload wifi on")
    print("Đang tìm thiết bị qua Wi-Fi...", flush=True)
    found = {d["UniqueDeviceID"]: d for d in device.list_wifi_devices()}
    for udid in wanted:
        d = found.get(udid)
        # Listing the apps proves the pairing works, not only that the device is visible.
        if d:
            device.use_wifi(udid)
        if d and device.installed_apps(udid) is not None:
            print(f"✅ {d.get('DeviceName')} ({udid}): kết nối được")
        elif d:
            print(f"⚠ {d.get('DeviceName')} ({udid}): thấy trên mạng nhưng không đọc được. "
                  "Mở khoá máy rồi thử lại; nếu vẫn lỗi, cắm cáp và chạy lại `ipaload wifi on`.")
        else:
            print(f"❌ {udid}: không thấy. Mở khoá máy và dùng cùng mạng với máy tính.")
    for udid, d in found.items():
        if udid not in wanted:
            print(f"•  {d.get('DeviceName')} ({udid}): thấy trên mạng, chưa bật (cắm cáp rồi chạy `ipaload wifi on`)")
