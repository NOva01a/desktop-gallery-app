"""Audio waveforms (peak envelopes) decoded with Qt's own QAudioDecoder.

Used for audio thumbnails, the audio viewer and audio clips on the editing timeline.
Decoding goes through Qt Multimedia (like all other decoding), so nothing extra has to load.
Peaks are cached on disk (cache/waves) so a file is only decoded once.
"""
from __future__ import annotations

import hashlib
import os
from collections import deque

import numpy as np
from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtMultimedia import QAudioDecoder, QAudioFormat

from . import cache

BINS_PER_SEC = 50      # one peak value per 20 ms


def _key(path: str) -> str:
    try:
        mt = os.stat(path).st_mtime
    except OSError:
        mt = 0
    return hashlib.sha1(f"{path}|{mt}|wave1".encode("utf-8", "surrogatepass")).hexdigest()


def cached_peaks(path: str):
    """(peaks float32 0..1, duration) from the disk cache, or None."""
    f = cache.folder("waves") / f"{_key(path)}.npz"
    if f.exists():
        try:
            d = np.load(f)
            cache.touch(f)
            return d["peaks"].astype(np.float32), float(d["duration"])
        except Exception:
            return None
    return None


class WaveformLoader(QObject):
    """Decodes one file at a time in the background (Qt decodes on its own thread)."""
    ready = Signal(str, object, float)      # path, peaks (np.ndarray or None), duration

    def __init__(self, parent=None):
        super().__init__(parent)
        self.queue: deque[str] = deque()
        self.path: str | None = None
        self.dec: QAudioDecoder | None = None
        self._chunks: list[np.ndarray] = []
        self._rest = np.zeros(0, dtype=np.int16)
        self._timer = QTimer(self, singleShot=True, interval=60000)
        self._timer.timeout.connect(lambda: self._finish(error=True))
        self.memory: dict[str, tuple] = {}

    def request(self, path: str):
        if path in self.memory:
            peaks, dur = self.memory[path]
            QTimer.singleShot(0, lambda: self.ready.emit(path, peaks, dur))
            return
        hit = cached_peaks(path)
        if hit is not None:
            self.memory[path] = hit
            QTimer.singleShot(0, lambda: self.ready.emit(path, hit[0], hit[1]))
            return
        if path != self.path and path not in self.queue:
            self.queue.append(path)
            if self.path is None:
                QTimer.singleShot(0, self._next)

    def peaks(self, path: str):
        return self.memory.get(path)

    def _next(self):
        if self.path is not None or not self.queue:
            return
        self.path = self.queue.popleft()
        self._chunks, self._rest = [], np.zeros(0, dtype=np.int16)
        self.dec = QAudioDecoder(self)
        # Decoded in the file's own format (asking Qt to convert stalls the decoder on some setups)
        self.dec.bufferReady.connect(self._buffer)
        self.dec.finished.connect(self._finish)
        self.dec.error.connect(lambda *_: self._finish(error=True))
        self.dec.setSource(QUrl.fromLocalFile(self.path))
        self._timer.start()
        self.dec.start()

    def _buffer(self):
        if self.dec is None:
            return
        buf = self.dec.read()
        if not buf.isValid() or buf.byteCount() <= 0:
            return
        data = buf.constData()
        if data is None:
            return
        raw = bytes(data)
        fmt = buf.format()
        if fmt.sampleFormat() == QAudioFormat.Float:
            a = (np.frombuffer(raw, dtype=np.float32) * 32767).astype(np.int16)
        elif fmt.sampleFormat() == QAudioFormat.Int32:
            a = (np.frombuffer(raw, dtype=np.int32) >> 16).astype(np.int16)
        elif fmt.sampleFormat() == QAudioFormat.UInt8:
            a = ((np.frombuffer(raw, dtype=np.uint8).astype(np.int16) - 128) * 256).astype(np.int16)
        else:
            a = np.frombuffer(raw, dtype=np.int16)
        ch = max(1, fmt.channelCount())
        if ch > 1:
            a = np.abs(a[: len(a) // ch * ch].reshape(-1, ch).astype(np.int32)).max(axis=1).clip(0, 32767).astype(np.int16)
        rate = fmt.sampleRate() or 44100
        step = max(1, rate // BINS_PER_SEC)
        a = np.concatenate([self._rest, a])
        n = len(a) // step
        if n:
            self._chunks.append(np.abs(a[: n * step].reshape(n, step).astype(np.int32)).max(axis=1))
        self._rest = a[n * step:]

    def _finish(self, error=False):
        if self.path is None:
            return
        path, dec = self.path, self.dec
        self._timer.stop()
        self.path, self.dec = None, None
        if dec is not None:
            try:
                dec.stop()
            except Exception:
                pass
            dec.deleteLater()
        peaks = np.concatenate(self._chunks).astype(np.float32) / 32767.0 if self._chunks else None
        dur = len(peaks) / BINS_PER_SEC if peaks is not None else 0.0
        if peaks is not None and not error:
            try:
                np.savez_compressed(cache.folder("waves") / f"{_key(path)}.npz",
                                    peaks=peaks.astype(np.float16), duration=dur)
            except Exception:
                pass
        if peaks is not None:
            self.memory[path] = (peaks, dur)
        self.ready.emit(path, peaks, dur)
        QTimer.singleShot(0, self._next)


_shared: WaveformLoader | None = None


def loader() -> WaveformLoader:
    global _shared
    if _shared is None:
        _shared = WaveformLoader()
    return _shared


def column_peaks(peaks: np.ndarray, t0: float, t1: float, w: int) -> np.ndarray:
    """One loudness value (0..1, perceptually scaled) per pixel column for source times t0..t1."""
    n = len(peaks)
    w = max(1, w)
    i0, i1 = t0 * BINS_PER_SEC, max(t0 * BINS_PER_SEC + 1e-3, t1 * BINS_PER_SEC)
    if (i1 - i0) / w >= 1.0:
        edges = np.linspace(i0, i1, w + 1)
        starts = np.clip(edges[:-1].astype(np.int64), 0, n - 1)
        stop = int(min(n, max(starts[-1] + 1, int(edges[-1]))))
        vals = np.maximum.reduceat(peaks[:stop], starts)
    else:
        vals = peaks[np.clip(np.linspace(i0, i1, w).astype(np.int64), 0, n - 1)]
    vals = np.where(np.linspace(i0, i1, w) < n, vals, 0.0)
    return np.sqrt(np.clip(vals, 0, 1))      # quiet parts stay visible


def draw(p: QPainter, rect, peaks, t0: float, t1: float, color: QColor, center: bool = True):
    """Draw the peaks between source times t0..t1 into rect."""
    if peaks is None or len(peaks) == 0 or rect.width() < 1:
        return
    vals = column_peaks(peaks, t0, t1, int(rect.width()))
    w = len(vals)
    p.save()
    p.setPen(color)
    h = rect.height()
    x0, y0 = rect.x(), rect.y()
    mid = y0 + h / 2
    from PySide6.QtCore import QLineF
    lines = []
    for i, v in enumerate(vals):
        a = v * (h / 2 - 1) if center else v * (h - 2)
        x = x0 + i + 0.5
        lines.append(QLineF(x, mid - a, x, mid + a) if center else QLineF(x, y0 + h - 1, x, y0 + h - 1 - a))
    p.drawLines(lines)
    p.restore()


def thumbnail(peaks, size: int = 320, dark: bool = True) -> QImage:
    """Square tile for the gallery: waveform on a coloured background."""
    img = QImage(size, size, QImage.Format_RGB32)
    img.fill(QColor(40, 52, 66) if dark else QColor(206, 220, 236))
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    from PySide6.QtCore import QRectF
    if peaks is not None and len(peaks):
        dur = len(peaks) / BINS_PER_SEC
        draw(p, QRectF(12, size * 0.28, size - 24, size * 0.44), peaks, 0, dur,
             QColor(120, 190, 240) if dark else QColor(40, 110, 180))
    p.end()
    return img
