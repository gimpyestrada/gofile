"""
Tests for Gofile rate-limit handling.

Gofile enforces undisclosed per-endpoint limits and bans IPs that keep
exceeding them, so these cover the three places a batch upload used to
trip them: unretried API calls, repeated scan listings, and the queue
starting uploads before the scan's decisions existed.
"""

import os
import sys
import threading
import time
import unittest
from unittest import mock

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from drag_drop_uploader import DragDropUploader  # noqa: E402
from gofile_api import (  # noqa: E402
    GofileAPI,
    GofileHTTPError,
    RateLimitException,
)


def _response(status_code: int, body=None) -> mock.Mock:
    """Build a fake requests.Response with the given status and JSON body."""
    response = mock.Mock()
    response.status_code = status_code
    response.json.return_value = body or {"status": "ok", "data": {"id": "x"}}
    if status_code >= 400:
        response.raise_for_status.side_effect = requests.exceptions.HTTPError(
            str(status_code))
    else:
        response.raise_for_status.return_value = None
    return response


class GofileRetryTests(unittest.TestCase):
    """Every api.gofile.io call backs off on 429 instead of failing."""

    def setUp(self) -> None:
        self.api = GofileAPI(api_token="t")
        sleep_patch = mock.patch("gofile_api.time.sleep")
        self.sleep = sleep_patch.start()
        self.addCleanup(sleep_patch.stop)

    def test_get_content_retries_after_429(self) -> None:
        """The scan's listing call recovers from a transient 429."""
        self.api.session.get = mock.Mock(
            side_effect=[_response(429), _response(200)])
        self.assertEqual(self.api.get_content("folder"), {"id": "x"})
        self.assertEqual(self.api.session.get.call_count, 2)
        self.sleep.assert_called_once()

    def test_backoff_is_reported_to_callback(self) -> None:
        """A windowed build has no console; the GUI needs the notice."""
        notices = []
        self.api.on_rate_limit = lambda *args: notices.append(args)
        self.api.session.get = mock.Mock(
            side_effect=[_response(429), _response(200)])
        self.api.get_content("folder")
        self.assertEqual(notices, [(5, 1, 3)])

    def test_persistent_429_raises_rate_limit(self) -> None:
        """After the retries run out the caller sees RateLimitException."""
        self.api.session.get = mock.Mock(return_value=_response(429))
        with self.assertRaises(RateLimitException):
            self.api.get_content("folder")
        self.assertEqual(self.api.session.get.call_count, 4)

    def test_mutations_also_retry_after_429(self) -> None:
        """A 429 means nothing ran, so even POST is safe to reissue."""
        self.api.session.post = mock.Mock(
            side_effect=[_response(429), _response(200)])
        self.api.create_folder("parent", "name")
        self.assertEqual(self.api.session.post.call_count, 2)

    def test_post_not_reissued_after_connection_error(self) -> None:
        """A dropped createFolder may have run; repeating could duplicate."""
        self.api.session.post = mock.Mock(
            side_effect=requests.exceptions.ConnectionError("reset"))
        with self.assertRaises(GofileHTTPError):
            self.api.create_folder("parent", "name")
        self.assertEqual(self.api.session.post.call_count, 1)

    def test_get_reissued_after_connection_error(self) -> None:
        self.api.session.get = mock.Mock(side_effect=[
            requests.exceptions.ConnectionError("reset"), _response(200)])
        self.assertEqual(self.api.get_content("folder"), {"id": "x"})


class _Flag:
    """Stand-in for a tkinter BooleanVar."""

    def __init__(self, value):
        self._value = value

    def get(self):
        return self._value


class _CountingGofileAPI:
    """Records each folder listed; parent holds a version folder."""

    def __init__(self, fail_with=None, nest_files=False):
        self.calls = []
        self.fail_with = fail_with
        self.nest_files = nest_files

    def get_content(self, content_id, max_depth=None):
        self.calls.append(content_id)
        if self.fail_with:
            raise self.fail_with
        if content_id == "parent1":
            versions = {
                "ver1": {"type": "folder", "name": "com.a-1.0"},
                "ver2": {"type": "folder", "name": "com.a-2.0"},
            }
            if self.nest_files and max_depth == 2:
                # What Gofile returns for maxdepth=2 (checked against the
                # live API): each version folder carries its own files.
                versions["ver1"]["children"] = {
                    "f1": {"type": "file", "name": "com.a-1.0-release.apk"}}
                versions["ver2"]["children"] = {}
            return {"children": versions}
        return {"children": {}}


