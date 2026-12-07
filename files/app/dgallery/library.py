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
    album: str                   # folder path relative to its gallery folder ("" = directly in it)
    duration: float | None = None  # filled in lazily for videos
    extra: dict = field(default_factory=dict)
    root: str = ""               # the gallery folder (one of the folders added to the gallery) it was found in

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


def scan_folder(root: str, recursive: bool = True, stop=lambda: False, hidden=frozenset()):
    """hidden: subfolders (paths relative to root, os.path.normcase'd; "" = the root itself) whose own
    files are left out. Their subfolders are still scanned: each folder is hidden on its own."""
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
        if hidden and os.path.normcase(album) in hidden:
            continue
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
            items.append(MediaItem(fp, kind, date, st.st_size, st.st_mtime, album, root=str(root)))
    items.sort(key=lambda it: (it.date, it.path), reverse=True)
    return items


def scan_folders(roots, stop=lambda: False, hidden=None):
    """Scan every gallery folder (with its subfolders). A file is listed once even if folders overlap.
    hidden: {root: set of subfolders to leave out} (see scan_folder)."""
    seen: set[str] = set()
    items: list[MediaItem] = []
    for root in roots:
        if stop():
            break
        if not os.path.isdir(root):
            continue                      # e.g. an unplugged drive: keep it in the list, show nothing
        hid = frozenset(os.path.normcase(h) for h in (hidden or {}).get(root, ()))
        for it in scan_folder(root, stop=stop, hidden=hid):
            key = os.path.normcase(it.path)
            if key not in seen:
                seen.add(key)
                items.append(it)
    items.sort(key=lambda it: (it.date, it.path), reverse=True)
    return items


def folder_labels(roots) -> dict[str, str]:
    """A short, unique display name per gallery folder: its own name ("Videos"), with " (2)" … added
    when two folders share a name. Also what AI tools see instead of the full path."""
    out: dict[str, str] = {}
    used: dict[str, int] = {}
    for r in roots:
        base = os.path.basename(os.path.normpath(r)) or os.path.splitdrive(r)[0] or r
        n = used.get(base.lower(), 0) + 1
        used[base.lower()] = n
        out[r] = base if n == 1 else f"{base} ({n})"
    return out


def root_of(path: str, roots) -> str | None:
    """The gallery folder that contains path (the deepest one if they're nested), or None."""
    best = None
    try:
        a = os.path.normcase(os.path.abspath(path))
    except (TypeError, ValueError):
        return None
    for r in roots:
        b = os.path.normcase(os.path.abspath(r))
        try:
            if os.path.commonpath([a, b]) == b and (best is None or len(b) > len(os.path.abspath(best))):
                best = r
        except ValueError:                # different drives on Windows
            continue
    return best


class ScanWorker(QObject):
    finished = Signal(object, list)

    def __init__(self, roots, hidden=None):
        super().__init__()
        self.roots = tuple(roots)
        self.hidden = {r: set(v) for r, v in (hidden or {}).items()}
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        items = scan_folders(self.roots, stop=lambda: self._stop, hidden=self.hidden)
        if not self._stop:
            self.finished.emit(self.roots, items)


class Scanner(QObject):
    """Runs scans on a background thread; only the newest scan reports back."""
    scanned = Signal(object, list)        # (tuple of gallery folders, items)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread: QThread | None = None
        self._worker: ScanWorker | None = None
        self._old = []

    def scan(self, roots, hidden=None):
        if self._worker:
            self._worker.stop()
        th = QThread()
        wk = ScanWorker(roots, hidden)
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
