"""Renewal: right identity, right apps, right message (Apple + device mocked), and the plug-in listener."""

import datetime as dt
import plistlib
import socket
import struct
import threading

import pytest
import requests

import ipaload.device
import ipaload.renew
import ipaload.session
import ipaload.signer
from ipaload import auto, cli, library
from ipaload.session import LoginNeeded
from tests.test_flow import TEAM, FakeDev
from tests.test_ipa_sign import _macho, _make_ipa

UDID = "00008103-AAA"
NOW = dt.datetime.now(dt.timezone.utc)


class Dev(FakeDev):
    life = dt.timedelta(days=7)

    def __init__(self):
        super().__init__()
        self.certs = []

    def download_profile(self, team, app_id_id):
        exp = (NOW + self.life).replace(tzinfo=None)
        return b"\x30junk" + plistlib.dumps({"ExpirationDate": exp}) + b"trailer"


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("IPALOAD_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZSIGN", "/bin/true")
    monkeypatch.delenv("IPALOAD_APPLE_ID", raising=False)

    class W:
        dev, error = Dev(), {}
        signed, notes, emails = [], [], []
        apps: dict | None = {}
        ipa = tmp_path / "app.ipa"

    W.signed, W.notes, W.emails, W.apps, W.error = [], [], [], {}, {}

    class Sess:
        interactive = True

        def __init__(self, email, anisette, log=print):
            self.email = email
            W.emails.append(email)

        def call(self, fn):
            if self.email in W.error:
                assert not self.interactive
                raise W.error[self.email]
            return fn(W.dev)

    def fake_sign(src, out, key, cert, prof, bundle_id, strip_extensions=True):
        W.signed.append((bundle_id, strip_extensions, open(src, "rb").read()))
        open(out, "wb").write(b"signed")

    def fake_install(path, udid):
        W.apps[W.signed[-1][0]] = {}

    monkeypatch.setattr(ipaload.session, "Session", Sess)
    monkeypatch.setattr(ipaload.signer, "sign_ipa", fake_sign)
    monkeypatch.setattr(ipaload.device, "pick_device", lambda udid, **kw: {"UniqueDeviceID": UDID, "DeviceName": "iPad"})
    monkeypatch.setattr(ipaload.device, "installed_apps", lambda udid: W.apps)
    monkeypatch.setattr(ipaload.device, "install", fake_install)
    monkeypatch.setattr(ipaload.renew, "notify", lambda *a: W.notes.append(a))
    _make_ipa(W.ipa, _macho(cryptid=0))
    return W


def _install(world, *extra, apple_id="me@example.com"):
    assert cli.main(["install", str(world.ipa), "--apple-id", apple_id, *extra]) == 0


def _age(days_left, bundle_id=None):
    for e in library.load():
        if bundle_id in (None, e["bundle_id"]):
            library.set_expiry(e, NOW + dt.timedelta(days=days_left))


def _auto(*extra):
    return cli.main(["renew", "--auto", "--udid", UDID, *extra])


def test_same_identity_from_kept_ipa(world):
    original = world.ipa.read_bytes()
    _install(world, "--bundle-id", "com.old.id", "--keep-extensions", apple_id="other@example.com")
    _install(world)
    world.ipa.unlink()  # the original in ~/Downloads may be gone
    _age(1, "com.old.id")
    world.signed.clear(), world.emails.clear()

    assert _auto() == 0
    # Only the one about to expire, with its own bundle id, Apple ID and options.
    assert world.signed == [("com.old.id", False, original)]
    assert world.emails == ["other@example.com"]
    assert len(world.dev.app_ids) == 2
    left = {e["bundle_id"]: library.expiry(e) - NOW for e in library.load()}
    assert all(v > dt.timedelta(days=6) for v in left.values())
    title, body, urgency = world.notes[-1]
    assert "1/1" in title and "Demo App" in body and urgency == "normal"

    world.signed.clear(), world.notes.clear()
    assert _auto() == 0 and not world.signed
    assert world.notes[-1][0] == "Chưa app nào cần gia hạn"
    world.notes.clear()
    assert _auto("--quiet") == 0 and not world.notes
    assert cli.main(["renew", "--auto", "--udid", UDID.replace("-", "")]) == 0 and world.notes


def test_threshold(world):
    _install(world)
    _age(3.5)
    world.signed.clear()
    assert _auto() == 0 and not world.signed
    assert _auto("--days", "4") == 0 and len(world.signed) == 1


def test_deleted_app_is_not_brought_back(world):
    _install(world)
    _age(-1)
    world.apps.clear(), world.signed.clear()
    assert _auto() == 0
    assert not world.signed and len(library.load()) == 1


def test_login_needed_is_reported_and_other_account_continues(world):
    _install(world, "--bundle-id", "com.a")
    _install(world, "--bundle-id", "com.b", apple_id="b@example.com")
    _age(1)
    world.signed.clear()
    world.error["me@example.com"] = LoginNeeded("2FA")
    assert _auto() == 1
    assert [s[0] for s in world.signed] == ["com.b"]
    title, body, urgency = world.notes[-1]
    assert title == "Apple đòi đăng nhập lại" and urgency == "critical"
    assert "me@example.com" in body and "ipaload renew" in body


