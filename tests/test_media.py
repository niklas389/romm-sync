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


if __name__ == "__main__":
    unittest.main()
