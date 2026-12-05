"""Which of a RomM game's images to use for what.

RomM stores media from its metadata sources: covers (IGDB, SteamGridDB, ...),
screenshots, and with ScreenScraper or ES-DE also background art ("fanart")
and a logo. Paths in the provider metadata are relative to RomM's resources
folder; covers and screenshots already carry the full asset path.
"""

from __future__ import annotations

from typing import Optional

RESOURCES = "/assets/romm/resources"


def asset_path(path: Optional[str]) -> str:
    """A path fetch_asset can load, or "" (remote URLs are not used)."""
    if not path or not isinstance(path, str) or "://" in path:
        return ""
    path = path.split("?", 1)[0]
    if path.startswith("/"):
        return path
    return f"{RESOURCES}/{path}"


def _provider(rom: dict, key: str) -> str:
    for source in ("ss_metadata", "gamelist_metadata", "launchbox_metadata"):
        meta = rom.get(source) or {}
        found = asset_path(meta.get(key)) if isinstance(meta, dict) else ""
        if found:
            return found
    return ""


def cover(rom: dict) -> str:
    return asset_path(rom.get("path_cover_large")) or asset_path(rom.get("path_cover_small"))


def backdrop(rom: dict) -> str:
    """A wide picture of the game: background art, else a screenshot, else the cover."""
    fanart = _provider(rom, "fanart_path")
    if fanart:
        return fanart
    for shot in rom.get("merged_screenshots") or []:
        if asset_path(shot):
            return asset_path(shot)
    return _provider(rom, "title_screen_path") or cover(rom)


def logo(rom: dict) -> str:
    return _provider(rom, "logo_path")
