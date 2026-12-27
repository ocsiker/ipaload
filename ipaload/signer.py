"""Re-sign an IPA with zsign (https://github.com/zhlynn/zsign)."""

from __future__ import annotations

import os
import shutil
import subprocess


class SignError(RuntimeError):
    pass


def find_zsign() -> str:
    exe = os.environ.get("ZSIGN") or shutil.which("zsign")
    if not exe:
        raise SignError(
            "Không tìm thấy zsign. Cài theo README (build từ github.com/zhlynn/zsign) "
            "hoặc đặt biến môi trường ZSIGN=/đường/dẫn/zsign")
    return exe


def sign_ipa(
    ipa_in: str,
    ipa_out: str,
    key_pem: str,
    cert_pem: str,
    profile: str,
    bundle_id: str,
    strip_extensions: bool = True,
    entitlements: str | None = None,
) -> None:
    cmd = [find_zsign(), "-k", key_pem, "-c", cert_pem, "-m", profile, "-b", bundle_id, "-z", "6", "-o", ipa_out]
    if strip_extensions:
        cmd += ["-E", "-W"]  # free accounts: one profile, so drop app extensions and Watch app
    if entitlements:
        cmd += ["-e", entitlements]
    cmd.append(ipa_in)
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not os.path.exists(ipa_out):
        raise SignError(f"zsign thất bại:\n{res.stdout}\n{res.stderr}")
