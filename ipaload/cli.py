"""ipaload — sideload .ipa files onto an iPhone from Linux with a free Apple ID."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import os
import plistlib
import sys
import tempfile
from typing import NamedTuple

from . import __version__, library
from .ipa import read_ipa, safe_app_id_name
from .storage import load_config, save_config

MACHINE_NAME = "ipaload"


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- helpers ---
def _email(args) -> str:
    email = getattr(args, "apple_id", None) or os.environ.get("IPALOAD_APPLE_ID") or load_config().get("apple_id")
    if not email:
        email = input("Apple ID (email): ").strip()
    return email


def _session(args):
    if getattr(args, "_sess", None):
        return args._sess
    from .session import Session

    sess = Session(_email(args), args.anisette, log=log)
    if getattr(args, "auto", False):
        sess.interactive = False
    cfg = load_config()
    if not cfg.get("apple_id"):
        cfg["apple_id"] = sess.email
        save_config(cfg)
    args._sess = sess
    return sess


def _team(sess, wanted: str | None) -> str:
    teams = sess.call(lambda d: d.list_teams())
    if not teams:
        raise SystemExit("Tài khoản không có team nào. Hãy đăng nhập Xcode/developer.apple.com một lần để chấp nhận điều khoản.")
    if wanted:
        for t in teams:
            if t["teamId"] == wanted:
                return wanted
        raise SystemExit(f"Không có team {wanted}. Các team: {', '.join(t['teamId'] for t in teams)}")
    if len(teams) > 1:
        log("• Có nhiều team, dùng team đầu tiên (đổi bằng --team): " +
            ", ".join(f"{t['teamId']} ({t.get('name')})" for t in teams))
    return teams[0]["teamId"]


def _choose_revoke(certs: list[dict]) -> str | None:
    log("\n⚠ Apple ID miễn phí chỉ có tối đa 2 chứng chỉ phát triển và đã dùng hết.")
    log("  Thu hồi một chứng chỉ sẽ làm các app đã ký bằng nó (vd. AltStore/SideStore trên máy khác) không mở được nữa.")
    for i, c in enumerate(certs, 1):
        exp = c.get("expirationDate")
        log(f"  [{i}] {c.get('name')} — máy: {c.get('machineName')} — serial {c.get('serialNumber')} — hết hạn {exp}")
    ans = input("Chọn số để thu hồi (Enter để huỷ): ").strip()
    if not ans.isdigit() or not 1 <= int(ans) <= len(certs):
        return None
    return certs[int(ans) - 1]["serialNumber"]


def _profile_expiry(profile: bytes) -> dt.datetime | None:
    start, end = profile.find(b"<?xml"), profile.find(b"</plist>")
    if start < 0 or end < 0:
        return None
    exp = plistlib.loads(profile[start:end + len(b"</plist>")]).get("ExpirationDate")
    return exp.replace(tzinfo=dt.timezone.utc) if isinstance(exp, dt.datetime) else None  # plist dates are UTC


def _local(when: dt.datetime | None) -> str:
    return when.astimezone().strftime("%d/%m/%Y %H:%M") if when else "không rõ"


class Signed(NamedTuple):
    bundle_id: str
    key: object
    cert_der: bytes
    team_id: str
    expires: dt.datetime | None


class NotExtended(RuntimeError):
    """Apple handed out a profile that does not last longer than the installed one."""


def _prepare_signed_ipa(args, info, udid: str, device_name: str, out_path: str) -> Signed:
    """Sign `info` for the device."""
    from . import livecontainer as lc
    from .certs import cert_to_pem, get_certificate, load_or_create_key
    from .signer import find_zsign, sign_ipa
    from .storage import account_dir

    find_zsign()  # fail early, before touching the Apple account
    sess = _session(args)
    team_id = _team(sess, args.team)
    log(f"• Team: {team_id}")

    if sess.call(lambda d: d.ensure_device(team_id, udid, device_name)):
        log(f"• Đã đăng ký thiết bị {device_name} ({udid}) vào tài khoản.")

    key_path = account_dir(sess.email) / "key.pem"
    key = load_or_create_key(key_path)
    cert_der = sess.call(lambda d: get_certificate(
        d, team_id, key, MACHINE_NAME, (lambda certs: None) if getattr(args, "auto", False) else _choose_revoke))
    log("• Đã có chứng chỉ phát triển.")

    new_id = args.bundle_id or (info.bundle_id if info.bundle_id.endswith("." + team_id)
                                else f"{info.bundle_id}.{team_id}")

    def ensure_app_id(d):
        listing = d.list_app_ids(team_id)
        for a in listing.get("appIds", []):
            if a["identifier"] == new_id:
                return a
        avail = listing.get("availableQuantity")
        if avail is not None and avail < 1:
            raise SystemExit(
                "Hết lượt tạo App ID (Apple ID miễn phí: 10 App ID / 7 ngày). "
                "Chờ vài ngày, hoặc xoá App ID cũ bằng `ipaload appids delete` (không hoàn lại lượt ngay).")
        log(f"• Tạo App ID {new_id}")
        return d.add_app_id(team_id, new_id, safe_app_id_name(info.name))

    app_id = sess.call(ensure_app_id)
    is_lc = info.bundle_id == lc.BUNDLE_ID
    group = lc.group_identifier(new_id)
    if is_lc:
        sess.call(lambda d: d.ensure_app_group(team_id, app_id, group, "LiveContainer"))
        log(f"• App Group cho LiveContainer: {group}")
    profile = sess.call(lambda d: d.download_profile(team_id, app_id["appIdId"]))
    expires = _profile_expiry(profile)
    log(f"• Đã tải provisioning profile (hết hạn: {_local(expires)}).")
    old = getattr(args, "_old_expiry", None)
    if old and expires and expires - old < dt.timedelta(hours=1):
        raise NotExtended(f"Apple chưa cho thêm hạn (vẫn hết hạn {_local(expires)})")

    with tempfile.TemporaryDirectory(prefix="ipaload-") as tmp:
        cert_path = os.path.join(tmp, "cert.pem")
        prof_path = os.path.join(tmp, "embedded.mobileprovision")
        with open(cert_path, "wb") as fh:
            fh.write(cert_to_pem(cert_der))
        with open(prof_path, "wb") as fh:
            fh.write(profile)
        extra = {}
        if is_lc:
            extra["entitlements"] = os.path.join(tmp, "entitlements.plist")
            with open(extra["entitlements"], "wb") as fh:
                fh.write(lc.entitlements(profile, team_id, group))
        log("• Đang ký bằng zsign...")
        sign_ipa(info.path, out_path, str(key_path), cert_path, prof_path, new_id,
                 strip_extensions=not args.keep_extensions, **extra)
    log(f"• Đã ký: {out_path} (bundle id {new_id})")
    return Signed(new_id, key, cert_der, team_id, expires)


def _remember(args, info, signed: Signed, dev: dict) -> None:
    """Record a finished install for `ipaload renew`. Never fails the install itself."""
    try:
        library.remember(info.path, udid=dev["UniqueDeviceID"], bundle_id=signed.bundle_id, expires=signed.expires,
                         device=dev.get("DeviceName") or "iPhone", name=info.name, version=info.version,
                         apple_id=args._sess.email, team=signed.team_id, anisette=args.anisette,
                         keep_extensions=args.keep_extensions, force=args.force)
    except OSError as e:
        log(f"⚠ Không giữ được bản sao IPA để tự gia hạn: {e}")


def _check_ipa(path: str, force: bool):
    info = read_ipa(path)
    if info.encrypted and not force:
        raise SystemExit(
            "IPA này đang bị mã hoá FairPlay (tải thẳng từ App Store). Cài sẽ thất bại hoặc app crash. "
            "Cần IPA đã giải mã. Dùng --force nếu bạn chắc chắn.")
    return info


# --------------------------------------------------------------- commands ---
def cmd_devices(args) -> None:
    from .device import DeviceError, list_devices, list_wifi_devices

    try:
        devs = list_devices()
    except DeviceError as e:
        log(str(e))
        devs = []
    if not devs:
        print("Không có thiết bị nào qua USB.")
    for d in devs:
        print(f"{d['UniqueDeviceID']}  {d.get('DeviceName')}  iOS {d.get('ProductVersion')}  {d.get('ProductType')}")
    usb = {d["UniqueDeviceID"] for d in devs}
    for d in list_wifi_devices():
        if d["UniqueDeviceID"] not in usb:
            print(f"{d['UniqueDeviceID']}  {d.get('DeviceName')}  iOS {d.get('ProductVersion')}  "
                  f"{d.get('ProductType')}  (Wi-Fi)")


def cmd_info(args) -> None:
    i = read_ipa(args.ipa)
    print(f"Tên:          {i.name}")
    print(f"Bundle ID:    {i.bundle_id}")
    print(f"Phiên bản:    {i.version}")
    print(f"iOS tối thiểu: {i.min_os}")
    print(f"Extensions:   {', '.join(i.extensions) or 'không'}")
    print(f"Watch app:    {'có' if i.has_watch_app else 'không'}")
    enc = {True: "CÓ (không cài được)", False: "không", None: "không rõ"}[i.encrypted]
    print(f"Mã hoá FairPlay: {enc}")


def cmd_login(args) -> None:
    sess = _session(args)
    sess.login()
    cfg = load_config()
    cfg["apple_id"] = sess.email
    save_config(cfg)
    print(f"Đã lưu phiên đăng nhập cho {sess.email}. Mật khẩu không được lưu.")


def cmd_logout(args) -> None:
    from .storage import account_dir

    email = _email(args)
    (account_dir(email) / "session.plist").unlink(missing_ok=True)
    cfg = load_config()
    if cfg.get("apple_id") == email:
        cfg.pop("apple_id")
        save_config(cfg)
    print("Đã xoá phiên đăng nhập.")


def cmd_install(args) -> None:
    from .device import install, pick_device

    info = _check_ipa(args.ipa, args.force)
    if (info.extensions or info.has_watch_app) and not args.keep_extensions:
        log(f"• Sẽ bỏ {len(info.extensions)} extension{' + Watch app' if info.has_watch_app else ''} "
            "(Apple ID miễn phí giới hạn số App ID).")
    dev = pick_device(args.udid, tailscale_only=args.tailscale)
    udid, name = dev["UniqueDeviceID"], dev.get("DeviceName") or "iPhone"
    log(f"• Thiết bị: {name} (iOS {dev.get('ProductVersion')}, {udid})")

    out = args.output or os.path.join(tempfile.gettempdir(), f"ipaload-{os.getpid()}-signed.ipa")
    with library.exclusive(log):
        try:
            signed = _prepare_signed_ipa(args, info, udid, name, out)
            log("• Đang cài lên iPhone...")
            install(out, udid)
        finally:
            if not args.output and os.path.exists(out):
                os.remove(out)
        if args.no_keep:
            library.forget(signed.bundle_id, udid)
        else:
            _remember(args, info, signed, dev)
    print(f"\n✅ Đã cài {info.name}. Lần đầu mở app: Cài đặt > Cài đặt chung > Quản lý VPN & Thiết bị > "
          "tin cậy Apple ID của bạn. iOS 16+ cần bật Chế độ nhà phát triển. App hết hạn sau 7 ngày." +
          ("" if args.no_keep else " Gia hạn: `ipaload renew`, hoặc `ipaload auto enable` để tự gia hạn khi cắm cáp."))


def _choose_app_id(sess, team_id: str, apps: dict) -> str | None:
    """No LiveContainer yet: None for a new App ID, or an old one to reuse when none are left."""
    from .livecontainer import BUNDLE_ID

    data = sess.call(lambda d: d.list_app_ids(team_id))
    ids = data.get("appIds", [])
    avail = data.get("availableQuantity")
    if avail is None or avail > 0 or any(a["identifier"] == f"{BUNDLE_ID}.{team_id}" for a in ids):
        return None
    free = [a for a in ids if a["identifier"] not in apps and "*" not in a["identifier"]]
    if not free:
        raise SystemExit("Hết lượt tạo App ID, và mọi App ID cũ đều đang được app trên máy dùng. "
                         "Xoá bớt một app trên máy rồi chạy lại.")
    log("\n⚠ Đã hết lượt tạo App ID mới. LiveContainer có thể dùng lại một App ID cũ, "
        "của app hiện KHÔNG có trên máy này:")
    for i, a in enumerate(free, 1):
        log(f"  [{i}] {a['identifier']}  ({a.get('name')})")
    ans = input("Chọn số để dùng lại (Enter để huỷ): ").strip()
    if not ans.isdigit() or not 1 <= int(ans) <= len(free):
        raise SystemExit("Đã huỷ.")
    return free[int(ans) - 1]["identifier"]


def _push_guest_apps(udid: str, bundle_id: str, paths: list[str]) -> None:
    from .device import push_document

    for path in paths:
        log(f"• Đang chép {os.path.basename(path)} vào LiveContainer...")
        push_document(udid, bundle_id, path, os.path.basename(path))


def cmd_livecontainer(args) -> None:
    from . import livecontainer as lc
    from .device import install, installed_apps, pick_device, push_document
    from .storage import config_dir, http_session

    for path in args.add:
        _check_ipa(path, args.force)  # refuse encrypted guests before doing any work
    dev = pick_device(args.udid)
    udid, name = dev["UniqueDeviceID"], dev.get("DeviceName") or "iPhone"
    log(f"• Thiết bị: {name} (iOS {dev.get('ProductVersion')}, {udid})")
    apps = installed_apps(udid)
    if apps is None:
        raise SystemExit("Không đọc được danh sách app trên máy. Mở khoá máy, cắm lại cáp rồi thử lại.")
    current = lc.find_installed(apps)

    if args.add_only:
        if not args.add:
            raise SystemExit("--add-only cần ít nhất một --add APP.ipa")
        if not current:
            raise SystemExit("Chưa có LiveContainer trên máy. Bỏ --add-only để cài.")
        _push_guest_apps(udid, current, args.add)
        print("✅ Đã chép. Trong LiveContainer: bấm + rồi chọn IPA trong Tệp > Trên iPad/iPhone > LiveContainer.")
        return

    if args.bundle_id and args.bundle_id in apps and args.bundle_id != current:
        raise SystemExit(f"{args.bundle_id} đang là app {apps[args.bundle_id].get('CFBundleDisplayName')} trên máy. "
                         "Cài sẽ ghi đè app đó, nên hãy xoá nó trước hoặc chọn bundle id khác.")
    ipa = args.ipa
    if not ipa:
        ipa = str(config_dir() / f"LiveContainer-{args.channel}.ipa")
        log(f"• Tải LiveContainer ({args.channel}) từ {lc.RELEASES[args.channel]}")
        lc.download(args.channel, config_dir() / f"LiveContainer-{args.channel}.ipa", http_session())
    info = _check_ipa(ipa, args.force)
    if info.bundle_id != lc.BUNDLE_ID:
        raise SystemExit(f"{ipa} không phải LiveContainer (bundle id {info.bundle_id}).")
    log(f"• LiveContainer {info.version}")

    if not args.bundle_id:
        if current:
            args.bundle_id = current  # same id = update in place, guest apps and data are kept
        else:
            sess = _session(args)
            team_id = _team(sess, args.team)
            mine = [a for b, a in apps.items() if b.endswith("." + team_id)]
            if len(mine) >= 3:
                log("⚠ Trên máy đã có " + str(len(mine)) + " app ký bằng Apple ID này: " +
                    ", ".join(str(a.get("CFBundleDisplayName") or a.get("CFBundleName")) for a in mine))
                raise SystemExit("Apple ID miễn phí chỉ cho 3 app cùng lúc, tính cả LiveContainer. "
                                 "Xoá bớt một app trên máy (dữ liệu của nó sẽ mất) rồi chạy lại.")
            args.bundle_id = _choose_app_id(sess, team_id, apps)

    with library.exclusive(log), tempfile.TemporaryDirectory(prefix="ipaload-") as tmp:
        out = os.path.join(tmp, "signed.ipa")
        signed = _prepare_signed_ipa(args, info, udid, name, out)
        bundle_id, key, cert_der = signed.bundle_id, signed.key, signed.cert_der
        log("• Đang cài lên máy...")
        install(out, udid)
        _remember(args, info, signed, dev)
        # The key only travels when LiveContainer does not have this certificate yet.
        fingerprint = hashlib.sha256(cert_der).hexdigest()
        cfg = load_config()
        sent = cfg.setdefault("livecontainer_cert", {})
        send_cert = args.cert or not current or sent.get(udid) != fingerprint
        if send_cert:
            password = lc.new_password()
            p12 = os.path.join(tmp, lc.P12_NAME)
            with open(p12, "wb") as fh:
                fh.write(lc.make_p12(key, cert_der, password))
            log("• Đang chép chứng chỉ vào LiveContainer...")
            push_document(udid, bundle_id, p12, lc.P12_NAME)
            sent[udid] = fingerprint
            save_config(cfg)
    _push_guest_apps(udid, bundle_id, args.add)
    if not send_cert:
        print(f"\n✅ Đã gia hạn LiveContainer {info.version}. App và dữ liệu bên trong vẫn giữ nguyên. "
              "(Nếu LiveContainer báo thiếu chứng chỉ, chạy lại với --cert.)")
        return
    print(f"""
