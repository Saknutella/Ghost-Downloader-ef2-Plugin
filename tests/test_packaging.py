from __future__ import annotations

import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path

from scripts.build_pack import PACK_DIR, REPO_ROOT, buildZip


class TestPackaging(unittest.TestCase):
    def test_build_zip_matches_market_requirements(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "ef2_pack-1.0.0.zip"
            zipPath, digest, size = buildZip(PACK_DIR, out)

            self.assertEqual(zipPath, out)
            self.assertEqual(len(digest), 64)
            self.assertGreater(size, 0)

            with zipfile.ZipFile(zipPath) as zf:
                names = set(zf.namelist())
                self.assertIn("manifest.toml", names)
                self.assertIn("pack.py", names)
                self.assertIn("parser.py", names)
                self.assertIn("exporter.py", names)
                self.assertIn("task.py", names)
                self.assertIn("cards.py", names)
                self.assertIn("config.py", names)
                self.assertIn("page.py", names)
                self.assertIn("assets/icon.png", names)
                self.assertIn("assets/nav_dark.svg", names)
                self.assertIn("assets/nav_light.svg", names)
                self.assertFalse(any("__pycache__" in n or n.endswith(".pyc") for n in names))

                manifest = tomllib.loads(zf.read("manifest.toml").decode("utf-8"))
                pack = manifest["pack"]
                self.assertEqual(pack["id"], "ef2_pack")
                self.assertEqual(pack["entry"], "pack.py")
                self.assertEqual(pack["class"], "Ef2Pack")
                self.assertEqual(pack["dependencies"], ["http_pack"])

    def test_root_icon_in_sync_with_pack_icon(self) -> None:
        rootIcon = REPO_ROOT / "assets" / "icon.png"
        packIcon = PACK_DIR / "assets" / "icon.png"
        self.assertTrue(rootIcon.is_file())
        self.assertTrue(packIcon.is_file())
        self.assertEqual(rootIcon.read_bytes(), packIcon.read_bytes())


if __name__ == "__main__":
    unittest.main()
