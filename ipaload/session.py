"""Glue: anisette + Apple ID login + cached developer-services token."""

from __future__ import annotations

import getpass
import hashlib
import os
import plistlib
import time
from typing import Callable

import requests

from .anisette import AnisetteV3, LocalAnisette
from .devservices import DevServices, TokenExpired
from .gsa import AppleAccount, AppleHang, AuthError, GrandSlam
from .storage import account_dir, config_dir, http_session, load_config, save_config, write_private

# Public anisette-v3 servers (from servers.sidestore.io), tried in order when
# --anisette is not given. The last one that worked is tried first next time.
PUBLIC_ANISETTE = [
    "https://ani.iloader.app",
    "https://ani.stikstore.app",
    "https://mac-ani.jkcoxson.com",
    "https://ani.sidestore.app",
    "https://ani.npeg.us",
    "https://ani.sidestore.zip",
    "https://ani.846969.xyz",
    "https://ani.sidestore.io",
]


class LoginNeeded(RuntimeError):
    """Apple wants the password or a 2FA code again and nobody is there to type it."""


class NoAnisette(RuntimeError):
    pass


def _ask_code(prompt: str) -> str:
    return input(prompt)


class Session:
    interactive = True  # False: raise LoginNeeded instead of asking for a password / code

    def __init__(self, email: str, anisette_url: str | None = None, log: Callable[[str], None] = print):
        self.email = email.strip()
        self.log = log
        self.http = http_session()
        explicit = anisette_url or os.environ.get("IPALOAD_ANISETTE")
        if explicit:
            self.servers = [explicit if explicit == "local" else explicit.rstrip("/")]
        else:
            last = load_config().get("anisette_last")
            order = PUBLIC_ANISETTE[:1] + ["local"] + PUBLIC_ANISETTE[1:]
            self.servers = ([last] if last else []) + [u for u in order if u != last]
        self.idx = -1
        self._connect_from(0)
        self.path = account_dir(self.email) / "session.plist"
        self._dev: DevServices | None = None

    # -- anisette server selection -------------------------------------------
    def _connect(self, url: str) -> None:
        if url == "local":
            anisette = LocalAnisette(config_dir())
            if not anisette.provisioned:
                self.log("  provisioning lần đầu (vài giây)...")
                anisette.provision()
            gs = GrandSlam(self.http, anisette.client_info())
            anisette.headers()
            self.anisette, self.gs = anisette, gs
            return
        state = config_dir() / f"anisette2-{hashlib.sha256(url.encode()).hexdigest()[:10]}.json"
        anisette = AnisetteV3(url, state, self.http)
        gs = GrandSlam(self.http, anisette.client_info())
        if not anisette.provisioned:
            self.log("  provisioning lần đầu...")
            anisette.provision(gs)
        anisette.headers()  # make sure the server really answers
        self.anisette, self.gs = anisette, gs

    def _connect_from(self, start: int) -> None:
        for i in range(start, len(self.servers)):
            url = self.servers[i]
            self.log(f"• Anisette: {'tạo trên máy này (local)' if url == 'local' else url}")
            try:
                self._connect(url)
                self.idx = i
                return
            except Exception as e:  # noqa: BLE001 - any failure: try the next server
                self.log(f"  ✗ không dùng được ({type(e).__name__}: {str(e)[:120]})")
        raise NoAnisette(
            "Không máy chủ anisette nào dùng được. Nếu tất cả đều bị Apple từ chối hoặc treo, "
            "có thể Apple đang tạm chặn IP của bạn do thử nhiều lần: chờ 30-60 phút rồi thử lại.")

    def _remember_server(self) -> None:
        cfg = load_config()
        if cfg.get("anisette_last") != self.anisette.url:
            cfg["anisette_last"] = self.anisette.url
            save_config(cfg)

    # -- cached state ---------------------------------------------------------
    def _load(self) -> dict:
        try:
            return plistlib.loads(self.path.read_bytes())
        except (FileNotFoundError, plistlib.InvalidFileException):
            return {}

    def _save(self, data: dict) -> None:
        write_private(self.path, plistlib.dumps(data, fmt=plistlib.FMT_BINARY))

    def logout(self) -> None:
        self.path.unlink(missing_ok=True)

    # -- login ----------------------------------------------------------------
    def login(self, password: str | None = None) -> AppleAccount:
        if not self.interactive:
            raise LoginNeeded(f"Apple đòi đăng nhập lại {self.email}")
        if password is None:
            password = os.environ.get("IPALOAD_APPLE_PASSWORD") or getpass.getpass(
                f"Mật khẩu Apple ID ({self.email}): ")
        if any(ord(ch) > 127 for ch in password) or password != password.strip():
            self.log("⚠ Mật khẩu vừa nhập có dấu cách ở đầu/cuối hoặc ký tự có dấu. Nếu bạn đang bật bộ gõ "
                     "tiếng Việt (ibus-bamboo, fcitx-unikey...), hãy tắt nó rồi nhập lại: bộ gõ có thể biến "
                     "'aa' thành 'â' mà bạn không thấy vì ô mật khẩu bị ẩn.")
        self.log(f"  (mật khẩu dài {len(password)} ký tự)")
        while True:
            acct = AppleAccount(self.gs, self.anisette, self.email)
            self.log("• Đang đăng nhập Apple ID...")
            try:
                acct.login(password, _ask_code)
                break
            except AppleHang:
                self.log("  ✗ Apple không trả lời với máy chủ anisette này, thử máy chủ khác...")
                if self.idx + 1 >= len(self.servers):
                    raise AuthError(
                        "Apple không trả lời với mọi máy chủ anisette đã thử. Có thể Apple đang tạm chặn "
                        "IP/tài khoản do thử nhiều lần: chờ 30-60 phút rồi thử lại.") from None
                self._connect_from(self.idx + 1)
        token = acct.app_token()
        self._save({"spd": acct.spd, "xcode": token})
        self._remember_server()
        self.log("• Đăng nhập thành công.")
        return acct

    def dev(self, force_refresh: bool = False) -> DevServices:
        if self._dev and not force_refresh:
            return self._dev
        data = self._load()
        spd, tok = data.get("spd"), data.get("xcode")
        now_ms = time.time() * 1000
        if tok and not force_refresh and tok.get("expiry", 0) - now_ms > 5 * 60 * 1000:
            pass  # cached token still good
        elif spd:
            try:
                tok = AppleAccount(self.gs, self.anisette, self.email, spd).app_token()
                self._save({"spd": spd, "xcode": tok})
            except (AuthError, requests.RequestException, KeyError) as e:
                if not self.interactive and isinstance(e, requests.RequestException):
                    raise  # the network is down, the login itself may still be fine
                self.log(f"• Phiên đăng nhập cũ không dùng được nữa ({e}).")
                spd = None
        if not spd or not tok:
            acct = self.login()
            spd, tok = acct.spd, self._load()["xcode"]
        self._dev = DevServices(self.gs, self.anisette, spd["adsid"], tok["token"])
        return self._dev

    def call(self, fn: Callable[[DevServices], object]):
        """Run fn(dev); if Apple says the token expired, refresh once and retry."""
        try:
            return fn(self.dev())
        except TokenExpired:
            self.log("• Token hết hạn, làm mới...")
            return fn(self.dev(force_refresh=True))
