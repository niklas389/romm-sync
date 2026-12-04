"""The window shown around a game launch: "Syncing saves", conflicts, results.

The sync and the game run on a worker thread (`runner.run_wrapped`); this
window only shows what happens and asks when a choice is needed. It hides
while the game runs and comes back to upload afterwards.
"""

from __future__ import annotations

import os
import threading
from datetime import datetime, timezone
from typing import Optional, Sequence

from PySide6.QtCore import QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter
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
from romm_sync.gui.navigation import Gamepads, NavigationFilter
from romm_sync.gui.widgets import (
    ChoiceCard,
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
from romm_sync.runner import CANCEL, LAUNCH, POST, PRE, RETRY, run_wrapped

SLOT_NAMES = {
    "eglantine": "Eglantine",
    "savage-wind": "Savage Wind",
    "mkw-recomp": "mkw-recomp",
    "recompia": "Recompia",
}


def slot_label(slot: str) -> str:
    return SLOT_NAMES.get(slot, slot.replace("-", " ").title())


def friendly_time(dt: Optional[datetime]) -> str:
    if dt is None:
        return "unknown time"
    local = dt.astimezone()
    today = datetime.now(timezone.utc).astimezone().date()
    days = (today - local.date()).days
    clock = local.strftime("%H:%M")
    if days == 0:
        return f"today, {clock}"
    if days == 1:
        return f"yesterday, {clock}"
    if 1 < days < 7:
        return f"{local:%A}, {clock}"
    return f"{local:%d %b %Y}, {clock}"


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


class Backdrop(QWidget):
    """The game's cover, blurred and darkened, behind everything."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.image: Optional[QImage] = None

    def set_cover(self, data: Optional[bytes]) -> None:
        if not data:
            return
        img = QImage.fromData(data)
        if img.isNull():
            return
        # A cheap, smooth blur: shrink a lot, then let the painter scale up.
        self.image = img.scaled(28, 28, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                Qt.TransformationMode.SmoothTransformation)
        self.update()

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        r = QRectF(self.rect())
        p.fillRect(r, QColor(theme.BG))
        if self.image:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.setOpacity(0.55)
            side = max(r.width(), r.height()) * 1.2
            p.drawImage(QRectF((r.width() - side) / 2, (r.height() - side) / 2, side, side), self.image)
            p.setOpacity(1.0)
        g = QLinearGradient(0, 0, 0, r.height())
        g.setColorAt(0, QColor(14, 16, 20, 150))
        g.setColorAt(1, QColor(14, 16, 20, 245))
        p.fillRect(r, g)


class LaunchWindow(QWidget):
    finished = Signal(int)

    def __init__(self, cfg: Config, client, mappings: Sequence[Mapping], m: theme.Metrics):
        super().__init__()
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
        self.conflict_page = QWidget()
        self.pages.addWidget(self.conflict_page)

        if len(self.mappings) == 1 and self.mappings[0].cover:
            data = cached_cover(self.mappings[0].cover)
            self.backdrop.set_cover(data)
            self.cover.set_image_data(data)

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
        self._build_conflict_page(c)
        self.pages.setCurrentWidget(self.conflict_page)
        fade_in(self.conflict_page)
        self.hints.set_hints([("A", "Choose"), ("B", "Decide later")])
        self.hints.show()
        (self.choice_server if c.newer == eng.KEEP_SERVER else self.choice_local).setFocus()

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

    def on_game(self, running: bool) -> None:
        if running:
            self.spinner.set_state("ok")
            self.step.setText("Ready — starting the game")
            self.hints.hide()
            # Let the tick show briefly; the game window takes over anyway.
            QTimer.singleShot(700, self.hide)
        else:
            self._show()

    def on_done(self, code: int) -> None:
        bad = [r for r in self.results if not r.ok]
        if not bad:
            self.spinner.set_state("ok")
            self.step.setText("Saved to RomM" if self.phase_ == POST else "Done")
            QTimer.singleShot(1200, lambda: self.finished.emit(code))
            return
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

    # -- conflict page --

    def _build_conflict_page(self, c: Conflict) -> None:
        m = self.m
        old = self.conflict_page.layout()
        if old is not None:
            QWidget().setLayout(old)  # drop the previous one
        col = QVBoxLayout(self.conflict_page)
        col.setContentsMargins(m.px(64), m.px(40), m.px(64), m.px(28))
        col.setSpacing(m.px(10))
        col.addStretch(1)
        col.addWidget(label("Which save do you want to keep?", "h1"), 0, Qt.AlignmentFlag.AlignHCenter)
        sub = label(
            f"{c.mapping.rom_name or c.mapping.title} · {slot_label(c.mapping.slot)} — "
            "both this device and RomM have progress since the last sync.",
            "muted",
            wrap=True,
        )
        sub.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        col.addWidget(sub)
        col.addSpacing(m.px(22))

        cards = QHBoxLayout()
        cards.setSpacing(m.px(24))
        cards.addStretch(1)
        server_time = c.server_saved_at or c.server_uploaded_at
        self.choice_local = self._choice(
            "This device",
            f"Saved {friendly_time(c.local_updated_at)}",
            f"{c.local_files} file{'s' if c.local_files != 1 else ''}",
            newer=c.newer == eng.KEEP_LOCAL,
            on=lambda: self._answer(eng.KEEP_LOCAL),
        )
        self.choice_server = self._choice(
            "RomM",
            f"Saved {friendly_time(server_time)}",
            f"from {c.server_device}" if c.server_device else "from another device",
            newer=c.newer == eng.KEEP_SERVER,
            on=lambda: self._answer(eng.KEEP_SERVER),
        )
        cards.addWidget(self.choice_local)
        cards.addWidget(self.choice_server)
        cards.addStretch(1)
        col.addLayout(cards)
        col.addSpacing(m.px(22))

        more = QHBoxLayout()
        more.setSpacing(m.px(12))
        more.addStretch(1)
        both = button("Keep both", None, lambda: self._answer(eng.KEEP_BOTH))
        both.setToolTip("Use RomM's save here and store this device's save on RomM as an extra copy")
        later = button("Decide later", "ghost", lambda: self._answer(eng.SKIP))
        more.addWidget(both)
        more.addWidget(later)
        more.addStretch(1)
        col.addLayout(more)
        note = label("The save you don't keep is backed up on this device.", "faint")
        note.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        col.addSpacing(m.px(6))
        col.addWidget(note)
        col.addStretch(1)
        self._escape = lambda: self._answer(eng.SKIP)

    def _choice(self, title: str, when: str, extra: str, newer: bool, on) -> ChoiceCard:
        m = self.m
        card = ChoiceCard()
        card.setFixedSize(m.px(320), m.px(200))
        v = QVBoxLayout(card)
        v.setContentsMargins(m.px(24), m.px(20), m.px(24), m.px(20))
        v.setSpacing(m.px(6))
        top = QHBoxLayout()
        top.addWidget(label(title, "h2"))
        top.addStretch(1)
        if newer:
            top.addWidget(label("NEWER", "badge"))
        v.addLayout(top)
        v.addStretch(1)
        v.addWidget(label(when, "h3"))
        v.addWidget(label(extra, "muted"))
        v.addSpacing(m.px(6))
        v.addWidget(label("Keep this one", "faint"))
        card.activated.connect(on)
        return card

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
        if self.m.big:
            self.showFullScreen()
        else:
            self.resize(self.m.px(980), self.m.px(560))
            self.show()
        self.raise_()
        self.activateWindow()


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
        finally:
            bridge.done.emit(outcome["code"])

    win.finished.connect(lambda code: app.exit(code))
    win._show()
    t = threading.Thread(target=work, daemon=True)
    t.start()
    app.exec()
    win.hide()
    t.join(timeout=1)
    return outcome["code"]
