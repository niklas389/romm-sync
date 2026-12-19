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


class ProjectDodoPresetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        for var in ("XDG_DATA_HOME", "NX_DATA_ROOT"):
            os.environ.pop(var, None)
        self.preset = presets.PRESETS["project-dodo"]

    def test_defaults_to_the_launchers_game_folder(self):
        self.assertEqual(self.preset.default_path(), "~/.local/share/ACNHRecomp/Game/user/device_save")

    def test_finds_a_game_built_from_source(self):
        (self.home / ".local/share/ACNHRecomp/user/device_save").mkdir(parents=True)
        self.assertEqual(self.preset.default_path(), "~/.local/share/ACNHRecomp/user/device_save")

    def test_follows_xdg_data_home(self):
        data = self.home / "data"
        (data / "ACNHRecomp/Game/user/device_save").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(data)}):
            self.assertEqual(self.preset.default_path(), "$XDG_DATA_HOME/ACNHRecomp/Game/user/device_save")

    def test_the_game_folder_is_two_above_the_save(self):
        save = self.home / "Game/user/device_save"
        self.assertEqual(self.preset.game_folder(save), self.home / "Game")
        self.assertIsNone(presets.PRESETS["mkw-recomp"].game_folder(save))


if __name__ == "__main__":
    unittest.main()
