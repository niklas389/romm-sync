"""End-to-end tests: two devices syncing through a mock RomM server."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import time
import unittest
import zipfile
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from romm_sync import archive, auth  # noqa: E402
from romm_sync import config as cfgmod  # noqa: E402
from romm_sync.api import RommClient  # noqa: E402
from romm_sync.config import Config, Mapping  # noqa: E402
from romm_sync.engine import (  # noqa: E402
    KEEP_BOTH,
    KEEP_LOCAL,
    KEEP_SERVER,
    SKIP,
    SyncEngine,
    list_backups,
)
from romm_sync.runner import LAUNCH, run_wrapped  # noqa: E402
from tests.mock_server import MockRomm  # noqa: E402


def write(folder: Path, files: dict[str, bytes], mtime: float | None = None) -> None:
    for name, data in files.items():
        p = folder / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        if mtime is not None:
            os.utime(p, (mtime, mtime))


def read(folder: Path) -> dict[str, bytes]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


class Device:
    def __init__(self, server: MockRomm, base: Path, name: str):
        self.home = base / name / "home"
        self.saves = base / name / "saves" / "0123456789ABCDEF0123456789ABCDEF" / "01007EF00011E000"
        token, device_id = server.add_token(name)
        with self.active():
            cfg = Config(server_url=server.url, device_id=device_id, device_name=name)
            cfg.mappings.append(
                Mapping(id="botw", rom_id=101, slot="eglantine", path=str(self.saves), emulator="eglantine")
            )
            cfg.save()
            cfgmod.save_token(token)
        self.server = server

    @contextmanager
    def active(self):
        old = os.environ.get("ROMM_SYNC_HOME")
        os.environ["ROMM_SYNC_HOME"] = str(self.home)
        try:
            yield
        finally:
            if old is None:
                os.environ.pop("ROMM_SYNC_HOME", None)
            else:
                os.environ["ROMM_SYNC_HOME"] = old

    def sync(self, resolver=None):
        with self.active():
            cfg = Config.load()
            engine = SyncEngine(cfg, RommClient(cfg.server_url, cfgmod.load_token()))
            return engine.sync(cfg.mappings[0], resolver=resolver)

    def backups(self):
        with self.active():
            return list_backups("botw")


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.server = MockRomm().__enter__()
        self.a = Device(self.server, self.base, "arch")
        self.b = Device(self.server, self.base, "ally")

    def tearDown(self):
        self.server.__exit__(None, None, None)
        self.tmp.cleanup()

    def test_first_upload_then_download_to_empty_device(self):
        write(self.a.saves, {"progress.sav": b"A1", "sub/dir/data.bin": b"\x00\x01"})
        self.assertEqual(self.a.sync().status, "uploaded")
        self.assertEqual(self.a.sync().status, "in_sync")
        r = self.b.sync()
        self.assertEqual(r.status, "downloaded", r.message)
        self.assertEqual(read(self.b.saves), read(self.a.saves))
        self.assertEqual(self.b.sync().status, "in_sync")
        self.assertEqual(self.b.backups(), [])

    def test_change_on_one_device_reaches_the_other(self):
        write(self.a.saves, {"progress.sav": b"A1"})
        self.a.sync()
        self.b.sync()
        time.sleep(0.01)
        write(self.b.saves, {"progress.sav": b"B2"}, mtime=time.time() + 5)
        self.assertEqual(self.b.sync().status, "uploaded")
        r = self.a.sync()
        self.assertEqual(r.status, "downloaded")
        self.assertEqual(read(self.a.saves), {"progress.sav": b"B2"})
        # The replaced local copy was backed up.
        backup = r.backup
        self.assertTrue(backup and backup.exists())
        with zipfile.ZipFile(backup) as zf:
            self.assertEqual(zf.read("progress.sav"), b"A1")

    def test_deleted_file_is_removed_on_the_other_device(self):
        write(self.a.saves, {"keep.sav": b"1", "gone.sav": b"2"})
        self.a.sync()
        self.b.sync()
        (self.a.saves / "gone.sav").unlink()
        os.utime(self.a.saves / "keep.sav", (time.time() + 5, time.time() + 5))
        self.assertEqual(self.a.sync().status, "uploaded")
        self.assertEqual(self.b.sync().status, "downloaded")
        self.assertEqual(sorted(read(self.b.saves)), ["keep.sav"])

    def _make_conflict(self):
        write(self.a.saves, {"progress.sav": b"base"})
        self.a.sync()
        self.b.sync()
        # After both synced, A plays offline, then B plays later and uploads.
        write(self.a.saves, {"progress.sav": b"A-offline"}, mtime=time.time() + 10)
        write(self.b.saves, {"progress.sav": b"B-online"}, mtime=time.time() + 20)
        self.assertEqual(self.b.sync().status, "uploaded")

    def test_conflict_newest_wins_and_loser_is_backed_up(self):
        self._make_conflict()
        seen = []

        def resolver(c):
            seen.append(c)
            return c.newer

        r = self.a.sync(resolver)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].newer, KEEP_SERVER)
        self.assertEqual(r.status, "downloaded")
        self.assertEqual(read(self.a.saves), {"progress.sav": b"B-online"})
        with zipfile.ZipFile(r.backup) as zf:
            self.assertEqual(zf.read("progress.sav"), b"A-offline")

    def test_conflict_keep_local_overwrites_server_and_backs_up_server_copy(self):
        self._make_conflict()
        r = self.a.sync(lambda c: KEEP_LOCAL)
        self.assertEqual(r.status, "uploaded")
        with zipfile.ZipFile(r.backup) as zf:
            self.assertEqual(zf.read("progress.sav"), b"B-online")
        self.assertEqual(self.b.sync().status, "downloaded")
        self.assertEqual(read(self.b.saves), {"progress.sav": b"A-offline"})

    def test_conflict_keep_both_stores_local_copy_on_server_without_slot(self):
        self._make_conflict()
        r = self.a.sync(lambda c: KEEP_BOTH)
        self.assertEqual(r.status, "downloaded")
        extra = [s for s in self.server.state.saves.values() if s["slot"] is None]
        self.assertEqual(len(extra), 1)
        self.assertIn("eglantine-conflict-", extra[0]["file_name"])
        with zipfile.ZipFile(io.BytesIO(extra[0]["data"])) as zf:
            self.assertEqual(zf.read("progress.sav"), b"A-offline")

    def test_conflict_skip_changes_nothing(self):
        self._make_conflict()
        r = self.a.sync(lambda c: SKIP)
        self.assertEqual(r.status, "conflict_skipped")
        self.assertEqual(read(self.a.saves), {"progress.sav": b"A-offline"})

    def test_offline_is_reported_not_raised(self):
        write(self.a.saves, {"progress.sav": b"A1"})
        with self.a.active():
            cfg = Config.load()
            cfg.server_url = "http://127.0.0.1:9"
            cfg.save()
        self.assertEqual(self.a.sync().status, "offline")

    def test_a_surprising_answer_is_an_error_not_a_crash(self):
        # E.g. a proxy's sign-in page instead of RomM: the game must still be offered.
        from unittest import mock

        write(self.a.saves, {"a.sav": b"1"})
        with mock.patch.object(RommClient, "negotiate", side_effect=KeyError("operations")):
            self.assertEqual(self.a.sync().status, "error")
        with mock.patch("urllib.request.urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = b"<html>Sign in</html>"
            r = self.a.sync()
        self.assertEqual(r.status, "error")
        self.assertIn("sign-in", r.message)

    def test_separate_slots_do_not_touch_each_other(self):
        write(self.a.saves, {"progress.sav": b"emulator"})
        self.a.sync()
        recomp = self.base / "recomp-save"
        write(recomp, {"save_0/game_data.sav": b"recomp"})
        with self.a.active():
            cfg = Config.load()
            cfg.add(Mapping(id="botw-sw", rom_id=101, slot="savage-wind", path=str(recomp), emulator="savage-wind"))
            cfg.save()
            engine = SyncEngine(cfg, RommClient(cfg.server_url, cfgmod.load_token()))
            self.assertEqual(engine.sync(cfg.get("botw-sw")).status, "uploaded")
            self.assertEqual(engine.sync(cfg.get("botw")).status, "in_sync")
        slots = sorted(s["slot"] for s in self.server.state.saves.values())
        self.assertEqual(slots, ["eglantine", "savage-wind"])

    def test_run_wrapper_syncs_around_the_game(self):
        write(self.a.saves, {"progress.sav": b"before"})
        self.a.sync()
        game = [sys.executable, "-c",
                "import sys,os,time;p=sys.argv[1];open(p,'wb').write(b'after');"
                "t=time.time()+5;os.utime(p,(t,t));sys.exit(7)",
                str(self.a.saves / "progress.sav")]
        events = []

        class UI:
            def phase(self, phase, mappings): events.append(phase)
            def progress(self, m, msg): pass
            def resolve(self, c): return c.newer
            def result(self, m, r): events.append(r.status)
            def before_launch(self, results): return LAUNCH
            def game_running(self, running): events.append("running" if running else "stopped")
            def done(self, results): events.append("done")

        with self.a.active():
            cfg = Config.load()
            engine = SyncEngine(cfg, RommClient(cfg.server_url, cfgmod.load_token()))
            code = run_wrapped(engine, cfg.mappings, game, UI())
        self.assertEqual(code, 7)
        self.assertEqual(events, ["before", "in_sync", "running", "stopped", "after", "uploaded", "done"])
        self.assertEqual(self.b.sync().status, "downloaded")
        self.assertEqual(read(self.b.saves), {"progress.sav": b"after"})
        completed = [s for s in self.server.state.sessions.values() if s.get("play_sessions")]
        self.assertEqual(len(completed), 1)
        self.assertEqual(completed[0]["play_sessions"][0]["save_slot"], "eglantine")


class LoginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["ROMM_SYNC_HOME"] = self.tmp.name
        self.server = MockRomm().__enter__()

    def tearDown(self):
        self.server.__exit__(None, None, None)
        os.environ.pop("ROMM_SYNC_HOME", None)
        self.tmp.cleanup()

    def test_device_flow(self):
        cfg = Config()
        flow = auth.start_device_flow(RommClient(self.server.url), "ally")
        self.assertTrue(flow.verification_url_complete.endswith("/pair/device?user_code=ABCD-1234"))
        token = auth.poll_device_flow(flow, sleep=lambda s: None)
        auth.finish_login(cfg, self.server.url, token["access_token"], token["device_id"], "ally")
        cfg = Config.load()
        self.assertEqual(cfg.device_id, token["device_id"])
        self.assertEqual(cfgmod.load_token(), token["access_token"])
        self.assertEqual(oct(cfgmod.credentials_path().stat().st_mode & 0o777), "0o600")

    def test_pair_code_registers_device(self):
        self.server.state.pair_codes["12345678"] = "rmm_paired"
        cfg = Config()
        auth.login_with_pair_code(cfg, self.server.url, "12345678", "arch")
        cfg = Config.load()
        self.assertTrue(cfg.device_id.startswith("dev-"))
        self.assertIn(("POST", "/api/devices"), self.server.state.requests)


class ArchiveTests(unittest.TestCase):
    def test_hash_matches_romm_algorithm_and_ignores_compression(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, {"b.sav": b"bee", "a/x.bin": b"ex"})
            local = archive.scan(root)
            data = archive.build_zip(local)
            self.assertEqual(archive.zip_content_hash(data), local.content_hash)
            # RomM: md5 of sorted "name:md5" lines joined by newlines.
            import hashlib

            lines = "\n".join(
                f"{n}:{hashlib.md5(c).hexdigest()}" for n, c in sorted({"b.sav": b"bee", "a/x.bin": b"ex"}.items())
            )
            self.assertEqual(local.content_hash, hashlib.md5(lines.encode()).hexdigest())
            stored = io.BytesIO()
            with zipfile.ZipFile(stored, "w", zipfile.ZIP_STORED) as zf:
                zf.writestr("a/", b"")
                zf.writestr("b.sav", b"bee")
                zf.writestr("a/x.bin", b"ex")
            self.assertEqual(archive.zip_content_hash(stored.getvalue()), local.content_hash)

    def test_empty_or_missing_folder_is_no_save(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(archive.scan(Path(d)))
            self.assertIsNone(archive.scan(Path(d) / "missing"))

    def test_unsafe_archives_are_rejected(self):
        for name in ("../evil", "/abs", "a/../../evil", "C:/x", "a\\b"):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr(name, b"x")
            with tempfile.TemporaryDirectory() as d:
                target = Path(d) / "save"
                write(target, {"orig": b"1"})
                with self.assertRaises(archive.ArchiveError, msg=name):
                    archive.extract_replace(buf.getvalue(), target)
                self.assertEqual(read(target), {"orig": b"1"})

    def test_symlink_entry_rejected(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            info = zipfile.ZipInfo("link")
            info.external_attr = (0o120777) << 16
            zf.writestr(info, "/etc/passwd")
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(archive.ArchiveError):
                archive.extract_replace(buf.getvalue(), Path(d) / "save")

    def test_excludes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, {"a.sav": b"1", "cache/x.tmp": b"2", ".DS_Store": b"3"})
            local = archive.scan(root, ["*.tmp"])
            self.assertEqual([n for n, _ in local.files], ["a.sav"])


if __name__ == "__main__":
    unittest.main()
