"""Add romm-sync to Steam as a non-Steam game, so it opens in Game Mode.

Steam keeps non-Steam shortcuts in userdata/<account>/config/shortcuts.vdf
(binary VDF). It reads that file when it starts and writes it back when it
exits, so the file may only be changed while Steam is closed:
`add_to_steam(restart=True)` closes Steam, writes, and starts it again.
"""

from __future__ import annotations

import binascii
import logging
import os
import shutil
import struct
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

APP_NAME = "romm-sync"
log = logging.getLogger("romm_sync")

# -- binary VDF -------------------------------------------------------------------

_MAP, _STR, _INT, _FLOAT, _PTR, _WSTR, _COLOR, _U64, _END, _I64 = 0, 1, 2, 3, 4, 5, 6, 7, 8, 10

class VdfMap(dict):
    """A VDF map that keeps the original value types for writing back."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.types: dict[str, int] = {}


@dataclass
class Raw:
    kind: int
    data: bytes


def _cstr(buf: bytes, i: int) -> tuple[str, int]:
    end = buf.index(b"\x00", i)
    return buf[i:end].decode("utf-8", "replace"), end + 1


def loads(buf: bytes) -> VdfMap:
    def read_map(i: int) -> tuple[VdfMap, int]:
        out = VdfMap()
        while True:
            kind = buf[i]
            i += 1
            if kind == _END:
                return out, i
            key, i = _cstr(buf, i)
            out.types[key] = kind
            if kind == _MAP:
                out[key], i = read_map(i)
            elif kind == _STR:
                out[key], i = _cstr(buf, i)
            elif kind == _INT:
                out[key] = struct.unpack_from("<i", buf, i)[0]
                i += 4
            elif kind == _FLOAT:
                out[key] = struct.unpack_from("<f", buf, i)[0]
                i += 4
            elif kind in (_PTR, _COLOR):
                out[key] = Raw(kind, buf[i : i + 4])
                i += 4
            elif kind in (_U64, _I64):
                out[key] = Raw(kind, buf[i : i + 8])
                i += 8
            else:
                raise ValueError(f"unknown VDF value type {kind} at {i - 1}")

    root, i = read_map(0)
    return root


def dumps(root: VdfMap) -> bytes:
    parts: list[bytes] = []

    def write_map(m: dict) -> None:
        for key, value in m.items():
            k = key.encode() + b"\x00"
            if isinstance(value, dict):
                parts.append(bytes([_MAP]) + k)
                write_map(value)
            elif isinstance(value, Raw):
                parts.append(bytes([value.kind]) + k + value.data)
            elif isinstance(value, int):
                parts.append(bytes([_INT]) + k + struct.pack("<I", value & 0xFFFFFFFF))
            elif isinstance(value, float):
                parts.append(bytes([_FLOAT]) + k + struct.pack("<f", value))
            else:
                parts.append(bytes([_STR]) + k + str(value).encode() + b"\x00")
        parts.append(bytes([_END]))

    write_map(root)
    return b"".join(parts)


# -- Steam locations -------------------------------------------------------------


def steam_roots() -> list[Path]:
    home = Path.home()
    out = []
    for c in (
        home / ".steam/steam",
        home / ".local/share/Steam",
        home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
    ):
        try:
            real = c.resolve()
        except OSError:
            continue
        if (real / "userdata").is_dir() and real not in out:
            out.append(real)
    return out


def user_config_dir() -> Optional[Path]:
    """The config folder of the Steam account used most recently on this device."""
    best, best_time = None, -2.0
    for root in steam_roots():
        for user in (root / "userdata").iterdir():
            if not user.name.isdigit() or user.name == "0":
                continue
            cfg = user / "config"
            stamp = max(
                (p.stat().st_mtime for p in (cfg / "localconfig.vdf", cfg / "shortcuts.vdf") if p.exists()),
                default=-1.0,
            )
            if cfg.is_dir() and stamp > best_time:
                best, best_time = cfg, stamp
    return best


def is_flatpak_steam(cfg: Path) -> bool:
    return "com.valvesoftware.Steam" in str(cfg)


# -- the shortcut -----------------------------------------------------------------


def shortcut_id(exe: str, name: str) -> int:
    """Steam's id for a non-Steam game, also used to name its artwork files."""
    return (binascii.crc32((exe + name).encode()) & 0xFFFFFFFF) | 0x80000000


@dataclass
class Target:
    exe: str  # quoted, as Steam stores it
    start_dir: str
    launch_options: str


def self_target() -> Target:
    """How Steam should start the romm-sync app on this device."""
    appimage = os.environ.get("APPIMAGE")
    if appimage:
        path = Path(appimage)
    else:
        path = Path(__file__).resolve().parent.parent / "bin" / "romm-sync"
    return Target(exe=f'"{path}"', start_dir=f'"{path.parent}"', launch_options="gui")


def _shortcuts(cfg: Path) -> VdfMap:
    path = cfg / "shortcuts.vdf"
    if path.exists() and path.stat().st_size:
        root = loads(path.read_bytes())
    else:
        root = VdfMap()
    if "shortcuts" not in root or not isinstance(root["shortcuts"], dict):
        root["shortcuts"] = VdfMap()
        root.types["shortcuts"] = _MAP
    return root


