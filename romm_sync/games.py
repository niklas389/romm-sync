"""How each synced game is started on this device, for its Steam shortcut.

- PC ports (Savage Wind, mkw-recomp, Recompia, Project Dodo) run their own
  program. It is the one set on the game, else the one the port records
  (Project Dodo's menu entry), else found in the usual AppImage folders or a
  folder directly inside them (the newest when several versions are there),
  else for Recompia next to its save folder.
- Eglantine games run Eglantine with the game file: the file in the ROM
  folders whose name holds the game's title ID.
"""

from __future__ import annotations

import fnmatch
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from romm_sync import paths, presets
from romm_sync.config import Config, Mapping

APP_DIRS = ("~/Applications", "~/.appimage", "~/AppImages", "~/.local/bin", "~/Games", "~/bin")
EGLANTINE_GLOBS = ("eglantine*.appimage", "eglantine")
ROM_SUFFIXES = {".nsp", ".xci", ".nsz", ".xcz"}
_TITLE_IN_NAME = re.compile(r"(?<![0-9A-Fa-f])(0100[0-9A-Fa-f]{12})(?![0-9A-Fa-f])")


@dataclass
class Launch:
    exe: str = ""  # the program, as an absolute path
    args: list[str] = None  # added after the program
    problem: str = ""  # why the game cannot be started from Steam yet

    def __post_init__(self):
        self.args = self.args or []


def _matches(name: str, globs: Iterable[str]) -> bool:
    low = name.lower()
    return any(fnmatch.fnmatch(low, g) for g in globs)


def _entries(folder: Path) -> list[Path]:
    try:
        return list(folder.iterdir())
    except OSError:
        return []


def find_program(globs: Iterable[str], dirs: Iterable[str] = APP_DIRS) -> Optional[Path]:
    """The newest executable file matching one of `globs` in `dirs`, or in a
    folder directly inside them (a port unpacked into its own folder)."""
    globs = tuple(globs)
    found = []
    for d in dirs:
        top = _entries(paths.expand(d))
        for f in top + [g for sub in top if sub.is_dir() for g in _entries(sub)]:
            if f.is_file() and os.access(f, os.X_OK) and _matches(f.name, globs):
                found.append(f)
    return max(found, key=lambda f: f.stat().st_mtime, default=None)


def eglantine_program(cfg: Config) -> Optional[Path]:
    if cfg.eglantine_exe and paths.expand(cfg.eglantine_exe).is_file():
        return paths.expand(cfg.eglantine_exe)
    found = find_program(EGLANTINE_GLOBS)
    if found is None:
        on_path = shutil.which("eglantine")  # installed as a package
        found = Path(on_path) if on_path else None
    return found


def title_id(mapping: Mapping) -> str:
    """An Eglantine mapping's title ID: the name of its save folder."""
    name = mapping.folder.name
    return name.upper() if presets._TITLE_ID.match(name) else ""


def find_rom(title: str, rom_dirs: Iterable[str], max_depth: int = 4) -> Optional[Path]:
    """The game file for a title ID: the base game, not its update or DLC."""
    title = title.upper()
    best: Optional[Path] = None
    for d in rom_dirs:
        root = paths.expand(d)
        if not root.is_dir():
            continue
        base_depth = len(root.parts)
        for folder, subdirs, files in os.walk(root):
            if len(Path(folder).parts) - base_depth >= max_depth:
                subdirs[:] = []
            for f in files:
                if Path(f).suffix.lower() not in ROM_SUFFIXES:
                    continue
                ids = [m.upper() for m in _TITLE_IN_NAME.findall(f)]
                if title in ids:
                    candidate = Path(folder) / f
                    # Prefer .nsp/.xci over compressed copies, then the shorter name.
                    rank = (Path(f).suffix.lower() not in (".nsp", ".xci"), len(f))
                    if best is None or rank < (best.suffix.lower() not in (".nsp", ".xci"), len(best.name)):
                        best = candidate
    return best


def _has_avx2() -> bool:
    try:
        flags = Path("/proc/cpuinfo").read_text(errors="replace")
    except OSError:
        return True
    return re.search(r"\bavx2\b", flags) is not None


def player_in(preset: presets.Preset, folder: Path) -> Optional[Path]:
    """The game's own program in a port's folder, for this CPU."""
    names = list(preset.players)
    if preset.compat_player in names and not _has_avx2():
        names.remove(preset.compat_player)
        names.insert(0, preset.compat_player)
    for name in names:
        f = folder / name
        if f.is_file() and os.access(f, os.X_OK):
            return f
    return None


def _port_program(mapping: Mapping, preset: Optional[presets.Preset]) -> Optional[Path]:
    if mapping.game_exe and paths.expand(mapping.game_exe).is_file():
        return paths.expand(mapping.game_exe)
    if preset is None:
        return None
    if preset.find_exe:
        recorded = preset.find_exe()
        if recorded is not None:
            return recorded
    if not preset.exe_globs:
        return None
    found = find_program(preset.exe_globs)
    if found is None:
        # Recompia keeps its saves in save/ inside its game folder.
        parent = mapping.folder.parent
        found = find_program(preset.exe_globs, [str(parent)])
    return found


def port_program(mapping: Mapping) -> Optional[Path]:
    preset = presets.PRESETS.get(mapping.emulator)
    found = _port_program(mapping, preset)
    if preset is None or not preset.players or (found is not None and found.name in preset.players):
        return found
    # A launcher was found or chosen. It closes once the game is up, and the save
    # would be uploaded then: the player beside it is started instead.
    player = player_in(preset, found.parent) if found is not None else None
    if player is None:
        game = preset.game_folder(mapping.folder)
        player = player_in(preset, game / "build") if game is not None else None  # built from source
    return player or found


def launch_for(cfg: Config, mapping: Mapping) -> Launch:
    if mapping.emulator == presets.EGLANTINE:
        exe = eglantine_program(cfg)
        if exe is None:
            return Launch(problem="Eglantine was not found: choose it in Settings → Steam library.")
        tid = title_id(mapping)
        if not tid:
            return Launch(str(exe), problem="The save folder is not named after a title ID.")
        rom = find_rom(tid, cfg.rom_dirs) if cfg.rom_dirs else None
        if rom is None:
            where = "your ROM folders" if cfg.rom_dirs else "a ROM folder (add one in Settings → Steam library)"
            return Launch(str(exe), problem=f"No game file with title ID {tid} in {where}.")
        return Launch(str(exe), ["-g", str(rom)])
    exe = port_program(mapping)
    if exe is None:
        if mapping.emulator in presets.PRESETS:
            return Launch(problem="The game's program was not found: use Choose program… on the game's page.")
        return Launch(problem="Use Choose program… on the game's page.")
    preset = presets.PRESETS.get(mapping.emulator)
    if preset is not None and exe.name in preset.players:
        return Launch(str(exe), [str(preset.game_folder(mapping.folder))])
    return Launch(str(exe))


def emulator_label(emulator: str) -> str:
    if emulator == presets.EGLANTINE:
        return "Eglantine"
    preset = presets.PRESETS.get(emulator)
    return (preset.label if preset and preset.label else emulator) or "PC"
