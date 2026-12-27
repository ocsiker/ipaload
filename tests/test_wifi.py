"""Wi-Fi: device selection, the arguments given to pymobiledevice3, setup, and the background retries."""

import datetime as dt
import json
import plistlib
import socket
import struct
import threading

import pytest

import ipaload.device as device
from ipaload import auto, cli, library, wifi
from tests.test_renew import NOW, UDID, Clock, Proc, _age, _attached, _install, world  # noqa: F401

PHONE = {"UniqueDeviceID": "00008101-BBB", "DeviceName": "Phone"}
PAD = {"UniqueDeviceID": UDID, "DeviceName": "iPad"}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(device, "_wifi", set())
    monkeypatch.setattr(device, "_remote", {})


@pytest.fixture
def pmd3(tmp_path, monkeypatch):
    """A fake pymobiledevice3 that records its arguments."""
    log = tmp_path / "calls"
    exe = tmp_path / "pmd3"
    exe.write_text(f"""#!/bin/sh
echo "$*" >> {log}
case "$1" in
  usbmux) echo '{{USB}}' ;;
  bonjour) echo '{{WIFI}}' ;;
  apps) echo '{{"com.a": {{}}}}' ;;
esac
""")
    exe.chmod(0o755)
    monkeypatch.setattr(device, "_pmd3", lambda: [str(exe)])

    def setup(usb, wifi_devices):
        exe.write_text(exe.read_text().replace("{USB}", json.dumps(usb)).replace("{WIFI}", json.dumps(wifi_devices)))

    setup.calls = lambda: log.read_text().splitlines()
    return setup


def test_usb_is_preferred_and_wifi_is_the_fallback(pmd3):
    pmd3([PHONE], [PAD, PHONE])
    assert device.pick_device(None) == PHONE and pmd3.calls() == ["usbmux list --usb"]
    device.install("a.ipa", PHONE["UniqueDeviceID"])
    assert pmd3.calls()[-1] == "apps install a.ipa --udid 00008101-BBB"
    assert device.pick_device(UDID) == PAD
    device.install("a.ipa", UDID)
    assert pmd3.calls()[-1] == f"apps install a.ipa --mobdev2 --udid {UDID}"
    assert device.installed_apps(UDID) == {"com.a": {}}
    assert pmd3.calls()[-1] == f"apps list -t User --mobdev2 --udid {UDID}"


def test_two_wifi_devices_need_a_choice(pmd3):
    pmd3([], [PAD, PHONE])
    with pytest.raises(device.DeviceError, match="--udid"):
        device.pick_device(None)


def test_wifi_on_keeps_the_pair_record(pmd3, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("IPALOAD_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(wifi, "_pair_dir", lambda: tmp_path)
    monkeypatch.setattr(auto, "read_pair_record", lambda udid: b"record")
    pmd3([PAD], [PAD, PHONE])
    assert cli.main(["wifi", "on"]) == 0
    assert f"lockdown wifi-connections on --udid {UDID}" in pmd3.calls()
    kept = tmp_path / f"{UDID}.plist"
    assert kept.read_bytes() == b"record" and kept.stat().st_mode & 0o777 == 0o600
    assert wifi.enabled() == [UDID]
    capsys.readouterr()
    assert cli.main(["wifi", "status"]) == 0
    out = capsys.readouterr().out
    assert "✅ iPad" in out and "Phone" in out and "chưa bật" in out
    assert cli.main(["wifi", "off"]) == 0 and wifi.enabled() == []


def test_read_pair_record(tmp_path):
    path, got = str(tmp_path / "mux"), {}
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(path), srv.listen()

    def serve():
        c, _ = srv.accept()
        size = struct.unpack("<IIII", c.recv(16))[0]
        got.update(plistlib.loads(c.recv(size - 16)))
        body = plistlib.dumps({"PairRecordData": b"secret"})
        c.sendall(struct.pack("<IIII", 16 + len(body), 1, 8, 1) + body)
        c.close()

    t = threading.Thread(target=serve)
    t.start()
    assert auto.read_pair_record(UDID, path) == b"secret"
    t.join(), srv.close()
    assert got["MessageType"] == "ReadPairRecord" and got["PairRecordID"] == UDID


def test_watcher_tries_wifi_only_when_due_and_unplugged():
    calls, clock, due = [], Clock(), {}

    def spawn(udid, quiet, last, wifi=False):
        calls.append((wifi, last, Proc()))
        return calls[-1][2]

    w = auto.Watcher(spawn, clock, lambda: due)

    def step(seconds=0):
        clock.t += seconds
        w.tick()

    def finish(rc):
        calls[-1][2].rc = rc
        w.tick()

    step()
    assert not calls
    due[UDID] = dt.timedelta(days=2)
    step(60)
    assert len(calls) == 1 and calls[0][:2] == (True, False)
    finish(75)  # asleep
    step(599)
    assert len(calls) == 1
    step(61)
    assert len(calls) == 2
    finish(75)
    due[UDID] = dt.timedelta(hours=20)  # close to expiring: this attempt may warn, the next one not again
    step(700)
    assert calls[2][:2] == (True, True)
    finish(75)
    step(1300)
    assert calls[3][:2] == (True, False)
    finish(1)  # e.g. login needed: wait hours, not minutes
    step(1900)
    assert len(calls) == 4

    # On the cable, the USB job does the work.
    w.message(_attached())
    step(auto.RECHECK)
    assert calls[4][0] is False
    finish(0)
    step(120)
    assert len(calls) == 5
    due.clear()
    step(60)
    assert not w.wifi


def test_wifi_due(world):  # noqa: F811
    _install(world)
    _age(1)
    assert auto._wifi_due() == {}  # not switched on
    from ipaload.storage import load_config, save_config
    save_config({**load_config(), "wifi_devices": [UDID]})
    assert dt.timedelta(hours=23) < auto._wifi_due()[UDID] <= dt.timedelta(days=1)
    _age(5)
    assert auto._wifi_due() == {}


def test_renew_over_wifi(world, monkeypatch):  # noqa: F811
    _install(world)
    _age(1)
    args = ["renew", "--auto", "--wifi", "--quiet", "--udid", UDID]
    ok = device.install

    def gone(path, udid):
        world.apps = None
        raise device.DeviceError("connection lost")

    apps = world.apps
    monkeypatch.setattr(device, "install", gone)
    assert cli.main(args) == 75 and not world.notes  # fell asleep half-way: silent, tried again later
    assert library.expiry(library.load()[0]) - NOW < dt.timedelta(days=2)
    world.apps = apps
    monkeypatch.setattr(device, "install", ok)
    assert cli.main(args) == 0 and device.is_wireless(UDID)
    assert "1/1" in world.notes[-1][0]
