"""Development signing identity: a local RSA key + an Apple-issued certificate.

The private key is generated once per Apple ID and kept in
~/.config/ipaload/accounts/<id>/key.pem (mode 0600). Apple only issues the
certificate; it never sees the key.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from .devservices import DevError, DevServices
from .storage import write_private

MAX_CERTS_ERROR = 7460


def load_or_create_key(path: Path) -> rsa.RSAPrivateKey:
    if path.exists():
        return serialization.load_pem_private_key(path.read_bytes(), password=None)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    write_private(path, pem)
    return key


def build_csr(key: rsa.RSAPrivateKey) -> str:
    subject = x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, "US"),
        x509.NameAttribute(NameOID.STATE_OR_PROVINCE_NAME, "STATE"),
        x509.NameAttribute(NameOID.LOCALITY_NAME, "LOCAL"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "ORGANIZATION"),
        x509.NameAttribute(NameOID.COMMON_NAME, "CN"),
    ])
    csr = x509.CertificateSigningRequestBuilder().subject_name(subject).sign(key, hashes.SHA256())
    return csr.public_bytes(serialization.Encoding.PEM).decode()


def _same_key(cert_der: bytes, key: rsa.RSAPrivateKey) -> bool:
    try:
        cert = x509.load_der_x509_certificate(cert_der)
    except ValueError:
        return False
    return cert.public_key().public_numbers() == key.public_key().public_numbers()


def get_certificate(
    dev: DevServices,
    team_id: str,
    key: rsa.RSAPrivateKey,
    machine_name: str,
    choose_revoke: Callable[[list[dict]], str | None],
) -> bytes:
    """Return a DER certificate for `key`, reusing an existing one if possible.

    Free accounts may hold only 2 development certificates. When the limit is
    hit, `choose_revoke(certs)` is asked which serial to revoke (or None to
    abort). Revoking a certificate stops apps signed with it from opening.
    """
    for c in dev.list_certs(team_id):
        content = c.get("certContent")
        if content and c.get("machineName") == machine_name and _same_key(content, key):
            return content

    csr = build_csr(key)
    for _ in range(4):
        try:
            req_id = dev.submit_csr(team_id, csr, machine_name)
        except DevError as e:
            if e.code != MAX_CERTS_ERROR:
                raise
            certs = [c for c in dev.list_certs(team_id) if c.get("serialNumber")]
            serial = choose_revoke(certs)
            if not serial:
                raise RuntimeError("Đã đạt giới hạn chứng chỉ và bạn không chọn thu hồi cái nào.") from e
            dev.revoke_cert(team_id, serial)
            continue
        for c in dev.list_certs(team_id):
            if c.get("certificateId") == req_id and c.get("certContent"):
                return c["certContent"]
        raise RuntimeError("Apple đã cấp chứng chỉ nhưng không tìm thấy trong danh sách")
    raise RuntimeError("Không xin được chứng chỉ sau nhiều lần thử")


def cert_to_pem(der: bytes) -> bytes:
    return x509.load_der_x509_certificate(der).public_bytes(serialization.Encoding.PEM)
