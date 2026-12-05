"""Bring the game's window to the front on KDE Plasma.

When a game starts through romm-sync, the syncing window is the one Steam's
launch made active. It hides when the game starts, KWin gives focus back to
Steam (Big Picture), and the game's window, which opens moments later from a
process the user did not interact with, is kept behind Big Picture by KWin's
focus stealing prevention. The game runs, but out of sight.

While the game starts, a short KWin script activates the first new normal
window that is not Steam's or romm-sync's, then stops. It is unloaded when the
game exits, and it gives up by itself after two minutes.

After the game, romm-sync's own window is shown again only when the player
must decide something (a conflict, a failed upload). KWin would keep that
window behind Big Picture too, so a second script activates it by its pid.

Only on KDE; other desktops, and Gamescope (Game Mode), are left alone.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Optional

log = logging.getLogger("romm_sync")

TIMEOUT_MS = 120_000
DBUS_TIMEOUT_MS = 2_000  # KWin answers at once; never let a stuck bus hold up the exit
IGNORED_CLASSES = ["steam", "steamwebhelper", "romm-sync", "plasmashell", "krunner", "org.kde.plasmashell"]

SCRIPT = """
(function () {
    var started = Date.now();
    var ownPid = %(pid)d;
    var ignored = %(ignored)s;
    var done = false;
    function activate(w) {
        if ("activeWindow" in workspace) { workspace.activeWindow = w; }  // KWin 6
        else { workspace.activeClient = w; }                              // KWin 5
    }
    function consider(w) {
        if (done || !w) { return; }
        if (Date.now() - started > %(timeout)d) { done = true; return; }
        if (!w.normalWindow || w.skipTaskbar || w.pid === ownPid) { return; }
        var cls = String(w.resourceClass || "").toLowerCase();
        if (ignored.indexOf(cls) >= 0) { return; }
        done = true;
        activate(w);
    }
    if (workspace.windowAdded) { workspace.windowAdded.connect(consider); }
    else { workspace.clientAdded.connect(consider); }
})();
"""


RAISE_OWN = """
(function () {
    var ownPid = %(pid)d;
    function own(w) { return w && w.normalWindow && w.pid === ownPid; }
    function activate(w) {
        if ("activeWindow" in workspace) { workspace.activeWindow = w; }  // KWin 6
        else { workspace.activeClient = w; }                              // KWin 5
    }
    var list = workspace.windowList ? workspace.windowList() : workspace.clientList();
    for (var i = 0; i < list.length; i++) {
        if (own(list[i])) { activate(list[i]); return; }
    }
    var started = Date.now();
    function added(w) {
        if (Date.now() - started > 5000) { return; }
        if (own(w)) { activate(w); }
    }
    if (workspace.windowAdded) { workspace.windowAdded.connect(added); }
    else { workspace.clientAdded.connect(added); }
})();
"""


def is_kde() -> bool:
    desktops = os.environ.get("XDG_CURRENT_DESKTOP", "").upper().split(":")
    return "KDE" in desktops and not os.environ.get("ROMM_SYNC_NO_KWIN")


class FocusHelper:
    """Load the script when the game starts; unload it when the game exits."""

    def __init__(self) -> None:
        self.name = f"romm-sync-focus-{os.getpid()}"
        self.own_name = f"romm-sync-raise-{os.getpid()}"
        self.path: Optional[Path] = None
        self.loaded = False
        self.own_path: Optional[Path] = None

    def _scripting(self):
        from PySide6.QtDBus import QDBusConnection, QDBusInterface

        bus = QDBusConnection.sessionBus()
        if not bus.isConnected():
            return None, None
        iface = QDBusInterface("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", bus)
        iface.setTimeout(DBUS_TIMEOUT_MS)
        return (iface if iface.isValid() else None), bus

    def _load(self, name: str, source: str) -> Optional[Path]:
        """Load and run a KWin script; its file, or None when it did not run."""
        from PySide6.QtDBus import QDBusInterface, QDBusMessage

        iface, bus = self._scripting()
        if iface is None:
            log.info("KWin scripting is not available")
            return None
        folder = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir())
        path = folder / f"{name}.js"
        path.write_text(source)
        iface.call("unloadScript", name)  # a leftover from a killed run
        reply = iface.call("loadScript", str(path), name)
        if reply.type() == QDBusMessage.MessageType.ErrorMessage or not reply.arguments():
            log.info("KWin did not load %s: %s", name, reply.errorMessage())
            path.unlink(missing_ok=True)
            return None
        script_id = int(reply.arguments()[0])
        if script_id >= 0:
            # The script object's path differs between KWin 6 and KWin 5.
            for obj in (f"/Scripting/Script{script_id}", f"/{script_id}"):
                script = QDBusInterface("org.kde.KWin", obj, "org.kde.kwin.Script", bus)
                script.setTimeout(DBUS_TIMEOUT_MS)
                if script.isValid():
                    script.call("run")
                    log.info("KWin script %s running (%s)", name, obj)
                    return path
        log.info("KWin loaded %s but it could not be started", name)
        self._unload(name, path)
        return None

    def _unload(self, name: str, path: Optional[Path]) -> None:
        try:
            iface, _bus = self._scripting()
            if iface is not None:
                iface.call("unloadScript", name)
        except Exception:
            log.debug("could not unload the KWin script %s", name, exc_info=True)
        if path is not None:
            try:
                path.unlink()
            except OSError:
                pass

    def start(self) -> bool:
        """Activate the game's window when it opens."""
        if not is_kde():
            return False
        try:
            source = SCRIPT % {"pid": os.getpid(), "ignored": json.dumps(IGNORED_CLASSES),
                               "timeout": TIMEOUT_MS}
            self.path = self._load(self.name, source)
            self.loaded = self.path is not None
            return self.loaded
        except Exception:  # never let this stop a game
            log.warning("could not set up the KWin focus script", exc_info=True)
            return False

    def raise_own(self) -> bool:
        """Activate romm-sync's own window, shown again after the game."""
        if not is_kde():
            return False
        try:
            self._unload(self.own_name, self.own_path)
            self.own_path = self._load(self.own_name, RAISE_OWN % {"pid": os.getpid()})
            return self.own_path is not None
        except Exception:
            log.warning("could not raise the romm-sync window", exc_info=True)
            return False

    def stop(self) -> None:
        if self.loaded or self.path is not None:
            self._unload(self.name, self.path)
        self.loaded = False
        self.path = None
        if self.own_path is not None:
            self._unload(self.own_name, self.own_path)
            self.own_path = None
