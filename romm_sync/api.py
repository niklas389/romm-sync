"""A small RomM API client (5.5), standard library only."""

from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Iterable, Optional

from romm_sync import CLIENT_NAME, __version__

# What romm-sync asks for when it pairs. roms.user.write records play time.
SCOPES = [
    "assets.read",
    "assets.write",
    "devices.read",
    "devices.write",
    "roms.read",
    "platforms.read",
    "roms.user.write",
]


class ApiError(Exception):
    def __init__(self, status: int, detail: str, method: str = "", path: str = ""):
        self.status = status
        self.detail = detail
        super().__init__(f"{method} {path}: HTTP {status}: {detail}".strip())


class OfflineError(Exception):
    """The server could not be reached at all."""


def normalize_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if not url:
        raise ValueError("server URL is empty")
    if "://" not in url:
        url = "https://" + url
    if url.endswith("/api"):
        url = url[:-4]
    return url


def _safe_path(path: str) -> str:
    """Encode what may not appear in a URL as-is, such as the space in RomM's
    cover addresses (`…/big.webp?ts=2026-11-16 21:36:11`). Already-encoded
    parts are kept."""
    base, sep, query = path.partition("?")
    base = urllib.parse.quote(base, safe="/%:@!$&'()*+,;=-._~")
    if sep:
        query = urllib.parse.quote(query, safe="=&%:@!$'()*+,;/?-._~")
    return base + sep + query


