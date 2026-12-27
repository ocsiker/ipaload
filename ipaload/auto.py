"""Renew apps when an iPhone/iPad is plugged in, or over Wi-Fi when it is due.

A small systemd user service listens to usbmuxd (no root, no udev rule) and
starts `ipaload renew --auto` for the device that appeared. Devices set up with
`ipaload wifi on` / `ipaload tailscale on` are also tried without a cable while an app is due. The renewal is a
separate process, so a crash or a hang there never takes the listener down.
"""

from __future__ import annotations

import datetime as dt
import os
import plistlib
import select
import signal
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

from . import library
from .notify import notify
from .renew import DEFAULT_DAYS, RETRY, threshold
from .storage import config_dir, load_config, read_json, save_config

USBMUXD = "/var/run/usbmuxd"
UNIT = "ipaload-auto.service"
SETTLE = 5  # seconds between plugging in and the first attempt
RETRY_DELAYS = [10, 20, 40, 60]  # device locked / not trusted yet, or no network
RECHECK = 6 * 3600  # device left plugged in
QUIET = 600  # a loose cable must not repeat "nothing to renew"
TIMEOUT = 45 * 60
WIFI_DELAYS = [600, 600, 1200, 1800]  # a sleeping device does not answer; keep trying, the last value repeats
WIFI_WARN = dt.timedelta(days=1)  # say something when an app is this close to expiring
WIFI_WARN_EVERY = 12 * 3600


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------- usbmuxd ---
class Usbmux:
    """The "Listen" side of the usbmuxd protocol: 16-byte header + XML plist."""

    def __init__(self, path: str = USBMUXD, request: dict | None = None):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.buf = b""
        try:
            self.sock.connect(path)
            body = plistlib.dumps({**(request or {"MessageType": "Listen"}),
                                   "ClientVersionString": "ipaload", "ProgName": "ipaload"})
            self.sock.sendall(struct.pack("<IIII", 16 + len(body), 1, 8, 1) + body)
        except OSError:
            self.sock.close()
            raise

    def fileno(self) -> int:
        return self.sock.fileno()

    def read(self) -> list[dict]:
        """Messages that have arrived; raises ConnectionError when usbmuxd goes away."""
        data = self.sock.recv(65536)
        if not data:
            raise ConnectionError("usbmuxd đã đóng kết nối")
        self.buf += data
        out = []
        while len(self.buf) >= 16:
            size = struct.unpack("<I", self.buf[:4])[0]
            if size < 16:
                raise ConnectionError("usbmuxd trả dữ liệu lạ")
            if len(self.buf) < size:
                break
            out.append(plistlib.loads(self.buf[16:size]))
            self.buf = self.buf[size:]
        return out

    def close(self) -> None:
        self.sock.close()


def read_pair_record(udid: str, path: str = USBMUXD) -> bytes:
    """The device's pairing record, as usbmuxd keeps it."""
    mux = Usbmux(path, {"MessageType": "ReadPairRecord", "PairRecordID": udid})
    mux.sock.settimeout(15)
    try:
        while True:
            for msg in mux.read():
                if msg.get("PairRecordData"):
                    return msg["PairRecordData"]
                raise RuntimeError("usbmuxd không có thông tin ghép đôi của máy này. Rút cáp, cắm lại và bấm Tin cậy.")
    finally:
        mux.close()


# --------------------------------------------------------------- watcher ---
def _spawn(udid: str, quiet: bool, last_try: bool, wifi: bool = False) -> subprocess.Popen:
    cmd = [sys.executable, "-m", "ipaload", "renew", "--auto", "--udid", udid]
    cmd += ["--quiet"] * quiet + ["--last-try"] * last_try + ["--wifi"] * wifi
    # No stdin, so nothing can ever wait for an answer. Own process group, so a timeout kills zsign & co too.
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, cwd="/", start_new_session=True)


def _wifi_due() -> dict[str, dt.timedelta]:
    """Devices set up for Wi-Fi or Tailscale with an app to renew -> time left for the most urgent one."""
    from . import tailscale
    from .wifi import enabled

    wanted = {*enabled(), *tailscale.devices()}
    days = load_config().get("renew_days") or DEFAULT_DAYS
    now = dt.datetime.now(dt.timezone.utc)
    out: dict[str, dt.timedelta] = {}
    for e in library.load() if wanted else []:
        if e["udid"] in wanted and library.is_due(e, days, now):
            left = (library.expiry(e) or now) - now
            out[e["udid"]] = min(left, out.get(e["udid"], left))
    return out


