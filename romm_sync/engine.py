"""Sync one mapping (a RomM game + slot <-> a local save folder).

The server decides what to do (`POST /api/sync/negotiate`): it compares the
device's current hash with what this device last synced and with the slot's
newest version. romm-sync carries the decision out, and backs up anything it
is about to replace.
"""

from __future__ import annotations

import fcntl
import logging
import os
import socket
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Optional

from romm_sync import archive, paths
from romm_sync.api import ApiError, OfflineError, RommClient
from romm_sync.config import Config, Mapping, SyncState

log = logging.getLogger("romm_sync")

# Conflict choices
KEEP_LOCAL = "local"  # upload this device's save over the server's
KEEP_SERVER = "server"  # replace this device's save with the server's
KEEP_BOTH = "both"  # take the server's, and store this device's on the server as an extra (slotless) save
SKIP = "skip"  # change nothing now; the conflict comes back next sync
CHOICES = (KEEP_LOCAL, KEEP_SERVER, KEEP_BOTH, SKIP)


@dataclass
class Conflict:
    mapping: Mapping
    local_updated_at: datetime
    local_hash: str
    local_files: int
    server_saved_at: Optional[datetime]  # newest file time inside the server's copy
    server_uploaded_at: Optional[datetime]
    server_hash: Optional[str]
    server_save_id: Optional[int]
    server_device: Optional[str]  # name of the device that uploaded it, when known
    reason: str

    @property
    def newer(self) -> str:
        server = self.server_saved_at or self.server_uploaded_at
        if server is None or self.local_updated_at >= server:
            return KEEP_LOCAL
        return KEEP_SERVER


Resolver = Callable[[Conflict], str]
Progress = Callable[[str], None]


@dataclass
class SyncResult:
    mapping_id: str
    status: str  # in_sync | uploaded | downloaded | conflict_skipped | deleted_on_server | offline | error | empty
    message: str
    backup: Optional[Path] = None
    details: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status not in ("offline", "error", "conflict_skipped", "deleted_on_server")


def policy_resolver(policy: str) -> Resolver:
    """A resolver that never asks: for scripts, and for when no window can be shown."""

    def resolve(c: Conflict) -> str:
        if policy == "local":
            return KEEP_LOCAL
        if policy == "server":
            return KEEP_SERVER
        # "newest" and "ask" without a UI: newest wins (the loser is always backed up)
        return c.newer

    return resolve


def parse_time(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


# -- backups ----------------------------------------------------------------


def backup_dir(mapping_id: str) -> Path:
    return paths.data_dir() / "backups" / mapping_id


def write_backup(mapping_id: str, data: bytes, label: str, keep: int) -> Path:
    d = backup_dir(mapping_id)
    d.mkdir(parents=True, exist_ok=True)
    stamp = now_utc().strftime("%Y%m%dT%H%M%S%fZ")
    target = d / f"{stamp}-{label}.zip"
    tmp = target.with_suffix(".part")
    tmp.write_bytes(data)
    os.replace(tmp, target)
    for old in list_backups(mapping_id)[keep:]:
        old.unlink(missing_ok=True)
    return target


def list_backups(mapping_id: str) -> list[Path]:
    """Newest first."""
    d = backup_dir(mapping_id)
    if not d.is_dir():
        return []
    return sorted(d.glob("*.zip"), reverse=True)


# -- locking ----------------------------------------------------------------


class Busy(Exception):
    pass


@contextmanager
def mapping_lock(mapping_id: str, wait: bool = True) -> Iterator[None]:
    d = paths.state_dir() / "locks"
    d.mkdir(parents=True, exist_ok=True)
    with open(d / f"{mapping_id}.lock", "w") as f:
        flags = fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB)
        try:
            fcntl.flock(f, flags)
        except BlockingIOError:
            raise Busy(f"{mapping_id} is being synced by another process") from None
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


# -- engine -----------------------------------------------------------------


