"""LiveContainer: entitlements, .p12 export and the command flow (Apple + device mocked)."""

import datetime as dt
import os
import plistlib
import shutil
import subprocess
import zipfile

import pytest
from cryptography.hazmat.primitives.serialization import pkcs12

import ipaload.device
import ipaload.livecontainer as lc
import ipaload.session
import ipaload.signer
from ipaload import cli
from ipaload.devservices import APP_GROUPS_FEATURE, DevServices
from tests.test_flow import TEAM, FakeDev
from tests.test_ipa_sign import _identity, _macho

UDID = "00008103-AAA"
OLD = f"com.example.reader.{TEAM}"


def _lc_ipa(path, bundle_id=lc.BUNDLE_ID):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Payload/LiveContainer.app/Info.plist", plistlib.dumps({
            "CFBundleIdentifier": bundle_id, "CFBundleExecutable": "LiveContainer",
            "CFBundleName": "LiveContainer", "CFBundleShortVersionString": "3.8.16"}))
        zf.writestr("Payload/LiveContainer.app/LiveContainer", _macho(cryptid=0))


class LCDev(FakeDev):
    """An account with every App ID slot used up."""

    def __init__(self):
        super().__init__()
        self.certs = []
        self.app_ids = [{"appIdId": "A1", "identifier": OLD, "name": "Reader"},
                        {"appIdId": "A2", "identifier": f"com.google.ios.youtube.{TEAM}", "name": "YouTube"}]
        self.groups = {}

    def list_app_ids(self, team):
        return {"appIds": self.app_ids, "availableQuantity": 0, "maxQuantity": 10}

    def ensure_app_group(self, team, app_id, identifier, name):
        self.groups[app_id["appIdId"]] = identifier

    def download_profile(self, team, app_id_id):
        ident = next(a["identifier"] for a in self.app_ids if a["appIdId"] == app_id_id)
        return b"\x30junk" + plistlib.dumps({"ExpirationDate": dt.datetime(2030, 1, 1), "Entitlements": {
            "application-identifier": f"{team}.{ident}", "keychain-access-groups": [f"{team}.*"],
            "com.apple.security.application-groups": [self.groups[app_id_id]]}}) + b"trailer"


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("IPALOAD_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("IPALOAD_APPLE_ID", "x@example.com")
    monkeypatch.setenv("ZSIGN", "/bin/true")

    class W:
        dev = LCDev()
        apps = {f"com.google.ios.youtube.{TEAM}": {"CFBundleDisplayName": "YouTube", "CFBundleExecutable": "YouTube"}}
        pushed, ents, installed = {}, [], []
        ipa = str(tmp_path / "LiveContainer.ipa")

    W.pushed, W.ents, W.installed = {}, [], []
    W.apps = dict(W.apps)

    class Sess:
        def __init__(self, email, anisette, log=print):
            self.email = email

        def call(self, fn):
            return fn(W.dev)

    def fake_sign(src, out, key, cert, prof, bundle_id, strip_extensions=True, entitlements=None):
        W.ents.append(plistlib.load(open(entitlements, "rb")))
        W.installed.append(bundle_id)
        open(out, "wb").write(b"signed")

    monkeypatch.setattr(ipaload.session, "Session", Sess)
    monkeypatch.setattr(ipaload.signer, "sign_ipa", fake_sign)
    monkeypatch.setattr(ipaload.device, "pick_device", lambda udid, **kw: {"UniqueDeviceID": UDID, "DeviceName": "iPad"})
    monkeypatch.setattr(ipaload.device, "installed_apps", lambda udid: W.apps)
    monkeypatch.setattr(ipaload.device, "install", lambda path, udid: None)
    monkeypatch.setattr(ipaload.device, "push_document",
                        lambda udid, bid, local, name: W.pushed.update({(bid, name): open(local, "rb").read()}))
    monkeypatch.setattr("builtins.input", lambda prompt="": "1")
    _lc_ipa(W.ipa)
    return W


def test_install_reuses_app_id_and_exports_cert(world, capsys, tmp_path):
    guest = tmp_path / "Guest.ipa"
    _lc_ipa(guest, "com.example.guest")
    assert cli.main(["livecontainer", world.ipa, "--add", str(guest)]) == 0
    # YouTube is on the device, so only Reader's App ID was on offer.
    assert world.installed == [OLD]
    ent = world.ents[0]
    assert ent["com.apple.security.application-groups"] == [f"group.{OLD}"]
    groups = ent["keychain-access-groups"]
    assert len(groups) == 128 and groups[0] == f"{TEAM}.com.kdt.livecontainer.shared"
    assert groups[-1] == f"{TEAM}.com.kdt.livecontainer.shared.127"
    assert (OLD, "Guest.ipa") in world.pushed

    password = capsys.readouterr().out.split("Mật khẩu: ")[1].split()[0]
    key, cert, _ = pkcs12.load_key_and_certificates(world.pushed[(OLD, lc.P12_NAME)], password.encode())
    assert key.public_key().public_numbers() == cert.public_key().public_numbers()

    # Renewal: same bundle id is found on the device, and the key is not copied again.
    world.apps[OLD] = {"CFBundleExecutable": "LiveContainer"}
    world.pushed.clear()
    assert cli.main(["livecontainer", world.ipa]) == 0
    assert world.installed == [OLD, OLD] and not world.pushed
    assert cli.main(["livecontainer", world.ipa, "--cert"]) == 0
    assert (OLD, lc.P12_NAME) in world.pushed


def test_three_app_limit_and_overwrite_are_refused(world):
    with pytest.raises(SystemExit, match="ghi đè"):
        cli.main(["livecontainer", world.ipa, "--bundle-id", f"com.google.ios.youtube.{TEAM}"])
    for n in "ab":
        world.apps[f"com.{n}.{TEAM}"] = {"CFBundleDisplayName": n}
    with pytest.raises(SystemExit, match="3 app"):
        cli.main(["livecontainer", world.ipa])
    assert not world.installed


def test_plain_ipa_is_not_livecontainer(world, tmp_path):
    other = tmp_path / "o.ipa"
    _lc_ipa(other, "com.example.x")
    with pytest.raises(SystemExit, match="không phải LiveContainer"):
        cli.main(["livecontainer", str(other)])


def test_ensure_app_group_requests():
    calls = []

    class D(DevServices):
        def __init__(self):
            pass

        def request(self, action, body=None, platform="ios/"):
            calls.append((action, body))
            return {"applicationGroup": {"identifier": "group.x", "applicationGroup": "G1"}}

    D().ensure_app_group("T", {"appIdId": "A", "features": {}}, "group.x", "LC")
    assert [c[0] for c in calls] == ["listApplicationGroups", "addApplicationGroup", "updateAppId",
                                     "assignApplicationGroupToAppId"]
    assert calls[2][1][APP_GROUPS_FEATURE] is True and calls[3][1]["applicationGroups"] == "G1"


@pytest.mark.skipif(not (shutil.which("zsign") or os.environ.get("ZSIGN")) or not os.environ.get("LIVECONTAINER_IPA"),
                    reason="needs zsign and LIVECONTAINER_IPA")
def test_sign_real_livecontainer(tmp_path):
    """The real LiveContainer.ipa through the real zsign; read back what was signed."""
    key, cert, prof, team = _identity(tmp_path)
    new_id, group = f"com.example.demo.{team}", "group.demo"
    profile = b"x" + plistlib.dumps({"Entitlements": {
        "application-identifier": f"{team}.{new_id}", "com.apple.developer.team-identifier": team,
        "get-task-allow": True, "keychain-access-groups": [f"{team}.*"],
        "com.apple.security.application-groups": [group]}})
    ent = tmp_path / "e.plist"
    ent.write_bytes(lc.entitlements(profile, team, group))
    out = tmp_path / "out.ipa"
    ipaload.signer.sign_ipa(os.environ["LIVECONTAINER_IPA"], str(out), str(key), str(cert), str(prof), new_id,
                            entitlements=str(ent))
    with zipfile.ZipFile(out) as zf:
        assert not any("/PlugIns/" in n for n in zf.namelist())
        assert plistlib.loads(zf.read("Payload/LiveContainer.app/Info.plist"))["CFBundleIdentifier"] == new_id
        exe = zf.read("Payload/LiveContainer.app/LiveContainer")
        shared = zf.read("Payload/LiveContainer.app/Frameworks/LiveContainerShared.framework/LiveContainerShared")
        test_lib = zf.read("Payload/LiveContainer.app/Frameworks/TestJITLess.dylib")
    start = exe.rindex(b"<?xml", 0, exe.rindex(b"<key>application-identifier</key>"))
    signed = plistlib.loads(exe[start:exe.index(b"</plist>", start) + 8])
    assert signed == plistlib.loads(ent.read_bytes())
    assert team.encode() in shared and team.encode() in test_lib
