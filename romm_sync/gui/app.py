"""The romm-sync app: sign in, see your games, add and manage mappings.

Works with a mouse, a keyboard or a controller. In Steam's Game Mode / Big
Picture it runs full screen with larger controls (see theme.is_big_mode).
"""

from __future__ import annotations

import logging
import socket
import sys
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from romm_sync import __version__, archive, auth, games, media, paths, presets, shortcuts, steam, update
from romm_sync.cli import self_command
from romm_sync import config as cfgmod
from romm_sync.api import ApiError, OfflineError, RommClient
from romm_sync.config import Config, Mapping, SyncState
from romm_sync.engine import SyncEngine, SyncResult, list_backups, parse_time, restore_backup
from romm_sync.gui import theme
from romm_sync.gui.views import AskingResolver, ConflictView, ago, friendly_time, slot_label
from romm_sync.gui.widgets import (
    Backdrop,
    back_button,
    touch_scroll,
    Card,
    ChoiceCard,
    Cover,
    HintBar,
    Pill,
    QrCode,
    Spinner,
    button,
    clear_layout,
    fade_in,
    cached_cover,
    label,
    run_async,
    store_cover,
)
from romm_sync.gui.wrapper import ensure_app, has_display

log = logging.getLogger("romm_sync")

LEGACY_PROFILE_NOTE = (
    "In the old all-zero profile (from Yuzu). Check that Eglantine loads this save; "
    "if it starts the game fresh, move the folder into your current profile first."
)

UPDATE_CHANNELS = [
    (update.STABLE, "Stable releases"),
    (update.PRERELEASE, "Stable releases and pre-releases"),
]

POLICIES = [
    ("newest", "The newest save wins"),
    ("local", "Keep this device's save"),
    ("server", "Keep RomM's save"),
]


def launch_line(mapping_id: str) -> str:
    from romm_sync.cli import launch_options

    return launch_options(mapping_id)


def platform_label(slug: str) -> str:
    return slug.replace("-", " ").title()


def error_text(e: BaseException) -> str:
    if isinstance(e, OfflineError):
        return "RomM is not reachable. Check the address and your connection."
    if isinstance(e, ApiError):
        if e.status == 401:
            return "RomM did not accept this device's token. Sign in again in Settings."
        if e.status == 403:
            return "The token is missing a permission for this. Pair the device again."
        return f"RomM answered: {e.detail} (HTTP {e.status})"
    return str(e)


class Page(QWidget):
    """A screen. `title` shows in the hint bar context; `back` handles B/Escape."""

    hints: list[tuple[str, str]] = [("A", "Select"), ("B", "Back")]

    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        self.m = app.m

    def shown(self) -> None:
        pass

    def back(self) -> bool:
        return False

    def first_focus(self) -> Optional[QWidget]:
        return None


