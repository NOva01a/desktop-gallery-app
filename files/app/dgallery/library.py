"""Folder scanning and media metadata."""
from __future__ import annotations

import datetime as dt
import os
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from .utils import BACKUP_DIR_NAME, media_kind

PROJECT_ASSET_DIRS = ("Videos", "Images", "Audio", "Image sequences")

from PIL import Image


@dataclass
class MediaItem:
    path: str
    kind: str                    # "photo" | "video" | "audio"
    date: dt.datetime
    size: int
    mtime: float
    album: str                   # folder path relative to library root ("" = root)
    duration: float | None = None  # filled in lazily for videos
    extra: dict = field(default_factory=dict)

    @property
    def name(self) -> str:
        return os.path.basename(self.path)


def _exif_date(path: str) -> dt.datetime | None:
    try:
        with Image.open(path) as im:
            ex = im.getexif()
            raw = None
            try:
                raw = ex.get_ifd(0x8769).get(0x9003)  # DateTimeOriginal
            except Exception:
                pass
            raw = raw or ex.get(0x0132)  # DateTime
            if raw:
                return dt.datetime.strptime(str(raw).strip()[:19], "%Y:%m:%d %H:%M:%S")
    except Exception:
        return None
    return None


def scan_folder(root: str, recursive: bool = True, stop=lambda: False):
    root_p = Path(root)
    items: list[MediaItem] = []
    for dirpath, dirnames, filenames in os.walk(root):
        if stop():
            break
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != BACKUP_DIR_NAME
                       and not d.startswith("$")]
        if not recursive:
            dirnames[:] = []
        rel = os.path.relpath(dirpath, root_p)
        album = "" if rel == "." else rel
        for fn in filenames:
            kind = media_kind(fn)
            if not kind:
                continue
            fp = os.path.join(dirpath, fn)
            try:
                st = os.stat(fp)
            except OSError:
                continue
            date = None
            if kind == "photo" and fn.lower().endswith((".jpg", ".jpeg", ".tif", ".tiff", ".webp")):
                date = _exif_date(fp)
            if date is None:
                date = dt.datetime.fromtimestamp(st.st_mtime)
            items.append(MediaItem(fp, kind, date, st.st_size, st.st_mtime, album))
    items.sort(key=lambda it: (it.date, it.path), reverse=True)
    return items


class ScanWorker(QObject):
    finished = Signal(str, list)

    def __init__(self, root: str):
        super().__init__()
        self.root = root
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        items = scan_folder(self.root, stop=lambda: self._stop)
        if not self._stop:
            self.finished.emit(self.root, items)


class Scanner(QObject):
    """Runs scans on a background thread; only the newest scan reports back."""
    scanned = Signal(str, list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread: QThread | None = None
        self._worker: ScanWorker | None = None
        self._old = []

    def scan(self, root: str):
        if self._worker:
            self._worker.stop()
        th = QThread()
        wk = ScanWorker(root)
        wk.moveToThread(th)
        th.started.connect(wk.run)
        wk.finished.connect(self._done)
        wk.finished.connect(th.quit)
        self._old.append((th, wk))
        th.finished.connect(lambda t=th: self._cleanup(t))
        self._thread, self._worker = th, wk
        th.start()

    def _cleanup(self, th):
        self._old = [(t, w) for (t, w) in self._old if t is not th]

    def _done(self, root, items):
        if self.sender() is self._worker:
            self.scanned.emit(root, items)

    def shutdown(self):
        for th, wk in list(self._old):
            wk.stop()
            th.quit()
            th.wait(3000)