class SyncEngine:
    def __init__(self, config: Config, client: RommClient, state: Optional[SyncState] = None):
        self.config = config
        self.client = client
        self.state = state or SyncState()

    def sync(
        self,
        mapping: Mapping,
        resolver: Optional[Resolver] = None,
        progress: Optional[Progress] = None,
        play_session: Optional[dict] = None,
    ) -> SyncResult:
        resolver = resolver or policy_resolver(self.config.conflict_policy)
        say = progress or (lambda _msg: None)
        try:
            with mapping_lock(mapping.id):
                result = self._sync(mapping, resolver, say, play_session)
        except OfflineError as e:
            result = SyncResult(mapping.id, "offline", str(e))
        except (ApiError, archive.ArchiveError, OSError, Busy) as e:
            log.exception("sync of %s failed", mapping.id)
            result = SyncResult(mapping.id, "error", str(e))
        except Exception as e:  # a surprise must not keep the game from starting
            log.exception("sync of %s failed unexpectedly", mapping.id)
            result = SyncResult(mapping.id, "error", f"Unexpected error: {e or type(e).__name__}")
        log.info("%s: %s (%s)", mapping.id, result.status, result.message)
        self.state.update(
            mapping.id,
            last_attempt=now_utc().isoformat(),
            last_status=result.status,
            last_message=result.message,
            **({"last_success": now_utc().isoformat()} if result.ok else {}),
        )
        return result

    # The steps below run with the mapping's lock held.

    def _sync(
        self, m: Mapping, resolve: Resolver, say: Progress, play_session: Optional[dict]
    ) -> SyncResult:
        if not self.config.device_id:
            raise ApiError(0, "this device is not registered; sign in first")
        say("Reading local save")
        local = archive.scan(m.folder, m.exclude)
        client_saves = []
        if local:
            client_saves.append(
                {
                    "rom_id": m.rom_id,
                    "file_name": m.file_name,
                    "slot": m.slot,
                    "emulator": m.emulator,
                    "content_hash": local.content_hash,
                    "updated_at": local.updated_at.isoformat(),
                    "file_size_bytes": local.size_bytes,
                }
            )
        say("Asking RomM what changed")
        neg = self.client.negotiate(
            client_saves,
            device_id=self.config.device_id,
            rom_ids=[m.rom_id],
            emulators=[m.emulator],
            # A missing local folder is a lost save, not a deliberate deletion.
            restore_unlisted=local is None,
        )
        session_id = neg.get("session_id")
        ops = [
            op
            for op in neg.get("operations", [])
            if op.get("rom_id") == m.rom_id and op.get("slot") == m.slot
        ]
        op = next((o for o in ops if o["action"] != "no_op"), ops[0] if ops else None)
        done = failed = 0
        try:
            result = self._apply(m, local, op, session_id, resolve, say)
            if result.status in ("uploaded", "downloaded"):
                done = 1
        except Exception:
            failed = 1
            raise
        finally:
            if session_id is not None:
                self._complete(session_id, done, failed, play_session if not failed else None)
        return result

    def _apply(
        self,
        m: Mapping,
        local: Optional[archive.LocalSave],
        op: Optional[dict],
        session_id: Optional[int],
        resolve: Resolver,
        say: Progress,
    ) -> SyncResult:
        action = op["action"] if op else "no_op"
        if action == "no_op" or op is None:
            if local is None:
                return SyncResult(m.id, "empty", "No save on this device or on the server yet")
            self.state.update(m.id, hash=local.content_hash, synced_at=now_utc().isoformat())
            return SyncResult(m.id, "in_sync", "Already up to date")

        if action == "upload":
            assert local is not None
            try:
                return self._upload(m, local, session_id, say, overwrite=False)
            except ApiError as e:
                if e.status != 409:
                    raise
                # The slot moved on between negotiating and uploading.
                op = self._newest_server_op(m) or op
                action = "conflict"
                op = dict(op, reason=f"{e.detail}")

        if action == "download":
            return self._download(m, local, op, session_id, say, label="replaced")

        if action == "conflict":
            assert local is not None
            save_id = op.get("save_id")
            server_data = None
            if save_id is not None:
                say("Fetching the server's copy")
                # Not marked as synced: this is only a look (and a backup).
                server_data = self.client.download_save(save_id)
            conflict = Conflict(
                mapping=m,
                local_updated_at=local.updated_at,
                local_hash=local.content_hash,
                local_files=local.file_count,
                server_saved_at=archive.newest_entry_time(server_data) if server_data else None,
                server_uploaded_at=parse_time(op.get("server_updated_at")),
                server_hash=op.get("server_content_hash"),
                server_save_id=save_id,
                server_device=self._uploader_name(m, save_id),
                reason=op.get("reason", "Both sides changed since the last sync"),
            )
            say("Both copies changed")
            choice = resolve(conflict)
            log.info("%s: conflict resolved as %s", m.id, choice)
            if choice == KEEP_LOCAL:
                backup = None
                if server_data is not None:
                    backup = write_backup(m.id, server_data, "server-conflict", self.config.backup_keep)
                result = self._upload(m, local, session_id, say, overwrite=True)
                result.backup = backup
                result.message = "Conflict: kept this device's save (server copy backed up)"
                return result
            if choice in (KEEP_SERVER, KEEP_BOTH):
                if conflict.server_save_id is None:
                    raise ApiError(409, "the server reported a conflict without a save to download")
                if choice == KEEP_BOTH:
                    say("Storing this device's save on the server as an extra copy")
                    stamp = now_utc().strftime("%Y%m%d-%H%M%S")
                    host = socket.gethostname().split(".")[0] or "device"
                    self.client.upload_save(
                        m.rom_id,
                        f"{m.slot}-conflict-{host}-{stamp}.zip",
                        archive.build_zip(local),
                        slot=None,  # slotless: kept as an archive, never synced back
                        emulator=m.emulator,
                        device_id=None,
                        content_hash=None,
                    )
                result = self._download(
                    m, local, op, session_id, say, label="local-conflict", data=server_data
                )
                result.message = (
                    "Conflict: took the server's save (this device's copy backed up"
                    + (" and stored on the server)" if choice == KEEP_BOTH else ")")
                )
                return result
            return SyncResult(
                m.id, "conflict_skipped", "Conflict left unresolved; nothing was changed"
            )

        if action == "delete":
            return SyncResult(
                m.id,
                "deleted_on_server",
                "This save was deleted on the server. The local copy was kept and not uploaded;"
                " move or delete the local folder to sync again.",
            )

        return SyncResult(m.id, "error", f"Unknown action from server: {action}")

    def _upload(
        self,
        m: Mapping,
        local: archive.LocalSave,
        session_id: Optional[int],
        say: Progress,
        overwrite: bool,
    ) -> SyncResult:
        say("Uploading save")
        data = archive.build_zip(local)
        # Files may have changed while zipping (a game still writing): hash what we send.
        sent_hash = archive.zip_content_hash(data)
        saved = self.client.upload_save(
            m.rom_id,
            m.file_name,
            data,
            slot=m.slot,
            emulator=m.emulator,
            device_id=self.config.device_id,
            content_hash=sent_hash,
            session_id=session_id,
            overwrite=overwrite,
            autocleanup_limit=self.config.server_versions_keep or None,
        )
        server_hash = (saved or {}).get("content_hash")
        if server_hash and server_hash != sent_hash:
            log.warning(
                "%s: server hash %s differs from local hash %s", m.id, server_hash, sent_hash
            )
        self.state.update(
            m.id,
            hash=sent_hash,
            synced_at=now_utc().isoformat(),
            save_id=(saved or {}).get("id"),
        )
        return SyncResult(
            m.id,
            "uploaded",
            f"Uploaded ({local.file_count} file{'s' if local.file_count != 1 else ''}, {_size(len(data))})",
            details={"save_id": (saved or {}).get("id")},
        )

    def _download(
        self,
        m: Mapping,
        local: Optional[archive.LocalSave],
        op: dict,
        session_id: Optional[int],
        say: Progress,
        label: str,
        data: Optional[bytes] = None,
    ) -> SyncResult:
        save_id = op.get("save_id")
        if save_id is None:
            raise ApiError(0, "the server asked for a download without a save id")
        if data is None:
            say("Downloading save")
            data = self.client.download_save(
                save_id, device_id=self.config.device_id, session_id=session_id, optimistic=False
            )
        got = archive.zip_content_hash(data)
        expected = op.get("server_content_hash")
        if expected and got != expected:
            raise archive.ArchiveError(
                f"downloaded save does not match the server's hash ({got} != {expected})"
            )
        backup = None
        if local is not None:
            say("Backing up the local save")
            backup = write_backup(m.id, archive.build_zip(local), label, self.config.backup_keep)
        say("Writing save")
        archive.extract_replace(data, m.folder)
        self.client.confirm_download(save_id, self.config.device_id, got)
        self.state.update(m.id, hash=got, synced_at=now_utc().isoformat(), save_id=save_id)
        when = parse_time(op.get("server_updated_at"))
        return SyncResult(
            m.id,
            "downloaded",
            "Downloaded the newer save from RomM"
            + (f" (saved {when.astimezone():%Y-%m-%d %H:%M})" if when else ""),
            backup=backup,
            details={"save_id": save_id},
        )

    def _uploader_name(self, m: Mapping, save_id: Optional[int]) -> Optional[str]:
        if save_id is None:
            return None
        try:
            saves = self.client.list_saves(m.rom_id, slot=m.slot, device_id=self.config.device_id)
        except (ApiError, OfflineError):
            return None
        save = next((s for s in saves if s.get("id") == save_id), None)
        if not save:
            return None
        origin = save.get("origin_device_id")
        for sync in save.get("device_syncs") or []:
            if sync.get("device_id") == origin:
                return sync.get("device_name")
        return None

    def _newest_server_op(self, m: Mapping) -> Optional[dict]:
        saves = [
            s
            for s in self.client.list_saves(m.rom_id, slot=m.slot)
            if s.get("slot") == m.slot and s.get("emulator") in (None, m.emulator)
        ]
        if not saves:
            return None
        newest = max(saves, key=lambda s: parse_time(s.get("updated_at")) or now_utc())
        return {
            "action": "conflict",
            "rom_id": m.rom_id,
            "slot": m.slot,
            "save_id": newest["id"],
            "server_updated_at": newest.get("updated_at"),
            "server_content_hash": newest.get("content_hash"),
        }

    def _complete(
        self, session_id: int, done: int, failed: int, play_session: Optional[dict]
    ) -> None:
        sessions = [play_session] if play_session else None
        try:
            self.client.complete_session(session_id, done, failed, sessions)
        except ApiError as e:
            if sessions and e.status == 403:
                # The token may lack roms.user.write: play time is optional.
                try:
                    self.client.complete_session(session_id, done, failed, None)
                except (ApiError, OfflineError):
                    log.warning("could not complete sync session %s", session_id)
            else:
                log.warning("could not complete sync session %s: %s", session_id, e)
        except OfflineError:
            log.warning("could not complete sync session %s: offline", session_id)


def restore_backup(mapping: Mapping, backup: Path, keep: int) -> Optional[Path]:
    """Put a backup back in place, after backing up what is there now."""
    with mapping_lock(mapping.id):
        current = archive.scan(mapping.folder, mapping.exclude)
        saved = None
        if current:
            saved = write_backup(mapping.id, archive.build_zip(current), "before-restore", keep + 1)
        archive.extract_replace(backup.read_bytes(), mapping.folder)
        return saved


def _size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"
