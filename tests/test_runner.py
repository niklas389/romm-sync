"""The launch wrapper's environment for the game."""

import os
import unittest
from unittest import mock

from romm_sync import runner


class GameEnvironmentTest(unittest.TestCase):
    def test_gives_the_game_the_activation_token_qt_removed(self):
        with mock.patch.dict(runner._launch_env, {"XDG_ACTIVATION_TOKEN": "steam-token"}, clear=True), \
                mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("XDG_ACTIVATION_TOKEN", None)  # what Qt does when its window starts
            self.assertEqual(runner.game_environment()["XDG_ACTIVATION_TOKEN"], "steam-token")

    def test_a_current_value_wins(self):
        with mock.patch.dict(runner._launch_env, {"DESKTOP_STARTUP_ID": "old"}, clear=True), \
                mock.patch.dict(os.environ, {"DESKTOP_STARTUP_ID": "new"}):
            self.assertEqual(runner.game_environment()["DESKTOP_STARTUP_ID"], "new")


if __name__ == "__main__":
    unittest.main()
