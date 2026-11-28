"""Thumbnail grid grouped by date (headers span the full row)."""
from __future__ import annotations

from collections import OrderedDict

from PySide6.QtCore import QAbstractListModel, QMimeData, QModelIndex, QRect, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPixmap, QPolygon
from PySide6.QtWidgets import QAbstractItemView, QListView, QStyle, QStyledItemDelegate

from . import theme
from . import favourites
from .library import MediaItem
from .thumbs import ThumbnailLoader
from .utils import fmt_time, has_backup

HEADER_ROLE = Qt.UserRole + 1
ITEM_ROLE = Qt.UserRole + 2


class GalleryModel(QAbstractListModel):
    def __init__(self, loader: ThumbnailLoader, parent=None):
        super().__init__(parent)
        self.loader = loader
        self.loader.thumbnailReady.connect(self._on_thumb)
        self.rows: list[tuple] = []      # ("h", label, count) | ("i", MediaItem)
        self.items: list[MediaItem] = []  # flat list of visible media in display order
        self._row_of: dict[str, int] = {}
        self.pixmaps: OrderedDict[str, QPixmap] = OrderedDict()
        self.durations: dict[str, float] = {}
        self.failed: set[str] = set()
        self.tip_extra = ""
        self.draggable = False

    def set_items(self, items: list[MediaItem], group: str = "day"):
        self.beginResetModel()
        self.rows, self.items, self._row_of = [], [], {}
        last = None
        header_idx = None
        count = 0
        for it in items:
            if group == "month":
                key = (it.date.year, it.date.month)
                label = it.date.strftime("%B %Y")
            elif group == "year":
                key = (it.date.year,)
                label = str(it.date.year)
            else:
                key = (it.date.year, it.date.month, it.date.day)
                label = it.date.strftime("%a, %d %B %Y")
            if key != last:
                if header_idx is not None:
                    self.rows[header_idx] = ("h", self.rows[header_idx][1], count)
                self.rows.append(("h", label, 0))
                header_idx = len(self.rows) - 1
                count = 0
                last = key
            self._row_of[it.path] = len(self.rows)
            self.rows.append(("i", it))
            self.items.append(it)
            count += 1
        if header_idx is not None:
            self.rows[header_idx] = ("h", self.rows[header_idx][1], count)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        if role == HEADER_ROLE:
            return row[0] == "h"
        if role == ITEM_ROLE:
            return row[1] if row[0] == "i" else None
        if role == Qt.DisplayRole:
            return row[1] if row[0] == "h" else row[1].name
        if role == Qt.ToolTipRole and row[0] == "i":
            it = row[1]
            kind = {"video": "Video", "audio": "Audio"}.get(it.kind, "Photo")
            fav = "  ★ favourite" if favourites.is_favourite(it.path) else ""
            return (f"{it.name}{fav}\n{kind} · {it.date:%Y-%m-%d %H:%M} · {it.size / 1e6:.1f} MB\n"
                    + (self.tip_extra or "Click to open · click the star to add it to Favourites · "
                       "right-click for more options"))
        return None

    def flags(self, index):
        if index.isValid() and self.rows[index.row()][0] == "h":
            return Qt.ItemIsEnabled
        f = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        return f | Qt.ItemIsDragEnabled if self.draggable else f

    def mimeTypes(self):
        return ["text/uri-list"]

    def mimeData(self, indexes):
        md = QMimeData()
        urls = []
        for ix in indexes:
            it = ix.data(ITEM_ROLE)
            if it is not None:
                urls.append(QUrl.fromLocalFile(it.path))
        md.setUrls(urls)
        return md

    def supportedDragActions(self):
        return Qt.CopyAction

    def pixmap_for(self, it: MediaItem):
        pm = self.pixmaps.get(it.path)
        if pm is not None:
            self.pixmaps.move_to_end(it.path)
            return pm
        if it.path not in self.failed:
            self.loader.request(it.path, it.kind, it.mtime)
        return None

    def _on_thumb(self, path: str, img: QImage, meta: dict):
        if img.isNull():
            self.failed.add(path)
        else:
            self.pixmaps[path] = QPixmap.fromImage(img)
            while len(self.pixmaps) > 3000:
                self.pixmaps.popitem(last=False)
        if meta.get("duration"):
            self.durations[path] = meta["duration"]
        r = self._row_of.get(path)
        if r is not None:
            idx = self.index(r)
            self.dataChanged.emit(idx, idx)

    def refresh_path(self, path: str):
        self.pixmaps.pop(path, None)
        self.failed.discard(path)
        self.loader.invalidate(path)
        r = self._row_of.get(path)
        if r is not None:
            it = self.rows[r][1]
            import os
            try:
                it.mtime = os.stat(path).st_mtime
            except OSError:
                pass
            idx = self.index(r)
            self.dataChanged.emit(idx, idx)


