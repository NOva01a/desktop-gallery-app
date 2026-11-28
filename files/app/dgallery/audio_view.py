"""Audio player for the viewer: big waveform you can click or drag to jump around."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSlider, QVBoxLayout, QWidget

from . import icons, theme, waveform
from .utils import fmt_time
from .video_player import CONTROLS_CSS, tool_button


class WaveView(QWidget):
    seekRequested = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.peaks = None
        self.duration = 0.0
        self.position = 0.0
        self.title = ""
        self.setMinimumHeight(220)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Click or drag to jump to a point in the recording.")
        self._drag = False
        theme.changed.connect(self.update)

    def wave_rect(self) -> QRectF:
        m = 40
        return QRectF(m, self.height() * 0.22, self.width() - 2 * m, self.height() * 0.56)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.fillRect(self.rect(), theme.qc("canvas"))
        r = self.wave_rect()
        p.setPen(theme.qc("text"))
        f = p.font(); f.setPointSize(13); p.setFont(f)
        p.drawText(QRectF(r.x(), 10, r.width(), r.y() - 14), Qt.AlignLeft | Qt.AlignBottom, self.title)
        if self.peaks is None:
            p.setPen(theme.qc("dim"))
            p.drawText(r, Qt.AlignCenter, "Reading the audio…")
            p.end()
            return
        dur = self.duration or 1.0
        x = r.x() + r.width() * min(1.0, self.position / dur)
        played = theme.qc("accent_border")
        rest = theme.qc("muted")
        p.save(); p.setClipRect(QRectF(r.x(), r.y(), x - r.x(), r.height()))
        waveform.draw(p, r, self.peaks, 0, dur, played)
        p.restore(); p.save(); p.setClipRect(QRectF(x, r.y(), r.right() - x, r.height()))
        waveform.draw(p, r, self.peaks, 0, dur, rest)
        p.restore()
        p.setPen(QPen(theme.qc("text"), 2))
        p.drawLine(QPointF(x, r.top() - 6), QPointF(x, r.bottom() + 6))
        f.setPointSize(9); p.setFont(f); p.setPen(theme.qc("dim"))
        p.drawText(QRectF(r.x(), r.bottom() + 8, 200, 20), Qt.AlignLeft, "00:00")
        p.drawText(QRectF(r.right() - 200, r.bottom() + 8, 200, 20), Qt.AlignRight, fmt_time(dur))
        p.end()

    def _t(self, x):
        r = self.wave_rect()
        return max(0.0, min(self.duration, (x - r.x()) / max(1.0, r.width()) * self.duration))

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton and self.duration:
            self._drag = True
            self.seekRequested.emit(self._t(ev.position().x()))

    def mouseMoveEvent(self, ev):
        if self._drag:
            self.seekRequested.emit(self._t(ev.position().x()))

    def mouseReleaseEvent(self, ev):
        self._drag = False


class AudioView(QWidget):
    positionChanged = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self.settings = QSettings()
        self.path = None
        self.info = {"duration": 0.0}
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.player.playbackStateChanged.connect(self._state)
        self.player.durationChanged.connect(self._dur)
        self.wave = WaveView()
        self.wave.seekRequested.connect(self.seek)
        waveform.loader().ready.connect(self._wave_ready)

        self.btn_play = tool_button(icon="play", tip="Play / pause (Space)", size=30)
        self.btn_play.clicked.connect(self.toggle)
        self.btn_back = tool_button(icon="back5", tip="Back 5 seconds (Left arrow)")
        self.btn_back.clicked.connect(lambda: self.seek(self.position() - 5))
        self.btn_fwd = tool_button(icon="fwd5", tip="Forward 5 seconds (Right arrow)")
        self.btn_fwd.clicked.connect(lambda: self.seek(self.position() + 5))
        self.btn_loop = tool_button(icon="loop", tip="Loop (L)", checkable=True)
        self.btn_loop.toggled.connect(lambda on: self.player.setLoops(QMediaPlayer.Infinite if on else 1))
        self.btn_mute = tool_button(icon="volume", tip="Mute / unmute (M)", checkable=True)
        self.btn_mute.toggled.connect(self._mute)
        self.lbl_time = QLabel("00:00 / 00:00")
        self.vol = QSlider(Qt.Horizontal)
        self.vol.setRange(0, 100); self.vol.setFixedWidth(90)
        self.vol.setToolTip("Volume (↑ / ↓ keys)")
        self.vol.valueChanged.connect(lambda v: (self.audio.setVolume(v / 100), self.settings.setValue("video/volume", v)))
        self.vol.setValue(int(self.settings.value("video/volume", 80)))
        box = QWidget(); box.setObjectName("controls")
        theme.style(box, CONTROLS_CSS)
        cl = QHBoxLayout(box); cl.setContentsMargins(8, 4, 8, 6)
        for w in (self.btn_back, self.btn_play, self.btn_fwd):
            cl.addWidget(w)
        cl.addSpacing(8); cl.addWidget(self.lbl_time); cl.addStretch(1)
        for w in (self.btn_loop, self.btn_mute, self.vol):
            cl.addWidget(w)
        lay = QVBoxLayout(self); lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(0)
        lay.addWidget(self.wave, 1); lay.addWidget(box)
        self._tick = QTimer(self, interval=40)
        self._tick.timeout.connect(self._update)

    def load(self, path: str, autoplay: bool = True):
        self.unload()
        self.path = path
        self.wave.title = Path(path).name
        self.wave.peaks = None
        self.player.setSource(QUrl.fromLocalFile(path))
        waveform.loader().request(path)
        if autoplay:
            self.play()
        self._update()

    def _wave_ready(self, path, peaks, dur):
        if path == self.path:
            self.wave.peaks = peaks
            if dur and not self.wave.duration:
                self.wave.duration = dur
            self.wave.update()

    def unload(self):
        self._tick.stop()
        self.player.stop()
        self.player.setSource(QUrl())
        self.path = None

    def shutdown(self):
        self.unload()

    def position(self) -> float:
        return self.player.position() / 1000.0

    def duration(self) -> float:
        return self.info.get("duration") or 0.0

    def is_playing(self):
        return self.player.playbackState() == QMediaPlayer.PlayingState

    def play(self):
        if self.path:
            self.player.play()
            self._tick.start()

    def pause(self):
        self.player.pause()

    def toggle(self):
        self.pause() if self.is_playing() else self.play()

    def seek(self, t: float):
        t = max(0.0, min(self.duration() or t, t))
        self.player.setPosition(int(t * 1000))
        self.wave.position = t
        self._update()

    def _mute(self, on):
        self.audio.setMuted(on)
        icons.set_icon(self.btn_mute, "mute" if on else "volume")

    def _state(self, st):
        icons.set_icon(self.btn_play, "pause" if st == QMediaPlayer.PlayingState else "play")

    def _dur(self, ms):
        self.info["duration"] = ms / 1000.0
        self.wave.duration = ms / 1000.0
        self._update()

    def _update(self):
        t = self.position()
        self.wave.position = t
        self.lbl_time.setText(f"{fmt_time(t)} / {fmt_time(self.duration())}")
        self.wave.update()
        self.positionChanged.emit(t)

    def keyPressEvent(self, ev):
        k = ev.key()
        if k in (Qt.Key_Space, Qt.Key_K):
            self.toggle()
        elif k == Qt.Key_Left:
            self.seek(self.position() - 5)
        elif k == Qt.Key_Right:
            self.seek(self.position() + 5)
        elif k == Qt.Key_L:
            self.btn_loop.toggle()
        elif k == Qt.Key_M:
            self.btn_mute.toggle()
        elif k == Qt.Key_Up:
            self.vol.setValue(self.vol.value() + 5)
        elif k == Qt.Key_Down:
            self.vol.setValue(self.vol.value() - 5)
        elif k == Qt.Key_Home:
            self.seek(0)
        else:
            super().keyPressEvent(ev)
