"""Renew the apps ipaload installed: re-sign the kept IPA with the same identity and install it over the old one."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import os
import tempfile

import requests

from . import library, livecontainer, tailscale
from .notify import notify
from .storage import config_dir, load_config, write_json

DEFAULT_DAYS = 3
RETRY = 75  # exit code (EX_TEMPFAIL): device not ready or no network, worth trying again soon


def threshold(args) -> float:
    return args.days or load_config().get("renew_days") or DEFAULT_DAYS


def _names(entries: list[dict]) -> str:
    return ", ".join(e["name"] for e in entries)


def _renew_one(entry: dict, forced: bool, auto: bool, sessions: dict) -> str | None:
    """Returns an extra note for the user, if any."""
    from . import cli
    from .device import install

    path = library.ipa_path(entry)
    if not path.exists():
        raise RuntimeError("mất bản sao IPA, hãy cài lại một lần bằng `ipaload install`")
    args = argparse.Namespace(
        apple_id=entry["apple_id"], anisette=entry.get("anisette"), team=entry["team"],
        bundle_id=entry["bundle_id"], keep_extensions=entry["keep_extensions"], force=entry["force"],
        auto=auto, _sess=sessions.get(entry["apple_id"]),
        _old_expiry=None if forced else library.expiry(entry))
    info = cli._check_ipa(str(path), args.force)
    try:
        with tempfile.TemporaryDirectory(prefix="ipaload-") as tmp:
            out = os.path.join(tmp, "signed.ipa")
            signed = cli._prepare_signed_ipa(args, info, entry["udid"], entry["device"], out)
            cli.log(f"• Đang cài {entry['name']}...")
            install(out, entry["udid"])
    finally:
        sessions[entry["apple_id"]] = args._sess
    library.set_expiry(entry, signed.expires)
    if info.bundle_id == livecontainer.BUNDLE_ID:
        sent = load_config().get("livecontainer_cert", {}).get(entry["udid"])
        if sent != hashlib.sha256(signed.cert_der).hexdigest():
            return "Chứng chỉ đã đổi. Chạy `ipaload livecontainer --cert` rồi nhập lại trong LiveContainer."
    return None


def run(args) -> int:
    if not args.auto:
        return _run(args)
    try:
        return _run(args)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - nobody watches stderr, so say it on screen
        _tell(args, "Tự gia hạn app bị lỗi", f"{e}\nXem chi tiết: ipaload auto status", "critical")
        return 1


def _tell(args, title: str, body: str, urgency: str = "normal") -> None:
    print(f"{title}\n{body}", flush=True)
    if args.auto:
        write_json(config_dir() / "auto-last.json", {
            "time": dt.datetime.now().astimezone().strftime("%d/%m/%Y %H:%M"), "title": title, "body": body})
        notify(title, body, urgency)


def _run(args) -> int:
    from .cli import _local, log
    from .device import DeviceError, installed_apps, is_wireless, pick_device, use_wifi
    from .session import LoginNeeded, NoAnisette
    from .devservices import TokenExpired

    days = threshold(args)
    if args.wifi:
        use_wifi(args.udid)
    udid = args.udid if args.auto else pick_device(
        args.udid, tailscale_only=args.tailscale)["UniqueDeviceID"]
    wifi = is_wireless(udid)

    def plain(u: str) -> str:
        return u.replace("-", "").lower()  # old usbmuxd versions leave out the dash

    def mine() -> list[dict]:
        return [e for e in library.load() if plain(e["udid"]) == plain(udid)]

    if not mine():
        if not args.auto:
            print("Chưa có app nào được ghi nhớ cho thiết bị này. Hãy cài mỗi app một lần bằng `ipaload install`.")
        return 0

    with library.exclusive(log):
        entries = mine()  # read again: a manual install may have just finished
        due = [e for e in entries if args.all or library.is_due(e, days)]
        udid = entries[0]["udid"] if entries else udid
        gone: list[dict] = []
        if due:
            try:
                apps = installed_apps(udid)
            except DeviceError:
                apps = None
            if apps is None and args.wifi:  # not on this network: perhaps through Tailscale
                apps = tailscale.connect(udid, scan=True, unattended=args.auto)
            if apps is None:
                if not args.auto or args.last_try:
                    _tell(args, "Chưa gia hạn được app",
                          f"{_names(due)} sắp hết hạn nhưng không đọc được thiết bị. "
                          + ("Mở khoá máy và để cùng Wi-Fi với máy tính (hoặc bật Tailscale) trong 30 phút, "
                             "hoặc cắm cáp." if wifi else
                             "Mở khoá máy, bấm Tin cậy nếu được hỏi, rồi cắm lại cáp."), "critical")
                return RETRY
            # Never bring back an app the user has deleted.
            gone = [e for e in due if e["bundle_id"] not in apps]
            due = [e for e in due if e["bundle_id"] in apps]
        for e in gone:
            log(f"• Bỏ qua {e['name']}: không còn trên máy (xoá khỏi danh sách: ipaload apps forget {e['bundle_id']})")

        if not due:
            left = [x for e in entries if e not in gone and (x := library.expiry(e))]
            body = f"App hết hạn sớm nhất: {_local(min(left))}." if left else ""
            if args.auto and args.quiet:
                log("• Chưa app nào cần gia hạn.")
            else:
                _tell(args, "Chưa app nào cần gia hạn", body, "low")
            return 0

        device = due[0]["device"]
        if args.auto and not wifi:
            notify(f"Đang gia hạn {len(due)} app trên {device}", f"{_names(due)}. Đừng rút cáp.")
        done, notes, failed, waiting = [], [], [], []
        lost = False  # the device left the Wi-Fi or fell asleep half-way
        login: dict[str, list[dict]] = {}
        sessions: dict = {}
        for e in due:
            if e["apple_id"] in login:
                login[e["apple_id"]].append(e)
                continue
            log(f"\n== {e['name']} ({e['bundle_id']}) ==")
            try:
                note = _renew_one(e, args.all, args.auto, sessions)
                done.append(e)
                if note:
                    notes.append(f"{e['name']}: {note}")
            except (LoginNeeded, TokenExpired) as err:
                log(f"  ✗ {err}")
                login[e["apple_id"]] = [e]
            except (requests.RequestException, NoAnisette) as err:
                log(f"  ✗ {err}")
                waiting.append(e)
            except (Exception, SystemExit) as err:  # noqa: BLE001 - keep going with the other apps
                log(f"  ✗ {err}")
                if wifi and isinstance(err, DeviceError) and installed_apps(udid) is None:
                    lost = True
                    if not args.auto:
                        failed.append((e, "mất kết nối với máy. Mở khoá máy rồi thử lại, hoặc cắm cáp"))
                    break
                failed.append((e, str(err).strip().splitlines()[0][:200] if str(err).strip() else type(err).__name__))

    lines = []
    if done:
        fresh = {e["bundle_id"]: library.expiry(e) for e in mine()}
        known = [x for e in done if (x := fresh.get(e["bundle_id"]))]
        lines.append(f"✅ {_names(done)}" + (f" (dùng tới {_local(min(known))})" if known else ""))
    lines += [f"⚠ {n}" for n in notes]
    for email, apps_ in login.items():
        lines.append(f"🔑 {_names(apps_)}: Apple đòi đăng nhập lại {email} (mật khẩu và mã 2FA). "
                     "Mở terminal, chạy: ipaload renew")
    lines += [f"❌ {e['name']}: {msg}" for e, msg in failed]
    report_waiting = waiting and (not args.auto or args.last_try)
    if report_waiting:
        lines.append(f"❌ {_names(waiting)}: không kết nối được Apple. Kiểm tra mạng" + ("." if wifi else " rồi cắm lại cáp."))
    if lines:
        problem = login or failed or report_waiting or notes
        title = ("Apple đòi đăng nhập lại" if login else
                 f"Đã gia hạn {len(done)}/{len(due)} app trên {device}" if done else "Chưa gia hạn được app")
        _tell(args, title, "\n".join(lines), "critical" if problem else "normal")
    if waiting or lost:
        return RETRY
    return 1 if (login or failed) else 0