class Watcher:
    def __init__(self, spawn=_spawn, now=time.time, wifi_due=_wifi_due):
        self.spawn, self.now, self.wifi_due = spawn, now, wifi_due
        self.wifi: dict[str, dict] = {}  # per device: next attempt, attempts so far, last warning
        self.wifi_check = 0.0
        self.devices: dict[int, str] = {}
        self.jobs: dict[str, dict] = {}
        self.finished: dict[str, float] = {}
        self.proc = None  # one renewal at a time
        self.running: tuple[str, dict, float] | None = None

    def message(self, msg: dict) -> None:
        kind = msg.get("MessageType")
        if kind == "Attached":
            prop = msg.get("Properties", {})
            udid = prop.get("SerialNumber")
            if udid and prop.get("ConnectionType", "USB") == "USB":
                self.devices[msg["DeviceID"]] = udid
                log(f"• Đã cắm {udid}")
                self.jobs[udid] = {"at": self.now() + SETTLE, "tries": 0,
                                   "quiet": self.now() - self.finished.get(udid, 0) < QUIET}
        elif kind == "Detached":
            udid = self.devices.pop(msg.get("DeviceID"), None)
            if udid and udid not in self.devices.values():
                log(f"• Đã rút {udid}")
                self.jobs.pop(udid, None)
        elif kind == "Result" and msg.get("Number"):
            raise ConnectionError(f"usbmuxd từ chối (mã {msg['Number']})")

    def unplug_all(self) -> None:
        """usbmuxd is gone (it exits with the last device); it announces devices again when it is back."""
        self.devices.clear()
        self.jobs.clear()

    def tick(self) -> None:
        if self.proc:
            rc = self.proc.poll()
            if rc is None:
                if self.now() - self.running[2] > TIMEOUT:
                    log("✗ Gia hạn quá lâu, dừng lại.")
                    self.stop()
                return
            self._finish(rc)
        due = [(j["at"], u) for u, j in self.jobs.items() if j["at"] <= self.now()]
        if due:
            udid = min(due)[1]
            job = self.jobs[udid]
            self.proc = self.spawn(udid, job["quiet"], job["tries"] >= len(RETRY_DELAYS))
            self.running = (udid, job, self.now())
        elif self.now() >= self.wifi_check:
            self._tick_wifi()

    def _tick_wifi(self) -> None:
        self.wifi_check = self.now() + 60
        plugged = {u.replace("-", "").lower() for u in self.devices.values()}
        due = self.wifi_due()
        for udid in [u for u in self.wifi if u not in due]:
            del self.wifi[udid]  # renewed (perhaps over USB): start afresh next time
        for udid, left in due.items():
            job = self.wifi.setdefault(udid, {"at": 0.0, "tries": 0, "warned": None})
            if job["at"] > self.now() or udid.replace("-", "").lower() in plugged:
                continue
            # Warn while it still helps, not forever about a device that is gone.
            warn = -WIFI_WARN < left < WIFI_WARN and (
                job["warned"] is None or self.now() - job["warned"] >= WIFI_WARN_EVERY)
            if warn:
                job["warned"] = self.now()
            self.proc = self.spawn(udid, True, warn, True)
            self.running = (udid, job, self.now())
            return

    def _finish(self, rc: int) -> None:
        udid, job, _ = self.running
        self.proc = self.running = None
        wifi = self.wifi.get(udid) is job
        if not wifi:
            self.finished[udid] = self.now()
        if rc not in (0, 1, RETRY):
            notify("Tự gia hạn app bị lỗi", "Xem chi tiết: ipaload auto status", "critical")
        if wifi:
            if rc == RETRY:
                delay = WIFI_DELAYS[min(job["tries"], len(WIFI_DELAYS) - 1)]
                job.update(at=self.now() + delay, tries=job["tries"] + 1)
            else:  # done, or something only the user can fix: do not nag every few minutes
                job.update(at=self.now() + RECHECK, tries=0)
            return
        if self.jobs.get(udid) is not job:
            return  # unplugged, or plugged in again meanwhile
        if rc == RETRY and job["tries"] < len(RETRY_DELAYS):
            job.update(at=self.now() + RETRY_DELAYS[job["tries"]], tries=job["tries"] + 1)
        else:
            job.update(at=self.now() + RECHECK, tries=0, quiet=True)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.proc.wait()


