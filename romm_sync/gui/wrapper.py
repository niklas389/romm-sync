"""The window shown around a game launch: "Syncing saves", conflicts, results.

The sync and the game run on a worker thread (`runner.run_wrapped`); this
window only shows what happens and asks when a choice is needed. It hides
while the game runs and comes back to upload afterwards.
"""

from __future__ import annotations

import logging
import os
import signal
import threading
from typing import Optional, Sequence

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)

from romm_sync import engine as eng
from romm_sync.config import Config, Mapping
from romm_sync.engine import Conflict, SyncEngine, SyncResult
from romm_sync.gui import theme
from romm_sync.gui import gamescope
from romm_sync.gui.kwin import FocusHelper
from romm_sync.gui.navigation import Gamepads, NavigationFilter
from romm_sync.gui.views import ConflictView, slot_label
from romm_sync.gui.widgets import (
    Backdrop,
    Cover,
    HintBar,
    Pill,
    Spinner,
    button,
    cached_cover,
    clear_layout,
    fade_in,
    label,
)
from romm_sync.runner import CANCEL, LAUNCH, POST, PRE, RETRY, install_signal_forwarding, run_wrapped

log = logging.getLogger("romm_sync")

def has_display() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"))


# -- thread bridge -------------------------------------------------------------


class Bridge(QObject):
    """Carries WrapperUI calls from the worker thread to the window."""

    phase = Signal(str, list)
    progress = Signal(object, str)
    result = Signal(object, object)
    ask_conflict = Signal(object)
    ask_launch = Signal(list)
    game = Signal(bool)
    done = Signal(int)


class ThreadUI:
    """The WrapperUI the runner talks to; blocks the worker while the user decides."""

    def __init__(self, bridge: Bridge):
        self.bridge = bridge
        self._answer: Optional[str] = None
        self._event = threading.Event()

    def answer(self, value: str) -> None:
        self._answer = value
        self._event.set()

    def _wait(self) -> str:
        self._event.wait()
        self._event.clear()
        return self._answer or ""

    def phase(self, phase, mappings):
        self.bridge.phase.emit(phase, list(mappings))

    def progress(self, mapping, message):
        self.bridge.progress.emit(mapping, message)

    def resolve(self, conflict: Conflict) -> str:
        self.bridge.ask_conflict.emit(conflict)
        return self._wait()

    def result(self, mapping, result):
        self.bridge.result.emit(mapping, result)

    def before_launch(self, results):
        if all(r.ok or r.status == "offline" for r in results):
            # Offline: play anyway, the save uploads next time.
            return LAUNCH
        self.bridge.ask_launch.emit(list(results))
        return self._wait()

    def game_running(self, running):
        self.bridge.game.emit(running)

    def done(self, results):
        pass


# -- window --------------------------------------------------------------------


