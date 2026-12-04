"""Self-update of the AppImage from the project's GitHub releases.

The new AppImage is downloaded next to the running one, checked against the
SHA-256 published with the release, and moved over it. The path stays the same,
so the Steam shortcut and every game's launch options keep working. A game that
is running keeps using the old file until it exits (Linux keeps it open).

Updates are only checked when the app is opened, never in `run`, so a game
launch is never slowed down.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from romm_sync import __version__

log = logging.getLogger("romm_sync")

REPO = "niklas389/romm-sync"
ASSET = "romm-sync-x86_64.AppImage"
CHECKSUM = ASSET + ".sha256"
API = "https://api.github.com"
TIMEOUT = 15

STABLE = "stable"
PRERELEASE = "prerelease"


class UpdateError(Exception):
    pass


# -- versions ------------------------------------------------------------------

_VERSION = re.compile(r"^v?(\d+)\.(\d+)(?:\.(\d+))?(?:[-.]?([0-9A-Za-z.-]+))?$")


def parse_version(text: str) -> Optional[tuple]:
    """'v0.2.0' or '0.2.0-beta.1' into something that sorts like semver:
    a pre-release sorts before its release, and its parts compare numerically."""
    m = _VERSION.match(text.strip())
    if not m:
        return None
    core = (int(m[1]), int(m[2]), int(m[3] or 0))
    if not m[4]:
        return core + ((1,),)
    parts = tuple((0, int(p), "") if p.isdigit() else (1, 0, p.lower()) for p in re.split(r"[.-]", m[4]) if p)
    return core + ((0,) + parts,)


def is_newer(candidate: str, current: str = __version__) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    return a is not None and b is not None and a > b


# -- releases --------------------------------------------------------------------


@dataclass
class Release:
    version: str
    tag: str
    prerelease: bool
    notes: str
    page_url: str
    asset_url: str
    checksum_url: str
    size: int


def _get(url: str, accept: str = "application/vnd.github+json"):
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": f"romm-sync/{__version__}"})
    return urllib.request.urlopen(req, timeout=TIMEOUT)


def releases(fetch: Callable[[str], list] = None) -> list[Release]:
    def default_fetch(url: str) -> list:
        with _get(url) as r:
            return json.load(r)

    try:
        raw = (fetch or default_fetch)(f"{API}/repos/{REPO}/releases?per_page=30")
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise UpdateError(f"could not reach GitHub: {e}") from None
    out = []
    for r in raw:
        if r.get("draft"):
            continue
        assets = {a.get("name"): a for a in r.get("assets", [])}
        if ASSET not in assets or CHECKSUM not in assets:
            continue
        tag = r.get("tag_name", "")
        if parse_version(tag) is None:
            continue
        out.append(
            Release(
                version=tag.lstrip("v"),
                tag=tag,
                prerelease=bool(r.get("prerelease")),
                notes=r.get("body") or "",
                page_url=r.get("html_url", ""),
                asset_url=assets[ASSET]["browser_download_url"],
                checksum_url=assets[CHECKSUM]["browser_download_url"],
                size=int(assets[ASSET].get("size") or 0),
            )
        )
    return out


def available(channel: str = STABLE, current: str = __version__, fetch=None) -> Optional[Release]:
    """The newest release on the channel, if it is newer than this one."""
    candidates = [r for r in releases(fetch) if channel == PRERELEASE or not r.prerelease]
    candidates = [r for r in candidates if is_newer(r.version, current)]
    return max(candidates, key=lambda r: parse_version(r.version), default=None)


# -- installing ------------------------------------------------------------------


def running_appimage() -> Optional[Path]:
    path = os.environ.get("APPIMAGE")
    return Path(path) if path and Path(path).is_file() else None


def why_not_installable() -> Optional[str]:
    """None when this copy can update itself, else the reason."""
    target = running_appimage()
    if target is None:
        return "Only the AppImage updates itself; this is a source checkout."
    if not os.access(target.parent, os.W_OK) or not os.access(target, os.W_OK):
        return f"No permission to replace {target}."
    return None


def install(
    release: Release,
    progress: Callable[[int, int], None] = lambda _done, _total: None,
    target: Optional[Path] = None,
    opener: Callable = None,
) -> Path:
    """Download, verify and swap in the new AppImage. Returns its path."""
    target = target or running_appimage()
    if target is None:
        raise UpdateError("Only the AppImage updates itself.")
    opener = opener or (lambda url: _get(url, "application/octet-stream"))

    try:
        with opener(release.checksum_url) as r:
            expected = r.read().decode("utf-8", "replace").split()[0].strip().lower()
    except (urllib.error.URLError, OSError, IndexError) as e:
        raise UpdateError(f"could not get the checksum: {e}") from None
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise UpdateError("the release's checksum file is not valid")

    part = target.with_name(f".{target.name}.download")
    digest = hashlib.sha256()
    done = 0
    try:
        with opener(release.asset_url) as r, open(part, "wb") as f:
            headers = getattr(r, "headers", None) or {}
            total = int(headers.get("Content-Length") or release.size or 0)
            while True:
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                progress(done, total)
            f.flush()
            os.fsync(f.fileno())
        if digest.hexdigest() != expected:
            raise UpdateError("the download does not match the release's checksum; nothing was changed")
        mode = target.stat().st_mode & 0o777 if target.exists() else 0o755
        os.chmod(part, mode | 0o111)
        os.replace(part, target)
    except (urllib.error.URLError, OSError) as e:
        raise UpdateError(f"download failed: {e}; nothing was changed") from None
    finally:
        if part.exists():
            part.unlink()
    log.info("updated %s to %s", target, release.version)
    return target


def relaunch(target: Path, args: list[str]) -> None:
    """Start the new version. Not in a new session: under Steam the new process
    stays in the tree Steam watches, so Steam keeps showing it as running."""
    subprocess.Popen([str(target), *args], stdin=subprocess.DEVNULL)
