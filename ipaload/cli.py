"""ipaload — sideload .ipa files onto an iPhone from Linux with a free Apple ID."""

from __future__ import annotations

import argparse
import datetime as dt
import os
import plistlib
import sys
import tempfile

from . import __version__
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
    from .session import Session

    sess = Session(_email(args), args.anisette, log=log)
    cfg = load_config()
    if not cfg.get("apple_id"):
        cfg["apple_id"] = sess.email
        save_config(cfg)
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


def _profile_expiry(profile: bytes) -> str:
    start, end = profile.find(b"<?xml"), profile.find(b"</plist>")
    if start < 0 or end < 0:
        return "?"
    data = plistlib.loads(profile[start:end + len(b"</plist>")])
    exp = data.get("ExpirationDate")
    return exp.astimezone().strftime("%Y-%m-%d %H:%M") if isinstance(exp, dt.datetime) else "?"


def _prepare_signed_ipa(args, info, udid: str, device_name: str, out_path: str) -> None:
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
    cert_der = sess.call(lambda d: get_certificate(d, team_id, key, MACHINE_NAME, _choose_revoke))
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
    profile = sess.call(lambda d: d.download_profile(team_id, app_id["appIdId"]))
    log(f"• Đã tải provisioning profile (hết hạn: {_profile_expiry(profile)}).")

    with tempfile.TemporaryDirectory(prefix="ipaload-") as tmp:
        cert_path = os.path.join(tmp, "cert.pem")
        prof_path = os.path.join(tmp, "embedded.mobileprovision")
        with open(cert_path, "wb") as fh:
            fh.write(cert_to_pem(cert_der))
        with open(prof_path, "wb") as fh:
            fh.write(profile)
        log("• Đang ký bằng zsign...")
        sign_ipa(info.path, out_path, str(key_path), cert_path, prof_path, new_id,
                 strip_extensions=not args.keep_extensions)
    log(f"• Đã ký: {out_path} (bundle id {new_id})")


def _check_ipa(path: str, force: bool):
    info = read_ipa(path)
    if info.encrypted and not force:
        raise SystemExit(
            "IPA này đang bị mã hoá FairPlay (tải thẳng từ App Store). Cài sẽ thất bại hoặc app crash. "
            "Cần IPA đã giải mã. Dùng --force nếu bạn chắc chắn.")
    return info


# --------------------------------------------------------------- commands ---
def cmd_devices(args) -> None:
    from .device import list_devices

    devs = list_devices()
    if not devs:
        print("Không có thiết bị nào qua USB.")
    for d in devs:
        print(f"{d['UniqueDeviceID']}  {d.get('DeviceName')}  iOS {d.get('ProductVersion')}  {d.get('ProductType')}")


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
    dev = pick_device(args.udid)
    udid, name = dev["UniqueDeviceID"], dev.get("DeviceName") or "iPhone"
    log(f"• Thiết bị: {name} (iOS {dev.get('ProductVersion')}, {udid})")

    out = args.output or os.path.join(tempfile.gettempdir(), f"ipaload-{os.getpid()}-signed.ipa")
    try:
        _prepare_signed_ipa(args, info, udid, name, out)
        log("• Đang cài lên iPhone...")
        install(out, udid)
    finally:
        if not args.output and os.path.exists(out):
            os.remove(out)
    print(f"\n✅ Đã cài {info.name}. Lần đầu mở app: Cài đặt > Cài đặt chung > Quản lý VPN & Thiết bị > "
          "tin cậy Apple ID của bạn. iOS 16+ cần bật Chế độ nhà phát triển. App hết hạn sau 7 ngày, chạy lại lệnh để gia hạn.")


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

    sub.add_parser("devices", help="Liệt kê iPhone cắm USB").set_defaults(fn=cmd_devices)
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
        s.set_defaults(fn=fn)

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
        args.fn(args)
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
    return 0
