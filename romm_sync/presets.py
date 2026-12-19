"""Known save locations, and Eglantine save-folder discovery.

Paths are defaults from each project's documentation; every mapping can
override its path. Where a path is unconfirmed it says so.
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from romm_sync import paths


@dataclass(frozen=True)
class Preset:
    key: str
    name: str
    emulator: str
    slot: str
    search_term: str  # to find the game in RomM
    paths: tuple[str, ...]  # candidates, first existing wins
    note: str = ""
    exclude: tuple[str, ...] = ()
    label: str = ""  # short name of the port, e.g. in Steam shortcut names
    exe_globs: tuple[str, ...] = ()  # how its program is usually named (case is ignored)
    find_paths: Optional[Callable[[], list[str]]] = None  # save folders found on this device, best first
    find_exe: Optional[Callable[[], Optional[Path]]] = None  # its program, where the port records it
    # For a port whose program is a launcher that closes once the game is up. The
    # save is uploaded when the started program ends, so the game itself (the
    # player) is started instead, with the game folder as its argument.
    players: tuple[str, ...] = ()  # the player's names beside the launcher, best first
    compat_player: str = ""  # the one of `players` for CPUs without AVX2
    game_folder_up: int = 0  # the game folder is this many levels above the save folder

    def game_folder(self, save_folder: Path) -> Optional[Path]:
        if not self.game_folder_up:
            return None
        return save_folder.parents[self.game_folder_up - 1]

    def default_path(self) -> Optional[str]:
        found = self.find_paths() if self.find_paths else []
        for p in found:
            if paths.expand(p).is_dir():
                return p
        if found:
            return found[0]
        for p in self.paths:
            if paths.expand(p).is_dir():
                return p
        resolved = [p for p in self.paths if "$" not in str(paths.expand(p))]
        return resolved[0] if resolved else None


# -- Project Dodo (Animal Crossing: New Horizons) --------------------------------------
#
# From its README and launcher sources (github.com/Nycolazs/ProjectDodo): the island
# is in <game folder>/user/device_save. The game folder is chosen in its launcher,
# which records it as launcher.build in launcher.ini in ~/.local/share/ACNHRecomp;
# the default is ~/.local/share/ACNHRecomp/Game. The Linux package is a folder with
# "Start ACNHRecomp.sh"; "Add to desktop" writes io.github.acnhrecomp.desktop.
# The launcher starts the player (acnh, or acnh_compat for a CPU without AVX2) beside
# it in the background and closes (launcher/pipeline.cpp, launch_game). The player
# takes the game folder as its argument (runtime/src/platform_linux.cpp, main).


def _data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")


def _tilde(path: Path) -> str:
    home = str(Path.home())
    s = str(path)
    return "~" + s[len(home):] if s.startswith(home + os.sep) else s


def _ini_value(file: Path, section: str, key: str) -> str:
    """`key` of `[section]` (or a `section.key = …` line) in a small ini file."""
    try:
        lines = file.read_text(errors="replace").splitlines()
    except OSError:
        return ""
    current = ""
    for line in lines:
        line = line.strip()
        if not line or line[0] in "#;":
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].strip()
            continue
        k, sep, v = line.partition("=")
        if sep and (k.strip() == f"{section}.{key}" or (current == section and k.strip() == key)):
            return v.strip()
    return ""


def project_dodo_saves() -> list[str]:
    home = _data_home() / "ACNHRecomp"
    roots: list[Path] = []
    build = _ini_value(home / "launcher.ini", "launcher", "build")
    if build:
        b = Path(build).expanduser()
        # The layouts its launcher accepts: a prepared game folder, the repository, a portable folder.
        roots += [b, b / "private" / "acnh", b / "data", b.parent]
    roots.append(home / "Game")
    with_user = [r for r in roots if (r / "user").is_dir()]
    ordered = with_user or roots[:1] or [home / "Game"]
    out: list[str] = []
    for r in ordered:
        p = _tilde(r / "user" / "device_save")
        if p not in out:
            out.append(p)
    return out


def project_dodo_program() -> Optional[Path]:
    entry = _data_home() / "applications" / "io.github.acnhrecomp.desktop"
    try:
        lines = entry.read_text(errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        if line.startswith("Exec="):
            try:
                words = shlex.split(line[5:])
            except ValueError:
                return None
            exe = Path(words[0]) if words else None
            if exe and exe.is_file() and os.access(exe, os.X_OK):
                # The package's start script, when it is beside the launcher.
                script = exe.parent / "Start ACNHRecomp.sh"
                return script if script.is_file() and os.access(script, os.X_OK) else exe
            return None
    return None


PRESETS: dict[str, Preset] = {
    p.key: p
    for p in [
        Preset(
            key="savage-wind",
            name="Breath of the Wild (Savage Wind)",
            emulator="savage-wind",
            slot="savage-wind",
            search_term="Breath of the Wild",
            paths=(
                "$SAVAGEWIND_DATA_ROOT/save",
                "~/.local/share/savagewind/save",
            ),
            note="The whole save/ folder, including save_0.",
            label="Savage Wind",
            exe_globs=("savage*wind*.appimage", "savagewind*"),
        ),
        Preset(
            key="mkw-recomp",
            name="Mario Kart World (mkw-recomp)",
            emulator="mkw-recomp",
            slot="mkw-recomp",
            search_term="Mario Kart World",
            paths=("~/.local/share/mkw-recomp/profile",),
            note="profile/ holds one save per in-game profile.",
            label="mkw-recomp",
            exe_globs=("mkw-recomp*.appimage", "mkw*recomp*"),
        ),
        Preset(
            key="recompia",
            name="Pokopia (Recompia)",
            emulator="recompia",
            slot="recompia",
            search_term="Pokopia",
            paths=(),
            note=(
                "Pick the save/ folder inside your Recompia game folder (Settings > Saves >"
                " Save folder). It includes save/account, so both devices share one account."
            ),
            exclude=(".tmp-*",),  # Recompia's half-written files
            label="Recompia",
            exe_globs=("recompia*.appimage", "recompia*"),
        ),
        Preset(
            key="project-dodo",
            name="Animal Crossing: New Horizons (Project Dodo)",
            emulator="project-dodo",
            slot="project-dodo",
            search_term="Animal Crossing New Horizons",
            paths=("~/.local/share/ACNHRecomp/Game/user/device_save",),
            note=(
                "The island: user/device_save inside the game folder chosen in Project Dodo's"
                " launcher. The game writes its first save at the end of the first day."
            ),
            label="Project Dodo",
            exe_globs=("start acnhrecomp.sh",),
            find_paths=project_dodo_saves,
            find_exe=project_dodo_program,
            players=("acnh", "acnh_compat"),
            compat_player="acnh_compat",
            game_folder_up=2,
        ),
    ]
}

# -- Eglantine ------------------------------------------------------------------

EGLANTINE = "eglantine"
_TITLE_ID = re.compile(r"^[0-9A-Fa-f]{16}$")
_USER_ID = re.compile(r"^[0-9A-Fa-f]{32}$")
SAVE_SUBPATH = Path("nand/user/save/0000000000000000")


def eglantine_roots() -> list[Path]:
    """Data folders Eglantine (or Eden, by issue #813) may write saves to."""
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    candidates = [
        Path(data_home) / "eglantine",
        Path.home() / ".local/share/eglantine",
        Path(data_home) / "eden",  # Eglantine rc builds wrote here by mistake
        Path.home() / ".local/share/eden",
    ]
    candidates += sorted(Path.home().glob(".var/app/*/data/eglantine"))
    out: list[Path] = []
    for c in candidates:
        if c not in out and (c / SAVE_SUBPATH).is_dir():
            out.append(c)
    return out


@dataclass(frozen=True)
class FoundSave:
    title_id: str
    user_id: str
    path: Path
    root: Path

    @property
    def legacy_profile(self) -> bool:
        """Saved under the all-zero profile, as old Yuzu versions did."""
        return self.user_id.strip("0") == ""

    @property
    def tilde_path(self) -> str:
        home = str(Path.home())
        s = str(self.path)
        return "~" + s[len(home):] if s.startswith(home + os.sep) else s


def find_eglantine_saves() -> list[FoundSave]:
    """Game save folders in every Eglantine profile.

    The all-zero profile is included: old Yuzu versions saved games there, and
    such saves come along when an install is migrated (Yuzu -> Eden ->
    Eglantine). System saves live in nand/system/save, not here. When a game
    has a save in a real profile too, that one is used and the old copy is left
    out, so one game never gets two mappings.
    """
    found = []
    for root in eglantine_roots():
        base = root / SAVE_SUBPATH
        for user in sorted(base.iterdir()):
            if not (user.is_dir() and _USER_ID.match(user.name)):
                continue
            for title in sorted(user.iterdir()):
                if title.is_dir() and _TITLE_ID.match(title.name) and any(title.iterdir()):
                    found.append(FoundSave(title.name.upper(), user.name, title, root))
    in_real_profile = {(f.root, f.title_id) for f in found if not f.legacy_profile}
    return [f for f in found if not (f.legacy_profile and (f.root, f.title_id) in in_real_profile)]


SWITCH_SLUGS = {"switch", "switch-2", "switch2", "nintendo-switch", "nintendo-switch-2"}


def rom_matches_title_id(rom: dict, title_id: str) -> bool:
    hay = " ".join(
        str(rom.get(k) or "") for k in ("fs_name", "fs_name_no_ext", "name", "fs_path")
    ).upper()
    # Update/DLC title IDs differ in the last digits; saves belong to the base game.
    return title_id.upper() in hay or title_id.upper()[:13] in hay
