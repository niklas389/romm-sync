"""Command line interface. `romm-sync --help` lists the commands."""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import shlex
import sys
from pathlib import Path
from typing import Optional, Sequence

from romm_sync import __version__, archive, auth, paths, presets
from romm_sync import config as cfgmod
from romm_sync.api import ApiError, OfflineError, RommClient
from romm_sync.config import CONFLICT_POLICIES, Config, Mapping, SyncState
from romm_sync.engine import (
    KEEP_BOTH,
    KEEP_LOCAL,
    KEEP_SERVER,
    SKIP,
    Conflict,
    SyncEngine,
    SyncResult,
    list_backups,
    policy_resolver,
    restore_backup,
)
from romm_sync.runner import LAUNCH, run_wrapped

log = logging.getLogger("romm_sync")


class CliError(Exception):
    pass


# -- helpers ------------------------------------------------------------------


def setup_logging(verbose: bool) -> None:
    d = paths.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        d / "romm-sync.log", maxBytes=1_000_000, backupCount=3
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    root = logging.getLogger("romm_sync")
    root.handlers[:] = [handler]
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    if verbose:
        err = logging.StreamHandler(sys.stderr)
        err.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        root.addHandler(err)


def out(msg: str = "") -> None:
    print(msg, file=sys.stderr, flush=True)


def client_for(cfg: Config) -> RommClient:
    token = cfgmod.load_token()
    if not cfg.server_url or not token:
        raise CliError("not signed in: run `romm-sync login --server https://your-romm`")
    return RommClient(cfg.server_url, token, verify_tls=cfg.verify_tls, ca_file=cfg.ca_file)


def interactive() -> bool:
    return sys.stdin.isatty() and sys.stderr.isatty()


def self_command() -> str:
    """How Steam should call romm-sync on this device."""
    appimage = os.environ.get("APPIMAGE")
    if appimage:
        return shlex.quote(appimage)
    launcher = Path(__file__).resolve().parent.parent / "bin" / "romm-sync"
    if launcher.exists():
        return shlex.quote(str(launcher))
    return "romm-sync"


def launch_options(mapping_id: str) -> str:
    return f"{self_command()} run {mapping_id} -- %command%"


def fmt_time(value: Optional[str]) -> str:
    from romm_sync.engine import parse_time

    dt = parse_time(value)
    return dt.astimezone().strftime("%Y-%m-%d %H:%M") if dt else "never"


def ask_conflict(c: Conflict) -> str:
    out()
    out(f"Conflict for {c.mapping.title}: {c.reason}")
    out(f"  This device: saved {c.local_updated_at.astimezone():%Y-%m-%d %H:%M}")
    server_time = c.server_saved_at or c.server_uploaded_at
    if server_time:
        who = f" on {c.server_device}" if c.server_device else ""
        out(f"  RomM:        saved {server_time.astimezone():%Y-%m-%d %H:%M}{who}")
    out("  [l] keep this device's save   [s] take the server's save")
    out("  [b] take the server's save and store this one on RomM too   [n] do nothing now")
    keys = {"l": KEEP_LOCAL, "s": KEEP_SERVER, "b": KEEP_BOTH, "n": SKIP}
    default = "l" if c.newer == KEEP_LOCAL else "s"
    while True:
        try:
            answer = input(f"Choice [{default}]: ").strip().lower() or default
        except EOFError:
            answer = default
        if answer in keys:
            return keys[answer]


class ConsoleUI:
    """Wrapper UI for terminals and for Steam (where nobody reads stderr)."""

    def __init__(self, cfg: Config, policy: Optional[str] = None):
        policy = policy or cfg.conflict_policy
        if policy == "ask" and interactive():
            self.resolve = ask_conflict  # type: ignore[assignment]
        else:
            self.resolve = policy_resolver(policy)  # type: ignore[assignment]

    def phase(self, phase, mappings):
        out(f"romm-sync: syncing {len(mappings)} save(s) {phase} the game")

    def progress(self, mapping, message):
        log.debug("%s: %s", mapping.id, message)

    def result(self, mapping, result: SyncResult):
        out(f"  {mapping.id}: {result.message}")
        if result.backup:
            out(f"    backup: {result.backup}")

    def before_launch(self, results):
        return LAUNCH  # never keep the player from playing

    def game_running(self, running):
        pass

    def done(self, results):
        pass


