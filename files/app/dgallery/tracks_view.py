"""The multi-track timeline of the advanced video editor.

Video tracks sit above audio tracks. Clips can be dragged to move them (between tracks of the
same kind), their ends dragged to trim (yellow handles; cyan when only part of the source is
used, i.e. the clip has been sliced), the small circles at their top corners dragged to set
fades, and the diamond between two touching clips clicked to add a transition.
Files can be dropped onto a track from the gallery panel or File Explorer.
"""
from __future__ import annotations

import os

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QScrollBar, QToolTip, QVBoxLayout, QWidget

from . import icons, theme, waveform
from .project import BLEND_MODES, Clip, Track
from .utils import fmt_time

HEADER_W = 158
RULER_H = 26
VIDEO_H = 66
AUDIO_H = 52
GAP = 3
HANDLE = 10
FADE_R = 5
SNAP_PX = 8
YELLOW = QColor(255, 196, 0)
CYAN = QColor(0, 200, 235)
LOCKED = QColor(255, 105, 90)       # selection colour of a clip locked on the canvas


class _Strips:
    """A few thumbnails per video file for drawing clips (cached on disk like the simple timeline)."""
    N = 24

    def __init__(self, owner):
        self.owner = owner
        self.thumbs: dict[str, list] = {}
        self.grabber = None
        self.jobs: dict[int, str] = {}

    def get(self, path: str, dur: float):
        th = self.thumbs.get(path)
        if th is None:
            th = self.thumbs[path] = [None] * self.N
            self._load(path, dur)
        return th

    def _load(self, path, dur):
        import hashlib
        from . import cache
        try:
            mt = os.stat(path).st_mtime
        except OSError:
            return
        key = hashlib.sha1(f"{path}|{mt}|{self.N}|track1".encode("utf-8", "surrogatepass")).hexdigest()
        d = cache.folder("strips")
        missing = []
        for i in range(self.N):
            f = d / f"{key}_{i}.jpg"
            img = QImage(str(f)) if f.exists() else QImage()
            if img.isNull():
                missing.append(i)
            else:
                self.thumbs[path][i] = img
        if not missing or dur <= 0:
            return
        if self.grabber is None:
            from .qtgrab import VideoGrabber
            self.grabber = VideoGrabber()
            self.grabber.frameGrabbed.connect(self._got)
        times = [dur * (i + 0.5) / self.N for i in missing]
        jid = self.grabber.enqueue(path, times, max_side=160)
        self.jobs[jid] = (path, key, missing)

    def _got(self, jid, path, j, img):
        job = self.jobs.get(jid)
        if not job:
            return
        p, key, missing = job
        if j < len(missing):
            i = missing[j]
            self.thumbs[p][i] = img
            from . import cache
            try:
                img.save(str(cache.folder("strips") / f"{key}_{i}.jpg"), "JPG", 85)
            except Exception:
                pass
            self.owner.update()


