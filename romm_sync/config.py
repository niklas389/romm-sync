"""Config (server, device, mappings), credentials and per-mapping sync state.

Everything here is per device. Do not copy these files between devices: the
device ID and the save paths differ on each one.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from romm_sync import paths

CONFLICT_POLICIES = ("ask", "newest", "local", "server")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:64] or "game"


def valid_id(value: str) -> bool:
    return bool(_ID_RE.match(value))


@dataclass
class Mapping:
    """One RomM game linked to one local save folder, in one slot."""

    id: str  # short name used on the command line and in Steam launch options
    rom_id: int
    slot: str  # RomM pairs saves on (rom_id, slot): one slot per emulator/port
    path: str  # local save folder; ~ and $VARS are expanded
    emulator: str  # recorded on the server; also filters which server saves apply
    name: str = ""  # display name
    rom_name: str = ""
    platform: str = ""
    exclude: list[str] = field(default_factory=list)
    enabled: bool = True
    cover: str = ""  # RomM cover path, for the GUI
    backdrop: str = ""  # RomM background art / screenshot path
    logo: str = ""  # RomM logo path (ScreenScraper / ES-DE)
    media_checked: bool = False  # the media above were looked up in RomM
    game_exe: str = ""  # the game's program, for its Steam shortcut (PC ports, other games)
    steam_shortcut: bool = True  # False: sync only, the game gets no Steam shortcut on this device

    @property
    def folder(self) -> Path:
        return paths.expand(self.path)

    @property
    def file_name(self) -> str:
        return f"{self.slot}.zip"

    @property
    def title(self) -> str:
        return self.name or self.rom_name or self.id

    @classmethod
    def from_dict(cls, d: dict) -> "Mapping":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class Config:
    server_url: str = ""
    device_id: str = ""
    device_name: str = ""
    verify_tls: bool = True
    ca_file: Optional[str] = None
    conflict_policy: str = "ask"  # used when nobody can be asked: see engine.policy_resolver
    backup_keep: int = 20
    server_versions_keep: int = 10
    update_check: bool = True  # look for a new release when the app opens
    update_channel: str = "stable"  # or "prerelease"
    update_skipped: str = ""  # a version the user chose to skip
    eglantine_exe: str = ""  # Eglantine's program, for Steam shortcuts (found if empty)
    rom_dirs: list[str] = field(default_factory=list)  # where Switch game files are
    mappings: list[Mapping] = field(default_factory=list)

    # -- mappings ---------------------------------------------------------

    def get(self, mapping_id: str) -> Optional[Mapping]:
        return next((m for m in self.mappings if m.id == mapping_id), None)

    def select(self, selectors: list[str]) -> list[Mapping]:
        """Resolve ids; `@emulator` selects every mapping of that emulator; `@all` everything."""
        out: list[Mapping] = []
        for sel in selectors:
            if sel == "@all":
                found = [m for m in self.mappings if m.enabled]
            elif sel.startswith("@"):
                found = [m for m in self.mappings if m.enabled and m.emulator == sel[1:]]
            else:
                m = self.get(sel)
                found = [m] if m else []
            if not found:
                raise KeyError(sel)
            out.extend(m for m in found if m not in out)
        return out

    def add(self, mapping: Mapping, replace: bool = False) -> None:
        if not valid_id(mapping.id):
            raise ValueError(
                f"invalid id {mapping.id!r}: use lowercase letters, digits, '.', '_' or '-'"
            )
        existing = self.get(mapping.id)
        if existing and not replace:
            raise ValueError(f"a mapping named {mapping.id!r} already exists")
        clash = next(
            (
                m
                for m in self.mappings
                if m.id != mapping.id and m.rom_id == mapping.rom_id and m.slot == mapping.slot
            ),
            None,
        )
        if clash:
            raise ValueError(
                f"mapping {clash.id!r} already uses ROM {mapping.rom_id} slot {mapping.slot!r}"
            )
        if existing:
            self.mappings[self.mappings.index(existing)] = mapping
        else:
            self.mappings.append(mapping)

    def unique_id(self, base: str) -> str:
        base = slugify(base)
        candidate, n = base, 2
        while self.get(candidate):
            candidate = f"{base}-{n}"
            n += 1
        return candidate

    # -- persistence ------------------------------------------------------

    @staticmethod
    def path() -> Path:
        return paths.config_dir() / "config.json"

    @classmethod
    def load(cls) -> "Config":
        p = cls.path()
        if not p.exists():
            return cls()
        raw = json.loads(p.read_text())
        mappings = [Mapping.from_dict(m) for m in raw.pop("mappings", [])]
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        cfg = cls(**{k: v for k, v in raw.items() if k in known})
        cfg.mappings = mappings
        return cfg

    def save(self) -> None:
        data = asdict(self)
        write_json(self.path(), data)


def write_json(path: Path, data: Any, mode: int = 0o644) -> None:
    """Write atomically, so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2, sort_keys=False)
            f.write("\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


# -- credentials -----------------------------------------------------------


def credentials_path() -> Path:
    return paths.config_dir() / "credentials.json"


def load_token() -> Optional[str]:
    p = credentials_path()
    if not p.exists():
        return None
    return json.loads(p.read_text()).get("token")


def save_token(token: str) -> None:
    write_json(credentials_path(), {"token": token}, mode=0o600)


def delete_token() -> None:
    try:
        credentials_path().unlink()
    except FileNotFoundError:
        pass


# -- sync state ------------------------------------------------------------


class SyncState:
    """What each mapping looked like after its last successful sync (for display)."""

    def __init__(self) -> None:
        self.path = paths.state_dir() / "state.json"
        self.data: dict[str, dict] = {}
        if self.path.exists():
            try:
                self.data = json.loads(self.path.read_text())
            except ValueError:
                self.data = {}

    def get(self, mapping_id: str) -> dict:
        return self.data.get(mapping_id, {})

    def update(self, mapping_id: str, **values: Any) -> None:
        # Re-read first: another process (the launch wrapper) may have written it.
        fresh = SyncState()
        self.data = fresh.data
        self.data.setdefault(mapping_id, {}).update(values)
        write_json(self.path, self.data)