# -- commands -----------------------------------------------------------------


def cmd_login(a, cfg: Config) -> int:
    if a.insecure:
        cfg.verify_tls = False
    if a.ca_file:
        cfg.ca_file = str(Path(a.ca_file).resolve())
    name = a.name or cfg.device_name or auth.default_device_name()
    server = a.server or cfg.server_url
    if not server:
        raise CliError("give the server address with --server")
    if a.pair_code:
        auth.login_with_pair_code(cfg, server, a.pair_code, name)
    else:
        client = RommClient(server, verify_tls=cfg.verify_tls, ca_file=cfg.ca_file)
        flow = auth.start_device_flow(client, name)
        out("Open this address on a device where you are signed in to RomM:")
        out(f"  {flow.verification_url_complete}")
        out(f"and confirm the code {flow.user_code}. Waiting…")
        token = auth.poll_device_flow(flow)
        auth.finish_login(cfg, server, token["access_token"], token.get("device_id"), name)
    out(f"Signed in. This device is {cfg.device_name!r} ({cfg.device_id}).")
    return 0


def cmd_logout(a, cfg: Config) -> int:
    auth.logout(cfg)
    out("Signed out. The token is deleted from this device; revoke it in RomM too.")
    return 0


def cmd_status(a, cfg: Config) -> int:
    state = SyncState()
    print(f"Server:  {cfg.server_url or '(not set)'}")
    print(f"Device:  {cfg.device_name or '-'} {cfg.device_id or '(not signed in)'}")
    print(f"Conflict policy without a window: {cfg.conflict_policy}")
    print()
    if not cfg.mappings:
        print("No mappings yet. Try `romm-sync suggest` or `romm-sync map add`.")
        return 0
    for m in cfg.mappings:
        st = state.get(m.id)
        local = archive.scan(m.folder, m.exclude)
        changed = ""
        if local and st.get("hash") and st["hash"] != local.content_hash:
            changed = " (changed since last sync)"
        print(f"{m.id}{'' if m.enabled else ' [disabled]'}")
        print(f"  game:   {m.rom_name or m.name} (ROM {m.rom_id}), slot {m.slot!r}")
        print(f"  folder: {m.path}{'' if local else ' (no save yet)'}{changed}")
        print(
            f"  last:   {st.get('last_status', 'never synced')} {fmt_time(st.get('last_attempt'))}"
            f" - {st.get('last_message', '')}"
        )
    return 0


def cmd_search(a, cfg: Config) -> int:
    client = client_for(cfg)
    for rom in client.search_roms(a.term, limit=a.limit):
        print(
            f"{rom['id']:>7}  {rom.get('name') or rom.get('fs_name')}"
            f"  [{rom.get('platform_display_name') or rom.get('platform_slug')}]  {rom.get('fs_name')}"
        )
    return 0


def _rom_info(client: RommClient, rom_id: int) -> dict:
    roms = client.get_roms([rom_id])
    if not roms:
        raise CliError(f"RomM has no ROM with id {rom_id} that you can see")
    return roms[0]


