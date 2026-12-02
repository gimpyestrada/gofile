"""
Tests for the per-file upload summary and the root folder scan.

Both were found in a real 30-file batch: every skipped duplicate was
logged as "Upload failed on all enabled host", and a package without dots
in its name was never mapped, so its duplicate went undetected.
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from drag_drop_uploader import DragDropUploader  # noqa: E402

summarize = DragDropUploader._summarize_upload_states


class SummaryTests(unittest.TestCase):
    """Skipped hosts are neither successes nor failures."""

    def test_all_skipped_is_not_a_failure(self) -> None:
        level, message = summarize(["skipped"] * 4)
        self.assertEqual(level, "INFO")
        self.assertNotIn("failed", message.lower())

    def test_success_with_skips_is_complete(self) -> None:
        level, message = summarize(["success", "skipped", "skipped", "skipped"])
        self.assertEqual(level, "SUCCESS")
        self.assertEqual(message, "Upload complete to 1 host!")

    def test_partial_failure_counts_only_attempted_hosts(self) -> None:
        level, message = summarize(["success", "failed", "skipped", "skipped"])
        self.assertEqual(level, "WARNING")
        self.assertIn("1/2 hosts", message)

    def test_every_attempt_failed(self) -> None:
        level, _ = summarize(["failed", "skipped", "skipped", "skipped"])
        self.assertEqual(level, "ERROR")


class _RootListingAPI:
    """Root folder holding a dotted package, a dotless one and a version."""

    def get_content(self, _folder_id):
        return {"children": {
            "p1": {"type": "folder", "name": "com.estrada777.boat"},
            "p2": {"type": "folder", "name": "worldscrossingacademy"},
            "v1": {"type": "folder", "name": "com.estrada777.boat-1.1.1"},
            "f1": {"type": "file", "name": "stray.apk"},
        }}


class FolderStructureTests(unittest.TestCase):
    """A fresh root scan maps every package folder, dots or not."""

    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.app = DragDropUploader()
        self.app.log = lambda *a, **k: None
        self.app.FOLDER_CACHE_FILE = os.path.join(self.dir, "cache.json")
        self.app.cache_data = None

    def test_dotless_package_is_mapped(self) -> None:
        mapping = {}
        self.app.build_folder_structure_for_host(
            "gofile", _RootListingAPI(), "root", mapping)
        self.assertEqual(mapping, {"com.estrada777.boat": "p1",
                                   "worldscrossingacademy": "p2"})


if __name__ == "__main__":
    unittest.main()