class LaunchWindow(QWidget):
    finished = Signal(int)

    def __init__(self, cfg: Config, client, mappings: Sequence[Mapping], m: theme.Metrics):
        super().__init__()
        self.focus = FocusHelper()
        self.after_game = False
        self.ended = False  # the run is over: the window may close
        # Hides the window shortly after the game starts.
        self.hide_timer = QTimer(self)
        self.hide_timer.setSingleShot(True)
        self.hide_timer.setInterval(700)
        self.hide_timer.timeout.connect(self.hide)
        # Shows it again when saving after the game takes more than a moment.
        self.slow_timer = QTimer(self)
        self.slow_timer.setSingleShot(True)
        self.slow_timer.setInterval(1500)
        self.slow_timer.timeout.connect(self._show)
        self.finished.connect(self._ended)
        self.cfg = cfg
        self.client = client
        self.mappings = list(mappings)
        self.m = m
        self.ui: Optional[ThreadUI] = None
        self.rows: dict[str, tuple[Pill, object]] = {}
        self.results: list[SyncResult] = []
        self.phase_ = PRE
        self.setObjectName("Root")
        self.setWindowTitle("romm-sync")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        self.backdrop = Backdrop(self)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.pages = QStackedLayout()
        holder = QWidget()
        holder.setLayout(self.pages)
        outer.addWidget(holder, 1)
        self.hints = HintBar(m)
        self.hints.hide()
        outer.addWidget(self.hints)

        self.status_page = self._build_status_page()
        self.pages.addWidget(self.status_page)
        self.conflict_page: Optional[ConflictView] = None

        if len(self.mappings) == 1:
            first = self.mappings[0]
            # Cached images show at once; a missing background loads while syncing.
            self.backdrop.load(client, first.backdrop, first.cover)
            if first.cover:
                self.cover.set_image_data(cached_cover(first.cover))

    # -- layout --

    def resizeEvent(self, e):  # noqa: N802
        self.backdrop.setGeometry(self.rect())
        self.backdrop.lower()
        super().resizeEvent(e)

    def _build_status_page(self) -> QWidget:
        m = self.m
        page = QWidget()
        row = QHBoxLayout(page)
        row.setContentsMargins(m.px(56), m.px(40), m.px(56), m.px(40))
        row.setSpacing(m.px(44))
        row.addStretch(1)

        single = len(self.mappings) == 1
        first = self.mappings[0]
        self.cover = Cover(first.rom_name or first.title, m.px(190), m.px(253))
        if single:
            row.addWidget(self.cover, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            self.cover.hide()

        col = QVBoxLayout()
        col.setSpacing(m.px(10))
        col.addStretch(1)
        self.phase_label = label("Getting your save ready", "muted")
        col.addWidget(self.phase_label)
        if single:
            title = label(first.rom_name or first.title, "h1", wrap=True)
            title.setMaximumWidth(m.px(560))
            col.addWidget(title)
            badge = label(slot_label(first.slot), "badge")
            badge_row = QHBoxLayout()
            badge_row.addWidget(badge)
            badge_row.addStretch(1)
            col.addLayout(badge_row)
        else:
            col.addWidget(label(f"{len(self.mappings)} games", "h1"))
        col.addSpacing(m.px(18))

        status_row = QHBoxLayout()
        status_row.setSpacing(m.px(16))
        self.spinner = Spinner(m.px(44))
        status_row.addWidget(self.spinner)
        self.step = label("Connecting to RomM…", "h3", wrap=True)
        self.step.setMinimumWidth(m.px(320))
        status_row.addWidget(self.step, 1)
        col.addLayout(status_row)
        self.detail = label("", "muted", wrap=True)
        self.detail.setMaximumWidth(m.px(560))
        col.addWidget(self.detail)

        if not single:
            col.addSpacing(m.px(12))
            grid = QGridLayout()
            grid.setHorizontalSpacing(m.px(14))
            grid.setVerticalSpacing(m.px(10))
            for i, mp in enumerate(self.mappings):
                name = label(mp.rom_name or mp.title)
                grid.addWidget(name, i, 0)
                grid.addWidget(label(slot_label(mp.slot), "badge"), i, 1, Qt.AlignmentFlag.AlignLeft)
                pill = Pill("syncing", "Waiting")
                grid.addWidget(pill, i, 2, Qt.AlignmentFlag.AlignLeft)
                self.rows[mp.id] = (pill, name)
            grid.setColumnStretch(3, 1)
            col.addLayout(grid)

        self.actions = QHBoxLayout()
        self.actions.setSpacing(m.px(12))
        col.addSpacing(m.px(16))
        col.addLayout(self.actions)
        col.addStretch(1)
        row.addLayout(col)
        row.addStretch(1)
        return page

    # -- bridge slots --

    def connect_bridge(self, bridge: Bridge, ui: ThreadUI) -> None:
        self.ui = ui
        bridge.phase.connect(self.on_phase)
        bridge.progress.connect(self.on_progress)
        bridge.result.connect(self.on_result)
        bridge.ask_conflict.connect(self.on_conflict)
        bridge.ask_launch.connect(self.on_ask_launch)
        bridge.game.connect(self.on_game)
        bridge.done.connect(self.on_done)

    def on_phase(self, phase: str, _mappings) -> None:
        self.phase_ = phase
        self.results = []
        self.pages.setCurrentWidget(self.status_page)
        self.phase_label.setText(
            "Getting your save ready" if phase == PRE else "Saving your progress"
        )
        self.spinner.set_state("spin")
        self.step.setText("Connecting to RomM…")
        self.detail.setText("")
        self._clear_actions()
        self.hints.hide()

    def on_progress(self, mapping: Mapping, message: str) -> None:
        self.step.setText(message + "…" if not message.endswith("…") else message)
        if mapping.id in self.rows:
            self.rows[mapping.id][0].set_status("syncing", message)

    def on_result(self, mapping: Mapping, result: SyncResult) -> None:
        self.results.append(result)
        if mapping.id in self.rows:
            self.rows[mapping.id][0].set_status(result.status)
        if len(self.mappings) == 1:
            self.detail.setText(result.message)

    def on_conflict(self, c: Conflict) -> None:
        if self.conflict_page is not None:
            self.pages.removeWidget(self.conflict_page)
            self.conflict_page.deleteLater()
        self.conflict_page = ConflictView(c, self.m)
        self.conflict_page.chosen.connect(self._answer)
        self.pages.addWidget(self.conflict_page)
        self.pages.setCurrentWidget(self.conflict_page)
        fade_in(self.conflict_page)
        self.hints.set_hints([("A", "Choose"), ("B", "Decide later")])
        self.hints.show()
        self._escape = lambda: self._answer(eng.SKIP)
        self.conflict_page.focus_default()
        self._show()

    def on_ask_launch(self, results: list) -> None:
        failed = [r for r in results if not r.ok and r.status != "offline"]
        self.spinner.set_state("warn")
        self.step.setText("Your save could not be synced")
        self.detail.setText("\n".join(r.message for r in failed))
        self._clear_actions()
        play = button("Play anyway", "primary", lambda: self._answer(LAUNCH))
        retry = button("Try again", None, lambda: self._answer(RETRY))
        cancel = button("Cancel", "ghost", lambda: self._answer(CANCEL))
        for b in (play, retry, cancel):
            self.actions.addWidget(b)
        self.actions.addStretch(1)
        self.hints.set_hints([("A", "Select"), ("Y", "Try again"), ("B", "Cancel")])
        self.hints.show()
        self._escape = lambda: self._answer(CANCEL)
        self._f5 = lambda: self._answer(RETRY)
        play.setFocus()
        self._show()

    def on_game(self, running: bool) -> None:
        if running:
            self.focus.start()
            offline = any(r.status == "offline" for r in self.results)
            if offline:
                # Say so: a newer save may be waiting on RomM.
                self.spinner.set_state("warn")
                self.step.setText("RomM is not reachable")
                self.detail.setText("Starting with the save on this device. It syncs next time.")
            else:
                self.spinner.set_state("ok")
                self.step.setText("Ready — starting the game")
            self.hide_timer.setInterval(3000 if offline else 700)
            self.hints.hide()
            # Let the tick show briefly; the game window takes over anyway.
            self.hide_timer.start()
        else:
            # A quick save stays out of sight: the window comes back when the
            # player must decide, or when saving takes more than a moment (a
            # large save, a slow connection), so the wait is explained.
            # A game that ended at once must not have its window hidden now.
            self.hide_timer.stop()
            self.focus.stop()
            self.after_game = True
            self.slow_timer.start()

    def _ended(self, _code: int = 0) -> None:
        self.ended = True
        self.hide_timer.stop()
        self.slow_timer.stop()

    def closeEvent(self, e):  # noqa: N802
        # Closing the window must not end the run: the game would not start, or
        # its save would not be uploaded. It answers a question like B does.
        if self.ended:
            e.accept()
            return
        e.ignore()
        if getattr(self, "_escape", None):
            self._escape()

    def on_done(self, code: int) -> None:
        self.slow_timer.stop()
        bad = [r for r in self.results if not r.ok]
        if not bad:
            self.spinner.set_state("ok")
            self.step.setText("Saved to RomM" if self.phase_ == POST else "Done")
            if self.isVisible():
                QTimer.singleShot(1200, lambda: self.finished.emit(code))
            else:
                self.finished.emit(code)
            return
        self._show()
        self.spinner.set_state("warn" if all(r.status == "offline" for r in bad) else "bad")
        offline = all(r.status == "offline" for r in bad)
        self.step.setText(
            "RomM is not reachable" if offline else "Some saves were not synced"
        )
        titles = {mp.id: mp.rom_name or mp.title for mp in self.mappings}
        if offline:
            self.detail.setText("Your save is safe on this device and will be uploaded next time.")
        else:
            self.detail.setText(
                "\n".join(
                    (f"{titles.get(r.mapping_id, r.mapping_id)}: " if len(self.mappings) > 1 else "")
                    + r.message
                    for r in bad
                )
            )
        self._clear_actions()
        ok = button("OK", "primary", lambda: self.finished.emit(code))
        self.actions.addWidget(ok)
        self.actions.addStretch(1)
        self.hints.set_hints([("A", "Close")])
        self.hints.show()
        self._escape = lambda: self.finished.emit(code)
        ok.setFocus()
        QTimer.singleShot(15000, lambda: self.finished.emit(code))

    # -- helpers --

    def _answer(self, value: str) -> None:
        self._escape = None
        self._f5 = None
        self.hints.hide()
        self._clear_actions()
        self.pages.setCurrentWidget(self.status_page)
        self.spinner.set_state("spin")
        self.step.setText("Working…")
        if self.ui:
            self.ui.answer(value)

    def _clear_actions(self) -> None:
        clear_layout(self.actions)

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() == Qt.Key.Key_Escape and getattr(self, "_escape", None):
            self._escape()
            return
        if e.key() == Qt.Key.Key_F5 and getattr(self, "_f5", None):
            self._f5()
            return
        super().keyPressEvent(e)

    def _show(self) -> None:
        if self.isVisible():
            return
        if self.m.big:
            self.showFullScreen()
        else:
            self.resize(self.m.px(980), self.m.px(560))
            self.show()
        self.raise_()
        self.activateWindow()
        if self.after_game:
            # KWin keeps a window shown without user input behind Big Picture.
            self.focus.raise_own()


def ensure_app(big: bool) -> tuple[QApplication, theme.Metrics]:
    app = QApplication.instance() or QApplication([])
    app.setApplicationName("romm-sync")
    app.setDesktopFileName("romm-sync")
    m = theme.Metrics(big)
    app.setStyleSheet(theme.stylesheet(m))
    if not getattr(app, "_romm_nav", None):
        nav = NavigationFilter(app)
        app.installEventFilter(nav)
        app._romm_nav = (nav, Gamepads(app))  # keep references alive
    return app, m


def run_with_gui(
    cfg: Config, engine: SyncEngine, mappings: Sequence[Mapping], command: Sequence[str]
) -> Optional[int]:
    """Run the game with the syncing window. None when no window can be shown."""
    if not has_display():
        return None
    app, m = ensure_app(theme.is_big_mode())
    win = LaunchWindow(cfg, engine.client, mappings, m)
    bridge = Bridge()
    ui = ThreadUI(bridge)
    win.connect_bridge(bridge, ui)
    outcome = {"code": 1}

    def work():
        try:
            outcome["code"] = run_wrapped(engine, mappings, command, ui)
        except Exception as e:  # shown on screen, and logged
            log.exception("launch wrapper failed")
            bridge.result.emit(mappings[0], SyncResult(mappings[0].id, "error", str(e)))
        finally:
            bridge.done.emit(outcome["code"])

    win.finished.connect(lambda code: app.exit(code))
    app.setQuitOnLastWindowClosed(False)  # hiding or closing the window never ends the run
    # Signals (Steam stopping the game) are handled on the main thread; a timer
    # gives Python a moment to run its handlers while Qt's loop is busy.
    old = install_signal_forwarding()
    tick = QTimer()
    tick.timeout.connect(lambda: None)
    tick.start(200)
    gamescope.prepare(win, command)  # before the window is first shown
    win._show()
    t = threading.Thread(target=work, daemon=True)
    t.start()
    try:
        app.exec()
    finally:
        log.info("syncing window closed")
        win.focus.stop()
        tick.stop()
        for sig, handler in old.items():
            signal.signal(sig, handler)
    win.hide()
    t.join(timeout=1)
    return outcome["code"]
