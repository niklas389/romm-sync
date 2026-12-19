"""Finding Eglantine saves and matching them to RomM games."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from romm_sync import presets

ZERO = "0" * 32
PROFILE = "0123456789ABCDEF0123456789ABCDEF"
ACNH = "01006F8002326000"
BOTW = "01007EF00011E000"
MKW = "01000B900D8B0000"


class EglantineDetectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("XDG_DATA_HOME", None)
        self.base = self.home / ".local/share/eglantine" / presets.SAVE_SUBPATH

    def tearDown(self):
        self.tmp.cleanup()

    def save(self, user, title, files=True):
        d = self.base / user / title
        d.mkdir(parents=True)
        if files:
            (d / "main").write_bytes(b"x")
        return d

    def test_finds_saves_in_the_all_zero_profile(self):
        # A save migrated from old Yuzu, where games saved to the all-zero profile.
        self.save(ZERO, ACNH)
        self.save(PROFILE, BOTW)
        found = {f.title_id: f for f in presets.find_eglantine_saves()}
        self.assertEqual(set(found), {ACNH, BOTW})
        self.assertTrue(found[ACNH].legacy_profile)
        self.assertFalse(found[BOTW].legacy_profile)

    def test_prefers_the_real_profile_when_both_have_the_game(self):
        self.save(ZERO, ACNH)
        current = self.save(PROFILE, ACNH)
        found = presets.find_eglantine_saves()
        self.assertEqual([f.path for f in found], [current])

    def test_skips_empty_folders_and_other_names(self):
        self.save(PROFILE, MKW, files=False)
        self.save(PROFILE, "not-a-title-id")
        self.assertEqual(presets.find_eglantine_saves(), [])

    def test_rom_matches_base_game_title_id(self):
        rom = {"fs_name": "Animal Crossing New Horizons [01006F8002326000][v0].nsp"}
        self.assertTrue(presets.rom_matches_title_id(rom, ACNH))
        self.assertFalse(presets.rom_matches_title_id(rom, BOTW))


class ProjectDodoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("XDG_DATA_HOME", None)
        self.data = self.home / ".local/share/ACNHRecomp"
        self.preset = presets.PRESETS["project-dodo"]

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_game_folder(self):
        self.assertEqual(self.preset.default_path(), "~/.local/share/ACNHRecomp/Game/user/device_save")

    def test_game_folder_chosen_in_its_launcher(self):
        game = self.home / "Games/ACNH"
        (game / "user/device_save").mkdir(parents=True)
        self.data.mkdir(parents=True)
        (self.data / "launcher.ini").write_text(f"# Project Dodo settings\n[launcher]\nbuild = {game}\nautostart = 1\n")
        self.assertEqual(self.preset.default_path(), "~/Games/ACNH/user/device_save")

    def test_before_the_first_save_the_folder_is_still_named(self):
        game = self.home / "Games/ACNH"
        (game / "user").mkdir(parents=True)  # device_save comes at the end of the first day
        self.data.mkdir(parents=True)
        (self.data / "launcher.ini").write_text(f"launcher.build = {game}\n")
        self.assertEqual(self.preset.default_path(), "~/Games/ACNH/user/device_save")

    def test_program_from_its_menu_entry(self):
        from romm_sync import games
        from romm_sync.config import Mapping

        pkg = self.home / "apps/ACNHRecomp"
        pkg.mkdir(parents=True)
        for name in ("ACNHRecomp Launcher", "Start ACNHRecomp.sh"):
            (pkg / name).write_bytes(b"#!/bin/sh\n")
            (pkg / name).chmod(0o755)
        apps = self.home / ".local/share/applications"
        apps.mkdir(parents=True)
        (apps / "io.github.acnhrecomp.desktop").write_text(
            f'[Desktop Entry]\nName=Project Dodo\nExec="{pkg}/ACNHRecomp Launcher"\n'
        )
        mapping = Mapping(id="acnh", rom_id=1, slot="project-dodo", emulator="project-dodo",
                          path="~/.local/share/ACNHRecomp/Game/user/device_save")
        # Without the player beside it, the package's start script is all there is.
        self.assertEqual(games.port_program(mapping), pkg / "Start ACNHRecomp.sh")
        self.assertEqual(games.launch_for(None, mapping).args, [])

        # The launcher closes once the game is up, so the player is started, with the game folder.
        for name in ("acnh", "acnh_compat"):
            (pkg / name).write_bytes(b"\x7fELF")
            (pkg / name).chmod(0o755)
        game = str(self.home / ".local/share/ACNHRecomp/Game")
        with mock.patch.object(games, "_has_avx2", return_value=True):
            launch = games.launch_for(None, mapping)
        self.assertEqual((launch.exe, launch.args), (str(pkg / "acnh"), [game]))
        with mock.patch.object(games, "_has_avx2", return_value=False):
            self.assertEqual(games.port_program(mapping), pkg / "acnh_compat")

        # Choosing the launcher by hand leads to the player too.
        mapping.game_exe = str(pkg / "ACNHRecomp Launcher")
        with mock.patch.object(games, "_has_avx2", return_value=True):
            self.assertEqual(games.port_program(mapping), pkg / "acnh")

    def test_player_of_a_game_built_from_source(self):
        from romm_sync import games
        from romm_sync.config import Mapping

        player = self.home / ".local/share/ACNHRecomp/build/acnh"
        player.parent.mkdir(parents=True)
        player.write_bytes(b"\x7fELF")
        player.chmod(0o755)
        mapping = Mapping(id="acnh", rom_id=1, slot="project-dodo", emulator="project-dodo",
                          path="~/.local/share/ACNHRecomp/user/device_save")
        launch = games.launch_for(None, mapping)
        self.assertEqual((launch.exe, launch.args), (str(player), [str(self.home / ".local/share/ACNHRecomp")]))

    def test_program_in_its_own_folder_in_an_app_folder(self):
        from romm_sync import games

        script = self.home / "Games/ACNHRecomp/Start ACNHRecomp.sh"
        script.parent.mkdir(parents=True)
        script.write_bytes(b"#!/bin/sh\n")
        script.chmod(0o755)
        self.assertEqual(games.find_program(self.preset.exe_globs), script)


if __name__ == "__main__":
    unittest.main()