class ScanListingTests(unittest.TestCase):
    """The batch scan lists each folder once and reports failed checks."""

    def setUp(self) -> None:
        self.app = DragDropUploader()
        self.app.log = lambda *a, **k: None
        self.app.root = None
        self.app.SCAN_LISTING_DELAY = 0
        self.app.gofile_enabled = _Flag(True)
        self.app.buzzheavier_enabled = _Flag(False)
        self.app.pixeldrain_enabled = _Flag(False)
        self.app.buzzheavier_api = None
        self.app.pixeldrain_api = None
        self.app.root_folder_id = "root"
        self.app.folder_structure = {"com.a": "parent1"}

    def test_shared_parent_is_listed_once_per_batch(self) -> None:
        """Two versions of one package must not list the parent twice."""
        self.app.api = _CountingGofileAPI()
        self.app._batch_scan_duplicates(
            ["com.a-1.0-release.apk", "com.a-2.0-release.apk"])
        self.assertEqual(self.app.api.calls.count("parent1"), 1)

    def test_one_listing_per_package_when_files_are_nested(self) -> None:
        """maxdepth=2 answers folder and file questions in one call."""
        self.app.api = _CountingGofileAPI(nest_files=True)
        found = self.app._batch_scan_duplicates(
            ["com.a-1.0-release.apk", "com.a-2.0-release.apk"])
        self.assertEqual(self.app.api.calls, ["parent1"])
        self.assertEqual(found["com.a-1.0-release.apk"]["gofile"]["file_id"], "f1")
        # ver2 is empty, as a failed upload leaves it: not a duplicate.
        self.assertNotIn("com.a-2.0-release.apk", found)

    def test_renamed_file_in_version_folder_is_a_duplicate(self) -> None:
        """Same version under another name still counts, but Overwrite
        must not be pointed at a file with a different name."""
        api = _CountingGofileAPI(nest_files=True)
        original = api.get_content

        def with_renamed(content_id, max_depth=None):
            listing = original(content_id, max_depth)
            if content_id == "parent1":
                listing["children"]["ver2"]["children"] = {
                    "f2": {"type": "file", "name": "com.a-2.0-renamed.apk"}}
            return listing

        api.get_content = with_renamed
        self.app.api = api
        found = self.app._batch_scan_duplicates(["com.a-2.0-release.apk"])
        self.assertEqual(found["com.a-2.0-release.apk"]["gofile"],
                         {"folder_id": "ver2", "file_id": None})

    def test_rate_limited_check_is_reported_not_hidden(self) -> None:
        """A failed lookup must reach the dialog, not read as 'no dup'."""
        self.app.api = _CountingGofileAPI(
            fail_with=RateLimitException("429"))
        found = self.app._batch_scan_duplicates(["com.a-1.0-release.apk"])
        self.assertTrue(
            found["com.a-1.0-release.apk"]["gofile"]["check_failed"])


class QueueWaitTests(unittest.TestCase):
    """The queue waits for scan decisions however long the scan takes."""

    def setUp(self) -> None:
        self.app = DragDropUploader()
        self.app.log = lambda *a, **k: None
        self.app.root = None
        self.app._clear_duplicate_state = lambda: None
        self.app.scanning_in_progress = True
        self.app.scan_complete_event.clear()
        self.app.upload_queue.append("a.apk")

    def test_uploads_start_only_after_decisions_are_recorded(self) -> None:
        seen = []
        self.app.upload_file = lambda path: seen.append(
            dict(self.app.duplicate_decisions))

        def finish_later():
            time.sleep(0.2)
            self.app.duplicate_decisions["a.apk"] = {"gofile": "skip"}
            self.app._finish_scanning()

        threading.Thread(target=finish_later).start()
        self.app._process_upload_queue()
        self.assertEqual(seen, [{"a.apk": {"gofile": "skip"}}])

    def test_abort_releases_the_wait(self) -> None:
        """With no timeout, Abort is what keeps the wait from hanging."""
        self.app.upload_file = mock.Mock()
        self.app.abort_uploading = True
        self.app._process_upload_queue()
        self.app.upload_file.assert_not_called()


if __name__ == "__main__":
    unittest.main()
