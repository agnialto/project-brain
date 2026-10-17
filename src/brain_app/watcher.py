"""Watches every registered project for notes waiting on a human, so the tray can say so without anyone looking."""
import threading
from pathlib import Path

from brain import summary
from brain.marker import marker_in
from brain.paths import brain_home
from brain.project import Project
from brain.registry import Registry


class ReviewWatcher:
    def __init__(self, callback, interval: float = 8.0):
        self._callback, self._interval = callback, interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._notified: dict | None = None  # what the callback last heard, so it fires on change only
        self.total = 0

    def poll_once(self) -> dict[str, int]:
        """{project id: how many items wait}, leaving out projects with nothing waiting. A broken project is skipped."""
        reg = Registry.open(brain_home())
        rows = reg.list() if reg else []
        if reg:
            reg.close()
        waiting = {}
        for row in rows:
            folder = next((Path(p) for p in row["paths"] if marker_in(Path(p)).is_file()), None)
            try:
                project = Project(brain_home(), row["id"], folder)
            except Exception:  # nosec B112 - a broken project is skipped
                continue
            try:
                count = summary.review_count(project)
            except Exception:
                count = 0
            finally:
                project.close()
            if count:
                waiting[row["id"]] = count
        self.total = sum(waiting.values())
        return waiting

    def _run(self) -> None:
        while not self._stop.is_set():
            snapshot = self.poll_once()
            if snapshot != self._notified:
                self._notified = snapshot
                try:
                    self._callback(sum(snapshot.values()), snapshot)
                except Exception:  # nosec B110
                    pass  # a failing listener must not stop the watching
            self._stop.wait(self._interval)

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="brain-watcher", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
