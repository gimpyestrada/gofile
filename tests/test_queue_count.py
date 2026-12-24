"""Tests for the "Processing file X of Y" count in the upload queue."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from drag_drop_uploader import DragDropUploader  # noqa: E402


class QueueCountTests(unittest.TestCase):
    """Only files that some enabled host still needs are counted."""

    def setUp(self) -> None:
        self.app = DragDropUploader()
        self.app.root = None
        self.messages = []
        self.app.log = lambda message, *a, **k: self.messages.append(message)
        self._enable("gofile", "buzzheavier")

    def _enable(self, *enabled: str) -> None:
        """Turn on exactly the given hosts."""
        for host in ("gofile", "buzzheavier", "pixeldrain", "apkadmin"):
            toggle = mock.Mock()
            toggle.get.return_value = host in enabled
            setattr(self.app, f"{host}_enabled", toggle)

    def _run_queue(self, paths, upload=lambda path: set()):
        """Drain the queue and return the "Processing file" messages."""
        self.app.upload_queue.extend(paths)
        self.app.upload_file = upload
        self.app._process_upload_queue()
        return [m for m in self.messages if m.startswith("Processing file")]

    def test_skipped_duplicates_are_not_counted(self) -> None:
        paths = [f"{n}.apk" for n in range(30)]
        needed = {paths[n] for n in (0, 7, 8, 20, 29)}
        for path in set(paths) - needed:
            self.app.duplicate_decisions[path] = {
                "gofile": "skip", "buzzheavier": "skip"}
        self.assertEqual(
            self._run_queue(paths),
            [f"Processing file {n} of 5" for n in range(1, 6)])

    def test_partial_duplicate_is_counted(self) -> None:
        """Skipped on one host but still uploading to another."""
        self.app.duplicate_decisions["a.apk"] = {"gofile": "skip"}
        self.assertEqual(self._run_queue(["a.apk"]),
                         ["Processing file 1 of 1"])

    def test_disabled_host_does_not_make_a_file_count(self) -> None:
        self._enable("gofile")
        self.app.duplicate_decisions["a.apk"] = {"gofile": "skip"}
        self.assertEqual(self._run_queue(["a.apk"]), [])

    def test_overwrite_and_upload_again_are_counted(self) -> None:
        self.app.duplicate_decisions["a.apk"] = {
            "gofile": "overwrite", "buzzheavier": "overwrite"}
        self.app.duplicate_decisions["b.apk"] = {
            "gofile": "upload_again", "buzzheavier": "upload_again"}
        self.assertEqual(
            self._run_queue(["a.apk", "b.apk"]),
            ["Processing file 1 of 2", "Processing file 2 of 2"])

    def test_total_grows_when_files_are_added_mid_queue(self) -> None:
        def upload(path):
            if path == "a.apk":
                self.app.upload_queue.append("b.apk")
            return set()

        self.assertEqual(
            self._run_queue(["a.apk"], upload),
            ["Processing file 1 of 1", "Processing file 2 of 2"])


if __name__ == "__main__":
    unittest.main()
