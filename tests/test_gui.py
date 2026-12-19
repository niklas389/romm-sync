"""GUI tests (offscreen). Skipped when PySide6 is not installed."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QPushButton, QVBoxLayout, QHBoxLayout, QWidget
except ImportError:  # pragma: no cover
    QApplication = None


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class NavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from romm_sync.gui.wrapper import ensure_app

        cls.app, cls.m = ensure_app(False)

    def settle(self, seconds=0.05):
        end = time.time() + seconds
        while time.time() < end:
            self.app.processEvents()

    def test_arrows_move_focus_spatially_and_enter_clicks(self):
        w = QWidget()
        v = QVBoxLayout(w)
        top = QHBoxLayout()
        a, b = QPushButton("a"), QPushButton("b")
        top.addWidget(a)
        top.addWidget(b)
        v.addLayout(top)
        c = QPushButton("c")
        v.addWidget(c)
        clicked = []
        c.clicked.connect(lambda: clicked.append("c"))
        w.resize(400, 200)
        w.show()
        w.activateWindow()
        a.setFocus()
        self.settle()
        QTest.keyClick(a, Qt.Key.Key_Right)
        self.assertIs(self.app.focusWidget(), b)
        QTest.keyClick(b, Qt.Key.Key_Down)
        self.assertIs(self.app.focusWidget(), c)
        QTest.keyClick(c, Qt.Key.Key_Return)
        self.settle(0.3)
        self.assertEqual(clicked, ["c"])
        w.close()

    def test_steam_artwork_is_drawn_at_steams_sizes(self):
        from romm_sync.gui import artwork

        with tempfile.TemporaryDirectory() as d:
            images = artwork.render_all(Path(d))
            from PySide6.QtGui import QImage

            sizes = {k: QImage(str(v)).size().toTuple() for k, v in images.items()}
            self.assertEqual(sizes["p"], (600, 900))
            self.assertEqual(sizes[""], (920, 430))
            self.assertEqual(sizes["_hero"], (1920, 620))
            self.assertEqual(sizes["_icon"], (256, 256))

    def test_mouse_can_do_what_b_does(self):
        from PySide6.QtCore import QPoint
        from romm_sync.gui.widgets import HintBar, _ClickableHint

        backs = []

        class Page(QWidget):
            def keyPressEvent(self, e):  # noqa: N802
                if e.key() == Qt.Key.Key_Escape:
                    backs.append("back")

        w = Page()
        v = QVBoxLayout(w)
        target = QPushButton("focus here")
        v.addWidget(target)
        bar = HintBar(self.m)
        bar.set_hints([("A", "Select"), ("B", "Back")])
        v.addWidget(bar)
        w.resize(500, 200)
        w.show()
        w.activateWindow()
        target.setFocus()
        self.settle()
        hint_b = bar.findChildren(_ClickableHint)
        self.assertEqual(len(hint_b), 1)  # only B is clickable
        QTest.mouseClick(hint_b[0], Qt.MouseButton.LeftButton)
        self.assertEqual(backs, ["back"])
        self.assertIs(self.app.focusWidget(), target)  # the click did not move the focus
        QTest.mouseClick(target, Qt.MouseButton.BackButton, Qt.KeyboardModifier.NoModifier, QPoint(5, 5))
        self.assertEqual(backs, ["back", "back"])
        w.close()

    def test_scroll_areas_scroll_by_touch(self):
        from PySide6.QtWidgets import QScroller, QScrollArea
        from romm_sync.gui.widgets import touch_scroll

        area = QScrollArea()
        touch_scroll(area, big=True)
        self.assertTrue(QScroller.hasScroller(area.viewport()))

    def test_dragging_a_list_does_not_open_what_the_finger_started_on(self):
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QScrollArea
        from romm_sync.gui.widgets import ChoiceCard, touch_scroll

        area = QScrollArea()
        inner = QWidget()
        v = QVBoxLayout(inner)
        card = ChoiceCard()
        card.setMinimumHeight(120)
        button = QPushButton("b")
        v.addWidget(card)
        v.addWidget(button)
        area.setWidget(inner)
        area.setWidgetResizable(True)
        touch_scroll(area)
        opened = []
        card.activated.connect(lambda: opened.append("card"))
        button.clicked.connect(lambda: opened.append("button"))
        area.resize(300, 300)
        area.show()
        self.settle()

        def tap(w, move=0):
            start = QPoint(20, 20)
            QTest.mousePress(w, Qt.MouseButton.LeftButton, pos=start)
            QTest.mouseRelease(w, Qt.MouseButton.LeftButton, pos=start + QPoint(0, move))
            self.settle()

        tap(card, move=60)  # scrolled: nothing opens
        tap(button, move=60)
        self.assertEqual(opened, [])
        self.assertFalse(button.isDown())
        tap(card)  # a tap still opens
        tap(button, move=3)  # a slightly shaky tap too
        self.assertEqual(opened, ["card", "button"])
        area.close()

    def test_gamepad_buttons_map_to_keys(self):
        from romm_sync.gui import navigation as nav

        self.assertEqual(nav.BUTTON_KEYS[nav.BTN_SOUTH], Qt.Key.Key_Return)
        self.assertEqual(nav.BUTTON_KEYS[nav.BTN_EAST], Qt.Key.Key_Escape)


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class LaunchWindowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["ROMM_SYNC_HOME"] = str(Path(self.tmp.name) / "home")
        os.environ.setdefault("DISPLAY", ":0")  # has_display(); offscreen ignores it
        from tests.mock_server import MockRomm

        self.server = MockRomm().__enter__()

    def tearDown(self):
        self.server.__exit__(None, None, None)
        os.environ.pop("ROMM_SYNC_HOME", None)
        self.tmp.cleanup()

    def test_run_with_gui_syncs_runs_game_and_returns_its_exit_code(self):
        from romm_sync import config as cfgmod
        from romm_sync.api import RommClient
        from romm_sync.config import Config, Mapping
        from romm_sync.engine import SyncEngine
        from romm_sync.gui.wrapper import run_with_gui

        token, dev = self.server.add_token("ally")
        saves = Path(self.tmp.name) / "saves"
        saves.mkdir()
        (saves / "a.sav").write_bytes(b"one")
        cfg = Config(server_url=self.server.url, device_id=dev, device_name="ally")
        cfg.mappings.append(Mapping(id="g", rom_id=101, slot="eglantine", path=str(saves), emulator="eglantine"))
        cfg.save()
        cfgmod.save_token(token)
        engine = SyncEngine(cfg, RommClient(cfg.server_url, token))
        game = [sys.executable, "-c",
                "import sys,os,time;p=sys.argv[1];open(p,'wb').write(b'two');"
                "t=time.time()+5;os.utime(p,(t,t));sys.exit(3)", str(saves / "a.sav")]
        code = run_with_gui(cfg, engine, cfg.mappings, game)
        self.assertEqual(code, 3)
        stored = [s for s in self.server.state.saves.values() if s["slot"] == "eglantine"]
        self.assertEqual(len(stored), 2)  # before the game, and after it

    def window(self):
        from romm_sync.config import Config, Mapping
        from romm_sync.gui.wrapper import LaunchWindow, POST, ensure_app

        app, m = ensure_app(False)
        mapping = Mapping(id="g", rom_id=1, slot="s", path=self.tmp.name, emulator="mkw-recomp")
        win = LaunchWindow(Config(), None, [mapping], m)
        win._show()
        win.on_game(True)
        win.hide()  # as the 700 ms timer would
        win.on_game(False)
        win.on_phase(POST, [mapping])
        emitted = []
        win.finished.connect(emitted.append)
        return app, win, mapping, emitted

    def test_after_the_game_a_good_sync_ends_without_showing_the_window(self):
        from romm_sync.engine import SyncResult

        app, win, mapping, emitted = self.window()
        win.on_result(mapping, SyncResult("g", "uploaded", "Uploaded"))
        win.on_done(0)
        app.processEvents()
        self.assertFalse(win.isVisible())
        self.assertEqual(emitted, [0])  # at once: Steam leaves its game screen when we exit

    def test_a_slow_save_after_the_game_shows_the_window(self):
        app, win, mapping, emitted = self.window()
        win.slow_timer.setInterval(50)
        win.slow_timer.start()
        end = time.time() + 0.3
        while time.time() < end:
            app.processEvents()
        self.assertTrue(win.isVisible())  # "Saving your progress", while the upload runs
        win._ended()

    def test_a_game_that_ends_at_once_does_not_hide_a_question(self):
        from romm_sync.config import Config, Mapping
        from romm_sync.engine import SyncResult
        from romm_sync.gui.wrapper import LaunchWindow, POST, ensure_app

        app, m = ensure_app(False)
        mapping = Mapping(id="g", rom_id=1, slot="s", path=self.tmp.name, emulator="mkw-recomp")
        win = LaunchWindow(Config(), None, [mapping], m)
        win._show()
        win.hide_timer.setInterval(50)
        win.on_game(True)  # the window is to hide in a moment…
        win.on_game(False)  # …but the game is already over
        win.on_phase(POST, [mapping])
        win.on_result(mapping, SyncResult("g", "error", "Upload failed"))
        win.on_done(0)
        end = time.time() + 0.3
        while time.time() < end:
            app.processEvents()
        self.assertTrue(win.isVisible())
        win._ended()

    def test_closing_the_window_does_not_end_the_run(self):
        app, win, mapping, emitted = self.window()
        win._show()
        win.close()
        app.processEvents()
        self.assertTrue(win.isVisible())
        self.assertEqual(emitted, [])
        win._ended()
        win.close()
        self.assertFalse(win.isVisible())

    def test_after_the_game_a_failed_sync_shows_the_window(self):
        from romm_sync.engine import SyncResult

        app, win, mapping, emitted = self.window()
        win.on_result(mapping, SyncResult("g", "error", "Upload failed"))
        win.on_done(0)
        app.processEvents()
        self.assertTrue(win.isVisible())
        self.assertEqual(emitted, [])
        win.close()


if __name__ == "__main__":
    unittest.main()
