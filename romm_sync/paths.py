"""Where romm-sync keeps its files (XDG base directories)."""

from __future__ import annotations

import os
from pathlib import Path

APP = "romm-sync"


def _xdg(var: str, fallback: str) -> Path:
    value = os.environ.get(var)
    if value and os.path.isabs(value):
        return Path(value)
    return Path.home() / fallback


def config_dir() -> Path:
    """Config and credentials. ROMM_SYNC_HOME overrides every directory (tests, portable use)."""
    home = os.environ.get("ROMM_SYNC_HOME")
    if home:
        return Path(home) / "config"
    return _xdg("XDG_CONFIG_HOME", ".config") / APP


def data_dir() -> Path:
    """Backups."""
    home = os.environ.get("ROMM_SYNC_HOME")
    if home:
        return Path(home) / "data"
    return _xdg("XDG_DATA_HOME", ".local/share") / APP


def state_dir() -> Path:
    """Sync state, locks and logs."""
    home = os.environ.get("ROMM_SYNC_HOME")
    if home:
        return Path(home) / "state"
    return _xdg("XDG_STATE_HOME", ".local/state") / APP


def cache_dir() -> Path:
    """Covers and other things that can be fetched again."""
    home = os.environ.get("ROMM_SYNC_HOME")
    if home:
        return Path(home) / "cache"
    return _xdg("XDG_CACHE_HOME", ".cache") / APP


def expand(path: str) -> Path:
    """Expand ~ and $VARS in a user-supplied path."""
    return Path(os.path.expandvars(os.path.expanduser(path)))