class GalleryDelegate(QStyledItemDelegate):
    def __init__(self, view: "GalleryView"):
        super().__init__(view)
        self.view = view
        self.header_font = QFont(); self.header_font.setPointSize(11); self.header_font.setBold(True)
        self.badge_font = QFont(); self.badge_font.setPointSize(8); self.badge_font.setBold(True)

    def sizeHint(self, option, index):
        if index.data(HEADER_ROLE):
            w = self.view.viewport().width() - 2 * self.view.spacing() - 2
            return QSize(max(50, w), 44)
        s = self.view.cell
        return QSize(s, s)

    def paint(self, p: QPainter, option, index):
        r = option.rect
        p.save()
        if index.data(HEADER_ROLE):
            row = index.model().rows[index.row()]
            p.setFont(self.header_font)
            p.setPen(theme.qc("text"))
            p.drawText(r.adjusted(6, 14, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, row[1])
            p.setPen(theme.qc("dim"))
            f = QFont(self.header_font); f.setBold(False); f.setPointSize(9); p.setFont(f)
            p.drawText(r.adjusted(0, 14, -8, 0), Qt.AlignRight | Qt.AlignVCenter, f"{row[2]} items")
            p.restore()
            return
        it: MediaItem = index.data(ITEM_ROLE)
        model: GalleryModel = index.model()
        pm = model.pixmap_for(it)
        p.fillRect(r, theme.qc("tile"))
        if pm is not None:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawPixmap(r, pm)
        elif it.path in model.failed:
            p.setPen(theme.qc("dim"))
            p.drawText(r, Qt.AlignCenter | Qt.TextWordWrap, "Can't\nread")
        if it.kind in ("video", "audio"):
            dur = model.durations.get(it.path)
            txt = fmt_time(dur) if dur else ""
            p.setFont(self.badge_font)
            fm = p.fontMetrics()
            bw = fm.horizontalAdvance(txt) + 22
            badge = QRect(r.right() - bw - 4, r.bottom() - 20, bw, 16)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 150))
            p.drawRoundedRect(badge, 4, 4)
            if it.kind == "video":
                p.setBrush(QColor(255, 255, 255))
                tri = QPolygon([_pt(badge.left() + 6, badge.top() + 4), _pt(badge.left() + 13, badge.top() + 8),
                                _pt(badge.left() + 6, badge.top() + 12)])
                p.drawPolygon(tri)
            else:
                from . import icons
                p.drawPixmap(QRect(badge.left() + 3, badge.top() + 2, 12, 12), icons._render("music", "#ffffff", 24))
            p.setPen(QColor(255, 255, 255))
            p.drawText(badge.adjusted(16, 0, -3, 0), Qt.AlignVCenter | Qt.AlignLeft, txt)
            if it.kind == "audio":
                p.setPen(QColor(235, 235, 235))
                f = QFont(self.badge_font); f.setBold(False); p.setFont(f)
                p.drawText(r.adjusted(6, 0, -6, -24), Qt.AlignBottom | Qt.AlignLeft | Qt.TextWordWrap,
                           p.fontMetrics().elidedText(it.name, Qt.ElideMiddle, r.width() - 12))
        fav = favourites.is_favourite(it.path)
        hover = bool(option.state & QStyle.State_MouseOver)
        if fav or (hover and self.view.stars):
            from . import icons
            sr = star_rect(r)
            p.setPen(Qt.NoPen); p.setBrush(QColor(0, 0, 0, 110))
            p.drawEllipse(sr.adjusted(-3, -3, 3, 3))
            p.drawPixmap(sr, icons._render("star_on" if fav else "star", "#ffc400" if fav else "#ffffff", 40))
        if has_backup_cached(it.path):
            p.setPen(Qt.NoPen); p.setBrush(QColor(255, 196, 0))
            p.drawEllipse(r.right() - 12, r.top() + 5, 7, 7)
        if option.state & QStyle.State_Selected:
            p.setPen(QColor(80, 160, 255)); p.setBrush(Qt.NoBrush)
            p.drawRect(r.adjusted(1, 1, -2, -2))
        elif option.state & QStyle.State_MouseOver:
            p.fillRect(r, QColor(255, 255, 255, 25))
        p.restore()


