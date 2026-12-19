"""The launch wrapper: the game's environment, waiting for the network, stop signals."""

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from romm_sync import config as cfgmod
from romm_sync import runner
from romm_sync.config import Config, Mapping
from romm_sync.engine import SyncResult
from tests.mock_server import MockRomm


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


class QuietUI:
    def __init__(self):
        self.said = []

    def phase(self, phase, mappings): pass
    def progress(self, mapping, message): self.said.append(message)
    def resolve(self, conflict): return "skip"
    def result(self, mapping, result): pass
    def before_launch(self, results): return runner.LAUNCH
    def game_running(self, running): pass
    def done(self, results): pass


class ScriptedEngine:
    """Answers each sync with the next status of the mapping's script."""

    def __init__(self, **scripts):
        self.scripts = {k: list(v) for k, v in scripts.items()}
        self.calls = []

    def sync(self, m, resolver=None, progress=None, play_session=None):
        self.calls.append(m.id)
        status = self.scripts[m.id].pop(0)
        return SyncResult(m.id, status, status)


def mapping(mid):
    return Mapping(id=mid, rom_id=1, slot="s", path="/nowhere", emulator="e")


class WaitForNetworkTest(unittest.TestCase):
    def setUp(self):
        self.slept = []
        patch = mock.patch.object(runner, "_sleep", self.slept.append)
        patch.start()
        self.addCleanup(patch.stop)

    def test_waits_for_the_network_before_the_game(self):
        engine = ScriptedEngine(a=["offline", "offline", "in_sync"])
        ui = QuietUI()
        results = runner.sync_all(engine, [mapping("a")], ui, runner.PRE)
        self.assertEqual([r.status for r in results], ["in_sync"])
        self.assertEqual(self.slept, [2, 3])
        self.assertIn("No connection yet, trying again", ui.said)

    def test_gives_up_and_reports_offline(self):
        engine = ScriptedEngine(a=["offline"] * 4, b=["offline"])
        results = runner.sync_all(engine, [mapping("a"), mapping("b")], QuietUI(), runner.POST)
        self.assertEqual([r.status for r in results], ["offline", "offline"])
        self.assertEqual(self.slept, [2, 4, 6])  # one wait for the network, not one per game
        self.assertEqual(engine.calls, ["a", "a", "a", "a", "b"])

    def test_a_server_that_does_not_answer_is_not_waited_for(self):
        engine = ScriptedEngine(a=["offline"])
        clock = iter([0.0, 30.0])  # the attempt took 30 s: a timeout, not a missing network
        with mock.patch.object(runner.time, "monotonic", lambda: next(clock)):
            results = runner.sync_all(engine, [mapping("a")], QuietUI(), runner.PRE)
        self.assertEqual([r.status for r in results], ["offline"])
        self.assertEqual(self.slept, [])


GAME = """
import signal, sys, time, os
save = sys.argv[1]
def stop(*_):
    open(save, "wb").write(b"progress")   # the game saves as it quits
    t = time.time() + 5
    os.utime(save, (t, t))
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
open(save + ".started", "w").close()
time.sleep(60)
"""


class StopFromSteamTest(unittest.TestCase):
    """Steam stops a game by signalling the wrapper: the game must end, and its
    save must still be uploaded."""

    def test_sigterm_ends_the_game_and_the_save_is_uploaded(self):
        self.stop_and_check(["--no-gui"], {})

    def test_the_same_with_the_syncing_window(self):
        try:
            import PySide6  # noqa: F401
        except ImportError:
            self.skipTest("PySide6 not installed")
        self.stop_and_check([], {"QT_QPA_PLATFORM": "offscreen", "DISPLAY": ":0"})

    def stop_and_check(self, options, extra_env):
        with tempfile.TemporaryDirectory() as tmp, MockRomm() as server:
            home = Path(tmp) / "home"
            saves = Path(tmp) / "saves"
            saves.mkdir()
            save = saves / "a.sav"
            save.write_bytes(b"start")
            token, dev = server.add_token("ally")
            env = dict(os.environ, ROMM_SYNC_HOME=str(home), **extra_env)
            for name in ("WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP", "GAMESCOPE_WAYLAND_DISPLAY"):
                env.pop(name, None)
            with mock.patch.dict(os.environ, {"ROMM_SYNC_HOME": str(home)}):
                cfg = Config(server_url=server.url, device_id=dev, device_name="ally")
                cfg.mappings.append(Mapping(id="g", rom_id=101, slot="s", path=str(saves), emulator="e"))
                cfg.save()
                cfgmod.save_token(token)
            root = Path(__file__).resolve().parent.parent
            proc = subprocess.Popen(
                [sys.executable, "-m", "romm_sync", "run", "g", *options, "--",
                 sys.executable, "-c", GAME, str(save)],
                cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                started = Path(str(save) + ".started")
                end = time.time() + 20
                while not started.exists() and time.time() < end:
                    time.sleep(0.05)
                self.assertTrue(started.exists(), "the game did not start")
                self.assertEqual(len(server.state.saves), 1)  # uploaded before the game
                started.unlink()
                proc.send_signal(signal.SIGTERM)
                self.assertEqual(proc.wait(timeout=20), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
            stored = sorted(server.state.saves.values(), key=lambda s: s["id"])
            self.assertEqual(len(stored), 2)  # and again after it, with the progress


if __name__ == "__main__":
    unittest.main()
