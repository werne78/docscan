"""Background folder watcher using Watchdog with file-write stability debouncing."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from docscan.pipeline import DocScanPipeline

logger = logging.getLogger("docscan.watcher")


def wait_until_file_stable(path: Path, *, check_interval: float = 0.5, stable_checks: int = 2, timeout: float = 60.0) -> bool:
    """Wait until a newly written PDF stops growing and can be opened for reading."""
    deadline = time.monotonic() + timeout
    last_size = -1
    consecutive = 0

    while time.monotonic() < deadline:
        if not path.is_file():
            return False
        try:
            size = path.stat().st_size
            if size > 0 and size == last_size:
                # Verify file is not locked exclusively by scanner/writer
                with path.open("rb") as f:
                    f.read(16)
                consecutive += 1
                if consecutive >= stable_checks:
                    return True
            else:
                consecutive = 0
                last_size = size
        except OSError:
            consecutive = 0
        time.sleep(check_interval)
    return False


class _PDFEventHandler(FileSystemEventHandler):
    def __init__(self, pipeline: DocScanPipeline) -> None:
        super().__init__()
        self.pipeline = pipeline
        self._pending_lock = threading.Lock()
        self._pending: set[str] = set()

    def _handle_path(self, raw_path: str) -> None:
        path = Path(raw_path)
        if path.suffix.lower() != ".pdf" or path.name.startswith("."):
            return
        key = str(path.resolve())
        with self._pending_lock:
            if key in self._pending:
                return
            self._pending.add(key)

        thread = threading.Thread(target=self._stabilize_and_enqueue, args=(path, key), daemon=True)
        thread.start()

    def _stabilize_and_enqueue(self, path: Path, key: str) -> None:
        try:
            if wait_until_file_stable(path):
                self.pipeline.enqueue_watch_file(path)
        except Exception as exc:
            logger.warning("Watcher failed to enqueue %s: %s", path, exc)
        finally:
            with self._pending_lock:
                self._pending.discard(key)

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._handle_path(str(event.src_path))

    def on_moved(self, event: FileSystemEvent) -> None:
        if not event.is_directory and hasattr(event, "dest_path"):
            self._handle_path(str(event.dest_path))


class FolderWatcher:
    """Lifecycle wrapper around Watchdog Observer."""

    def __init__(self, pipeline: DocScanPipeline) -> None:
        self.pipeline = pipeline
        self._observer: Observer | None = None
        self._watched_dir: Path | None = None
        self._lock = threading.RLock()

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._observer is not None and self._observer.is_alive()

    @property
    def watched_dir(self) -> str:
        with self._lock:
            return str(self._watched_dir) if self._watched_dir else ""

    def start(self) -> None:
        with self._lock:
            self.stop()
            watch_dir = self.pipeline.watch_dir
            watch_dir.mkdir(parents=True, exist_ok=True)
            handler = _PDFEventHandler(self.pipeline)
            observer = Observer()
            observer.schedule(handler, str(watch_dir), recursive=False)
            observer.start()
            self._observer = observer
            self._watched_dir = watch_dir
            logger.info("Watching folder: %s", watch_dir)

    def stop(self) -> None:
        with self._lock:
            if self._observer is not None:
                self._observer.stop()
                self._observer.join(timeout=5.0)
                self._observer = None
                self._watched_dir = None

    def reload(self, enabled: bool) -> None:
        with self._lock:
            if enabled:
                self.start()
            else:
                self.stop()
