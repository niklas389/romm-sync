"""Pair this device with RomM and keep its token.

Two ways, both work with OIDC (Authentik) sign-in, because the approval happens
in the RomM web UI where you are already signed in:

* Device flow (default): romm-sync shows a code / QR link, you approve it in
  RomM. The token is bound to this device.
* Pairing code: you create a client token in RomM (Profile -> Client API
  Tokens), press "Pair", and type the 8-digit code here.
"""

from __future__ import annotations

import hashlib
import platform as _platform
import socket
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from romm_sync import config as cfgmod
from romm_sync.api import ApiError, RommClient


def device_platform() -> str:
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("ID="):
                return line.split("=", 1)[1].strip().strip('"') or "linux"
    except OSError:
        pass
    return _platform.system().lower() or "linux"


def device_identifier() -> str:
    """Stable per machine, without sending the raw machine-id."""
    try:
        raw = Path("/etc/machine-id").read_text().strip()
    except OSError:
        raw = socket.gethostname()
    return hashlib.sha256(f"romm-sync:{raw}".encode()).hexdigest()[:32]


def default_device_name() -> str:
    return socket.gethostname().split(".")[0] or "Linux"


@dataclass
class DeviceFlow:
    client: RommClient
    device_code: str
    user_code: str
    verification_url: str
    verification_url_complete: str
    expires_at: float
    interval: float


def start_device_flow(client: RommClient, device_name: str) -> DeviceFlow:
    r = client.device_auth_init(device_identifier(), device_name, device_platform())
    return DeviceFlow(
        client=client,
        device_code=r["device_code"],
        user_code=r["user_code"],
        verification_url=client.server_url + r["verification_path"],
        verification_url_complete=client.server_url + r["verification_path_complete"],
        expires_at=time.monotonic() + int(r.get("expires_in", 600)),
        interval=max(1, int(r.get("interval", 5))),
    )


class PairingFailed(Exception):
    pass


def poll_device_flow(
    flow: DeviceFlow,
    should_stop: Callable[[], bool] = lambda: False,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """Wait for approval. Returns the token response (access_token, device_id, scopes)."""
    interval = flow.interval
    while time.monotonic() < flow.expires_at:
        if should_stop():
            raise PairingFailed("cancelled")
        try:
            return flow.client.device_auth_token(flow.device_code)
        except ApiError as e:
            if e.status == 400 and e.detail == "authorization_pending":
                pass
            elif e.status == 400 and e.detail == "slow_down":
                interval += 5
            elif e.status == 400 and e.detail == "access_denied":
                raise PairingFailed("the request was denied in RomM") from None
            elif e.status == 400 and e.detail == "expired_token":
                raise PairingFailed("the code expired; start again") from None
            elif e.status == 429:
                interval += 5
            else:
                raise
        sleep(interval)
    raise PairingFailed("the code expired; start again")


def finish_login(
    cfg: cfgmod.Config,
    server_url: str,
    token: str,
    device_id: Optional[str],
    device_name: str,
) -> None:
    """Store the token, and register this device if the token is not bound to one."""
    client = RommClient(server_url, token, verify_tls=cfg.verify_tls, ca_file=cfg.ca_file)
    if not device_id:
        reg = client.register_device(device_name, device_platform(), socket.gethostname())
        device_id = reg["device_id"]
    cfg.server_url = client.server_url
    cfg.device_id = device_id
    cfg.device_name = device_name
    cfgmod.save_token(token)
    cfg.save()


def login_with_pair_code(cfg: cfgmod.Config, server_url: str, code: str, device_name: str) -> None:
    client = RommClient(server_url, verify_tls=cfg.verify_tls, ca_file=cfg.ca_file)
    r = client.exchange_pair_code(code)
    finish_login(cfg, server_url, r["raw_token"], r.get("device_id"), device_name)


def logout(cfg: cfgmod.Config) -> None:
    cfgmod.delete_token()
    cfg.device_id = ""
    cfg.save()
