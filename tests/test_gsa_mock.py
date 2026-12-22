"""Offline test of the Apple ID login flow against a mocked GrandSlam server.

It checks our side of SRP, spd decryption, 2FA routing and app-token
decryption. It cannot prove Apple's real server accepts us; that needs a
real account (see README "Đã kiểm thử những gì").
"""

import hashlib
import hmac
import os
import plistlib

import srp
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ipaload import gsa

srp.rfc5054_enable()
srp.no_username_in_x()


def _premaster(svr):
    from srp import _ctsrp

    S = svr.S
    return S.to_bytes((S.bit_length() + 7) // 8, "big") if isinstance(S, int) else _ctsrp.bn_to_bytes(S)

EMAIL = "test@example.com"
PASSWORD = "correct horse"


class FakeAnisette:
    routing_info = "17106176"

    sims = []

    def headers(self, sim=None):
        if sim:
            self.sims.append(sim)
        return {"X-Mme-Device-Id": "dev", "X-Apple-I-MD": "otp-resynced" if sim else "otp", "X-Apple-I-MD-M": "mid"}


class Resp:
    def __init__(self, content=b"", status=200):
        self.content = content
        self.status_code = status
        self.ok = status < 400
        self.text = content.decode(errors="replace")

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(self.status_code)


class FakeApple:
    """Implements just enough of gsa.apple.com."""

    def __init__(self, protocol="s2k", need_2fa=True, spd_key="K"):
        self.spd_key = spd_key
        self.protocol = protocol
        self.need_2fa = need_2fa
        self.salt = b"\x01" + os.urandom(15)  # the srp-lib verifier used here mishandles a 0x00 first byte
        self.iters = 1000
        self.sk = os.urandom(32)
        self.calls = []

    def _pw_key(self):
        d = hashlib.sha256(PASSWORD.encode()).digest()
        if self.protocol == "s2k_fo":
            d = d.hex().encode()
        return hashlib.pbkdf2_hmac("sha256", d, self.salt, self.iters, 32)

    def get(self, url, headers=None, timeout=None):
        self.calls.append(("GET", url, headers))
        if url == gsa.URL_BAG:
            bag = {"urls": {"gsService": "https://gsa/gs", "trustedDeviceSecondaryAuth": "https://gsa/td",
                            "validateCode": "https://gsa/vc", "secondaryAuth": "https://gsa/sa"}}
            return Resp(plistlib.dumps(bag))
        if url == "https://gsa/td":
            assert "X-Apple-Identity-Token" in headers
            return Resp(b"")
        if url == "https://gsa/vc":
            assert headers["security-code"] == "123456"
            self.need_2fa = False
            return Resp(plistlib.dumps({"ec": 0}))
        raise AssertionError(url)

    def post(self, url, data=None, headers=None, timeout=None, json=None):
        req = plistlib.loads(data)["Request"]
        self.calls.append(("POST", req["o"], req))
        if req["o"] == "init" and getattr(self, "want_resync", False):
            self.want_resync = False
            return Resp(plistlib.dumps({"Response": {"Status": {"ec": 0, "hsc": 434, "X-Apple-I-MD-DATA": b"SIMDATA"}}}))
        if req["o"] == "init":
            assert req["u"] == EMAIL and set(req["cpd"]) >= {"X-Apple-I-MD", "bootstrap"}
            self.verifier_key = self._vkey()
            self.svr = srp.Verifier(EMAIL.encode(), self.salt, self.verifier_key, req["A2k"],
                                    hash_alg=srp.SHA256, ng_type=srp.NG_2048)
            s, B = self.svr.get_challenge()
            return Resp(plistlib.dumps({"Response": {"s": s, "B": B, "i": self.iters, "c": "cookie",
                                                     "sp": self.protocol, "Status": {"ec": 0}}}))
        if req["o"] == "complete":
            assert req["c"] == "cookie"
            m2 = self.svr.verify_session(req["M1"])
            if m2 is None:
                return Resp(plistlib.dumps({"Response": {"Status": {"ec": -22406, "em": "bad password"}}}))
            K = self.svr.get_session_key() if self.spd_key == "K" else _premaster(self.svr)
            spd = plistlib.dumps({"adsid": "ADSID1", "GsIdmsToken": "IDMS", "sk": self.sk, "c": b"cc",
                                  "t": {"com.apple.gs.idms.pet": {"token": "pet"}}})
            key = hmac.new(K, b"extra data key:", hashlib.sha256).digest()
            iv = hmac.new(K, b"extra data iv:", hashlib.sha256).digest()[:16]
            p = padding.PKCS7(128).padder()
            enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
            ct = enc.update(p.update(spd) + p.finalize()) + enc.finalize()
            status = {"ec": 0}
            if self.need_2fa:
                status["au"] = "trustedDeviceSecondaryAuth"
            return Resp(plistlib.dumps({"Response": {"M2": m2, "spd": ct, "Status": status}}))
        if req["o"] == "apptokens":
            want = hmac.new(self.sk, b"apptokens" + b"ADSID1" + gsa.XCODE_APP.encode(), hashlib.sha256).digest()
            assert req["checksum"] == want and req["t"] == "IDMS"
            body = plistlib.dumps({"status-code": 200, "t": {gsa.XCODE_APP: {
                "token": "XCODE-TOKEN", "expiry": 1_900_000_000_000, "duration": 3600}}})
            iv = os.urandom(16)
            et = b"XYZ" + iv + AESGCM(self.sk).encrypt(iv, body, b"XYZ")
            return Resp(plistlib.dumps({"Response": {"et": et, "Status": {"ec": 0}}}))
        raise AssertionError(req["o"])

    def _vkey(self):
        # Independent re-statement of Apple's GSA variant:
        # x = SHA256(salt | SHA256(":" | pbkdf2_key)), v = g^x mod N (RFC 5054 2048-bit group)
        from srp._pysrp import get_ng
        N, g = get_ng(srp.NG_2048, None, None)
        inner = hashlib.sha256(b":" + self._pw_key()).digest()
        x = int.from_bytes(hashlib.sha256(self.salt + inner).digest(), "big")
        v = pow(g, x, N)
        return v.to_bytes((v.bit_length() + 7) // 8, "big")


def _run(protocol):
    fake = FakeApple(protocol)
    gs = gsa.GrandSlam(fake, {"client_info": "<MacBookPro>", "user_agent": "akd/1.0"})
    acct = gsa.AppleAccount(gs, FakeAnisette(), EMAIL)
    codes = []
    acct.login(PASSWORD, lambda prompt: codes.append(prompt) or "123456")
    assert codes, "2FA prompt expected"
    assert acct.spd["adsid"] == "ADSID1"
    tok = acct.app_token()
    assert tok["token"] == "XCODE-TOKEN" and tok["expiry"] == 1_900_000_000_000
    ops = [c[1] for c in fake.calls if c[0] == "POST"]
    assert ops == ["init", "complete", "init", "complete", "apptokens"], ops


def test_login_s2k():
    _run("s2k")


def test_login_s2k_fo():
    _run("s2k_fo")


def test_wrong_password():
    import pytest

    fake = FakeApple("s2k", need_2fa=False)
    gs = gsa.GrandSlam(fake, {"client_info": "x", "user_agent": "y"})
    acct = gsa.AppleAccount(gs, FakeAnisette(), EMAIL)
    with pytest.raises(gsa.AuthError):
        acct.login("wrong", lambda p: "000000")


def test_2fa_trigger_long_poll_timeout():
    """Apple can hold the trusted-device request open; we must still ask for the code."""
    import requests

    fake = FakeApple("s2k")
    orig = fake.get

    def get(url, headers=None, timeout=None):
        if url == "https://gsa/td":
            raise requests.Timeout("long poll")
        return orig(url, headers, timeout)

    fake.get = get
    gs = gsa.GrandSlam(fake, {"client_info": "x", "user_agent": "y"})
    acct = gsa.AppleAccount(gs, FakeAnisette(), EMAIL)
    acct.login(PASSWORD, lambda p: "123456")
    assert acct.spd["adsid"] == "ADSID1"


def test_spd_keyed_with_premaster():
    fake = FakeApple("s2k", need_2fa=False, spd_key="S")
    gs = gsa.GrandSlam(fake, {"client_info": "x", "user_agent": "y"})
    acct = gsa.AppleAccount(gs, FakeAnisette(), EMAIL)
    acct.login(PASSWORD, lambda p: "000000")
    assert acct.spd["adsid"] == "ADSID1"


def test_anisette_resync_434():
    fake = FakeApple("s2k", need_2fa=False)
    fake.want_resync = True
    ani = FakeAnisette()
    ani.sims = []
    gs = gsa.GrandSlam(fake, {"client_info": "x", "user_agent": "y"})
    acct = gsa.AppleAccount(gs, ani, EMAIL)
    acct.login(PASSWORD, lambda p: "0")
    assert ani.sims == ["U0lNREFUQQ=="]  # base64("SIMDATA")
    inits = [c[2] for c in fake.calls if c[0] == "POST" and c[1] == "init"]
    assert inits[-1]["cpd"]["X-Apple-I-MD"] == "otp-resynced"
