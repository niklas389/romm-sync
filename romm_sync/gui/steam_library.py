"""Bring the Steam library in line with romm-sync: the app and every synced game.

Three steps, because they need different threads:
  1. fetch_media (any thread): each game's images from RomM, cached.
  2. compose (UI thread): the Steam artwork drawn from them.
  3. apply (any thread): close Steam, write the shortcuts and artwork, start Steam.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable, Optional

from romm_sync import media, paths, shortcuts, steam
from romm_sync.api import ApiError, OfflineError
from romm_sync.config import Config
from romm_sync.gui import artwork
from romm_sync.gui.widgets import cached_cover, store_cover

log = logging.getLogger("romm_sync")


def _asset(client, path: str) -> Optional[bytes]:
    if not path:
        return None
    data = cached_cover(path)
    if data is None and client is not None:
        try:
            data = client.fetch_asset(path)
            store_cover(path, data)
        except (ApiError, OfflineError, ValueError, OSError) as e:
            log.info("could not load %s: %s", path, e)
            return None
    return data


def fetch_media(client, cfg: Config) -> dict[str, dict[str, Optional[bytes]]]:
    out = {}
    for mp in cfg.mappings:
        cover, backdrop, logo = mp.cover, mp.backdrop, mp.logo
        if not mp.media_checked and client is not None:
            try:
                rom = client.get_rom(mp.rom_id)
                cover = cover or media.cover(rom)
                backdrop, logo = media.backdrop(rom), media.logo(rom)
            except (ApiError, OfflineError) as e:
                log.info("could not look up the media of %s: %s", mp.id, e)
        out[mp.id] = {
            "title": mp.rom_name or mp.title,
            "cover": _asset(client, cover),
            "backdrop": _asset(client, backdrop),
            "logo": _asset(client, logo),
        }
    return out


def compose(cfg: Config, fetched: dict) -> dict[str, dict[str, Path]]:
    out = {}
    for mp in cfg.mappings:
        m = fetched.get(mp.id)
        if not m:
            continue
        try:
            out[mp.id] = artwork.game_images(
                paths.data_dir() / "steam" / "games" / mp.id, m["title"], m["cover"], m["backdrop"], m["logo"]
            )
        except Exception:
            log.warning("could not draw the Steam artwork of %s", mp.id, exc_info=True)
    return out


def app_images() -> dict[str, Path]:
    try:
        return artwork.render_all(paths.data_dir() / "steam")
    except OSError:
        log.warning("could not draw the romm-sync artwork", exc_info=True)
        return {}


def apply(
    cfg: Config,
    self_command: str,
    game_art: dict[str, dict[str, Path]],
    app_art: dict[str, Path],
    restart: bool = True,
    progress: Callable[[str], None] = lambda _m: None,
) -> list[shortcuts.Planned]:
    """Close Steam, write everything, start Steam. Returns what was done."""

    def work(cfg_dir: Path) -> list[shortcuts.Planned]:
        progress("Updating the library")
        appid = steam.write_shortcut(cfg_dir, app_art.get("_icon"))
        if app_art:
            grid = cfg_dir / "grid"
            grid.mkdir(exist_ok=True)
            artwork.installer(app_art)(grid, appid)
        # Planned again now that Steam is closed: it rewrites the file on exit.
        items = shortcuts.plan(cfg, steam._shortcuts(cfg_dir), self_command)
        shortcuts.apply(cfg_dir, items, game_art)
        return items

    return steam.with_steam_closed(work, restart, progress)
