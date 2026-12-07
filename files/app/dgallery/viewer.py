"""Full-size viewer for photos and videos with prev/next navigation."""
from __future__ import annotations

import os
from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSizePolicy,
                               QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from . import icons, theme
from .settings import settings
from .canvas import ImageCanvas
from .library import MediaItem
from .thumbs import load_image, pil_to_qimage
from .utils import fmt_time, has_backup, safe_unique_path
from .video_player import VideoView


class _PhotoEmitter(QObject):
    done = Signal(str, QImage, dict)


class _PhotoTask(QRunnable):
    def __init__(self, path, emitter):
        super().__init__()
        self.path, self.emitter = path, emitter

    def run(self):
        meta = {}
        try:
            from PIL import Image
            with Image.open(self.path) as raw:
                meta["format"] = raw.format
                meta["orig_size"] = raw.size
                try:
                    ex = raw.getexif()
                    meta["camera"] = " ".join(str(ex.get(t, "")).strip() for t in (0x010F, 0x0110)).strip()
                except Exception:
                    pass
            im = load_image(self.path)
            meta["size"] = im.size
            img = pil_to_qimage(im)
        except Exception as e:
            meta["error"] = str(e)
            img = QImage()
        self.emitter.done.emit(self.path, img, meta)


class PhotoCache(QObject):
    """Decodes full-size photos off the GUI thread and keeps a few around for instant flipping."""
    ready = Signal(str, QImage, dict)

    def __init__(self, parent=None, size=6):
        super().__init__(parent)
        self.pool = QThreadPool()
        self.pool.setMaxThreadCount(2)
        self.cache: OrderedDict[str, tuple[QImage, dict]] = OrderedDict()
        self.size = size
        self.pending: set[str] = set()
        self.em = _PhotoEmitter()
        self.em.done.connect(self._done)

    def get(self, path):
        v = self.cache.get(path)
        if v:
            self.cache.move_to_end(path)
        return v

    def request(self, path):
        if path in self.cache or path in self.pending:
            return
        self.pending.add(path)
        self.pool.start(_PhotoTask(path, self.em))

    def invalidate(self, path):
        self.cache.pop(path, None)

    def _done(self, path, img, meta):
        self.pending.discard(path)
        self.cache[path] = (img, meta)
        while len(self.cache) > self.size:
            self.cache.popitem(last=False)
        self.ready.emit(path, img, meta)


BAR_CSS = ("QFrame{background:@panel;} QToolButton{color:@text;padding:4px 10px;font-size:13px;border-radius:5px;}"
           "QToolButton:hover{background:@surface_hover;} QToolButton:checked{background:@accent;color:white;}")


def _btn(text, tip="", icon=None):
    b = QToolButton()
    b.setText(text)
    b.setToolTip(tip)
    b.setAutoRaise(True)
    b.setMinimumHeight(34)
    if icon:
        icons.set_icon(b, icon, 22)
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon if text else Qt.ToolButtonIconOnly)
    return b


