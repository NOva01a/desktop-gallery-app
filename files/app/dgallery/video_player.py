"""Video player built only on Qt Multimedia (playback, audio and live scrubbing).

Scrubbing: while you drag, the player is paused and seeked. Qt renders the frame at each
seek; if you have moved on by the time it arrives, we immediately seek to the newest
position ("chasing" the mouse), so the picture keeps up as fast as the decoder allows.
"""
from __future__ import annotations

import threading

from PySide6.QtCore import QSettings, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QImage, QKeySequence
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoFrame, QVideoSink
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QSlider, QStyle, QToolButton,
                               QVBoxLayout, QWidget)

from . import icons, theme
from .canvas import ImageCanvas
from .hdrconv import frame_to_image
from .qtgrab import frame_rate
from .timeline import Timeline
from .utils import fmt_time


class FrameProcessor(QThread):
    """Runs an expensive per-frame filter off the GUI thread; only the latest frame is kept."""
    processed = Signal(QImage, int)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self.fn = fn
        self._cv = threading.Condition()
        self._job = None
        self._running = True

    def submit(self, img: QImage, token: int):
        with self._cv:
            self._job = (img, token)
            self._cv.notify()

    def stop(self):
        with self._cv:
            self._running = False
            self._cv.notify()
        self.wait(3000)

    def run(self):
        while True:
            with self._cv:
                while self._job is None and self._running:
                    self._cv.wait()
                if not self._running:
                    return
                img, token = self._job
                self._job = None
            try:
                out = self.fn(img)
            except Exception as e:  # keep the preview alive on filter errors
                print("frame filter error:", e)
                out = img
            self.processed.emit(out, token)


def tool_button(text="", icon=None, tip="", checkable=False, size=26) -> QToolButton:
    """icon: name of an icon in icons.SVG (themed) or a QIcon."""
    b = QToolButton()
    if isinstance(icon, str):
        icons.set_icon(b, icon, size)
    elif icon is not None:
        b.setIcon(icon)
    if text:
        b.setText(text)
    b.setToolTip(tip)
    b.setCheckable(checkable)
    b.setAutoRaise(True)
    b.setIconSize(QSize(size, size))
    b.setMinimumSize(size + 14, size + 10)
    return b


CONTROLS_CSS = ("QWidget#controls{background:@panel;} QLabel{color:@text2;}"
                "QToolButton{border-radius:6px;padding:2px;} QToolButton:hover{background:@surface_hover;}"
                "QToolButton:checked{background:@accent;}"
                "QComboBox{background:@surface;color:@text;border:1px solid @border;border-radius:5px;padding:3px 6px;}")


