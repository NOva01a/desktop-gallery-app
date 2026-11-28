"""Live playback of a project: one hidden Qt player per active clip, kept in sync with a clock.

Video clips each get a silent QMediaPlayer feeding a QVideoSink; audio clips get a player with
sound. While playing, a master clock decides where every clip should be; players that drift
more than a little are nudged back. When paused, every visible clip is seeked to the exact
frame and the canvas is redrawn when the frames arrive. Drawing happens on a worker thread.
"""
from __future__ import annotations

import threading
from collections import OrderedDict

from PySide6.QtCore import QElapsedTimer, QObject, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QImage
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink

from . import compositor
from .hdrconv import frame_to_image
from .project import Clip, Project

MAX_VIDEO = 6
MAX_AUDIO = 6
LOOKAHEAD = 1.2          # seconds: get upcoming clips ready before they start
DRIFT_VIDEO = 0.25
DRIFT_AUDIO = 0.12


class _Source(QObject):
    frameArrived = Signal(str)

    def __init__(self, clip: Clip, audio: bool, max_side: int):
        super().__init__()
        self.cid = clip.id
        self.path = clip.path
        self.is_audio = audio
        self.max_side = max_side
        self.player = QMediaPlayer(self)
        self.out = None
        self.sink = None
        if audio:
            self.out = QAudioOutput(self)
            self.player.setAudioOutput(self.out)
        else:
            self.sink = QVideoSink(self)
            self.player.setVideoSink(self.sink)
            self.sink.videoFrameChanged.connect(self._frame)
        self.image: QImage | None = None
        self.loaded = False
        self.pending: float | None = None
        self.player.mediaStatusChanged.connect(self._status)
        self.player.setSource(QUrl.fromLocalFile(clip.path))

    def _status(self, st):
        if st in (QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia) and not self.loaded:
            self.loaded = True
            if self.pending is not None:
                t, self.pending = self.pending, None
                self.player.pause()
                self.player.setPosition(int(t * 1000))

    def _frame(self, frame):
        if not frame.isValid():
            return
        img = frame_to_image(frame, self.max_side)
        if not img.isNull():
            self.image = img
            self.frameArrived.emit(self.cid)

    def seek(self, t: float):
        if not self.loaded:
            self.pending = t
            return
        if self.player.playbackState() == QMediaPlayer.StoppedState:
            self.player.pause()
        self.player.setPosition(int(t * 1000 + 15))

    def position(self) -> float:
        return self.player.position() / 1000.0

    def playing(self) -> bool:
        return self.player.playbackState() == QMediaPlayer.PlayingState

    def play_at(self, t: float, rate: float):
        if abs(self.player.playbackRate() - rate) > 1e-3:
            self.player.setPlaybackRate(rate)
        if not self.loaded:
            self.pending = t
            return
        if not self.playing():
            self.player.setPosition(int(t * 1000))
            self.player.play()

    def pause(self):
        if self.playing():
            self.player.pause()

    def close(self):
        try:
            self.player.stop()
            self.player.setSource(QUrl())
        except RuntimeError:
            pass
        self.deleteLater()


class _Renderer(QThread):
    """Draws frames on a worker thread; only the newest request is kept."""
    done = Signal(QImage, float, int)

    def __init__(self):
        super().__init__()
        self._cv = threading.Condition()
        self._job = None
        self._run = True

    def submit(self, job):
        with self._cv:
            self._job = job
            self._cv.notify()

    def stop(self):
        with self._cv:
            self._run = False
            self._cv.notify()
        self.wait(3000)

    def run(self):
        while True:
            with self._cv:
                while self._job is None and self._run:
                    self._cv.wait()
                if not self._run:
                    return
                project, t, frames, w, h, ms, token = self._job
                self._job = None
            try:
                img = compositor.render(project, t, frames, w, h, max_side=ms)
            except Exception as e:
                print("preview render error:", e)
                img = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
                img.fill(0)
            self.done.emit(img, t, token)


