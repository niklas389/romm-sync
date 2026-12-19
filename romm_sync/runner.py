"""The launch wrapper: sync, run the game, sync again.

Used from Steam launch options:  romm-sync run <mapping> -- %command%

The user interface is pluggable (`WrapperUI`): the command line prints, the GUI
shows the syncing screen and conflict dialog.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import threading
import time
from datetime import datetime, timezone
from typing import Optional, Protocol, Sequence

from romm_sync.config import Mapping
from romm_sync.engine import Conflict, SyncEngine, SyncResult

log = logging.getLogger("romm_sync")

# Steam hands a game the right to come to the front through these variables. Qt
# reads and removes them when romm-sync's window starts, so they are kept here
# (this module is imported before any window exists) and given to the game.
ACTIVATION_VARS = ("XDG_ACTIVATION_TOKEN", "DESKTOP_STARTUP_ID")
_launch_env = {k: os.environ[k] for k in ACTIVATION_VARS if k in os.environ}


def game_environment() -> dict:
    env = dict(os.environ)
    for k, v in _launch_env.items():
        env.setdefault(k, v)
    return env


PRE = "before"
POST = "after"

LAUNCH = "launch"
CANCEL = "cancel"
RETRY = "retry"


class WrapperUI(Protocol):
    def phase(self, phase: str, mappings: Sequence[Mapping]) -> None: ...

    def progress(self, mapping: Mapping, message: str) -> None: ...

    def resolve(self, conflict: Conflict) -> str: ...

    def result(self, mapping: Mapping, result: SyncResult) -> None: ...

    def before_launch(self, results: Sequence[SyncResult]) -> str:
        """LAUNCH, CANCEL or RETRY, after the first sync."""
        ...

    def game_running(self, running: bool) -> None: ...

    def done(self, results: Sequence[SyncResult]) -> None: ...


# When RomM cannot be reached, wait and try again: a handheld that just woke up
# has no network for a few seconds, and playing on would start from an old save
# (before the game) or leave the new one on this device (after it). Seconds
# between tries, per phase; a game start is held up less than its end.
OFFLINE_WAITS = {PRE: (2, 3), POST: (2, 4, 6)}
# Only a failure this quick means "no network yet". A slow one is a server that
# does not answer, and trying again would only keep the player waiting.
QUICK_FAILURE = 5.0
_sleep = time.sleep


def sync_all(
    engine: SyncEngine,
    mappings: Sequence[Mapping],
    ui: WrapperUI,
    phase: str,
    play_session: Optional[dict] = None,
) -> list[SyncResult]:
    ui.phase(phase, mappings)
    results = []
    waits = iter(OFFLINE_WAITS.get(phase, ()))  # shared: one wait for the network, not one per game
    for m in mappings:
        while True:
            started = time.monotonic()
            r = engine.sync(
                m,
                resolver=ui.resolve,
                progress=lambda msg, m=m: ui.progress(m, msg),
                play_session=(
                    dict(play_session, rom_id=m.rom_id, save_slot=m.slot) if play_session else None
                ),
            )
            if r.status != "offline" or time.monotonic() - started > QUICK_FAILURE:
                break
            wait = next(waits, None)
            if wait is None:
                break
            log.info("%s: RomM not reachable %s the game, trying again in %ss", m.id, phase, wait)
            ui.progress(m, "No connection yet, trying again")
            _sleep(wait)
        ui.result(m, r)
        results.append(r)
    return results


_game: Optional[subprocess.Popen] = None
FORWARDED_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def forward_signal(signum, _frame=None) -> None:
    """While the game runs, pass stop signals on to it, so the wrapper lives on to
    upload the save after the game exits. While syncing, finish the sync (it takes
    seconds) rather than leave a half-written save; only Ctrl+C interrupts."""
    if _game is not None and _game.poll() is None:
        try:
            _game.send_signal(signum)
        except ProcessLookupError:
            pass
        return
    if signum == signal.SIGINT:
        raise KeyboardInterrupt
    log.info("signal %s while syncing: finishing the sync first", signum)


def install_signal_forwarding() -> dict:
    """Must run on the main thread (a Python rule). Returns the old handlers."""
    return {sig: signal.signal(sig, forward_signal) for sig in FORWARDED_SIGNALS}


def run_game(command: Sequence[str], ui: WrapperUI) -> tuple[int, datetime, datetime]:
    """Run the game and wait for it."""
    global _game
    start = datetime.now(timezone.utc)
    proc = subprocess.Popen(list(command), env=game_environment())
    _game = proc
    forwarded = {}
    if threading.current_thread() is threading.main_thread():
        forwarded = install_signal_forwarding()
    ui.game_running(True)
    try:
        while True:
            try:
                code = proc.wait()
                break
            except InterruptedError:
                continue
    finally:
        _game = None
        for sig, handler in forwarded.items():
            signal.signal(sig, handler)
        ui.game_running(False)
    return code, start, datetime.now(timezone.utc)


def run_wrapped(
    engine: SyncEngine, mappings: Sequence[Mapping], command: Sequence[str], ui: WrapperUI
) -> int:
    while True:
        before = sync_all(engine, mappings, ui, PRE)
        choice = ui.before_launch(before)
        if choice != RETRY:
            break
    if choice == CANCEL:
        ui.done(before)
        return 1

    t0 = time.monotonic()
    code, start, end = run_game(command, ui)
    played_ms = int((time.monotonic() - t0) * 1000)
    log.info("game exited with %s after %.0fs", code, played_ms / 1000)

    # Play time is only clear when one game was launched.
    play = None
    if len(mappings) == 1 and played_ms > 0:
        play = {
            "start_time": start.isoformat(),
            "end_time": end.isoformat(),
            "duration_ms": played_ms,
        }
    after = sync_all(engine, mappings, ui, POST, play_session=play)
    ui.done(after)
    return code