class TrackArea(QWidget):
    """Painted track lanes (the scroll bar lives in TracksView)."""

    def __init__(self, view: "TracksView"):
        super().__init__(view)
        self.v = view
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.strips = _Strips(self)
        waveform.loader().ready.connect(lambda *_: self.update())
        theme.changed.connect(self.update)
        self._press = None        # dict describing the current mouse drag
        self._hover = None
        self._drop = None         # (track index, time) while dragging files over

    # ------------------------------------------------------------ geometry
    @property
    def ed(self):
        return self.v.editor

    def lanes(self):
        """[(track, QRectF lane)] top to bottom."""
        out, y = [], RULER_H + 2
        for tr in self.ed.project.tracks:
            h = VIDEO_H if tr.kind == "video" else AUDIO_H
            out.append((tr, QRectF(HEADER_W, y, self.width() - HEADER_W, h)))
            y += h + GAP
        return out

    def content_height(self):
        return sum((VIDEO_H if t.kind == "video" else AUDIO_H) + GAP for t in self.ed.project.tracks) + RULER_H + 34

    def t_to_x(self, t):
        return HEADER_W + (t - self.v.x0) * self.v.pps

    def x_to_t(self, x):
        return max(0.0, self.v.x0 + (x - HEADER_W) / self.v.pps)

    def clip_rect(self, c: Clip, lane: QRectF) -> QRectF:
        x0, x1 = self.t_to_x(c.start), self.t_to_x(c.end)
        return QRectF(x0, lane.y() + 2, max(3.0, x1 - x0), lane.height() - 4)

    def lane_at(self, y):
        for i, (tr, r) in enumerate(self.lanes()):
            if r.top() - GAP / 2 <= y <= r.bottom() + GAP / 2:
                return i, tr, r
        return None

    # ------------------------------------------------------------ hit testing
    def hit(self, pos: QPointF):
        """What's under the mouse: ('ruler'|'header'|'clip'|'in'|'out'|'fadein'|'fadeout'|'junction'|'lane'|None, ...)."""
        if pos.y() < RULER_H and pos.x() >= HEADER_W:
            return ("ruler",)
        la = self.lane_at(pos.y())
        if la is None:
            return (None,)
        i, tr, lane = la
        if pos.x() < HEADER_W:
            return ("header", tr, lane)
        sel = self.ed.selected_clip()
        # the selected clip's handles (and its linked clips') come first, even where clips overlap
        if sel is not None:
            for c in [sel] + self.ed.project.linked(sel):
                ctr = self.ed.project.track_of(c)
                if ctr is not tr:
                    continue
                r = self.clip_rect(c, lane)
                if not (r.top() <= pos.y() <= r.bottom()):
                    continue
                fy = r.top() + FADE_R + 2
                fxi = self.t_to_x(c.start + c.fade_in) + (FADE_R + 3 if c.fade_in < 0.01 else 0)
                fxo = self.t_to_x(c.end - c.fade_out) - (FADE_R + 3 if c.fade_out < 0.01 else 0)
                if abs(pos.y() - fy) <= FADE_R + 3 and r.width() > 4 * FADE_R + 12:
                    if abs(pos.x() - fxi) <= FADE_R + 3:
                        return ("fadein", c, tr)
                    if abs(pos.x() - fxo) <= FADE_R + 3:
                        return ("fadeout", c, tr)
                if r.left() - HANDLE <= pos.x() <= r.left() + 4:
                    return ("in", c, tr)
                if r.right() - 4 <= pos.x() <= r.right() + HANDLE:
                    return ("out", c, tr)
        # diamonds at the free ends of the selected clip (transition from / to what's below)
        if sel is not None and tr is self.ed.project.track_of(sel) and sel.is_visual:
            for kind, x in self._end_diamonds(sel, tr):
                if abs(pos.x() - x) <= 8 and abs(pos.y() - (lane.top() + 11)) <= 9:
                    return (kind, sel, tr)
        # junction diamonds between touching clips
        for a, b in _pairs(tr):
            jx = self.t_to_x(b.start + tr.overlap_in(b) / 2)
            if abs(pos.x() - jx) <= 8 and abs(pos.y() - (lane.top() + 11)) <= 9:
                return ("junction", b, tr)
        for c in sorted(tr.clips, key=lambda c: c.start, reverse=True):
            r = self.clip_rect(c, lane)
            if r.contains(pos):
                return ("clip", c, tr)
        return ("lane", tr, lane)

    # ------------------------------------------------------------ painting
    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), theme.qc("panel"))
        lanes = self.lanes()
        self._paint_ruler(p)
        sel = self.ed.selected_clip()
        linked = {c.id for c in self.ed.project.linked(sel)} if sel else set()
        multi = set()
        for c in self.ed.selected_clips():
            multi.add(c.id)
            multi.update(x.id for x in self.ed.project.linked(c))
        for tr, lane in lanes:
            self._paint_header(p, tr, lane)
            col = theme.qc("track_video" if tr.kind == "video" else "track_audio")
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(lane.adjusted(2, 0, -2, 0), 4, 4)
            p.save()
            p.setClipRect(lane.adjusted(2, 0, -2, 0))
            for c in sorted(tr.clips, key=lambda c: c.start):
                primary = c.id == (sel.id if sel else None)
                self._paint_clip(p, c, tr, lane, primary or c.id in multi, c.id in linked,
                                 handles=primary or c.id in linked)
            for a, b in _pairs(tr):
                self._paint_junction(p, a, b, lane)
            if sel is not None and sel.is_visual and self.ed.project.track_of(sel) is tr:
                for kind, x in self._end_diamonds(sel, tr):
                    has = bool(sel.trans_in if kind == "end_in" else sel.trans_out)
                    self._paint_diamond(p, x, lane.top() + 11, has,
                                        self._hover is not None and self._hover[0] == kind)
            if self._drop and self._drop[0] is tr:
                x = self.t_to_x(self._drop[1])
                p.setPen(QPen(theme.qc("accent_border"), 3))
                p.drawLine(QPointF(x, lane.top()), QPointF(x, lane.bottom()))
                p.fillRect(lane, theme.qc("accent", 40))
            p.restore()
        # in / out marks
        a, b = self.ed.mark_in, self.ed.mark_out
        top = RULER_H
        bottom = lanes[-1][1].bottom() if lanes else self.height()
        if a is not None and b is not None and b > a:
            p.fillRect(QRectF(self.t_to_x(a), top, self.t_to_x(b) - self.t_to_x(a), bottom - top),
                       QColor(235, 64, 52, 38))
        for m in (a, b):
            if m is not None:
                x = self.t_to_x(m)
                if x >= HEADER_W:
                    p.setPen(QPen(QColor(235, 64, 52), 1.5, Qt.DashLine))
                    p.drawLine(QPointF(x, top), QPointF(x, bottom))
        if self._press and self._press.get("kind") == "marquee" and self._press.get("rect") is not None:
            p.setPen(QPen(theme.qc("accent_border"), 1, Qt.DashLine))
            p.setBrush(theme.qc("accent", 50))
            p.drawRect(self._press["rect"])
        # playhead
        x = self.t_to_x(self.ed.engine.t)
        if x >= HEADER_W - 1:
            p.setPen(QPen(QColor(0, 0, 0, 120), 4))
            p.drawLine(QPointF(x, 2), QPointF(x, bottom))
            p.setPen(QPen(QColor(255, 60, 60), 2))
            p.drawLine(QPointF(x, 2), QPointF(x, bottom))
            p.setBrush(QColor(255, 60, 60)); p.setPen(Qt.NoPen)
            p.drawPolygon(QPolygonF([QPointF(x - 6, 2), QPointF(x + 6, 2), QPointF(x, 10)]))
        if not self.ed.project.duration() and not self._drop:
            p.setPen(theme.qc("dim"))
            f = p.font(); f.setPointSize(10); p.setFont(f)
            r = QRectF(HEADER_W, RULER_H, self.width() - HEADER_W, bottom - RULER_H)
            p.drawText(r, Qt.AlignCenter, "Drag photos, videos and music here from the panel on the left\n"
                                          "(or from File Explorer) to start your video.")
        p.end()

    def _paint_ruler(self, p):
        r = QRectF(HEADER_W, 0, self.width() - HEADER_W, RULER_H)
        p.fillRect(r, theme.qc("ruler"))
        p.fillRect(QRectF(0, 0, HEADER_W, RULER_H), theme.qc("ruler"))
        pps = self.v.pps
        step = next((s for s in (0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600) if s * pps >= 70), 1200)
        t = (int(self.v.x0 / step)) * step
        p.setPen(theme.qc("ruler_text"))
        f = p.font(); f.setPointSize(8); p.setFont(f)
        while True:
            x = self.t_to_x(t)
            if x > self.width():
                break
            if x >= HEADER_W:
                p.drawLine(QPointF(x, RULER_H - 9), QPointF(x, RULER_H))
                p.drawText(QPointF(x + 3, RULER_H - 11), fmt_time(t, show_ms=step < 1))
                for k in range(1, 5):
                    xx = self.t_to_x(t + step * k / 5)
                    p.drawLine(QPointF(xx, RULER_H - 4), QPointF(xx, RULER_H))
            t += step
        p.setPen(theme.qc("dim"))
        p.drawText(QRectF(8, 0, HEADER_W - 12, RULER_H), Qt.AlignVCenter | Qt.AlignLeft,
                   f"{fmt_time(self.ed.engine.t, True)}")

    def _paint_header(self, p, tr: Track, lane: QRectF):
        r = QRectF(4, lane.y(), HEADER_W - 8, lane.height())
        p.setPen(Qt.NoPen)
        p.setBrush(theme.qc("track_header"))
        p.drawRoundedRect(r, 4, 4)
        p.setPen(theme.qc("text"))
        f = p.font(); f.setPointSize(9); f.setBold(True); p.setFont(f)
        icon = "film" if tr.kind == "video" else "music"
        p.drawPixmap(QRectF(r.x() + 6, r.y() + 7, 16, 16).toRect(), icons._render(icon, theme.c("dim"), 32))
        p.drawText(QRectF(r.x() + 27, r.y() + 4, r.width() - 56, 20), Qt.AlignVCenter | Qt.AlignLeft, tr.name)
        f.setBold(False); f.setPointSize(8); p.setFont(f)
        eye = self.eye_rect(lane)
        if tr.kind == "video":
            name = "eye_off" if tr.hidden else "eye"
        else:
            name = "mute" if tr.hidden else "volume"
        p.drawPixmap(eye.toRect(), icons._render(name, theme.c("warn") if tr.hidden else theme.c("text2"), 36))
        if tr.kind == "video" and tr is not self.ed.project.video_tracks()[-1]:
            br = self.blend_rect(lane)
            p.setPen(QPen(theme.qc("border"), 1)); p.setBrush(theme.qc("surface"))
            p.drawRoundedRect(br, 3, 3)
            p.setPen(theme.qc("text2"))
            label = next(l for k, l, _m, _t in BLEND_MODES if k == tr.blend)
            p.drawText(br.adjusted(5, 0, -12, 0), Qt.AlignVCenter | Qt.AlignLeft, f"Blend: {label}")
            p.drawText(br.adjusted(0, 0, -4, 0), Qt.AlignVCenter | Qt.AlignRight, "▾")
        elif tr.kind == "video":
            p.setPen(theme.qc("dim"))
            p.drawText(QRectF(r.x() + 8, r.bottom() - 22, r.width() - 12, 18), Qt.AlignVCenter, "Main track")

    def eye_rect(self, lane):
        return QRectF(HEADER_W - 30, lane.y() + 6, 18, 18)

    def blend_rect(self, lane):
        return QRectF(10, lane.bottom() - 24, HEADER_W - 22, 19)

    def _paint_clip(self, p, c: Clip, tr: Track, lane: QRectF, selected: bool, linked: bool, handles: bool = True):
        r = self.clip_rect(c, lane)
        if r.right() < HEADER_W or r.left() > self.width():
            return
        base = theme.qc({"video": "clip_video", "image": "clip_image", "sequence": "clip_image",
                         "audio": "clip_audio"}[c.kind])
        if c.offline:
            base = QColor(150, 40, 40)
        path = QPainterPath(); path.addRoundedRect(r, 5, 5)
        p.save()
        p.setClipPath(path, Qt.IntersectClip)
        p.fillRect(r, base.darker(115))
        body = r.adjusted(0, 17, 0, 0)
        if c.kind == "video" and not c.offline:
            self._paint_strip(p, c, body)
        elif c.kind in ("image", "sequence") and not c.offline:
            self._paint_still(p, c, body)
        elif c.kind == "audio" and not c.offline:
            wl = waveform.loader()
            got = wl.peaks(c.path)
            if got is None:
                wl.request(c.path)
            else:
                peaks, _d = got
                wr = r.adjusted(0, 16, 0, -2)
                # draw the visible part only
                x0 = max(wr.left(), HEADER_W); x1 = min(wr.right(), self.width())
                if x1 > x0:
                    t0 = c.source_time(self.x_to_t(x0)); t1 = c.source_time(self.x_to_t(x1))
                    gain = min(2.0, c.volume / 100.0) if not c.muted else 0.0
                    sub = QRectF(x0, wr.y() + wr.height() * (1 - min(1, gain)) / 2, x1 - x0,
                                 wr.height() * min(1.0, max(0.15, gain)))
                    waveform.draw(p, sub, peaks, t0, t1, QColor(220, 240, 250, 210))
        # title bar
        p.fillRect(QRectF(r.x(), r.y(), r.width(), 17), base)
        p.setPen(theme.qc("clip_text"))
        f = p.font(); f.setPointSize(8); p.setFont(f)
        label = c.display_name()
        if c.offline:
            label = "Missing file: " + label
        if abs(c.speed - 1.0) > 1e-3:
            label = f"{c.speed:g}×  " + label
        if c.kind == "audio" and c.muted:
            label = "(muted)  " + label
        tx = max(r.x(), HEADER_W) + 5
        if c.link:
            p.drawPixmap(QRectF(tx, r.y() + 2, 13, 13).toRect(), icons._render("link", "#ffffff", 26))
            tx += 16
        p.drawText(QRectF(tx, r.y(), r.right() - tx - 4, 17), Qt.AlignVCenter | Qt.AlignLeft,
                   p.fontMetrics().elidedText(label, Qt.ElideRight, int(max(0, r.right() - tx - 4))))
        # fades: dark wedge
        for side, d in (("in", c.fade_in), ("out", c.fade_out)):
            if d > 0.01:
                w = d * self.v.pps
                if side == "in":
                    poly = QPolygonF([QPointF(r.left(), r.top()), QPointF(r.left() + w, r.top()), QPointF(r.left(), r.bottom())])
                else:
                    poly = QPolygonF([QPointF(r.right(), r.top()), QPointF(r.right() - w, r.top()), QPointF(r.right(), r.bottom())])
                p.setPen(Qt.NoPen); p.setBrush(QColor(0, 0, 0, 90)); p.drawPolygon(poly)
        # transition overlap at the start
        if c.trans_in:          # white = blends with the clip before; blue = blends in over what's below
            solo = tr.paired_prev(c) is None
            w = c.trans_dur * self.v.pps
            tr_r = QRectF(r.left(), r.top() + 17, w, r.height() - 17)
            g = QLinearGradient(tr_r.topLeft(), tr_r.topRight())
            col = QColor(120, 200, 255) if solo else QColor(255, 255, 255)
            g.setColorAt(0, QColor(col.red(), col.green(), col.blue(), 130)); g.setColorAt(1, QColor(col.red(), col.green(), col.blue(), 0))
            p.fillRect(tr_r, QBrush(g))
        if c.trans_out and tr.paired_next(c) is None:
            w = c.trans_out_dur * self.v.pps
            tr_r = QRectF(r.right() - w, r.top() + 17, w, r.height() - 17)
            g = QLinearGradient(tr_r.topLeft(), tr_r.topRight())
            g.setColorAt(0, QColor(120, 200, 255, 0)); g.setColorAt(1, QColor(120, 200, 255, 130))
            p.fillRect(tr_r, QBrush(g))
        if c.locked and c.is_visual and r.width() > 26 and r.height() > 36:
            # badge in the bottom-left corner of the visible part: locked on the canvas
            bx = max(r.left(), HEADER_W) + 5
            badge = QRectF(bx, r.bottom() - 21, 17, 17)
            p.setPen(Qt.NoPen); p.setBrush(QColor(LOCKED.red(), LOCKED.green(), LOCKED.blue(), 225))
            p.drawRoundedRect(badge, 4, 4)
            p.drawPixmap(badge.adjusted(2, 2, -2, -2).toRect(), icons._render("lock", "#ffffff", 26))
        p.restore()
        # outline / selection gizmo
        if selected or linked:
            col = CYAN if c.sliced else LOCKED if (c.locked and c.is_visual) else YELLOW
            if linked and not selected:
                col = QColor(col.red(), col.green(), col.blue(), 150)
            p.setPen(QPen(col, 3 if selected else 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 5, 5)
            if not handles:          # also selected, but trim / fade handles only on the main one
                return
            p.setPen(Qt.NoPen); p.setBrush(col)
            p.drawRoundedRect(QRectF(r.left() - HANDLE + 2, r.top(), HANDLE, r.height()), 3, 3)
            p.drawRoundedRect(QRectF(r.right() - 2, r.top(), HANDLE, r.height()), 3, 3)
            grip = QColor(0, 60, 80) if c.sliced else QColor(80, 20, 10) if col == LOCKED else QColor(60, 40, 0)
            p.setPen(QPen(grip, 1.5))
            for gx in (r.left() - HANDLE / 2 + 2, r.right() + HANDLE / 2 - 2):
                p.drawLine(QPointF(gx, r.center().y() - 7), QPointF(gx, r.center().y() + 7))
            # fade handles
            p.setPen(QPen(QColor(0, 0, 0, 150), 1)); p.setBrush(QColor(255, 255, 255))
            fy = r.top() + FADE_R + 2
            fxi = self.t_to_x(c.start + c.fade_in) + (FADE_R + 3 if c.fade_in < 0.01 else 0)
            fxo = self.t_to_x(c.end - c.fade_out) - (FADE_R + 3 if c.fade_out < 0.01 else 0)
            if r.width() > 4 * FADE_R + 12:
                p.drawEllipse(QPointF(fxi, fy), FADE_R, FADE_R)
                p.drawEllipse(QPointF(fxo, fy), FADE_R, FADE_R)
        else:
            p.setPen(QPen(QColor(0, 0, 0, 90), 1)); p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 5, 5)

    def _paint_strip(self, p, c: Clip, body: QRectF):
        thumbs = self.strips.get(c.path, c.src_dur or 0)
        tw = body.height() * 16 / 9
        x = body.left()
        x_start = max(HEADER_W, body.left())
        x = body.left() + int((x_start - body.left()) / tw) * tw
        while x < min(body.right(), self.width()):
            t = c.source_time(self.x_to_t(x + tw / 2))
            i = int(min(len(thumbs) - 1, max(0, t / max(0.01, c.src_dur or 1) * len(thumbs))))
            img = thumbs[i]
            cell = QRectF(x, body.top(), tw, body.height())
            if img is not None and not img.isNull():
                sw = img.height() * cell.width() / cell.height()
                src = QRectF((img.width() - sw) / 2, 0, sw, img.height())
                if sw > img.width():
                    sh = img.width() * cell.height() / cell.width()
                    src = QRectF(0, (img.height() - sh) / 2, img.width(), sh)
                p.drawImage(cell, img, src)
            x += tw

    def _paint_still(self, p, c: Clip, body: QRectF):
        from .compositor import stills
        path = c.path if c.kind == "image" else (c.path % c.seq_start)
        img = stills.get(path, 160)
        if img is None:
            return
        tw = body.height() * img.width() / max(1, img.height())
        x = body.left()
        while x < min(body.right(), self.width()):
            if x + tw >= HEADER_W:
                p.drawImage(QRectF(x, body.top(), tw, body.height()), img)
            x += tw + 2

    def _end_diamonds(self, c: Clip, tr: Track):
        """('end_in', x) / ('end_out', x) for ends of c that don't touch another clip."""
        out = []
        prev, nxt = tr.prev_clip(c), tr.next_clip(c)
        if prev is None or c.start > prev.end + 0.05:
            out.append(("end_in", self.t_to_x(c.start + c.trans_dur / 2) + (12 if not c.trans_in else 0)))
        if nxt is None or nxt.start > c.end + 0.05:
            out.append(("end_out", self.t_to_x(c.end - c.trans_out_dur / 2) - (12 if not c.trans_out else 0)))
        return out

    def _paint_diamond(self, p, x, y, has, hot):
        d = 7 if hot else 6
        poly = QPolygonF([QPointF(x, y - d), QPointF(x + d, y), QPointF(x, y + d), QPointF(x - d, y)])
        p.setPen(QPen(QColor(0, 0, 0, 160), 1))
        p.setBrush(QColor(120, 200, 255) if has else QColor(255, 255, 255, 230 if hot else 170))
        p.drawPolygon(poly)
        if not has:
            p.setPen(QPen(QColor(40, 40, 40), 1.5))
            p.drawLine(QPointF(x - 3, y), QPointF(x + 3, y)); p.drawLine(QPointF(x, y - 3), QPointF(x, y + 3))

    def _paint_junction(self, p, a: Clip, b: Clip, lane: QRectF):
        tr = self.ed.project.track_of(b)
        x = self.t_to_x(b.start + (tr.overlap_in(b) / 2 if tr else 0.0))
        y = lane.top() + 11
        hot = self._hover and self._hover[0] == "junction" and self._hover[1].id == b.id
        if not (b.trans_in or hot or (self._hover and self._hover[0] in ("clip", "junction"))):
            return
        d = 7 if hot else 6
        poly = QPolygonF([QPointF(x, y - d), QPointF(x + d, y), QPointF(x, y + d), QPointF(x - d, y)])
        p.setPen(QPen(QColor(0, 0, 0, 160), 1))
        p.setBrush(QColor(255, 196, 0) if b.trans_in else QColor(255, 255, 255, 230 if hot else 160))
        p.drawPolygon(poly)
        if not b.trans_in:
            p.setPen(QPen(QColor(40, 40, 40), 1.5))
            p.drawLine(QPointF(x - 3, y), QPointF(x + 3, y)); p.drawLine(QPointF(x, y - 3), QPointF(x, y + 3))

    # ------------------------------------------------------------ mouse
    def _snap(self, t: float, exclude: set) -> float:
        from .project import snap_points
        if not self.v.snapping:
            return t
        pts = snap_points(self.ed.project, exclude) + [self.ed.engine.t]
        pts += [m for m in (self.ed.mark_in, self.ed.mark_out) if m is not None]
        best = min(pts, key=lambda q: abs(q - t), default=t)
        return best if abs(best - t) * self.v.pps <= SNAP_PX else t

    def mousePressEvent(self, ev):
        pos = ev.position()
        h = self.hit(pos)
        kind = h[0]
        self.setFocus()
        if ev.button() == Qt.RightButton:
            if kind in ("clip", "in", "out", "fadein", "fadeout"):
                self.ed.select(h[1].id)
                self.ed.clip_menu(h[1], self.mapToGlobal(pos.toPoint()))
            elif kind in ("junction", "end_in"):
                self.ed.transition_menu(h[1], self.mapToGlobal(pos.toPoint()))
            elif kind == "end_out":
                self.ed.transition_menu(h[1], self.mapToGlobal(pos.toPoint()), out=True)
            elif kind == "header":
                self.ed.track_menu(h[1], self.mapToGlobal(pos.toPoint()))
            elif kind == "lane":
                self.ed.lane_menu(h[1], self.x_to_t(pos.x()), self.mapToGlobal(pos.toPoint()))
            return
        if ev.button() != Qt.LeftButton:
            return
        mods = ev.modifiers()
        if kind == "lane":
            # drag on empty track space: draw a box to select clips; a plain click deselects and moves the playhead
            self._press = {"kind": "marquee", "x": pos.x(), "y": pos.y(), "rect": None,
                           "add": bool(mods & (Qt.ControlModifier | Qt.ShiftModifier))}
            return
        if kind == "ruler" or kind is None:
            self._press = {"kind": "scrub"}
            self.ed.scrub_start()
            self.ed.seek(self._snap(self.x_to_t(pos.x()), set()) if kind == "ruler" else self.x_to_t(pos.x()))
            return
        if kind == "header":
            tr, lane = h[1], h[2]
            if self.eye_rect(lane).adjusted(-3, -3, 3, 3).contains(pos):
                self.ed.toggle_track(tr)
            elif tr.kind == "video" and self.blend_rect(lane).contains(pos) and tr is not self.ed.project.video_tracks()[-1]:
                self.ed.blend_menu(tr, self.mapToGlobal(self.blend_rect(lane).bottomLeft().toPoint()))
            return
        if kind in ("junction", "end_in", "end_out"):
            self.ed.select(h[1].id)
            self.ed.transition_menu(h[1], self.mapToGlobal(pos.toPoint()), out=kind == "end_out")
            return
        c = h[1]
        sel_ids = {x.id for x in self.ed.selected_clips()}
        group_ids = set(sel_ids)
        for x in self.ed.selected_clips():
            group_ids.update(y.id for y in self.ed.project.linked(x))
        if mods & Qt.ControlModifier:
            self.ed.select(c.id, "toggle")
            return
        if mods & Qt.ShiftModifier:
            self.ed.select(c.id, "add")
        elif kind == "clip" and c.id in group_ids and len(sel_ids) > 1:
            pass                      # dragging one of several selected clips moves them all
        else:
            self.ed.select(c.id)
        sel_now = [x.id for x in self.ed.selected_clips()]
        self._press = {"kind": kind, "clip": c.id, "x": pos.x(), "y": pos.y(), "start": c.start,
                       "end": c.end, "fade_in": c.fade_in, "fade_out": c.fade_out, "moved": False,
                       "track": h[2].id, "group": sel_now if (kind == "clip" and len(sel_now) > 1) else None,
                       "lane_i": self._kind_index(h[2]), "plain": not (mods & Qt.ShiftModifier)}
        if kind in ("in", "out", "fadein", "fadeout"):
            self.ed.begin_drag()

    def mouseMoveEvent(self, ev):
        pos = ev.position()
        pr = self._press
        if pr is None:
            h = self.hit(pos)
            key = (h[0], getattr(h[1], "id", None) if len(h) > 1 else None)
            if key != getattr(self, "_hover_key", None):
                self._hover_key = key
                self._hover = h
                self.update()
            self._hover = h
            cur = {"in": Qt.SizeHorCursor, "out": Qt.SizeHorCursor, "fadein": Qt.SizeHorCursor,
                   "fadeout": Qt.SizeHorCursor, "clip": Qt.OpenHandCursor, "junction": Qt.PointingHandCursor,
                   "end_in": Qt.PointingHandCursor, "end_out": Qt.PointingHandCursor,
                   "ruler": Qt.PointingHandCursor}.get(h[0], Qt.ArrowCursor)
            self.setCursor(cur)
            self._tip(h, ev)
            return
        if pr["kind"] == "scrub":
            self.ed.seek(self.x_to_t(pos.x()))
            return
        if pr["kind"] == "marquee":
            if pr["rect"] is None and abs(pos.x() - pr["x"]) < 4 and abs(pos.y() - pr["y"]) < 4:
                return
            r = QRectF(QPointF(pr["x"], pr["y"]), pos).normalized()
            pr["rect"] = r
            ids = []
            for tr, lane in self.lanes():
                for cl in tr.clips:
                    if self.clip_rect(cl, lane).intersects(r):
                        ids.append(cl.id)
            self.ed.select_many(ids, add=pr["add"])
            self.v.autoscroll(pos.x())
            self.update()
            return
        c = self.ed.project.clip_by_id(pr["clip"])
        if c is None:
            return
        dt = (pos.x() - pr["x"]) / self.v.pps
        if pr["kind"] == "clip":
            if not pr["moved"] and abs(pos.x() - pr["x"]) < 4 and abs(pos.y() - pr["y"]) < 6:
                return
            if not pr["moved"]:
                pr["moved"] = True
                self.ed.begin_drag()
                self.setCursor(Qt.ClosedHandCursor)
            new_start = max(0.0, pr["start"] + dt)
            excl = {c.id} | {x.id for x in self.ed.project.linked(c)}
            if pr["group"]:
                for gid in pr["group"]:
                    g = self.ed.project.clip_by_id(gid)
                    if g is not None:
                        excl |= {g.id} | {x.id for x in self.ed.project.linked(g)}
            s1 = self._snap(new_start, excl)
            s2 = self._snap(new_start + (pr["end"] - pr["start"]), excl) - (pr["end"] - pr["start"])
            new_start = s1 if s1 != new_start else s2
            la = self.lane_at(pos.y())
            kind = "audio" if c.kind == "audio" else "video"
            target = la[1] if la and la[1].kind == kind else None
            if pr["group"]:
                shift = (self._kind_index(target) - pr["lane_i"]) if target is not None else 0
                self.ed.drag_move_group(pr["group"], new_start - pr["start"], shift, kind)
            else:
                self.ed.drag_move(c.id, new_start, target.id if target else pr["track"])
        elif pr["kind"] in ("in", "out"):
            edge = pr["start"] if pr["kind"] == "in" else pr["end"]
            t = self._snap(edge + dt, {c.id})
            self.ed.drag_trim(c.id, pr["kind"], t)
        elif pr["kind"] == "fadein":
            self.ed.drag_fade(c.id, "in", max(0.0, pr["fade_in"] + dt))
        elif pr["kind"] == "fadeout":
            self.ed.drag_fade(c.id, "out", max(0.0, pr["fade_out"] - dt))
        self.v.autoscroll(pos.x())

    def _tip(self, h, ev):
        tips = {
            "in": "Drag to trim the start of the clip. Cyan handles mean the clip has been sliced:\n"
                  "drag outwards to bring back footage that was cut away.",
            "out": "Drag to trim the end of the clip. Cyan handles mean the clip has been sliced:\n"
                   "drag outwards to bring back footage that was cut away.",
            "fadein": "Drag right to fade the clip in (video from transparent / black, sound from silence)",
            "fadeout": "Drag left to fade the clip out",
            "junction": "Click to add or change a transition between these two clips",
            "end_in": "Click to choose how this clip appears: it blends in over whatever is below it\n"
                      "(other tracks, or the background)",
            "end_out": "Click to choose how this clip disappears, revealing whatever is below it",
        }
        t = tips.get(h[0])
        if t:
            QToolTip.showText(ev.globalPosition().toPoint(), t, self)
        else:
            QToolTip.hideText()

    def mouseReleaseEvent(self, ev):
        pr = self._press
        self._press = None
        if pr is None:
            return
        if pr["kind"] == "scrub":
            self.ed.scrub_end()
        elif pr["kind"] == "marquee":
            if pr["rect"] is None:            # a plain click on empty track space
                if not pr["add"]:
                    self.ed.select(None)
                self.ed.seek(self.x_to_t(pr["x"]))
        elif pr["kind"] == "clip" and not pr["moved"]:
            if pr.get("group") and pr.get("plain"):
                self.ed.select(pr["clip"])    # click (no drag) on one of several selected: select just it
        else:
            self.ed.end_drag()
        self.setCursor(Qt.ArrowCursor)
        self.update()

    def _kind_index(self, tr):
        """Position of a track among the tracks of its kind (0 = top)."""
        if tr is None:
            return 0
        same = [t for t in self.ed.project.tracks if t.kind == tr.kind]
        return same.index(tr) if tr in same else 0

    def mouseDoubleClickEvent(self, ev):
        h = self.hit(ev.position())
        if h[0] == "clip":
            self.ed.seek(self.x_to_t(ev.position().x()))

    def wheelEvent(self, ev):
        d = ev.angleDelta().y() or ev.angleDelta().x()
        if ev.modifiers() & Qt.ControlModifier:
            self.v.zoom(1.25 if d > 0 else 0.8, ev.position().x())
        else:
            self.v.scroll_by(-d / 120 * 80 / self.v.pps)

    def leaveEvent(self, ev):
        self._hover = None
        self.update()

    # ------------------------------------------------------------ drops
    def _drop_target(self, pos):
        la = self.lane_at(pos.y())
        return (la[1] if la else None), self._snap(self.x_to_t(pos.x()), set())

    def dragEnterEvent(self, ev):
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()

    def dragMoveEvent(self, ev):
        tr, t = self._drop_target(ev.position())
        self._drop = (tr, t) if tr else None
        self.update()
        ev.acceptProposedAction()

    def dragLeaveEvent(self, ev):
        self._drop = None
        self.update()

    def dropEvent(self, ev):
        tr, t = self._drop_target(ev.position())
        self._drop = None
        paths = [u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.ed.add_files(paths, tr, t)
        ev.acceptProposedAction()
        self.update()


def _pairs(tr: Track):
    """Neighbouring clips on a track that touch (or overlap through a transition)."""
    cs = sorted(tr.clips, key=lambda c: c.start)
    for a, b in zip(cs, cs[1:]):
        if b.start <= a.end + 0.02:
            yield a, b


class TracksView(QWidget):
    def __init__(self, editor, parent=None):
        super().__init__(parent)
        self.editor = editor
        self.x0 = 0.0          # first visible second
        self.pps = 60.0        # pixels per second
        self.snapping = True
        self.area = TrackArea(self)
        self.hbar = QScrollBar(Qt.Horizontal)
        self.hbar.setToolTip("Scroll through the timeline (or use the mouse wheel over the tracks)")
        self.hbar.valueChanged.connect(self._bar)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.area, 1)
        lay.addWidget(self.hbar)
        self._follow = QTimer(self, interval=40)
        self.update_bar()

    def refresh(self):
        self.area.setMinimumHeight(self.area.content_height())
        self.update_bar()
        self.area.update()

    def visible_seconds(self):
        return max(1.0, (self.area.width() - HEADER_W) / self.pps)

    def update_bar(self):
        total = max(self.editor.project.duration() + 10, self.visible_seconds())
        self.hbar.blockSignals(True)
        self.hbar.setRange(0, int(max(0.0, total - self.visible_seconds()) * 100))
        self.hbar.setPageStep(int(self.visible_seconds() * 100))
        self.hbar.setValue(int(self.x0 * 100))
        self.hbar.blockSignals(False)

    def _bar(self, v):
        self.x0 = v / 100.0
        self.area.update()

    def scroll_by(self, dt):
        self.x0 = max(0.0, self.x0 + dt)
        self.update_bar()
        self.area.update()

    def zoom(self, f, anchor_x=None):
        if anchor_x is None:
            anchor_x = self.area.t_to_x(self.editor.engine.t)
        t = self.area.x_to_t(anchor_x)
        self.pps = max(4.0, min(600.0, self.pps * f))
        self.x0 = max(0.0, t - (anchor_x - HEADER_W) / self.pps)
        self.update_bar()
        self.area.update()

    def fit(self):
        d = self.editor.project.duration()
        if d > 0:
            self.pps = max(4.0, min(600.0, (self.area.width() - HEADER_W - 30) / d))
            self.x0 = 0.0
        self.update_bar()
        self.area.update()

    def autoscroll(self, x):
        if x > self.area.width() - 20:
            self.scroll_by(0.25 * 60 / self.pps * 3)
        elif x < HEADER_W + 10 and self.x0 > 0:
            self.scroll_by(-0.25 * 60 / self.pps * 3)

    def keep_visible(self, t):
        x = self.area.t_to_x(t)
        if x > self.area.width() - 30 or x < HEADER_W:
            self.x0 = max(0.0, t - self.visible_seconds() * 0.15)
            self.update_bar()
        self.area.update()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.update_bar()
