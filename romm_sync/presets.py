"""Known save locations, and Eglantine save-folder discovery.

Paths are defaults from each project's documentation; every mapping can
override its path. Where a path is unconfirmed it says so.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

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
    # For a port that comes as a folder with a launcher in it. The launcher closes
    # once the game is up, so the game itself (the player) has to be the program
    # that is started: the save is uploaded when that program ends.
    players: tuple[str, ...] = ()  # the game's own program in that folder, best first
    compat_player: str = ""  # the one of `players` for CPUs without AVX2
    exe_folders: tuple[str, ...] = ()  # how that folder is usually named (case is ignored)
    desktop_entry: str = ""  # the .desktop file its launcher makes, whose Path= is that folder
    game_folder_up: int = 0  # the game folder is this many levels above the save folder,
    # and is passed to the player as its argument

    def game_folder(self, save_folder: Path) -> Optional[Path]:
        if not self.game_folder_up:
            return None
        return save_folder.parents[self.game_folder_up - 1]

    def default_path(self) -> Optional[str]:
        for p in self.paths:
            if paths.expand(p).is_dir():
                return p
        resolved = [p for p in self.paths if "$" not in str(paths.expand(p))]
        return resolved[0] if resolved else None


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
            # <game folder>/user/device_save. The game folder is the launcher's
            # "Game" folder (launcher/files.cpp, default_game_dir), or the install
            # folder itself when the game was built from source.
            paths=(
                "$NX_DATA_ROOT/user/device_save",
                "$XDG_DATA_HOME/ACNHRecomp/Game/user/device_save",
                "~/.local/share/ACNHRecomp/Game/user/device_save",
                "~/.local/share/ACNHRecomp/user/device_save",
            ),
            note=(
                "user/device_save inside the game folder: the island in play. Save profiles,"
                " backups and the list of players (users.txt) stay on each device."
            ),
            label="Project Dodo",
            players=("acnh", "acnh_compat"),
            compat_player="acnh_compat",
            exe_folders=("acnhrecomp*", "project*dodo*"),
            desktop_entry="io.github.acnhrecomp.desktop",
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
