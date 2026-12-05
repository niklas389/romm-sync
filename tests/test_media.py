"""Choosing a game's images from RomM's data."""

import unittest

from romm_sync import media


class MediaTest(unittest.TestCase):
    def test_background_art_first_then_screenshot_then_cover(self):
        rom = {
            "path_cover_large": "/assets/romm/resources/roms/1/2/cover/big.png?ts=1",
            "merged_screenshots": ["/assets/romm/resources/roms/1/2/screenshots/0.jpg"],
            "ss_metadata": {"fanart_path": "roms/1/2/fanart/fanart.png", "logo_path": "roms/1/2/logo/logo.png"},
        }
        self.assertEqual(media.backdrop(rom), "/assets/romm/resources/roms/1/2/fanart/fanart.png")
        self.assertEqual(media.logo(rom), "/assets/romm/resources/roms/1/2/logo/logo.png")
        self.assertEqual(media.cover(rom), "/assets/romm/resources/roms/1/2/cover/big.png")
        rom["ss_metadata"] = {}
        self.assertEqual(media.backdrop(rom), "/assets/romm/resources/roms/1/2/screenshots/0.jpg")
        rom["merged_screenshots"] = []
        self.assertEqual(media.backdrop(rom), "/assets/romm/resources/roms/1/2/cover/big.png")

    def test_remote_urls_and_missing_metadata_are_ignored(self):
        rom = {"ss_metadata": None, "gamelist_metadata": {"fanart_path": "https://example.invalid/x.png"}}
        self.assertEqual(media.backdrop(rom), "")
        self.assertEqual(media.logo(rom), "")


class AssetUrlTest(unittest.TestCase):
    def test_cover_address_with_a_space_is_encoded(self):
        from romm_sync.api import _safe_path

        raw = "/assets/romm/resources/roms/12/115/cover/big.webp?ts=2026-11-16 21:36:11"
        self.assertEqual(_safe_path(raw), "/assets/romm/resources/roms/12/115/cover/big.webp?ts=2026-11-16%2021:36:11")
        self.assertEqual(_safe_path("/assets/a%20b.png"), "/assets/a%20b.png")  # not encoded twice

    def test_fetches_such_a_cover_from_the_server(self):
        from romm_sync.api import RommClient
        from tests.mock_server import MockRomm

        with MockRomm() as srv:
            srv.state.assets["/assets/romm/resources/roms/12/115/cover/big.webp"] = b"image"
            client = RommClient(srv.url, "t")
            data = client.fetch_asset("/assets/romm/resources/roms/12/115/cover/big.webp?ts=2026-11-16 21:36:11")
        self.assertEqual(data, b"image")


if __name__ == "__main__":
    unittest.main()