class RommClient:
    def __init__(
        self,
        server_url: str,
        token: Optional[str] = None,
        *,
        verify_tls: bool = True,
        ca_file: Optional[str] = None,
        timeout: float = 30.0,
    ):
        self.server_url = normalize_url(server_url)
        self.token = token
        self.timeout = timeout
        if ca_file:
            self._ctx = ssl.create_default_context(cafile=ca_file)
        else:
            self._ctx = ssl.create_default_context()
        if not verify_tls:
            self._ctx.check_hostname = False
            self._ctx.verify_mode = ssl.CERT_NONE

    # -- plumbing ---------------------------------------------------------

    def _url(self, path: str, params: Optional[dict] = None) -> str:
        url = f"{self.server_url}/api{path}"
        if params:
            clean = []
            for k, v in params.items():
                if v is None:
                    continue
                values = v if isinstance(v, (list, tuple)) else [v]
                for item in values:
                    if isinstance(item, bool):
                        item = "true" if item else "false"
                    clean.append((k, str(item)))
            if clean:
                url += "?" + urllib.parse.urlencode(clean)
        return url

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict] = None,
        json_body: Any = None,
        body: Optional[bytes] = None,
        content_type: Optional[str] = None,
        auth: bool = True,
        raw: bool = False,
        timeout: Optional[float] = None,
        absolute: bool = False,
    ) -> Any:
        headers = {
            "Accept": "application/json",
            "User-Agent": f"{CLIENT_NAME}/{__version__}",
        }
        data = body
        if json_body is not None:
            data = json.dumps(json_body).encode()
            headers["Content-Type"] = "application/json"
        elif content_type:
            headers["Content-Type"] = content_type
        if auth and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        url = self.server_url + _safe_path(path) if absolute else self._url(path, params)
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(
                req, timeout=timeout or self.timeout, context=self._ctx
            ) as resp:
                payload = resp.read()
        except urllib.error.HTTPError as e:
            raw_detail = e.read()
            detail = raw_detail.decode(errors="replace")
            try:
                parsed = json.loads(raw_detail)
                if isinstance(parsed, dict) and "detail" in parsed:
                    detail = parsed["detail"]
                    if not isinstance(detail, str):
                        detail = json.dumps(detail)
            except ValueError:
                pass
            raise ApiError(e.code, detail, method, path) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            reason = getattr(e, "reason", e)
            raise OfflineError(f"cannot reach {self.server_url}: {reason}") from None
        if raw:
            return payload
        if not payload:
            return None
        try:
            return json.loads(payload)
        except ValueError:
            # A proxy's sign-in or error page, served with status 200.
            raise ApiError(
                200, "the server did not answer with RomM data (a sign-in or proxy page?)", method, path
            ) from None

    # -- pairing ----------------------------------------------------------

    def device_auth_init(
        self, identifier: str, name: str, platform: str, scopes: Iterable[str] = SCOPES
    ) -> dict:
        return self.request(
            "POST",
            "/auth/device/init",
            auth=False,
            json_body={
                "client_device_identifier": identifier,
                "name": name,
                "client": CLIENT_NAME,
                "platform": platform,
                "client_version": __version__,
                "requested_scopes": list(scopes),
            },
        )

    def device_auth_token(self, device_code: str) -> dict:
        """Poll once. Raises ApiError(400, 'authorization_pending' | 'slow_down' | ...)."""
        return self.request(
            "POST", "/auth/device/token", auth=False, json_body={"device_code": device_code}
        )

    def exchange_pair_code(self, code: str) -> dict:
        return self.request(
            "POST", "/client-tokens/exchange", auth=False, json_body={"code": code.strip()}
        )

    def register_device(self, name: str, platform: str, hostname: str) -> dict:
        return self.request(
            "POST",
            "/devices",
            json_body={
                "name": name,
                "platform": platform,
                "client": CLIENT_NAME,
                "client_version": __version__,
                "hostname": hostname,
                "sync_mode": "api",
                "allow_existing": True,
            },
        )

    def get_device(self, device_id: str) -> dict:
        return self.request("GET", f"/devices/{device_id}")

    # -- library ----------------------------------------------------------

    def search_roms(
        self, term: str, limit: int = 25, platform_ids: Optional[list[int]] = None
    ) -> list[dict]:
        page = self.request(
            "GET",
            "/roms",
            params={
                "search_term": term,
                "platform_ids": platform_ids,
                "limit": limit,
                "with_filter_values": False,
                "with_rom_id_index": False,
                "with_provider_metadata": False,
                "with_total": False,
            },
        )
        return page.get("items", []) if isinstance(page, dict) else page

    def get_roms(self, rom_ids: list[int]) -> list[dict]:
        if not rom_ids:
            return []
        page = self.request(
            "GET",
            "/roms",
            params={
                "rom_ids": rom_ids,
                "with_filter_values": False,
                "with_rom_id_index": False,
                "with_provider_metadata": False,
                "with_total": False,
            },
        )
        return page.get("items", []) if isinstance(page, dict) else page

    def get_rom(self, rom_id: int) -> dict:
        """One game with all its details, including its media."""
        return self.request("GET", f"/roms/{int(rom_id)}")

    def fetch_asset(self, path: str) -> bytes:
        """A server resource such as a cover (`path_cover_small`)."""
        if not path.startswith("/"):
            raise ValueError("asset path must start with /")
        return self.request("GET", path, raw=True, absolute=True)

    def get_platforms(self) -> list[dict]:
        return self.request("GET", "/platforms")

    # -- saves and sync ---------------------------------------------------

    def negotiate(
        self,
        saves: list[dict],
        *,
        device_id: Optional[str] = None,
        rom_ids: Optional[list[int]] = None,
        restore_unlisted: bool = False,
        emulators: Optional[list[str]] = None,
    ) -> dict:
        return self.request(
            "POST",
            "/sync/negotiate",
            json_body={
                "device_id": device_id,
                "saves": saves,
                "rom_ids": rom_ids,
                "restore_unlisted": restore_unlisted,
                "emulators": emulators,
            },
        )

    def complete_session(
        self,
        session_id: int,
        completed: int,
        failed: int,
        play_sessions: Optional[list[dict]] = None,
    ) -> dict:
        body: dict[str, Any] = {
            "operations_completed": completed,
            "operations_failed": failed,
        }
        if play_sessions:
            body["play_sessions"] = play_sessions
        return self.request(
            "POST", f"/sync/sessions/{session_id}/complete", json_body=body
        )

    def list_saves(
        self, rom_id: int, slot: Optional[str] = None, device_id: Optional[str] = None
    ) -> list[dict]:
        return self.request(
            "GET",
            "/saves",
            params={"rom_id": rom_id, "slot": slot, "device_id": device_id},
        )

    def upload_save(
        self,
        rom_id: int,
        file_name: str,
        data: bytes,
        *,
        slot: Optional[str],
        emulator: Optional[str],
        device_id: Optional[str],
        content_hash: Optional[str],
        session_id: Optional[int] = None,
        overwrite: bool = False,
        autocleanup_limit: Optional[int] = None,
    ) -> dict:
        boundary = f"romm-sync-{uuid.uuid4().hex}"
        safe_name = file_name.replace('"', "_").replace("\r", "_").replace("\n", "_")
        body = b"".join(
            [
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="saveFile"; filename="{safe_name}"\r\n'.encode(),
                b"Content-Type: application/zip\r\n\r\n",
                data,
                f"\r\n--{boundary}--\r\n".encode(),
            ]
        )
        return self.request(
            "POST",
            "/saves",
            params={
                "rom_id": rom_id,
                "slot": slot,
                "emulator": emulator,
                "device_id": device_id,
                "content_hash": content_hash,
                "session_id": session_id,
                "overwrite": overwrite,
                "autocleanup": autocleanup_limit is not None,
                "autocleanup_limit": autocleanup_limit,
            },
            body=body,
            content_type=f"multipart/form-data; boundary={boundary}",
            timeout=max(self.timeout, 300),
        )

    def download_save(
        self,
        save_id: int,
        *,
        device_id: Optional[str] = None,
        session_id: Optional[int] = None,
        optimistic: bool = False,
    ) -> bytes:
        return self.request(
            "GET",
            f"/saves/{save_id}/content",
            params={
                "device_id": device_id,
                "session_id": session_id,
                "optimistic": optimistic,
            },
            raw=True,
            timeout=max(self.timeout, 300),
        )

    def confirm_download(self, save_id: int, device_id: str, content_hash: str) -> dict:
        return self.request(
            "POST",
            f"/saves/{save_id}/downloaded",
            json_body={"device_id": device_id, "content_hash": content_hash},
        )
