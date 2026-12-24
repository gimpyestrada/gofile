"""Tests for the batch time-remaining estimate."""

import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from batch_eta import (  # noqa: E402
    BatchEta, format_finish_time, format_time_left)
from drag_drop_uploader import DragDropUploader  # noqa: E402


class BatchEtaTests(unittest.TestCase):
    """The estimate follows the measured pace of the slowest host."""

    def setUp(self) -> None:
        self.now = 0.0
        self.eta = BatchEta(clock=lambda: self.now)

    def _start(self, size: int, pending: int, *hosts: str) -> None:
        """Start a file that uploads only to the given hosts."""
        self.eta.start_file(size, pending, 1, 2)
        for host in {"gofile", "buzzheavier", "pixeldrain",
                     "apkadmin"} - set(hosts):
            self.eta.finish_host(host)

    def test_idle_shows_nothing(self) -> None:
        self.assertEqual(self.eta.describe(), "")

    def test_unknown_until_there_is_a_sample(self) -> None:
        self._start(1000, 0, "gofile")
        self.now = 5
        self.eta.record("gofile", 100)
        self.assertIsNone(self.eta.seconds_left())
        self.assertIn("Estimating", self.eta.describe())

    def test_slowest_host_sets_the_pace(self) -> None:
        self._start(1000, 3000, "gofile", "buzzheavier")
        self.now = 20
        self.eta.record("gofile", 800)
        self.eta.record("buzzheavier", 200)
        # 200 bytes in 20 s, 3800 bytes left.
        self.assertAlmostEqual(self.eta.seconds_left(), 380)

    def test_failed_host_no_longer_holds_the_estimate_back(self) -> None:
        self._start(1000, 0, "gofile", "buzzheavier")
        self.now = 20
        self.eta.record("gofile", 500)
        self.eta.finish_host("buzzheavier")
        self.assertAlmostEqual(self.eta.seconds_left(), 20)

    def test_pace_carries_over_to_the_next_file(self) -> None:
        self._start(1000, 500, "gofile")
        self.now = 100
        self.eta.finish_file(uploaded=True)
        self._start(500, 0, "gofile")
        self.assertAlmostEqual(self.eta.seconds_left(), 50)

    def test_file_that_reached_no_host_does_not_affect_pace(self) -> None:
        self._start(1000, 1000, "gofile")
        self.now = 15
        self.eta.finish_file(uploaded=False)
        self.assertIsNone(self.eta.seconds_left())

    def test_progress_outside_a_batch_is_ignored(self) -> None:
        """The per-host Retry buttons report progress with no batch."""
        self.eta.record("gofile", 100)
        self.eta.finish_file(uploaded=True)
        self.assertEqual(self.eta.describe(), "")

    def test_formatting(self) -> None:
        self.assertEqual(format_time_left(20), "Less than a minute left")
        self.assertEqual(format_time_left(720), "About 12 min left")
        self.assertEqual(format_time_left(3599), "About 1 h 0 min left")
        self.assertEqual(format_time_left(4800), "About 1 h 20 min left")
        now = datetime(2026, 12, 24, 23, 0)
        self.assertEqual(format_finish_time(600, now), "11:10 PM")
        self.assertEqual(format_finish_time(7500, now), "Fri 1:05 AM")


class QueueEtaTests(unittest.TestCase):
    """The queue feeds the estimate with only the files to upload."""

    def test_queue_and_real_upload_drive_the_estimate(self) -> None:
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        paths = []
        for index, size in enumerate((100, 5000, 300)):
            path = os.path.join(directory, f"com.a{index}-1.0-release.apk")
            with open(path, "wb") as handle:
                handle.write(b"x" * size)
            paths.append(path)

        app = DragDropUploader()
        app.log = lambda *a, **k: None
        for host in ("gofile", "buzzheavier", "pixeldrain", "apkadmin"):
            toggle = mock.Mock()
            toggle.get.return_value = host == "gofile"
            setattr(app, f"{host}_enabled", toggle)
        app.api = app.root_folder_id = "x"
        app.duplicate_decisions[paths[1]] = {"gofile": "skip"}
        app.upload_queue.extend(paths)

        clock = [0.0]
        app.batch_eta = BatchEta(clock=lambda: clock[0])
        seen = []

        def upload(path, *_args):
            size = os.path.getsize(path)
            clock[0] += 50
            app._make_progress_callback("gofile")(size // 2, size)
            # Disabled hosts finish on their own threads; settle them here
            # so the reading does not depend on thread timing.
            for host in ("buzzheavier", "pixeldrain", "apkadmin"):
                app.batch_eta.finish_host(host)
            seen.append((app.batch_eta.describe().split(" · ")[0],
                         app.batch_eta.seconds_left()))
            clock[0] += 50
            return "https://gofile.io/d/x"

        app._upload_to_gofile = upload
        app._process_upload_queue()

        # File 1: 50 of 100 bytes in 50 s, 50 + 300 left (not the 5000).
        # File 2: 100 + 150 bytes in 150 s, 150 left.
        self.assertEqual(seen, [("File 1 of 2", 350.0),
                                ("File 2 of 2", 90.0)])
        self.assertEqual(app.batch_eta.describe(), "")


if __name__ == "__main__":
    unittest.main()