class PreviewEngine(QObject):
    frameReady = Signal(QImage, float)
    timeChanged = Signal(float)
    playingChanged = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.project: Project | None = None
        self.t = 0.0
        self.playing = False
        self.loop = False
        self.max_side = 1280
        self.video: OrderedDict[str, _Source] = OrderedDict()
        self.audio: OrderedDict[str, _Source] = OrderedDict()
        self._clock = QElapsedTimer()
        self._t0 = 0.0
        self._tick = QTimer(self, interval=16)
        self._tick.timeout.connect(self._on_tick)
        self._redraw = QTimer(self, singleShot=True, interval=10)
        self._redraw.timeout.connect(self._render_now)
        self._renderer = _Renderer()
        self._renderer.done.connect(self._rendered)
        self._renderer.start()
        self._token = 0
        self._last_render = QElapsedTimer(); self._last_render.start()
        self.master_volume = 1.0
        self.muted = False
        self._snap = None

    # ------------------------------------------------------------ setup
    def set_project(self, project: Project):
        self.stop_all()
        self.project = project
        self._snap = None
        self.t = 0.0
        self.refresh()

    def set_max_side(self, m: int):
        self.max_side = m
        for s in self.video.values():
            s.max_side = m

    def shutdown(self):
        self.stop_all()
        self._renderer.stop()

    def stop_all(self):
        self.pause()
        for d in (self.video, self.audio):
            for s in d.values():
                s.close()
            d.clear()

    def forget(self, cid: str):
        """A clip was removed or now points at another file."""
        for d in (self.video, self.audio):
            s = d.pop(cid, None)
            if s:
                s.close()

    def _source(self, c: Clip) -> _Source:
        pool, limit = (self.audio, MAX_AUDIO) if c.kind == "audio" else (self.video, MAX_VIDEO)
        s = pool.get(c.id)
        if s is not None and s.path != c.path:
            pool.pop(c.id); s.close(); s = None
        if s is None:
            s = _Source(c, c.kind == "audio", self.max_side)
            if c.kind != "audio":
                s.frameArrived.connect(self._frame_arrived)
            pool[c.id] = s
            while len(pool) > limit:
                _k, old = pool.popitem(last=False)
                old.close()
        else:
            pool.move_to_end(c.id)
        return s

    # ------------------------------------------------------------ which clips matter now
    def _visual_now(self, t: float):
        out = []
        for _tr, cur, prev in compositor.active_visual(self.project, t):
            for c in (cur, prev):
                if c is not None and c.kind == "video" and not c.offline:
                    out.append(c)
        return out

    def _audio_now(self, t: float):
        out = []
        for tr in self.project.audio_tracks():
            if tr.hidden:
                continue
            for c in tr.clips:
                if c.kind == "audio" and not c.offline and c.start - 1e-6 <= t < c.end:
                    out.append(c)
        return out

    def _upcoming(self, t: float):
        out = []
        for c in self.project.all_clips():
            if c.kind in ("video", "audio") and not c.offline and t < c.start <= t + LOOKAHEAD:
                out.append(c)
        return out

    # ------------------------------------------------------------ transport
    def duration(self) -> float:
        return self.project.duration() if self.project else 0.0

    def seek(self, t: float):
        if self.project is None:
            return
        self.t = max(0.0, min(t, max(0.0, self.duration())))
        if self.playing:
            self._t0 = self.t
            self._clock.restart()
            for s in list(self.video.values()) + list(self.audio.values()):
                s.pause()
            self._sync(force=True)
        else:
            for c in self._visual_now(self.t):
                self._source(c).seek(c.source_time(self.t))
        self.timeChanged.emit(self.t)
        self.request_redraw()

    def refresh(self):
        """Project changed: re-seek the visible clips and redraw."""
        self._snap = None
        if self.project is not None and not self.playing:
            self.seek(self.t)
        else:
            self.request_redraw()

    def play(self):
        if self.project is None or self.playing:
            return
        if self.t >= self.duration() - 0.02:
            self.t = 0.0
        self.playing = True
        self._t0 = self.t
        self._clock.start()
        self._sync(force=True)
        self._tick.start()
        self.playingChanged.emit(True)

    def pause(self):
        if not self.playing:
            return
        self.playing = False
        self._tick.stop()
        for s in list(self.video.values()) + list(self.audio.values()):
            s.pause()
        self.playingChanged.emit(False)
        self.seek(self.t)

    def toggle(self):
        self.pause() if self.playing else self.play()

    def _sync(self, force=False):
        t = self.t
        want_v = {c.id: c for c in self._visual_now(t)}
        want_a = {c.id: c for c in self._audio_now(t)}
        for c in self._upcoming(t):       # load + park upcoming clips at their first frame
            s = self._source(c)
            if not s.playing() and (force or s.pending is None):
                if abs(s.position() - c.src_in) > 0.2:
                    s.seek(c.src_in)
        for cid, s in list(self.video.items()):
            if cid not in want_v:
                s.pause()
        for cid, s in list(self.audio.items()):
            if cid not in want_a:
                s.pause()
        for c in want_v.values():
            s = self._source(c)
            st = c.source_time(t)
            s.play_at(st, c.speed)
            if s.loaded and s.playing() and abs(s.position() - st) > DRIFT_VIDEO:
                s.player.setPosition(int(st * 1000))
        for c in want_a.values():
            s = self._source(c)
            st = c.source_time(t)
            s.play_at(st, c.speed)
            if s.loaded and s.playing() and abs(s.position() - st) > DRIFT_AUDIO * max(1.0, c.speed):
                s.player.setPosition(int(st * 1000))
            if s.out is not None:
                s.out.setMuted(self.muted)
                s.out.setVolume(min(1.0, self.master_volume * self._audio_gain(c, t)))

    def refresh_audio(self):
        """Volume / mute changed: apply right away (also while paused)."""
        for s in self.audio.values():
            if s.out is not None:
                s.out.setMuted(self.muted)
        if self.playing:
            self._sync()

    def _audio_gain(self, c: Clip, t: float) -> float:
        g = c.volume / 100.0
        fi = max(c.fade_in, c.trans_dur if c.trans_in else 0.0)
        if fi > 0.01:
            g *= min(1.0, max(0.0, (t - c.start) / fi))
        fo = max(c.fade_out, c.trans_out_dur if c.trans_out else 0.0)
        tr = self.project.track_of(c)
        nxt = tr.next_clip(c) if tr else None
        if nxt is not None and nxt.trans_in and nxt.start < c.end:
            fo = max(fo, c.end - nxt.start)
        if fo > 0.01:
            g *= min(1.0, max(0.0, (c.end - t) / fo))
        return g

    def _on_tick(self):
        self.t = self._t0 + self._clock.elapsed() / 1000.0
        end = self.duration()
        if self.t >= end:
            if self.loop and end > 0:
                self.seek(0.0)
                return
            self.t = end
            self.pause()
            return
        self._sync()
        self.timeChanged.emit(self.t)
        if self._last_render.elapsed() >= 30:
            self._render_now()

    # ------------------------------------------------------------ drawing
    def _frame_arrived(self, _cid):
        if not self.playing:
            self.request_redraw()

    def request_redraw(self):
        if not self._redraw.isActive():
            self._redraw.start()

    def frames(self) -> dict:
        return {cid: s.image for cid, s in self.video.items() if s.image is not None}

    def _render_now(self):
        if self.project is None:
            return
        w, h = compositor.preview_size(self.project, self.max_side)
        self._token += 1
        self._last_render.restart()
        if self._snap is None:               # the worker draws a copy, never the live project
            self._snap = self.project.clone()
        snap = self._snap
        self._renderer.submit((snap, self.t, self.frames(), w, h, self.max_side, self._token))

    def _rendered(self, img, t, token):
        self.frameReady.emit(img, t)
