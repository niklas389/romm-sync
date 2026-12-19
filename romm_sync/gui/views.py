"""Views shared by the launch window and the main app."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Optional

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from romm_sync import engine as eng
from romm_sync.engine import Conflict
from romm_sync.gui import theme
from romm_sync.gui.widgets import ChoiceCard, button, label

SLOT_NAMES = {
    "eglantine": "Eglantine",
    "savage-wind": "Savage Wind",
    "mkw-recomp": "mkw-recomp",
    "recompia": "Recompia",
    "project-dodo": "Project Dodo",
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


def ago(dt: Optional[datetime]) -> str:
    if dt is None:
        return "never"
    secs = (datetime.now(timezone.utc) - dt).total_seconds()
    if secs < 60:
        return "just now"
    if secs < 3600:
        return f"{int(secs // 60)} min ago"
    if secs < 86400:
        return f"{int(secs // 3600)} h ago"
    return friendly_time(dt)


class ConflictView(QWidget):
    """"Which save do you want to keep?" Emits one of the engine's choices."""

    chosen = Signal(str)

    def __init__(self, c: Conflict, m: theme.Metrics, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.conflict = c
        col = QVBoxLayout(self)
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
        self.local = self._choice(
            m,
            "This device",
            f"Saved {friendly_time(c.local_updated_at)}",
            f"{c.local_files} file{'s' if c.local_files != 1 else ''}",
            newer=c.newer == eng.KEEP_LOCAL,
            choice=eng.KEEP_LOCAL,
        )
        self.server = self._choice(
            m,
            "RomM",
            f"Saved {friendly_time(server_time)}",
            f"from {c.server_device}" if c.server_device else "from another device",
            newer=c.newer == eng.KEEP_SERVER,
            choice=eng.KEEP_SERVER,
        )
        cards.addWidget(self.local)
        cards.addWidget(self.server)
        cards.addStretch(1)
        col.addLayout(cards)
        col.addSpacing(m.px(22))

        more = QHBoxLayout()
        more.setSpacing(m.px(12))
        more.addStretch(1)
        both = button("Keep both", None, lambda: self.chosen.emit(eng.KEEP_BOTH))
        both.setToolTip("Use RomM's save here and store this device's save on RomM as an extra copy")
        later = button("Decide later", "ghost", lambda: self.chosen.emit(eng.SKIP))
        more.addWidget(both)
        more.addWidget(later)
        more.addStretch(1)
        col.addLayout(more)
        note = label("The save you don't keep is backed up on this device.", "faint")
        note.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        col.addSpacing(m.px(6))
        col.addWidget(note)
        col.addStretch(1)

    def focus_default(self) -> None:
        (self.server if self.conflict.newer == eng.KEEP_SERVER else self.local).setFocus()

    def _choice(self, m, title, when, extra, newer, choice) -> ChoiceCard:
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
        card.activated.connect(lambda: self.chosen.emit(choice))
        return card


class AskingResolver(QObject):
    """An engine resolver for worker threads: asks on the UI thread and waits."""

    ask = Signal(object)

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._event = threading.Event()
        self._answer = eng.SKIP

    def __call__(self, conflict: Conflict) -> str:  # worker thread
        self._event.clear()
        self.ask.emit(conflict)
        self._event.wait()
        return self._answer

    def answer(self, choice: str) -> None:  # UI thread
        self._answer = choice
        self._event.set()
