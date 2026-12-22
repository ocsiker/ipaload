"""IPA parsing + a real zsign run with a throwaway self-signed identity.

The fake app's executable is an arm64 Mach-O taken from the zsign repo
(set ZSIGN_SAMPLE_MACHO), so zsign does real code-signing work.
"""

import datetime as dt
import os
import plistlib
import shutil
import struct
import subprocess
import zipfile

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from ipaload.ipa import read_ipa, safe_app_id_name
from ipaload.signer import sign_ipa


def _macho(cryptid=None):
    """Tiny thin arm64 Mach-O header with an optional LC_ENCRYPTION_INFO_64."""
    cmds = b""
    if cryptid is not None:
        cmds = struct.pack("<IIIIII", 0x2C, 24, 0x4000, 0x1000, cryptid, 0)
    hdr = struct.pack("<IiiIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, 1 if cmds else 0, len(cmds), 0, 0)
    return hdr + cmds


def _make_ipa(path, exe_bytes, with_ext=True):
    info = {"CFBundleIdentifier": "com.example.demo", "CFBundleExecutable": "Demo",
            "CFBundleName": "Demo App!", "CFBundleShortVersionString": "1.2", "MinimumOSVersion": "14.0"}
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Payload/Demo.app/Info.plist", plistlib.dumps(info))
        zf.writestr("Payload/Demo.app/Demo", exe_bytes)
        if with_ext:
            ext = dict(info, CFBundleIdentifier="com.example.demo.widget", CFBundleExecutable="W")
            zf.writestr("Payload/Demo.app/PlugIns/Widget.appex/Info.plist", plistlib.dumps(ext))
            zf.writestr("Payload/Demo.app/PlugIns/Widget.appex/W", exe_bytes)


def test_read_ipa(tmp_path):
    p = tmp_path / "a.ipa"
    _make_ipa(p, _macho(cryptid=1))
    i = read_ipa(str(p))
    assert i.bundle_id == "com.example.demo" and i.version == "1.2"
    assert i.extensions == ["Widget.appex"]
    assert i.encrypted is True
    _make_ipa(p, _macho(cryptid=0), with_ext=False)
    i = read_ipa(str(p))
    assert i.encrypted is False and i.extensions == []
    assert safe_app_id_name("Demo App!") == "Demo App"


def _identity(tmp_path, team="ABCDE12345"):
    """Fake CA -> leaf. Real Apple certs chain to WWDR, which zsign embeds; for a
    fake CA we hand zsign a .p12 carrying the chain instead of the bare key."""
    now = dt.datetime.now(dt.timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Fake WWDR")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now)
          .not_valid_after(now + dt.timedelta(days=7))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .sign(ca_key, hashes.SHA256()))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Apple Development: test"),
                      x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, team),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Test")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(ca_name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now)
            .not_valid_after(now + dt.timedelta(days=7)).sign(ca_key, hashes.SHA256()))
    from cryptography.hazmat.primitives.serialization import pkcs12
    key_pem = tmp_path / "key.p12"
    key_pem.write_bytes(pkcs12.serialize_key_and_certificates(b"t", key, cert, [ca], serialization.NoEncryption()))
    cert_pem = tmp_path / "cert.pem"
    cert_pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    plain_key = tmp_path / "key.pem"
    plain_key.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                            serialization.NoEncryption()))
    prof = {
        "AppIDName": "Demo", "TeamIdentifier": [team], "TeamName": "Test", "Name": "Demo",
        "UUID": "11111111-2222-3333-4444-555555555555", "ExpirationDate": now + dt.timedelta(days=7),
        "DeveloperCertificates": [cert.public_bytes(serialization.Encoding.DER)],
        "Entitlements": {"application-identifier": f"{team}.com.example.demo.{team}",
                         "com.apple.developer.team-identifier": team, "get-task-allow": True,
                         "keychain-access-groups": [f"{team}.*"]},
        "ProvisionedDevices": ["00008110-000000000000001E"],
    }
    plist_path = tmp_path / "prof.plist"
    plist_path.write_bytes(plistlib.dumps(prof))
    prof_path = tmp_path / "embedded.mobileprovision"
    subprocess.run(["openssl", "cms", "-sign", "-nodetach", "-outform", "der", "-binary",
                    "-in", plist_path, "-signer", cert_pem, "-inkey", plain_key, "-out", prof_path], check=True)
    return key_pem, cert_pem, prof_path, team


@pytest.mark.skipif(not (shutil.which("zsign") or os.environ.get("ZSIGN")) or not os.environ.get("ZSIGN_SAMPLE_MACHO"),
                    reason="needs zsign and ZSIGN_SAMPLE_MACHO")
def test_zsign_end_to_end(tmp_path):
    exe = open(os.environ["ZSIGN_SAMPLE_MACHO"], "rb").read()
    src = tmp_path / "in.ipa"
    _make_ipa(src, exe)
    key_pem, cert_pem, prof, team = _identity(tmp_path)
    out = tmp_path / "out.ipa"
    new_id = f"com.example.demo.{team}"
    sign_ipa(str(src), str(out), str(key_pem), str(cert_pem), str(prof), new_id, strip_extensions=True)

    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
        assert "Payload/Demo.app/embedded.mobileprovision" in names
        assert "Payload/Demo.app/_CodeSignature/CodeResources" in names
        assert not any("PlugIns" in n for n in names), "extensions should be stripped"
        info = plistlib.loads(zf.read("Payload/Demo.app/Info.plist"))
        assert info["CFBundleIdentifier"] == new_id
        signed = zf.read("Payload/Demo.app/Demo")
    assert len(signed) > len(exe)  # code signature appended
    assert team.encode() in signed  # CodeDirectory carries the team id
    # (entitlements are only embedded for MH_EXECUTE; the sample binary is a dylib)
