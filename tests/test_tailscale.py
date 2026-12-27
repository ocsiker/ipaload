"""Tailscale: finding the peer and port, routing calls through RemotePairing, and the renewal fallback."""

import json
import socket

import pytest

import ipaload.device as device
from ipaload import auto, cli, tailscale
from tests.test_renew import UDID, _age, _install, world  # noqa: F401

STATUS = {"BackendState": "Running", "Peer": {
    "a": {"OS": "iOS", "DNSName": "myphone.tail1.ts.net.", "TailscaleIPs": ["fd7a::1", "127.0.0.1"], "Online": True},
    "b": {"OS": "linux", "DNSName": "server.tail1.ts.net.", "TailscaleIPs": ["100.1.1.2"], "Online": True}}}


@pytest.fixture
def phone(tmp_path, monkeypatch):
    """Fake pymobiledevice3 + tailscale. The device answers only through RemotePairing on `port`."""
    monkeypatch.setenv("IPALOAD_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(device, "_wifi", set())
    monkeypatch.setattr(device, "_remote", {})
    srv = socket.create_server(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    log = tmp_path / "calls"
    pad = json.dumps([{"UniqueDeviceID": UDID, "DeviceName": "MyPhone"}])
    exe = tmp_path / "pmd3"
    exe.write_text(f"""#!/bin/sh
echo "$*" >> {log}
case "$*" in
  usbmux*) cat {tmp_path}/usb ;;
  "bonjour mobdev2") echo '[]' ;;
  "bonjour remotepairing") cat {tmp_path}/ports ;;
  *"--remotepairing-host 127.0.0.1:{port} "*) echo '{{"com.a": {{}}}}' ;;
  "lockdown remotepairing"*) echo '{{}}' ;;
  *) echo 'no route' >&2; exit 1 ;;
esac
""")
    exe.chmod(0o755)
    ts = tmp_path / "tailscale"
    ts.write_text(f"#!/bin/sh\ncat {tmp_path}/status\n")
    ts.chmod(0o755)
    (tmp_path / "status").write_text(json.dumps(STATUS))
    (tmp_path / "usb").write_text(pad)
    (tmp_path / "ports").write_text(json.dumps([{"hostname": "fe80::1%eth0", "port": port}]))
    import os
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setattr(device, "_pmd3", lambda: [str(exe)])

    class P:
        pass

    P.port, P.tmp, P.calls = port, tmp_path, staticmethod(lambda: log.read_text().splitlines())
    yield P
    srv.close()


def test_on_pairs_finds_the_port_and_installs_through_it(phone, capsys):
    assert cli.main(["tailscale", "on"]) == 0
    assert f"lockdown remotepairing --pair --udid {UDID}" in phone.calls()
    assert tailscale.devices() == {UDID: {"ip": "127.0.0.1", "port": phone.port, "name": "MyPhone"}}
    assert "✅" in capsys.readouterr().out

    # Away from home: no cable, nothing on Bonjour. The remembered port is enough.
    device._remote.clear()
    assert device.pick_device(None, tailscale_only=True)["UniqueDeviceID"] == UDID and device.is_wireless(UDID)
    (phone.tmp / "usb").write_text("[]"), (phone.tmp / "ports").write_text("[]")
    device._remote.clear()
    assert device.pick_device(None)["UniqueDeviceID"] == UDID
    device.install("a.ipa", UDID)
    assert phone.calls()[-1] == f"apps install a.ipa --remotepairing-host 127.0.0.1:{phone.port} --udid {UDID}"
    assert cli.main(["tailscale", "status"]) == 0 and "✅" in capsys.readouterr().out
    assert cli.main(["tailscale", "off"]) == 0 and not tailscale.devices()


def test_scan_finds_an_unknown_port(phone, monkeypatch):
    (phone.tmp / "ports").write_text("[]")
    monkeypatch.setattr(tailscale, "SCAN", range(phone.port - 50, phone.port + 50))
    tailscale._save(UDID, {"ip": "127.0.0.1", "port": None, "name": "x"})
    assert tailscale.connect(UDID) is None and not device.is_wireless(UDID)
    assert tailscale.connect(UDID, scan=True) == {"com.a": {}}
    assert tailscale.devices()[UDID]["port"] == phone.port


def test_unattended_scan_after_a_restart(phone, monkeypatch):
    (phone.tmp / "ports").write_text("[]")
    monkeypatch.setattr(tailscale, "SCAN", range(phone.port - 50, phone.port + 50))
    old = {"ip": "127.0.0.1", "port": 1, "name": "x"}
    tailscale._save(UDID, old)
    assert tailscale.connect(UDID, scan=True, unattended=True) == {"com.a": {}}
    assert tailscale.devices()[UDID]["port"] == phone.port

    # The next scan waits: 30 minutes when the device answers, 3 hours when it is silent.
    now = tailscale.time.time()
    monkeypatch.setattr(tailscale.time, "time", lambda: now + 3600)
    tailscale._save(UDID, old)
    monkeypatch.setattr(tailscale, "answers", lambda *a: False)
    assert tailscale.connect(UDID, scan=True, unattended=True) is None
    monkeypatch.setattr(tailscale, "answers", lambda *a: True)
    assert tailscale.connect(UDID, scan=True, unattended=True) == {"com.a": {}}


def test_answers_counts_a_refusal(phone):
    assert tailscale.answers("127.0.0.1", phone.port) and tailscale.answers("127.0.0.1", 1)


def test_tailscale_not_running_or_no_phone(phone):
    (phone.tmp / "status").write_text(json.dumps({**STATUS, "Peer": None}))
    with pytest.raises(SystemExit, match="tailnet"):
        cli.main(["tailscale", "on"])
    (phone.tmp / "status").write_text(json.dumps({"BackendState": "Stopped"}))
    with pytest.raises(SystemExit, match="tailscale up"):
        cli.main(["tailscale", "on"])


def test_auto_renewal_falls_back_to_tailscale(world, monkeypatch):  # noqa: F811
    _install(world)
    _age(1)
    tailscale._save(UDID, {"ip": "100.1.1.1", "port": 49152, "name": "iPad"})
    assert UDID in auto._wifi_due()
    apps, world.apps = world.apps, None
    args = ["renew", "--auto", "--wifi", "--quiet", "--udid", UDID]
    monkeypatch.setattr(tailscale, "connect", lambda udid, **kw: None)
    assert cli.main(args) == 75 and not world.notes

    def connect(udid, scan, unattended):
        assert scan and unattended
        world.apps = apps
        return apps

    monkeypatch.setattr(tailscale, "connect", connect)
    assert cli.main(args) == 0 and "1/1" in world.notes[-1][0]
