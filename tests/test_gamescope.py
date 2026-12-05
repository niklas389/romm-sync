"""Tagging the syncing window for gamescope (Game Mode)."""

import unittest

from romm_sync.gui import gamescope

COMMAND = [
    "/home/deck/.local/share/Steam/steamrt64/steam-launch-wrapper", "--oom-score-adjust", "900", "--",
    "/home/deck/.local/share/Steam/steamrt64/reaper", "SteamLaunch", "AppId=3296168207", "--",
    "/home/deck/_recomp/mkw/mkw-recomp-0.1.20-x86_64.appimage",
]


class AppIdTest(unittest.TestCase):
    def test_from_the_reaper_arguments(self):
        self.assertEqual(gamescope.app_id(COMMAND, env={}), 3296168207)

    def test_from_the_environment_otherwise(self):
        self.assertEqual(gamescope.app_id(["/games/x"], env={"SteamGameId": "3296168207"}), 3296168207)
        self.assertEqual(gamescope.app_id(["/games/x"], env={"SteamAppId": "0"}), 0)


if __name__ == "__main__":
    unittest.main()
