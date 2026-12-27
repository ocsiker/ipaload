"""Apple developer-services API (the one Xcode uses for "automatic signing").

Works with a free Apple ID ("Personal Team"). Endpoints:
https://developerservices2.apple.com/services/QH65B2/ios/<action>.action
"""

from __future__ import annotations

import plistlib
import uuid

from .anisette import AnisetteV3
from .gsa import GrandSlam

BASE = "https://developerservices2.apple.com/services/QH65B2/"
CLIENT_ID = "XABBG36SBA"
APP_GROUPS_FEATURE = "APG3427HIY"


class DevError(RuntimeError):
    def __init__(self, code: int, message: str):
        super().__init__(f"Apple Developer lỗi {code}: {message}")
        self.code = code
        self.message = message


class TokenExpired(RuntimeError):
    pass


class DevServices:
    def __init__(self, gs: GrandSlam, anisette: AnisetteV3, adsid: str, token: str):
        self.gs = gs
        self.anisette = anisette
        self.adsid = adsid
        self.token = token

    def request(self, action: str, body: dict | None = None, platform: str = "ios/") -> dict:
        payload = {
            "clientId": CLIENT_ID,
            "protocolVersion": "QH65B2",
            "requestId": str(uuid.uuid4()).upper(),
            "userLocale": ["en_US"],
        }
        payload.update(body or {})
        headers = self.gs.base_headers()
        headers.update(self.anisette.headers())
        headers["X-Apple-GS-Token"] = self.token
        headers["X-Apple-I-Identity-Id"] = self.adsid
        url = f"{BASE}{platform}{action}.action?clientId={CLIENT_ID}"
        r = self.gs.http.post(url, data=plistlib.dumps(payload), headers=headers, timeout=60)
        if r.status_code in (401, 403):
            raise TokenExpired("Phiên đăng nhập hết hạn")
        r.raise_for_status()
        data = plistlib.loads(r.content)
        code = data.get("resultCode", 0)
        if code:
            msg = data.get("userString") or data.get("resultString") or "không rõ"
            if code == 1100:  # "Your session has expired"
                raise TokenExpired(msg)
            raise DevError(code, msg)
        return data

    # -- teams --------------------------------------------------------------
    def list_teams(self) -> list[dict]:
        return self.request("listTeams", platform="")["teams"]

    # -- devices ------------------------------------------------------------
    def list_devices(self, team_id: str) -> list[dict]:
        return self.request("listDevices", {"teamId": team_id}).get("devices", [])

    def ensure_device(self, team_id: str, udid: str, name: str) -> bool:
        """Register the device on the team. Returns True if newly added."""
        if any(d.get("deviceNumber", "").lower() == udid.lower() for d in self.list_devices(team_id)):
            return False
        try:
            self.request("addDevice", {"teamId": team_id, "name": name, "deviceNumber": udid})
        except DevError as e:
            if e.code == 35:  # already registered
                return False
            raise
        return True

    # -- certificates -------------------------------------------------------
    def list_certs(self, team_id: str) -> list[dict]:
        certs = self.request("listAllDevelopmentCerts", {"teamId": team_id}).get("certificates", [])
        out = []
        for c in certs:
            platform = c.get("certificatePlatform") or (c.get("certificateType") or {}).get("platform") or "ios"
            if platform.lower() == "ios":
                out.append(c)
        return out

    def revoke_cert(self, team_id: str, serial: str) -> None:
        self.request("revokeDevelopmentCert", {"teamId": team_id, "serialNumber": serial})

    def submit_csr(self, team_id: str, csr_pem: str, machine_name: str) -> str:
        data = self.request("submitDevelopmentCSR", {
            "teamId": team_id,
            "csrContent": csr_pem,
            "machineName": machine_name,
            "machineId": str(uuid.uuid4()).upper(),
        })
        return data["certRequest"]["certRequestId"]

    # -- app IDs & profiles ---------------------------------------------------
    def list_app_ids(self, team_id: str) -> dict:
        """Returns {"appIds": [...], "availableQuantity": n, "maxQuantity": n}."""
        return self.request("listAppIds", {"teamId": team_id})

    def add_app_id(self, team_id: str, identifier: str, name: str) -> dict:
        return self.request("addAppId", {"teamId": team_id, "identifier": identifier, "name": name})["appId"]

    def delete_app_id(self, team_id: str, app_id_id: str) -> None:
        self.request("deleteAppId", {"teamId": team_id, "appIdId": app_id_id})

    def ensure_app_group(self, team_id: str, app_id: dict, identifier: str, name: str) -> None:
        """Create App Group `identifier` if needed and enable it on `app_id`."""
        groups = self.request("listApplicationGroups", {"teamId": team_id}).get("applicationGroupList", [])
        group = next((g for g in groups if g.get("identifier") == identifier), None)
        if group is None:
            group = self.request("addApplicationGroup", {
                "teamId": team_id, "name": name, "identifier": identifier})["applicationGroup"]
        if not (app_id.get("features") or {}).get(APP_GROUPS_FEATURE):
            self.request("updateAppId", {"teamId": team_id, "appIdId": app_id["appIdId"], APP_GROUPS_FEATURE: True})
        self.request("assignApplicationGroupToAppId", {
            "teamId": team_id, "appIdId": app_id["appIdId"], "applicationGroups": group["applicationGroup"]})

    def download_profile(self, team_id: str, app_id_id: str) -> bytes:
        data = self.request("downloadTeamProvisioningProfile", {"teamId": team_id, "appIdId": app_id_id})
        return data["provisioningProfile"]["encodedProfile"]