✅ Đã cài LiveContainer {info.version}. Làm tiếp trên máy:
  1. Nếu app chưa mở được: Cài đặt > Cài đặt chung > VPN & Quản lý thiết bị > tin cậy Apple ID của bạn.
  2. Mở LiveContainer > Settings > Import Certificate (Nhập chứng chỉ; nếu thấy Remove Certificate thì bấm nó trước),
     chọn Trên iPad/iPhone > LiveContainer > {lc.P12_NAME}
     Mật khẩu: {password}
  3. Settings > JIT-Less Mode Diagnose > Test JIT-Less Mode: phải báo "Test Passed".
  4. Xoá {lc.P12_NAME} trong ứng dụng Tệp (file này chứa khoá ký của bạn).
  5. Tab Apps > dấu + > chọn IPA để thêm app.""")


def _days(text: str) -> float:
    value = float(text)
    if not 0 < value < 7:
        raise argparse.ArgumentTypeError("phải lớn hơn 0 và nhỏ hơn 7")
    return value


def cmd_renew(args) -> int:
    from .renew import run

    return run(args)


def cmd_apps(args) -> None:
    if args.action == "forget":
        if not args.bundle_id:
            raise SystemExit("Cần bundle id: ipaload apps forget BUNDLE_ID")
        with library.exclusive(log):
            n = library.forget(args.bundle_id, args.udid)
        print(f"Đã bỏ {n} app khỏi danh sách gia hạn và xoá bản sao IPA. App trên máy không bị đụng tới."
              if n else f"Không có {args.bundle_id} trong danh sách.")
        return
    entries = [e for e in library.load() if not args.udid or e["udid"].lower() == args.udid.lower()]
    if not entries:
        print("Chưa có app nào. Mỗi app cần cài một lần bằng `ipaload install` (bản 0.4.0 trở lên) để được ghi nhớ.")
    for e in entries:
        print(f"{e['name']} {e['version']}  hết hạn {_local(library.expiry(e))}\n"
              f"    {e['bundle_id']}  |  {e['device']} ({e['udid']})  |  {e['apple_id']}\n    {library.ipa_path(e)}")


def cmd_auto(args) -> int | None:
    from . import auto

    return {"enable": auto.enable, "disable": auto.disable, "status": auto.status,
            "run": auto.watch, "test-notify": auto.test_notify}[args.action](args)


def cmd_wifi(args) -> None:
    from . import wifi

    {"on": wifi.on, "off": wifi.off, "status": wifi.status}[args.action](args)


def cmd_tailscale(args) -> None:
    from . import tailscale

    {"on": tailscale.on, "off": tailscale.off, "status": tailscale.status}[args.action](args)


def cmd_sign(args) -> None:
    info = _check_ipa(args.ipa, args.force)
    udid, name = args.udid, "iPhone"
    if not udid:
        from .device import pick_device

        dev = pick_device(None)
        udid, name = dev["UniqueDeviceID"], dev.get("DeviceName") or "iPhone"
    _prepare_signed_ipa(args, info, udid, name, args.output)
    print(f"✅ {args.output}")


def cmd_certs(args) -> None:
    sess = _session(args)
    team_id = _team(sess, args.team)
    if args.action == "list":
        for c in sess.call(lambda d: d.list_certs(team_id)):
            print(f"{c.get('serialNumber')}  {c.get('name')}  máy={c.get('machineName')}  hết hạn={c.get('expirationDate')}")
    else:
        if not args.serial:
            raise SystemExit("Cần serial: ipaload certs revoke SERIAL")
        sess.call(lambda d: d.revoke_cert(team_id, args.serial))
        print("Đã thu hồi.")


def cmd_appids(args) -> None:
    sess = _session(args)
    team_id = _team(sess, args.team)
    if args.action == "list":
        data = sess.call(lambda d: d.list_app_ids(team_id))
        for a in data.get("appIds", []):
            print(f"{a['appIdId']}  {a['identifier']}  ({a.get('name')})  hết hạn={a.get('expirationDate')}")
        print(f"Còn trống: {data.get('availableQuantity')} / {data.get('maxQuantity')}")
    else:
        if not args.id:
            raise SystemExit("Cần appIdId: ipaload appids delete APPIDID")
        sess.call(lambda d: d.delete_app_id(team_id, args.id))
        print("Đã xoá App ID.")


def cmd_doctor(args) -> None:
    """Check every dependency without touching an Apple ID."""
    ok = True

    def check(label, fn):
        nonlocal ok
        try:
            detail = fn()
            print(f"✅ {label}" + (f": {detail}" if detail else ""))
        except Exception as e:  # noqa: BLE001
            ok = False
            print(f"❌ {label}: {e}")

    from .anisette import AnisetteV3
    from .device import list_devices
    from .gsa import GrandSlam
    from .signer import find_zsign
    from .storage import config_dir, http_session

    check("zsign", find_zsign)
    check("usbmuxd / iPhone", lambda: ", ".join(
        f"{d.get('DeviceName')} iOS {d.get('ProductVersion')}" for d in list_devices()) or "chưa cắm iPhone nào")
    from .session import PUBLIC_ANISETTE

    http = http_session()
    explicit = args.anisette or os.environ.get("IPALOAD_ANISETTE")
    servers = [explicit.rstrip("/")] if explicit else ["local"] + PUBLIC_ANISETTE
    good = []

    def probe(url):
        import hashlib

        if url == "local":
            from .anisette import LocalAnisette

            a = LocalAnisette(config_dir())
            a.headers()
            GrandSlam(http, a.client_info()).url("gsService")
            good.append(url)
            return

        state = config_dir() / f"anisette2-{hashlib.sha256(url.encode()).hexdigest()[:10]}.json"
        a = AnisetteV3(url, state, http)
        gs = GrandSlam(http, a.client_info())
        gs.url("gsService")
        if not a.provisioned:
            a.provision(gs)
        a.headers()
        good.append(url)

    for url in servers:
        try:
            probe(url)
            print(f"✅ Anisette {url}")
        except Exception as e:  # noqa: BLE001
            print(f"⚠️  Anisette {url}: {type(e).__name__}: {str(e)[:100]}")
    if not good:
        ok = False
        print("❌ Không máy chủ anisette nào dùng được")
    if not ok:
        raise SystemExit(1)


# ------------------------------------------------------------------ main ---
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ipaload", description=__doc__)
    p.add_argument("--version", action="version", version=f"ipaload {__version__}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--apple-id", help="Email Apple ID (mặc định: lần đăng nhập trước)")
    common.add_argument("--anisette", help="'local' (tạo anisette ngay trên máy) hoặc URL máy chủ anisette v3")
    common.add_argument("--team", help="Team ID nếu tài khoản có nhiều team")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("devices", help="Liệt kê iPhone/iPad qua USB và Wi-Fi").set_defaults(fn=cmd_devices)
    s = sub.add_parser("doctor", help="Kiểm tra zsign, usbmuxd, anisette, mạng tới Apple")
    s.add_argument("--anisette", help="URL máy chủ anisette v3")
    s.set_defaults(fn=cmd_doctor)

    s = sub.add_parser("info", help="Xem thông tin file IPA")
    s.add_argument("ipa")
    s.set_defaults(fn=cmd_info)

    sub.add_parser("login", parents=[common], help="Đăng nhập Apple ID và lưu phiên").set_defaults(fn=cmd_login)
    sub.add_parser("logout", parents=[common], help="Xoá phiên đã lưu").set_defaults(fn=cmd_logout)

    for name, fn, hlp in (("install", cmd_install, "Ký và cài IPA lên iPhone qua USB"),
                          ("sign", cmd_sign, "Chỉ ký IPA, không cài")):
        s = sub.add_parser(name, parents=[common], help=hlp)
        s.add_argument("ipa")
        s.add_argument("--udid", help="UDID thiết bị (mặc định: chiếc duy nhất đang cắm)")
        s.add_argument("-o", "--output", required=(name == "sign"), help="Nơi lưu IPA đã ký")
        s.add_argument("--bundle-id", help="Bundle ID mới (mặc định: <gốc>.<TEAMID>)")
        s.add_argument("--keep-extensions", action="store_true",
                       help="Giữ app extension/Watch app (thường lỗi với Apple ID miễn phí)")
        s.add_argument("--force", action="store_true", help="Bỏ qua cảnh báo IPA bị mã hoá")
        if name == "install":
            s.add_argument("--tailscale", action="store_true", help="Chỉ đi qua Tailscale, kể cả khi đang ở nhà")
            s.add_argument("--no-keep", action="store_true", help="Không giữ bản sao IPA (app sẽ không tự gia hạn)")
        s.set_defaults(fn=fn)

    s = sub.add_parser("livecontainer", aliases=["lc"], parents=[common],
                       help="Cài LiveContainer để chạy nhiều app hơn giới hạn 3 app")
    s.add_argument("ipa", nargs="?", help="LiveContainer.ipa có sẵn (mặc định: tự tải bản chính thức)")
    s.add_argument("--channel", choices=["nightly", "stable"], default="nightly",
                   help="Bản tự tải (mặc định nightly: bản stable 3.8.0 bị lỗi trên iOS 27.2)")
    s.add_argument("--add", action="append", default=[], metavar="APP.ipa",
                   help="Chép IPA vào LiveContainer (dùng được nhiều lần)")
    s.add_argument("--cert", action="store_true", help="Chép lại chứng chỉ dù LiveContainer đã có")
    s.add_argument("--add-only", action="store_true", help="Chỉ chép các --add, không cài lại LiveContainer")
    s.add_argument("--udid", help="UDID thiết bị (mặc định: chiếc duy nhất đang cắm)")
    s.add_argument("--bundle-id", help="Dùng lại bundle id/App ID này cho LiveContainer")
    s.add_argument("--force", action="store_true", help="Bỏ qua cảnh báo IPA bị mã hoá")
    s.set_defaults(fn=cmd_livecontainer, keep_extensions=False)

    s = sub.add_parser("renew", help="Gia hạn các app sắp hết hạn (USB hoặc Wi-Fi)")
    s.add_argument("--udid", help="UDID thiết bị (mặc định: chiếc duy nhất đang cắm)")
    s.add_argument("--days", type=_days, help="Gia hạn app còn dưới số ngày này (mặc định 3)")
    s.add_argument("--tailscale", action="store_true", help="Chỉ đi qua Tailscale, kể cả khi đang ở nhà")
    s.add_argument("--all", action="store_true", help="Gia hạn mọi app, kể cả app còn hạn dài")
    for hidden in ("--auto", "--quiet", "--last-try", "--wifi"):  # used by `auto run`
        s.add_argument(hidden, action="store_true", help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_renew)

    s = sub.add_parser("apps", help="Các app ipaload đang giữ IPA để gia hạn")
    s.add_argument("action", choices=["list", "forget"], nargs="?", default="list")
    s.add_argument("bundle_id", nargs="?")
    s.add_argument("--udid", help="Chỉ áp dụng cho thiết bị này")
    s.set_defaults(fn=cmd_apps)

    s = sub.add_parser("wifi", help="Gia hạn và cài app qua Wi-Fi (bật một lần khi cắm cáp)")
    s.add_argument("action", choices=["on", "off", "status"], nargs="?", default="status")
    s.add_argument("--udid", help="UDID thiết bị (mặc định: chiếc duy nhất)")
    s.set_defaults(fn=cmd_wifi)

    s = sub.add_parser("tailscale", aliases=["ts"], help="Gia hạn và cài app qua Tailscale, khi máy ở Wi-Fi khác")
    s.add_argument("action", choices=["on", "off", "status"], nargs="?", default="status")
    s.add_argument("--udid", help="UDID thiết bị (mặc định: chiếc duy nhất)")
    s.add_argument("--ip", help="IP Tailscale của iPhone/iPad (mặc định: tự tìm)")
    s.set_defaults(fn=cmd_tailscale)

    s = sub.add_parser("auto", help="Tự gia hạn khi cắm cáp USB hoặc qua Wi-Fi")
    s.add_argument("action", choices=["enable", "disable", "status", "run", "test-notify"], nargs="?", default="status")
    s.add_argument("--days", type=_days, help="Gia hạn app còn dưới số ngày này (mặc định 3)")
    s.set_defaults(fn=cmd_auto)

    s = sub.add_parser("certs", parents=[common], help="Quản lý chứng chỉ phát triển")
    s.add_argument("action", choices=["list", "revoke"])
    s.add_argument("serial", nargs="?")
    s.set_defaults(fn=cmd_certs)

    s = sub.add_parser("appids", parents=[common], help="Quản lý App ID")
    s.add_argument("action", choices=["list", "delete"])
    s.add_argument("id", nargs="?")
    s.set_defaults(fn=cmd_appids)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args) or 0
    except KeyboardInterrupt:
        log("\nĐã huỷ.")
        return 130
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 - show a clean message, full trace with IPALOAD_DEBUG=1
        if os.environ.get("IPALOAD_DEBUG"):
            raise
        log(f"\n❌ Lỗi: {e}")
        return 1