def scroll(inner: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(inner)
    area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    touch_scroll(area, theme.is_big_mode())
    return area


def page_header(title: str, subtitle: str = "") -> QVBoxLayout:
    v = QVBoxLayout()
    v.setSpacing(4)
    v.addWidget(label(title, "h1"))
    if subtitle:
        v.addWidget(label(subtitle, "muted"))
    return v


# -- sign in -------------------------------------------------------------------


class SignInPage(Page):
    hints = [("A", "Select")]

    def __init__(self, app):
        super().__init__(app)
        m = self.m
        self.flow = None
        self.cancelled = False
        outer = QVBoxLayout(self)
        outer.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.card = Card()
        self.card.setFixedWidth(m.px(620))
        row.addWidget(self.card)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(1)
        self.body = QVBoxLayout(self.card)
        self.body.setContentsMargins(m.px(36), m.px(32), m.px(36), m.px(32))
        self.body.setSpacing(m.px(12))
        self.show_form()

    def first_focus(self):
        return getattr(self, "focus_target", None)

    def show_form(self, message: str = "") -> None:
        m = self.m
        clear_layout(self.body)
        cfg = self.app.cfg
        self.body.addWidget(label("Connect to RomM", "h1"))
        self.body.addWidget(
            label(
                "Pair this device once. You approve it in RomM's web page, so it works with "
                "any sign-in method, including Authentik.",
                "muted",
                wrap=True,
            )
        )
        self.body.addSpacing(m.px(8))
        self.body.addWidget(label("Server address", "h3"))
        self.server = QLineEdit(cfg.server_url)
        self.server.setPlaceholderText("https://romm.example.com")
        self.body.addWidget(self.server)
        self.body.addWidget(label("Device name", "h3"))
        self.name = QLineEdit(cfg.device_name or auth.default_device_name())
        self.body.addWidget(self.name)
        self.insecure = QCheckBox("My server uses a self-signed certificate")
        self.insecure.setChecked(not cfg.verify_tls)
        self.body.addWidget(self.insecure)
        if message:
            msg = label(message, None, wrap=True)
            msg.setStyleSheet(f"color: {theme.BAD};")
            self.body.addWidget(msg)
        self.body.addSpacing(m.px(8))
        actions = QHBoxLayout()
        pair = button("Pair this device", "primary", self.start_pairing)
        code = button("Enter a pairing code", "ghost", self.show_code_form)
        actions.addWidget(pair)
        actions.addWidget(code)
        actions.addStretch(1)
        self.body.addLayout(actions)
        self.focus_target = self.server if not cfg.server_url else pair

    def _client(self) -> Optional[RommClient]:
        url = self.server.text().strip()
        if not url:
            self.show_form("Enter your RomM address first.")
            return None
        self.app.cfg.verify_tls = not self.insecure.isChecked()
        self.device_name = self.name.text().strip() or auth.default_device_name()
        try:
            return RommClient(url, verify_tls=self.app.cfg.verify_tls, ca_file=self.app.cfg.ca_file)
        except ValueError as e:
            self.show_form(str(e))
            return None

    def show_code_form(self) -> None:
        client = self._client()
        if client is None:
            return
        m = self.m
        clear_layout(self.body)
        self.body.addWidget(label("Enter a pairing code", "h1"))
        self.body.addWidget(
            label(
                "In RomM, open your profile → Client API Tokens, create a token with the save and "
                "device permissions, and press Pair. Type the 8-digit code here.",
                "muted",
                wrap=True,
            )
        )
        self.code = QLineEdit()
        self.code.setPlaceholderText("12345678")
        self.code.setMaxLength(12)
        self.body.addWidget(self.code)
        actions = QHBoxLayout()
        go = button("Connect", "primary", lambda: self.exchange(client))
        back = button("Back", "ghost", lambda: self.show_form())
        actions.addWidget(go)
        actions.addWidget(back)
        actions.addStretch(1)
        self.body.addSpacing(m.px(6))
        self.body.addLayout(actions)
        self.code.returnPressed.connect(lambda: self.exchange(client))
        self.code.setFocus()

    def exchange(self, client: RommClient) -> None:
        code = self.code.text().strip()
        if not code:
            return
        cfg = self.app.cfg
        self.waiting("Connecting…")
        run_async(
            lambda: auth.login_with_pair_code(cfg, client.server_url, code, self.device_name),
            lambda _r: self.app.signed_in(),
            lambda e: self.show_form(error_text(e)),
            context=self,
        )

    def waiting(self, text: str) -> None:
        clear_layout(self.body)
        row = QHBoxLayout()
        row.addWidget(Spinner(self.m.px(36)))
        row.addWidget(label(text, "h3"), 1)
        self.body.addLayout(row)

    def start_pairing(self) -> None:
        client = self._client()
        if client is None:
            return
        self.waiting("Contacting RomM…")
        run_async(
            lambda: auth.start_device_flow(client, self.device_name),
            self.show_code,
            lambda e: self.show_form(error_text(e)),
            context=self,
        )

    def show_code(self, flow) -> None:
        m = self.m
        self.flow = flow
        self.cancelled = False
        clear_layout(self.body)
        self.body.addWidget(label("Approve this device in RomM", "h1"))
        self.body.addWidget(
            label(
                "Open the link on any device where you are signed in to RomM (or scan the code), "
                "and confirm that the code matches.",
                "muted",
                wrap=True,
            )
        )
        row = QHBoxLayout()
        row.setSpacing(m.px(24))
        if QrCode.available():
            qr = QrCode(m.px(180))
            qr.set_text(flow.verification_url_complete)
            row.addWidget(qr)
        col = QVBoxLayout()
        col.addStretch(1)
        col.addWidget(label("Code", "faint"))
        col.addWidget(label(flow.user_code, "code"))
        link = label(flow.verification_url, "mono", wrap=True)
        link.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(link)
        col.addStretch(1)
        row.addLayout(col, 1)
        self.body.addLayout(row)
        wait = QHBoxLayout()
        wait.addWidget(Spinner(m.px(24)))
        wait.addWidget(label("Waiting for approval…", "muted"), 1)
        self.body.addLayout(wait)
        actions = QHBoxLayout()
        copy = button("Copy link", None, lambda: QGuiApplication.clipboard().setText(flow.verification_url_complete))
        cancel = button("Cancel", "ghost", self.cancel)
        actions.addWidget(copy)
        actions.addWidget(cancel)
        actions.addStretch(1)
        self.body.addLayout(actions)
        copy.setFocus()
        cfg = self.app.cfg
        name = self.device_name

        def poll():
            token = auth.poll_device_flow(flow, should_stop=lambda: self.cancelled)
            auth.finish_login(cfg, flow.client.server_url, token["access_token"], token.get("device_id"), name)

        run_async(
            poll,
            lambda _r: self.app.signed_in(),
            lambda e: None if self.cancelled else self.show_form(error_text(e)),
            context=self,
        )

    def cancel(self) -> None:
        self.cancelled = True
        self.show_form()

    def back(self) -> bool:
        if self.flow is not None:
            self.cancel()
            return True
        return False


# -- library -------------------------------------------------------------------


class GameTile(ChoiceCard):
    def __init__(self, page: "LibraryPage", mapping: Mapping):
        super().__init__()
        m = page.m
        self.mapping = mapping
        self.setFixedWidth(m.px(236))
        v = QVBoxLayout(self)
        v.setContentsMargins(m.px(14), m.px(14), m.px(14), m.px(16))
        v.setSpacing(m.px(8))
        self.cover = Cover(mapping.rom_name or mapping.title, m.px(204), m.px(272))
        v.addWidget(self.cover)
        title = label(mapping.rom_name or mapping.title, "h3")
        title.setWordWrap(True)
        title.setMinimumHeight(m.px(44))
        title.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        v.addWidget(title)
        row = QHBoxLayout()
        row.addWidget(label(slot_label(mapping.slot), "badge"))
        row.addStretch(1)
        v.addLayout(row)
        self.pill = Pill("never")
        v.addWidget(self.pill)
        self.when = label("", "faint")
        v.addWidget(self.when)
        if page.app.client and mapping.cover:
            self.cover.load(page.app.client, mapping.cover)
        self.activated.connect(lambda: page.app.open_game(mapping))
        self.refresh()

    def refresh(self) -> None:
        st = SyncState().get(self.mapping.id)
        if not self.mapping.enabled:
            self.pill.set_status("never", "Paused")
        else:
            self.pill.set_status(st.get("last_status", "never"))
        self.when.setText(
            f"Synced {ago(parse_time(st.get('last_success')))}" if st.get("last_success") else ""
        )

    def set_syncing(self) -> None:
        self.pill.set_status("syncing")

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() == Qt.Key.Key_F5:
            self.parent_page.sync_one(self.mapping)
            return
        super().keyPressEvent(e)


class LibraryPage(Page):
    hints = [("A", "Open"), ("Y", "Sync"), ("LB/RB", "Switch tab")]

    def __init__(self, app):
        super().__init__(app)
        m = self.m
        outer = QVBoxLayout(self)
        outer.setContentsMargins(m.px(36), m.px(28), m.px(36), 0)
        outer.setSpacing(m.px(18))
        head = QHBoxLayout()
        head.addLayout(page_header("Your games", "Saves sync before and after each game you start from Steam."), 1)
        self.sync_all_btn = button("Sync all", "primary", self.sync_all)
        head.addWidget(self.sync_all_btn, 0, Qt.AlignmentFlag.AlignBottom)
        outer.addLayout(head)
        self.inner = QWidget()
        self.grid = QGridLayout(self.inner)
        self.grid.setContentsMargins(0, 0, 0, m.px(24))
        self.grid.setHorizontalSpacing(m.px(18))
        self.grid.setVerticalSpacing(m.px(18))
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        outer.addWidget(scroll(self.inner), 1)
        self.tiles: dict[str, GameTile] = {}
        self.columns = 0

    def shown(self) -> None:
        self.rebuild()

    def first_focus(self):
        if self.tiles:
            return next(iter(self.tiles.values()))
        return getattr(self, "empty_focus", None)

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        cols = max(1, (self.width() - self.m.px(72)) // (self.m.px(236) + self.m.px(18)))
        if cols != self.columns:
            self.columns = cols
            self.rebuild()

    def rebuild(self) -> None:
        clear_layout(self.grid)
        self.tiles = {}
        mappings = self.app.cfg.mappings
        if not mappings:
            box = QVBoxLayout()
            box.setSpacing(self.m.px(12))
            box.addSpacing(self.m.px(40))
            box.addWidget(label("No games yet", "h2"))
            box.addWidget(
                label(
                    "Link a game in RomM to its save folder on this device. Eglantine saves are found for you.",
                    "muted",
                    wrap=True,
                )
            )
            add = button("Add a game", "primary", lambda: self.app.go("add"))
            row = QHBoxLayout()
            row.addWidget(add)
            row.addStretch(1)
            box.addLayout(row)
            self.grid.addLayout(box, 0, 0)
            self.empty_focus = add
            self.sync_all_btn.setEnabled(False)
            return
        self.sync_all_btn.setEnabled(True)
        cols = max(1, self.columns or 4)
        for i, mp in enumerate(mappings):
            tile = GameTile(self, mp)
            tile.parent_page = self
            self.grid.addWidget(tile, i // cols, i % cols)
            self.tiles[mp.id] = tile

    def sync_one(self, mapping: Mapping, done: Optional[Callable] = None) -> None:
        tile = self.tiles.get(mapping.id)
        if tile:
            tile.set_syncing()
        self.app.sync_mappings([mapping], lambda _r: (self.refresh(), done and done()))

    def sync_all(self) -> None:
        enabled = [mp for mp in self.app.cfg.mappings if mp.enabled]
        for mp in enabled:
            if mp.id in self.tiles:
                self.tiles[mp.id].set_syncing()
        self.sync_all_btn.setEnabled(False)
        self.app.sync_mappings(enabled, lambda _r: (self.refresh(), self.sync_all_btn.setEnabled(True)))

    def refresh(self) -> None:
        for t in self.tiles.values():
            t.refresh()

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() == Qt.Key.Key_F5:
            self.sync_all()
            return
        super().keyPressEvent(e)


# -- game details -------------------------------------------------------------


class GamePage(Page):
    hints = [("A", "Select"), ("Y", "Sync now"), ("B", "Back")]

    def __init__(self, app):
        super().__init__(app)
        self.mapping: Optional[Mapping] = None
        self.backdrop = Backdrop(self)
        self.root = QVBoxLayout(self)
        self.root.setContentsMargins(self.m.px(36), self.m.px(28), self.m.px(36), self.m.px(20))

    def back(self) -> bool:
        self.app.go("library")
        return True

    def first_focus(self):
        return getattr(self, "sync_btn", None)

    def resizeEvent(self, e):  # noqa: N802
        self.backdrop.setGeometry(self.rect())
        self.backdrop.lower()
        super().resizeEvent(e)

    def show_mapping(self, mapping: Mapping) -> None:
        self.mapping = mapping
        m = self.m
        clear_layout(self.root)
        self.backdrop.clear()
        self.backdrop.load(self.app.client, mapping.backdrop, mapping.cover)
        top = QHBoxLayout()
        top.addWidget(back_button(self.back, "Games"))
        top.addStretch(1)
        self.root.addLayout(top)
        inner = QWidget()
        row = QHBoxLayout(inner)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(m.px(36))
        left = QVBoxLayout()
        cover = Cover(mapping.rom_name or mapping.title, m.px(240), m.px(320))
        if self.app.client and mapping.cover:
            cover.load(self.app.client, mapping.cover)
        left.addWidget(cover)
        left.addStretch(1)
        row.addLayout(left)

        col = QVBoxLayout()
        col.setSpacing(m.px(10))
        col.addWidget(label(mapping.rom_name or mapping.title, "h1", wrap=True))
        badges = QHBoxLayout()
        badges.addWidget(label(slot_label(mapping.slot), "badge"))
        if mapping.platform:
            badges.addWidget(label(platform_label(mapping.platform), "badge"))
        badges.addStretch(1)
        col.addLayout(badges)

        st = SyncState().get(mapping.id)
        status_row = QHBoxLayout()
        self.pill = Pill(st.get("last_status", "never"))
        status_row.addWidget(self.pill)
        self.status_text = label(st.get("last_message", ""), "muted", wrap=True)
        status_row.addWidget(self.status_text, 1)
        col.addLayout(status_row)
        when = parse_time(st.get("last_success"))
        col.addWidget(label(f"Last successful sync: {friendly_time(when) if when else 'never'}", "faint"))

        actions = QHBoxLayout()
        actions.setSpacing(m.px(10))
        self.sync_btn = button("Sync now", "primary", self.sync_now)
        actions.addWidget(self.sync_btn)
        actions.addWidget(button("Change folder", None, self.change_folder))
        toggle = button("Pause syncing" if mapping.enabled else "Resume syncing", None, self.toggle)
        actions.addWidget(toggle)
        actions.addWidget(button("Remove", "danger", self.remove))
        actions.addStretch(1)
        col.addSpacing(m.px(6))
        col.addLayout(actions)

        col.addSpacing(m.px(14))
        col.addWidget(label("Save folder", "h3"))
        folder = label(mapping.path, "mono", wrap=True)
        folder.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(folder)
        self.local_info = label("Reading…", "faint")
        col.addWidget(self.local_info)
        run_async(
            lambda: archive.scan(mapping.folder, mapping.exclude),
            self._show_local,
            lambda e: self.local_info.setText(str(e)),
            context=self,
        )

        col.addSpacing(m.px(14))
        col.addWidget(label("Starts from Steam with", "h3"))
        launch = games.launch_for(self.app.cfg, mapping)
        shortcut_row = QHBoxLayout()
        shortcut_row.addWidget(
            label(
                "Sync only: this game gets no Steam shortcut on this device. Its save still syncs."
                if not mapping.steam_shortcut
                else "A Steam shortcut, added by Settings → Steam library.",
                "muted",
                wrap=True,
            ),
            1,
        )
        shortcut_row.addWidget(
            button("Add to Steam library" if not mapping.steam_shortcut else "Sync only", None,
                   self.toggle_shortcut)
        )
        col.addLayout(shortcut_row)
        if mapping.steam_shortcut and mapping.emulator == presets.EGLANTINE:
            what = (launch.args[-1] if launch.args else "") or launch.problem
            col.addWidget(label(what, "mono" if launch.args else "faint", wrap=True))
        elif mapping.steam_shortcut:
            prog_row = QHBoxLayout()
            prog_row.addWidget(label(launch.exe or launch.problem, "mono" if launch.exe else "faint", wrap=True), 1)
            prog_row.addWidget(button("Choose program…", None, self.choose_program))
            col.addLayout(prog_row)

        col.addSpacing(m.px(14))
        col.addWidget(label("Steam launch options", "h3"))
        col.addWidget(
            label(
                "Settings → Steam library adds this game to Steam for you. For a shortcut you set up "
                "yourself, paste this into its Properties → Launch Options.",
                "muted",
                wrap=True,
            )
        )
        line = launch_line(mapping.id)
        lo_row = QHBoxLayout()
        lo = QLineEdit(line)
        lo.setReadOnly(True)
        lo_row.addWidget(lo, 1)
        copy = button("Copy", None)
        copy.clicked.connect(lambda: (QGuiApplication.clipboard().setText(line), copy.setText("Copied")))
        lo_row.addWidget(copy)
        col.addLayout(lo_row)

        col.addSpacing(m.px(14))
        col.addWidget(label("Backups on this device", "h3"))
        self.backups = QListWidget()
        touch_scroll(self.backups, self.m.big)
        self.backups.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.backups.setMinimumHeight(m.px(150))
        items = list_backups(mapping.id)
        for b in items:
            QListWidgetItem(self._backup_label(b), self.backups).setData(Qt.ItemDataRole.UserRole, str(b))
        if not items:
            col.addWidget(label("None yet. A backup is made whenever a save here gets replaced.", "faint"))
            self.backups.hide()
        col.addWidget(self.backups)
        restore_row = QHBoxLayout()
        self.restore_btn = button("Restore selected backup", None, self.restore)
        self.restore_btn.setVisible(bool(items))
        restore_row.addWidget(self.restore_btn)
        restore_row.addStretch(1)
        col.addLayout(restore_row)
        col.addStretch(1)
        row.addLayout(col, 1)
        self.root.addWidget(scroll(inner), 1)

    @staticmethod
    def _backup_label(path: Path) -> str:
        stamp, _, kind = path.stem.partition("-")
        when = parse_time(
            f"{stamp[0:4]}-{stamp[4:6]}-{stamp[6:8]}T{stamp[9:11]}:{stamp[11:13]}:{stamp[13:15]}+00:00"
        )
        reason = {
            "replaced": "before a newer save was downloaded",
            "local-conflict": "this device's copy, from a conflict",
            "server-conflict": "RomM's copy, from a conflict",
            "before-restore": "before restoring a backup",
        }.get(kind, kind)
        return f"{friendly_time(when)} — {reason}"

    def _show_local(self, local) -> None:
        if local is None:
            self.local_info.setText("No save on this device yet.")
            return
        size = local.size_bytes
        if size < 1024:
            human = f"{size} bytes"
        elif size < 1024 * 1024:
            human = f"{size / 1024:.0f} KB"
        else:
            human = f"{size / 1024 / 1024:.1f} MB"
        changed = ""
        st = SyncState().get(self.mapping.id) if self.mapping else {}
        if st.get("hash") and st["hash"] != local.content_hash:
            changed = " · changed since the last sync"
        self.local_info.setText(
            f"{local.file_count} file{'s' if local.file_count != 1 else ''}, {human}, last written {friendly_time(local.updated_at)}{changed}"
        )

    def sync_now(self) -> None:
        if not self.mapping:
            return
        self.pill.set_status("syncing")
        self.sync_btn.setEnabled(False)
        mapping = self.mapping
        self.app.sync_mappings([mapping], lambda _r: self.show_mapping(mapping))

    def toggle_shortcut(self) -> None:
        mp = self.mapping
        if mp is None:
            return
        mp.steam_shortcut = not mp.steam_shortcut
        self.app.cfg.save()
        self.app.toast(
            "Update the Steam library in Settings to add its shortcut."
            if mp.steam_shortcut
            else "Sync only. Update the Steam library in Settings to remove its shortcut, if it has one."
        )
        self.show_mapping(mp)

    def choose_program(self) -> None:
        mp = self.mapping
        if mp is None:
            return
        current = games.launch_for(self.app.cfg, mp).exe
        start = str(Path(current).parent) if current else str(Path.home() / "Applications")
        path, _ = QFileDialog.getOpenFileName(self, "Choose the game's program", start)
        if path:
            mp.game_exe = path
            self.app.cfg.save()
            self.app.toast("Saved. Update the Steam library in Settings to use it.")
            self.show_mapping(mp)

    def change_folder(self) -> None:
        if not self.mapping:
            return
        path = pick_folder(self, self.mapping.folder, self.m.big)
        if path:
            self.mapping.path = path
            self.app.cfg.save()
            self.show_mapping(self.mapping)

    def toggle(self) -> None:
        if self.mapping:
            self.mapping.enabled = not self.mapping.enabled
            self.app.cfg.save()
            self.show_mapping(self.mapping)

    def remove(self) -> None:
        if not self.mapping:
            return
        mp = self.mapping
        self.app.confirm(
            f"Remove {mp.rom_name or mp.title} ({slot_label(mp.slot)})?",
            "Saves on RomM and on this device stay as they are; only the link is removed. Its Steam "
            "shortcut goes the next time you update the Steam library (Settings); until then it "
            "starts the game without syncing.",
            "Remove",
            lambda: (self.app.cfg.mappings.remove(mp), self.app.cfg.save(), self.app.go("library")),
        )

    def restore(self) -> None:
        item = self.backups.currentItem() or self.backups.item(0)
        if not item or not self.mapping:
            return
        backup = Path(item.data(Qt.ItemDataRole.UserRole))
        mp = self.mapping

        def do():
            restore_backup(mp, backup, self.app.cfg.backup_keep)
            self.show_mapping(mp)

        self.app.confirm(
            "Restore this backup?",
            "The current save is backed up first. The next sync sends the restored save to RomM "
            "(or asks you, if RomM has newer progress).",
            "Restore",
            do,
        )

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() == Qt.Key.Key_F5:
            self.sync_now()
            return
        super().keyPressEvent(e)


def pick_folder(parent: QWidget, start: Path, big: bool) -> Optional[str]:
    opts = QFileDialog.Option.ShowDirsOnly
    if big:
        # Qt's own dialog can be driven with a pad; the desktop one cannot.
        opts |= QFileDialog.Option.DontUseNativeDialog
    start_dir = start if start.is_dir() else (start.parent if start.parent.is_dir() else Path.home())
    chosen = QFileDialog.getExistingDirectory(parent, "Choose the save folder", str(start_dir), opts)
    if not chosen:
        return None
    home = str(Path.home())
    return "~" + chosen[len(home):] if chosen.startswith(home + "/") else chosen


# -- add a game ------------------------------------------------------------------


class AddPage(Page):
    """Add a mapping: pick a source, a RomM game and a folder."""

    hints = [("A", "Select"), ("B", "Back")]

    def __init__(self, app):
        super().__init__(app)
        self.root = QVBoxLayout(self)
        self.root.setContentsMargins(self.m.px(36), self.m.px(28), self.m.px(36), self.m.px(20))
        self.root.setSpacing(self.m.px(16))
        self.steps: list[Callable[[], None]] = []
        self.draft: dict = {}

    def shown(self) -> None:
        self.steps = []
        self.draft = {}
        self.step(self.choose_source)

    def first_focus(self):
        return getattr(self, "focus_target", None)

    def step(self, fn: Callable[[], None]) -> None:
        self.steps.append(fn)
        clear_layout(self.root)
        self.focus_target = None
        if len(self.steps) > 1:
            top = QHBoxLayout()
            top.addWidget(back_button(self.back))
            top.addStretch(1)
            self.root.addLayout(top)
        fn()
        if self.focus_target is not None:
            QTimer.singleShot(0, self.focus_target.setFocus)

    def back(self) -> bool:
        if len(self.steps) > 1:
            self.steps.pop()
            fn = self.steps.pop()
            self.step(fn)
            return True
        return False

    # step 1
    def choose_source(self) -> None:
        m = self.m
        self.root.addLayout(page_header("Add a game", "Where are the saves for this game?"))
        row = QHBoxLayout()
        row.setSpacing(m.px(18))
        found = presets.find_eglantine_saves()
        known = {str(mp.folder.resolve()) for mp in self.app.cfg.mappings}
        new = [f for f in found if str(f.path.resolve()) not in known]
        tiles = [
            ("Eglantine", f"{len(new)} new save folder{'s' if len(new) != 1 else ''} found" if found else "No Eglantine saves found",
             lambda: self.step(lambda: self.eglantine(new)), bool(new)),
            ("PC port", "Savage Wind, mkw-recomp, Recompia", lambda: self.step(self.choose_preset), True),
            ("Other folder", "Any emulator or game", lambda: self.step(self.custom), True),
        ]
        for title, sub, fn, enabled in tiles:
            card = ChoiceCard()
            card.setFixedSize(m.px(280), m.px(150))
            card.setEnabled(enabled)
            v = QVBoxLayout(card)
            v.setContentsMargins(m.px(22), m.px(20), m.px(22), m.px(20))
            v.addWidget(label(title, "h2"))
            v.addStretch(1)
            v.addWidget(label(sub, "muted", wrap=True))
            card.activated.connect(fn)
            row.addWidget(card)
            if enabled and self.focus_target is None:
                self.focus_target = card
        row.addStretch(1)
        self.root.addLayout(row)
        self.root.addStretch(1)

    # Eglantine
    def eglantine(self, found: list) -> None:
        m = self.m
        self.root.addLayout(
            page_header(
                "Eglantine saves",
                "Matched to your RomM library by the title ID in the ROM file name.",
            )
        )
        inner = QWidget()
        v = QVBoxLayout(inner)
        v.setSpacing(m.px(10))
        v.setContentsMargins(0, 0, 0, 0)
        self.root.addWidget(scroll(inner), 1)
        add_all = button("Add all matched", "primary")
        add_all.setEnabled(False)
        bottom = QHBoxLayout()
        bottom.addWidget(add_all)
        bottom.addStretch(1)
        self.root.addLayout(bottom)
        matched: list[tuple] = []

        rows = []
        for f in found:
            card = Card()
            h = QHBoxLayout(card)
            h.setContentsMargins(m.px(16), m.px(12), m.px(16), m.px(12))
            h.setSpacing(m.px(14))
            cover = Cover(f.title_id, m.px(54), m.px(72))
            h.addWidget(cover)
            text = QVBoxLayout()
            name = label("Looking up…", "h3")
            text.addWidget(name)
            text.addWidget(label(f"{f.title_id} · {f.tilde_path}", "mono", wrap=True))
            if f.legacy_profile:
                text.addWidget(label(LEGACY_PROFILE_NOTE, "faint", wrap=True))
            h.addLayout(text, 1)
            act = button("Choose game", None)
            h.addWidget(act)
            v.addWidget(card)
            rows.append((f, name, cover, act))
            if self.focus_target is None:
                self.focus_target = act
        v.addStretch(1)

        client = self.app.client

        def lookup():
            out = []
            for f in found:
                roms = [r for r in client.search_roms(f.title_id, limit=10) if presets.rom_matches_title_id(r, f.title_id)]
                out.append(roms)
            return out

        def show(results):
            for (f, name, cover, act), roms in zip(rows, results):
                if len(roms) == 1:
                    rom = roms[0]
                    name.setText(rom.get("name") or rom.get("fs_name"))
                    cover.title = rom.get("name") or ""
                    cover.load(client, rom.get("path_cover_small") or "")
                    act.setText("Add")
                    act.setProperty("role", "primary")
                    act.style().polish(act)
                    act.clicked.connect(lambda _=False, f=f, rom=rom, act=act: self._add_eglantine(f, rom, act))
                    matched.append((f, rom, act))
                else:
                    name.setText("Several games match" if roms else "No match in RomM")
                    act.clicked.connect(lambda _=False, f=f: self._pick_for_eglantine(f))
            add_all.setEnabled(bool(matched))

        add_all.clicked.connect(lambda: [self._add_eglantine(f, rom, act) for f, rom, act in matched])
        run_async(lookup, show, lambda e: self.app.toast(error_text(e)), context=self)

    def _add_eglantine(self, f, rom: dict, act) -> None:
        if not act.isEnabled():
            return
        title = rom.get("name") or rom.get("fs_name") or f.title_id
        mp = Mapping(
            id=self.app.cfg.unique_id(f"{title}-eglantine"),
            rom_id=rom["id"],
            slot=presets.EGLANTINE,
            path=f.tilde_path,
            emulator=presets.EGLANTINE,
            name=f"{title} (Eglantine)",
            rom_name=title,
            platform=rom.get("platform_slug") or "",
            cover=rom.get("path_cover_large") or rom.get("path_cover_small") or "",
        )
        if self.app.add_mapping(mp):
            act.setText("Added")
            act.setEnabled(False)

    def _pick_for_eglantine(self, f) -> None:
        self.draft = {
            "emulator": presets.EGLANTINE,
            "slot": presets.EGLANTINE,
            "path": f.tilde_path,
            "search": f.title_id,
            "fixed_path": True,
        }
        self.step(self.search_game)

    # presets
    def choose_preset(self) -> None:
        m = self.m
        self.root.addLayout(page_header("PC port", "Pick the port. You can change the folder next."))
        row = QHBoxLayout()
        grid = QGridLayout()  # two per row: four ports do not fit side by side
        grid.setSpacing(m.px(18))
        row.addLayout(grid)
        for i, p in enumerate(presets.PRESETS.values()):
            card = ChoiceCard()
            card.setFixedSize(m.px(420), m.px(150))
            v = QVBoxLayout(card)
            v.setContentsMargins(m.px(22), m.px(20), m.px(22), m.px(20))
            v.addWidget(label(p.name, "h3", wrap=True))
            v.addStretch(1)
            default = p.default_path()
            v.addWidget(label(default or "Folder: you choose", "mono", wrap=True))
            card.activated.connect(lambda p=p: self._use_preset(p))
            grid.addWidget(card, i // 2, i % 2)
            if self.focus_target is None:
                self.focus_target = card
        row.addStretch(1)
        self.root.addLayout(row)
        self.root.addStretch(1)

    def _use_preset(self, p: presets.Preset) -> None:
        self.draft = {
            "emulator": p.emulator,
            "slot": p.slot,
            "path": p.default_path() or "",
            "search": p.search_term,
            "exclude": list(p.exclude),
            "note": p.note,
            "name_suffix": p.name.split("(")[-1].rstrip(")") if "(" in p.name else p.emulator,
        }
        self.step(self.search_game)

    def custom(self) -> None:
        self.draft = {"emulator": "", "slot": "", "path": "", "search": ""}
        self.step(self.search_game)

    # RomM game search
    def search_game(self) -> None:
        m = self.m
        self.root.addLayout(page_header("Which game in RomM?", "Search your library."))
        row = QHBoxLayout()
        box = QLineEdit(self.draft.get("search", ""))
        box.setPlaceholderText("Game name, file name or title ID")
        row.addWidget(box, 1)
        go = button("Search", "primary")
        row.addWidget(go)
        self.root.addLayout(row)
        results = QListWidget()
        touch_scroll(results, self.m.big)
        results.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.root.addWidget(results, 1)
        status = label("", "muted")
        self.root.addWidget(status)
        self.focus_target = box

        def run():
            term = box.text().strip()
            if not term:
                return
            status.setText("Searching…")
            results.clear()
            run_async(lambda: self.app.client.search_roms(term, limit=40), show,
                      lambda e: status.setText(error_text(e)), context=self)

        def show(roms):
            results.clear()
            for rom in roms:
                plat = rom.get("platform_display_name") or rom.get("platform_slug") or ""
                item = QListWidgetItem(f"{rom.get('name') or rom.get('fs_name')}    ·    {plat}\n{rom.get('fs_name') or ''}")
                item.setData(Qt.ItemDataRole.UserRole, rom)
                results.addItem(item)
            status.setText(f"{len(roms)} result{'s' if len(roms) != 1 else ''}" if roms else "Nothing found")
            if roms:
                results.setCurrentRow(0)
                results.setFocus()

        def pick(item):
            self.draft["rom"] = item.data(Qt.ItemDataRole.UserRole)
            self.step(self.choose_folder)

        go.clicked.connect(run)
        box.returnPressed.connect(run)
        results.itemActivated.connect(pick)
        if box.text():
            QTimer.singleShot(0, run)

    # folder + names
    def choose_folder(self) -> None:
        m = self.m
        rom = self.draft["rom"]
        title = rom.get("name") or rom.get("fs_name")
        self.root.addLayout(page_header(title, "Last step: where are the saves on this device?"))
        form = Card()
        f = QVBoxLayout(form)
        f.setContentsMargins(m.px(24), m.px(20), m.px(24), m.px(20))
        f.setSpacing(m.px(8))
        f.addWidget(label("Save folder", "h3"))
        if self.draft.get("note"):
            f.addWidget(label(self.draft["note"], "muted", wrap=True))
        prow = QHBoxLayout()
        path = QLineEdit(self.draft.get("path", ""))
        path.setPlaceholderText("~/.local/share/…")
        prow.addWidget(path, 1)
        browse = button("Browse…", None)
        browse.clicked.connect(lambda: (lambda p: p and path.setText(p))(pick_folder(self, Path(path.text() or "~").expanduser(), self.m.big)))
        prow.addWidget(browse)
        f.addLayout(prow)
        f.addSpacing(m.px(8))
        f.addWidget(label("Emulator or port", "h3"))
        f.addWidget(
            label(
                "Each one gets its own save slot in RomM, so an emulator and a PC port of the same "
                "game never overwrite each other.",
                "muted",
                wrap=True,
            )
        )
        emu = QLineEdit(self.draft.get("emulator", ""))
        emu.setPlaceholderText("e.g. eglantine")
        emu.setReadOnly(bool(self.draft.get("emulator")))
        f.addWidget(emu)
        error = label("", None, wrap=True)
        error.setStyleSheet(f"color: {theme.BAD};")
        f.addWidget(error)
        self.root.addWidget(form)
        actions = QHBoxLayout()
        save = button("Add game", "primary")
        actions.addWidget(save)
        actions.addStretch(1)
        self.root.addLayout(actions)
        self.root.addStretch(1)
        self.focus_target = save if self.draft.get("path") else path

        def submit():
            p = path.text().strip()
            e = cfgmod.slugify(emu.text().strip()) if emu.text().strip() else ""
            if not p:
                error.setText("Choose the save folder.")
                return
            if not e:
                error.setText("Name the emulator or port (for example: eglantine).")
                return
            suffix = self.draft.get("name_suffix") or slot_label(e)
            mp = Mapping(
                id=self.app.cfg.unique_id(f"{title}-{e}"),
                rom_id=rom["id"],
                slot=self.draft.get("slot") or e,
                path=p,
                emulator=e,
                name=f"{title} ({suffix})",
                rom_name=title,
                platform=rom.get("platform_slug") or "",
                exclude=self.draft.get("exclude", []),
                cover=rom.get("path_cover_large") or rom.get("path_cover_small") or "",
            )
            if self.app.add_mapping(mp, error.setText):
                self.app.open_game(mp)

        save.clicked.connect(submit)


# -- settings ---------------------------------------------------------------------


class SettingsPage(Page):
    hints = [("A", "Select"), ("LB/RB", "Switch tab")]

    def __init__(self, app):
        super().__init__(app)
        self.root = QVBoxLayout(self)
        self.root.setContentsMargins(self.m.px(36), self.m.px(28), self.m.px(36), self.m.px(20))

    def first_focus(self):
        return getattr(self, "focus_target", None)

    def shown(self) -> None:
        m = self.m
        cfg = self.app.cfg
        clear_layout(self.root)
        inner = QWidget()
        v = QVBoxLayout(inner)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(m.px(16))
        v.addLayout(page_header("Settings"))

        acct = Card()
        a = QVBoxLayout(acct)
        a.setContentsMargins(m.px(24), m.px(20), m.px(24), m.px(20))
        a.addWidget(label("RomM", "h2"))
        a.addWidget(label(cfg.server_url or "Not connected", "mono"))
        a.addWidget(label(f"This device: {cfg.device_name or socket.gethostname()}", "muted"))
        row = QHBoxLayout()
        out = button("Sign out", "danger", self.sign_out)
        row.addWidget(out)
        row.addStretch(1)
        a.addLayout(row)
        v.addWidget(acct)
        self.focus_target = out

        conf = Card()
        c = QVBoxLayout(conf)
        c.setContentsMargins(m.px(24), m.px(20), m.px(24), m.px(20))
        c.addWidget(label("Conflicts", "h2"))
        c.addWidget(
            label(
                "When a game starts from Steam, romm-sync asks you. When nobody can be asked "
                "(no screen, or a script), this decides:",
                "muted",
                wrap=True,
            )
        )
        policy = QComboBox()
        for key, text in POLICIES:
            policy.addItem(text, key)
        current = cfg.conflict_policy if cfg.conflict_policy != "ask" else "newest"
        policy.setCurrentIndex(max(0, [k for k, _ in POLICIES].index(current)))
        policy.currentIndexChanged.connect(lambda _i: self._set("conflict_policy", policy.currentData()))
        c.addWidget(policy)
        c.addWidget(label("Whichever save is replaced is always backed up first.", "faint"))
        v.addWidget(conf)

        keep = Card()
        k = QGridLayout(keep)
        k.setContentsMargins(m.px(24), m.px(20), m.px(24), m.px(20))
        k.setVerticalSpacing(m.px(10))
        k.addWidget(label("History", "h2"), 0, 0, 1, 2)
        k.addWidget(label("Backups kept on this device, per game", "muted"), 1, 0)
        k.addWidget(self._choices([5, 10, 20, 50, 100], cfg.backup_keep, "backup_keep"), 1, 1)
        k.addWidget(label("Versions RomM keeps per game and slot", "muted"), 2, 0)
        k.addWidget(
            self._choices([3, 5, 10, 25, 0], cfg.server_versions_keep, "server_versions_keep", {0: "All"}),
            2,
            1,
        )
        k.setColumnStretch(0, 1)
        v.addWidget(keep)
        v.addWidget(self._steam_card())
        v.addWidget(self._update_card())

        about = Card()
        ab = QVBoxLayout(about)
        ab.setContentsMargins(m.px(24), m.px(20), m.px(24), m.px(20))
        ab.addWidget(label(f"romm-sync {__version__}", "h3"))
        ab.addWidget(label(f"Log: {paths.state_dir() / 'romm-sync.log'}", "mono", wrap=True))
        pads = getattr(QGuiApplication.instance(), "_romm_nav", (None, None))[1]
        ab.addWidget(
            label(
                "Controller connected" if pads and pads.connected else "No controller found (keyboard and mouse work)",
                "faint",
            )
        )
        v.addWidget(about)
        v.addStretch(1)
        self.root.addWidget(scroll(inner), 1)

    # -- updates --

    def _update_card(self) -> Card:
        m, cfg = self.m, self.app.cfg
        card = Card()
        c = QVBoxLayout(card)
        c.setContentsMargins(m.px(24), m.px(20), m.px(24), m.px(20))
        c.setSpacing(m.px(8))
        c.addWidget(label("Updates", "h2"))
        c.addWidget(label(f"This is romm-sync {__version__}.", "muted"))
        reason = update.why_not_installable()
        if reason:
            c.addWidget(label(reason, "faint", wrap=True))
        channel = QComboBox()
        for key, text in UPDATE_CHANNELS:
            channel.addItem(text, key)
        keys = [k for k, _ in UPDATE_CHANNELS]
        channel.setCurrentIndex(keys.index(cfg.update_channel) if cfg.update_channel in keys else 0)
        channel.currentIndexChanged.connect(lambda _i: self._set("update_channel", channel.currentData()))
        c.addWidget(channel)
        auto = QCheckBox("Look for updates when the app opens")
        auto.setChecked(cfg.update_check)
        auto.toggled.connect(lambda on: self._set("update_check", on))
        c.addWidget(auto)
        row = QHBoxLayout()
        self.update_button = button("Check for updates", None, self.check_updates)
        row.addWidget(self.update_button)
        row.addStretch(1)
        c.addLayout(row)
        return card

    def check_updates(self) -> None:
        btn = self.update_button
        btn.setEnabled(False)
        btn.setText("Checking…")

        def reset() -> None:
            try:
                btn.setEnabled(True)
                btn.setText("Check for updates")
            except RuntimeError:
                pass

        self.focus_target = btn
        self.app.check_updates(manual=True, finished=reset)

    # -- Steam library --

    def _steam_card(self) -> Card:
        m, cfg = self.m, self.app.cfg
        card = Card()
        c = QVBoxLayout(card)
        c.setContentsMargins(m.px(24), m.px(20), m.px(24), m.px(20))
        c.setSpacing(m.px(8))
        head = QHBoxLayout()
        head.addWidget(label("Steam library", "h2"))
        head.addStretch(1)
        c.addLayout(head)
        c.addWidget(
            label(
                "romm-sync adds itself and every synced game to Steam, with artwork from RomM, and "
                "keeps them up to date. Games started there sync before and after you play. "
                "Shortcuts you made with romm-sync launch options are taken over; others are left alone.",
                "muted",
                wrap=True,
            )
        )

        grid = QGridLayout()
        grid.setHorizontalSpacing(m.px(12))
        grid.setVerticalSpacing(m.px(8))
        egl = games.eglantine_program(cfg)
        grid.addWidget(label("Eglantine program", "h3"), 0, 0)
        grid.addWidget(
            label(str(egl) if egl else "Not found: choose the Eglantine AppImage (the program file, not a folder).",
                  "mono" if egl else "faint", wrap=True),
            0,
            1,
        )
        egl_buttons = QHBoxLayout()
        egl_buttons.addWidget(button("Choose…", None, self._choose_eglantine))
        egl_buttons.addStretch(1)
        grid.addLayout(egl_buttons, 0, 2)
        grid.addWidget(label("Switch game folders", "h3"), 1, 0)
        dirs = (
            "\n".join(cfg.rom_dirs)
            if cfg.rom_dirs
            else "None yet: add the folder with your .nsp / .xci files. Eglantine games need it."
        )
        grid.addWidget(label(dirs, "mono" if cfg.rom_dirs else "faint", wrap=True), 1, 1)
        folder_buttons = QHBoxLayout()
        folder_buttons.addWidget(button("Add folder…", None, self._add_rom_dir))
        if cfg.rom_dirs:
            folder_buttons.addWidget(button("Clear", "ghost", self._clear_rom_dirs))
        folder_buttons.addStretch(1)
        grid.addLayout(folder_buttons, 1, 2)
        grid.setColumnStretch(1, 1)
        c.addLayout(grid)

        self.steam_summary = label("Checking…", "muted", wrap=True)
        c.addWidget(self.steam_summary)
        self.steam_problems = label("", "faint", wrap=True)
        self.steam_problems.hide()
        c.addWidget(self.steam_problems)

        locked = steam.in_game_mode() and steam.steam_running()
        if locked:
            c.addWidget(label("Steam restarts for this, which it cannot do inside Game Mode: "
                              "update the library from Desktop Mode.", "faint", wrap=True))
        row = QHBoxLayout()
        self.steam_button = button("Update Steam library", "primary", self.update_steam)
        self.steam_button.setEnabled(not locked)
        row.addWidget(self.steam_button)
        row.addStretch(1)
        c.addLayout(row)
        run_async(self._steam_plan, self._show_steam_plan, lambda e: self.steam_summary.setText(str(e)),
                  context=self)
        return card

    def _steam_plan(self):
        root = steam.read_shortcuts()
        if root is None:
            return None
        return shortcuts.plan(self.app.cfg, root, self_command()), steam.is_added()

    def _show_steam_plan(self, result) -> None:
        if result is None:
            self.steam_summary.setText("Steam was not found. Start Steam once and sign in.")
            self.steam_button.setEnabled(False)
            return
        items, app_added = result
        n = shortcuts.summary(items)
        parts = []
        if not app_added:
            parts.append("romm-sync itself will be added")
        for key, text in ((shortcuts.ADD, "to add"), (shortcuts.UPDATE, "to update"),
                          (shortcuts.REMOVE, "to remove"), (shortcuts.KEEP, "up to date")):
            if n[key]:
                parts.append(f"{n[key]} {'game' if n[key] == 1 else 'games'} {text}")
        self.steam_summary.setText(" · ".join(parts) if parts else "No games yet.")
        problems = [f"{p.name}: {p.problem}" for p in items if p.problem]
        if problems:
            problems.append("A game you only sync on this device: open it and choose Sync only.")
        self.steam_problems.setText("\n".join(problems))
        self.steam_problems.setVisible(bool(problems))

    def _choose_eglantine(self) -> None:
        start = str(Path.home() / "Applications")
        path, _ = QFileDialog.getOpenFileName(self, "Choose the Eglantine program (AppImage)", start)
        if path:
            self._set("eglantine_exe", path)
            self.app.go("settings")

    def _add_rom_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose a folder with Switch game files", str(Path.home()))
        if path and path not in self.app.cfg.rom_dirs:
            self.app.cfg.rom_dirs.append(path)
            self.app.cfg.save()
            self.app.go("settings")

    def _clear_rom_dirs(self) -> None:
        self.app.cfg.rom_dirs = []
        self.app.cfg.save()
        self.app.go("settings")

    def update_steam(self) -> None:
        self.focus_target = self.steam_button
        if steam.user_config_dir() is None:
            self.app.toast("Steam was not found. Start Steam once and sign in, then try again.")
            return
        if steam.steam_running():
            self.app.confirm(
                "Restart Steam?",
                "Steam only reads its library when it starts, so romm-sync closes Steam, updates "
                "the library, and starts Steam again. Close any running game first.",
                "Restart Steam and update",
                self._do_update_steam,
            )
        else:
            self._do_update_steam()

    def _do_update_steam(self) -> None:
        from romm_sync.gui import steam_library

        app, btn, cfg = self.app, self.steam_button, self.app.cfg
        client = app.client
        btn.setEnabled(False)
        btn.setText("Getting artwork…")

        def finish(text: str, ms: int = 5000) -> None:
            app.toast(text, ms)
            try:
                btn.setText("Update Steam library")
                btn.setEnabled(True)
                run_async(self._steam_plan, self._show_steam_plan, lambda _e: None, context=self)
            except RuntimeError:  # the page was rebuilt meanwhile
                pass

        def failed(e) -> None:
            finish(str(e) if isinstance(e, steam.SteamError) else f"Could not update Steam: {e}", 7000)

        def fetched(media_by_game) -> None:
            game_art = steam_library.compose(cfg, media_by_game)
            app_art = steam_library.app_images()
            try:
                btn.setText("Updating Steam…")
            except RuntimeError:
                pass
            run_async(lambda: steam_library.apply(cfg, self_command(), game_art, app_art), done, failed)

        def done(items) -> None:
            n = shortcuts.summary(items)
            changed = n[shortcuts.ADD] + n[shortcuts.UPDATE] + n[shortcuts.REMOVE]
            skipped = n[shortcuts.SKIP]
            text = "Steam library updated." if changed or n[shortcuts.KEEP] else "Steam library checked."
            if skipped:
                text += f" {skipped} {'game' if skipped == 1 else 'games'} could not be added (see Settings)."
            finish(text)

        run_async(lambda: steam_library.fetch_media(client, cfg), fetched, failed)

    def _choices(self, values, current, key, names=None) -> QComboBox:
        box = QComboBox()
        box.setMinimumWidth(self.m.px(120))
        if current not in values:
            values = sorted(set(values) | {current}, key=lambda v: (v == 0, v))
        for val in values:
            box.addItem((names or {}).get(val, str(val)), val)
        box.setCurrentIndex(values.index(current))
        box.currentIndexChanged.connect(lambda _i: self._set(key, box.currentData()))
        return box

    def _set(self, key: str, value) -> None:
        setattr(self.app.cfg, key, value)
        self.app.cfg.save()

    def sign_out(self) -> None:
        self.app.confirm(
            "Sign out?",
            "The token is deleted from this device. Mappings and saves stay. Revoke the token in RomM too.",
            "Sign out",
            self.app.signed_out,
        )


# -- overlay pages ----------------------------------------------------------------


class ConfirmPage(Page):
    hints = [("A", "Select"), ("B", "Cancel")]

    def __init__(self, app):
        super().__init__(app)
        self.root = QVBoxLayout(self)

    def ask(self, title: str, text: str, ok_text: str, on_ok: Callable, return_to: str) -> None:
        m = self.m
        clear_layout(self.root)
        self.return_to = return_to
        self.root.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        card = Card()
        card.setFixedWidth(m.px(560))
        v = QVBoxLayout(card)
        v.setContentsMargins(m.px(32), m.px(28), m.px(32), m.px(28))
        v.setSpacing(m.px(10))
        v.addWidget(label(title, "h2", wrap=True))
        v.addWidget(label(text, "muted", wrap=True))
        v.addSpacing(m.px(8))
        actions = QHBoxLayout()
        cancel = button("Cancel", None, self.back)
        ok = button(ok_text, "primary", lambda: (self.app._show_page(self.return_to), on_ok()))
        actions.addStretch(1)
        actions.addWidget(cancel)
        actions.addWidget(ok)
        v.addLayout(actions)
        row.addWidget(card)
        row.addStretch(1)
        self.root.addLayout(row)
        self.root.addStretch(1)
        self.focus_target = cancel

    def first_focus(self):
        return getattr(self, "focus_target", None)

    def back(self) -> bool:
        self.app._show_page(self.return_to)
        return True


class _Progress(QObject):
    changed = Signal(int, int)


class UpdatePage(Page):
    hints = [("A", "Select"), ("B", "Later")]

    def __init__(self, app):
        super().__init__(app)
        self.root = QVBoxLayout(self)
        self.busy = False
        self.signals = _Progress()
        self.signals.changed.connect(self._progress)

    def offer(self, release: "update.Release", return_to: str) -> None:
        m = self.m
        self.release, self.return_to, self.busy = release, return_to, False
        clear_layout(self.root)
        self.root.setContentsMargins(m.px(36), m.px(28), m.px(36), m.px(20))
        self.root.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        card = Card()
        card.setFixedWidth(m.px(680))
        v = QVBoxLayout(card)
        v.setContentsMargins(m.px(32), m.px(28), m.px(32), m.px(28))
        v.setSpacing(m.px(10))
        head = QHBoxLayout()
        head.addWidget(label(f"romm-sync {release.version} is available", "h2", wrap=True), 1)
        if release.prerelease:
            head.addWidget(Pill("changed", "Pre-release"))
        v.addLayout(head)
        v.addWidget(label(f"You have {__version__}. Your settings, games and saves stay as they are.", "muted",
                          wrap=True))
        if release.notes.strip():
            notes = label("", None, wrap=True)
            notes.setTextFormat(Qt.TextFormat.MarkdownText)
            notes.setText(release.notes.strip()[:4000])
            notes.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            notes.setStyleSheet(f"color: {theme.MUTED};")
            box = QWidget()
            nb = QVBoxLayout(box)
            nb.setContentsMargins(0, 0, m.px(8), 0)
            nb.addWidget(notes)
            nb.addStretch(1)
            area = scroll(box)
            area.setMaximumHeight(m.px(260))
            v.addWidget(area)
        self.status = label("", "muted", wrap=True)
        self.status.hide()
        v.addWidget(self.status)
        v.addSpacing(m.px(8))
        actions = QHBoxLayout()
        self.later = button("Later", None, self.back)
        self.skip = button("Skip this version", "ghost", self._skip)
        actions.addWidget(self.skip)
        actions.addStretch(1)
        actions.addWidget(self.later)
        reason = update.why_not_installable()
        if reason:
            self.status.setText(reason + " Download the new AppImage from the release page.")
            self.status.show()
            self.now = None
            self.focus_target = self.later
        else:
            self.now = button("Update and restart", "primary", self._install)
            actions.addWidget(self.now)
            self.focus_target = self.now
        v.addLayout(actions)
        row.addWidget(card)
        row.addStretch(1)
        self.root.addLayout(row)
        self.root.addStretch(1)

    def first_focus(self):
        return getattr(self, "focus_target", None)

    def back(self) -> bool:
        if self.busy:
            return True
        self.app._show_page(self.return_to)
        return True

    def _skip(self) -> None:
        self.app.cfg.update_skipped = self.release.version
        self.app.cfg.save()
        self.back()

    def _progress(self, done: int, total: int) -> None:
        mb = 1024 * 1024
        if total:
            self.status.setText(f"Downloading… {done // mb} of {total // mb} MB")
        else:
            self.status.setText(f"Downloading… {done // mb} MB")

    def _install(self) -> None:
        self.busy = True
        for b in (self.now, self.later, self.skip):
            b.setEnabled(False)
        self.status.setText("Downloading…")
        self.status.show()
        release, signals = self.release, self.signals

        def failed(e) -> None:
            self.busy = False
            for b in (self.now, self.later, self.skip):
                b.setEnabled(True)
            self.status.setText(f"The update did not work: {e}")
            self.later.setFocus()

        run_async(
            lambda: update.install(release, progress=signals.changed.emit),
            self._installed,
            failed,
            context=self,
        )

    def _installed(self, target) -> None:
        self.status.setText("Updated. Restarting…")
        try:
            update.relaunch(target, ["gui"])
        except OSError as e:
            self.busy = False
            self.status.setText(f"Updated. Open romm-sync again to use {self.release.version} ({e}).")
            self.later.setEnabled(True)
            self.later.setText("Close")
            return
        QTimer.singleShot(300, QGuiApplication.instance().quit)


class ConflictPage(Page):
    hints = [("A", "Choose"), ("B", "Decide later")]

    def __init__(self, app):
        super().__init__(app)
        self.root = QVBoxLayout(self)
        self.view: Optional[ConflictView] = None

    def ask(self, conflict, on_choice: Callable[[str], None]) -> None:
        clear_layout(self.root)
        self.on_choice = on_choice
        self.view = ConflictView(conflict, self.m)
        self.view.chosen.connect(self._chosen)
        self.root.addWidget(self.view)

    def _chosen(self, choice: str) -> None:
        cb, self.on_choice = self.on_choice, None
        if cb:
            cb(choice)

    def first_focus(self):
        if self.view:
            return self.view.server if self.view.conflict.newer == "server" else self.view.local
        return None

    def back(self) -> bool:
        self._chosen("skip")
        return True


# -- main window -------------------------------------------------------------------


class MainWindow(QWidget):
    TABS = ["library", "add", "settings"]

    def __init__(self, m: theme.Metrics):
        super().__init__()
        self.m = m
        self.cfg = Config.load()
        self.client: Optional[RommClient] = None
        self.resolver = AskingResolver(self)
        self.resolver.ask.connect(self._ask_conflict)
        self.setObjectName("Root")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setWindowTitle("romm-sync")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        body = QHBoxLayout()
        body.setSpacing(0)
        outer.addLayout(body, 1)

        self.rail = QWidget()
        self.rail.setObjectName("Rail")
        self.rail.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.rail.setFixedWidth(m.px(232))
        r = QVBoxLayout(self.rail)
        r.setContentsMargins(m.px(16), m.px(26), m.px(16), m.px(20))
        r.setSpacing(m.px(6))
        brand = label("romm-sync", "h2")
        brand.setContentsMargins(m.px(8), 0, 0, m.px(18))
        r.addWidget(brand)
        self.nav = {}
        for key, text in (("library", "Games"), ("add", "Add a game"), ("settings", "Settings")):
            b = button(text, "nav", lambda _=False, k=key: self.go(k))
            b.setCheckable(True)
            r.addWidget(b)
            self.nav[key] = b
        r.addStretch(1)
        self.conn = label("", "faint", wrap=True)
        self.conn.setContentsMargins(m.px(8), 0, 0, 0)
        r.addWidget(self.conn)
        body.addWidget(self.rail)

        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        self.pages: dict[str, Page] = {
            "signin": SignInPage(self),
            "library": LibraryPage(self),
            "game": GamePage(self),
            "add": AddPage(self),
            "settings": SettingsPage(self),
            "confirm": ConfirmPage(self),
            "conflict": ConflictPage(self),
            "update": UpdatePage(self),
        }
        for p in self.pages.values():
            self.stack.addWidget(p)

        self.hintbar = HintBar(m)
        outer.addWidget(self.hintbar)
        self.toast_label = label("", None, wrap=True)
        self.toast_label.setParent(self)
        self.toast_label.setStyleSheet(
            f"background: {theme.RAISED}; border: 1px solid {theme.BORDER}; border-radius: {m.px(12)}px;"
            f" padding: {m.px(12)}px {m.px(18)}px;"
        )
        self.toast_label.hide()

        if self.cfg.server_url and cfgmod.load_token():
            self.signed_in(initial=True)
        else:
            self.rail.hide()
            self.go("signin")
        if self.cfg.update_check and update.running_appimage() is not None:
            QTimer.singleShot(1500, self.check_updates)

    # -- updates --

    def check_updates(self, manual: bool = False, finished: Optional[Callable] = None) -> None:
        channel = self.cfg.update_channel

        def found(release) -> None:
            if finished:
                finished()
            if release is None:
                if manual:
                    self.toast(f"romm-sync {__version__} is the newest version.")
                return
            if not manual and release.version == self.cfg.update_skipped:
                return
            current = self.current_key()
            if not manual and current in ("confirm", "conflict", "update"):
                self.toast(f"romm-sync {release.version} is available: Settings → Updates.")
                return
            self.pages["update"].offer(release, current)
            self._show_page("update")

        def failed(e) -> None:
            if finished:
                finished()
            log.info("update check failed: %s", e)
            if manual:
                self.toast(f"Could not check for updates: {e}", 6000)

        run_async(lambda: update.available(channel), found, failed, context=self)

    # -- navigation --

    def go(self, key: str) -> None:
        """Open a page fresh (rebuilt)."""
        self.pages[key].shown()
        self._show_page(key)

    def open_game(self, mapping: Mapping) -> None:
        self.pages["game"].show_mapping(mapping)
        self._show_page("game")

    def _show_page(self, key: str) -> None:
        """Show a page as it is (no rebuild)."""
        page = self.pages[key]
        self.stack.setCurrentWidget(page)
        fade_in(page, 160)
        tab = "library" if key == "game" else key
        for k, b in self.nav.items():
            b.setChecked(k == tab)
        self.hintbar.set_hints(page.hints)
        target = page.first_focus()
        if target is not None:
            QTimer.singleShot(0, target.setFocus)

    def current_key(self) -> str:
        return next(k for k, p in self.pages.items() if p is self.stack.currentWidget())

    def confirm(self, title, text, ok_text, on_ok) -> None:
        self.pages["confirm"].ask(title, text, ok_text, on_ok, self.current_key())
        self._show_page("confirm")

    def toast(self, text: str, ms: int = 4000) -> None:
        self.toast_label.setText(text)
        self.toast_label.adjustSize()
        w = min(self.width() - self.m.px(80), max(self.toast_label.width(), self.m.px(320)))
        self.toast_label.setFixedWidth(w)
        self.toast_label.adjustSize()
        self.toast_label.move((self.width() - w) // 2, self.height() - self.toast_label.height() - self.m.px(70))
        self.toast_label.show()
        self.toast_label.raise_()
        QTimer.singleShot(ms, self.toast_label.hide)

    def keyPressEvent(self, e):  # noqa: N802
        key = e.key()
        page = self.stack.currentWidget()
        if key == Qt.Key.Key_Escape:
            if isinstance(page, Page) and page.back():
                return
            if page is not self.pages["library"] and self.rail.isVisible():
                self.go("library")
            return
        if key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown) and self.rail.isVisible():
            current = next((k for k in self.TABS if self.nav[k].isChecked()), "library")
            i = self.TABS.index(current) + (1 if key == Qt.Key.Key_PageDown else -1)
            self.go(self.TABS[i % len(self.TABS)])
            return
        super().keyPressEvent(e)

    # -- account --

    def signed_in(self, initial: bool = False) -> None:
        self.cfg = Config.load()
        token = cfgmod.load_token()
        self.client = RommClient(self.cfg.server_url, token, verify_tls=self.cfg.verify_tls, ca_file=self.cfg.ca_file)
        self.rail.show()
        host = self.cfg.server_url.split("://", 1)[-1]
        self.conn.setText(f"● {host}\n{self.cfg.device_name}")
        self.conn.setStyleSheet(f"color: {theme.MUTED};")
        self._fill_missing_covers()
        self.go("library")
        if not initial:
            self.toast("This device is paired with RomM.")

    def signed_out(self) -> None:
        auth.logout(self.cfg)
        self.client = None
        self.rail.hide()
        self.go("signin")

    def _fill_missing_covers(self) -> None:
        """Look up each game's cover, background art and logo in RomM, once."""
        missing = [mp for mp in self.cfg.mappings if not mp.media_checked]
        if not missing or not self.client:
            return
        client = self.client

        def fetch():
            out = {}
            for rom_id in sorted({mp.rom_id for mp in missing}):
                try:
                    out[rom_id] = client.get_rom(rom_id)
                except (ApiError, OfflineError) as e:
                    log.info("could not look up the media of game %s: %s", rom_id, e)
            # Fetch the background pictures too, so the syncing screen has them at once.
            for rom in out.values():
                path = media.backdrop(rom)
                if path and not cached_cover(path):
                    try:
                        store_cover(path, client.fetch_asset(path))
                    except (ApiError, OfflineError, ValueError):
                        pass
            return out

        def apply(roms):
            changed = False
            for mp in self.cfg.mappings:
                rom = roms.get(mp.rom_id)
                if not rom or mp.media_checked:
                    continue
                mp.cover = mp.cover or media.cover(rom)
                mp.backdrop = media.backdrop(rom)
                mp.logo = media.logo(rom)
                mp.media_checked = True
                changed = True
            if changed:
                self.cfg.save()
                if self.current_key() == "library":
                    self.pages["library"].rebuild()
                shown = self.pages["game"].mapping
                if self.current_key() == "game" and shown is not None:
                    fresh = self.cfg.get(shown.id)
                    if fresh is not None:
                        self.pages["game"].backdrop.load(self.client, fresh.backdrop, fresh.cover)

        run_async(fetch, apply, lambda _e: None, context=self)

    # -- mappings & sync --

    def add_mapping(self, mp: Mapping, on_error: Optional[Callable[[str], None]] = None) -> bool:
        try:
            self.cfg.add(mp)
        except ValueError as e:
            (on_error or self.toast)(str(e))
            return False
        self.cfg.save()
        self.toast(f"Added {mp.rom_name or mp.title}. Update the Steam library in Settings to add it to Steam.")
        self._fill_missing_covers()
        return True

    def sync_mappings(self, mappings: list[Mapping], done: Callable[[list[SyncResult]], None]) -> None:
        if not self.client:
            return
        engine = SyncEngine(self.cfg, self.client)

        def work():
            return [engine.sync(mp, resolver=self.resolver) for mp in mappings]

        def finished(results):
            bad = [r for r in results if not r.ok]
            if bad:
                self.toast("; ".join(f"{r.mapping_id}: {r.message}" for r in bad), 7000)
            elif len(results) == 1:
                self.toast(results[0].message)
            else:
                self.toast(f"{len(results)} games synced")
            done(results)

        run_async(work, finished, lambda e: (self.toast(error_text(e)), done([])), context=self)

    def _ask_conflict(self, conflict) -> None:
        back_to = self.current_key()

        def chosen(choice):
            self._show_page(back_to)
            self.resolver.answer(choice)

        self.pages["conflict"].ask(conflict, chosen)
        self._show_page("conflict")


def main(argv: Optional[list[str]] = None) -> int:
    if not has_display():
        print("romm-sync: no display; use the command line (romm-sync --help)", file=sys.stderr)
        return 2
    big = theme.is_big_mode() or "--big" in (argv or sys.argv[1:])
    app, m = ensure_app(big)
    win = MainWindow(m)
    if big:
        win.showFullScreen()
    else:
        win.resize(m.px(1180), m.px(760))
        win.show()
    return app.exec()
