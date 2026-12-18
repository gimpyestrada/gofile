"""Tests for the end-of-queue offer to retry failed uploads."""

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import drag_drop_uploader  # noqa: E402
from drag_drop_uploader import DragDropUploader  # noqa: E402


class RetryFailedTests(unittest.TestCase):
    """Failed files are offered once at the end, and only to failed hosts."""

    def setUp(self) -> None:
        self.app = DragDropUploader()
        self.app.log = lambda *a, **k: None
        self.app.root = None
        self.app._clear_duplicate_state = lambda: None
        # Not the main thread's job in tests: run GUI actions inline.
        self.app._run_on_gui_thread = lambda action: action()

    def _run_queue(self, results):
        """Drain a queue whose upload_file returns the given failed hosts."""
        for path in results:
            self.app.upload_queue.append(path)
        self.app.upload_file = lambda path: results[path]
        offered = []
        self.app._offer_retry_failed = offered.append
        self.app._process_upload_queue()
        return offered

    def test_only_failed_files_are_offered(self) -> None:
        offered = self._run_queue({
            "ok.apk": set(),
            "bad.apk": {"gofile"},
            "none.apk": None,  # e.g. a mocked or legacy return
        })
        self.assertEqual(offered, [{"bad.apk": {"gofile"}}])

    def test_nothing_offered_when_all_succeed(self) -> None:
        self.assertEqual(self._run_queue({"ok.apk": set()}), [])

    def test_nothing_offered_after_abort(self) -> None:
        self.app.abort_uploading = True
        self.assertEqual(self._run_queue({"bad.apk": {"gofile"}}), [])

    def test_yes_requeues_with_other_hosts_skipped(self) -> None:
        enqueued = []
        self.app._enqueue_files = enqueued.append
        with mock.patch.object(drag_drop_uploader.messagebox, "askyesno",
                               return_value=True):
            self.app._offer_retry_failed({"bad.apk": {"gofile", "pixeldrain"}})
        self.assertEqual(enqueued, [["bad.apk"]])
        self.assertEqual(self.app.duplicate_decisions["bad.apk"],
                         {"buzzheavier": "skip", "apkadmin": "skip"})
        self.assertIn("bad.apk", self.app.scanned_files)

    def test_requeued_file_uploads_without_a_new_scan(self) -> None:
        """Through the real queue: no rescan, and the skips are in place."""
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        path = os.path.join(directory, "com.a-1.0-release.apk")
        with open(path, "wb") as handle:
            handle.write(b"apk")

        seen = []
        self.app.upload_file = lambda p: seen.append(
            dict(self.app.duplicate_decisions.get(p, {}))) or set()
        self.app._batch_scan_and_prompt = mock.Mock()
        self.app._requeue_failed({path: {"gofile"}})
        self.app.queue_thread.join(timeout=5)

        self.app._batch_scan_and_prompt.assert_not_called()
        self.assertEqual(seen, [{"buzzheavier": "skip", "pixeldrain": "skip",
                                 "apkadmin": "skip"}])

    def test_retry_batch_does_not_clear_links(self) -> None:
        """A retry continues the batch: clear_all must not run."""
        self.app.root = mock.Mock()
        self.app.clear_all = mock.Mock()
        self.app.retrying_files.add("bad.apk")
        self._run_queue({"bad.apk": set()})
        self.app.clear_all.assert_not_called()

    def test_fresh_batch_still_clears_links(self) -> None:
        self.app.root = mock.Mock()
        self.app.clear_all = mock.Mock()
        self._run_queue({"new.apk": set()})
        self.app.clear_all.assert_called_once()

    def test_retry_restores_links_of_hosts_that_succeeded(self) -> None:
        """Through the real upload_file: skipped hosts keep their links."""
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        path = os.path.join(directory, "com.a-1.0-release.apk")
        with open(path, "wb") as handle:
            handle.write(b"apk")

        entries = {}
        for host in ("gofile", "buzzheavier", "pixeldrain", "apkadmin"):
            entry = mock.Mock()
            entries[host] = entry
            setattr(self.app, f"{host}_link_entry", entry)
        self.app.update_file_info = lambda p: None
        self.app.update_status = lambda s: None
        self.app.uploaded_links[path] = {
            "buzzheavier": "https://bh/1", "pixeldrain": "https://pd/1",
            "apkadmin": "https://ak/1"}
        self.app.api = self.app.root_folder_id = "x"
        self.app.buzzheavier_api = self.app.pixeldrain_api = None
        self.app.apkadmin_api = None
        self.app._upload_to_gofile = lambda *a: "https://gf/1"
        self.app._requeue_failed = lambda f: None  # unused here
        self.app.duplicate_decisions[path] = {
            "buzzheavier": "skip", "pixeldrain": "skip", "apkadmin": "skip"}
        self.app.retrying_files.add(path)

        failed = self.app.upload_file(path)

        self.assertEqual(failed, set())
        entries["buzzheavier"].insert.assert_called_with(0, "https://bh/1")
        entries["pixeldrain"].insert.assert_called_with(0, "https://pd/1")
        entries["apkadmin"].insert.assert_called_with(0, "https://ak/1")
        self.assertEqual(self.app.uploaded_links[path], {
            "gofile": "https://gf/1", "buzzheavier": "https://bh/1",
            "pixeldrain": "https://pd/1", "apkadmin": "https://ak/1"})
        self.assertNotIn(path, self.app.retrying_files)

    def test_no_leaves_queue_alone(self) -> None:
        self.app._enqueue_files = mock.Mock()
        with mock.patch.object(drag_drop_uploader.messagebox, "askyesno",
                               return_value=False):
            self.app._offer_retry_failed({"bad.apk": {"gofile"}})
        self.app._enqueue_files.assert_not_called()
        self.assertNotIn("bad.apk", self.app.duplicate_decisions)


if __name__ == "__main__":
    unittest.main()
