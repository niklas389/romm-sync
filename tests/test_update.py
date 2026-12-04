"""Self-update: version order, release choice, verified download and swap."""

import hashlib
import io
import tempfile
import unittest
from pathlib import Path

from romm_sync import update


def gh_release(tag, prerelease=False, draft=False, assets=True):
    names = [update.ASSET, update.CHECKSUM] if assets else [update.ASSET]
    return {
        "tag_name": tag,
        "prerelease": prerelease,
        "draft": draft,
        "body": f"notes {tag}",
        "html_url": f"https://example.invalid/{tag}",
        "assets": [{"name": n, "browser_download_url": f"https://dl.invalid/{tag}/{n}", "size": 3} for n in names],
    }


FEED = [
    gh_release("v0.3.0", draft=True),
    gh_release("v0.2.1-beta.2", prerelease=True),
    gh_release("v0.2.1-beta.10", prerelease=True),
    gh_release("v0.2.0"),
    gh_release("v0.1.5", assets=False),
    gh_release("nightly"),
    gh_release("v0.1.0"),
]


class Response(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}


class UpdateTest(unittest.TestCase):
    def test_versions_sort_like_semver(self):
        order = ["0.1.0", "0.2.0-alpha", "0.2.0-beta.2", "0.2.0-beta.10", "0.2.0-rc.1", "0.2.0", "0.10.0"]
        parsed = [update.parse_version(v) for v in order]
        self.assertEqual(parsed, sorted(parsed))
        self.assertTrue(update.is_newer("v0.2.0", "0.1.0"))
        self.assertFalse(update.is_newer("0.1.0", "0.1.0"))
        self.assertFalse(update.is_newer("nightly", "0.1.0"))

    def test_picks_newest_on_the_channel(self):
        fetch = lambda _url: FEED
        stable = update.available(update.STABLE, current="0.1.0", fetch=fetch)
        self.assertEqual(stable.version, "0.2.0")
        pre = update.available(update.PRERELEASE, current="0.1.0", fetch=fetch)
        self.assertEqual(pre.version, "0.2.1-beta.10")
        self.assertTrue(pre.prerelease)
        self.assertIsNone(update.available(update.STABLE, current="0.2.0", fetch=fetch))
        # Releases without a checksum are never offered.
        self.assertNotIn("0.1.5", [r.version for r in update.releases(fetch)])

    def _install(self, payload, checksum):
        d = Path(tempfile.mkdtemp())
        target = d / update.ASSET
        target.write_bytes(b"old")
        target.chmod(0o755)
        release = update.releases(lambda _u: [gh_release("v0.2.0")])[0]
        files = {release.asset_url: payload, release.checksum_url: checksum}
        seen = []
        update.install(release, progress=lambda d, t: seen.append((d, t)), target=target,
                       opener=lambda url: Response(files[url]))
        return target, seen

    def test_installs_a_verified_download_in_place(self):
        new = b"new appimage" * 1000
        target, seen = self._install(new, (hashlib.sha256(new).hexdigest() + "  " + update.ASSET + "\n").encode())
        self.assertEqual(target.read_bytes(), new)
        self.assertTrue(target.stat().st_mode & 0o111)
        self.assertEqual(seen[-1], (len(new), len(new)))
        self.assertEqual([p.name for p in target.parent.iterdir()], [update.ASSET])

    def test_refuses_a_download_that_does_not_match(self):
        with self.assertRaises(update.UpdateError):
            self._install(b"tampered", (hashlib.sha256(b"other").hexdigest()).encode())

    def test_refuses_a_bad_checksum_file(self):
        with self.assertRaises(update.UpdateError):
            self._install(b"x", b"<html>not found</html>")


if __name__ == "__main__":
    unittest.main()
