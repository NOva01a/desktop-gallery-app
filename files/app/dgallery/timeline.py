"""Thumbnail-strip timeline with a draggable playhead and optional trim handles."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from . import cache
from . import theme
from .qtgrab import VideoGrabber
from .utils import fmt_time

STRIP_H = 52
TOP_PAD = 22
HANDLE_W = 14


class Timeline(QWidget):
    scrubStarted = Signal()
    scrubMoved = Signal(float)
    scrubEnded = Signal(float)
    trimChanged = Signal(float, float)
    selectionChanged = Signal(float, float)    # cut mode: the red "remove this" range
    cutsChanged = Signal(list)                 # a join's cyan handles were dragged (removed parts changed)
    cutsEdited = Signal()                      # ... and released (commit point for undo)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(STRIP_H + TOP_PAD + 6)
        self.setMouseTracking(True)
        self.duration = 0.0
        self.position = 0.0
        self.thumbs: list[QImage | None] = []
        self._grabber: VideoGrabber | None = None
        self._job = None
        self.trim_enabled = False
        self.trim_in = 0.0
        self.trim_out = 0.0
        self.mode = "trim"    # "trim": yellow handles keep a range | "cut": red handles mark a range to remove
        self.sel_a = 0.0
        self.sel_b = 0.0
        self.cuts: list[tuple[float, float]] = []   # removed sections: closed up on the strip
        self._drag = None     # "play" | "in" | "out" | "ca" | "cb" | ("seamL"/"seamR", index)
        self._drag_info = None
        self._strip_cache = None
        self._hover_t = None
        self._update_tip()

    def load(self, path: str, duration: float, count: int = 14):
        self.stop_worker()
        self.duration = max(0.001, duration)
        self.position = 0.0
        self.trim_in, self.trim_out = 0.0, self.duration
        self.thumbs = [None] * count
        # Saved strip from an earlier visit? Then no decoding is needed at all.
        import hashlib, os
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            mtime = 0
        self._strip_key = hashlib.sha1(f"{path}|{mtime}|{count}|strip1".encode("utf-8", "surrogatepass")).hexdigest()
        sdir = cache.folder("strips")
        files = [sdir / f"{self._strip_key}_{i}.jpg" for i in range(count)]
        missing = []
        for i, f in enumerate(files):          # use whatever was saved before, grab only the rest
            img = QImage(str(f)) if f.exists() else QImage()
            if img.isNull():
                missing.append(i)
            else:
                self.thumbs[i] = img
                cache.touch(f)
        self._missing = missing
        if not missing:
            self._job = None
            self.update()
            return
        if self._grabber is None:
            self._grabber = VideoGrabber(self)
            self._grabber.frameGrabbed.connect(self._on_thumb)
        times = [self.duration * (i + 0.5) / count for i in missing]
        self._job = self._grabber.enqueue(path, times, max_side=STRIP_H * 3)
        self.update()

    def stop_worker(self):
        self._job = None
        if self._grabber:
            self._grabber.cancel_all()

    def _on_thumb(self, jid, _path, j, img):
        i = self._missing[j] if jid == self._job and j < len(self._missing) else -1
        if jid == self._job and 0 <= i < len(self.thumbs):
            try:
                img.save(str(cache.folder("strips") / f"{self._strip_key}_{i}.jpg"), "JPG", 85)
            except Exception:
                pass
            self.thumbs[i] = img
            self.update()

    def set_position(self, t: float):
        if self._drag == "play":
            return
        self.position = t
        self.update()

    def _update_tip(self):
        if self.trim_enabled and self.mode == "cut":
            self.setToolTip("Drag the red handles over a part you want to remove, then press\n"
                            "\"Remove selected part\". Removed parts close up; the cyan handles at a join\n"
                            "can be dragged to bring part of it back (or remove more).\n"
                            "Click or drag anywhere else to scrub through the video.")
        elif self.trim_enabled:
            self.setToolTip("Drag the yellow handles to trim the start and end.\n"
                            "Cyan handles mark where a removed part was; drag them to adjust it.\n"
                            "Click or drag anywhere else to scrub through the video.")
        else:
            self.setToolTip("Click or drag to scrub through the video.\n"
                            "The picture follows as you drag; playback resumes where you let go.")

    def set_mode(self, mode: str):
        self.mode = mode
        if mode == "cut" and not (self.trim_in <= self.sel_a < self.sel_b <= self.trim_out):
            span = self.trim_out - self.trim_in
            self.sel_a = self.trim_in + span * 0.4
            self.sel_b = self.trim_in + span * 0.6
        self._update_tip()
        self.update()

    def set_selection(self, a: float, b: float):
        self.sel_a, self.sel_b = a, b
        self.update()

    def set_cuts(self, cuts):
        self.cuts = sorted(cuts)
        self.update()

    def segments(self) -> list[tuple[float, float]]:
        """The parts of the video still shown on the strip (everything except removed parts)."""
        segs, t = [], 0.0
        for a, b in self.cuts:
            if a > t:
                segs.append((t, a))
            t = max(t, b)
        if t < self.duration:
            segs.append((t, self.duration))
        return segs or [(0.0, self.duration)]

    def visible_length(self) -> float:
        return max(0.001, self.duration - sum(max(0.0, min(b, self.duration) - a) for a, b in self.cuts))

    def set_trim(self, a: float, b: float):
        self.trim_in, self.trim_out = a, b
        self.update()

    # ---------- geometry ----------
    def strip_rect(self) -> QRectF:
        m = HANDLE_W + 2 if self.trim_enabled else 8
        return QRectF(m, TOP_PAD, self.width() - 2 * m, STRIP_H)

    def _visible_time(self, t: float) -> float:
        v = t
        for a, b in self.cuts:
            if b <= t:
                v -= b - a
            elif a < t:
                v -= t - a
        return v

    def t_to_x(self, t: float) -> float:
        """Source time -> x. Removed parts take no space (both ends of a cut map to the join)."""
        r = self.strip_rect()
        if not self.duration:
            return r.x()
        return r.x() + r.width() * self._visible_time(t) / self.visible_length()

    def x_to_t(self, x: float) -> float:
        r = self.strip_rect()
        f = (x - r.x()) / r.width() if r.width() else 0
        v = max(0.0, min(1.0, f)) * self.visible_length()
        acc = 0.0
        segs = self.segments()
        for s, e in segs:
            if v <= acc + (e - s) + 1e-9:
                return max(0.0, min(self.duration, s + (v - acc)))
            acc += e - s
        return segs[-1][1]

    def seam_xs(self) -> list[float]:
        return [self.t_to_x(a) for a, _b in self.cuts]

    # ---------- paint ----------
    def paintEvent(self, ev):
        if self.trim_enabled != getattr(self, "_tip_trim", None):
            self._tip_trim = self.trim_enabled
            self._update_tip()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self.strip_rect()
        clip = QPainterPath(); clip.addRoundedRect(r, 6, 6)
        p.save()
        p.setClipPath(clip)
        p.fillRect(r, theme.qc("strip"))
        strip = self._source_strip(r)
        if strip is not None:
            # each part that's still in the video gets its own piece of the full-length strip
            sw = strip.width()
            for s, e in self.segments():
                x0, x1 = self.t_to_x(s), self.t_to_x(e)
                sx0, sx1 = s / self.duration * sw, e / self.duration * sw
                p.drawImage(QRectF(x0, r.y(), x1 - x0 + 0.5, r.height()), strip,
                            QRectF(sx0, 0, sx1 - sx0, strip.height()))
        if self.trim_enabled:
            xa, xb = self.t_to_x(self.trim_in), self.t_to_x(self.trim_out)
            p.fillRect(QRectF(r.x(), r.y(), xa - r.x(), r.height()), QColor(0, 0, 0, 170))
            p.fillRect(QRectF(xb, r.y(), r.right() - xb, r.height()), QColor(0, 0, 0, 170))
        p.restore()
        if self.trim_enabled:
            for i, x in enumerate(self.seam_xs()):
                self._draw_seam(p, r, x, i)
        if self.trim_enabled:
            if self.mode == "cut":
                self._draw_range(p, r, self.sel_a, self.sel_b, QColor(235, 64, 52), QColor(255, 255, 255))
            else:
                self._draw_range(p, r, self.trim_in, self.trim_out, QColor(255, 196, 0), QColor(60, 40, 0))
        # playhead
        x = self.t_to_x(self.position)
        p.setPen(QPen(QColor(0, 0, 0, 120), 5))
        p.drawLine(QPointF(x, r.top() - 4), QPointF(x, r.bottom() + 4))
        p.setPen(QPen(QColor(255, 255, 255), 3))
        p.drawLine(QPointF(x, r.top() - 4), QPointF(x, r.bottom() + 4))
        p.setPen(Qt.NoPen); p.setBrush(QColor(255, 255, 255))
        p.drawEllipse(QPointF(x, r.top() - 5), 5, 5)
        if self._drag == "play" or (self._hover_t is not None and not self.trim_enabled):
            t = self.position if self._drag == "play" else self._hover_t
            hx = self.t_to_x(t)
            txt = fmt_time(t, show_ms=self._drag == "play")
            f = p.font(); f.setPointSize(8); p.setFont(f)
            w = p.fontMetrics().horizontalAdvance(txt) + 12
            bx = min(max(2, hx - w / 2), self.width() - w - 2)
            p.setBrush(QColor(0, 0, 0, 190)); p.setPen(Qt.NoPen)
            p.drawRoundedRect(QRectF(bx, 1, w, 17), 4, 4)
            p.setPen(QColor(255, 255, 255))
            p.drawText(QRectF(bx, 1, w, 17), Qt.AlignCenter, txt)
        p.end()

    SEAM = QColor(0, 200, 235)
    SEAM_W = 9

    def _source_strip(self, r: QRectF):
        """All thumbnails side by side at the pixel density the strip is drawn at (cached)."""
        n = len(self.thumbs)
        if not n or r.width() <= 0:
            return None
        w = int(r.width() * self.duration / self.visible_length())
        w = max(n, min(w, 12000))
        h = int(r.height())
        loaded = sum(1 for t in self.thumbs if t is not None)
        key = (w, h, loaded, id(self.thumbs))
        if self._strip_cache and self._strip_cache[0] == key:
            return self._strip_cache[1]
        img = QImage(w, h, QImage.Format_RGB32)
        img.fill(theme.qc("strip"))
        q = QPainter(img)
        tw = w / n
        for i, t in enumerate(self.thumbs):
            if t is None or t.isNull():
                continue
            cell = QRectF(i * tw, 0, tw + 1, h)
            src_w = t.height() * cell.width() / cell.height()   # centre-crop into the cell
            src = QRectF((t.width() - src_w) / 2, 0, src_w, t.height())
            if src_w > t.width():
                src_h = t.width() * cell.height() / cell.width()
                src = QRectF(0, (t.height() - src_h) / 2, t.width(), src_h)
            q.drawImage(cell, t, src)
        q.end()
        self._strip_cache = (key, img)
        return img

    def _draw_seam(self, p, r, x, i):
        """A join where a part was removed: cyan ] [ handles that can be dragged."""
        hot = isinstance(self._drag, tuple) and self._drag[1] == i
        col = self.SEAM.lighter(125) if hot else self.SEAM
        w = self.SEAM_W
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(QRectF(x - w, r.y(), w - 1, r.height()), 3, 3)
        p.drawRoundedRect(QRectF(x + 1, r.y(), w - 1, r.height()), 3, 3)
        p.setPen(QPen(QColor(0, 60, 80), 1.5))
        for gx in (x - w / 2 - 0.5, x + w / 2 + 0.5):
            p.drawLine(QPointF(gx, r.center().y() - 6), QPointF(gx, r.center().y() + 6))
        p.setPen(QPen(col, 2))
        p.drawLine(QPointF(x, r.top() - 3), QPointF(x, r.bottom() + 3))

    def _draw_range(self, p, r, a, b, col, grip):
        xa, xb = self.t_to_x(a), self.t_to_x(b)
        if self.mode == "cut":
            p.fillRect(QRectF(xa, r.y(), xb - xa, r.height()), QColor(col.red(), col.green(), col.blue(), 70))
        p.setPen(QPen(col, 3))
        p.setBrush(Qt.NoBrush)
        p.drawRect(QRectF(xa, r.y() + 1.5, xb - xa, r.height() - 3))
        p.setPen(Qt.NoPen); p.setBrush(col)
        p.drawRoundedRect(QRectF(xa - HANDLE_W, r.y(), HANDLE_W, r.height()), 4, 4)
        p.drawRoundedRect(QRectF(xb, r.y(), HANDLE_W, r.height()), 4, 4)
        p.setPen(QPen(grip, 2))
        for x in (xa - HANDLE_W / 2, xb + HANDLE_W / 2):
            p.drawLine(QPointF(x, r.center().y() - 8), QPointF(x, r.center().y() + 8))
        p.setPen(theme.qc("text"))
        f = p.font(); f.setPointSize(8); p.setFont(f)
        p.drawText(QRectF(xa - 60, 2, 120, TOP_PAD - 4), Qt.AlignCenter, fmt_time(a, True))
        p.drawText(QRectF(xb - 60, 2, 120, TOP_PAD - 4), Qt.AlignCenter, fmt_time(b, True))

    # ---------- mouse ----------
    def _hit(self, pos: QPointF):
        if self.trim_enabled:
            r = self.strip_rect()
            cut = self.mode == "cut"
            a, b = (self.sel_a, self.sel_b) if cut else (self.trim_in, self.trim_out)
            xa, xb = self.t_to_x(a), self.t_to_x(b)
            if r.top() - 4 <= pos.y() <= r.bottom() + 4:
                if xa - HANDLE_W - 2 <= pos.x() <= xa + 3:
                    return "ca" if cut else "in"
                if xb - 3 <= pos.x() <= xb + HANDLE_W + 2:
                    return "cb" if cut else "out"
                for i, x in enumerate(self.seam_xs()):
                    if x - self.SEAM_W - 1 <= pos.x() < x:
                        return ("seamL", i)
                    if x <= pos.x() <= x + self.SEAM_W + 1:
                        return ("seamR", i)
        return "play"

    def mousePressEvent(self, ev):
        if ev.button() != Qt.LeftButton or self.duration <= 0:
            return
        self._drag = self._hit(ev.position())
        if isinstance(self._drag, tuple):
            r = self.strip_rect()
            self._drag_info = (ev.position().x(), list(self.cuts), self.visible_length() / max(1.0, r.width()))
        self.scrubStarted.emit()
        self._drag_move(ev.position())

    def _drag_seam(self, pos):
        kind, i = self._drag
        x0, cuts0, sec_per_px = self._drag_info
        if i >= len(cuts0):
            return
        dt = (pos.x() - x0) * sec_per_px
        a, b = cuts0[i]
        prev_end = cuts0[i - 1][1] if i > 0 else 0.0
        next_start = cuts0[i + 1][0] if i + 1 < len(cuts0) else self.duration
        if kind == "seamL":       # end of the part before the join: drag right to bring footage back
            a = min(max(a + dt, prev_end + 0.1), b)
            self.position = a
        else:                     # start of the part after the join: drag left to bring footage back
            b = max(min(b + dt, next_start - 0.1), a)
            self.position = b
        cuts = list(cuts0)
        if b - a < 0.02:
            del cuts[i]           # dragged all the way: the removed part is fully restored
        else:
            cuts[i] = (a, b)
        self.cuts = cuts
        self.cutsChanged.emit(list(cuts))
        self.scrubMoved.emit(self.position)

    def _drag_move(self, pos):
        if isinstance(self._drag, tuple):
            self._drag_seam(pos)
            self.update()
            return
        t = self.x_to_t(pos.x())
        if self._drag == "play":
            if self.trim_enabled:
                t = min(max(t, self.trim_in), self.trim_out)
            self.position = t
            self.scrubMoved.emit(t)
        elif self._drag == "in":
            self.trim_in = min(t, self.trim_out - 0.1)
            self.position = self.trim_in
            self.trimChanged.emit(self.trim_in, self.trim_out)
            self.scrubMoved.emit(self.trim_in)
        elif self._drag == "out":
            self.trim_out = max(t, self.trim_in + 0.1)
            self.position = self.trim_out
            self.trimChanged.emit(self.trim_in, self.trim_out)
            self.scrubMoved.emit(self.trim_out)
        elif self._drag == "ca":
            self.sel_a = min(max(t, self.trim_in), self.sel_b - 0.1)
            self.position = self.sel_a
            self.selectionChanged.emit(self.sel_a, self.sel_b)
            self.scrubMoved.emit(self.sel_a)
        elif self._drag == "cb":
            self.sel_b = max(min(t, self.trim_out), self.sel_a + 0.1)
            self.position = self.sel_b
            self.selectionChanged.emit(self.sel_a, self.sel_b)
            self.scrubMoved.emit(self.sel_b)
        self.update()

    def mouseMoveEvent(self, ev):
        if self._drag:
            self._drag_move(ev.position())
        else:
            h = self._hit(ev.position())
            self.setCursor(Qt.SizeHorCursor if (h in ("in", "out", "ca", "cb") or isinstance(h, tuple))
                           else Qt.PointingHandCursor)
            self._hover_t = self.x_to_t(ev.position().x()) if self.strip_rect().adjusted(0, -20, 0, 6).contains(ev.position()) else None
            self.update()

    def leaveEvent(self, ev):
        self._hover_t = None
        self.update()

    def mouseReleaseEvent(self, ev):
        if self._drag:
            seam = isinstance(self._drag, tuple)
            self._drag = None
            self._drag_info = None
            self.scrubEnded.emit(self.position)
            if seam:
                self.cutsEdited.emit()
            self.update()
