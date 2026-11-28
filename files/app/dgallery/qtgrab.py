"""Grab still frames from videos using Qt Multimedia only.

Qt's own video components are used instead of a separate decoding library so that nothing
extra (and unsigned) has to be loaded - this keeps the app compatible with Windows
Smart App Control.

A VideoGrabber owns one hidden, silent QMediaPlayer. Jobs are processed one at a time:
load the file, pause (which renders the first frame), then seek to each requested time and
take the frame Qt delivers after each seek.
"""
from __future__ import annotations

from collections import deque
from itertools import count

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QImage
from PySide6.QtMultimedia import QMediaMetaData, QMediaPlayer, QVideoSink

from .hdrconv import frame_to_image

_ids = count(1)


def frame_rate(player: QMediaPlayer) -> float:
    try:
        v = player.metaData().value(QMediaMetaData.VideoFrameRate)
        v = float(v) if v else 0.0
        if 1.0 <= v <= 240.0:
            return v
    except Exception:
        pass
    return 30.0


class _Job:
    def __init__(self, path, times, max_side):
        self.id = next(_ids)
        self.path = path
        self.times_spec = times      # list of seconds, or callable(duration) -> list
        self.max_side = max_side
        self.times: list[float] = []
        self.index = 0
        self.meta: dict = {}


class VideoGrabber(QObject):
    frameGrabbed = Signal(int, str, int, QImage)   # job id, path, index, image
    jobDone = Signal(int, str, dict)               # job id, path, meta (duration, width, height, fps, has_audio, error)

    LOAD_TIMEOUT = 6000
    FRAME_TIMEOUT = 2000

    def __init__(self, parent=None):
        super().__init__(parent)
        self.player = QMediaPlayer(self)
        self.sink = QVideoSink(self)
        self.player.setVideoSink(self.sink)
        self.player.mediaStatusChanged.connect(self._on_status)
        self.player.errorOccurred.connect(self._on_error)
        self.sink.videoFrameChanged.connect(self._on_frame)
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self._on_timeout)
        self.queue: deque[_Job] = deque()
        self.job: _Job | None = None
        self.state = "idle"     # idle | loading | first | seeking
        self._last_img: QImage | None = None
        self._last_t = -1.0

    # ------------------------------------------------------------------ API
    def enqueue(self, path: str, times, max_side: int = 480) -> int:
        job = _Job(path, times, max_side)
        self.queue.append(job)
        if self.job is None:
            QTimer.singleShot(0, self._next)
        return job.id

    def cancel_all(self):
        self.queue.clear()
        if self.job is not None:
            self.job = None
            self.state = "idle"
            self.timer.stop()
            self.player.stop()
            self.player.setSource(QUrl())

    def pending(self) -> int:
        return len(self.queue) + (1 if self.job else 0)

    # ------------------------------------------------------------------ machinery
    def _next(self):
        if self.job is not None or not self.queue:
            return
        self.job = self.queue.popleft()
        self.state = "loading"
        self._last_img = None
        self._last_t = -1.0
        self.timer.start(self.LOAD_TIMEOUT)
        self.player.setSource(QUrl.fromLocalFile(self.job.path))

    def _finish(self, error: str | None = None):
        job = self.job
        self.timer.stop()
        self.job = None
        self.state = "idle"
        self.player.stop()
        self.player.setSource(QUrl())
        if job is not None:
            if error:
                job.meta["error"] = error
            self.jobDone.emit(job.id, job.path, job.meta)
        QTimer.singleShot(0, self._next)

    def _on_status(self, status):
        job = self.job
        if job is None:
            return
        if self.state == "loading" and status in (QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia):
            dur = max(0.0, self.player.duration() / 1000.0)
            job.meta.update(duration=dur, has_audio=self.player.hasAudio(), fps=frame_rate(self.player))
            if not self.player.hasVideo():
                self._finish("no video stream")
                return
            spec = job.times_spec
            times = spec(dur) if callable(spec) else list(spec)
            job.times = [min(max(0.0, t), max(0.0, dur - 0.05)) for t in times]
            self.state = "first"
            self.timer.start(self.FRAME_TIMEOUT)
            self.player.pause()          # renders the first frame
        elif status == QMediaPlayer.InvalidMedia:
            self._finish(self.player.errorString() or "unsupported video")

    def _on_error(self, *_):
        if self.job is not None and self.state in ("loading", "first"):
            self._finish(self.player.errorString() or "unsupported video")

    def _scaled(self, img: QImage) -> QImage:
        m = self.job.max_side if self.job else 0
        if m and max(img.width(), img.height()) > m:
            return img.scaled(m, m, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        return img

    def _on_frame(self, frame):
        job = self.job
        if job is None or self.state not in ("first", "seeking") or not frame.isValid():
            return
        img = frame_to_image(frame, job.max_side)
        if img.isNull():
            return
        t = max(0.0, frame.startTime() / 1e6) if frame.startTime() >= 0 else 0.0
        if self.state == "first":
            job.meta["width"], job.meta["height"] = img.width(), img.height()
        else:
            self.frameGrabbed.emit(job.id, job.path, job.index, self._scaled(img))
            job.index += 1
        self._last_img, self._last_t = img, t
        self._seek_next()

    def _seek_next(self):
        job = self.job
        if job is None:
            return
        fps = job.meta.get("fps") or 30.0
        while job.index < len(job.times):
            t = job.times[job.index]
            # Seeking to where we already are produces no new frame - reuse the current one.
            if self._last_img is not None and abs(t - self._last_t) < 0.5 / fps:
                self.frameGrabbed.emit(job.id, job.path, job.index, self._scaled(self._last_img))
                job.index += 1
                continue
            self.state = "seeking"
            self.timer.start(self.FRAME_TIMEOUT)
            self.player.setPosition(int(t * 1000 + 500 / fps))
            return
        self._finish()

    def _on_timeout(self):
        job = self.job
        if job is None:
            return
        if self.state in ("loading", "first"):
            self._finish("timed out opening video")
        else:   # this frame didn't arrive - skip it
            job.index += 1
            self._seek_next()
