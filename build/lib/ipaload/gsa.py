"""Apple ID login via GrandSlam (gsa.apple.com), the same protocol Xcode uses.

Flow: SRP-6a "init"/"complete" -> optional 2FA -> "apptokens" to get the
com.apple.gs.xcode.auth token used by the developer-services API.
Protocol details follow the open-source implementations in AltSign,
Sideloader and isideload.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import plistlib
import sys
import time
from typing import Callable

import requests
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .anisette import AnisetteV3
from .srp6 import SrpClient

URL_BAG = "https://gsa.apple.com/grandslam/GsService2/lookup"
XCODE_APP = "com.apple.gs.xcode.auth"



class AuthError(RuntimeError):
    pass


class AppleHang(AuthError):
    """Apple accepted the connection but never answered (or reset it).
    In practice this means it distrusts the anisette data: try another server."""


def _debug(msg: str) -> None:
    if os.environ.get("IPALOAD_DEBUG"):
        print(f"[debug {time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def _fire(http, url: str, headers: dict) -> None:
    """Trigger a 2FA code. Apple may keep this request open (long poll) after the
    code has been pushed, so a timeout here is expected and harmless."""
    try:
        r = http.get(url, headers=headers, timeout=10)
        _debug(f"2FA trigger -> HTTP {r.status_code}")
        r.raise_for_status()
    except requests.Timeout:
        _debug("2FA trigger timed out (bình thường, mã vẫn được gửi)")


class GrandSlam:
    """HTTP client for gsa.apple.com with the headers Xcode sends."""

    def __init__(self, http: requests.Session, client_info: dict):
        self.http = http
        self.client_info = client_info
        self._bag: dict | None = None

    def base_headers(self, sms: bool = False) -> dict[str, str]:
        h = {
            "X-Mme-Client-Info": self.client_info["client_info"],
            "User-Agent": self.client_info["user_agent"],
            "X-Xcode-Version": "27.0 (27A5218g)",
            "X-Apple-App-Info": XCODE_APP,
            # Apple wants a fresh connection per request (isideload 0.6, AltSign PR #61).
            "Connection": "close",
        }
        if sms:
            h["Content-Type"] = "application/json"
            h["Accept"] = "application/json"
        else:
            h["Content-Type"] = "text/x-xml-plist"
            h["Accept"] = "text/x-xml-plist"
        return h

    def url(self, key: str) -> str:
        if self._bag is None:
            r = self.http.get(URL_BAG, headers=self.base_headers(), timeout=30)
            r.raise_for_status()
            self._bag = plistlib.loads(r.content)["urls"]
        return self._bag[key]

    def plist_request(self, url: str, body: dict, extra_headers: dict | None = None) -> dict:
        headers = self.base_headers()
        headers.update(extra_headers or {})
        op = body.get("Request", {}).get("o", url.rsplit("/", 1)[-1])
        _debug(f"POST {url} ({op})")
        t0 = time.time()
        for attempt in range(3):
            r = self.http.post(url, data=plistlib.dumps(body), headers=headers, timeout=(15, 40))
            _debug(f"  -> HTTP {r.status_code} sau {time.time() - t0:.1f}s")
            if r.status_code in (429, 503) and attempt < 2:
                time.sleep((2, 5)[attempt])
                continue
            break
        if r.status_code == 503:
            raise AuthError("Apple trả HTTP 503 (từ chối danh tính client). Hãy cập nhật ipaload.")
        r.raise_for_status()
        return plistlib.loads(r.content)["Response"]


def _check(resp: dict) -> dict:
    status = resp.get("Status", resp)
    ec = status.get("ec", 0)
    if ec:
        raise AuthError(f"Apple từ chối đăng nhập (mã {ec}): {status.get('em', 'không rõ lỗi')}")
    return resp


def _parse_plist(data: bytes):
    """plistlib, with a lenient fallback for values it refuses (odd dates etc.)."""
    try:
        return plistlib.loads(data)
    except Exception:  # noqa: BLE001
        if data.startswith(b"bplist"):
            raise
    import xml.etree.ElementTree as ET

    def conv(el):
        tag = el.tag
        if tag == "dict":
            kids = list(el)
            return {kids[i].text or "": conv(kids[i + 1]) for i in range(0, len(kids) - 1, 2)}
        if tag == "array":
            return [conv(c) for c in el]
        if tag == "data":
            return base64.b64decode("".join((el.text or "").split()))
        if tag == "integer":
            return int((el.text or "0").strip())
        if tag == "real":
            return float((el.text or "0").strip())
        if tag in ("true", "false"):
            return tag == "true"
        return el.text or ""

    root = ET.fromstring(data.lstrip())
    return conv(root[0] if root.tag == "plist" else root)


def _hmac(key: bytes, msg: bytes) -> bytes:
    return hmac.new(key, msg, hashlib.sha256).digest()


class AppleAccount:
    """A logged-in Apple ID session.

    `spd` holds adsid, GsIdmsToken, sk (session key) and c, which are all we
    need to mint app tokens later without the password.
    """

    def __init__(self, gs: GrandSlam, anisette: AnisetteV3, email: str, spd: dict | None = None):
        self.gs = gs
        self.anisette = anisette
        self.email = email
        self.spd = spd or {}

    # -- helpers ------------------------------------------------------------
    def _cpd(self, sim: str | None = None) -> dict:
        cpd = {
            "bootstrap": "true",
            "icscrec": "true",
            "loc": "en_US",
            "pbe": "false",
            "prkgen": "true",
            "svct": "iCloud",
        }
        cpd.update(self.anisette.headers(sim) if sim else self.anisette.headers())
        return cpd

    def _2fa_headers(self) -> dict:
        h = self.anisette.headers()
        identity = f"{self.spd['adsid']}:{self.spd['GsIdmsToken']}"
        h["X-Apple-Identity-Token"] = base64.b64encode(identity.encode()).decode()
        h["X-Apple-I-MD-RINFO"] = self.anisette.routing_info
        return h

    # -- login --------------------------------------------------------------
    def _login_retry(self, password: str) -> str:
        try:
            return self._login_once(password)
        except (requests.Timeout, requests.ConnectionError) as e:
            _debug(f"{type(e).__name__}: {e}")
            raise AppleHang("Apple không trả lời bước xác thực mật khẩu") from e

    def login(self, password: str, ask_code: Callable[[str], str]) -> None:
        state = self._login_retry(password)
        for _ in range(5):
            if state == "ok":
                return
            if state == "trustedDeviceSecondaryAuth":
                self._trusted_device_2fa(ask_code)
            elif state == "codeAlreadySent":
                self._trusted_device_2fa(ask_code, trigger=False)
            elif state == "secondaryAuth":
                self._sms_2fa(ask_code)
            else:
                # Unknown extra step; fine if we already got a PET token.
                if self.spd.get("t", {}).get("com.apple.gs.idms.pet"):
                    return
                raise AuthError(f"Apple yêu cầu bước xác thực chưa hỗ trợ: {state}")
            state = self._login_retry(password)
        raise AuthError("Đăng nhập thất bại sau nhiều lần thử")

    def _login_once(self, password: str) -> str:
        gs_url = self.gs.url("gsService")
        cpd = self._cpd()
        usr = SrpClient(self.email.encode())
        a_pub = usr.A

        def init(cpd):
            return self.gs.plist_request(gs_url, {
                "Header": {"Version": "1.0.1"},
                "Request": {"A2k": a_pub, "cpd": cpd, "o": "init", "ps": ["s2k", "s2k_fo"], "u": self.email},
            })

        r1 = init(cpd)
        st = r1.get("Status", {})
        if st.get("hsc") == 434 and st.get("X-Apple-I-MD-DATA"):
            sim = st["X-Apple-I-MD-DATA"]
            sim = base64.b64encode(sim).decode() if isinstance(sim, bytes) else sim
            _debug("Apple yêu cầu resync anisette (hsc 434)")
            cpd = self._cpd(sim)
            r1 = init(cpd)
        _check(r1)
        sp = r1["sp"]
        _debug(f"init ok: protocol={sp}, iterations={r1['i']}, salt={len(r1['s'])}B, B={len(r1['B'])}B")
        if sp not in ("s2k", "s2k_fo"):
            raise AuthError(f"Giao thức SRP không hỗ trợ: {sp}")

        digest = hashlib.sha256(password.encode()).digest()
        if sp == "s2k_fo":
            digest = digest.hex().encode()
        pw_key = hashlib.pbkdf2_hmac("sha256", digest, r1["s"], r1["i"], 32)
        try:
            m1 = usr.process(pw_key, r1["s"], r1["B"])
        except ValueError as e:
            raise AuthError(str(e)) from e

        r2 = self.gs.plist_request(gs_url, {
            "Header": {"Version": "1.0.1"},
            "Request": {"M1": m1, "c": r1["c"], "cpd": cpd, "o": "complete", "u": self.email},
        }, {"Connection": "close"})
        _debug(f"complete trả lời: Status={r2.get('Status')}")
        _check(r2)
        if not usr.verify_m2(r2["M2"]):
            raise AuthError("Không xác minh được máy chủ Apple (M2 sai). Sai mật khẩu?")

        # Implementations disagree on which secret keys the spd blob: K = H(S)
        # (AltSign/pypush) or the raw premaster S (isideload). Try both.
        self.spd = None
        problems = []
        for label, key in (("K", usr.K), ("S", usr.S)):
            if not key:
                continue
            enc_key = _hmac(key, b"extra data key:")
            iv = _hmac(key, b"extra data iv:")[:16]
            dec = Cipher(algorithms.AES(enc_key), modes.CBC(iv)).decryptor()
            raw = dec.update(r2["spd"]) + dec.finalize()
            try:
                unpad = padding.PKCS7(128).unpadder()
                plain = unpad.update(raw) + unpad.finalize()
            except ValueError:
                problems.append(f"{label}: padding sai")
                continue
            try:
                self.spd = _parse_plist(plain)
                _debug(f"spd giải mã bằng khoá {label}")
                break
            except Exception as e:  # noqa: BLE001
                problems.append(f"{label}: đọc plist lỗi {type(e).__name__}: {e} (đầu dữ liệu {plain[:12]!r})")
        if self.spd is None:
            raise AuthError(f"Không giải mã được dữ liệu phiên (spd) từ Apple. Chi tiết: {'; '.join(problems)}")

        au = r2.get("Status", {}).get("au")
        if r2.get("Status", {}).get("hsc") == 409 and au == "trustedDeviceSecondaryAuth":
            au = "codeAlreadySent"  # Apple already pushed the code: don't trigger a second one
        _debug(f"login ok, bước tiếp theo: {au or 'không cần 2FA'}")
        if au in (None, "repair"):  # "repair" = account without 2FA set up
            return "ok"
        return au

    def _trusted_device_2fa(self, ask_code: Callable[[str], str], trigger: bool = True) -> None:
        if trigger:
            h = self.gs.base_headers()
            h.update(self._2fa_headers())
            _fire(self.gs.http, self.gs.url("trustedDeviceSecondaryAuth"), h)
        while True:
            code = ask_code(
                "Nhập mã 6 số trên thiết bị Apple (hoặc gõ 'gui' để gửi lại, 'sms' để nhận qua SMS).\n"
                "Không thấy thông báo? Trên iPhone: Cài đặt > [tên bạn] > Đăng nhập & Bảo mật > "
                "Xác thực hai yếu tố > Nhận mã xác minh.\nMã: ").strip().lower()
            if code == "gui":
                h = self.gs.base_headers()
                h.update(self._2fa_headers())
                _fire(self.gs.http, self.gs.url("trustedDeviceSecondaryAuth"), h)
                continue
            if code == "sms":
                self._sms_2fa(ask_code)
                return
            if code.isdigit() and len(code) == 6:
                break
            print("Mã phải gồm 6 chữ số.")
        h = self.gs.base_headers()
        h.update(self._2fa_headers())
        h["security-code"] = code
        r = self.gs.http.get(self.gs.url("validateCode"), headers=h, timeout=30)
        r.raise_for_status()
        _check(plistlib.loads(r.content))

    def _sms_2fa(self, ask_code: Callable[[str], str]) -> None:
        h = self.gs.base_headers(sms=True)
        h.update(self._2fa_headers())
        r = self.gs.http.put("https://gsa.apple.com/auth/verify/phone",
                             json={"phoneNumber": {"id": 1}, "mode": "sms"}, headers=h, timeout=30)
        _debug(f"yêu cầu SMS -> HTTP {r.status_code}")
        code = ask_code("Nhập mã 6 số Apple gửi qua SMS: ")
        h = self.gs.base_headers(sms=True)
        h.update(self._2fa_headers())
        body = {"securityCode": {"code": code.strip()}, "phoneNumber": {"id": 1}, "mode": "sms"}
        r = self.gs.http.post("https://gsa.apple.com/auth/verify/phone/securitycode",
                              json=body, headers=h, timeout=30)
        if not r.ok:
            raise AuthError(f"Mã SMS bị từ chối (HTTP {r.status_code}): {r.text[:300]}")

    # -- app token ----------------------------------------------------------
    def app_token(self, app: str = XCODE_APP) -> dict:
        """Return {"token", "expiry" (ms since epoch), "duration"} for `app`."""
        adsid = self.spd["adsid"]
        sk = self.spd["sk"]
        checksum = hmac.new(sk, b"apptokens" + adsid.encode() + app.encode(), hashlib.sha256).digest()
        resp = _check(self.gs.plist_request(self.gs.url("gsService"), {
            "Header": {"Version": "1.0.1"},
            "Request": {
                "app": [app], "c": self.spd["c"], "checksum": checksum, "cpd": self._cpd(),
                "o": "apptokens", "u": adsid, "t": self.spd["GsIdmsToken"],
            },
        }))
        et = resp["et"]
        if len(et) < 35 or et[:3] != b"XYZ":
            raise AuthError("Token mã hoá có định dạng lạ")
        # AES-256-GCM with a 16-byte nonce; header "XYZ" is the AAD.
        plain = AESGCM(sk).decrypt(et[3:19], et[19:], et[:3])
        _debug(f"app token: {len(plain)} byte, đầu = {plain[:24]!r}")
        try:
            tok = _parse_plist(plain.strip(b"\x00 \t\r\n").lstrip(b"\xef\xbb\xbf"))
        except Exception as e:  # noqa: BLE001
            raise AuthError(f"Không đọc được app token ({type(e).__name__}); "
                            f"đầu dữ liệu: {plain[:24]!r}") from e
        if int(tok.get("status-code", 0)) != 200:
            raise AuthError(f"Không lấy được app token (status {tok.get('status-code')})")
        t = tok["t"][app]
        return {"token": t["token"], "expiry": int(t.get("expiry", 0)), "duration": int(t.get("duration", 0))}
