"""The project preview with an interactive transform box.

Mouse, on the selected clip:
  inside            move
  corner            resize (uniform, or free with "Stretch freely"; from the centre or the opposite corner)
  side middle       crop that side
  just outside a corner   rotate (Shift: steps of 45°)
Snapping (canvas edges / centre, other clips, guides) follows the Transform tab options; hold Alt
to move freely. The mouse wheel zooms the view, right-drag (or Space + drag / middle-drag) pans, Ctrl+0 fits.
With several clips selected the box goes around all of them and changes them together.
"""
from __future__ import annotations

import copy
import math

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QToolTip, QWidget

from . import compositor, icons, theme
from . import project as P

HANDLE = 6            # half size of the square handles, widget px
ROT_IN, ROT_OUT = 8, 30   # rotate zone: this far outside a corner
SNAP_PX = 8


EDITOR_DEFAULTS = {
    "snap_canvas": True, "snap_clips": True, "snap_guides": True,
    "nonuniform": False, "pivot_opposite": False,
    "grid": False, "grid_n": 3, "safe_areas": False, "phone_safe": False,
    "canvas_lock": False,
}


def opt(key):
    """Editor view options (kept between sessions, not in the project)."""
    from PySide6.QtCore import QSettings
    default = EDITOR_DEFAULTS[key]
    return QSettings().value(f"editor/{key}", default, type=type(default))


def set_opt(key, value):
    from PySide6.QtCore import QSettings
    QSettings().setValue(f"editor/{key}", value)


