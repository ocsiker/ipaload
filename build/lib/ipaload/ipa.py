"""Read metadata from an .ipa without extracting it."""

from __future__ import annotations

import plistlib
import re
import struct
import zipfile
from dataclasses import dataclass, field

LC_ENCRYPTION_INFO = 0x21
LC_ENCRYPTION_INFO_64 = 0x2C


@dataclass
class IpaInfo:
    path: str
    app_dir: str
    bundle_id: str
    name: str
    version: str
    min_os: str
    executable: str
    extensions: list[str] = field(default_factory=list)
    has_watch_app: bool = False
    encrypted: bool | None = None  # None = could not tell


def _main_app_dir(names: list[str]) -> str:
    pattern = re.compile(r"^Payload/[^/]+\.app/Info\.plist$")
    hits = [n for n in names if pattern.match(n)]
    if not hits:
        raise ValueError("Không tìm thấy Payload/*.app/Info.plist — file không phải IPA hợp lệ?")
    return hits[0][: -len("Info.plist")]


def _slice_encrypted(fh, base: int) -> bool | None:
    fh.seek(base)
    hdr = fh.read(32)
    if len(hdr) < 28:
        return None
    magic = struct.unpack("<I", hdr[:4])[0]
    if magic == 0xFEEDFACF:
        header_size = 32
    elif magic == 0xFEEDFACE:
        header_size = 28
    else:
        return None
    ncmds, sizeofcmds = struct.unpack("<II", hdr[16:24])
    fh.seek(base + header_size)
    cmds = fh.read(sizeofcmds)
    off = 0
    for _ in range(ncmds):
        if off + 8 > len(cmds):
            break
        cmd, size = struct.unpack("<II", cmds[off:off + 8])
        if cmd in (LC_ENCRYPTION_INFO, LC_ENCRYPTION_INFO_64):
            cryptid = struct.unpack("<I", cmds[off + 16:off + 20])[0]
            return cryptid != 0
        off += size
    return False


def _is_encrypted(zf: zipfile.ZipFile, member: str) -> bool | None:
    try:
        with zf.open(member) as fh:
            magic = struct.unpack(">I", fh.read(4))[0]
            if magic in (0xCAFEBABE, 0xCAFEBABF):  # fat binary
                nfat = struct.unpack(">I", fh.read(4))[0]
                entry = 20 if magic == 0xCAFEBABE else 32
                offsets = []
                for _ in range(nfat):
                    raw = fh.read(entry)
                    offsets.append(struct.unpack(">I", raw[8:12])[0] if entry == 20
                                   else struct.unpack(">Q", raw[8:16])[0])
                results = [_slice_encrypted(fh, o) for o in offsets]
                return any(r for r in results) if any(r is not None for r in results) else None
            return _slice_encrypted(fh, 0)
    except (KeyError, struct.error, zipfile.BadZipFile):
        return None


def read_ipa(path: str) -> IpaInfo:
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        app_dir = _main_app_dir(names)
        info = plistlib.loads(zf.read(app_dir + "Info.plist"))
        exe = info.get("CFBundleExecutable", "")
        ext_re = re.compile(re.escape(app_dir) + r"(?:PlugIns|Extensions)/([^/]+\.appex)/Info\.plist$")
        extensions = sorted({m.group(1) for n in names if (m := ext_re.match(n))})
        has_watch = any(n.startswith(app_dir + "Watch/") for n in names)
        encrypted = _is_encrypted(zf, app_dir + exe) if exe else None
    return IpaInfo(
        path=path,
        app_dir=app_dir,
        bundle_id=info.get("CFBundleIdentifier", ""),
        name=info.get("CFBundleDisplayName") or info.get("CFBundleName") or exe or "App",
        version=info.get("CFBundleShortVersionString", "?"),
        min_os=info.get("MinimumOSVersion", "?"),
        executable=exe,
        extensions=extensions,
        has_watch_app=has_watch,
        encrypted=encrypted,
    )


def safe_app_id_name(name: str) -> str:
    """Apple only accepts letters, digits and spaces in an App ID name."""
    cleaned = re.sub(r"[^A-Za-z0-9 ]", "", name).strip()
    return cleaned or "Sideloaded App"
