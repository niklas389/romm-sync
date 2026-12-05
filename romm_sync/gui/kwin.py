"""Bring the game's window to the front on KDE Plasma.

When a game starts through romm-sync, the syncing window is the one Steam's
launch made active. It hides when the game starts, KWin gives focus back to
Steam (Big Picture), and the game's window, which opens moments later from a
process the user did not interact with, is kept behind Big Picture by KWin's
focus stealing prevention. The game runs, but out of sight.

While the game starts, a short KWin script activates the first new normal
window that is not Steam's or romm-sync's, then stops. It is unloaded when the
game exits, and it gives up by itself after two minutes.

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


def is_kde() -> bool:
    desktops = os.environ.get("XDG_CURRENT_DESKTOP", "").upper().split(":")
    return "KDE" in desktops and not os.environ.get("ROMM_SYNC_NO_KWIN")


class FocusHelper:
    """Load the script when the game starts; unload it when the game exits."""

    def __init__(self) -> None:
        self.name = f"romm-sync-focus-{os.getpid()}"
        self.path: Optional[Path] = None
        self.loaded = False

    def _scripting(self):
        from PySide6.QtDBus import QDBusConnection, QDBusInterface

        bus = QDBusConnection.sessionBus()
        if not bus.isConnected():
            return None, None
        iface = QDBusInterface("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", bus)
        return (iface if iface.isValid() else None), bus

    def start(self) -> bool:
        if not is_kde():
            return False
        try:
            from PySide6.QtDBus import QDBusInterface, QDBusMessage  # noqa: F401

            iface, bus = self._scripting()
            if iface is None:
                log.info("KWin scripting is not available; not raising the game window")
                return False
            folder = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir())
            self.path = folder / f"{self.name}.js"
            self.path.write_text(SCRIPT % {"pid": os.getpid(), "ignored": json.dumps(IGNORED_CLASSES),
                                           "timeout": TIMEOUT_MS})
            iface.call("unloadScript", self.name)  # a leftover from a killed run
            reply = iface.call("loadScript", str(self.path), self.name)
            if reply.type() == QDBusMessage.MessageType.ErrorMessage or not reply.arguments():
                log.info("KWin did not load the focus script: %s", reply.errorMessage())
                return False
            script_id = int(reply.arguments()[0])
            if script_id < 0:
                return False
            self.loaded = True
            # The script object's path differs between KWin 6 and KWin 5.
            for path in (f"/Scripting/Script{script_id}", f"/{script_id}"):
                script = QDBusInterface("org.kde.KWin", path, "org.kde.kwin.Script", bus)
                if script.isValid():
                    script.call("run")
                    log.info("KWin focus script running (%s)", path)
                    return True
            log.info("KWin loaded the focus script but it could not be started")
            return False
        except Exception:  # never let this stop a game
            log.warning("could not set up the KWin focus script", exc_info=True)
            return False

    def stop(self) -> None:
        if self.loaded:
            try:
                iface, _bus = self._scripting()
                if iface is not None:
                    iface.call("unloadScript", self.name)
            except Exception:
                log.debug("could not unload the KWin focus script", exc_info=True)
            self.loaded = False
        if self.path is not None:
            try:
                self.path.unlink()
            except OSError:
                pass
            self.path = None