class MediaViewer(QWidget):
    backRequested = Signal()
    editRequested = Signal(object)
    fullscreenToggled = Signal()
    fileCreated = Signal(str)
    reverted = Signal(str)
    currentChanged = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self.items: list[MediaItem] = []
        self.index = -1
        self.thumb_lookup = None  # callable(path)->QPixmap|None for instant previews
        self.photos = PhotoCache(self)
        self.photos.ready.connect(self._photo_ready)

        # top bar
        self.top = QFrame()
        theme.style(self.top, BAR_CSS)
        tl = QHBoxLayout(self.top)
        tl.setContentsMargins(6, 4, 6, 4)
        self.btn_back = _btn("Gallery", "Back to the gallery (Esc)", "arrow_left")
        self.btn_back.clicked.connect(self.backRequested)
        self.lbl_title = QLabel()
        theme.style(self.lbl_title, "color:@text;font-size:13px;")
        self.lbl_sub = QLabel()
        theme.style(self.lbl_sub, "color:@dim;font-size:11px;")
        tbox = QVBoxLayout(); tbox.setSpacing(0)
        tbox.addWidget(self.lbl_title); tbox.addWidget(self.lbl_sub)
        self.btn_edit = _btn("Edit", "Edit this item in the Edit tab (E)", "edit")
        self.btn_edit.clicked.connect(lambda: self.current() and self.editRequested.emit(self.current()))
        self.btn_revert = _btn("Revert to original", "Throw away your saved edits and restore the original file", "revert")
        self.btn_revert.clicked.connect(self._revert)
        self.btn_info = _btn("Details", "Show or hide file details: date, size, resolution, camera (I)", "info")
        self.btn_info.setCheckable(True)
        self.btn_info.toggled.connect(lambda on: self.info_panel.setVisible(on))
        self.btn_fav = _btn("", "Add to / remove from Favourites (Ctrl+D)", "star")
        self.btn_fav.clicked.connect(self.toggle_favourite)
        self.btn_folder = _btn("", "Show this file in File Explorer", "folder_open")
        self.btn_folder.clicked.connect(self._show_in_folder)
        self.btn_full = _btn("", "Full screen (F)", "fullscreen")
        self.btn_full.clicked.connect(self.fullscreenToggled)
        tl.addWidget(self.btn_back)
        tl.addSpacing(10)
        tl.addLayout(tbox, 1)
        for b in (self.btn_revert, self.btn_fav, self.btn_edit, self.btn_info, self.btn_folder, self.btn_full):
            tl.addWidget(b)

        # centre
        self.photo_canvas = ImageCanvas()
        self.photo_canvas.setToolTip("Scroll to zoom, drag to move around, double-click to zoom in or out.\n← / → for previous / next.")
        self.photo_canvas.zoomChanged.connect(self._zoom_label)
        self.video = VideoView()
        self.video.captureRequested.connect(self._capture)
        self.video.fullscreenRequested.connect(self.fullscreenToggled)
        from .audio_view import AudioView
        self.audio = AudioView()
        self.stack = QStackedWidget()
        self.stack.addWidget(self.photo_canvas)
        self.stack.addWidget(self.video)
        self.stack.addWidget(self.audio)

        nav_css = ("QPushButton{background:transparent;border:none;}"
                   "QPushButton:hover{background:@hover;}")
        self.btn_prev = QPushButton(); self.btn_prev.setFixedWidth(48); theme.style(self.btn_prev, nav_css)
        self.btn_next = QPushButton(); self.btn_next.setFixedWidth(48); theme.style(self.btn_next, nav_css)
        icons.set_icon(self.btn_prev, "chev_left", 34); icons.set_icon(self.btn_next, "chev_right", 34)
        for b in (self.btn_prev, self.btn_next):
            b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
            b.setFocusPolicy(Qt.NoFocus)
        self.btn_prev.setToolTip("Previous item (← or Page Up)")
        self.btn_next.setToolTip("Next item (→ or Page Down)")
        self.btn_prev.clicked.connect(lambda: self.go(-1))
        self.btn_next.clicked.connect(lambda: self.go(1))

        self.info_panel = QLabel()
        self.info_panel.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.info_panel.setWordWrap(True)
        self.info_panel.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.info_panel.setFixedWidth(260)
        theme.style(self.info_panel, "background:@panel;color:@text2;padding:12px;font-size:12px;")
        self.info_panel.hide()

        mid = QHBoxLayout()
        mid.setContentsMargins(0, 0, 0, 0)
        mid.setSpacing(0)
        mid.addWidget(self.btn_prev)
        mid.addWidget(self.stack, 1)
        mid.addWidget(self.btn_next)
        mid.addWidget(self.info_panel)

        # photo footer
        self.photo_bar = QFrame()
        theme.style(self.photo_bar, BAR_CSS + "QLabel{color:@dim;}")
        pb = QHBoxLayout(self.photo_bar)
        pb.setContentsMargins(10, 2, 10, 2)
        self.lbl_zoom = QLabel("Fit")
        b_fit = _btn("Fit", "Fit to window (0)"); b_fit.clicked.connect(self._fit)
        b_100 = _btn("100%", "Actual pixels (1)"); b_100.clicked.connect(lambda: self.photo_canvas.set_zoom(1.0))
        pb.addWidget(QLabel("Scroll to zoom · drag to pan · double-click to toggle zoom"))
        pb.addStretch(1)
        pb.addWidget(self.lbl_zoom); pb.addWidget(b_fit); pb.addWidget(b_100)

        self.toast = QLabel(self)
        self.toast.setStyleSheet("background:rgba(20,20,20,230);color:white;padding:8px 14px;border-radius:8px;")
        self.toast.hide()
        self._toast_timer = QTimer(self, singleShot=True, interval=2600)
        self._toast_timer.timeout.connect(self.toast.hide)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.top)
        lay.addLayout(mid, 1)
        lay.addWidget(self.photo_bar)
        theme.style(self, "MediaViewer{background:@canvas;}")

    # ------------------------------------------------------------
    def current(self) -> MediaItem | None:
        return self.items[self.index] if 0 <= self.index < len(self.items) else None

    def open(self, items: list[MediaItem], item: MediaItem):
        self.items = items
        try:
            self.index = next(i for i, it in enumerate(items) if it.path == item.path)
        except StopIteration:
            self.items = [item]
            self.index = 0
        self._show_current()

    def go(self, d: int):
        if not self.items:
            return
        ni = self.index + d
        if 0 <= ni < len(self.items):
            self.index = ni
            self._show_current()

    def set_chrome_visible(self, on: bool):
        self.top.setVisible(on)
        self.btn_prev.setVisible(on)
        self.btn_next.setVisible(on)
        it = self.current()
        self.photo_bar.setVisible(on and it is not None and it.kind == "photo")

    def _show_current(self):
        it = self.current()
        if it is None:
            return
        self.currentChanged.emit(it)
        self.lbl_title.setText(it.name)
        self.lbl_sub.setText(f"{it.date:%A, %d %B %Y  %H:%M}   ·   {self.index + 1} of {len(self.items)}")
        self.btn_prev.setEnabled(self.index > 0)
        self.btn_next.setEnabled(self.index < len(self.items) - 1)
        self.btn_revert.setVisible(has_backup(Path(it.path)))
        self._update_fav()
        self.btn_edit.setToolTip("Put this recording on a new video project's audio track (E)" if it.kind == "audio"
                                 else "Edit this item in the Edit tab (E)")
        if it.kind != "audio":
            self.audio.unload()
        if it.kind == "audio":
            self.video.unload()
            self.stack.setCurrentWidget(self.audio)
            self.photo_bar.hide()
            self.audio.load(it.path, autoplay=settings().get("ui/autoplay"))
            self._set_info(it, {})
            self.audio.setFocus()
        elif it.kind == "photo":
            self.video.unload()
            self.stack.setCurrentWidget(self.photo_canvas)
            self.photo_bar.setVisible(self.top.isVisible())
            cached = self.photos.get(it.path)
            if cached:
                self.photo_canvas.setImage(cached[0])
                self._set_info(it, cached[1])
            else:
                pm = self.thumb_lookup(it.path) if self.thumb_lookup else None
                self.photo_canvas.setImage(pm.toImage() if pm is not None else None)
                self.photo_canvas.overlay_text = ""
                self.photos.request(it.path)
                self._set_info(it, {})
            # prefetch neighbours for instant flipping
            for j in (self.index + 1, self.index - 1):
                if 0 <= j < len(self.items) and self.items[j].kind == "photo":
                    self.photos.request(self.items[j].path)
            self._zoom_label(self.photo_canvas.scale())
            self.setFocus()
        else:
            self.stack.setCurrentWidget(self.video)
            self.photo_bar.hide()
            self.video.load(it.path, autoplay=settings().get("ui/autoplay"))
            self._set_info(it, {})
            self.video.setFocus()

    def _photo_ready(self, path, img, meta):
        it = self.current()
        if it and it.path == path:
            if img.isNull():
                self.photo_canvas.overlay_text = f"Can't open: {meta.get('error', 'unknown error')}"
                self.photo_canvas.update()
            else:
                self.photo_canvas.overlay_text = ""
                self.photo_canvas.setImage(img)
            self._set_info(it, meta)
            self._zoom_label(self.photo_canvas.scale())

    def _set_info(self, it: MediaItem, meta: dict):
        rows = [("Name", it.name), ("Date", f"{it.date:%Y-%m-%d %H:%M:%S}"),
                ("Size", f"{it.size / 1e6:.2f} MB")]
        if it.kind == "photo" and meta.get("size"):
            w, h = meta["size"]
            rows.append(("Resolution", f"{w} × {h}  ({w * h / 1e6:.1f} MP)"))
            if meta.get("format"):
                rows.append(("Format", meta["format"]))
            if meta.get("camera"):
                rows.append(("Camera", meta["camera"]))
        if it.kind == "video" and self.video.info.get("width"):
            inf = self.video.info
            rows += [("Resolution", f"{inf['width']} × {inf['height']}"), ("Duration", fmt_time(inf["duration"], True)),
                     ("Frame rate", f"{inf['fps']:.2f} fps"), ("Audio", "Yes" if inf["has_audio"] else "No")]
        rows.append(("Folder", os.path.join(os.path.basename(it.root) or it.root, it.album) if it.root
                     else (it.album or "(root)")))
        rows.append(("Path", it.path))
        self.info_panel.setText("<br>".join(f"<b style='color:{theme.c('dim')}'>{k}</b><br>{v}<br>" for k, v in rows))

    def _zoom_label(self, z):
        self.lbl_zoom.setText(f"{z * 100:.0f}%")

    def _fit(self):
        self.photo_canvas.fitToWindow()
        self._zoom_label(self.photo_canvas.scale())

    def reload_current(self):
        it = self.current()
        if it:
            self.photos.invalidate(it.path)
            self._show_current()

    def show_toast(self, text: str):
        self.toast.setText(text)
        self.toast.adjustSize()
        self.toast.move((self.width() - self.toast.width()) // 2, self.height() - self.toast.height() - 120)
        self.toast.show()
        self.toast.raise_()
        self._toast_timer.start()

    # ------------------------------------------------------------ actions
    def _capture(self, t: float):
        it = self.current()
        if not it or it.kind != "video":
            return
        try:
            frame = self.video.capture_image()
            if frame is None:
                raise RuntimeError("No video frame is showing yet.")
            from .thumbs import qimage_to_pil
            im = qimage_to_pil(frame)
            stem = Path(it.path).stem
            ms = int(t * 1000)
            out = safe_unique_path(Path(it.path).with_name(f"{stem}_frame_{ms // 60000:02d}m{ms // 1000 % 60:02d}s{ms % 1000:03d}.jpg"))
            im.save(out, quality=95)
            self.fileCreated.emit(str(out))
            self.show_toast(f"Frame saved: {out.name}")
        except Exception as e:
            QMessageBox.warning(self, "Capture failed", str(e))

    def _revert(self):
        it = self.current()
        if not it:
            return
        r = QMessageBox.question(self, "Revert to original",
                                 f"Replace the edited version of {it.name} with the original?\n"
                                 "Your edits to this file will be lost.")
        if r != QMessageBox.Yes:
            return
        from .utils import restore_backup
        if it.kind == "video":
            self.video.unload()
        if restore_backup(Path(it.path)):
            self.reverted.emit(it.path)
            self.photos.invalidate(it.path)
            self._show_current()
            self.show_toast("Restored the original")

    def _show_in_folder(self):
        it = self.current()
        if not it:
            return
        import subprocess, sys
        if sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", os.path.normpath(it.path)])
        else:
            from PySide6.QtGui import QDesktopServices
            from PySide6.QtCore import QUrl
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(it.path)))

    favouriteChanged = Signal(str)

    def toggle_favourite(self):
        it = self.current()
        if it is None:
            return
        from . import favourites
        on = favourites.toggle(it.path)
        self._update_fav()
        self.show_toast("Added to Favourites" if on else "Removed from Favourites")
        self.favouriteChanged.emit(it.path)

    def _update_fav(self):
        from . import favourites
        it = self.current()
        on = bool(it and favourites.is_favourite(it.path))
        icons.set_icon(self.btn_fav, "star_on" if on else "star", 22, "warn" if on else "text")

    def stop_media(self):
        self.video.unload()
        self.audio.unload()

    # ------------------------------------------------------------ keys
    def keyPressEvent(self, ev):
        k = ev.key()
        it = self.current()
        is_video = it is not None and it.kind in ("video", "audio")
        if k == Qt.Key_Escape:
            if self.window().isFullScreen():
                self.fullscreenToggled.emit()
            else:
                self.backRequested.emit()
        elif k in (Qt.Key_PageDown,) or (k == Qt.Key_Right and not is_video):
            self.go(1)
        elif k in (Qt.Key_PageUp,) or (k == Qt.Key_Left and not is_video):
            self.go(-1)
        elif k == Qt.Key_F or k == Qt.Key_F11:
            self.fullscreenToggled.emit()
        elif k == Qt.Key_E and it:
            self.editRequested.emit(it)
        elif k == Qt.Key_I:
            self.btn_info.toggle()
        elif k == Qt.Key_D and ev.modifiers() & Qt.ControlModifier:
            self.toggle_favourite()
        elif not is_video and k == Qt.Key_0:
            self._fit()
        elif not is_video and k == Qt.Key_1:
            self.photo_canvas.set_zoom(1.0)
        elif not is_video and k in (Qt.Key_Plus, Qt.Key_Equal):
            self.photo_canvas.set_zoom(self.photo_canvas.scale() * 1.25)
        elif not is_video and k == Qt.Key_Minus:
            self.photo_canvas.set_zoom(self.photo_canvas.scale() / 1.25)
        elif not is_video and k == Qt.Key_Home:
            self.index = 0; self._show_current()
        elif not is_video and k == Qt.Key_End:
            self.index = len(self.items) - 1; self._show_current()
        else:
            super().keyPressEvent(ev)
