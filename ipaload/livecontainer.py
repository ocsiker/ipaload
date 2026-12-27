"""LiveContainer support (https://github.com/LiveContainer/LiveContainer).

LiveContainer runs other apps inside itself, so they use neither an App ID nor
one of the 3 app slots of a free Apple ID. It needs three things that a plain
re-sign does not give it:

1. an App Group (its settings, including the certificate, live there);
2. 128 explicit keychain groups `<TEAM>.com.kdt.livecontainer.shared[.N]`
   (the profile only carries the wildcard `<TEAM>.*`);
3. the signing certificate + private key as a .p12, imported once by the user,
   because it signs the guest apps on the device ("JIT-less" mode).
"""

from __future__ import annotations

import os
import plistlib
import secrets
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import PrivateFormat, pkcs12

BUNDLE_ID = "com.kdt.livecontainer"
EXECUTABLE = "LiveContainer"
KEYCHAIN_GROUPS = 128
P12_NAME = "ipaload-cert.p12"
# The stable release (3.8.0) crashes when opening any guest app on iOS 27.2:
# https://github.com/LiveContainer/LiveContainer/issues/1722
RELEASES = {
    "nightly": "https://github.com/LiveContainer/LiveContainer/releases/download/nightly/LiveContainer.ipa",
    "stable": "https://github.com/LiveContainer/LiveContainer/releases/latest/download/LiveContainer.ipa",
}


def parse_profile(profile: bytes) -> dict:
    """The plist inside a (CMS-signed) .mobileprovision."""
    start, end = profile.find(b"<?xml"), profile.find(b"</plist>")
    if start < 0 or end < 0:
        raise ValueError("Provisioning profile không hợp lệ")
    return plistlib.loads(profile[start:end + len(b"</plist>")])


def group_identifier(app_id: str) -> str:
    return f"group.{app_id}"


def entitlements(profile: bytes, team_id: str, group: str) -> bytes:
    """Entitlements to sign LiveContainer with: the profile's own + keychain groups."""
    ent = dict(parse_profile(profile).get("Entitlements") or {})
    if group not in ent.get("com.apple.security.application-groups", []):
        raise RuntimeError(f"Provisioning profile chưa có App Group {group}. Chờ một phút rồi chạy lại lệnh.")
    base = f"{team_id}.{BUNDLE_ID}.shared"
    ent["keychain-access-groups"] = [base] + [f"{base}.{i}" for i in range(1, KEYCHAIN_GROUPS)]
    return plistlib.dumps(ent)


def make_p12(key: rsa.RSAPrivateKey, cert_der: bytes, password: str) -> bytes:
    # 3DES + SHA-1 is the PKCS#12 flavour every iOS importer understands.
    enc = (PrivateFormat.PKCS12.encryption_builder().kdf_rounds(50000)
           .key_cert_algorithm(pkcs12.PBES.PBESv1SHA1And3KeyTripleDESCBC)
           .hmac_hash(hashes.SHA1()).build(password.encode()))
    return pkcs12.serialize_key_and_certificates(
        b"ipaload", key, x509.load_der_x509_certificate(cert_der), None, enc)


def new_password() -> str:
    return "".join(secrets.choice("0123456789") for _ in range(8))  # easy to type on an iPad


def download(channel: str, dest: Path, http) -> None:
    tmp = dest.with_suffix(".part")
    with http.get(RELEASES[channel], stream=True, timeout=60) as r:
        r.raise_for_status()
        with open(tmp, "wb") as fh:
            for chunk in r.iter_content(1 << 16):
                fh.write(chunk)
    os.replace(tmp, dest)


def find_installed(apps: dict[str, dict]) -> str | None:
    """Bundle id of the LiveContainer already on the device, if any."""
    for bundle_id, a in apps.items():
        if a.get("CFBundleExecutable") == EXECUTABLE or bundle_id.startswith(BUNDLE_ID + "."):
            return bundle_id
    return None
