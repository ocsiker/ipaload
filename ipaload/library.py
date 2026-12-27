"""What ipaload installed, on which device, and a copy of each IPA.

Renewing must reuse the exact bundle id, Apple ID and team of the first
install: with any other value iOS sees a different app and the data is lost.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import os
import re
import shutil
from contextlib import contextmanager
from pathlib import Path

from .storage import config_dir, read_json, write_json


def library_dir() -> Path:
    """Fixed place for the kept IPAs: ~/.local/share/ipaload/ipa (or $IPALOAD_HOME/ipa)."""
    if os.environ.get("IPALOAD_HOME"):
        path = config_dir() / "ipa"
    else:
        path = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "ipaload" / "ipa"
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def exclusive(log=lambda msg: None):
    """One install/renewal at a time, so a manual run and the automatic one never overlap."""
    with open(config_dir() / "lock", "w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("• Một lệnh ipaload khác đang cài app, đang chờ nó xong...")
            fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def _path() -> Path:
    return config_dir() / "apps.json"


def load() -> list[dict]:
    data = read_json(_path(), [])
    return data if isinstance(data, list) else []


def _save(entries: list[dict]) -> None:
    tmp = _path().with_suffix(".tmp")
    write_json(tmp, entries)
    os.replace(tmp, _path())
    used = {e["ipa"] for e in entries}
    for f in library_dir().glob("*.ipa"):  # copies no app uses any more
        if f.name not in used:
            f.unlink(missing_ok=True)


def _same(e: dict, udid: str, bundle_id: str) -> bool:
    return e["udid"].lower() == udid.lower() and e["bundle_id"] == bundle_id


def _keep_ipa(src: str, bundle_id: str) -> str:
    digest = hashlib.sha256()
    with open(src, "rb") as fh:
        while chunk := fh.read(1 << 20):
            digest.update(chunk)
    name = f"{re.sub(r'[^A-Za-z0-9.-]', '_', bundle_id)}-{digest.hexdigest()[:12]}.ipa"
    dest = library_dir() / name
    if not dest.exists():
        tmp = dest.with_suffix(".part")
        try:
            shutil.copyfile(src, tmp)
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
    return name


def remember(src: str, *, udid: str, bundle_id: str, expires: dt.datetime | None, **fields) -> dict:
    """Keep a copy of `src` and record how it was installed."""
    entry = {"udid": udid, "bundle_id": bundle_id, "ipa": _keep_ipa(src, bundle_id),
             "expires": expires.isoformat() if expires else None, **fields}
    _save([e for e in load() if not _same(e, udid, bundle_id)] + [entry])
    return entry


def set_expiry(entry: dict, expires: dt.datetime | None) -> None:
    entries = load()
    for e in entries:
        if _same(e, entry["udid"], entry["bundle_id"]):
            e["expires"] = expires.isoformat() if expires else None
    _save(entries)


def forget(bundle_id: str, udid: str | None = None) -> int:
    entries = load()
    left = [e for e in entries if not (e["bundle_id"] == bundle_id and
                                       (udid is None or e["udid"].lower() == udid.lower()))]
    if len(left) != len(entries):
        _save(left)
    return len(entries) - len(left)


def ipa_path(entry: dict) -> Path:
    return library_dir() / entry["ipa"]


def expiry(entry: dict) -> dt.datetime | None:
    return dt.datetime.fromisoformat(entry["expires"]) if entry.get("expires") else None


def is_due(entry: dict, days: float, now: dt.datetime | None = None) -> bool:
    exp = expiry(entry)
    now = now or dt.datetime.now(dt.timezone.utc)
    return exp is None or exp - now < dt.timedelta(days=days)