def find_shortcut(cfg: Path, target: Optional[Target] = None) -> Optional[dict]:
    target = target or self_target()
    for entry in _shortcuts(cfg)["shortcuts"].values():
        if isinstance(entry, dict) and _same_exe(entry, target):
            return entry
    return None


def _same_exe(entry: dict, target: Target) -> bool:
    exe = entry.get("Exe") or entry.get("exe") or ""
    return isinstance(exe, str) and exe.strip('"') == target.exe.strip('"')


def is_added(target: Optional[Target] = None) -> bool:
    cfg = user_config_dir()
    try:
        return cfg is not None and find_shortcut(cfg, target) is not None
    except (OSError, ValueError):
        return False


def write_shortcut(cfg: Path, icon: Optional[Path] = None, target: Optional[Target] = None) -> int:
    """Add or update the romm-sync shortcut. Steam must not be running."""
    target = target or self_target()
    root = _shortcuts(cfg)
    shortcuts = root["shortcuts"]
    appid = shortcut_id(target.exe, APP_NAME)
    existing_key = next(
        (k for k, e in shortcuts.items() if isinstance(e, dict) and _same_exe(e, target)),
        None,
    )
    entry = VdfMap(shortcuts[existing_key]) if existing_key is not None else VdfMap()
    entry.update(
        {
            "appid": appid,
            "AppName": APP_NAME,
            "Exe": target.exe,
            "StartDir": target.start_dir,
            "icon": str(icon) if icon else "",
            "ShortcutPath": "",
            "LaunchOptions": target.launch_options,
        }
    )
    for key, default in (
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
        entry.setdefault(key, default)
    if "tags" not in entry:
        entry["tags"] = VdfMap()
    key = existing_key if existing_key is not None else str(
        max((int(k) for k in shortcuts if k.isdigit()), default=-1) + 1
    )
    shortcuts[key] = entry
    path = cfg / "shortcuts.vdf"
    if path.exists():
        shutil.copy2(path, cfg / "shortcuts.vdf.romm-sync-backup")
    tmp = cfg / "shortcuts.vdf.tmp"
    tmp.write_bytes(dumps(root))
    os.replace(tmp, path)
    return appid


# -- Steam process ------------------------------------------------------------------


def steam_running() -> bool:
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            comm = (proc / "comm").read_text().strip()
        except OSError:
            continue
        if comm in ("steam", "steamwebhelper"):
            return True
    return False


def in_game_mode() -> bool:
    return os.environ.get("XDG_CURRENT_DESKTOP", "").lower() == "gamescope" or bool(
        os.environ.get("GAMESCOPE_WAYLAND_DISPLAY")
    )


def _steam_command(cfg: Path) -> list[str]:
    if is_flatpak_steam(cfg):
        return ["flatpak", "run", "com.valvesoftware.Steam"]
    return ["steam"]


def stop_steam(cfg: Path, timeout: float = 45.0) -> bool:
    sleep = time.sleep
    subprocess.Popen(
        _steam_command(cfg) + ["-shutdown"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        sleep(1)
        if not steam_running():
            sleep(2)  # let it finish writing its files
            return True
    return False


def start_steam(cfg: Path) -> None:
    subprocess.Popen(
        _steam_command(cfg),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )


class SteamError(Exception):
    pass


def with_steam_closed(
    work: Callable[[Path], object],
    restart: bool = True,
    progress: Callable[[str], None] = lambda _m: None,
):
    """Close Steam if it runs, call `work(config_dir)`, start Steam again."""
    cfg = user_config_dir()
    if cfg is None:
        raise SteamError("Steam was not found. Start Steam once and sign in, then try again.")
    was_running = steam_running()
    if was_running:
        if not restart:
            raise SteamError("Steam is running. Close Steam first.")
        if in_game_mode():
            raise SteamError("Do this from Desktop Mode; Steam cannot restart inside Game Mode.")
        progress("Closing Steam")
        if not stop_steam(cfg):
            raise SteamError("Steam did not close. Close it yourself and try again.")
    try:
        return work(cfg)
    finally:
        if was_running:
            progress("Starting Steam")
            start_steam(cfg)


def add_to_steam(
    icon: Optional[Path] = None,
    artwork: Optional[Callable[[Path, int], None]] = None,
    restart: bool = True,
    progress: Callable[[str], None] = lambda _m: None,
    target: Optional[Target] = None,
) -> int:
    """Close Steam if needed, add the shortcut (and artwork), start Steam again."""

    def work(cfg: Path) -> int:
        progress("Adding the shortcut")
        appid = write_shortcut(cfg, icon, target)
        if artwork:
            grid = cfg / "grid"
            grid.mkdir(exist_ok=True)
            try:
                artwork(grid, appid)
            except Exception:  # artwork is nice to have, the shortcut is what matters
                log.warning("could not add the Steam artwork", exc_info=True)
        return appid

    return with_steam_closed(work, restart, progress)


def read_shortcuts() -> Optional[VdfMap]:
    """The current shortcuts.vdf, or None without Steam."""
    cfg = user_config_dir()
    if cfg is None:
        return None
    try:
        return _shortcuts(cfg)
    except (OSError, ValueError):
        log.warning("could not read Steam's shortcuts", exc_info=True)
        return None
