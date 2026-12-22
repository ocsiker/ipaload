"""Anisette data from a remote "anisette v3" server.

Apple's login servers want machine-provisioning headers (X-Apple-I-MD,
X-Apple-I-MD-M, ...) that only Apple's own software can compute. Like
SideStore, AltServer-Linux and Impactor, we ask an anisette-v3 server
(https://github.com/Dadoum/anisette-v3-server) to compute them.

The server never sees your Apple ID or password: it only sees a random
device identifier and the provisioning blobs exchanged with Apple.
You can self-host it:  docker run -d -p 6969:6969 dadoum/anisette-v3-server
and pass --anisette http://127.0.0.1:6969
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import requests

from .storage import read_json, write_json

if TYPE_CHECKING:
    from .gsa import GrandSlam

DEFAULT_ANISETTE_URL = "https://ani.iloader.app"

# Since Nov 2026 Apple rejects/stalls sign-ins whose client identity is old or
# says "macOS;". Current isideload (0.6.x) always presents this identity,
# whatever the anisette server reports; we do the same.
CLIENT_INFO_OVERRIDE = {
    "client_info": "<MacBookPro17,1> <Mac OS X;27.2.1;26B131> <com.apple.AuthKit/1 (com.apple.akd/1.0)>",
    "user_agent": "akd/1.0 CFNetwork/3896.200.61 Darwin/27.2.0",
}


class AnisetteError(RuntimeError):
    pass


class AnisetteV3:
    def __init__(self, url: str, state_path: Path, http: requests.Session):
        self.url = url.rstrip("/")
        self.state_path = state_path
        self.http = http
        self._client_info: dict | None = None
        state = read_json(state_path, {}) or {}
        ident = state.get("identifier")
        self.identifier: bytes = base64.b64decode(ident) if ident else os.urandom(16)
        adi = state.get("adi_pb")
        self.adi_pb: bytes | None = base64.b64decode(adi) if adi else None
        self.routing_info: str = ""
        if not ident:
            self._save()

    # -- identity derived from the random keychain identifier --------------
    @property
    def device_id(self) -> str:
        return str(uuid.UUID(bytes=self.identifier))

    @property
    def local_user_id(self) -> str:
        return hashlib.sha256(self.identifier).hexdigest()

    def _save(self) -> None:
        data = {"identifier": base64.b64encode(self.identifier).decode()}
        if self.adi_pb:
            data["adi_pb"] = base64.b64encode(self.adi_pb).decode()
        write_json(self.state_path, data)

    # -- server calls --------------------------------------------------------
    def client_info(self) -> dict:
        if not os.environ.get("IPALOAD_SERVER_CLIENT_INFO"):
            return dict(CLIENT_INFO_OVERRIDE)
        if self._client_info is None:
            r = self.http.get(f"{self.url}/v3/client_info", timeout=30)
            r.raise_for_status()
            self._client_info = r.json()
        return self._client_info

    @property
    def provisioned(self) -> bool:
        return self.adi_pb is not None

    def provision(self, gs: "GrandSlam") -> None:
        """Run the provisioning handshake: server <-> us <-> Apple."""
        from websockets.sync.client import connect

        start_url = gs.url("midStartProvisioning")
        end_url = gs.url("midFinishProvisioning")
        ws_url = (self.url + "/v3/provisioning_session").replace("https://", "wss://").replace("http://", "ws://")
        def extra() -> dict:
            return {"X-Apple-I-MD-LU": self.local_user_id, "X-Mme-Device-Id": self.device_id}

        with connect(ws_url, open_timeout=30) as ws:
            while True:
                msg = json.loads(ws.recv(timeout=60))
                kind = msg.get("result")
                if kind == "GiveIdentifier":
                    ws.send(json.dumps({"identifier": base64.b64encode(self.identifier).decode()}))
                elif kind == "GiveStartProvisioningData":
                    resp = gs.plist_request(start_url, {"Header": {}, "Request": {}}, extra())
                    ws.send(json.dumps({"spim": resp["spim"]}))
                elif kind == "GiveEndProvisioningData":
                    body = {"Header": {}, "Request": {"cpim": msg["cpim"]}}
                    resp = gs.plist_request(end_url, body, extra())
                    ws.send(json.dumps({"ptm": resp["ptm"], "tk": resp["tk"]}))
                elif kind == "ProvisioningSuccess":
                    self.adi_pb = base64.b64decode(msg["adi_pb"])
                    self._save()
                    return
                else:
                    raise AnisetteError(f"Anisette provisioning failed: {msg}")

    def headers(self, sim: str | None = None) -> dict[str, str]:
        """Fresh anisette headers (the one-time password changes every call).

        `sim` is the X-Apple-I-MD-DATA blob Apple sends with hsc 434 when it
        wants the anisette state resynchronised."""
        if not self.adi_pb:
            raise AnisetteError("Anisette is not provisioned yet")
        body = {
            "identifier": base64.b64encode(self.identifier).decode(),
            "adi_pb": base64.b64encode(self.adi_pb).decode(),
        }
        if sim:
            body.update(sim=sim, device_id=self.device_id, md_lu=self.local_user_id)
        r = self.http.post(f"{self.url}/v3/get_headers", json=body, timeout=30)
        r.raise_for_status()
        data = r.json()
        if data.get("result") != "Headers":
            if sim:
                raise AnisetteError(f"Máy chủ anisette không hỗ trợ resync: {data.get('message', data)}")
            # Server forgot us (e.g. it was reset): provision again next time.
            self.adi_pb = None
            self._save()
            raise AnisetteError(f"Anisette server error: {data.get('message', data)}")
        self.routing_info = data.get("X-Apple-I-MD-RINFO", "")
        # Exactly the header set isideload sends (known to work with Apple):
        # lowercase device id, and only these three.
        return {
            "X-Mme-Device-Id": self.device_id,
            "X-Apple-I-MD": data["X-Apple-I-MD"],
            "X-Apple-I-MD-M": data["X-Apple-I-MD-M"],
        }


class LocalAnisette:
    """EXPERIMENTAL: anisette computed on this machine, no server needed.

    Uses the `Anisette` Python package, which runs Apple's own Android
    anisette library (from Apple Music for Android) in an emulator. The
    ~3 MB library bundle is downloaded once and cached; the virtual device
    is provisioned directly with Apple and its state is saved locally.
    """

    url = "local"
    USER_AGENT = "akd/1.0 CFNetwork/1404.0.5 Darwin/22.3.0"

    def __init__(self, state_dir: Path):
        try:
            from anisette import Anisette
        except ImportError as e:
            raise AnisetteError("Chưa cài gói Anisette: ~/.venvs/ipaload/bin/pip install Anisette") from e
        self._Anisette = Anisette
        self.libs_path = state_dir / "anisette-local-libs.bin"
        self.prov_path = state_dir / "anisette-local-provisioning.bin"
        self.routing_info = "17106176"
        if self.libs_path.exists() and self.prov_path.exists():
            self.ani = Anisette.load(str(self.libs_path), str(self.prov_path))
        elif self.libs_path.exists():
            self.ani = Anisette.init(str(self.libs_path))
        else:
            self.ani = Anisette.init()  # downloads the library bundle
            self.ani.save_libs(str(self.libs_path))

    def client_info(self) -> dict:
        data = self._data()
        return {"client_info": data["X-MMe-Client-Info"], "user_agent": self.USER_AGENT}

    @property
    def provisioned(self) -> bool:
        return bool(self.ani.is_provisioned)

    def provision(self, gs: "GrandSlam" = None) -> None:  # talks to Apple by itself
        try:
            self.ani.provision()
        except KeyError as e:  # Apple answered without 'ptm': provisioning refused
            raise AnisetteError("Apple từ chối provisioning của thiết bị ảo (thường là mã -29003)") from e
        self.ani.save_provisioning(str(self.prov_path))

    def _data(self) -> dict:
        if not self.provisioned:
            self.provision()
        data = self.ani.get_data()
        self.routing_info = data.get("X-Apple-I-MD-RINFO", self.routing_info)
        return data

    def headers(self, sim: str | None = None) -> dict[str, str]:
        if sim:
            raise AnisetteError("Chế độ local không hỗ trợ resync")
        data = self._data()
        return {
            "X-Mme-Device-Id": data["X-Mme-Device-Id"],
            "X-Apple-I-MD": data["X-Apple-I-MD"],
            "X-Apple-I-MD-M": data["X-Apple-I-MD-M"],
        }
