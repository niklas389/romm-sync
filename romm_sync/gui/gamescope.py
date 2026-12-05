"""Show the syncing window in Game Mode (gamescope).

gamescope shows only the windows of the game Steam is running. It finds a
window's game from its STEAM_GAME property, or else by walking up the window's
process tree to Steam's `reaper SteamLaunch AppId=<id>`. As a launch wrapper,
romm-sync runs above the reaper, so its window belongs to no game and stays
hidden. Tagging the window with the game's AppId makes gamescope show it.

Only in gamescope, and only on X11 (gamescope's Xwayland), where the property
lives. Never fatal: without it the sync still runs, only out of sight.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import os
import re
from typing import Optional, Sequence

log = logging.getLogger("romm_sync")

_APPID = re.compile(r"^AppId=(\d+)$")
XA_CARDINAL = 6
PROP_MODE_REPLACE = 0


def in_gamescope() -> bool:
    return os.environ.get("XDG_CURRENT_DESKTOP", "").lower() == "gamescope" or bool(
        os.environ.get("GAMESCOPE_WAYLAND_DISPLAY")
    )


def app_id(command: Sequence[str], env: Optional[dict] = None) -> int:
    """The Steam AppId a launch command runs (0 when unknown)."""
    for arg in command:
        m = _APPID.match(arg)
        if m:
            return int(m.group(1)) & 0xFFFFFFFF
    env = os.environ if env is None else env
    for name in ("SteamGameId", "SteamAppId"):
        value = env.get(name, "")
        if value.isdigit() and int(value):
            return int(value) & 0xFFFFFFFF
    return 0


def tag_window(window_id: int, appid: int) -> bool:
    """Set STEAM_GAME on an X11 window. True when it was set."""
    try:
        name = ctypes.util.find_library("X11") or "libX11.so.6"
        x11 = ctypes.CDLL(name)
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XInternAtom.restype = ctypes.c_ulong
        x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        x11.XChangeProperty.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
        ]
        x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        dpy = x11.XOpenDisplay(None)
        if not dpy:
            log.info("gamescope: no X display to tag the window on")
            return False
        try:
            atom = x11.XInternAtom(dpy, b"STEAM_GAME", 0)
            value = (ctypes.c_ulong * 1)(appid)  # Xlib passes 32-bit properties as longs
            x11.XChangeProperty(dpy, window_id, atom, XA_CARDINAL, 32, PROP_MODE_REPLACE,
                                ctypes.cast(value, ctypes.c_void_p), 1)
            x11.XSync(dpy, 0)
        finally:
            x11.XCloseDisplay(dpy)
        return True
    except Exception:
        log.warning("gamescope: could not tag the window", exc_info=True)
        return False


def prepare(widget, command: Sequence[str]) -> None:
    """Before a window is first shown: let gamescope show it with the game."""
    if not in_gamescope():
        return
    from PySide6.QtGui import QGuiApplication

    platform = QGuiApplication.platformName()
    appid = app_id(command)
    if platform != "xcb" or not appid:
        log.info("gamescope: window not tagged (platform %s, AppId %s)", platform, appid or "unknown")
        return
    if tag_window(int(widget.winId()), appid):
        log.info("gamescope: window tagged with AppId %s", appid)