def watch(args=None, path: str = USBMUXD) -> None:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    w = Watcher()
    mux = None
    log("• Đang chờ iPhone/iPad được cắm vào...")
    try:
        while True:
            try:
                if mux is None:
                    mux = Usbmux(path)
                if select.select([mux], [], [], 1 if w.proc or w.jobs else 60)[0]:
                    for msg in mux.read():
                        w.message(msg)
            except (OSError, plistlib.InvalidFileException):
                # Normal when nothing is plugged in: distributions stop usbmuxd then.
                if mux:
                    mux.close()
                    mux = None
                w.unplug_all()
                time.sleep(3)
            w.tick()
    finally:
        w.stop()


# --------------------------------------------------------------- service ---
def _unit_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user" / UNIT


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def unit_text() -> str:
    env = "".join(f"Environment={_quote(f'{k}={os.environ[k]}')}\n"
                  for k in ("IPALOAD_HOME", "IPALOAD_ANISETTE", "IPALOAD_EXTRA_CA", "ZSIGN",
                            "XDG_CONFIG_HOME", "XDG_DATA_HOME") if os.environ.get(k))
    exe = _quote(sys.executable).replace("$", "$$")
    return f"""[Unit]
Description=ipaload: tự gia hạn app iPhone/iPad khi cắm cáp USB hoặc qua Wi-Fi

[Service]
ExecStart={exe} -m ipaload auto run
WorkingDirectory=/
Restart=on-failure
RestartSec=10
{env}
[Install]
WantedBy=default.target
"""


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)
    except FileNotFoundError:
        raise SystemExit("Máy này không có systemd. Hãy tự chạy `ipaload auto run` khi đăng nhập "
                         "(vd. thêm `exec --no-startup-id ipaload auto run` vào cấu hình i3).") from None


def enable(args) -> None:
    from .signer import find_zsign

    find_zsign()
    if args.days:
        cfg = load_config()
        cfg["renew_days"] = args.days
        save_config(cfg)
    path = _unit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(unit_text())
    for cmd in (["daemon-reload"], ["enable", UNIT], ["restart", UNIT]):
        res = _systemctl(*cmd)
        if res.returncode:
            raise SystemExit(f"systemctl --user {' '.join(cmd)} lỗi: {res.stderr.strip()}")
    print(f"✅ Đã bật tự gia hạn. Khi cắm cáp, app còn dưới {threshold(args):g} ngày sẽ được gia hạn.")
    # Through systemd, because that is where the real notifications come from.
    test = subprocess.run(["systemd-run", "--user", "--wait", "--collect", "--quiet", "--working-directory=/",
                           sys.executable, "-m", "ipaload", "auto", "test-notify"], capture_output=True, text=True)
    if test.returncode:
        print("⚠ Không hiện được thông báo trên màn hình. Cài: sudo apt install libnotify-bin dunst, "
              "đăng xuất rồi đăng nhập lại, sau đó chạy lại lệnh này. (Việc gia hạn vẫn chạy.)")
    else:
        print("   Một thông báo thử vừa được gửi lên màn hình.")
    entries = library.load()
    if entries:
        print("   App được theo dõi: " + ", ".join(e["name"] for e in entries))
    else:
        print("⚠ Chưa có app nào được ghi nhớ. Cài lại mỗi app một lần bằng `ipaload install` "
              "(kèm đúng --bundle-id / --apple-id đã dùng) để ipaload giữ IPA và tự gia hạn từ lần sau.")


def disable(args) -> None:
    _systemctl("disable", "--now", UNIT)
    _unit_path().unlink(missing_ok=True)
    _systemctl("daemon-reload")
    print("Đã tắt tự gia hạn. Vẫn gia hạn tay được bằng `ipaload renew`.")


def status(args) -> None:
    from .cli import cmd_apps

    active = _systemctl("is-active", UNIT).stdout.strip() == "active"
    print(f"Tự gia hạn khi cắm cáp: {'đang bật' if active else 'đang tắt (bật: ipaload auto enable)'}")
    from . import tailscale
    from .wifi import enabled

    print("Gia hạn qua Tailscale: " + (", ".join(e["name"] for e in tailscale.devices().values()) or "chưa bật"))
    print("Gia hạn qua Wi-Fi: " + (", ".join(enabled()) or "chưa bật (cắm cáp rồi chạy: ipaload wifi on)"))
    print(f"Ngưỡng: còn dưới {threshold(args):g} ngày")
    last = read_json(config_dir() / "auto-last.json")
    if last:
        print(f"Lần gần nhất ({last['time']}): {last['title']}\n{last['body']}")
    print(f"Log: journalctl --user -u {UNIT}\n")
    args.udid, args.action = None, "list"
    cmd_apps(args)


def test_notify(args) -> int:
    return 1 if notify("ipaload", "Tự gia hạn đã bật. Kết quả sẽ hiện ở đây.") else 0
