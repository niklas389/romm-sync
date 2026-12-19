"""How each synced game is started on this device, for its Steam shortcut.

- PC ports (Savage Wind, mkw-recomp, Recompia) run their own program. It is
  the one set on the game, else found in the usual AppImage folders (the
  newest when several versions are there), else for Recompia next to its
  save folder.
- Project Dodo comes as a folder with a launcher that closes once the game is
  up. Its player (acnh) is started instead, with the game folder, so that the
  save is uploaded when the game ends and not when the launcher does.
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


def find_program(globs: Iterable[str], dirs: Iterable[str] = APP_DIRS) -> Optional[Path]:
    """The newest executable file matching one of `globs` in `dirs`."""
    found = []
    for d in dirs:
        folder = paths.expand(d)
        try:
            entries = list(folder.iterdir())
        except OSError:
            continue
        for f in entries:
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


def _desktop_entry_folder(name: str) -> Optional[Path]:
    """The folder a launcher's own .desktop file starts in (its Path= line)."""
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    try:
        text = (Path(data_home) / "applications" / name).read_text(errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("Path="):
            return Path(line[5:].strip())
    return None


def find_player(preset: presets.Preset, save_folder: Path, dirs: Iterable[str] = APP_DIRS) -> Optional[Path]:
    """A folder port's player: where its launcher said it is, else in a folder
    of the port's name in the usual places, else built inside the game folder."""
    folders: list[Path] = []
    if preset.desktop_entry:
        entry = _desktop_entry_folder(preset.desktop_entry)
        if entry is not None:
            folders.append(entry)
    for d in (*dirs, "~"):
        try:
            entries = sorted(paths.expand(d).iterdir())
        except OSError:
            continue
        folders += [f for f in entries if f.is_dir() and _matches(f.name, preset.exe_folders)]
    game = preset.game_folder(save_folder)
    if game is not None:
        folders.append(game / "build")  # built from source
    for folder in folders:
        found = player_in(preset, folder)
        if found is not None:
            return found
    return None


def port_program(mapping: Mapping) -> Optional[Path]:
    preset = presets.PRESETS.get(mapping.emulator)
    if mapping.game_exe and paths.expand(mapping.game_exe).is_file():
        chosen = paths.expand(mapping.game_exe)
        if preset is not None and preset.players and chosen.name not in preset.players:
            # The launcher or its start script was chosen: the player beside it is meant.
            return player_in(preset, chosen.parent) or chosen
        return chosen
    if preset is None:
        return None
    if preset.players:
        return find_player(preset, mapping.folder)
    if not preset.exe_globs:
        return None
    found = find_program(preset.exe_globs)
    if found is None:
        # Recompia keeps its saves in save/ inside its game folder.
        parent = mapping.folder.parent
        found = find_program(preset.exe_globs, [str(parent)])
    return found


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
    game = preset.game_folder(mapping.folder) if preset else None
    return Launch(str(exe), [str(game)] if game is not None else [])


def emulator_label(emulator: str) -> str:
    if emulator == presets.EGLANTINE:
        return "Eglantine"
    preset = presets.PRESETS.get(emulator)
    return (preset.label if preset and preset.label else emulator) or "PC"
