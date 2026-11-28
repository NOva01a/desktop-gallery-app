"""Zoom/pan image canvas with an optional crop overlay."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
import math

from PySide6.QtGui import QColor, QCursor, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QWidget

HANDLE = 10
ROTATE_ZONE = 34      # px around each crop corner (outside the frame) that starts a free rotation

_rot_cursor = None


def rotate_cursor() -> QCursor:
    """A curved double-arrow cursor (Qt has no built-in rotate cursor)."""
    global _rot_cursor
    if _rot_cursor is None:
        pm = QPixmap(32, 32)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        for colour, width in ((QColor(0, 0, 0), 5), (QColor(255, 255, 255), 2.4)):
            p.setPen(QPen(colour, width, Qt.SolidLine, Qt.RoundCap))
            p.setBrush(Qt.NoBrush)
            p.drawArc(QRectF(6, 6, 20, 20), 20 * 16, 230 * 16)
            # arrow heads at both ends of the arc
            for ang, sign in ((20, 1), (250, -1)):
                t = math.radians(ang)
                x, y = 16 + 10 * math.cos(t), 16 - 10 * math.sin(t)
                tx, ty = -math.sin(t) * sign, -math.cos(t) * sign
                for spread in (0.6, -0.6):
                    dx = tx * math.cos(spread) - ty * math.sin(spread)
                    dy = tx * math.sin(spread) + ty * math.cos(spread)
                    p.drawLine(QPointF(x, y), QPointF(x - 5 * dx, y - 5 * dy))
        p.end()
        _rot_cursor = QCursor(pm, 16, 16)
    return _rot_cursor


def _checkerboard(p: QPainter, r: QRectF, cell: int = 10):
    """Grey checkerboard that shows where a picture is transparent."""
    global _checker_pm
    if _checker_pm is None:
        _checker_pm = QPixmap(cell * 2, cell * 2)
        _checker_pm.fill(QColor(200, 200, 200))
        q = QPainter(_checker_pm)
        q.fillRect(0, 0, cell, cell, QColor(150, 150, 150))
        q.fillRect(cell, cell, cell, cell, QColor(150, 150, 150))
        q.end()
    from PySide6.QtGui import QBrush
    p.save()
    p.setBrushOrigin(r.topLeft())
    p.fillRect(r, QBrush(_checker_pm))
    p.restore()


_checker_pm = None


def _build(Base, gpu: bool):
    class _Canvas(Base):
        zoomChanged = Signal(float)
        cropChanged = Signal(tuple)
        clicked = Signal()
        pressHeld = Signal(bool)          # long-press started / ended (used for hold-to-slow-mo)
        rotateStarted = Signal()
        rotateDragged = Signal(float, bool)   # degrees turned since the drag started, Shift held
        rotateFinished = Signal()

        def __init__(self, parent=None):
            Base.__init__(self, parent)
            self.setMouseTracking(True)
            self.setFocusPolicy(Qt.StrongFocus)
            self.setMinimumSize(200, 150)
            self._img: QImage | None = None
            self._fit = True
            self._zoom = 1.0
            self._center = QPointF(0.5, 0.5)   # normalized image point at widget center
            self._drag_start = None
            self._drag_center = None
            self._moved = False
            self.bg: QColor | None = None     # None = theme's canvas colour
            self.checker = False              # draw a checkerboard behind transparent pictures
            # crop overlay
            self.crop_mode = False
            self.crop = (0.0, 0.0, 1.0, 1.0)
            self.crop_aspect: float | None = None
            self._crop_drag = None
            self.rotate_enabled = False       # rotate by dragging just outside the crop corners
            self._rot_drag = None
            self.overlay_text = ""
            self.zoom_enabled = True
            from PySide6.QtCore import QTimer
            self._hold_timer = QTimer(self, singleShot=True, interval=350)
            self._hold_timer.timeout.connect(self._hold_start)
            self._holding = False
            self.hold_enabled = False

        # ---------- image ----------
        def setImage(self, img: QImage | None, keep_view: bool = False):
            old = self._img
            self._img = img
            if not keep_view or old is None or img is None or old.size() != img.size():
                if not keep_view:
                    self._fit = True
                    self._center = QPointF(0.5, 0.5)
            self.update()

        def image(self):
            return self._img

        def fitToWindow(self):
            self._fit = True
            self._center = QPointF(0.5, 0.5)
            self.update()

        def fit_scale(self) -> float:
            if not self._img or self._img.isNull():
                return 1.0
            m = 12 if self.crop_mode else 0
            return min((self.width() - 2 * m) / self._img.width(), (self.height() - 2 * m) / self._img.height())

        def scale(self) -> float:
            return self.fit_scale() if self._fit or self.crop_mode else self._zoom

        def image_rect(self) -> QRectF:
            if not self._img or self._img.isNull():
                return QRectF()
            s = self.scale()
            w, h = self._img.width() * s, self._img.height() * s
            if self._fit or self.crop_mode:
                return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)
            cx = self.width() / 2 - self._center.x() * w
            cy = self.height() / 2 - self._center.y() * h
            # keep image centred when smaller than the viewport
            if w <= self.width():
                cx = (self.width() - w) / 2
            if h <= self.height():
                cy = (self.height() - h) / 2
            return QRectF(cx, cy, w, h)

        def set_zoom(self, z: float, anchor: QPointF | None = None):
            if not self._img:
                return
            z = max(0.02, min(16.0, z))
            r = self.image_rect()
            if anchor is None:
                anchor = QPointF(self.width() / 2, self.height() / 2)
            # image-normalised point under anchor
            nx = (anchor.x() - r.x()) / r.width() if r.width() else 0.5
            ny = (anchor.y() - r.y()) / r.height() if r.height() else 0.5
            self._fit = False
            self._zoom = z
            w, h = self._img.width() * z, self._img.height() * z
            self._center = QPointF(nx - (anchor.x() - self.width() / 2) / w, ny - (anchor.y() - self.height() / 2) / h)
            self._clamp_center()
            self.zoomChanged.emit(z)
            self.update()

        def _clamp_center(self):
            if not self._img:
                return
            s = self.scale()
            w, h = self._img.width() * s, self._img.height() * s
            hx = min(0.5, self.width() / 2 / w) if w else 0.5
            hy = min(0.5, self.height() / 2 / h) if h else 0.5
            self._center = QPointF(min(max(self._center.x(), hx), 1 - hx), min(max(self._center.y(), hy), 1 - hy))

        # ---------- painting ----------
        def paintEvent(self, ev):
            p = QPainter(self)
            self._paint(p)
            p.end()

        def _paint(self, p: QPainter):
            from . import theme
            p.fillRect(self.rect(), self.bg if self.bg is not None else theme.qc("canvas"))
            if self._img and not self._img.isNull():
                r = self.image_rect()
                if self.checker and self._img.hasAlphaChannel():
                    _checkerboard(p, r)
                p.setRenderHint(QPainter.SmoothPixmapTransform, self.scale() < 2.0)
                p.drawImage(r, self._img)
                if self.crop_mode:
                    self._paint_crop(p, r)
            if self.overlay_text:
                p.setPen(QColor(255, 255, 255, 220))
                f = p.font(); f.setPointSize(11); p.setFont(f)
                br = p.fontMetrics().boundingRect(self.overlay_text).adjusted(-10, -6, 10, 6)
                br.moveCenter(self.rect().center())
                br.moveTop(18)
                p.setBrush(QColor(0, 0, 0, 150)); p.setPen(Qt.NoPen)
                p.drawRoundedRect(br, 8, 8)
                p.setPen(QColor(255, 255, 255))
                p.drawText(br, Qt.AlignCenter, self.overlay_text)

        def crop_widget_rect(self) -> QRectF:
            r = self.image_rect()
            x, y, w, h = self.crop
            return QRectF(r.x() + x * r.width(), r.y() + y * r.height(), w * r.width(), h * r.height())

        def _paint_crop(self, p: QPainter, r: QRectF):
            c = self.crop_widget_rect()
            path = QPainterPath(); path.addRect(r)
            hole = QPainterPath(); hole.addRect(c)
            p.fillPath(path.subtracted(hole), QColor(0, 0, 0, 150))
            p.setPen(QPen(QColor(255, 255, 255, 90), 1))
            for i in (1, 2):
                x = c.x() + c.width() * i / 3
                y = c.y() + c.height() * i / 3
                p.drawLine(QPointF(x, c.top()), QPointF(x, c.bottom()))
                p.drawLine(QPointF(c.left(), y), QPointF(c.right(), y))
            p.setPen(QPen(QColor(255, 255, 255), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRect(c)
            p.setBrush(QColor(255, 255, 255))
            for pt in self._handle_points(c).values():
                p.drawRect(QRectF(pt.x() - HANDLE / 2, pt.y() - HANDLE / 2, HANDLE, HANDLE))

        @staticmethod
        def _handle_points(c: QRectF):
            return {
                "tl": c.topLeft(), "tr": c.topRight(), "bl": c.bottomLeft(), "br": c.bottomRight(),
                "t": QPointF(c.center().x(), c.top()), "b": QPointF(c.center().x(), c.bottom()),
                "l": QPointF(c.left(), c.center().y()), "r": QPointF(c.right(), c.center().y()),
            }

        # ---------- crop helpers ----------
        def set_crop_aspect(self, aspect: float | None):
            """aspect = width/height in image pixels, None = free."""
            self.crop_aspect = aspect
            if aspect and self._img:
                W, H = self._img.width(), self._img.height()
                if W / H > aspect:
                    h = 1.0; w = aspect * H / W
                else:
                    w = 1.0; h = W / aspect / H
                self.crop = ((1 - w) / 2, (1 - h) / 2, w, h)
                self.cropChanged.emit(self.crop)
            self.update()

        def _hit_handle(self, pos: QPointF):
            c = self.crop_widget_rect()
            for name, pt in self._handle_points(c).items():
                if abs(pos.x() - pt.x()) <= HANDLE and abs(pos.y() - pt.y()) <= HANDLE:
                    return name
            if c.contains(pos):
                return "move"
            if self.rotate_enabled:
                for pt in (c.topLeft(), c.topRight(), c.bottomLeft(), c.bottomRight()):
                    if (pos - pt).manhattanLength() <= ROTATE_ZONE:
                        return "rotate"
            return None

        def _apply_crop_drag(self, pos: QPointF):
            kind, start_pos, start_crop = self._crop_drag
            r = self.image_rect()
            if r.width() <= 0:
                return
            dx = (pos.x() - start_pos.x()) / r.width()
            dy = (pos.y() - start_pos.y()) / r.height()
            x, y, w, h = start_crop
            minw = 32 / r.width(); minh = 32 / r.height()
            if kind == "move":
                x = min(max(0.0, x + dx), 1 - w)
                y = min(max(0.0, y + dy), 1 - h)
                self.crop = (x, y, w, h)
            else:
                l, t, rr, b = x, y, x + w, y + h
                if "l" in kind: l = min(max(0.0, l + dx), rr - minw)
                if "r" in kind: rr = max(min(1.0, rr + dx), l + minw)
                if "t" in kind: t = min(max(0.0, t + dy), b - minh)
                if "b" in kind: b = max(min(1.0, b + dy), t + minh)
                if self.crop_aspect and self._img:
                    W, H = self._img.width(), self._img.height()
                    k = self.crop_aspect * H / W   # normalised w/h ratio
                    nw, nh = rr - l, b - t
                    if kind in ("t", "b"):
                        nw = nh * k
                    elif kind in ("l", "r"):
                        nh = nw / k
                    else:
                        if nw / nh > k: nw = nh * k
                        else: nh = nw / k
                    # anchor opposite side/corner
                    cx = (l + rr) / 2; cy = (t + b) / 2
                    if "l" in kind: l = rr - nw
                    elif "r" in kind: rr = l + nw
                    else: l, rr = cx - nw / 2, cx + nw / 2
                    if "t" in kind: t = b - nh
                    elif "b" in kind: b = t + nh
                    else: t, b = cy - nh / 2, cy + nh / 2
                    if l < 0 or t < 0 or rr > 1 or b > 1:
                        return  # would leave image; ignore this step
                self.crop = (l, t, rr - l, b - t)
            self.cropChanged.emit(self.crop)
            self.update()

        # ---------- events ----------
        def wheelEvent(self, ev):
            if not self._img or self.crop_mode or not self.zoom_enabled:
                return Base.wheelEvent(self, ev)
            factor = 1.0 + ev.angleDelta().y() / 600.0
            self.set_zoom(self.scale() * factor, ev.position())

        def mouseDoubleClickEvent(self, ev):
            if self.crop_mode or not self.zoom_enabled or not self._img:
                return
            if self._fit and self.fit_scale() < 1.0:
                self.set_zoom(1.0, ev.position())
            elif self._fit:
                self.set_zoom(self.fit_scale() * 2.5, ev.position())
            else:
                self.fitToWindow()
                self.zoomChanged.emit(self.scale())

        def mousePressEvent(self, ev):
            if ev.button() != Qt.LeftButton:
                return
            pos = ev.position()
            self._moved = False
            if self.crop_mode:
                hit = self._hit_handle(pos)
                if hit == "rotate":
                    c = self.crop_widget_rect().center()
                    self._rot_drag = (c, math.atan2(pos.y() - c.y(), pos.x() - c.x()))
                    self.rotateStarted.emit()
                elif hit:
                    self._crop_drag = (hit, pos, self.crop)
                return
            self._drag_start = pos
            self._drag_center = QPointF(self._center)
            if self.hold_enabled:
                self._hold_timer.start()

        def _hold_start(self):
            if not self._moved:
                self._holding = True
                self.pressHeld.emit(True)

        def mouseMoveEvent(self, ev):
            pos = ev.position()
            if self.crop_mode:
                if self._rot_drag:
                    c, a0 = self._rot_drag
                    a = math.atan2(pos.y() - c.y(), pos.x() - c.x())
                    d = math.degrees(a - a0)
                    d = (d + 180) % 360 - 180
                    self.rotateDragged.emit(d, bool(ev.modifiers() & Qt.ShiftModifier))
                elif self._crop_drag:
                    self._apply_crop_drag(pos)
                else:
                    hit = self._hit_handle(pos)
                    if hit == "rotate":
                        self.setCursor(rotate_cursor())
                        return
                    cur = {"tl": Qt.SizeFDiagCursor, "br": Qt.SizeFDiagCursor, "tr": Qt.SizeBDiagCursor,
                           "bl": Qt.SizeBDiagCursor, "t": Qt.SizeVerCursor, "b": Qt.SizeVerCursor,
                           "l": Qt.SizeHorCursor, "r": Qt.SizeHorCursor, "move": Qt.SizeAllCursor}.get(hit, Qt.ArrowCursor)
                    self.setCursor(cur)
                return
            if self._drag_start is not None and ev.buttons() & Qt.LeftButton:
                d = pos - self._drag_start
                if abs(d.x()) + abs(d.y()) > 4:
                    self._moved = True
                    self._hold_timer.stop()
                if not self._fit and self._img:
                    s = self.scale()
                    self._center = QPointF(self._drag_center.x() - d.x() / (self._img.width() * s),
                                           self._drag_center.y() - d.y() / (self._img.height() * s))
                    self._clamp_center()
                    self.update()

        def mouseReleaseEvent(self, ev):
            if self.crop_mode:
                self._crop_drag = None
                if self._rot_drag:
                    self._rot_drag = None
                    self.rotateFinished.emit()
                return
            self._hold_timer.stop()
            if self._holding:
                self._holding = False
                self.pressHeld.emit(False)
            elif not self._moved and ev.button() == Qt.LeftButton and self._drag_start is not None:
                self.clicked.emit()
            self._drag_start = None

        def resizeEvent(self, ev):
            if not self._fit:
                self._clamp_center()
            Base.resizeEvent(self, ev)

    if gpu:
        def paintGL(self):
            p = QPainter(self)
            self._paint(p)
            p.end()
        _Canvas.paintGL = paintGL
        del _Canvas.paintEvent           # QOpenGLWidget drives painting through paintGL
    _Canvas.gpu = gpu
    _Canvas.__name__ = "ImageCanvasGL" if gpu else "ImageCanvasCPU"
    return _Canvas


ImageCanvasCPU = _build(QWidget, False)
_gl_class = None
CANVAS_CLASSES: tuple = (ImageCanvasCPU,)


def gpu_drawing_available() -> bool:
    """True when OpenGL 2.1+ with framebuffer objects works (it doesn't on some VMs / remote desktops)."""
    try:
        from PySide6.QtGui import QOffscreenSurface, QOpenGLContext
        ctx = QOpenGLContext()
        if not ctx.create():
            return False
        surf = QOffscreenSurface()
        surf.setFormat(ctx.format())
        surf.create()
        if not ctx.makeCurrent(surf):
            return False
        fmt = ctx.format()
        ok = (fmt.majorVersion(), fmt.minorVersion()) >= (3, 0) or ctx.hasExtension(b"GL_ARB_framebuffer_object")
        ctx.doneCurrent()
        return bool(ok)
    except Exception:
        return False


_use_gpu: bool | None = None


def use_gpu_drawing() -> bool:
    global _use_gpu
    if _use_gpu is None:
        from .settings import settings
        _use_gpu = bool(settings().get("perf/gpu_draw")) and gpu_drawing_available()
    return _use_gpu


def ImageCanvas(parent=None):
    """Create a canvas: GPU-drawn (OpenGL) when enabled and available, otherwise CPU-drawn."""
    global _gl_class, CANVAS_CLASSES
    if use_gpu_drawing():
        if _gl_class is None:
            from PySide6.QtOpenGLWidgets import QOpenGLWidget
            _gl_class = _build(QOpenGLWidget, True)
            CANVAS_CLASSES = (ImageCanvasCPU, _gl_class)
        return _gl_class(parent)
    return ImageCanvasCPU(parent)
