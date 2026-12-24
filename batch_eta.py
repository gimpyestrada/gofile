"""
Rough time-remaining estimate for a batch of uploads.

Files upload one after another, each to all of its hosts in parallel, so a
file takes as long as its slowest host. The estimate is the bytes left
divided by the batch's average pace so far. That pace covers everything done
per file (folder creation, checksums, link lookups), not only the transfer.
"""

import threading
import time
from datetime import datetime, timedelta
from typing import Callable, Dict, Optional

HOSTS = ("gofile", "buzzheavier", "pixeldrain", "apkadmin")

# The first seconds of a batch are mostly setup and socket buffering, so a
# pace taken from them would be wildly off.
MIN_SAMPLE_SECONDS = 10


def format_time_left(seconds: float) -> str:
    """Format a duration as approximate, minute-level text."""
    minutes = round(seconds / 60)
    if minutes < 1:
        return "Less than a minute left"
    if minutes < 60:
        return f"About {minutes} min left"
    hours, minutes = divmod(minutes, 60)
    return f"About {hours} h {minutes} min left"


def format_finish_time(seconds: float, now: datetime) -> str:
    """Format the finish time, with the weekday if it is not today."""
    finish = now + timedelta(seconds=seconds)
    text = finish.strftime("%I:%M %p").lstrip("0")
    if finish.date() != now.date():
        text = f"{finish.strftime('%a')} {text}"
    return text


class BatchEta:
    """Track a batch's pace. Safe to call from any thread."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        """Create an idle tracker; clock is replaceable for tests."""
        self._clock = clock
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        """Forget the batch, so describe() returns an empty string."""
        with self._lock:
            self._position = 0
            self._total = 0
            self._done_bytes = 0
            self._done_seconds = 0.0
            self._pending_bytes = 0
            self._file_size = 0
            self._file_started: Optional[float] = None
            # Bytes sent per host still working on the current file.
            self._sent: Dict[str, int] = {}

    def start_file(self, size: int, pending_bytes: int,
                   position: int, total: int) -> None:
        """
        Begin timing a file.

        Parameters
        ----------
        size : int
            Size of this file in bytes.
        pending_bytes : int
            Combined size of the files still to upload after this one.
        position, total : int
            The "file X of Y" numbers for this file.
        """
        with self._lock:
            self._file_size = size
            self._pending_bytes = pending_bytes
            self._position = position
            self._total = total
            self._file_started = self._clock()
            self._sent = {host: 0 for host in HOSTS}

    def record(self, host: str, bytes_sent: int) -> None:
        """Note how much of the current file a host has received."""
        with self._lock:
            if host in self._sent:
                self._sent[host] = bytes_sent

    def finish_host(self, host: str) -> None:
        """Stop waiting on a host that uploaded, failed or was skipped."""
        with self._lock:
            self._sent.pop(host, None)

    def finish_file(self, uploaded: bool) -> None:
        """
        End the current file.

        A file that reached no host is left out of the pace: failing at once
        would otherwise look like an extremely fast upload.
        """
        with self._lock:
            if self._file_started is None:
                return
            if uploaded:
                self._done_bytes += self._file_size
                self._done_seconds += self._clock() - self._file_started
            self._file_started = None
            self._file_size = 0
            self._sent = {}

    def seconds_left(self) -> Optional[float]:
        """Return the estimated seconds left, or None if not known yet."""
        with self._lock:
            sent = 0
            elapsed = self._done_seconds
            if self._file_started is not None:
                # The slowest host decides when the file is finished.
                sent = min(self._sent.values(), default=self._file_size)
                elapsed += self._clock() - self._file_started
            transferred = self._done_bytes + sent
            if transferred <= 0 or elapsed < MIN_SAMPLE_SECONDS:
                return None
            bytes_left = self._file_size - sent + self._pending_bytes
            return bytes_left * elapsed / transferred

    def describe(self, now: Optional[datetime] = None) -> str:
        """Return the line to show in the window; empty when idle."""
        with self._lock:
            position, total = self._position, self._total
        if not position:
            return ""

        prefix = f"File {position} of {total}"
        seconds = self.seconds_left()
        if seconds is None:
            return f"{prefix} · Estimating time left..."
        finish = format_finish_time(seconds, now or datetime.now())
        return (f"{prefix} · {format_time_left(seconds)} "
                f"(done around {finish})")
