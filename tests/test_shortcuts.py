"""Managing the Steam shortcuts of synced games."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from romm_sync import games, presets, shortcuts, steam
from romm_sync.config import Config, Mapping

SELF = "/apps/romm-sync.AppImage"
ACNH = "01006F8002326000"


def exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"#!/bin/sh\n")
    path.chmod(0o755)
    return path


class ShortcutsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"HOME": str(self.home), "ROMM_SYNC_HOME": str(self.home / "rs")})
        env.start()
        self.addCleanup(env.stop)
        self.steam_cfg = self.home / "steamcfg"
        self.steam_cfg.mkdir()
        self.mkw = exe(self.home / ".appimage/mkw-recomp-0.1.23-x86_64.appimage")
        self.egl = exe(self.home / "Applications/Eglantine-x86_64.AppImage")
        roms = self.home / "roms/switch"
        roms.mkdir(parents=True)
        (roms / f"Animal Crossing New Horizons [{ACNH}][v0].nsp").write_bytes(b"x")
        (roms / "Animal Crossing New Horizons [01006F8002326800][v2097152].nsp").write_bytes(b"x")
        save = self.home / f".local/share/eglantine/nand/user/save/0000000000000000/{'0' * 32}/{ACNH}"
        save.mkdir(parents=True)
        self.cfg = Config(rom_dirs=[str(self.home / "roms")])
        self.cfg.mappings = [
            Mapping(id="mkw", rom_id=1, slot="mkw-recomp", path="~/.local/share/mkw-recomp/profile",
                    emulator="mkw-recomp", rom_name="Mario Kart World"),
            Mapping(id="mkw-egl", rom_id=1, slot="eglantine", path="~/x", emulator="eglantine",
                    rom_name="Mario Kart World"),
            Mapping(id="acnh", rom_id=2, slot="eglantine", path=str(save), emulator="eglantine",
                    rom_name="Animal Crossing: New Horizons"),
        ]

    def tearDown(self):
        self.tmp.cleanup()

    def existing(self):
        """A shortcuts.vdf with a hand-made romm-sync shortcut, an unrelated game and a stale one."""
        root = steam.VdfMap()
        root["shortcuts"] = steam.VdfMap()
        hand = steam.VdfMap(
            appid=-123456, AppName="MKW", Exe=f'"{self.mkw}"', StartDir='"/x"',
            LaunchOptions=f"{SELF} run mkw -- %command%", LastPlayTime=1764000000,
        )
        other = steam.VdfMap(appid=-5, AppName="Some game", Exe='"/games/other"', LaunchOptions="")
        stale = steam.VdfMap(appid=-6, AppName="Old", Exe='"/x"', LaunchOptions=f"{SELF} run gone -- %command%")
        for i, e in enumerate((hand, other, stale)):
            root["shortcuts"][str(i)] = e
        (self.steam_cfg / "shortcuts.vdf").write_bytes(steam.dumps(root))
        return steam._shortcuts(self.steam_cfg)

    def dodo(self):
        """A Project Dodo release folder and a mapping of its default save folder."""
        folder = self.home / "Games/ACNHRecomp"
        for name in ("acnh", "acnh_compat", "ACNHRecomp Launcher", "Start ACNHRecomp.sh"):
            exe(folder / name)
        mapping = Mapping(id="dodo", rom_id=2, slot="project-dodo", emulator="project-dodo",
                          path="~/.local/share/ACNHRecomp/Game/user/device_save",
                          rom_name="Animal Crossing: New Horizons")
        self.cfg.mappings.append(mapping)
        return folder, mapping

    def test_project_dodo_starts_its_player_with_the_game_folder(self):
        folder, mapping = self.dodo()
        game = str(self.home / ".local/share/ACNHRecomp/Game")
        with mock.patch.object(games, "_has_avx2", return_value=True):
            launch = games.launch_for(self.cfg, mapping)
        self.assertEqual((launch.exe, launch.args), (str(folder / "acnh"), [game]))
        with mock.patch.object(games, "_has_avx2", return_value=False):
            self.assertEqual(games.port_program(mapping), folder / "acnh_compat")
        items = {p.mapping_id: p for p in shortcuts.plan(self.cfg, None, SELF)}
        self.assertEqual(items["dodo"].name, "Animal Crossing: New Horizons (Project Dodo)")
        self.assertTrue(items["dodo"].launch_options.endswith(f"run dodo -- %command% {game}"))

    def test_project_dodo_never_starts_the_launcher(self):
        # The launcher closes once the game is up: the save would be uploaded then.
        folder, mapping = self.dodo()
        elsewhere = self.home / "opt/dodo"
        exe(elsewhere / "acnh")
        mapping.game_exe = str(exe(elsewhere / "Start ACNHRecomp.sh"))
        self.assertEqual(games.port_program(mapping), elsewhere / "acnh")

    def test_project_dodo_is_found_through_its_desktop_entry(self):
        folder, mapping = self.dodo()
        elsewhere = self.home / "opt/dodo"
        exe(elsewhere / "acnh")
        entry = self.home / ".local/share/applications/io.github.acnhrecomp.desktop"
        entry.parent.mkdir(parents=True)
        entry.write_text(f'[Desktop Entry]\nExec="{elsewhere}/ACNHRecomp Launcher"\nPath={elsewhere}/\n')
        self.assertEqual(games.port_program(mapping), elsewhere / "acnh")

    def test_project_dodo_built_from_source(self):
        mapping = Mapping(id="src", rom_id=2, slot="project-dodo", emulator="project-dodo",
                          path="~/.local/share/ACNHRecomp/user/device_save")
        player = exe(self.home / ".local/share/ACNHRecomp/build/acnh")
        launch = games.launch_for(self.cfg, mapping)
        self.assertEqual((launch.exe, launch.args), (str(player), [str(self.home / ".local/share/ACNHRecomp")]))

    def test_finds_programs_and_the_base_game_file(self):
        self.assertEqual(games.port_program(self.cfg.mappings[0]), self.mkw)
        self.assertEqual(games.eglantine_program(self.cfg), self.egl)
        rom = games.find_rom(ACNH, self.cfg.rom_dirs)
        self.assertIn("[v0]", rom.name)

    def test_plan_adopts_adds_removes_and_explains(self):
        items = {p.mapping_id: p for p in shortcuts.plan(self.cfg, self.existing(), SELF)}
        mkw = items["mkw"]
        self.assertEqual(mkw.action, shortcuts.UPDATE)  # adopted: renamed
        self.assertEqual(mkw.appid, -123456 & 0xFFFFFFFF)  # keeps its Steam ID
        self.assertEqual(mkw.name, "Mario Kart World (mkw-recomp)")  # two mappings of one game
        acnh = items["acnh"]
        self.assertEqual(acnh.action, shortcuts.ADD)
        self.assertIn("-g", acnh.launch_options)
        self.assertIn("[v0].nsp", acnh.launch_options)
        self.assertTrue(acnh.launch_options.startswith(f"{SELF} run acnh -- %command% "))
        self.assertEqual(items["mkw-egl"].action, shortcuts.SKIP)  # save folder not named by title ID
        self.assertTrue(items["mkw-egl"].problem)
        self.assertEqual(items["gone"].action, shortcuts.REMOVE)

    def test_write_keeps_other_shortcuts_and_steam_fields(self):
        items = shortcuts.plan(self.cfg, self.existing(), SELF)
        shortcuts.write(self.steam_cfg, items)
        entries = list(steam._shortcuts(self.steam_cfg)["shortcuts"].items())
        self.assertEqual([k for k, _ in entries], ["0", "1", "2"])  # renumbered, stale one removed
        names = {e["AppName"]: e for _, e in entries}
        self.assertEqual(set(names), {"Mario Kart World (mkw-recomp)", "Some game", "Animal Crossing: New Horizons"})
        self.assertEqual(names["Mario Kart World (mkw-recomp)"]["LastPlayTime"], 1764000000)
        self.assertEqual(names["Some game"]["LaunchOptions"], "")
        # A second run changes nothing.
        again = shortcuts.plan(self.cfg, steam._shortcuts(self.steam_cfg), SELF)
        self.assertEqual({p.action for p in again if p.mapping_id != "mkw-egl"}, {shortcuts.KEEP})

    def test_artwork_set_by_hand_is_left_alone(self):
        grid = self.steam_cfg / "grid"
        art = self.home / "art.png"
        art.write_bytes(b"ours-1")
        shortcuts.install_artwork(grid, 42, {"p": art})
        self.assertEqual((grid / "42p.png").read_bytes(), b"ours-1")
        art.write_bytes(b"ours-2")
        shortcuts.install_artwork(grid, 42, {"p": art})
        self.assertEqual((grid / "42p.png").read_bytes(), b"ours-2")  # ours: refreshed
        (grid / "42p.png").write_bytes(b"chosen in Steam")
        shortcuts.install_artwork(grid, 42, {"p": art})
        self.assertEqual((grid / "42p.png").read_bytes(), b"chosen in Steam")

    def test_sync_only_games_get_no_shortcut_and_lose_theirs(self):
        self.cfg.mappings[1].steam_shortcut = False  # no game file: no complaint
        self.cfg.mappings[0].steam_shortcut = False  # had a shortcut: removed
        items = {p.mapping_id: p for p in shortcuts.plan(self.cfg, self.existing(), SELF)}
        self.assertNotIn("mkw-egl", items)
        self.assertEqual(items["mkw"].action, shortcuts.REMOVE)
        shortcuts.write(self.steam_cfg, list(items.values()))
        names = {e["AppName"] for e in steam._shortcuts(self.steam_cfg)["shortcuts"].values()}
        self.assertEqual(names, {"Some game", "Animal Crossing: New Horizons"})

    def test_eglantine_without_rom_folder_explains(self):
        self.cfg.rom_dirs = []
        launch = games.launch_for(self.cfg, self.cfg.mappings[2])
        self.assertIn("ROM folder", launch.problem)
        self.assertEqual(presets.EGLANTINE, self.cfg.mappings[2].emulator)


if __name__ == "__main__":
    unittest.main()
