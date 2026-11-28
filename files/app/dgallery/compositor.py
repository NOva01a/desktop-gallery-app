"""Draws one frame of a project for the live preview (Qt's QPainter, on a worker thread).

It follows the same rules as the export (project_export.py): each video track is drawn into its
own transparent layer (clips, transitions, fades), and the layers are stacked over the
background from the bottom up using the track's blend mode.
"""
from __future__ import annotations

import math
import threading
from collections import OrderedDict

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QTransform

from . import project as P
from .project import Clip, Project

COMP = {
    "normal": QPainter.CompositionMode_SourceOver,
    "multiply": QPainter.CompositionMode_Multiply,
    "screen": QPainter.CompositionMode_Screen,
    "overlay": QPainter.CompositionMode_Overlay,
    "add": QPainter.CompositionMode_Plus,
    "lighten": QPainter.CompositionMode_Lighten,
    "darken": QPainter.CompositionMode_Darken,
    "difference": QPainter.CompositionMode_Difference,
}

_FMT = QImage.Format_ARGB32_Premultiplied


# ------------------------------------------------------------------ still images (photos / sequences)
class StillCache:
    """Photos and image-sequence frames, loaded once at preview size."""

    def __init__(self, max_items=60):
        self.items: OrderedDict = OrderedDict()
        self.max = max_items
        self.lock = threading.Lock()

    def get(self, path: str, max_side: int) -> QImage | None:
        key = (path, max_side)
        with self.lock:
            img = self.items.get(key)
            if img is not None:
                self.items.move_to_end(key)
                return img
        try:
            from .thumbs import load_image, pil_to_qimage
            im = load_image(path, max_side=max_side)
            if im.mode != "RGBA":
                im = im.convert("RGBA")
            img = pil_to_qimage(im).convertToFormat(_FMT)
        except Exception:
            return None
        with self.lock:
            self.items[key] = img
            while len(self.items) > self.max:
                self.items.popitem(last=False)
        return img


stills = StillCache()


def clip_frame_image(c: Clip, t: float, frames: dict, max_side: int) -> QImage | None:
    """The source picture of clip c at timeline time t (before any of the clip's settings)."""
    if c.kind == "video":
        return frames.get(c.id)
    if c.kind == "image":
        return stills.get(c.path, max_side)
    if c.kind == "sequence":
        n = int(math.floor(c.source_time(t) * c.seq_fps + 1e-6))
        total = max(1, int(round((c.src_dur or 0) * c.seq_fps)))
        n = min(max(0, n), total - 1)
        return stills.get(c.path % (c.seq_start + n), max_side)
    return None


def _looked(c: Clip, img: QImage) -> QImage:
    """Apply the clip's colour adjustments / filter (same pipeline as photos)."""
    if not c.has_look():
        return img
    from .editing import render
    from .thumbs import pil_to_qimage
    from PIL import Image
    import numpy as np
    src = img.convertToFormat(QImage.Format_RGBA8888)
    w, h = src.width(), src.height()
    buf = np.frombuffer(src.constBits(), dtype=np.uint8, count=src.bytesPerLine() * h).reshape(h, src.bytesPerLine())
    arr = np.ascontiguousarray(buf[:, : w * 4]).reshape(h, w, 4)
    im = Image.fromarray(arr, "RGBA")
    out = render(im, c.edit_state(), fast=True, sharpen_scale=w / max(1, c.src_w or w))
    return pil_to_qimage(out.convert("RGBA")).convertToFormat(_FMT)


def fade_factor(c: Clip, t: float) -> float:
    f = 1.0
    if c.fade_in > 0.01:
        f = min(f, max(0.0, (t - c.start) / c.fade_in))
    if c.fade_out > 0.01:
        f = min(f, max(0.0, (c.end - t) / c.fade_out))
    return max(0.0, min(1.0, f))


def clip_polygon(c: Clip, W: float, H: float):
    """Corners of the visible part of the clip on the canvas, for hit-testing and the gizmo."""
    return [QPointF(x, y) for x, y in P.clip_corners(c, W, H)]