class VideoView(QWidget):
    positionChanged = Signal(float)
    loaded = Signal(dict)
    captureRequested = Signal(float)
    fullscreenRequested = Signal()

    SPEEDS = [0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0]

    def __init__(self, parent=None, show_capture=True, show_fullscreen=True):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self.settings = QSettings()
        self.path = None
        self.info = {"duration": 0.0, "fps": 30.0}
        self.canvas = ImageCanvas()
        self.canvas.zoom_enabled = False
        self.canvas.setToolTip("Click to play or pause.\nPress and hold for slow motion (¼ speed).")
        self.canvas.hold_enabled = True
        self.canvas.clicked.connect(self.toggle)
        self.canvas.pressHeld.connect(self._on_hold)

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.sink = QVideoSink(self)
        self.player.setVideoSink(self.sink)
        self.sink.videoFrameChanged.connect(self._on_sink_frame)
        self.player.playbackStateChanged.connect(self._update_play_icon)
        self.player.mediaStatusChanged.connect(self._on_status)
        self.player.errorOccurred.connect(self._on_error)
        self.player.durationChanged.connect(self._on_duration)

        self._scrubbing = False
        self._seek_pending = False
        self._seek_sent: float | None = None
        self._scrub_target: float | None = None
        self._seek_timer = QTimer(self, singleShot=True, interval=500)
        self._seek_timer.timeout.connect(self._seek_timeout)
        self.full_frame: QImage | None = None    # last frame at full resolution (for "save frame")
        self._was_playing = False
        self._hold_prev = None
        self.play_range: tuple[float, float] | None = None
        self.skip_ranges: list[tuple[float, float]] = []
        self.loop = self.settings.value("video/loop", False, type=bool)
        self.raw_frame: QImage | None = None     # last unprocessed frame shown
        self.frame_filter = None
        self._processor: FrameProcessor | None = None
        self._token = 0
        self._allow_play = False

        self.timeline = Timeline()
        self.timeline.scrubStarted.connect(self._scrub_start)
        self.timeline.scrubMoved.connect(self._scrub_move)
        self.timeline.scrubEnded.connect(self._scrub_end)

        self.btn_play = tool_button(icon="play", tip="Play / pause (Space or K)", size=30)
        self.btn_play.clicked.connect(self.toggle)
        self.btn_back = tool_button(icon="back5", tip="Back 5 seconds (Left arrow)")
        self.btn_back.clicked.connect(lambda: self.seek_relative(-5))
        self.btn_fwd = tool_button(icon="fwd5", tip="Forward 5 seconds (Right arrow)")
        self.btn_fwd.clicked.connect(lambda: self.seek_relative(5))
        self.btn_prev_f = tool_button(icon="frame_prev", tip="Previous frame ( , )")
        self.btn_prev_f.clicked.connect(lambda: self.step_frame(-1))
        self.btn_next_f = tool_button(icon="frame_next", tip="Next frame ( . )")
        self.btn_next_f.clicked.connect(lambda: self.step_frame(1))
        self.lbl_time = QLabel("00:00 / 00:00")
        self.lbl_time.setMinimumWidth(120)
        self.speed = QComboBox()
        for s in self.SPEEDS:
            self.speed.addItem(f"{s:g}×", s)
        self.speed.setCurrentIndex(self.SPEEDS.index(1.0))
        self.speed.setToolTip("Playback speed (hold the mouse on the video for instant slow-mo)")
        self.speed.currentIndexChanged.connect(lambda _: self.player.setPlaybackRate(self.speed.currentData()))
        self.btn_loop = tool_button(icon="loop", tip="Loop: play again from the start when it ends (L)", checkable=True)
        self.btn_loop.setChecked(self.loop)
        self.btn_loop.toggled.connect(self._set_loop)
        self.btn_mute = tool_button(icon="volume", tip="Mute / unmute (M)", checkable=True)
        self.btn_mute.toggled.connect(self._set_muted)
        self.vol = QSlider(Qt.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.setFixedWidth(90)
        self.vol.setToolTip("Volume (↑ / ↓ keys)")
        self.vol.valueChanged.connect(lambda v: (self.audio.setVolume(v / 100), self.settings.setValue("video/volume", v)))
        self.vol.setValue(int(self.settings.value("video/volume", 80)))
        self.btn_capture = tool_button(icon="camera", tip="Save this frame as a photo (C)")
        self.btn_capture.clicked.connect(lambda: self.captureRequested.emit(self.position()))
        self.btn_capture.setVisible(show_capture)
        self.btn_full = tool_button(icon="fullscreen", tip="Full screen (F)")
        self.btn_full.clicked.connect(self.fullscreenRequested)
        self.btn_full.setVisible(show_fullscreen)

        controls = QHBoxLayout()
        controls.setContentsMargins(8, 0, 8, 4)
        for w in (self.btn_prev_f, self.btn_back, self.btn_play, self.btn_fwd, self.btn_next_f):
            controls.addWidget(w)
        controls.addSpacing(8)
        controls.addWidget(self.lbl_time)
        controls.addStretch(1)
        for w in (self.speed, self.btn_loop, self.btn_mute, self.vol, self.btn_capture, self.btn_full):
            controls.addWidget(w)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.canvas, 1)
        self.controls_box = QWidget()
        self.controls_box.setObjectName("controls")
        cl = QVBoxLayout(self.controls_box)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        cl.addWidget(self.timeline)
        cl.addLayout(controls)
        theme.style(self.controls_box, CONTROLS_CSS)
        lay.addWidget(self.controls_box)

        self._tick = QTimer(self, interval=33)
        self._tick.timeout.connect(self._on_tick)

    # ---------------------------------------------------------- loading
    def load(self, path: str, autoplay: bool = True):
        self.unload()
        self.path = path
        self.canvas.overlay_text = ""
        self.info = {"duration": 0.0, "fps": 30.0, "width": 0, "height": 0, "has_audio": False}
        self._allow_play = autoplay
        was_muted = self.audio.isMuted()
        self.audio.setMuted(True)            # no sound blip while the first frame is prepared
        self.player.setSource(QUrl.fromLocalFile(path))
        self._wait_until_loaded()
        if not autoplay:
            self.player.pause()
        self.audio.setMuted(was_muted or self.btn_mute.isChecked())
        self.timeline.load(path, self.info["duration"] or 1.0)
        self.player.setPlaybackRate(self.speed.currentData())
        self.player.setLoops(QMediaPlayer.Infinite if (self.loop and not self.play_range) else 1)
        self._update_time(0.0)
        self.loaded.emit(self.info)
        if autoplay:
            self.play()

    def _wait_until_loaded(self, timeout_ms: int = 4000):
        """Block briefly (normally a few milliseconds) until Qt has opened the file and shown
        the first frame, so duration, size and frame rate are known straight away."""
        from PySide6.QtCore import QElapsedTimer, QEventLoop
        loop = QEventLoop()
        clock = QElapsedTimer(); clock.start()
        done = (QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia, QMediaPlayer.InvalidMedia)
        while self.player.mediaStatus() not in done and clock.elapsed() < timeout_ms:
            loop.processEvents(QEventLoop.AllEvents, 20)
        if self.player.mediaStatus() == QMediaPlayer.InvalidMedia or not self.player.hasVideo():
            self.canvas.overlay_text = f"Can't play this video: {self.player.errorString() or 'unsupported format'}"
            return
        self.info.update(duration=self.player.duration() / 1000.0, fps=frame_rate(self.player),
                         has_audio=self.player.hasAudio())
        self.player.pause()                      # renders the first frame
        while self.full_frame is None and clock.elapsed() < timeout_ms:
            loop.processEvents(QEventLoop.AllEvents, 20)
        if self.full_frame is not None:
            self.info["width"], self.info["height"] = self.full_frame.width(), self.full_frame.height()

    def unload(self):
        self._tick.stop()
        self.player.stop()
        self.player.setSource(QUrl())
        self.timeline.stop_worker()
        self._seek_pending = False
        self._scrub_target = None
        self.full_frame = None
        self._last_vframe = None
        self.raw_frame = None
        self.canvas.setImage(None)
        self.path = None
        self._scrubbing = False

    def shutdown(self):
        self.unload()
        if self._processor:
            self._processor.stop()
            self._processor = None

    # ---------------------------------------------------------- frames
    def set_frame_filter(self, fn):
        """fn(QImage)->QImage applied to every displayed frame (runs on a worker thread)."""
        self.frame_filter = fn
        if fn is not None and self._processor is None:
            self._processor = FrameProcessor(lambda img: self.frame_filter(img) if self.frame_filter else img)
            self._processor.processed.connect(self._on_processed)
            self._processor.start()
        self.refresh_frame()

    def refresh_frame(self):
        if self.raw_frame is not None:
            self._display(self.raw_frame)

    def _display(self, img: QImage):
        self.raw_frame = img
        if self.frame_filter is not None and self._processor is not None:
            self._token += 1
            self._processor.submit(img, self._token)
        else:
            self.canvas.setImage(img, keep_view=True)

    def _on_processed(self, img: QImage, token: int):
        self.canvas.setImage(img, keep_view=True)

    def _on_sink_frame(self, frame):
        if not frame.isValid() or not self.path:
            return
        # HDR frames are tone-mapped on the CPU, so for display they're converted at preview size;
        # "save frame" re-converts the kept frame at full resolution (capture_image()).
        img = frame_to_image(frame, 1280)
        if img.isNull():
            return
        self._last_vframe = QVideoFrame(frame)
        self.full_frame = img
        # The CPU canvas scales every frame itself, so huge (4K) frames are reduced first.
        # The GPU canvas scales on the graphics card, so it gets the frame as it is.
        if not getattr(self.canvas, "gpu", False) and (img.width() > 1920 or img.height() > 1920):
            img = img.scaled(1920, 1920, Qt.KeepAspectRatio, Qt.FastTransformation)
        self._display(img)
        if self._seek_pending:
            self._seek_pending = False
            self._seek_timer.stop()
            if self._scrubbing and self._scrub_target is not None and self._scrub_target != self._seek_sent:
                self._send_seek(self._scrub_target)    # the mouse has moved on - chase it

    def capture_image(self) -> QImage | None:
        """The frame on screen at full resolution."""
        vf = getattr(self, "_last_vframe", None)
        if vf is not None and vf.isValid():
            img = frame_to_image(vf, 0)
            if not img.isNull():
                return img
        return self.full_frame

    def _send_seek(self, t: float):
        fps = self.info.get("fps") or 30.0
        self._seek_pending = True
        self._seek_sent = t
        self._seek_timer.start()
        # aim at the middle of the frame so we land on the frame shown at time t
        self.player.setPosition(int(t * 1000 + 500 / fps))

    def _seek_timeout(self):
        self._seek_pending = False
        if self._scrubbing and self._scrub_target is not None and self._scrub_target != self._seek_sent:
            self._send_seek(self._scrub_target)

    # ---------------------------------------------------------- transport
    def position(self) -> float:
        if self._scrubbing:
            return self.timeline.position
        return self.player.position() / 1000.0

    def duration(self) -> float:
        return self.info.get("duration") or 0.0

    def is_playing(self) -> bool:
        return self.player.playbackState() == QMediaPlayer.PlayingState

    def play(self):
        if not self.path:
            return
        self._allow_play = True
        if self.play_range:
            a, b = self.play_range
            if not (a <= self.position() < b - 0.05):
                self.player.setPosition(int(a * 1000))
        elif self.player.mediaStatus() == QMediaPlayer.EndOfMedia or self.position() >= self.duration() - 0.05:
            self.player.setPosition(0)
        self.player.play()
        self._tick.start()

    def pause(self):
        self.player.pause()

    def toggle(self):
        if self.is_playing():
            self.pause()
        else:
            self.play()

    def seek(self, t: float, exact_preview: bool = True):
        t = max(0.0, min(self.duration(), t))
        if self.play_range:
            t = min(max(t, self.play_range[0]), self.play_range[1])
        if self.is_playing():
            self.player.setPosition(int(t * 1000))
        else:
            self._send_seek(t)
        self.timeline.set_position(t)
        self._update_time(t)
        self.positionChanged.emit(t)

    def seek_relative(self, dt: float):
        self.seek(self.position() + dt)

    def step_frame(self, n: int):
        self.pause()
        fps = self.info.get("fps") or 30.0
        self.seek(self.position() + n / fps)

    def set_play_range(self, rng: tuple[float, float] | None):
        self.play_range = rng
        self.player.setLoops(QMediaPlayer.Infinite if (self.loop and not rng) else 1)

    def _set_loop(self, on: bool):
        self.loop = on
        self.settings.setValue("video/loop", on)
        self.player.setLoops(QMediaPlayer.Infinite if (on and not self.play_range) else 1)

    def _set_muted(self, on: bool):
        self.audio.setMuted(on)
        icons.set_icon(self.btn_mute, "mute" if on else "volume")

    def _on_hold(self, held: bool):
        """Press and hold on the video = instant slow motion (like Samsung's Instant Slow-mo)."""
        if held:
            self._hold_prev = (self.is_playing(), self.player.playbackRate())
            self.player.setPlaybackRate(0.25)
            self.canvas.overlay_text = "Slow motion  ¼×"
            if not self.is_playing():
                self.play()
        elif self._hold_prev:
            was_playing, rate = self._hold_prev
            self._hold_prev = None
            self.player.setPlaybackRate(rate)
            self.canvas.overlay_text = ""
            if not was_playing:
                self.pause()
        self.canvas.update()

    # ---------------------------------------------------------- scrubbing
    def _scrub_start(self):
        self._was_playing = self.is_playing()
        self._scrubbing = True
        self.player.pause()

    def _scrub_move(self, t: float):
        self._scrub_target = t
        if not self._seek_pending:
            self._send_seek(t)
        self._update_time(t)
        self.positionChanged.emit(t)

    def _scrub_end(self, t: float):
        self._scrubbing = False
        self._scrub_target = None
        if self._seek_sent != t or not self._seek_pending:
            self._send_seek(t)
        if self._was_playing:
            self.play()

    # ---------------------------------------------------------- status
    def _on_tick(self):
        if not self.is_playing() or self._scrubbing:
            return
        t = self.player.position() / 1000.0
        for ca, cb in self.skip_ranges:          # jump over sections that were cut out
            if ca <= t < cb - 0.01:
                self.player.setPosition(int(cb * 1000))
                t = cb
                break
        if self.play_range:
            a, b = self.play_range
            if t >= b - 0.01:
                if self.loop:
                    self.player.setPosition(int(a * 1000))
                    t = a
                else:
                    self.pause()
                    self.player.setPosition(int(b * 1000))
                    t = b
        self.timeline.set_position(t)
        self._update_time(t)
        self.positionChanged.emit(t)

    def _update_time(self, t: float):
        self.lbl_time.setText(f"{fmt_time(t)} / {fmt_time(self.duration())}")

    def _update_play_icon(self, state):
        if state == QMediaPlayer.PlayingState and not self._allow_play:
            # Some playback backends start playing while showing the first frame. Only play
            # when asked to (autoplay or the user pressing play).
            self.player.pause()
            return
        icons.set_icon(self.btn_play, "pause" if state == QMediaPlayer.PlayingState else "play")
        if state != QMediaPlayer.PlayingState:
            t = self.player.position() / 1000.0
            if not self._scrubbing:
                self.timeline.set_position(t)
                self._update_time(t)

    def _on_status(self, status):
        if status == QMediaPlayer.EndOfMedia:
            self.timeline.set_position(self.duration())
            self._update_time(self.duration())

    def _on_duration(self, ms):
        if ms > 0 and not self.info.get("duration"):
            self.info["duration"] = ms / 1000.0
            self.timeline.duration = ms / 1000.0

    def _on_error(self, err, msg=""):
        self.canvas.overlay_text = f"Playback problem: {msg or self.player.errorString()}"
        self.canvas.update()

    # ---------------------------------------------------------- keys
    def keyPressEvent(self, ev):
        k = ev.key()
        if k == Qt.Key_Space or k == Qt.Key_K:
            self.toggle()
        elif k == Qt.Key_Left and not ev.modifiers():
            self.seek_relative(-5)
        elif k == Qt.Key_Right and not ev.modifiers():
            self.seek_relative(5)
        elif k == Qt.Key_J:
            self.seek_relative(-10)
        elif k == Qt.Key_L:
            self.btn_loop.toggle()
        elif k == Qt.Key_Comma:
            self.step_frame(-1)
        elif k == Qt.Key_Period:
            self.step_frame(1)
        elif k == Qt.Key_M:
            self.btn_mute.toggle()
        elif k == Qt.Key_Home:
            self.seek(self.play_range[0] if self.play_range else 0)
        elif k == Qt.Key_End:
            self.seek(self.play_range[1] if self.play_range else self.duration())
        elif k == Qt.Key_Up:
            self.vol.setValue(self.vol.value() + 5)
        elif k == Qt.Key_Down:
            self.vol.setValue(self.vol.value() - 5)
        elif k == Qt.Key_C and self.btn_capture.isVisible():
            self.captureRequested.emit(self.position())
        else:
            super().keyPressEvent(ev)