def test_not_ready_and_offline_are_retried_silently_until_last_try(world):
    _install(world)
    _age(1)
    apps, world.apps = world.apps, None
    assert _auto() == 75 and not world.notes
    assert _auto("--last-try") == 75 and world.notes[-1][2] == "critical"
    world.apps = apps
    world.error["me@example.com"] = requests.ConnectionError("no network")
    world.notes.clear()
    assert _auto() == 75 and [n[0] for n in world.notes] == ["Đang gia hạn 1 app trên iPad"]
    assert _auto("--last-try") == 75 and "không kết nối được Apple" in world.notes[-1][1]


def test_profile_not_extended_is_not_installed(world, monkeypatch):
    _install(world)
    _age(1)
    world.signed.clear()
    monkeypatch.setattr(Dev, "life", dt.timedelta(days=1))
    assert _auto() == 1 and not world.signed
    assert "chưa cho thêm hạn" in world.notes[-1][1]


def test_kept_copies_are_pruned(world):
    _install(world)
    assert len(list(library.library_dir().iterdir())) == 1
    old = library.load()[0]["ipa"]
    _make_ipa(world.ipa, _macho(cryptid=0) + b"v2")
    _install(world)
    files = [f.name for f in library.library_dir().iterdir()]
    assert len(files) == 1 and files != [old]
    assert cli.main(["apps", "forget", f"com.example.demo.{TEAM}"]) == 0
    assert not list(library.library_dir().iterdir()) and not library.load()
    _install(world, "--no-keep")
    assert not library.load()


def test_unattended_session_never_prompts(tmp_path, monkeypatch):
    from ipaload.gsa import AppleAccount, AuthError

    monkeypatch.setenv("IPALOAD_HOME", str(tmp_path))
    monkeypatch.setattr(ipaload.session.Session, "_connect_from", lambda self, i: setattr(self, "gs", None))
    s = ipaload.session.Session("a@b.c", "http://x", log=lambda m: None)
    s.anisette, s.interactive = None, False
    with pytest.raises(LoginNeeded):
        s.dev()
    s._save({"spd": {"adsid": "1"}})

    def boom(err):
        def app_token(self):
            raise err
        monkeypatch.setattr(AppleAccount, "app_token", app_token)

    boom(requests.ConnectionError("offline"))
    with pytest.raises(requests.ConnectionError):  # not "please log in again"
        s.dev()
    boom(AuthError("expired"))
    with pytest.raises(LoginNeeded):
        s.dev()


# ---------------------------------------------------------------- listener ---
class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


class Proc:
    rc = None
    pid = 0

    def poll(self):
        return self.rc


def _attached(i=1, udid=UDID, kind="USB"):
    return {"MessageType": "Attached", "DeviceID": i, "Properties": {"SerialNumber": udid, "ConnectionType": kind}}


def test_watcher_retries_then_rechecks():
    calls, clock = [], Clock()

    def spawn(udid, quiet, last):
        calls.append((udid, quiet, last, Proc()))
        return calls[-1][3]

    w = auto.Watcher(spawn, clock)
    w.message(_attached(kind="Network"))
    assert not w.jobs
    w.message(_attached())
    w.tick()
    assert not calls  # settling
    clock.t += auto.SETTLE
    for n in range(5):
        w.tick()
        assert len(calls) == n + 1
        w.tick()
        assert len(calls) == n + 1  # still running
        calls[-1][3].rc = 75
        w.tick()
        clock.t += 60
    assert [c[2] for c in calls] == [False] * 4 + [True]
    clock.t += 3600
    w.tick()
    assert len(calls) == 5
    clock.t += auto.RECHECK
    w.tick()
    assert calls[5][:3] == (UDID, True, False)

    # Unplugged and plugged in again during a run: that run's result does not cancel the new check.
    w.message({"MessageType": "Detached", "DeviceID": 1})
    w.message(_attached(2))
    calls[5][3].rc = 0
    clock.t += auto.SETTLE
    w.tick()
    assert len(calls) == 7
    w.message({"MessageType": "Detached", "DeviceID": 2})
    calls[6][3].rc = 75
    w.tick()
    clock.t += 1e6
    w.tick()
    assert len(calls) == 7 and not w.jobs


def test_usbmux_protocol(tmp_path):
    path = str(tmp_path / "mux")
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(path)
    srv.listen()
    got = {}

    def packet(d):
        body = plistlib.dumps(d)
        return struct.pack("<IIII", 16 + len(body), 1, 8, 0) + body

    def serve():
        c, _ = srv.accept()
        size, version, kind, _tag = struct.unpack("<IIII", c.recv(16))
        got.update(plistlib.loads(c.recv(size - 16)), header=(version, kind))
        data = packet({"MessageType": "Result", "Number": 0}) + packet(_attached())
        c.sendall(data[:50])
        c.sendall(data[50:])
        c.close()

    t = threading.Thread(target=serve)
    t.start()
    mux, msgs = auto.Usbmux(path), []
    with pytest.raises(ConnectionError):
        while True:
            msgs += mux.read()
    t.join()
    mux.close(), srv.close()
    assert got["MessageType"] == "Listen" and got["header"] == (1, 8)
    assert [m["MessageType"] for m in msgs] == ["Result", "Attached"]


def test_unit_quoting(monkeypatch):
    monkeypatch.setenv("IPALOAD_HOME", "/tmp/a b%c")
    text = auto.unit_text()
    assert 'Environment="IPALOAD_HOME=/tmp/a b%%c"' in text and "-m ipaload auto run" in text