def draw_clip(p: QPainter, c: Clip, img: QImage, W: int, H: int, opacity: float, blur_fill: bool = False):
    """Draw one clip's picture onto a canvas-sized painter with all its settings."""
    if img is None or img.isNull():
        return
    img = _looked(c, img)
    iw, ih = img.width(), img.height()
    l, t, r, b = c.crop          # measured on the picture as shown (after flipping)
    if c.flip_h:
        l, r = r, l
    if c.flip_v:
        t, b = b, t
    src = QRectF(iw * l, ih * t, iw * (1 - l - r), ih * (1 - t - b))
    fw, fh, vw, vh, ox, oy, px, py = P.clip_layout(c, W, H)
    if c.fill == "blur" or blur_fill:
        _blur_fill(p, img, src, W, H, opacity)
    p.save()
    p.setOpacity(max(0.0, min(1.0, opacity * c.opacity)))
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.translate(px, py)
    if abs(c.rotation) > 0.01:
        p.rotate(c.rotation)
    p.translate(ox, oy)
    p.scale(-1 if c.flip_h else 1, -1 if c.flip_v else 1)
    p.drawImage(QRectF(-vw / 2, -vh / 2, vw, vh), img, src)
    p.restore()


def _blur_fill(p: QPainter, img: QImage, src: QRectF, W: int, H: int, opacity: float):
    """Blurred, enlarged, slightly darkened copy that covers the canvas (like the export)."""
    sw, sh = max(2, W // 16), max(2, H // 16)
    k = max(W / src.width(), H / src.height())
    cw, ch = W / k, H / k
    crop = QRectF(src.center().x() - cw / 2, src.center().y() - ch / 2, cw, ch)
    small = QImage(sw, sh, _FMT)
    small.fill(Qt.black)
    q = QPainter(small)
    q.setRenderHint(QPainter.SmoothPixmapTransform)
    q.drawImage(QRectF(0, 0, sw, sh), img, crop)
    q.fillRect(0, 0, sw, sh, QColor(0, 0, 0, 51))     # 80 % brightness
    q.end()
    tiny = small.scaled(max(2, sw // 3), max(2, sh // 3), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    p.save()
    p.setOpacity(opacity)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.drawImage(QRectF(0, 0, W, H), tiny)
    p.restore()


def _element(c: Clip, t: float, frames: dict, W: int, H: int, max_side: int, blur: bool = False) -> QImage:
    layer = QImage(W, H, _FMT)
    layer.fill(Qt.transparent)
    p = QPainter(layer)
    draw_clip(p, c, clip_frame_image(c, t, frames, max_side), W, H, fade_factor(c, t), blur)
    p.end()
    return layer


def _clear(W, H) -> QImage:
    img = QImage(W, H, _FMT)
    img.fill(Qt.transparent)
    return img


def _transition(p: QPainter, kind: str, a: QImage, b: QImage, prog: float, W: int, H: int):
    """Mirror ffmpeg's xfade transitions. prog goes 0 -> 1."""
    prog = max(0.0, min(1.0, prog))
    if kind in ("fadeblack", "fadewhite"):
        # through solid black / white, like ffmpeg's xfade
        solid = QImage(W, H, _FMT)
        solid.fill(Qt.black if kind == "fadeblack" else Qt.white)
        if prog < 0.5:
            p.drawImage(0, 0, _mix(a, solid, prog * 2))
        else:
            p.drawImage(0, 0, _mix(solid, b, prog * 2 - 1))
    elif kind in ("wipeleft", "wiperight", "wipeup", "wipedown"):
        p.drawImage(0, 0, a)
        if kind == "wipeleft":
            r = QRectF(W * (1 - prog), 0, W * prog + 1, H)
        elif kind == "wiperight":
            r = QRectF(0, 0, W * prog, H)
        elif kind == "wipeup":
            r = QRectF(0, H * (1 - prog), W, H * prog + 1)
        else:
            r = QRectF(0, 0, W, H * prog)
        p.save(); p.setClipRect(r); p.setCompositionMode(QPainter.CompositionMode_Source)
        p.drawImage(0, 0, b); p.restore()
    elif kind in ("slideleft", "slideright", "slideup", "slidedown"):
        dx = {"slideleft": -W, "slideright": W}.get(kind, 0) * prog
        dy = {"slideup": -H, "slidedown": H}.get(kind, 0) * prog
        p.drawImage(QPointF(dx, dy), a)
        bx = dx + ({"slideleft": W, "slideright": -W}.get(kind, 0))
        by = dy + ({"slideup": H, "slidedown": -H}.get(kind, 0))
        p.drawImage(QPointF(bx, by), b)
    elif kind == "circleopen":
        p.drawImage(0, 0, a)
        R = math.hypot(W, H) / 2 * prog
        path = QPainterPath(); path.addEllipse(QPointF(W / 2, H / 2), R, R)
        p.save(); p.setClipPath(path); p.setCompositionMode(QPainter.CompositionMode_Source)
        p.drawImage(0, 0, b); p.restore()
    else:   # crossfade: mix every channel, transparency included (like xfade)
        p.drawImage(0, 0, _mix(a, b, prog))


def _mix(a: QImage, b: QImage, f: float) -> QImage:
    import numpy as np
    def arr(img):
        img = img.convertToFormat(_FMT)
        return img, np.frombuffer(img.constBits(), dtype=np.uint8, count=img.sizeInBytes()).reshape(img.height(), img.bytesPerLine())
    ia, aa = arr(a)
    ib, ab = arr(b)
    out = (aa.astype(np.float32) * (1 - f) + ab.astype(np.float32) * f + 0.5).astype(np.uint8)
    res = QImage(out.data, ia.width(), ia.height(), ia.bytesPerLine(), _FMT).copy()
    return res


def active_visual(project: Project, t: float):
    """Per visible video track (bottom first): (track, clip, clip it's blending from or None)."""
    out = []
    for tr in reversed(project.video_tracks()):
        if tr.hidden:
            continue
        cur = None
        for c in sorted(tr.clips, key=lambda c: c.start):
            if c.is_visual and c.start - 1e-6 <= t < c.end:
                cur = c
        prev = None
        if cur is not None and cur.trans_in and t < cur.start + cur.trans_dur:
            pp = tr.paired_prev(cur)
            if pp is not None and pp.end > t:
                prev = pp
        out.append((tr, cur, prev))
    return out


def render(project: Project, t: float, frames: dict, W: int, H: int, checker: bool = True,
           max_side: int = 1280) -> QImage:
    """The whole canvas at time t, W*H pixels (preview size)."""
    out = QImage(W, H, _FMT)
    if project.background == "transparent":
        out.fill(Qt.transparent)
    elif project.background == "color":
        out.fill(QColor(project.bg_color))
    else:
        out.fill(Qt.black)
    p = QPainter(out)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    main = project.main_track()
    for tr, cur, prev in active_visual(project, t):
        if cur is None:
            continue
        blur = project.background == "blur" and tr is main
        layer = QImage(W, H, _FMT)
        layer.fill(Qt.transparent)
        lp = QPainter(layer)
        lp.setRenderHint(QPainter.SmoothPixmapTransform)
        el = lambda c: _element(c, t, frames, W, H, max_side, blur)
        if prev is not None:                                    # blending from the clip before
            _transition(lp, cur.trans_in.get("type", "crossfade"), el(prev), el(cur),
                        (t - cur.start) / max(0.01, cur.trans_dur), W, H)
        elif cur.trans_in and t < cur.start + cur.trans_dur:    # blending in from what's below
            _transition(lp, cur.trans_in.get("type", "crossfade"), _clear(W, H), el(cur),
                        (t - cur.start) / max(0.01, cur.trans_dur), W, H)
        elif cur.trans_out and t > cur.end - cur.trans_out_dur and tr.paired_next(cur) is None:
            d = max(0.01, cur.trans_out_dur)
            _transition(lp, cur.trans_out.get("type", "crossfade"), el(cur), _clear(W, H),
                        (t - (cur.end - d)) / d, W, H)
        else:
            draw_clip(lp, cur, clip_frame_image(cur, t, frames, max_side), W, H, fade_factor(cur, t), blur)
        lp.end()
        p.setCompositionMode(COMP.get(tr.blend, QPainter.CompositionMode_SourceOver))
        p.drawImage(0, 0, layer)
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
    p.end()
    return out


def preview_size(project: Project, max_side: int) -> tuple[int, int]:
    k = min(1.0, max_side / max(project.width, project.height))
    return max(2, int(project.width * k)), max(2, int(project.height * k))
