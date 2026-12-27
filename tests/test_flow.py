"""The install flow end to end with Apple and the iPhone mocked out."""

import datetime as dt
import plistlib

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.x509.oid import NameOID

from ipaload import cli
from ipaload.devservices import DevError
from tests.test_ipa_sign import _macho, _make_ipa

TEAM = "TEAM123456"


def _issue(csr_pem: str) -> bytes:
    from cryptography.hazmat.primitives.asymmetric import rsa

    csr = x509.load_pem_x509_csr(csr_pem.encode())
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = dt.datetime.now(dt.timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Apple Development: x")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(csr.public_key())
            .serial_number(1234).not_valid_before(now).not_valid_after(now + dt.timedelta(days=7))
            .sign(ca_key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.DER)


class FakeDev:
    def __init__(self):
        self.certs = [{"serialNumber": "OLD1", "machineName": "AltStore", "certContent": b"x", "certificateId": "c0"},
                      {"serialNumber": "OLD2", "machineName": "Other", "certContent": b"y", "certificateId": "c1"}]
        self.app_ids = []
        self.devices = []
        self.revoked = []

    def list_teams(self):
        return [{"teamId": TEAM, "name": "Personal"}]

    def ensure_device(self, team, udid, name):
        new = udid not in self.devices
        self.devices.append(udid)
        return new

    def list_certs(self, team):
        return self.certs

    def revoke_cert(self, team, serial):
        self.revoked.append(serial)
        self.certs = [c for c in self.certs if c["serialNumber"] != serial]

    def submit_csr(self, team, csr, machine):
        if len(self.certs) >= 2:
            raise DevError(7460, "max certs")
        self.certs.append({"serialNumber": "NEW", "machineName": machine, "certContent": _issue(csr),
                           "certificateId": "new-id"})
        return "new-id"

    def list_app_ids(self, team):
        return {"appIds": self.app_ids, "availableQuantity": 10 - len(self.app_ids), "maxQuantity": 10}

    def add_app_id(self, team, ident, name):
        a = {"appIdId": "AID1", "identifier": ident, "name": name}
        self.app_ids.append(a)
        return a

    def download_profile(self, team, app_id_id):
        body = plistlib.dumps({"ExpirationDate": dt.datetime(2030, 1, 1)})
        return b"\x30\x80junk" + body + b"trailer"


class FakeSession:
    dev = FakeDev()

    def __init__(self, email, anisette, log=print):
        self.email = email

    def call(self, fn):
        return fn(self.dev)


def test_install_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("IPALOAD_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZSIGN", "/bin/true")
    import ipaload.session, ipaload.signer, ipaload.device

    monkeypatch.setattr(ipaload.session, "Session", FakeSession)
    signed = {}

    def fake_sign(src, out, key, cert, prof, bundle_id, strip_extensions=True):
        signed.update(src=src, key=key, cert=open(cert, "rb").read(), bundle_id=bundle_id, strip=strip_extensions,
                      prof=open(prof, "rb").read())
        open(out, "wb").write(b"signed")

    monkeypatch.setattr(ipaload.signer, "sign_ipa", fake_sign)
    monkeypatch.setattr(ipaload.device, "pick_device",
                        lambda udid, **kw: {"UniqueDeviceID": "00008110-AAA", "DeviceName": "iPhone của tôi",
                                      "ProductVersion": "18.2"})
    installed = []
    monkeypatch.setattr(ipaload.device, "install", lambda path, udid: installed.append((open(path, "rb").read(), udid)))
    monkeypatch.setattr("builtins.input", lambda prompt="": "1")  # choose cert #1 to revoke

    ipa = tmp_path / "app.ipa"
    _make_ipa(ipa, _macho(cryptid=0))
    assert cli.main(["install", str(ipa), "--apple-id", "me@example.com"]) == 0

    d = FakeSession.dev
    assert d.revoked == ["OLD1"]
    assert d.devices == ["00008110-AAA"]
    assert d.app_ids[0]["identifier"] == f"com.example.demo.{TEAM}"
    assert d.app_ids[0]["name"] == "Demo App"
    assert signed["bundle_id"] == f"com.example.demo.{TEAM}" and signed["strip"] is True
    assert signed["cert"].startswith(b"-----BEGIN CERTIFICATE-----")
    assert installed == [(b"signed", "00008110-AAA")]

    # Second run: reuses cert (no CSR, no revoke) and the existing App ID.
    assert cli.main(["install", str(ipa)]) == 0
    assert d.revoked == ["OLD1"] and len(d.app_ids) == 1


def test_encrypted_ipa_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("IPALOAD_HOME", str(tmp_path / "home"))
    ipa = tmp_path / "app.ipa"
    _make_ipa(ipa, _macho(cryptid=1))
    try:
        cli.main(["install", str(ipa)])
    except SystemExit as e:
        assert "mã hoá" in str(e)
    else:
        raise AssertionError("should refuse")
