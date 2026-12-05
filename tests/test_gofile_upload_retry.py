"""Tests that a Gofile upload cut off mid-send is retried on another server."""

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import gofile_api  # noqa: E402
from gofile_api import GofileAPI  # noqa: E402

ABORTED = requests.exceptions.ConnectionError(
    "('Connection aborted.', ConnectionAbortedError(10053, ...))")


def ok_response():
    """A successful uploadfile response."""
    response = mock.Mock()
    response.status_code = 200
    response.raise_for_status.return_value = None
    response.json.return_value = {"status": "ok", "data": {"id": "file1"}}
    return response


class GofileUploadRetryTests(unittest.TestCase):
    """upload_file must move to a different server after a cut-off send."""

    def setUp(self) -> None:
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        self.path = os.path.join(directory, "com.example.app-1.0-release.apk")
        with open(self.path, "wb") as handle:
            handle.write(b"x" * 100_000)
        self.messages = []
        self.api = GofileAPI(api_token="token",
                             on_upload_retry=self.messages.append)
        patcher = mock.patch.object(gofile_api, "UPLOAD_RETRY_DELAY", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run(self, outcomes):
        """
        Upload with session.post replaced; each outcome is applied in turn.

        "cut" reads part of the body then drops; "late" reads it all then
        drops; "ok" reads it all and succeeds. Returns the URLs posted to.
        """
        urls = []
        queue = list(outcomes)

        def fake_post(url, data=None, **_kwargs):
            urls.append(url)
            outcome = queue.pop(0)
            if outcome == "cut":
                data.read(8192)
                raise ABORTED
            while data.read(8192):
                pass
            if outcome == "late":
                raise ABORTED
            return ok_response()

        with mock.patch.object(self.api.session, "post", fake_post):
            result = self.api.upload_file(self.path, folder_id="folder")
        return result, urls

    def test_cut_off_upload_retries_on_next_region(self) -> None:
        result, urls = self._run(["cut", "ok"])
        self.assertEqual(result, {"id": "file1"})
        self.assertEqual(urls, [
            "https://upload.gofile.io/uploadfile",
            "https://upload-na-nyc.gofile.io/uploadfile",
        ])
        self.assertEqual(len(self.messages), 1)
        self.assertIn("na-nyc", self.messages[0])

    def test_gives_up_after_every_region(self) -> None:
        with self.assertRaises(requests.exceptions.ConnectionError):
            self._run(["cut", "cut", "cut", "cut"])
        self.assertEqual(len(self.messages), 3)

    def test_drop_after_full_body_is_not_retried(self) -> None:
        """The server may have stored the file, so a retry could duplicate it."""
        with self.assertRaises(requests.exceptions.ConnectionError):
            self._run(["late"])
        self.assertEqual(self.messages, [])


if __name__ == "__main__":
    unittest.main()