def star_rect(r: QRect) -> QRect:
    return QRect(r.left() + 7, r.top() + 7, 20, 20)


def _pt(x, y):
    from PySide6.QtCore import QPoint
    return QPoint(int(x), int(y))


_backup_cache: dict[str, bool] = {}


def has_backup_cached(path: str) -> bool:
    v = _backup_cache.get(path)
    if v is None:
        from pathlib import Path
        v = _backup_cache[path] = has_backup(Path(path))
    return v


def forget_backup_cache(path: str | None = None):
    if path is None:
        _backup_cache.clear()
    else:
        _backup_cache.pop(path, None)


class GalleryView(QListView):
    openItem = Signal(object)     # MediaItem
    favouriteToggled = Signal(object)   # MediaItem

    def __init__(self, model: GalleryModel, parent=None):
        super().__init__(parent)
        self.cell = 170
        self.stars = True             # show the favourite star when hovering a thumbnail
        self.setModel(model)
        self.setViewMode(QListView.ListMode)
        self.setFlow(QListView.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(QListView.Adjust)
        self.setUniformItemSizes(False)
        self.setSpacing(2)
        self.setMouseTracking(True)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(40)
        self.setItemDelegate(GalleryDelegate(self))
        self.setToolTip("Click a thumbnail to open it. Ctrl + mouse wheel changes the thumbnail size.")
        theme.style(self, "QListView { background: @base; border: none; }")
        self.activated.connect(self._open)
        self.clicked.connect(self._open)
        self._relayout = QTimer(self, singleShot=True, interval=30)
        self._relayout.timeout.connect(self.doItemsLayout)

    def _open(self, index):
        it = index.data(ITEM_ROLE)
        if it is not None and not getattr(self, "_star_click", False):
            self.openItem.emit(it)
        self._star_click = False

    def mousePressEvent(self, ev):
        idx = self.indexAt(ev.position().toPoint())
        it = idx.data(ITEM_ROLE) if idx.isValid() else None
        if it is not None and self.stars and ev.button() == Qt.LeftButton \
                and star_rect(self.visualRect(idx)).adjusted(-4, -4, 4, 4).contains(ev.position().toPoint()):
            favourites.toggle(it.path)
            self._star_click = True
            self.favouriteToggled.emit(it)
            self.viewport().update()
            return
        self._star_click = False
        super().mousePressEvent(ev)

    def set_cell_size(self, s: int):
        self.cell = max(80, min(400, s))
        self.doItemsLayout()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._relayout.start()

    def wheelEvent(self, ev):
        if ev.modifiers() & Qt.ControlModifier:
            self.set_cell_size(self.cell + (20 if ev.angleDelta().y() > 0 else -20))
            return
        super().wheelEvent(ev)

    def scroll_to_item(self, it: MediaItem):
        r = self.model()._row_of.get(it.path)
        if r is not None:
            idx = self.model().index(r)
            self.setCurrentIndex(idx)
            self.scrollTo(idx, QAbstractItemView.PositionAtCenter)
