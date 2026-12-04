"""Pack a save folder into one zip, hash it the way RomM does, and unpack it safely.

RomM stores one file per save, but the games here keep their saves in folders,
so a save travels as a zip of the folder's contents (paths relative to it).

The content hash matches RomM's `hash_zip_contents` (5.5): the MD5 of the sorted
`name:md5` lines of every file entry, joined with newlines. It depends only on
file names and bytes, never on timestamps or compression, so the same save gives
the same hash on every device and on the server.
"""

from __future__ import annotations

import fnmatch
import hashlib
import io
import os
import shutil
import stat
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Iterable, Optional

# Files no game needs back: editor/OS litter and our own temporary folders.
DEFAULT_EXCLUDES = (".DS_Store", "Thumbs.db", "desktop.ini", "*.romm-sync-tmp", "*.romm-sync-old")

# Limits for downloaded archives, so a broken or hostile file cannot fill the disk.
MAX_ENTRIES = 10_000
MAX_TOTAL_BYTES = 4 * 1024**3


class ArchiveError(Exception):
    pass


@dataclass(frozen=True)
class LocalSave:
    """A save folder as it is on disk now."""

    files: tuple[tuple[str, Path], ...]  # (archive name, absolute path), sorted by name
    content_hash: str
    updated_at: datetime  # newest file modification time, UTC
    size_bytes: int

    @property
    def file_count(self) -> int:
        return len(self.files)


def combined_hash(entries: Iterable[tuple[str, str]]) -> str:
    """RomM's zip content hash from (name, md5) pairs."""
    lines = "\n".join(f"{name}:{digest}" for name, digest in sorted(entries))
    return hashlib.md5(lines.encode()).hexdigest()


def _md5_file(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _excluded(rel: str, excludes: Iterable[str]) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel, p) for p in excludes)


def scan(root: Path, excludes: Iterable[str] = ()) -> Optional[LocalSave]:
    """Read a save folder. Returns None when it does not exist or holds no files."""
    patterns = tuple(DEFAULT_EXCLUDES) + tuple(excludes)
    if not root.is_dir():
        return None
    files: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = Path(dirpath).relative_to(root)
        dirnames[:] = sorted(
            d for d in dirnames
            if not _excluded((rel_dir / d).as_posix(), patterns)
            and not os.path.islink(os.path.join(dirpath, d))
        )
        for fn in filenames:
            full = Path(dirpath) / fn
            rel = (rel_dir / fn).as_posix()
            if _excluded(rel, patterns):
                continue
            st = full.lstat()
            if not stat.S_ISREG(st.st_mode):  # skip symlinks, sockets, fifos
                continue
            files.append((rel, full))
    if not files:
        return None
    files.sort()
    hashes = []
    newest = 0.0
    size = 0
    for rel, full in files:
        hashes.append((rel, _md5_file(full)))
        st = full.stat()
        newest = max(newest, st.st_mtime)
        size += st.st_size
    return LocalSave(
        files=tuple(files),
        content_hash=combined_hash(hashes),
        updated_at=datetime.fromtimestamp(newest, tz=timezone.utc),
        size_bytes=size,
    )


def build_zip(save: LocalSave) -> bytes:
    """Zip a scanned save folder."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for rel, full in save.files:
            info = zipfile.ZipInfo.from_file(full, arcname=rel)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o644 & 0xFFFF) << 16
            with open(full, "rb") as src, zf.open(info, "w") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
    return buf.getvalue()


def zip_content_hash(data: bytes) -> str:
    """RomM's content hash of zip bytes (MD5 of the raw bytes if it is not a zip)."""
    bio = io.BytesIO(data)
    if not zipfile.is_zipfile(bio):
        return hashlib.md5(data).hexdigest()
    with zipfile.ZipFile(bio) as zf:
        entries = []
        for name in zf.namelist():
            if name.endswith("/"):
                continue
            entries.append((name, hashlib.md5(zf.read(name)).hexdigest()))
    return combined_hash(entries)


def newest_entry_time(data: bytes) -> Optional[datetime]:
    """When the newest file in a save zip was last written (zip times are local time)."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            times = [i.date_time for i in zf.infolist() if not i.is_dir()]
    except zipfile.BadZipFile:
        return None
    if not times:
        return None
    try:
        return datetime.fromtimestamp(time.mktime(max(times) + (0, 0, -1)), tz=timezone.utc)
    except (OverflowError, ValueError):
        return None


def _safe_members(zf: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    infos = zf.infolist()
    if len(infos) > MAX_ENTRIES:
        raise ArchiveError(f"archive has more than {MAX_ENTRIES} entries")
    total = 0
    seen = set()
    for info in infos:
        name = info.filename
        p = PurePosixPath(name)
        if (
            not name
            or "\\" in name
            or p.is_absolute()
            or ".." in p.parts
            or (p.parts and p.parts[0].endswith(":"))
        ):
            raise ArchiveError(f"unsafe path in archive: {name!r}")
        mode = info.external_attr >> 16
        if mode and stat.S_ISLNK(mode):
            raise ArchiveError(f"archive contains a symbolic link: {name!r}")
        norm = p.as_posix().rstrip("/")
        if norm in seen:
            raise ArchiveError(f"duplicate entry in archive: {name!r}")
        seen.add(norm)
        total += info.file_size
        if total > MAX_TOTAL_BYTES:
            raise ArchiveError("archive is too large when unpacked")
    return infos


def extract_replace(data: bytes, root: Path) -> None:
    """Replace the contents of `root` with the archive.

    The archive is unpacked next to `root` first, and swapped in with renames,
    so a failure part-way never leaves a half-written save folder behind.
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise ArchiveError(f"downloaded save is not a zip archive: {e}") from e
    root = root.absolute()
    parent = root.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp = parent / f".{root.name}.romm-sync-tmp"
    old = parent / f".{root.name}.romm-sync-old"
    for leftover in (tmp, old):
        if leftover.exists():
            shutil.rmtree(leftover)
    with zf:
        members = _safe_members(zf)
        tmp.mkdir()
        try:
            for info in members:
                target = tmp / info.filename
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
                # Keep the original modification time.
                try:
                    mtime = time.mktime(info.date_time + (0, 0, -1))
                    os.utime(target, (mtime, mtime))
                except (OverflowError, ValueError):
                    pass
            if root.exists():
                _copy_mode(root, tmp)
                os.rename(root, old)
            os.rename(tmp, root)
        except BaseException:
            if not root.exists() and old.exists():
                os.rename(old, root)
            shutil.rmtree(tmp, ignore_errors=True)
            raise
    shutil.rmtree(old, ignore_errors=True)


def _copy_mode(src: Path, dst: Path) -> None:
    try:
        shutil.copymode(src, dst)
    except OSError:
        pass
