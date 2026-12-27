"""Desktop notifications through notify-send (works with dunst, the usual daemon under i3)."""

from __future__ import annotations

import html
import os
import shutil
import subprocess
import sys


def notify(title: str, body: str = "", urgency: str = "normal") -> str | None:
    """Show a notification. Returns None, or why it could not be shown."""
    exe = shutil.which("notify-send")
    if not exe:
        return "chưa cài notify-send (sudo apt install libnotify-bin)"
    env = dict(os.environ)
    bus = f"/run/user/{os.getuid()}/bus"
    if not env.get("DBUS_SESSION_BUS_ADDRESS") and os.path.exists(bus):
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus}"
    # The stack tag makes dunst replace our previous notification instead of piling them up.
    cmd = [exe, "-a", "ipaload", "-u", urgency, "-i", "phone", "-h", "string:x-dunst-stack-tag:ipaload",
           "--", title, html.escape(body, quote=False)]
    try:
        res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=15)
        problem = None if res.returncode == 0 else (res.stderr.strip() or "notify-send lỗi")
    except (OSError, subprocess.TimeoutExpired) as e:
        problem = str(e)
    if problem:
        print(f"⚠ Không hiện được thông báo: {problem}", file=sys.stderr, flush=True)
    return problem