def cmd_map_add(a, cfg: Config) -> int:
    preset = presets.PRESETS.get(a.preset) if a.preset else None
    if a.preset and not preset:
        raise CliError(f"unknown preset {a.preset!r}; known: {', '.join(presets.PRESETS)}")
    path = a.path or (preset.default_path() if preset else None)
    if not path:
        raise CliError("give the save folder with --path")
    emulator = a.emulator or (preset.emulator if preset else None)
    slot = a.slot or (preset.slot if preset else emulator)
    if not emulator or not slot:
        raise CliError("give --emulator (and optionally --slot), or use --preset")
    client = client_for(cfg)
    rom = _rom_info(client, a.rom)
    title = rom.get("name") or rom.get("fs_name") or str(a.rom)
    mapping = Mapping(
        id=a.id or cfg.unique_id(f"{title}-{slot}"),
        rom_id=a.rom,
        slot=slot,
        path=path,
        emulator=emulator,
        name=a.name or (preset.name if preset else f"{title} ({emulator})"),
        rom_name=title,
        platform=rom.get("platform_slug") or "",
        exclude=list(preset.exclude if preset else ()) + (a.exclude or []),
        cover=rom.get("path_cover_large") or rom.get("path_cover_small") or "",
    )
    try:
        cfg.add(mapping, replace=a.replace)
    except ValueError as e:
        raise CliError(str(e)) from None
    cfg.save()
    out(f"Added {mapping.id}: {title} <-> {path} (slot {slot!r})")
    if not mapping.folder.is_dir():
        out("  The folder does not exist yet; the first sync will create it from RomM.")
    out(f"  Steam launch options: {launch_options(mapping.id)}")
    return 0


def cmd_map_list(a, cfg: Config) -> int:
    for m in cfg.mappings:
        print(f"{m.id}\tROM {m.rom_id}\tslot={m.slot}\temulator={m.emulator}\t{m.path}")
    return 0


def cmd_map_remove(a, cfg: Config) -> int:
    m = cfg.get(a.id)
    if not m:
        raise CliError(f"no mapping {a.id!r}")
    cfg.mappings.remove(m)
    cfg.save()
    out(f"Removed {a.id}. Saves on RomM and on disk are unchanged.")
    return 0


def cmd_map_enable(a, cfg: Config, enabled: bool) -> int:
    m = cfg.get(a.id)
    if not m:
        raise CliError(f"no mapping {a.id!r}")
    m.enabled = enabled
    cfg.save()
    return 0


def cmd_launch_options(a, cfg: Config) -> int:
    if a.id != "@eglantine" and not a.id.startswith("@") and not cfg.get(a.id):
        raise CliError(f"no mapping {a.id!r}")
    print(launch_options(a.id))
    return 0


def suggest_eglantine(client: RommClient, cfg: Config) -> list[tuple[presets.FoundSave, list[dict]]]:
    known = {str(m.folder.resolve()) for m in cfg.mappings}
    results = []
    for found in presets.find_eglantine_saves():
        if str(found.path.resolve()) in known:
            continue
        roms = [
            r
            for r in client.search_roms(found.title_id, limit=10)
            if presets.rom_matches_title_id(r, found.title_id)
        ]
        results.append((found, roms))
    return results


def cmd_suggest(a, cfg: Config) -> int:
    client = client_for(cfg)
    roots = presets.eglantine_roots()
    if not roots:
        out("No Eglantine save folders found.")
        return 0
    added = 0
    for found, roms in suggest_eglantine(client, cfg):
        label = f"{found.title_id} ({found.tilde_path})"
        if found.legacy_profile:
            label += "\n  note: old all-zero profile (from Yuzu); check that Eglantine loads this save"
        if len(roms) == 1:
            rom = roms[0]
            title = rom.get("name") or rom.get("fs_name")
            mid = cfg.unique_id(f"{title}-eglantine")
            print(f"{label}\n  -> ROM {rom['id']} {title}  [id: {mid}]")
            if a.apply:
                cfg.add(
                    Mapping(
                        id=mid,
                        rom_id=rom["id"],
                        slot=presets.EGLANTINE,
                        path=found.tilde_path,
                        emulator=presets.EGLANTINE,
                        name=f"{title} (Eglantine)",
                        rom_name=title,
                        platform=rom.get("platform_slug") or "",
                        cover=rom.get("path_cover_large") or rom.get("path_cover_small") or "",
                    )
                )
                added += 1
        elif roms:
            print(f"{label}\n  several ROMs match; add one with `map add`:")
            for r in roms:
                print(f"     {r['id']}  {r.get('name')}  {r.get('fs_name')}")
        else:
            print(f"{label}\n  no ROM in RomM has this title ID in its file name; use `search`.")
    if a.apply:
        cfg.save()
        out(f"Added {added} mapping(s).")
    elif added == 0:
        out("Run again with --apply to add the unambiguous ones.")
    return 0


