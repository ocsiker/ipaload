"""Local state: config dir, per-account files, CA bundle.

Everything lives in ~/.config/ipaload (or $IPALOAD_HOME). Files that hold
secrets (session tokens, private key) are written with mode 0600.
The Apple ID password is never written to disk.
"""

from __future__ import annotations

import hashlib
import json
import os
from importlib import resources
from pathlib import Path
from typing import Any


def config_dir() -> Path:
    base = os.environ.get("IPALOAD_HOME")
    if not base:
        xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        base = os.path.join(xdg, "ipaload")
    path = Path(base)
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def account_dir(email: str) -> Path:
    digest = hashlib.sha256(email.strip().lower().encode()).hexdigest()[:16]
    path = config_dir() / "accounts" / digest
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def write_private(path: Path, data: bytes) -> None:
    """Write a file readable only by the current user."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.chmod(path, 0o600)


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path: Path, data: Any) -> None:
    write_private(path, json.dumps(data, indent=2).encode())


def load_config() -> dict:
    return read_json(config_dir() / "config.json", {}) or {}


def save_config(cfg: dict) -> None:
    write_json(config_dir() / "config.json", cfg)


def ca_bundle() -> str:
    """Public CAs (certifi) plus Apple Root CA, which signs gsa.apple.com.

    Behind a TLS-intercepting proxy, set IPALOAD_EXTRA_CA=/path/to/proxy-ca.pem.
    """
    import certifi

    out = config_dir() / "ca-bundle.pem"
    apple = resources.files("ipaload").joinpath("apple_root.pem").read_text()
    public = Path(certifi.where()).read_text()
    wanted = public + "\n" + apple
    extra = os.environ.get("IPALOAD_EXTRA_CA")
    if extra:
        wanted += "\n" + Path(extra).read_text()
    if not out.exists() or out.read_text() != wanted:
        out.write_text(wanted)
    return str(out)


def http_session():
    """requests.Session that always verifies with our bundle.

    (requests lets REQUESTS_CA_BUNDLE override Session.verify, which would drop
    the Apple Root CA, so we pass verify= on every request instead.)
    """
    import requests

    bundle = ca_bundle()

    class _Session(requests.Session):
        def request(self, *args, **kwargs):
            kwargs.setdefault("verify", bundle)
            return super().request(*args, **kwargs)

    return _Session()
