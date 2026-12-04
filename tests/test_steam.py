"""Adding romm-sync to Steam: binary VDF and the shortcuts file."""

import binascii
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from romm_sync import steam


def vdf_entry_bytes() -> bytes:
    """A shortcuts.vdf as Steam writes it, with one other game in it."""

    def s(k, v):
        return b"\x01" + k.encode() + b"\x00" + v.encode() + b"\x00"

    def i(k, v):
        return b"\x02" + k.encode() + b"\x00" + struct.pack("<i", v)

    entry = (
        b"\x000\x00"
        + i("appid", -1234567)
        + s("AppName", "Eglantine")
        + s("Exe", '"/home/deck/Applications/Eglantine.AppImage"')
        + s("StartDir", '"/home/deck/Applications/"')
        + s("icon", "")
        + i("IsHidden", 0)
        + i("LastPlayTime", 1764000000)
        + b"\x00tags\x00" + s("0", "Emulators") + b"\x08"
        + b"\x08"
    )
    return b"\x00shortcuts\x00" + entry + b"\x08" + b"\x08"


class SteamTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.cfg = self.home / ".local/share/Steam/userdata/12345/config"
        self.cfg.mkdir(parents=True)
        (self.cfg / "localconfig.vdf").write_text("")
        (self.home / ".steam").mkdir()
        (self.home / ".steam/steam").symlink_to(self.home / ".local/share/Steam")
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        self.target = steam.Target('"/home/deck/Applications/romm-sync.AppImage"', '"/home/deck/Applications"', "gui")

    def tearDown(self):
        self.tmp.cleanup()

    def test_vdf_round_trip_is_byte_exact(self):
        data = vdf_entry_bytes()
        self.assertEqual(steam.dumps(steam.loads(data)), data)

    def test_finds_the_steam_account(self):
        self.assertEqual(steam.user_config_dir(), self.cfg.resolve())

    def test_shortcut_id_matches_steam(self):
        exe, name = '"/a/b"', "romm-sync"
        expected = (binascii.crc32((exe + name).encode()) & 0xFFFFFFFF) | 0x80000000
        self.assertEqual(steam.shortcut_id(exe, name), expected)
        self.assertTrue(steam.shortcut_id(exe, name) & 0x80000000)

    def test_adds_next_to_existing_games_and_updates_in_place(self):
        (self.cfg / "shortcuts.vdf").write_bytes(vdf_entry_bytes())
        appid = steam.write_shortcut(self.cfg, Path("/icons/romm-sync.png"), self.target)
        self.assertTrue((self.cfg / "shortcuts.vdf.romm-sync-backup").exists())

        root = steam.loads((self.cfg / "shortcuts.vdf").read_bytes())
        games = root["shortcuts"]
        self.assertEqual(sorted(games), ["0", "1"])
        self.assertEqual(games["0"]["AppName"], "Eglantine")
        self.assertEqual(games["0"]["tags"]["0"], "Emulators")
        mine = games["1"]
        self.assertEqual(mine["AppName"], "romm-sync")
        self.assertEqual(mine["LaunchOptions"], "gui")
        self.assertEqual(mine["icon"], "/icons/romm-sync.png")
        self.assertEqual(mine["appid"] & 0xFFFFFFFF, appid)
        self.assertIsNotNone(steam.find_shortcut(self.cfg, self.target))

        # Adding again updates the same entry, and keeps what Steam added to it.
        mine["LastPlayTime"] = 1765000000
        (self.cfg / "shortcuts.vdf").write_bytes(steam.dumps(root))
        steam.write_shortcut(self.cfg, None, self.target)
        games = steam.loads((self.cfg / "shortcuts.vdf").read_bytes())["shortcuts"]
        self.assertEqual(sorted(games), ["0", "1"])
        self.assertEqual(games["1"]["LastPlayTime"], 1765000000)

    def test_creates_the_file_when_there_is_none(self):
        steam.write_shortcut(self.cfg, None, self.target)
        games = steam.loads((self.cfg / "shortcuts.vdf").read_bytes())["shortcuts"]
        self.assertEqual(list(games), ["0"])

    def test_add_to_steam_restarts_steam_and_installs_artwork(self):
        calls = []
        running = iter([True])
        with mock.patch.object(steam, "steam_running", side_effect=lambda: next(running, False)), \
                mock.patch.object(steam, "in_game_mode", return_value=False), \
                mock.patch.object(steam.time, "sleep"), \
                mock.patch.object(steam.subprocess, "Popen", side_effect=lambda cmd, **_: calls.append(cmd)):
            appid = steam.add_to_steam(
                artwork=lambda grid, aid: (grid / f"{aid}p.png").write_bytes(b"png"),
                target=self.target,
            )
        self.assertEqual(calls, [["steam", "-shutdown"], ["steam"]])
        self.assertTrue((self.cfg / "grid" / f"{appid}p.png").exists())

    def test_refuses_inside_game_mode(self):
        with mock.patch.object(steam, "steam_running", return_value=True), \
                mock.patch.object(steam, "in_game_mode", return_value=True):
            with self.assertRaises(steam.SteamError):
                steam.add_to_steam(target=self.target)
        self.assertFalse((self.cfg / "shortcuts.vdf").exists())


if __name__ == "__main__":
    unittest.main()