class PreviewCanvas(QWidget):
    zoomChanged = Signal(float)

    def __init__(self, editor):
        super().__init__()
        self.ed = editor
        self.img = None
        self.zoom = 1.0                 # 1 = the canvas fits the view
        self.pan = QPointF(0, 0)
        self._drag = None
        self._snap_lines = []           # [(orientation 'v'|'h', canvas coordinate)] while dragging
        self._hover = None
        self.setMinimumSize(320, 180)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setToolTip(
            "Preview. Click a picture to select it.\n"
            "Drag inside it to move it, drag a corner to resize it, drag the middle of a side to crop it,\n"
            "or drag just outside a corner to rotate it (hold Shift for 45° steps).\n"
            "Hold Alt while dragging to turn snapping off.\n"
            "Ctrl+click or Shift+click more pictures to change them together, as one.\n"
            "The mouse wheel zooms the view (Ctrl+= / Ctrl+- / Ctrl+0 to fit). Drag with the right mouse\n"
            "button (or hold Space and drag) to move the view around.")
        theme.changed.connect(self.update)

    def event(self, ev):
        # Show the (long) help tooltip in the bottom-left corner of the preview, not under the mouse,
        # so it doesn't cover what you're working on.
        if ev.type() == QEvent.ToolTip:
            text = self.toolTip()
            if text:
                fm = QFontMetrics(QToolTip.font())
                th = fm.boundingRect(QRect(0, 0, 4000, 4000), 0, text).height() + 12   # Qt adds ~16 px below pos
                QToolTip.showText(self.mapToGlobal(QPoint(6, max(0, self.height() - th - 24))), text, self,
                                  self.rect())
            return True
        return super().event(ev)

    # ------------------------------------------------------------ view geometry
    def set_image(self, img):
        self.img = img
        self.update()

    def fit_rect(self) -> QRectF:
        pr = self.ed.project
        m = 14
        k = min((self.width() - 2 * m) / pr.width, (self.height() - 2 * m) / pr.height)
        return QRectF((self.width() - pr.width * k) / 2, (self.height() - pr.height * k) / 2,
                      pr.width * k, pr.height * k)

    def canvas_rect(self) -> QRectF:
        f = self.fit_rect()
        w, h = f.width() * self.zoom, f.height() * self.zoom
        c = f.center() + self.pan
        return QRectF(c.x() - w / 2, c.y() - h / 2, w, h)

    def k(self) -> float:
        """Widget px per canvas px."""
        return self.canvas_rect().width() / self.ed.project.width

    def to_canvas(self, pt: QPointF) -> QPointF:
        r = self.canvas_rect()
        k = self.k()
        return QPointF((pt.x() - r.x()) / k, (pt.y() - r.y()) / k)

    def to_widget(self, x: float, y: float) -> QPointF:
        r = self.canvas_rect()
        k = self.k()
        return QPointF(r.x() + x * k, r.y() + y * k)

    def set_zoom(self, z: float, anchor: QPointF | None = None):
        z = max(0.1, min(8.0, z))
        if anchor is None:
            anchor = QPointF(self.width() / 2, self.height() / 2)
        before = self.to_canvas(anchor)
        self.zoom = z
        if abs(z - 1.0) < 1e-3:
            self.pan = QPointF(0, 0)
        else:
            after = self.to_widget(before.x(), before.y())
            self.pan += anchor - after
        self.zoomChanged.emit(self.zoom)
        self.update()

    def fit_view(self):
        self.pan = QPointF(0, 0)
        self.set_zoom(1.0)

    # ------------------------------------------------------------ clips
    def _selected_visual(self):
        c = self.ed.selected_clip()
        t = self.ed.engine.t
        if c is not None and c.is_visual and c.start - 1e-6 <= t < c.end:
            return c
        return None

    def _corners_w(self, c):
        pr = self.ed.project
        return [self.to_widget(x, y) for x, y in P.clip_corners(c, pr.width, pr.height)]

    def _targets(self):
        """Selected pictures showing now (unlocked ones can be changed)."""
        t = self.ed.engine.t
        return [c for c in self.ed.selected_clips()
                if c.is_visual and c.start - 1e-6 <= t < c.end and not c.locked]

    def _group(self):
        """When two or more selected pictures are showing: (members, box corners in canvas px)."""
        ts = self._targets()
        if len(ts) < 2:
            return None
        pr = self.ed.project
        xs, ys = [], []
        for c in ts:
            for x, y in P.clip_corners(c, pr.width, pr.height):
                xs.append(x); ys.append(y)
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        return ts, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]

    def _clip_at(self, pos):
        t = self.ed.engine.t
        for _tr, cur, _prev in reversed(compositor.active_visual(self.ed.project, t)):
            if cur is not None and QPolygonF(self._corners_w(cur)).containsPoint(pos, Qt.OddEvenFill):
                return cur
        return None

    def _hit(self, pos):
        """('corner', i) | ('side', i) | ('rotate', i) | ('move',) | None for the selected clip
        (or the box around several selected clips)."""
        g = self._group()
        if g is not None:
            pts = [self.to_widget(x, y) for x, y in g[1]]
        else:
            c = self._selected_visual()
            if c is None or c.locked:
                return None
            pts = self._corners_w(c)
        for i, pt in enumerate(pts):
            if abs(pt.x() - pos.x()) <= HANDLE + 2 and abs(pt.y() - pos.y()) <= HANDLE + 2:
                return ("corner", i)
        for i in range(4):
            a, b = pts[i], pts[(i + 1) % 4]
            mid = (a + b) / 2
            if abs(mid.x() - pos.x()) <= HANDLE + 2 and abs(mid.y() - pos.y()) <= HANDLE + 2:
                return ("side", i)
        inside = QPolygonF(pts).containsPoint(pos, Qt.OddEvenFill)
        if not inside:
            for i, pt in enumerate(pts):
                d = math.hypot(pt.x() - pos.x(), pt.y() - pos.y())
                if ROT_IN <= d <= ROT_OUT:
                    return ("rotate", i)
        if inside:
            return ("move",)
        return None

    # ------------------------------------------------------------ painting
    def paintEvent(self, ev):
        p = QPainter(self)
        p.fillRect(self.rect(), theme.qc("canvas"))
        r = self.canvas_rect()
        pr = self.ed.project
        c = self._selected_visual()
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        # the selected clip, faintly, where it reaches outside the canvas
        if c is not None and self.img is not None:
            src = compositor.clip_frame_image(c, self.ed.engine.t, self.ed.engine.frames(), 1280)
            if src is not None:
                p.save()
                p.translate(r.topLeft())
                p.scale(self.k(), self.k())
                compositor.draw_clip(p, c, src, pr.width, pr.height, 0.3)
                p.restore()
        if pr.background == "transparent":
            from .canvas import _checkerboard
            _checkerboard(p, r)
        else:
            p.fillRect(r, Qt.black)
        if self.img is not None:
            p.drawImage(r, self.img)
        self._paint_guides(p, r)
        p.setRenderHint(QPainter.Antialiasing)
        for kind, v in self._snap_lines:
            p.setPen(QPen(QColor(255, 64, 200), 1.2))
            if kind == "v":
                x = self.to_widget(v, 0).x()
                p.drawLine(QPointF(x, r.top() - 20), QPointF(x, r.bottom() + 20))
            else:
                y = self.to_widget(0, v).y()
                p.drawLine(QPointF(r.left() - 20, y), QPointF(r.right() + 20, y))
        g = self._group()
        if g is not None:
            p.setPen(QPen(QColor(255, 196, 0, 170), 1, Qt.DotLine)); p.setBrush(Qt.NoBrush)
            for m in g[0]:
                p.drawPolygon(QPolygonF(self._corners_w(m)))
            self._paint_handles(p, [self.to_widget(x, y) for x, y in g[1]], QColor(255, 196, 0))
        elif c is not None:
            self._paint_gizmo(p, c)
        if abs(self.zoom - 1.0) > 1e-3:
            p.setPen(theme.qc("dim"))
            p.drawText(QRectF(8, 6, 200, 18), Qt.AlignLeft, f"{self.zoom * 100:.0f}%  (Ctrl+0 to fit)")
        p.end()

    def _paint_guides(self, p, r):
        pr = self.ed.project
        p.save()
        p.setClipRect(r)
        if opt("grid"):
            n = max(2, opt("grid_n"))
            pen = QPen(QColor(255, 255, 255, 120), 1, Qt.DashLine)
            p.setPen(pen)
            for i in range(1, n):
                x = r.x() + r.width() * i / n
                y = r.y() + r.height() * i / n
                p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
                p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            p.setPen(QPen(QColor(0, 0, 0, 80), 1, Qt.DashLine))
        if opt("safe_areas"):
            for frac, label in ((0.93, "action safe"), (0.90, "title safe")):
                mx, my = r.width() * (1 - frac) / 2, r.height() * (1 - frac) / 2
                p.setPen(QPen(QColor(120, 220, 255, 150), 1, Qt.DotLine))
                p.drawRect(r.adjusted(mx, my, -mx, -my))
        if opt("phone_safe") and pr.height > pr.width:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 60, 60, 55))
            p.drawRect(QRectF(r.x(), r.y(), r.width(), r.height() * 0.12))
            p.drawRect(QRectF(r.x(), r.bottom() - r.height() * 0.22, r.width(), r.height() * 0.22))
            p.drawRect(QRectF(r.right() - r.width() * 0.14, r.y(), r.width() * 0.14, r.height()))
        p.restore()

    def _paint_gizmo(self, p, c):
        pts = self._corners_w(c)
        col = QColor(150, 150, 150) if c.locked else QColor(255, 196, 0)
        p.setPen(QPen(col, 1.5, Qt.DashLine))
        p.setBrush(Qt.NoBrush)
        p.drawPolygon(QPolygonF(pts))
        if c.locked:
            ctr = sum(pts, QPointF()) / 4
            p.drawPixmap(QRectF(ctr.x() - 12, ctr.y() - 12, 24, 24).toRect(), icons._render("lock", "#ffffff", 48))
            return
        self._paint_handles(p, pts, col)

    def _paint_handles(self, p, pts, col):
        p.setPen(QPen(col, 1.5, Qt.DashLine))
        p.setBrush(Qt.NoBrush)
        p.drawPolygon(QPolygonF(pts))
        p.setPen(QPen(QColor(0, 0, 0, 170), 1))
        hot = self._drag["hit"] if self._drag else self._hover
        for i, pt in enumerate(pts):
            on = hot is not None and hot[0] in ("corner", "rotate") and hot[1] == i
            p.setBrush(QColor(255, 235, 140) if on else col)
            p.drawRect(QRectF(pt.x() - HANDLE, pt.y() - HANDLE, HANDLE * 2, HANDLE * 2))
        for i in range(4):
            mid = (pts[i] + pts[(i + 1) % 4]) / 2
            on = hot is not None and hot[0] == "side" and hot[1] == i
            p.setBrush(QColor(140, 230, 255) if on else QColor(0, 200, 235))
            p.drawRect(QRectF(mid.x() - HANDLE + 1, mid.y() - HANDLE + 1, HANDLE * 2 - 2, HANDLE * 2 - 2))

    # ------------------------------------------------------------ snapping
    def _snap_targets(self, exclude_id):
        """Vertical and horizontal lines (canvas px) that edges snap to. exclude_id: a clip id or a set of ids."""
        excl = exclude_id if isinstance(exclude_id, set) else {exclude_id}
        pr = self.ed.project
        xs, ys = [], []
        if opt("snap_canvas"):
            xs += [0.0, pr.width / 2, float(pr.width)]
            ys += [0.0, pr.height / 2, float(pr.height)]
        if opt("snap_clips"):
            for _tr, cur, _prev in compositor.active_visual(pr, self.ed.engine.t):
                if cur is not None and cur.id not in excl:
                    pts = P.clip_corners(cur, pr.width, pr.height)
                    bx = [q[0] for q in pts]; by = [q[1] for q in pts]
                    xs += [min(bx), (min(bx) + max(bx)) / 2, max(bx)]
                    ys += [min(by), (min(by) + max(by)) / 2, max(by)]
        if opt("snap_guides"):
            if opt("grid"):
                n = max(2, opt("grid_n"))
                xs += [pr.width * i / n for i in range(1, n)]
                ys += [pr.height * i / n for i in range(1, n)]
            if opt("safe_areas"):
                for frac in (0.93, 0.90):
                    xs += [pr.width * (1 - frac) / 2, pr.width * (1 + frac) / 2]
                    ys += [pr.height * (1 - frac) / 2, pr.height * (1 + frac) / 2]
        return xs, ys

    def _snap_delta(self, values, targets, axis):
        """Smallest shift (within the snap distance) that puts one of `values` on a target."""
        lim = SNAP_PX / max(1e-6, self.k())
        best = None
        for v in values:
            for t in targets:
                d = t - v
                if abs(d) <= lim and (best is None or abs(d) < abs(best[0])):
                    best = (d, t)
        if best is None:
            return 0.0
        self._snap_lines.append((axis, best[1]))
        return best[0]

    # ------------------------------------------------------------ mouse
    def mousePressEvent(self, ev):
        pos = ev.position()
        if ev.button() in (Qt.RightButton, Qt.MiddleButton) or (ev.button() == Qt.LeftButton and self.ed.space_held()):
            self._drag = {"kind": "pan", "pos": pos, "pan": QPointF(self.pan), "hit": None}
            self.ed.space_used()
            self.setCursor(Qt.ClosedHandCursor)
            return
        if ev.button() != Qt.LeftButton:
            return
        mods = ev.modifiers()
        if mods & (Qt.ControlModifier | Qt.ShiftModifier):
            under = self._clip_at(pos)              # Ctrl / Shift + click: add or remove a picture
            if under is not None:
                self.ed.select(under.id, "toggle" if mods & Qt.ControlModifier else "add")
            return
        hit = self._hit(pos)
        g = self._group()
        if g is not None and hit is not None:
            under = self._clip_at(pos)
            members = {m.id for m in g[0]}
            if hit == ("move",) and under is not None and under.id not in members:
                self.ed.select(under.id)            # a different picture: select just that one
                return
            pr = self.ed.project
            self._drag = {"kind": hit[0], "hit": hit, "group": True, "pos": pos, "p0": self.to_canvas(pos),
                          "members": [copy.deepcopy(m) for m in g[0]], "box": g[1],
                          "vcs": {m.id: P.visible_centre(m, pr.width, pr.height) for m in g[0]}}
            self.ed.begin_drag()
            return
        c = self._selected_visual()
        if hit is None or hit == ("move",):
            under = self._clip_at(pos)
            if under is None:
                self.ed.select(None)
                return
            if c is None or (under.id != c.id and hit is None):
                self.ed.select(under.id)
                c = under
                hit = ("move",) if not c.locked else None
        if c is None or c.locked or hit is None:
            return
        pr = self.ed.project
        self._drag = {"kind": hit[0], "hit": hit, "id": c.id, "pos": pos, "start": copy.deepcopy(c),
                      "p0": self.to_canvas(pos), "vc": P.visible_centre(c, pr.width, pr.height),
                      "corners": P.clip_corners(c, pr.width, pr.height)}
        self.ed.begin_drag()

    def mouseMoveEvent(self, ev):
        pos = ev.position()
        d = self._drag
        if d is None and self.ed.space_held():
            self.setCursor(Qt.OpenHandCursor)
            return
        if d is None:
            h = self._hit(pos)
            if h != self._hover:
                self._hover = h
                self.update()
            if h is None:
                self.setCursor(Qt.PointingHandCursor if self._clip_at(pos) else Qt.ArrowCursor)
            elif h[0] == "move":
                self.setCursor(Qt.SizeAllCursor)
            elif h[0] == "rotate":
                self.setCursor(icons.cursor("rotate"))
            elif h[0] == "side":
                self.setCursor(icons.cursor("crop"))
            else:
                self.setCursor(Qt.SizeFDiagCursor if h[1] in (0, 2) else Qt.SizeBDiagCursor)
            return
        if d["kind"] == "pan":
            self.pan = d["pan"] + (pos - d["pos"])
            self.update()
            return
        self._snap_lines = []
        snap = not (ev.modifiers() & Qt.AltModifier)
        m = self.to_canvas(pos)
        if d.get("group"):
            self.ed.drag_transform_many(self._group_move(d, m, snap, ev.modifiers()))
            return
        c0 = d["start"]
        pr = self.ed.project
        W, H = pr.width, pr.height
        fields = {}
        if d["kind"] == "move":
            dx, dy = m.x() - d["p0"].x(), m.y() - d["p0"].y()
            if snap:
                xs, ys = self._snap_targets(c0.id)
                bx = [q[0] + dx for q in d["corners"]]; by = [q[1] + dy for q in d["corners"]]
                dx += self._snap_delta([min(bx), (min(bx) + max(bx)) / 2, max(bx)], xs, "v")
                dy += self._snap_delta([min(by), (min(by) + max(by)) / 2, max(by)], ys, "h")
            fields = {"x": c0.x + dx / W, "y": c0.y + dy / H}
        elif d["kind"] == "rotate":
            cx, cy = d["vc"]
            a0 = math.degrees(math.atan2(d["p0"].y() - cy, d["p0"].x() - cx))
            a1 = math.degrees(math.atan2(m.y() - cy, m.x() - cx))
            ang = c0.rotation + (a1 - a0)
            ang = ((ang + 180) % 360) - 180
            if ev.modifiers() & Qt.ShiftModifier:
                ang = round(ang / 45) * 45
                ang = ((ang + 180) % 360) - 180
            tmp = copy.deepcopy(c0)
            tmp.rotation = ang
            P.set_visible_centre(tmp, W, H, cx, cy)       # turn around the middle of what you see
            fields = {"rotation": ang, "x": tmp.x, "y": tmp.y}
        elif d["kind"] == "corner":
            fields = self._scale(d, m, snap)
        elif d["kind"] == "side":
            fields = self._crop(d, m, snap)
        self.ed.drag_transform(d["id"], **fields)

    # ------------------------------------------------------------ several clips as one
    def _group_move(self, d, m, snap, mods) -> dict:
        pr = self.ed.project
        W, H = pr.width, pr.height
        box = d["box"]
        x0, y0 = box[0]
        x1, y1 = box[2]
        ids = {c.id for c in d["members"]}
        out = {}
        kind = d["kind"]
        if kind == "move":
            dx, dy = m.x() - d["p0"].x(), m.y() - d["p0"].y()
            if snap:
                xs, ys = self._snap_targets(ids)
                dx += self._snap_delta([x0 + dx, (x0 + x1) / 2 + dx, x1 + dx], xs, "v")
                dy += self._snap_delta([y0 + dy, (y0 + y1) / 2 + dy, y1 + dy], ys, "h")
            for c in d["members"]:
                out[c.id] = {"x": c.x + dx / W, "y": c.y + dy / H}
        elif kind == "rotate":
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            a0 = math.degrees(math.atan2(d["p0"].y() - cy, d["p0"].x() - cx))
            da = math.degrees(math.atan2(m.y() - cy, m.x() - cx)) - a0
            if mods & Qt.ShiftModifier:
                da = round(da / 45) * 45
            for c in d["members"]:
                vx, vy = d["vcs"][c.id]
                rx, ry = P.rotate_pt(vx - cx, vy - cy, da)
                tmp = copy.deepcopy(c)
                tmp.rotation = ((c.rotation + da + 180) % 360) - 180
                P.set_visible_centre(tmp, W, H, cx + rx, cy + ry)
                out[c.id] = {"rotation": tmp.rotation, "x": tmp.x, "y": tmp.y}
        elif kind == "corner":
            if snap:
                xs, ys = self._snap_targets(ids)
                m = QPointF(m.x() + self._snap_delta([m.x()], xs, "v"), m.y() + self._snap_delta([m.y()], ys, "h"))
            i = d["hit"][1]
            ax, ay = box[(i + 2) % 4] if opt("pivot_opposite") else ((x0 + x1) / 2, (y0 + y1) / 2)
            cx, cy = box[i]
            d0x, d0y = cx - ax, cy - ay
            mx, my = m.x() - ax, m.y() - ay
            if opt("nonuniform"):
                fx = max(0.02, mx / d0x) if abs(d0x) > 1e-6 else 1.0
                fy = max(0.02, my / d0y) if abs(d0y) > 1e-6 else 1.0
            else:
                fx = fy = max(0.02, (mx * d0x + my * d0y) / max(1e-6, d0x ** 2 + d0y ** 2))
            for c in d["members"]:
                vx, vy = d["vcs"][c.id]
                tmp = copy.deepcopy(c)
                if abs(fx - fy) < 1e-9:
                    tmp.scale = c.scale * fx
                else:
                    sideways = abs(((c.rotation % 180) + 180) % 180 - 90) < 45   # turned on its side
                    tmp.stretch_x = c.stretch_x * (fy if sideways else fx)
                    tmp.stretch_y = c.stretch_y * (fx if sideways else fy)
                P.set_visible_centre(tmp, W, H, ax + (vx - ax) * fx, ay + (vy - ay) * fy)
                out[c.id] = {"scale": tmp.scale, "stretch_x": tmp.stretch_x, "stretch_y": tmp.stretch_y,
                             "x": tmp.x, "y": tmp.y}
        elif kind == "side":
            if snap:
                xs, ys = self._snap_targets(ids)
                m = QPointF(m.x() + self._snap_delta([m.x()], xs, "v"), m.y() + self._snap_delta([m.y()], ys, "h"))
            side = d["hit"][1]                    # 0 top, 1 right, 2 bottom, 3 left
            edge0 = {0: y0, 1: x1, 2: y1, 3: x0}[side]
            line = m.y() if side in (0, 2) else m.x()
            for c in d["members"]:
                if abs(((c.rotation + 180) % 360) - 180) > 0.5:
                    continue                      # only unrotated pictures can be cropped by a straight line
                fw, fh, vw, vh, ox, oy, px, py = P.clip_layout(c, W, H)
                l, t, r, b = c.crop
                vis = {0: py + oy - vh / 2, 1: px + ox + vw / 2, 2: py + oy + vh / 2, 3: px + ox - vw / 2}[side]
                on_edge = abs(vis - edge0) < 1.0  # this picture forms that side of the box
                inward = (line > edge0) if side in (0, 3) else (line < edge0)
                if not inward and not on_edge:
                    continue
                if side == 1:
                    v = (px + fw / 2 - line) / fw
                    r = max(0.0, min(0.98 - l, max(r, v) if inward else v))
                elif side == 3:
                    v = (line - (px - fw / 2)) / fw
                    l = max(0.0, min(0.98 - r, max(l, v) if inward else v))
                elif side == 0:
                    v = (line - (py - fh / 2)) / fh
                    t = max(0.0, min(0.98 - b, max(t, v) if inward else v))
                else:
                    v = (py + fh / 2 - line) / fh
                    b = max(0.0, min(0.98 - t, max(b, v) if inward else v))
                out[c.id] = {"crop": (l, t, r, b)}
        return out

    def _axis_aligned(self, c) -> bool:
        return abs(((c.rotation + 360) % 90)) < 0.5 or abs(((c.rotation + 360) % 90) - 90) < 0.5

    def _snap_point(self, m: QPointF, c0) -> QPointF:
        if not self._axis_aligned(c0):
            return m
        xs, ys = self._snap_targets(c0.id)
        return QPointF(m.x() + self._snap_delta([m.x()], xs, "v"), m.y() + self._snap_delta([m.y()], ys, "h"))

    def _scale(self, d, m, snap):
        c0 = d["start"]
        pr = self.ed.project
        W, H = pr.width, pr.height
        if snap:
            m = self._snap_point(m, c0)
        i = d["hit"][1]
        corners = d["corners"]
        free = opt("nonuniform")
        opposite = opt("pivot_opposite")
        anchor = corners[(i + 2) % 4] if opposite else d["vc"]
        ax, ay = anchor
        # the dragged corner relative to the anchor, in the clip's own (unrotated) directions
        cx, cy = corners[i]
        d0 = P.rotate_pt(cx - ax, cy - ay, -c0.rotation)
        mm = P.rotate_pt(m.x() - ax, m.y() - ay, -c0.rotation)
        tmp = copy.deepcopy(c0)
        if free:
            fx = mm[0] / d0[0] if abs(d0[0]) > 1e-6 else 1.0
            fy = mm[1] / d0[1] if abs(d0[1]) > 1e-6 else 1.0
            fx, fy = max(0.02, fx), max(0.02, fy)
            tmp.stretch_x, tmp.stretch_y = c0.stretch_x * fx, c0.stretch_y * fy
            half = (d0[0] * fx / 2, d0[1] * fy / 2) if opposite else (0.0, 0.0)
        else:
            f = (mm[0] * d0[0] + mm[1] * d0[1]) / max(1e-6, d0[0] ** 2 + d0[1] ** 2)
            f = max(0.02, f)
            tmp.scale = c0.scale * f
            half = (d0[0] * f / 2, d0[1] * f / 2) if opposite else (0.0, 0.0)
        hx, hy = P.rotate_pt(half[0], half[1], c0.rotation)
        P.set_visible_centre(tmp, W, H, ax + hx, ay + hy)
        return {"scale": tmp.scale, "stretch_x": tmp.stretch_x, "stretch_y": tmp.stretch_y, "x": tmp.x, "y": tmp.y}

    def _crop(self, d, m, snap):
        """Drag the middle of a side: crop that side. The picture itself doesn't move."""
        c0 = d["start"]
        pr = self.ed.project
        W, H = pr.width, pr.height
        if snap:
            m = self._snap_point(m, c0)
        fw, fh, vw, vh, ox, oy, px, py = P.clip_layout(c0, W, H)
        # mouse in the picture's own frame, relative to the whole picture's centre
        lx, ly = P.rotate_pt(m.x() - px, m.y() - py, -c0.rotation)
        l, t, r, b = c0.crop
        side = d["hit"][1]            # 0 top, 1 right, 2 bottom, 3 left
        if side == 0:
            t = (ly + fh / 2) / fh
            t = max(0.0, min(t, 0.98 - b))
        elif side == 2:
            b = (fh / 2 - ly) / fh
            b = max(0.0, min(b, 0.98 - t))
        elif side == 3:
            l = (lx + fw / 2) / fw
            l = max(0.0, min(l, 0.98 - r))
        else:
            r = (fw / 2 - lx) / fw
            r = max(0.0, min(r, 0.98 - l))
        return {"crop": (l, t, r, b)}

    def mouseReleaseEvent(self, ev):
        d = self._drag
        self._drag = None
        self._snap_lines = []
        if d is not None and d["kind"] != "pan":
            self.ed.end_drag()
        self.setCursor(Qt.ArrowCursor)
        self.update()

    def wheelEvent(self, ev):
        """The mouse wheel zooms the view in and out around the mouse pointer."""
        dy = ev.angleDelta().y() or ev.angleDelta().x()
        if dy:
            self.set_zoom(self.zoom * (1.15 if dy > 0 else 1 / 1.15), ev.position())
