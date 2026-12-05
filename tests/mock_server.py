"""A small stand-in for the RomM 5.5 endpoints romm-sync uses.

Its sync decisions follow RomM's `compare_save_state` (backend/handler/sync/
comparison.py, 5.5.0-beta.1): identical hashes are a no-op, otherwise the
device's last-sync record says which side changed. Channels/snapshots are not
modelled.
"""

from __future__ import annotations

import email.parser
import email.policy
import io
import itertools
import json
import re
import threading
import zipfile
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from romm_sync.archive import zip_content_hash


def now() -> datetime:
    return datetime.now(timezone.utc)


def ts(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.ids = itertools.count(1)
        self.tokens: dict[str, str | None] = {}  # token -> bound device id
        self.devices: dict[str, dict] = {}
        self.roms = {
            101: {"id": 101, "name": "Breath of the Wild", "fs_name": "Zelda BotW [01007EF00011E000].nsp", "platform_slug": "switch"},
            102: {"id": 102, "name": "Mario Kart World", "fs_name": "Mario Kart World [01000B900D8B0000].nsp", "platform_slug": "switch-2"},
        }
        self.saves: dict[int, dict] = {}
        self.syncs: dict[tuple[str, int], dict] = {}
        self.sessions: dict[int, dict] = {}
        self.device_flows: dict[str, dict] = {}
        self.pair_codes: dict[str, str] = {}
        self.requests: list[tuple[str, str]] = []
        self.assets: dict[str, bytes] = {}
        self.fail_next: dict[str, int] = {}

    def slot_head(self, rom_id, slot, emulators=None):
        cands = [
            s for s in self.saves.values()
            if s["rom_id"] == rom_id and s["slot"] == slot
            and (emulators is None or s["emulator"] in emulators)
        ]
        return max(cands, key=lambda s: (s["updated_at"], s["id"])) if cands else None

    def record_sync(self, device_id, save, client_hash):
        self.syncs[(device_id, save["id"])] = {
            "last_synced_at": max(now(), save["updated_at"]),
            "last_sync_hash": client_hash,
            "last_sync_server_hash": save["content_hash"],
        }


def compare(client_hash, client_ts, server, sync):
    if client_hash and client_hash == server["content_hash"]:
        return "no_op", "Content is identical"
    if sync:
        synced = sync["last_synced_at"]
        client_unchanged = client_hash and client_hash == sync["last_sync_hash"]
        server_unchanged = server["content_hash"] == sync["last_sync_server_hash"]
        client_changed = client_ts > synced and not client_unchanged
        server_changed = server["updated_at"] > synced and not server_unchanged
        if client_changed and server_changed:
            return "conflict", "Both sides changed since last sync"
        if client_changed:
            return "upload", "Client save is newer than last sync"
        if server_changed:
            return "download", "Server save is newer than last sync"
        return "no_op", "No changes since last sync"
    if client_ts > server["updated_at"]:
        return "upload", "Client save is newer (no sync history)"
    if server["updated_at"] > client_ts:
        return "download", "Server save is newer (no sync history)"
    return "conflict", "Same timestamp but different content"


def save_schema(s, device_id=None):
    return {
        "id": s["id"], "rom_id": s["rom_id"], "file_name": s["file_name"], "slot": s["slot"],
        "emulator": s["emulator"], "content_hash": s["content_hash"],
        "updated_at": s["updated_at"].isoformat(), "created_at": s["updated_at"].isoformat(),
        "file_size_bytes": len(s["data"]), "device_syncs": [],
    }


class Handler(BaseHTTPRequestHandler):
    state: State

    def log_message(self, *args):  # quiet
        pass

    # -- helpers --
    def _send(self, code, body=None, raw: bytes | None = None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
        self.send_response(code)
        self.send_header("Content-Type", "application/octet-stream" if raw is not None else "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _err(self, code, detail):
        self._send(code, {"detail": detail})

    def _body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def _json(self):
        b = self._body()
        return json.loads(b) if b else {}

    def _auth(self):
        h = self.headers.get("Authorization", "")
        tok = h[7:] if h.startswith("Bearer ") else None
        if tok not in self.state.tokens:
            self._err(401, "Not authenticated")
            return None
        return tok

    def _route(self, method):
        u = urlparse(self.path)
        q = {k: v for k, v in parse_qs(u.query).items()}
        st = self.state
        with st.lock:
            st.requests.append((method, u.path))
            key = f"{method} {u.path}"
            if st.fail_next.get(key):
                st.fail_next[key] -= 1
                return self._err(500, "injected failure")
            return self.dispatch(method, u.path, q)

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_PUT(self):
        self._route("PUT")

    # -- endpoints --
    def dispatch(self, method, path, q):
        st = self.state
        one = lambda k, d=None: q.get(k, [d])[0]  # noqa: E731

        if method == "POST" and path == "/api/auth/device/init":
            b = self._json()
            assert {"client_device_identifier", "name", "client", "requested_scopes"} <= set(b)
            code = f"dc{next(st.ids)}"
            st.device_flows[code] = {"polls": 0, "name": b["name"]}
            return self._send(201, {
                "device_code": code, "user_code": "ABCD-1234", "verification_path": "/pair/device",
                "verification_path_complete": "/pair/device?user_code=ABCD-1234",
                "expires_in": 60, "interval": 1,
            })
        if method == "POST" and path == "/api/auth/device/token":
            flow = st.device_flows.get(self._json().get("device_code"))
            if not flow:
                return self._err(400, "expired_token")
            flow["polls"] += 1
            if flow["polls"] < 2:
                return self._err(400, "authorization_pending")
            dev = f"dev-{next(st.ids)}"
            st.devices[dev] = {"name": flow["name"]}
            tok = f"rmm_{dev}"
            st.tokens[tok] = dev
            return self._send(200, {"id": 1, "access_token": tok, "device_id": dev, "scopes": [], "expires_at": None})
        if method == "POST" and path == "/api/client-tokens/exchange":
            code = self._json().get("code")
            tok = st.pair_codes.pop(code, None)
            if not tok:
                return self._err(404, "unknown code")
            st.tokens[tok] = None
            return self._send(200, {"id": 2, "name": "t", "scopes": [], "expires_at": None, "last_used_at": None,
                                    "created_at": now().isoformat(), "user_id": 1, "device_id": None, "raw_token": tok})

        if method == "GET" and path in self.state.assets:
            return self._send(200, raw=self.state.assets[path])

        tok = self._auth()
        if tok is None:
            return

        if method == "POST" and path == "/api/devices":
            b = self._json()
            dev = f"dev-{next(st.ids)}"
            st.devices[dev] = b
            return self._send(201, {"device_id": dev, "name": b.get("name"), "created_at": now().isoformat()})

        if method == "GET" and path == "/api/roms":
            if "rom_ids" in q:
                items = [st.roms[int(i)] for i in q["rom_ids"] if int(i) in st.roms]
            else:
                term = (one("search_term") or "").lower()
                items = [r for r in st.roms.values() if term in (r["name"] + r["fs_name"]).lower()]
            return self._send(200, {"items": items, "total": len(items), "limit": 50, "offset": 0})

        if method == "GET" and path.startswith("/api/roms/") and path[len("/api/roms/"):].isdigit():
            rom = st.roms.get(int(path[len("/api/roms/"):]))
            return self._send(200, rom) if rom else self._err(404, "no rom")

        if method == "POST" and path == "/api/sync/negotiate":
            b = self._json()
            dev = b.get("device_id") or st.tokens[tok]
            if dev not in st.devices:
                return self._err(404, "no device")
            emus = b.get("emulators")
            scope = set(b.get("rom_ids") or []) | {s["rom_id"] for s in b["saves"]}
            ops, matched = [], set()
            for cs in b["saves"]:
                server = st.slot_head(cs["rom_id"], cs["slot"], emus)
                if not server:
                    ops.append({"action": "upload", "rom_id": cs["rom_id"], "save_id": None, "file_name": cs["file_name"],
                                "slot": cs["slot"], "emulator": cs["emulator"], "reason": "not on server"})
                    continue
                matched.add(server["id"])
                history = {
                    s["content_hash"] for s in st.saves.values()
                    if s["rom_id"] == cs["rom_id"] and s["slot"] == cs["slot"] and s["id"] != server["id"]
                }
                if cs["content_hash"] != server["content_hash"] and cs["content_hash"] in history:
                    # compare_on_channel: the slot moved on from the client's version.
                    ops.append({"action": "download", "rom_id": cs["rom_id"], "save_id": server["id"],
                                "file_name": server["file_name"], "slot": cs["slot"], "emulator": server["emulator"],
                                "reason": "The channel moved on from the client's version",
                                "server_updated_at": server["updated_at"].isoformat(),
                                "server_content_hash": server["content_hash"]})
                    continue
                action, reason = compare(cs["content_hash"], ts(cs["updated_at"]), server, st.syncs.get((dev, server["id"])))
                if action == "no_op" and cs["content_hash"] == server["content_hash"]:
                    st.record_sync(dev, server, cs["content_hash"])
                ops.append({"action": action, "rom_id": cs["rom_id"], "save_id": server["id"], "file_name": server["file_name"],
                            "slot": cs["slot"], "emulator": server["emulator"], "reason": reason,
                            "server_updated_at": server["updated_at"].isoformat(), "server_content_hash": server["content_hash"]})
            heads = {}
            for s in st.saves.values():
                if s["slot"] and s["rom_id"] in scope and (emus is None or s["emulator"] in emus):
                    k = (s["rom_id"], s["slot"])
                    if k not in heads or (s["updated_at"], s["id"]) > (heads[k]["updated_at"], heads[k]["id"]):
                        heads[k] = s
            for s in heads.values():
                if s["id"] in matched:
                    continue
                sync = st.syncs.get((dev, s["id"]))
                if sync and s["updated_at"] <= sync["last_synced_at"] and not b.get("restore_unlisted"):
                    continue
                ops.append({"action": "download", "rom_id": s["rom_id"], "save_id": s["id"], "file_name": s["file_name"],
                            "slot": s["slot"], "emulator": s["emulator"], "reason": "Save exists on server but not on client",
                            "server_updated_at": s["updated_at"].isoformat(), "server_content_hash": s["content_hash"]})
            sid = next(st.ids)
            st.sessions[sid] = {"status": "in_progress", "device": dev}
            return self._send(200, {"session_id": sid, "operations": ops, "total_upload": 0, "total_download": 0,
                                    "total_conflict": 0, "total_no_op": 0, "total_delete": 0})

        m = re.fullmatch(r"/api/sync/sessions/(\d+)/complete", path)
        if method == "POST" and m:
            sess = st.sessions.get(int(m.group(1)))
            if not sess or sess["status"] != "in_progress":
                return self._err(400, "already completed")
            sess.update(self._json(), status="completed")
            return self._send(200, {"session": {}, "play_session_ingest": None})

        if method == "GET" and path == "/api/saves":
            rom = int(one("rom_id")) if one("rom_id") else None
            items = [save_schema(s) for s in st.saves.values()
                     if (rom is None or s["rom_id"] == rom) and (one("slot") is None or s["slot"] == one("slot"))]
            return self._send(200, items)

        if method == "POST" and path == "/api/saves":
            ctype = self.headers["Content-Type"]
            msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
                f"Content-Type: {ctype}\r\n\r\n".encode() + self._body())
            part = next(p for p in msg.iter_parts() if p.get_param("name", header="content-disposition") == "saveFile")
            data = part.get_payload(decode=True)
            zipfile.ZipFile(io.BytesIO(data)).testzip()
            rom, slot, emu = int(one("rom_id")), one("slot"), one("emulator")
            dev = one("device_id")
            overwrite = one("overwrite") == "true"
            if dev and slot and not overwrite:
                head = st.slot_head(rom, slot)
                if head and (dev, head["id"]) not in st.syncs:
                    return self._err(409, "Slot has a newer save since your last sync")
                if head and st.syncs[(dev, head["id"])]["last_sync_server_hash"] != head["content_hash"]:
                    return self._err(409, "Slot has a newer save since your last sync")
            sid = next(st.ids)
            save = {"id": sid, "rom_id": rom, "slot": slot, "emulator": emu, "data": data,
                    "file_name": part.get_filename(), "content_hash": zip_content_hash(data), "updated_at": now()}
            st.saves[sid] = save
            if dev:
                st.record_sync(dev, save, one("content_hash"))
            return self._send(200, save_schema(save))

        m = re.fullmatch(r"/api/saves/(\d+)/content", path)
        if method == "GET" and m:
            s = st.saves.get(int(m.group(1)))
            if not s:
                return self._err(404, "no save")
            dev = one("device_id")
            if dev and one("optimistic", "true") == "true":
                st.record_sync(dev, s, s["content_hash"])
            return self._send(200, raw=s["data"])

        m = re.fullmatch(r"/api/saves/(\d+)/downloaded", path)
        if method == "POST" and m:
            s = st.saves[int(m.group(1))]
            b = self._json()
            st.record_sync(b["device_id"], s, b.get("content_hash"))
            return self._send(200, save_schema(s))

        return self._err(404, f"no route {method} {path}")


class MockRomm:
    def __init__(self) -> None:
        self.state = State()
        handler = type("H", (Handler,), {"state": self.state})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()

    def add_token(self, device_name="test") -> tuple[str, str]:
        dev = f"dev-{next(self.state.ids)}"
        self.state.devices[dev] = {"name": device_name}
        tok = f"rmm_{dev}"
        self.state.tokens[tok] = dev
        return tok, dev