def _select(cfg: Config, selectors: Sequence[str]) -> list[Mapping]:
    try:
        return cfg.select(list(selectors) or ["@all"])
    except KeyError as e:
        raise CliError(f"no mapping matches {e.args[0]!r}") from None


def cmd_sync(a, cfg: Config) -> int:
    engine = SyncEngine(cfg, client_for(cfg))
    ui = ConsoleUI(cfg, a.policy)
    failed = 0
    for m in _select(cfg, a.ids):
        r = engine.sync(m, resolver=ui.resolve)
        print(f"{m.id}: {r.status}: {r.message}")
        if r.backup:
            print(f"  backup: {r.backup}")
        failed += not r.ok
    return 1 if failed else 0


def cmd_run(a, cfg: Config) -> int:
    command = list(a.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        raise CliError("give the game command after --, e.g. `run botw -- %command%`")
    # A game must always start from Steam: a removed or paused game starts without syncing.
    try:
        mappings = [m for m in cfg.select(list(a.ids) or ["@all"]) if m.enabled]
    except KeyError as e:
        log.warning("no mapping %r: starting the game without syncing", e.args[0])
        out(f"romm-sync: no game {e.args[0]!r} here; starting it without syncing")
        return _exec(command)
    if not mappings:
        log.info("syncing is paused for %s: starting the game without syncing", " ".join(a.ids))
        return _exec(command)
    try:
        client = client_for(cfg)
    except CliError as e:
        out(f"romm-sync: {e}; starting the game without syncing")
        return _exec(command)
    engine = SyncEngine(cfg, client)
    if not a.no_gui:
        try:
            from romm_sync.gui.wrapper import run_with_gui  # optional (PySide6)
        except ImportError:
            run_with_gui = None
        if run_with_gui is not None:
            code = run_with_gui(cfg, engine, mappings, command)
            if code is not None:
                _exit_now(code)
                return code
    return run_wrapped(engine, mappings, command, ConsoleUI(cfg))


def _exit_now(code: int) -> None:
    """End the process at once once the game and its sync are done.

    Steam shows the game as running until this process is gone. Ending here
    skips the teardown of Qt, D-Bus and worker threads, which must never keep
    the player on Steam's "game running" screen."""
    log.info("exiting with code %s", code)
    logging.shutdown()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    os._exit(code & 0xFF if code >= 0 else 1)


def _exec(command: list[str]) -> int:
    import subprocess

    return subprocess.call(command)


def cmd_backups(a, cfg: Config) -> int:
    for b in list_backups(a.id):
        print(b)
    return 0


def cmd_restore(a, cfg: Config) -> int:
    m = cfg.get(a.id)
    if not m:
        raise CliError(f"no mapping {a.id!r}")
    backups = list_backups(m.id)
    if a.backup:
        backup = Path(a.backup)
    elif backups:
        backup = backups[0]
    else:
        raise CliError("no backups for this mapping")
    saved = restore_backup(m, backup, cfg.backup_keep)
    out(f"Restored {backup.name} into {m.path}.")
    if saved:
        out(f"What was there before is in {saved}.")
    out("The next sync uploads it (or reports a conflict).")
    return 0


def cmd_gui(a, cfg: Config) -> int:
    try:
        from romm_sync.gui.app import main as gui_main
    except ImportError as e:
        raise CliError(f"the app needs PySide6 ({e}); the command line works without it") from None
    if a.big:
        os.environ["ROMM_SYNC_BIG"] = "1"
    return gui_main([])


def cmd_add_to_steam(a, cfg: Config) -> int:
    from romm_sync import steam

    cfg_dir = steam.user_config_dir()
    if cfg_dir is None:
        raise CliError("Steam was not found. Start Steam once and sign in, then try again.")
    if steam.steam_running() and not a.yes:
        out("Steam has to restart for this: it closes, romm-sync adds itself, and Steam starts again.")
        if input("Continue? [y/N] ").strip().lower() not in ("y", "yes"):
            return 1
    icon, art = None, None
    try:
        from PySide6.QtGui import QGuiApplication

        from romm_sync.gui import artwork

        if QGuiApplication.instance() is None:
            if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
                os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            _qt = QGuiApplication([])  # noqa: F841  (fonts need an application object)
        images = artwork.render_all(paths.data_dir() / "steam")
        icon, art = images.get("_icon"), artwork.installer(images)
    except ImportError:
        out("PySide6 is not available: adding the shortcut without artwork.")
    try:
        appid = steam.add_to_steam(icon=icon, artwork=art, progress=lambda m: out(m + "…"))
    except steam.SteamError as e:
        raise CliError(str(e)) from None
    out(f"Added romm-sync to Steam (shortcut {appid}). Open it from your library, also in Game Mode.")
    return 0


def cmd_steam_library(a, cfg: Config) -> int:
    from romm_sync import shortcuts, steam

    root = steam.read_shortcuts()
    if root is None:
        raise CliError("Steam was not found. Start Steam once and sign in, then try again.")
    items = shortcuts.plan(cfg, root, self_command())
    words = {shortcuts.ADD: "add", shortcuts.UPDATE: "update", shortcuts.KEEP: "up to date",
             shortcuts.REMOVE: "remove", shortcuts.SKIP: "cannot add"}
    for p in items:
        detail = f" ({', '.join(p.changes)})" if p.changes else ""
        out(f"  {words[p.action]:<11} {p.name}{detail}")
        if p.problem:
            out(f"              {p.problem}")
    if not items:
        out("No games yet.")
    if a.check:
        return 0
    if steam.steam_running() and not a.yes:
        out("Steam has to restart for this: it closes, the library is updated, and Steam starts again.")
        if input("Continue? [y/N] ").strip().lower() not in ("y", "yes"):
            return 1
    try:
        from PySide6.QtGui import QGuiApplication

        from romm_sync.gui import steam_library
    except ImportError:
        raise CliError("updating the Steam library needs the app's Qt (use the AppImage)") from None
    if QGuiApplication.instance() is None:
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        _qt = QGuiApplication([])  # noqa: F841  (drawing needs an application object)
    try:
        client = client_for(cfg)
    except CliError as e:
        out(f"No RomM connection ({e}): shortcuts without new artwork.")
        client = None
    game_art = steam_library.compose(cfg, steam_library.fetch_media(client, cfg))
    try:
        done = steam_library.apply(cfg, self_command(), game_art, steam_library.app_images(),
                                   progress=lambda m: out(m + "…"))
    except steam.SteamError as e:
        raise CliError(str(e)) from None
    n = shortcuts.summary(done)
    out(f"Done: {n[shortcuts.ADD]} added, {n[shortcuts.UPDATE]} updated, {n[shortcuts.REMOVE]} removed.")
    return 0


def cmd_update(a, cfg: Config) -> int:
    from romm_sync import update

    channel = update.PRERELEASE if a.pre else cfg.update_channel
    try:
        release = update.available(channel)
    except update.UpdateError as e:
        raise CliError(str(e)) from None
    if release is None:
        out(f"romm-sync {__version__} is the newest version.")
        return 0
    kind = " (pre-release)" if release.prerelease else ""
    out(f"romm-sync {release.version}{kind} is available; this is {__version__}.")
    out(release.page_url)
    if a.check:
        return 0
    reason = update.why_not_installable()
    if reason:
        raise CliError(reason)
    last = [-1]

    def progress(done: int, total: int) -> None:
        pct = done * 100 // total if total else 0
        if pct // 10 != last[0]:
            last[0] = pct // 10
            out(f"  {done // 1048576} MB" + (f" of {total // 1048576} MB" if total else ""))

    try:
        target = update.install(release, progress=progress)
    except update.UpdateError as e:
        raise CliError(str(e)) from None
    out(f"Updated {target} to {release.version}.")
    return 0


def cmd_set(a, cfg: Config) -> int:
    if a.policy:
        cfg.conflict_policy = a.policy
    if a.backup_keep is not None:
        cfg.backup_keep = max(1, a.backup_keep)
    if a.server_versions_keep is not None:
        cfg.server_versions_keep = max(0, a.server_versions_keep)
    if a.updates is not None:
        cfg.update_channel = a.updates
    if a.eglantine is not None:
        cfg.eglantine_exe = a.eglantine
    if a.clear_rom_dirs:
        cfg.rom_dirs = []
    for d in a.rom_dir or []:
        if d not in cfg.rom_dirs:
            cfg.rom_dirs.append(d)
    if a.program:
        mid, _, prog = a.program.partition("=")
        mp = cfg.get(mid)
        if mp is None or not prog:
            raise CliError("use --program MAPPING=PATH")
        mp.game_exe = prog
    for mid, on in [(m, False) for m in a.sync_only or []] + [(m, True) for m in a.shortcut or []]:
        mp = cfg.get(mid)
        if mp is None:
            raise CliError(f"no game {mid!r}")
        mp.steam_shortcut = on
    cfg.save()
    return 0


# -- parser -------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="romm-sync", description="Sync game saves with RomM.")
    p.add_argument("--version", action="version", version=f"romm-sync {__version__}")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("login", help="pair this device with RomM")
    s.add_argument("--server", help="RomM address, e.g. https://romm.example.com")
    s.add_argument("--pair-code", help="8-digit code from RomM's client token 'Pair' button")
    s.add_argument("--name", help="device name shown in RomM (default: host name)")
    s.add_argument("--ca-file", help="CA certificate for a private certificate authority")
    s.add_argument("--insecure", action="store_true", help="do not verify TLS certificates")
    s.set_defaults(func=cmd_login)

    sub.add_parser("logout", help="forget the token").set_defaults(func=cmd_logout)
    sub.add_parser("status", help="show mappings and last sync").set_defaults(func=cmd_status)

    s = sub.add_parser("search", help="find a game in RomM")
    s.add_argument("term")
    s.add_argument("--limit", type=int, default=25)
    s.set_defaults(func=cmd_search)

    s = sub.add_parser("suggest", help="find Eglantine saves and match them to RomM games")
    s.add_argument("--apply", action="store_true", help="add the unambiguous matches")
    s.set_defaults(func=cmd_suggest)

    mp = sub.add_parser("map", help="manage mappings (RomM game <-> save folder)")
    msub = mp.add_subparsers(dest="map_cmd", required=True)
    s = msub.add_parser("add")
    s.add_argument("--rom", type=int, required=True, help="RomM ROM id (see `search`)")
    s.add_argument("--preset", help=f"one of: {', '.join(presets.PRESETS)}")
    s.add_argument("--path", help="local save folder")
    s.add_argument("--emulator", help="emulator/port name, e.g. eglantine")
    s.add_argument("--slot", help="RomM slot (default: the emulator name)")
    s.add_argument("--id", help="short name for launch options (default: from the game)")
    s.add_argument("--name", help="display name")
    s.add_argument("--exclude", action="append", help="file pattern to leave out (repeatable)")
    s.add_argument("--replace", action="store_true", help="replace a mapping with the same id")
    s.set_defaults(func=cmd_map_add)
    msub.add_parser("list").set_defaults(func=cmd_map_list)
    s = msub.add_parser("remove")
    s.add_argument("id")
    s.set_defaults(func=cmd_map_remove)
    s = msub.add_parser("enable")
    s.add_argument("id")
    s.set_defaults(func=lambda a, c: cmd_map_enable(a, c, True))
    s = msub.add_parser("disable")
    s.add_argument("id")
    s.set_defaults(func=lambda a, c: cmd_map_enable(a, c, False))

    s = sub.add_parser("sync", help="sync now (all mappings, or the ones named)")
    s.add_argument("ids", nargs="*", help="mapping ids, @emulator or @all")
    s.add_argument("--policy", choices=CONFLICT_POLICIES, help="how to settle conflicts")
    s.set_defaults(func=cmd_sync)

    s = sub.add_parser("run", help="sync, run a game, sync again (for Steam launch options)")
    s.add_argument("ids", nargs="+", help="mapping ids, @emulator or @all")
    s.add_argument("command", nargs=argparse.REMAINDER, help="-- the game command")
    s.add_argument("--no-gui", action="store_true", help="no syncing screen")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("launch-options", help="print the Steam launch options for a mapping")
    s.add_argument("id")
    s.set_defaults(func=cmd_launch_options)

    s = sub.add_parser("backups", help="list local backups of a mapping")
    s.add_argument("id")
    s.set_defaults(func=cmd_backups)

    s = sub.add_parser("restore", help="put a backup back (newest by default)")
    s.add_argument("id")
    s.add_argument("backup", nargs="?")
    s.set_defaults(func=cmd_restore)

    s = sub.add_parser("gui", help="open the app (the default with no command)")
    s.add_argument("--big", action="store_true", help="full screen with large controls (Game Mode)")
    s.set_defaults(func=cmd_gui)

    s = sub.add_parser("add-to-steam", help="add the app to Steam, to open it from Game Mode")
    s.add_argument("-y", "--yes", action="store_true", help="restart Steam without asking")
    s.set_defaults(func=cmd_add_to_steam)

    s = sub.add_parser("steam-library", help="add, update and remove the games' Steam shortcuts")
    s.add_argument("--check", action="store_true", help="only show what would change")
    s.add_argument("-y", "--yes", action="store_true", help="restart Steam without asking")
    s.set_defaults(func=cmd_steam_library)

    s = sub.add_parser("update", help="update the AppImage to the newest release")
    s.add_argument("--check", action="store_true", help="only say whether there is a newer release")
    s.add_argument("--pre", action="store_true", help="include pre-releases this time")
    s.set_defaults(func=cmd_update)

    s = sub.add_parser("set", help="change settings")
    s.add_argument("--policy", choices=CONFLICT_POLICIES, help="conflicts when no window can ask")
    s.add_argument("--backup-keep", type=int, help="local backups kept per mapping")
    s.add_argument("--server-versions-keep", type=int, help="versions RomM keeps per slot (0: all)")
    s.add_argument("--updates", choices=["stable", "prerelease"], help="which releases updates offer")
    s.add_argument("--eglantine", help="Eglantine's program, for Steam shortcuts")
    s.add_argument("--rom-dir", action="append", help="a folder with Switch game files (repeatable)")
    s.add_argument("--clear-rom-dirs", action="store_true", help="forget the game file folders")
    s.add_argument("--program", help="a game's program for its Steam shortcut: MAPPING=PATH")
    s.add_argument("--sync-only", action="append", metavar="MAPPING",
                   help="sync this game but give it no Steam shortcut on this device (repeatable)")
    s.add_argument("--shortcut", action="append", metavar="MAPPING",
                   help="give a sync-only game its Steam shortcut again (repeatable)")
    s.set_defaults(func=cmd_set)
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    command: list[str] = []
    # argparse cannot tell `run <ids> -- <game command>` apart: split at the first `--`.
    first = next((x for x in argv if not x.startswith("-")), None)
    if first == "run" and "--" in argv:
        i = argv.index("--")
        argv, command = argv[:i], argv[i + 1 :]
    a = parser.parse_args(argv)
    if a.cmd == "run":
        a.command = command or a.command
    if a.cmd is None:
        try:
            from romm_sync.gui.app import main as gui_main  # optional (PySide6)
        except ImportError:
            parser.print_help()
            return 0
        setup_logging(a.verbose)
        return gui_main([])
    if not getattr(a, "func", None):
        parser.print_help()
        return 0
    setup_logging(a.verbose)
    cfg = Config.load()
    try:
        return a.func(a, cfg)
    except CliError as e:
        out(f"romm-sync: {e}")
        return 2
    except OfflineError as e:
        out(f"romm-sync: {e}")
        return 3
    except ApiError as e:
        out(f"romm-sync: {e}")
        return 4
    except auth.PairingFailed as e:
        out(f"romm-sync: pairing failed: {e}")
        return 5
    except KeyboardInterrupt:
        return 130
