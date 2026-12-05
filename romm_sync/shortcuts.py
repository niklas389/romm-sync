"""The Steam shortcuts of synced games, managed by romm-sync.

A shortcut is romm-sync's when its launch options run a romm-sync mapping
(`… run <mapping-id> -- %command%`). Shortcuts made by hand that way are
adopted: they keep their Steam ID, so play time, collections and controller
settings stay. romm-sync sets their name, program, launch options and
artwork, adds shortcuts for games that have none, and removes the ones whose
game was removed from romm-sync or set to sync only (no shortcut on this
device). Other shortcuts are never touched.

Steam reads shortcuts.vdf only when it starts, so changes are written while
Steam is closed (see steam.with_steam_closed).
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from romm_sync import games, paths
from romm_sync.config import Config, Mapping
from romm_sync.steam import VdfMap, _shortcuts, dumps, shortcut_id

ADD, UPDATE, KEEP, REMOVE, SKIP = "add", "update", "keep", "remove", "skip"
_RUN = re.compile(r"(?:^|\s)run\s+([a-z0-9][a-z0-9._-]*)\s+--\s+%command%")
ART_SUFFIXES = ("p", "", "_hero", "_logo")


@dataclass
class Planned:
    mapping_id: str
    name: str
    action: str
    exe: str = ""
    start_dir: str = ""
    launch_options: str = ""
    appid: int = 0
    key: Optional[str] = None  # its key in shortcuts.vdf, when it exists
    problem: str = ""
    changes: list[str] = field(default_factory=list)


def managed_id(entry: dict) -> Optional[str]:
    """The mapping a shortcut runs, if it is a romm-sync game shortcut."""
    opts = entry.get("LaunchOptions") or entry.get("launchoptions") or ""
    if not isinstance(opts, str) or "romm-sync" not in opts.lower():
        return None
    m = _RUN.search(opts)
    return m.group(1) if m else None


def shortcut_name(cfg: Config, mapping: Mapping) -> str:
    title = mapping.rom_name or mapping.title
    same_game = [m for m in cfg.mappings if m.rom_id == mapping.rom_id]
    if len(same_game) > 1:
        return f"{title} ({games.emulator_label(mapping.emulator)})"
    return title


def launch_options(self_command: str, mapping: Mapping, args: list[str], keep_tail: str = "") -> str:
    tail = " ".join(shlex.quote(a) for a in args) if args else keep_tail
    opts = f"{self_command} run {mapping.id} -- %command%"
    return f"{opts} {tail}".rstrip()


def _tail(opts: str) -> str:
    """What a hand-made shortcut passes after %command% (kept when we know no better)."""
    return opts.split("%command%", 1)[1].strip() if "%command%" in opts else ""


def plan(cfg: Config, root: Optional[VdfMap], self_command: str) -> list[Planned]:
    entries = dict(root["shortcuts"]) if root is not None else {}
    by_mapping: dict[str, tuple[str, dict]] = {}
    for key, entry in entries.items():
        if isinstance(entry, dict):
            mid = managed_id(entry)
            if mid and mid not in by_mapping:
                by_mapping[mid] = (key, entry)

    out: list[Planned] = []
    for mapping in cfg.mappings:
        name = shortcut_name(cfg, mapping)
        existing = by_mapping.get(mapping.id)
        if not mapping.steam_shortcut:
            if existing is not None:
                out.append(Planned(mapping.id, existing[1].get("AppName") or name, REMOVE, key=existing[0]))
            continue
        launch = games.launch_for(cfg, mapping)
        if existing is not None:
            key, entry = existing
            old_exe = (entry.get("Exe") or "").strip('"')
            # A hand-made shortcut's program is kept when we found none.
            exe = launch.exe or old_exe
            old_opts = entry.get("LaunchOptions") or ""
            opts = launch_options(self_command, mapping, launch.args, _tail(old_opts))
            if not exe:
                out.append(Planned(mapping.id, name, SKIP, key=key, problem=launch.problem))
                continue
            p = Planned(
                mapping.id,
                name,
                KEEP,
                exe=exe,
                start_dir=str(Path(exe).parent),
                launch_options=opts,
                appid=int(entry.get("appid") or 0) & 0xFFFFFFFF or shortcut_id(f'"{exe}"', name),
                key=key,
                problem=launch.problem if not launch.exe else "",
            )
            if entry.get("AppName") != name:
                p.changes.append("name")
            if old_exe != exe:
                p.changes.append("program")
            if old_opts != opts:
                p.changes.append("launch options")
            if p.changes:
                p.action = UPDATE
            out.append(p)
        elif launch.problem:
            out.append(Planned(mapping.id, name, SKIP, problem=launch.problem))
        else:
            out.append(
                Planned(
                    mapping.id,
                    name,
                    ADD,
                    exe=launch.exe,
                    start_dir=str(Path(launch.exe).parent),
                    launch_options=launch_options(self_command, mapping, launch.args),
                    appid=shortcut_id(f'"{launch.exe}"', name),
                )
            )

    known = {m.id for m in cfg.mappings}
    for mid, (key, entry) in by_mapping.items():
        if mid not in known:
            out.append(Planned(mid, entry.get("AppName") or mid, REMOVE, key=key))
    return out


def summary(items: list[Planned]) -> dict[str, int]:
    counts = {ADD: 0, UPDATE: 0, KEEP: 0, REMOVE: 0, SKIP: 0}
    for p in items:
        counts[p.action] += 1
    return counts


def write(cfg_dir: Path, items: list[Planned]) -> None:
    """Apply a plan to shortcuts.vdf. Steam must not be running."""
    root = _shortcuts(cfg_dir)
    shortcuts = root["shortcuts"]
    for p in items:
        if p.action == REMOVE and p.key in shortcuts:
            del shortcuts[p.key]
        elif p.action in (ADD, UPDATE, KEEP):
            entry = VdfMap(shortcuts[p.key]) if p.key in shortcuts else VdfMap()
            entry.update(
                {
                    "appid": p.appid,
                    "AppName": p.name,
                    "Exe": f'"{p.exe}"',
                    "StartDir": f'"{p.start_dir}"',
                    "LaunchOptions": p.launch_options,
                }
            )
            for k, default in (
                ("icon", ""),
                ("ShortcutPath", ""),
                ("IsHidden", 0),
                ("AllowDesktopConfig", 1),
                ("AllowOverlay", 1),
                ("OpenVR", 0),
                ("Devkit", 0),
                ("DevkitGameID", ""),
                ("DevkitOverrideAppID", 0),
                ("LastPlayTime", 0),
                ("FlatpakAppID", ""),
            ):
                entry.setdefault(k, default)
            entry.setdefault("tags", VdfMap())
            if p.key in shortcuts:
                shortcuts[p.key] = entry
            else:
                shortcuts[f"new-{p.mapping_id}"] = entry
    # Steam numbers its shortcuts 0, 1, 2, …
    renumbered = VdfMap()
    for i, entry in enumerate(shortcuts.values()):
        renumbered[str(i)] = entry
    root["shortcuts"] = renumbered
    path = cfg_dir / "shortcuts.vdf"
    if path.exists():
        shutil.copy2(path, cfg_dir / "shortcuts.vdf.romm-sync-backup")
    tmp = cfg_dir / "shortcuts.vdf.tmp"
    tmp.write_bytes(dumps(root))
    tmp.replace(path)


# -- artwork -------------------------------------------------------------------------


def _manifest_path() -> Path:
    return paths.data_dir() / "steam" / "artwork.json"


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def install_artwork(grid: Path, appid: int, images: dict[str, Path]) -> list[str]:
    """Copy prepared images (suffix -> file) into Steam's grid folder.

    Artwork set by hand in Steam is left alone: a file is only replaced when it
    is missing or is the one romm-sync wrote there last time."""
    manifest_file = _manifest_path()
    try:
        manifest = json.loads(manifest_file.read_text())
    except (OSError, ValueError):
        manifest = {}
    written = []
    grid.mkdir(parents=True, exist_ok=True)
    for suffix, src in images.items():
        target = grid / f"{appid}{suffix}.png"
        ours = manifest.get(target.name)
        others = [grid / f"{appid}{suffix}{ext}" for ext in (".jpg", ".jpeg", ".webp")]
        if any(o.exists() for o in others):
            continue  # set by hand in another format
        if target.exists() and _digest(target) != ours:
            continue  # set by hand
        shutil.copyfile(src, target)
        manifest[target.name] = _digest(target)
        written.append(target.name)
    manifest_file.parent.mkdir(parents=True, exist_ok=True)
    manifest_file.write_text(json.dumps(manifest, indent=1, sort_keys=True))
    return written


def apply(
    cfg_dir: Path,
    items: list[Planned],
    artwork: Optional[dict[str, dict[str, Path]]] = None,
) -> None:
    """Write the shortcuts, then their artwork (mapping id -> suffix -> file)."""
    write(cfg_dir, items)
    for p in items:
        if p.action in (ADD, UPDATE, KEEP) and artwork and p.mapping_id in artwork:
            install_artwork(cfg_dir / "grid", p.appid, artwork[p.mapping_id])

