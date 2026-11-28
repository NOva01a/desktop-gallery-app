"""Thumbnail generation with an on-disk cache.

Photos are decoded with Pillow on a thread pool. Video frames come from Qt Multimedia
(see qtgrab.py), which runs on the GUI thread's event loop.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading

import numpy as np
from PIL import Image, ImageOps
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from PySide6.QtGui import QImage

from . import cache
from .qtgrab import VideoGrabber
from .settings import settings

THUMB_SIZE = 320


def pil_to_qimage(im: Image.Image) -> QImage:
    if im.mode == "RGBA":
        data = im.tobytes()
        return QImage(data, im.width, im.height, im.width * 4, QImage.Format_RGBA8888).copy()
    if im.mode != "RGB":
        im = im.convert("RGB")
    data = im.tobytes()
    return QImage(data, im.width, im.height, im.width * 3, QImage.Format_RGB888).copy()


def ndarray_to_qimage(arr: np.ndarray) -> QImage:
    arr = np.ascontiguousarray(arr)
    h, w = arr.shape[:2]
    if arr.ndim == 3 and arr.shape[2] == 4:
        return QImage(arr.data, w, h, w * 4, QImage.Format_RGBA8888).copy()
    return QImage(arr.data, w, h, w * 3, QImage.Format_RGB888).copy()


def qimage_to_pil(img: QImage) -> Image.Image:
    img = img.convertToFormat(QImage.Format_RGB888)
    w, h = img.width(), img.height()
    bpl = img.bytesPerLine()
    buf = np.frombuffer(img.constBits(), dtype=np.uint8, count=bpl * h).reshape(h, bpl)
    return Image.fromarray(np.ascontiguousarray(buf[:, : w * 3]).reshape(h, w, 3))


def load_image(path: str, max_side: int | None = None) -> Image.Image:
    """Open a photo upright (EXIF orientation applied), optionally downscaled fast."""
    im = Image.open(path)
    if max_side and im.format == "JPEG":
        im.draft("RGB", (max_side, max_side))
    im = ImageOps.exif_transpose(im)
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGBA" if "A" in im.getbands() or im.mode == "P" else "RGB")
    if max_side and max(im.size) > max_side:
        im.thumbnail((max_side, max_side), Image.LANCZOS)
    return im


def _cache_key(path: str, mtime: float) -> str:
    return hashlib.sha1(f"{path}|{mtime}|v3".encode("utf-8", "surrogatepass")).hexdigest()


class _Emitter(QObject):
    ready = Signal(str, QImage, object)  # path, image, meta dict


class _PhotoTask(QRunnable):
    def __init__(self, loader: "ThumbnailLoader", path: str, mtime: float):
        super().__init__()
        self.loader, self.path, self.mtime = loader, path, mtime

    def run(self):
        meta = {}
        key = _cache_key(self.path, self.mtime)
        jpg = cache.folder("photos") / f"{key}.jpg"
        try:
            img = QImage(str(jpg)) if jpg.exists() else QImage()
            if not img.isNull():
                cache.touch(jpg)
            if img.isNull():
                im = load_image(self.path, max_side=THUMB_SIZE * 2)
                if im.mode == "RGBA":
                    bg = Image.new("RGB", im.size, (40, 40, 40))
                    bg.paste(im, mask=im.split()[3])
                    im = bg
                im = ImageOps.fit(im, (THUMB_SIZE, THUMB_SIZE), Image.LANCZOS)
                im.save(jpg, quality=85)
                img = pil_to_qimage(im)
        except Exception as e:  # unreadable file
            meta["error"] = str(e)
            img = QImage()
        self.loader._finish(self.path)
        self.loader.emitter.ready.emit(self.path, img, meta)


class ThumbnailLoader(QObject):
    thumbnailReady = Signal(str, QImage, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pool = QThreadPool()
        self.pool.setMaxThreadCount(settings().thumb_threads())
        self.emitter = _Emitter()
        self.emitter.ready.connect(self.thumbnailReady)
        self._pending: set[str] = set()
        self._lock = threading.Lock()
        self.grabber = VideoGrabber(self)
        self.grabber.frameGrabbed.connect(self._video_frame)
        self.grabber.jobDone.connect(self._video_done)
        self._video_jobs: dict[int, tuple[str, float]] = {}
        self._video_got: set[int] = set()

    def request(self, path: str, kind: str, mtime: float):
        with self._lock:
            if path in self._pending:
                return
            self._pending.add(path)
        if kind == "photo":
            self.pool.start(_PhotoTask(self, path, mtime))
            return
        if kind == "audio":
            from . import waveform
            wl = waveform.loader()
            if not getattr(self, "_wave_hooked", False):
                wl.ready.connect(self._audio_ready)
                self._wave_hooked = True
                self._audio_wanted = set()
            self._audio_wanted.add(path)
            wl.request(path)
            return
        # videos: use the cache if we can, otherwise ask Qt for a frame
        key = _cache_key(path, mtime)
        vdir = cache.folder("videos")
        jpg, meta_p = vdir / f"{key}.jpg", vdir / f"{key}.json"
        if jpg.exists():
            img = QImage(str(jpg))
            cache.touch(jpg)
            meta = {}
            try:
                meta = json.loads(meta_p.read_text())
            except Exception:
                pass
            if not img.isNull():
                self._finish(path)
                self.thumbnailReady.emit(path, img, meta)
                return
        jid = self.grabber.enqueue(path, lambda d: [min(1.0, d * 0.1)], max_side=THUMB_SIZE * 2)
        self._video_jobs[jid] = (path, mtime)

    def _audio_ready(self, path, peaks, dur):
        if path not in self._audio_wanted:
            return
        self._audio_wanted.discard(path)
        from . import theme, waveform
        self._finish(path)
        self.thumbnailReady.emit(path, waveform.thumbnail(peaks, THUMB_SIZE, theme.is_dark()),
                                 {"duration": dur} if dur else {"error": "no audio"})

    def _video_frame(self, jid, path, _idx, img: QImage):
        if jid not in self._video_jobs:
            return
        self._video_got.add(jid)
        _, mtime = self._video_jobs[jid]
        meta = {"duration": self.grabber.job.meta.get("duration") if self.grabber.job else None}
        try:
            im = ImageOps.fit(qimage_to_pil(img), (THUMB_SIZE, THUMB_SIZE), Image.LANCZOS)
            key = _cache_key(path, mtime)
            vdir = cache.folder("videos")
            im.save(vdir / f"{key}.jpg", quality=85)
            (vdir / f"{key}.json").write_text(json.dumps(meta))
            out = pil_to_qimage(im)
        except Exception as e:
            meta["error"] = str(e)
            out = QImage()
        self.thumbnailReady.emit(path, out, meta)

    def _video_done(self, jid, path, meta):
        self._video_jobs.pop(jid, None)
        self._finish(path)
        if jid not in self._video_got:     # failed to get any frame
            self.thumbnailReady.emit(path, QImage(), meta)
        self._video_got.discard(jid)

    def _finish(self, path):
        with self._lock:
            self._pending.discard(path)

    def clear_queue(self):
        self.pool.clear()
        self.grabber.cancel_all()
        self._video_jobs.clear()
        with self._lock:
            self._pending.clear()

    def invalidate(self, path: str):
        """Called after a file is edited so the new thumbnail is generated."""
        with self._lock:
            self._pending.discard(path)
