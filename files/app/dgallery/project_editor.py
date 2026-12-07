"""Advanced video editor: tracks, a media panel, live preview and a clip inspector."""
from __future__ import annotations

import copy
import math
import os
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QKeySequence, QPainter, QPen, QPolygonF, QShortcut
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QFrame, QHBoxLayout, QInputDialog, QLabel, QMenu, QMessageBox, QProgressDialog,
                               QPushButton, QScrollArea, QSizePolicy, QSpinBox, QSplitter, QTabWidget,
                               QToolButton, QVBoxLayout, QWidget)

from . import compositor, icons, media_probe, theme
from . import project as P
from .edit_panels import AdjustPanel, FilterPanel, SliderRow, auto_enhance, section
from .editors import SIDE_TABS_CSS, TOPBAR_CSS, FnThread
from .preview_canvas import PreviewCanvas, opt, set_opt
from .preview_engine import PreviewEngine
from .settings import settings
from .tracks_view import TracksView
from .utils import fmt_time

CLIPBOARD: list = []      # copied clips (shared by all projects while the app runs)
CLIP_SINGLE = True        # the copy was one clip (with its linked sound), not a selection of several

TOOL_CSS = ("QFrame#tools{background:@panel;border-top:1px solid @border;border-bottom:1px solid @border;}"
            "QToolButton{color:@text;border-radius:5px;padding:3px 6px;} QToolButton:hover{background:@surface_hover;}"
            "QToolButton:checked{background:@accent;color:white;} QLabel{color:@text2;}")


def _tb(icon, tip, text="", checkable=False, size=22):
    b = QToolButton()
    icons.set_icon(b, icon, size)
    b.setToolTip(tip)
    b.setCheckable(checkable)
    b.setAutoRaise(True)
    if text:
        b.setText(text)
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
    b.setMinimumHeight(size + 10)
    return b


# =====================================================================================
# =====================================================================================
class AssetPanel(QWidget):
    """The gallery, small, as a source of media to drag onto the tracks."""

    def __init__(self, editor):
        super().__init__()
        self.ed = editor
        from .gallery_view import GalleryModel, GalleryView
        self.model = GalleryModel(editor.loader, self)
        self.model.draggable = True
        self.model.tip_extra = "Drag onto a track to use it · double-click to add it at the playhead"
        self.view = GalleryView(self.model)
        self.view.stars = False
        self.view.set_cell_size(96)
        self.view.setDragEnabled(True)
        from PySide6.QtWidgets import QAbstractItemView
        self.view.setDragDropMode(QAbstractItemView.DragOnly)
        self.view.setSelectionMode(QAbstractItemView.ExtendedSelection)
        # a click only selects here; double-click adds the item at the playhead
        self.view.clicked.disconnect(self.view._open)
        self.view.activated.disconnect(self.view._open)
        self.view.doubleClicked.connect(self._double)
        self.source = QComboBox()
        self.source.addItem("Gallery folder", "library")
        self.source.addItem("This project's media", "project")
        self.source.addItem("Favourites", "fav")
        self.source.setToolTip("Which media to list: the folder open in the Gallery tab, the files this\n"
                               "project uses or has added, or your favourites")
        self.source.currentIndexChanged.connect(self.reload)
        self.kind = QComboBox()
        for label, k in (("All", "all"), ("Videos", "video"), ("Photos", "photo"), ("Audio", "audio")):
            self.kind.addItem(label, k)
        self.kind.setToolTip("Show only videos, photos or audio")
        self.kind.currentIndexChanged.connect(self.reload)
        b_add = QPushButton("Add files…")
        b_add.setToolTip("Add photos, videos or music from anywhere on your PC to this project's media list")
        b_add.clicked.connect(self._add_files)
        b_seq = QPushButton("Image sequence…")
        b_seq.setToolTip("Add a numbered series of images (frame_0001.png, frame_0002.png …) as one clip.\n"
                         "Pick the first image; transparent PNGs keep their transparency.")
        b_seq.clicked.connect(self._add_sequence)
        top = QHBoxLayout(); top.addWidget(self.source, 1); top.addWidget(self.kind)
        bot = QHBoxLayout(); bot.addWidget(b_add); bot.addWidget(b_seq)
        lay = QVBoxLayout(self); lay.setContentsMargins(6, 6, 6, 6); lay.setSpacing(4)
        title = section("Media")
        lay.addWidget(title)
        lay.addLayout(top)
        lay.addWidget(self.view, 1)
        lay.addLayout(bot)
        theme.style(self, "QWidget{background:@panel;color:@text2;} QComboBox,QPushButton{background:@surface;"
                          "color:@text;border:1px solid @border;border-radius:5px;padding:4px 6px;}"
                          "QPushButton:hover{background:@surface_hover;}")

    def reload(self):
        from .favourites import is_favourite
        from .library import MediaItem
        src = self.source.currentData()
        kind = self.kind.currentData()
        if src == "project":
            import datetime as dt
            items, seen = [], set()
            paths = list(self.ed.project.bin) + [c.path for c in self.ed.project.all_clips() if c.kind != "sequence"]
            for pth in paths:
                if pth in seen or not os.path.exists(pth):
                    continue
                seen.add(pth)
                k = {"video": "video", "image": "photo", "audio": "audio"}.get(P.kind_of(pth))
                if not k:
                    continue
                st = os.stat(pth)
                items.append(MediaItem(pth, k, dt.datetime.fromtimestamp(st.st_mtime), st.st_size, st.st_mtime, ""))
        else:
            items = list(self.ed.library_items())
            if src == "fav":
                items = [it for it in items if is_favourite(it.path)]
        if kind != "all":
            items = [it for it in items if it.kind == kind]
        self.model.set_items(items, "month")

    def _double(self, idx):
        from .gallery_view import ITEM_ROLE
        it = idx.data(ITEM_ROLE)
        if it is not None:
            self.ed.add_files([it.path], None, self.ed.engine.t)

    def _add_files(self):
        start = settings().get("project/last_dir") or str(Path.home())
        files, _ = QFileDialog.getOpenFileNames(self, "Add media", start,
                                                "Media (*.mp4 *.mov *.m4v *.mkv *.avi *.webm *.3gp *.wmv *.mts *.m2ts "
                                                "*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff *.gif "
                                                "*.mp3 *.wav *.m4a *.aac *.flac *.ogg *.opus *.wma);;All files (*)")
        if files:
            for f in files:
                if f not in self.ed.project.bin:
                    self.ed.project.bin.append(f)
            self.ed.mark_dirty()
            self.source.setCurrentIndex(1)
            self.reload()

    def _add_sequence(self):
        start = settings().get("project/last_dir") or str(Path.home())
        f, _ = QFileDialog.getOpenFileName(self, "Pick the first image of the sequence", start,
                                           "Images (*.png *.jpg *.jpeg *.tif *.tiff *.webp *.bmp)")
        if not f:
            return
        seq = P.detect_sequence(f)
        if not seq:
            QMessageBox.information(self, "Not a sequence",
                                    "Couldn't find other numbered images next to this one.\n"
                                    "Image sequences are files like frame_0001.png, frame_0002.png …")
            return
        fps, ok = QInputDialog.getDouble(self, "Image sequence", f"Found {seq[2]} frames.\n\nFrames per second:",
                                         self.ed.project.fps, 1, 120, 2)
        if ok:
            self.ed.add_files([f], None, self.ed.engine.t, seq_fps=fps)


# =====================================================================================
class Inspector(QTabWidget):
    """Settings of the selected clip, plus the canvas (project) settings."""

    def __init__(self, editor):
        super().__init__()
        self.ed = editor
        self._sync_lock = False
        theme.style(self, SIDE_TABS_CSS)
        self.setFixedWidth(330)
        self.tabBar().setExpanding(False)
        from .editing import EditState
        self.look = EditState()
        self._build_clip_tab()
        self._build_transform_tab()
        self.adjust = AdjustPanel(lambda: self.look)
        self.filters = FilterPanel(lambda: self.look)
        for pnl in (self.adjust, self.filters):
            pnl.changed.connect(self._look_changed)
            pnl.committed.connect(self.ed.commit)
        self.adjust.autoRequested.connect(self._auto)
        self._add(self.adjust, "Adjust")
        self._add(self.filters, "Filters")
        self._build_canvas_tab()
        self.currentChanged.connect(lambda _i: self._filters_source())

    def _add(self, w, name):
        sa = QScrollArea(); sa.setWidgetResizable(True); sa.setWidget(w)
        self.addTab(sa, name)

    # ------------------------------------------------------------ Clip tab
    def _build_clip_tab(self):
        w = QWidget(); lay = QVBoxLayout(w); lay.setContentsMargins(10, 6, 10, 6)
        self.lbl_none = QLabel("Select a clip on the timeline (or click a picture in the preview) to change it.")
        self.lbl_none.setWordWrap(True)
        theme.style(self.lbl_none, "color:@dim;")
        lay.addWidget(self.lbl_none)
        self.clip_box = QWidget(); cl = QVBoxLayout(self.clip_box); cl.setContentsMargins(0, 0, 0, 0)
        self.lbl_name = QLabel(); self.lbl_name.setWordWrap(True)
        theme.style(self.lbl_name, "color:@text;font-weight:bold;")
        self.lbl_info = QLabel(); self.lbl_info.setWordWrap(True)
        theme.style(self.lbl_info, "color:@dim;")
        cl.addWidget(self.lbl_name); cl.addWidget(self.lbl_info)

        cl.addWidget(section("Speed"))
        self.speed = QComboBox()
        for s in (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0, 4.0):
            self.speed.addItem(f"{s:g}×", s)
        self.speed.setToolTip("Play this clip slower (below 1×) or faster (above 1×). Its sound changes speed\n"
                              "too and keeps its pitch. The clips after it move to make room.")
        self.speed.currentIndexChanged.connect(self._speed)
        cl.addWidget(self.speed)

        cl.addWidget(section("Fades"))
        row = QHBoxLayout()
        self.fade_in = QDoubleSpinBox(); self.fade_out = QDoubleSpinBox()
        for sp, name, tip in ((self.fade_in, "In", "Fade in: seconds over which the clip appears (from transparent / black, or "
                                                "from silence for sound). You can also drag the small circle at the clip's "
                                                "top-left corner on the timeline."),
                              (self.fade_out, "Out", "Fade out: seconds over which the clip disappears. You can also drag "
                                                     "the small circle at the clip's top-right corner on the timeline.")):
            sp.setRange(0, 30); sp.setSingleStep(0.25); sp.setDecimals(2); sp.setSuffix(" s"); sp.setToolTip(tip)
            sp.valueChanged.connect(self._fades)
            row.addWidget(QLabel(name)); row.addWidget(sp, 1)
        cl.addLayout(row)

        self.trans_box = QWidget(); tl = QVBoxLayout(self.trans_box); tl.setContentsMargins(0, 0, 0, 0)
        tl.addWidget(section("Transitions"))

        def trans_row(label, tip):
            cmb = QComboBox()
            cmb.addItem("None", None)
            for k, lab, _x, ttip in P.TRANSITIONS:
                cmb.addItem(lab, k)
                cmb.setItemData(cmb.count() - 1, ttip, Qt.ToolTipRole)
            cmb.setToolTip(tip)
            dur = QDoubleSpinBox(); dur.setRange(0.1, 5); dur.setSingleStep(0.25); dur.setSuffix(" s"); dur.setValue(1.0)
            dur.setToolTip("Length of the transition in seconds")
            row = QHBoxLayout(); row.addWidget(QLabel(label)); row.addWidget(cmb, 1); row.addWidget(dur)
            tl.addLayout(row)
            return cmb, dur
        self.trans, self.trans_dur = trans_row(
            "In ", "How the clip appears.\n"
                   "If it touches the clip before it on the same track, the two overlap and blend into each other.\n"
                   "Otherwise it blends in over whatever is below it: other tracks, or the background.\n"
                   "Tip: click the diamond at the clip's start on the timeline.")
        self.trans_out, self.trans_out_dur = trans_row(
            "Out", "How the clip disappears, revealing whatever is below it (other tracks or the background).\n"
                   "Not available when the next clip already blends out of this one.")
        self.trans.currentIndexChanged.connect(self._trans)
        self.trans_dur.valueChanged.connect(self._trans)
        self.trans_out.currentIndexChanged.connect(self._trans_out)
        self.trans_out_dur.valueChanged.connect(self._trans_out)
        self.lbl_trans = QLabel()
        self.lbl_trans.setWordWrap(True); theme.style(self.lbl_trans, "color:@dim;")
        tl.addWidget(self.lbl_trans)
        cl.addWidget(self.trans_box)

        self.vis_box = QWidget(); vl = QVBoxLayout(self.vis_box); vl.setContentsMargins(0, 0, 0, 0)
        vl.addWidget(section("Picture"))
        self.opacity = SliderRow("Opacity", 0, 100, 100, fmt=lambda v: f"{v}%",
                                 tip="How see-through the clip is. 100% is solid.")
        self.opacity.changed.connect(lambda v: self._set(opacity=v / 100))
        self.opacity.committed.connect(self.ed.commit)
        vl.addWidget(self.opacity)
        self.chk_blur = QCheckBox("Blurred background")
        self.chk_blur.setToolTip("Fill the empty space around the clip with a blurred, enlarged copy of it.\n"
                                 "Handy for vertical phone video in a landscape video (or the other way round).")
        self.chk_blur.toggled.connect(lambda on: (self._set(fill="blur" if on else "none"), self.ed.commit()))
        vl.addWidget(self.chk_blur)
        self.img_len = QDoubleSpinBox(); self.img_len.setRange(0.1, 3600); self.img_len.setSuffix(" s")
        self.img_len.setToolTip("How long this photo stays on screen (you can also drag its end on the timeline)")
        self.img_len.valueChanged.connect(self._image_len)
        self.img_row = QWidget(); il = QHBoxLayout(self.img_row); il.setContentsMargins(0, 0, 0, 0)
        il.addWidget(QLabel("Show for")); il.addWidget(self.img_len, 1)
        vl.addWidget(self.img_row)
        cl.addWidget(self.vis_box)

        self.snd_box = QWidget(); sl = QVBoxLayout(self.snd_box); sl.setContentsMargins(0, 0, 0, 0)
        sl.addWidget(section("Sound"))
        self.volume = SliderRow("Volume", 0, 200, 100, fmt=lambda v: f"{v}%",
                                tip="Loudness of this sound clip. 100% is unchanged, 200% is twice as loud.")
        self.volume.changed.connect(lambda v: self._set_audio(volume=v))
        self.volume.committed.connect(self.ed.commit)
        sl.addWidget(self.volume)
        self.chk_mute = QCheckBox("Mute this clip")
        self.chk_mute.setToolTip("Silence this sound clip (it stays on the timeline)")
        self.chk_mute.toggled.connect(lambda on: (self._set_audio(muted=on), self.ed.commit()))
        sl.addWidget(self.chk_mute)
        cl.addWidget(self.snd_box)

        cl.addWidget(section("Clip"))
        row = QHBoxLayout()
        self.btn_split = QPushButton("Split here"); icons.set_icon(self.btn_split, "split", 16)
        self.btn_split.setToolTip("Cut the clip in two at the playhead (S)")
        self.btn_split.clicked.connect(self.ed.split_here)
        self.btn_del = QPushButton("Delete"); icons.set_icon(self.btn_del, "trash", 16)
        self.btn_del.setToolTip("Remove the clip; the clips after it move up to close the gap (Delete).\n"
                                "Shift+Delete removes it and leaves the gap.")
        self.btn_del.clicked.connect(lambda: self.ed.delete_selected(True))
        row.addWidget(self.btn_split); row.addWidget(self.btn_del)
        cl.addLayout(row)
        self.btn_link = QPushButton()
        self.btn_link.setToolTip("Linked clips (a video and its own sound) move, trim and split together.\n"
                                 "Unlink to move or delete the sound on its own.")
        self.btn_link.clicked.connect(self.ed.toggle_link)
        cl.addWidget(self.btn_link)
        cl.addStretch(1)
        lay.addWidget(self.clip_box)
        lay.addStretch(1)
        self._add(w, "Clip")

    # ------------------------------------------------------------ Transform tab
    def _build_transform_tab(self):
        w = QWidget(); lay = QVBoxLayout(w); lay.setContentsMargins(10, 6, 10, 6)
        self.lbl_tnone = QLabel("Select a video, photo or image sequence clip to move, resize, rotate or crop it.\n\n"
                                "To change the size or shape of the whole video, use the Canvas tab.")
        self.lbl_tnone.setWordWrap(True); theme.style(self.lbl_tnone, "color:@dim;")
        lay.addWidget(self.lbl_tnone)
        self.tf_box = QWidget(); tl = QVBoxLayout(self.tf_box); tl.setContentsMargins(0, 0, 0, 0)
        tl.addWidget(section("Position and size on the canvas"))
        row = QHBoxLayout()
        b_fit = QPushButton("Fit"); b_fit.setToolTip("Show the whole clip, as big as fits inside the canvas")
        b_fit.clicked.connect(lambda: self._preset("fit"))
        b_fill = QPushButton("Fill"); b_fill.setToolTip("Enlarge the clip so it covers the whole canvas (edges are cut off)")
        b_fill.clicked.connect(lambda: self._preset("fill"))
        b_reset = QPushButton("Reset"); b_reset.setToolTip("Centre the clip, fit it, and remove rotation, flips and crop")
        b_reset.clicked.connect(lambda: self._preset("reset"))
        for b in (b_fit, b_fill, b_reset):
            row.addWidget(b)
        tl.addLayout(row)
        self.pos_x = SliderRow("Left / right", -150, 150, 0, fmt=lambda v: f"{v:+d}%",
                               tip="Move the clip left or right (percent of the canvas width).\n"
                                   "You can also drag the clip in the preview.")
        self.pos_y = SliderRow("Up / down", -150, 150, 0, fmt=lambda v: f"{v:+d}%",
                               tip="Move the clip up or down (percent of the canvas height)")
        self.scale = SliderRow("Size", 5, 400, 100, fmt=lambda v: f"{v}%",
                               tip="100% fits the clip inside the canvas. Bigger lets it extend past the edges.\n"
                                   "You can also drag a corner in the preview or use the mouse wheel over it.")
        self.rot = SliderRow("Rotation", -180, 180, 0, fmt=lambda v: f"{v:+d}°", tip="Turn the clip on the canvas")
        self.pos_x.changed.connect(lambda v: self._set(x=v / 100))
        self.pos_y.changed.connect(lambda v: self._set(y=v / 100))
        self.scale.changed.connect(lambda v: self._set(scale=v / 100))
        self.rot.changed.connect(self._rotate_to)
        for s in (self.pos_x, self.pos_y, self.scale, self.rot):
            s.committed.connect(self.ed.commit)
            tl.addWidget(s)
        row = QHBoxLayout()
        b_l = QPushButton("⟲ 90°"); b_l.setToolTip("Turn a quarter to the left"); b_l.clicked.connect(lambda: self._turn(-90))
        b_r = QPushButton("⟳ 90°"); b_r.setToolTip("Turn a quarter to the right"); b_r.clicked.connect(lambda: self._turn(90))
        b_fh = QPushButton("Flip ↔"); b_fh.setToolTip("Mirror left to right"); b_fh.clicked.connect(lambda: self._flip("h"))
        b_fv = QPushButton("Flip ↕"); b_fv.setToolTip("Mirror top to bottom"); b_fv.clicked.connect(lambda: self._flip("v"))
        for b in (b_l, b_r, b_fh, b_fv):
            row.addWidget(b)
        tl.addLayout(row)
        self.stretch_w = SliderRow("Width", 5, 400, 100, fmt=lambda v: f"{v}%",
                                   tip="Stretch or squash the clip sideways (only with “Stretch freely”)")
        self.stretch_h = SliderRow("Height", 5, 400, 100, fmt=lambda v: f"{v}%",
                                   tip="Stretch or squash the clip up and down (only with “Stretch freely”)")
        self.stretch_w.changed.connect(lambda v: self._stretch(x=v / 100))
        self.stretch_h.changed.connect(lambda v: self._stretch(y=v / 100))
        for sr in (self.stretch_w, self.stretch_h):
            sr.committed.connect(self.ed.commit)
            tl.addWidget(sr)
        tl.addWidget(section("Crop this clip"))
        self.crops = []
        for i, name in enumerate(("Left", "Top", "Right", "Bottom")):
            s = SliderRow(name, 0, 45, 0, fmt=lambda v: f"{v}%", tip=f"Cut away part of the clip's {name.lower()} edge")
            s.changed.connect(lambda v, i=i: self._crop(i, v))
            s.committed.connect(self.ed.commit)
            self.crops.append(s)
            tl.addWidget(s)
        tl.addWidget(section("Mouse in the preview"))
        self.chk_lock = QCheckBox("Lock on the canvas")
        self.chk_lock.setToolTip("Stop this clip from being moved, resized, rotated or cropped in the preview\n"
                                 "(handy for a background, or once a layout is finished). The sliders still work.")
        self.chk_lock.toggled.connect(lambda on: (self._set(locked=on), self.ed.commit()))
        tl.addWidget(self.chk_lock)
        self.chk_free = QCheckBox("Stretch freely (width and height separately)")
        self.chk_free.setToolTip("When ticked, dragging a corner changes width and height independently,\n"
                                 "and Width / Height sliders appear above. Untick to keep the shape.")
        self.chk_pivot = QCheckBox("Resize from the opposite corner")
        self.chk_pivot.setToolTip("When ticked, the corner opposite the one you drag stays where it is.\n"
                                  "When unticked, the clip grows and shrinks around its centre.")
        self.chk_snap_canvas = QCheckBox("Snap to the canvas edges and centre")
        self.chk_snap_canvas.setToolTip("Edges and the middle of the clip stick to the canvas edges and centre lines")
        self.chk_snap_clips = QCheckBox("Snap to other clips")
        self.chk_snap_clips.setToolTip("Edges and the middle of the clip stick to the edges and middle of the other\n"
                                       "pictures showing at this moment (e.g. to line up a picture-in-picture)")
        self.chk_snap_guides = QCheckBox("Snap to guides")
        self.chk_snap_guides.setToolTip("Edges and the middle of the clip stick to the grid lines and safe areas\n"
                                        "switched on in the Canvas tab")
        for chk, key in ((self.chk_free, "nonuniform"), (self.chk_pivot, "pivot_opposite"),
                         (self.chk_snap_canvas, "snap_canvas"), (self.chk_snap_clips, "snap_clips"),
                         (self.chk_snap_guides, "snap_guides")):
            chk.setChecked(opt(key))
            chk.toggled.connect(lambda on, key=key: (set_opt(key, on), self.sync()))
            if chk is self.chk_snap_canvas:
                tl.addWidget(section("Snapping"))
            tl.addWidget(chk)
        hint = QLabel("Corners resize, the middle of each side crops, just outside a corner rotates "
                      "(Shift = 45° steps). Hold Alt while dragging to stop snapping.")
        hint.setWordWrap(True); theme.style(hint, "color:@dim;")
        tl.addWidget(hint)
        tl.addStretch(1)
        lay.addWidget(self.tf_box)
        lay.addStretch(1)
        self._add(w, "Transform")

    def _stretch(self, x=None, y=None):
        if self._sync_lock:
            return
        c = self.ed.selected_clip()
        if c is None:
            return
        pr = self.ed.project
        cx, cy = P.visible_centre(c, pr.width, pr.height)
        if x is not None:
            c.stretch_x = x
        if y is not None:
            c.stretch_y = y
        P.set_visible_centre(c, pr.width, pr.height, cx, cy)
        self.ed.changed(live=True)

    # ------------------------------------------------------------ Canvas tab
    def _build_canvas_tab(self):
        w = QWidget(); lay = QVBoxLayout(w); lay.setContentsMargins(10, 6, 10, 6)
        info = QLabel("The canvas is the frame of your finished video. Pick its shape for where it will be shown; "
                      "clips are placed on it with the Transform tab.")
        info.setWordWrap(True); theme.style(info, "color:@dim;")
        lay.addWidget(info)
        lay.addWidget(section("Shape and size"))
        self.preset = QComboBox()
        for label, cw, ch in P.CANVAS_PRESETS:
            self.preset.addItem(label, (cw, ch))
        self.preset.addItem("Custom size", None)
        self.preset.setToolTip("Common video sizes for YouTube, Shorts, Reels, TikTok and Instagram.\n"
                               "Clips keep their size relative to the canvas height: a landscape clip that fills a\n"
                               "16:9 canvas still fills the height of a 9:16 one, so you only pick the part to show.")
        self.preset.currentIndexChanged.connect(self._preset_canvas)
        lay.addWidget(self.preset)
        f = QFormLayout()
        self.cw = QSpinBox(); self.ch = QSpinBox()
        for sp in (self.cw, self.ch):
            sp.setRange(16, 7680); sp.setSingleStep(2); sp.setSuffix(" px")
            sp.editingFinished.connect(self._custom_canvas)
        self.cw.valueChanged.connect(lambda v: self._locked_edit("w", v))
        self.ch.valueChanged.connect(lambda v: self._locked_edit("h", v))
        self.cw.setToolTip("Width of the video in pixels.\nWith “Lock aspect ratio” ticked, the height follows.")
        self.ch.setToolTip("Height of the video in pixels.\nWith “Lock aspect ratio” ticked, the width follows.")
        f.addRow("Width", self.cw); f.addRow("Height", self.ch)
        self._ratio = 16 / 9               # width / height kept while the lock is on
        self._known_size = None            # the canvas size the ratio was taken from (or produced by a locked edit)
        self.chk_ratio = QCheckBox("Lock aspect ratio")
        self.chk_ratio.setToolTip("Keep the shape of the canvas when you type a new width or height: the other value\n"
                                 "follows. E.g. 2560×1300 with the width set to 1920 becomes 1920×976.\n"
                                 "Sizes are rounded to even numbers, which video formats need.")
        self.chk_ratio.setChecked(opt("canvas_lock"))
        self.chk_ratio.toggled.connect(self._lock_toggled)
        f.addRow("", self.chk_ratio)
        self.out_scale = QSpinBox()
        self.out_scale.setRange(10, 400); self.out_scale.setSingleStep(25); self.out_scale.setSuffix(" %")
        self.out_scale.setKeyboardTracking(False)       # apply when Enter is pressed or focus leaves, not per key
        self.out_scale.setToolTip("Render the finished video at this percentage of the canvas size.\n"
                                  "100% = the canvas size. 200% doubles the width and height (1920×1080 → 3840×2160),\n"
                                  "50% halves them. You keep editing on the canvas as it is; only the export changes.\n"
                                  "Above 100% the clips are rendered at the bigger size, so sharp sources stay sharp.")
        self.out_scale.valueChanged.connect(self._out_scale)
        f.addRow("Output size", self.out_scale)
        self.lbl_out = QLabel()
        theme.style(self.lbl_out, "color:@dim;")
        self.lbl_out.setToolTip("Size of the exported video (the canvas times the output size)")
        f.addRow("", self.lbl_out)
        self.fps = QComboBox()
        for v in (23.976, 24, 25, 29.97, 30, 50, 59.94, 60):
            self.fps.addItem(f"{v:g} fps", float(v))
        self.fps.setToolTip("Frames per second of the finished video. 30 is standard; 60 is smoother for games and sport;\n"
                            "24 / 25 give a film look.")
        self.fps.currentIndexChanged.connect(self._fps)
        f.addRow("Frame rate", self.fps)
        lay.addLayout(f)
        lay.addWidget(section("Background"))
        self.bg = QComboBox()
        self.bg.addItem("Black", "black"); self.bg.addItem("Colour", "color")
        self.bg.addItem("Blurred copy of the main track", "blur"); self.bg.addItem("Transparent", "transparent")
        self.bg.setToolTip("What shows where no clip covers the canvas.\n"
                           "Blurred: an enlarged, blurred copy of whatever plays on the main track (Video 1) fills\n"
                           "the space around it. Great for a landscape clip made smaller in a vertical Short.\n"
                           "Transparent keeps it see-through when you export as WebM or MOV with transparency.")
        self.bg.currentIndexChanged.connect(self._bg)
        self.btn_bgc = QPushButton("Choose colour…")
        self.btn_bgc.setToolTip("Pick the background colour")
        self.btn_bgc.clicked.connect(self._bg_color)
        lay.addWidget(self.bg); lay.addWidget(self.btn_bgc)
        hint = QLabel("“Blurred background” on a clip's Clip tab does the same for one clip on any track.")
        hint.setWordWrap(True); theme.style(hint, "color:@dim;")
        lay.addWidget(hint)
        lay.addWidget(section("Guides (not in the exported video)"))
        grow = QHBoxLayout()
        self.chk_grid = QCheckBox("Grid, dividing into")
        self.chk_grid.setToolTip("Dotted lines that divide the canvas into equal parts. 3 gives the classic\n"
                                 "“rule of thirds”: put important things on the lines or where they cross.")
        self.grid_n = QSpinBox(); self.grid_n.setRange(2, 12); self.grid_n.setValue(opt("grid_n"))
        self.grid_n.setToolTip("How many parts across and down (3 = thirds, 4 = quarters …)")
        self.chk_grid.setChecked(opt("grid"))
        self.chk_grid.toggled.connect(lambda on: (set_opt("grid", on), self.ed.preview.update()))
        self.grid_n.valueChanged.connect(lambda v: (set_opt("grid_n", v), self.ed.preview.update()))
        grow.addWidget(self.chk_grid); grow.addWidget(self.grid_n); grow.addWidget(QLabel("parts")); grow.addStretch(1)
        lay.addLayout(grow)
        self.chk_safe_areas = QCheckBox("Safe areas (title and action safe)")
        self.chk_safe_areas.setToolTip("Two rectangles at 90% and 93% of the canvas. TVs and some apps may cut off\n"
                                       "the edges: keep text inside the inner one and important action inside the outer one.")
        self.chk_safe_areas.setChecked(opt("safe_areas"))
        self.chk_safe_areas.toggled.connect(lambda on: (set_opt("safe_areas", on), self.ed.preview.update()))
        lay.addWidget(self.chk_safe_areas)
        self.chk_safe = QCheckBox("Phone app zones (vertical videos)")
        self.chk_safe.setToolTip("Shade the parts of a 9:16 video that TikTok, Reels and Shorts cover with\n"
                                 "captions and buttons, so you can keep text out of them")
        self.chk_safe.setChecked(opt("phone_safe"))
        self.chk_safe.toggled.connect(lambda on: (set_opt("phone_safe", on), self.ed.preview.update()))
        lay.addWidget(self.chk_safe)
        ghint = QLabel("Clips snap to these guides when “Snap to guides” is ticked on the Transform tab.")
        ghint.setWordWrap(True); theme.style(ghint, "color:@dim;")
        lay.addWidget(ghint)
        lay.addStretch(1)
        self._add(w, "Canvas")

    # ------------------------------------------------------------ sync from model
    def sync(self):
        self._sync_lock = True
        try:
            self._sync()
        finally:
            self._sync_lock = False

    def _sync(self):
        pr = self.ed.project
        c = self.ed.selected_clip()
        has = c is not None
        self.lbl_none.setVisible(not has)
        self.clip_box.setVisible(has)
        vis = has and c.is_visual
        self.lbl_tnone.setVisible(not vis)
        self.tf_box.setVisible(vis)
        self.adjust.setEnabled(vis)
        self.filters.setEnabled(vis)
        # canvas
        i = next((k for k in range(self.preset.count() - 1) if self.preset.itemData(k) == (pr.width, pr.height)),
                 self.preset.count() - 1)
        self.preset.blockSignals(True); self.preset.setCurrentIndex(i); self.preset.blockSignals(False)
        self.cw.setValue(pr.width); self.ch.setValue(pr.height)
        if self._known_size != (pr.width, pr.height):     # changed by a preset, undo, the first clip …
            self._known_size = (pr.width, pr.height)
            self._ratio = pr.width / max(1, pr.height)
        self.out_scale.setValue(pr.output_scale)
        self._show_out_size()
        fi = min(range(self.fps.count()), key=lambda k: abs(self.fps.itemData(k) - pr.fps))
        self.fps.blockSignals(True); self.fps.setCurrentIndex(fi); self.fps.blockSignals(False)
        self.bg.blockSignals(True); self.bg.setCurrentIndex(max(0, self.bg.findData(pr.background))); self.bg.blockSignals(False)
        self.btn_bgc.setVisible(pr.background == "color")
        if not has:
            return
        kind = {"video": "Video", "image": "Photo", "sequence": "Image sequence", "audio": "Sound"}[c.kind]
        self.lbl_name.setText(c.display_name())
        used = f"uses {fmt_time(c.src_in, True)} – {fmt_time(c.src_out, True)} of {fmt_time(c.src_dur, True)}" \
            if c.src_dur is not None else ""
        self.lbl_info.setText(f"{kind} · starts at {fmt_time(c.start, True)} · lasts {fmt_time(c.length, True)}"
                              + (f"\n{used}" if used else "") + ("\nThe file is missing." if c.offline else ""))
        n = len(self.ed.selected_clips())
        if n > 1:
            self.lbl_info.setText(self.lbl_info.text() + f"\n\n{n} clips selected. Drag them on the timeline or "
                                  "use the box in the preview to change them together; the settings below are "
                                  "for this one (outlined thicker).")
        si = self.speed.findData(c.speed)
        if si < 0:
            self.speed.addItem(f"{c.speed:g}×", c.speed); si = self.speed.count() - 1
        self.speed.blockSignals(True); self.speed.setCurrentIndex(si); self.speed.blockSignals(False)
        self.speed.setEnabled(c.kind != "image")
        for sp, v in ((self.fade_in, c.fade_in), (self.fade_out, c.fade_out)):
            sp.blockSignals(True); sp.setValue(v); sp.blockSignals(False)
        tr = pr.track_of(c)
        prev = tr.prev_clip(c) if tr else None
        touching = prev is not None and c.start <= prev.end + 0.05
        paired_next = tr.paired_next(c) if tr else None
        self.trans_box.setVisible(c.is_visual)
        for cmb, sp, val in ((self.trans, self.trans_dur, c.trans_in), (self.trans_out, self.trans_out_dur, c.trans_out)):
            cmb.blockSignals(True); sp.blockSignals(True)
            cmb.setCurrentIndex(max(0, cmb.findData(val["type"] if val else None)))
            if val:
                sp.setValue(float(val["dur"]))
            sp.setEnabled(bool(val))
            cmb.blockSignals(False); sp.blockSignals(False)
        self.trans_out.setEnabled(paired_next is None)
        if touching:
            msg = "In: blends with the clip just before it on this track."
        else:
            msg = "In: blends in over what's below (other tracks or the background)."
        if paired_next is not None:
            msg += "\nOut: the next clip already blends out of this one."
        self.lbl_trans.setText(msg)
        self.vis_box.setVisible(c.is_visual)
        if c.is_visual:
            self.opacity.set_value(round(c.opacity * 100))
            self.chk_blur.blockSignals(True); self.chk_blur.setChecked(c.fill == "blur"); self.chk_blur.blockSignals(False)
            self.img_row.setVisible(c.kind == "image")
            self.img_len.blockSignals(True); self.img_len.setValue(c.length); self.img_len.blockSignals(False)
            self.pos_x.set_value(round(c.x * 100)); self.pos_y.set_value(round(c.y * 100))
            self.scale.set_value(round(c.scale * 100)); self.rot.set_value(round(c.rotation))
            for s, v in zip(self.crops, c.crop):
                s.set_value(round(v * 100))
            free = opt("nonuniform") or abs(c.stretch_x - 1) > 1e-3 or abs(c.stretch_y - 1) > 1e-3
            self.stretch_w.setVisible(free); self.stretch_h.setVisible(free)
            self.stretch_w.set_value(round(c.stretch_x * 100)); self.stretch_h.set_value(round(c.stretch_y * 100))
            self.chk_lock.blockSignals(True); self.chk_lock.setChecked(c.locked); self.chk_lock.blockSignals(False)
            self.look = c.edit_state()
            self.adjust.sync(); self.filters.sync()
        snd = self._sound_clip()
        self.snd_box.setVisible(snd is not None)
        if snd is not None:
            self.volume.set_value(snd.volume)
            self.chk_mute.blockSignals(True); self.chk_mute.setChecked(snd.muted); self.chk_mute.blockSignals(False)
        linked = bool(c.link and pr.linked(c))
        self.btn_link.setVisible(linked or c.kind in ("video", "audio"))
        self.btn_link.setText("Unlink picture and sound" if linked else "Link with the clip right above / below")
        self.btn_link.setEnabled(linked or self.ed.link_candidate(c) is not None)
        icons.set_icon(self.btn_link, "link", 16)

    def _sound_clip(self):
        c = self.ed.selected_clip()
        if c is None:
            return None
        if c.kind == "audio":
            return c
        return next((x for x in self.ed.project.linked(c) if x.kind == "audio"), None)

    # ------------------------------------------------------------ edits
    def _set(self, **kw):
        if self._sync_lock:
            return
        c = self.ed.selected_clip()
        if c is None:
            return
        for k, v in kw.items():
            setattr(c, k, v)
        self.ed.changed(live=True)

    def _set_audio(self, **kw):
        if self._sync_lock:
            return
        snd = self._sound_clip()
        if snd is None:
            return
        for k, v in kw.items():
            setattr(snd, k, v)
        self.ed.changed(live=True)

    def _speed(self, _i):
        if self._sync_lock:
            return
        c = self.ed.selected_clip()
        if c is not None:
            P.set_speed(self.ed.project, c, self.speed.currentData())
            self.ed.commit()

    def _fades(self, _v):
        if self._sync_lock:
            return
        c = self.ed.selected_clip()
        if c is None:
            return
        c.fade_in = min(self.fade_in.value(), c.length)
        c.fade_out = min(self.fade_out.value(), c.length - c.fade_in)
        self.ed.commit()

    def _trans(self, *_):
        if self._sync_lock:
            return
        c = self.ed.selected_clip()
        if c is None:
            return
        kind = self.trans.currentData()
        P.set_transition(self.ed.project, c, kind, self.trans_dur.value())
        self.ed.commit()

    def _trans_out(self, *_):
        if self._sync_lock:
            return
        c = self.ed.selected_clip()
        if c is None:
            return
        P.set_transition_out(self.ed.project, c, self.trans_out.currentData(), self.trans_out_dur.value())
        self.ed.commit()

    def _image_len(self, v):
        if self._sync_lock:
            return
        c = self.ed.selected_clip()
        if c is not None and c.kind == "image":
            P.trim(self.ed.project, c, "out", c.start + v)
            self.ed.commit()

    def _preset(self, which):
        c = self.ed.selected_clip()
        if c is None or not c.is_visual:
            return
        if c.locked:
            self.ed.show_toast("This clip is locked. Untick “Lock on the canvas” on the Transform tab first.")
            return
        pr = self.ed.project
        if which == "reset":
            c.rotation, c.flip_h, c.flip_v, c.crop = 0.0, False, False, (0.0, 0.0, 0.0, 0.0)
            c.stretch_x = c.stretch_y = 1.0
        P.fit_clip(c, pr.width, pr.height, "fill" if which == "fill" else "fit")
        self.ed.commit()

    def _rotate_to(self, v):
        if self._sync_lock:
            return
        c = self.ed.selected_clip()
        if c is None:
            return
        pr = self.ed.project
        cx, cy = P.visible_centre(c, pr.width, pr.height)
        c.rotation = float(v)
        P.set_visible_centre(c, pr.width, pr.height, cx, cy)     # turn around the middle of what you see
        self.ed.changed(live=True)

    def _turn(self, d):
        c = self.ed.selected_clip()
        if c is not None and c.is_visual:
            self._rotate_to(((c.rotation + d + 180) % 360) - 180)
            self.ed.commit()

    def _flip(self, axis):
        c = self.ed.selected_clip()
        if c is not None and c.is_visual:
            if axis == "h":
                c.flip_h = not c.flip_h
            else:
                c.flip_v = not c.flip_v
            self.ed.commit()

    def _crop(self, i, v):
        if self._sync_lock:
            return
        c = self.ed.selected_clip()
        if c is None:
            return
        cr = list(c.crop)
        cr[i] = v / 100
        other = (i + 2) % 4                     # the opposite edge
        cr[other] = min(cr[other], 0.9 - cr[i])
        c.crop = tuple(cr)
        self.ed.changed(live=True)

    def _look_changed(self):
        if self._sync_lock:
            return
        c = self.ed.selected_clip()
        if c is not None and c.is_visual:
            c.set_look(self.look)
            self.ed.changed(live=True)

    def _current_pil(self):
        c = self.ed.selected_clip()
        if c is None:
            return None
        img = compositor.clip_frame_image(c, max(c.start, min(self.ed.engine.t, c.end - 0.01)),
                                          self.ed.engine.frames(), 640)
        if img is None:
            return None
        from .thumbs import qimage_to_pil
        return qimage_to_pil(img.scaled(480, 480, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _auto(self):
        im = self._current_pil()
        if im is None:
            QMessageBox.information(self, "Auto", "Move the playhead over the clip first, so there's a picture to analyse.")
            return
        for k, v in auto_enhance(im).items():
            self.look.adj[k] = v
        self.adjust.sync()
        self._look_changed()
        self.ed.commit()

    def _filters_source(self):
        if self.tabText(self.currentIndex()) == "Filters":
            im = self._current_pil()
            if im is not None:
                from .editing import EditState, render
                st = EditState(); st.adj = dict(self.look.adj)
                self.filters.set_source(render(im, st))

    # ------------------------------------------------------------ canvas edits
    def _preset_canvas(self, _i):
        d = self.preset.currentData()
        if d is None or self._sync_lock:
            return
        self.ed.set_canvas(*d)

    def _custom_canvas(self):
        if self._sync_lock:
            return
        w, h = self.cw.value() // 2 * 2, self.ch.value() // 2 * 2
        if (w, h) != (self.ed.project.width, self.ed.project.height):
            if self.chk_ratio.isChecked():
                self._known_size = (w, h)          # keep the original ratio (no drift from rounding)
            self.ed.set_canvas(w, h)

    def _locked_edit(self, which, v):
        """While the lock is on, typing one side updates the other to keep the shape."""
        if self._sync_lock or not self.chk_ratio.isChecked():
            return
        other = self.ch if which == "w" else self.cw
        val = v / self._ratio if which == "w" else v * self._ratio
        val = max(other.minimum(), min(other.maximum(), int(round(val / 2.0)) * 2))
        other.blockSignals(True); other.setValue(val); other.blockSignals(False)
        self._show_out_size()

    def _lock_toggled(self, on):
        set_opt("canvas_lock", on)
        if on:
            pr = self.ed.project
            self._known_size = (pr.width, pr.height)
            self._ratio = pr.width / max(1, pr.height)

    def _out_scale(self, v):
        if self._sync_lock or v == self.ed.project.output_scale:
            return
        self.ed.project.output_scale = int(v)
        self.ed.commit()

    def _show_out_size(self):
        k = self.out_scale.value() / 100.0
        w = max(2, int(round(self.cw.value() * k / 2.0)) * 2)
        h = max(2, int(round(self.ch.value() * k / 2.0)) * 2)
        self.lbl_out.setText(f"Exported at {w} × {h} px" + ("" if self.out_scale.value() != 100 else " (same as the canvas)"))

    def _fps(self, _i):
        if not self._sync_lock:
            self.ed.project.fps = self.fps.currentData()
            self.ed.commit()

    def _bg(self, _i):
        if not self._sync_lock:
            self.ed.project.background = self.bg.currentData()
            self.ed.commit()

    def _bg_color(self):
        col = QColorDialog.getColor(QColor(self.ed.project.bg_color), self, "Background colour")
        if col.isValid():
            self.ed.project.bg_color = col.name()
            self.ed.commit()


# =====================================================================================
class ProjectEditor(QWidget):
    closed = Signal()
    simpleRequested = Signal(str)        # path of the main clip, to edit it in the simple editor
    exportRequested = Signal()
    titleChanged = Signal(str)

    def __init__(self, loader, library_items, parent=None):
        super().__init__(parent)
        self.loader = loader
        self.library_items = library_items
        self.project = P.Project.new()
        self.selected: str | None = None       # the main ("primary") selected clip
        self.multi: list[str] = []              # every selected clip (includes the primary one)
        self.mark_in: float | None = None
        self.mark_out: float | None = None
        self.history: list = []
        self.hpos = -1
        self.dirty = False
        self._drag_base = None
        self._was_playing = False
        self._canvas_auto = True

        self.engine = PreviewEngine(self)
        self.engine.set_max_side(settings().preview_max_side())
        self.engine.frameReady.connect(self._frame)
        self.engine.timeChanged.connect(self._time)
        self.engine.playingChanged.connect(self._playing)

        # ---------------- top bar
        self.top = QFrame()
        theme.style(self.top, TOPBAR_CSS)
        tl = QHBoxLayout(self.top); tl.setContentsMargins(8, 6, 8, 6)
        self.btn_simple = QPushButton("Simple editor")
        icons.set_icon(self.btn_simple, "arrow_left", 18)
        self.btn_simple.setToolTip("Go back to the simple editor (trim and quick adjustments of one video)")
        self.btn_simple.clicked.connect(self._to_simple)
        self.lbl_title = QLabel()
        bt = []
        for text, icon, tip, fn in (
                ("New", "new", "Start a new, empty video project (Ctrl+N)", self.new_project),
                ("Open", "folder_open", "Open a saved video project (.dgproj) (Ctrl+O)", self.open_dialog),
                ("Save", "save", "Save the project so you can carry on later (Ctrl+S)", self.save),
                ("Save as…", None, "Save the project under a new name or in another folder", self.save_as),
                ("Migrate…", "migrate", "Copy the project and every file it uses into one folder, sorted into\n"
                                        "Videos, Images, Audio and Image sequences, so you can move it\n"
                                        "to another drive or computer", self.migrate_dialog)):
            b = QPushButton(text)
            if icon:
                icons.set_icon(b, icon, 18)
            b.setToolTip(tip); b.clicked.connect(fn); bt.append(b)
        self.btn_undo = QPushButton("Undo"); icons.set_icon(self.btn_undo, "undo", 18)
        self.btn_undo.setToolTip("Undo (Ctrl+Z)"); self.btn_undo.clicked.connect(self.undo)
        self.btn_redo = QPushButton("Redo"); icons.set_icon(self.btn_redo, "redo", 18)
        self.btn_redo.setToolTip("Redo (Ctrl+Y)"); self.btn_redo.clicked.connect(self.redo)
        self.btn_export = QPushButton("Export"); self.btn_export.setObjectName("primary")
        icons.set_icon(self.btn_export, "export", 18, "slider_handle")
        self.btn_export.setToolTip("Go to the Export tab to make the finished video file")
        self.btn_export.clicked.connect(self.exportRequested)
        tl.addWidget(self.btn_simple); tl.addSpacing(10); tl.addWidget(self.lbl_title, 1)
        for b in bt + [self.btn_undo, self.btn_redo, self.btn_export]:
            tl.addWidget(b)

        # ---------------- preview + transport
        self.preview = PreviewCanvas(self)
        self.preview.zoomChanged.connect(self._zoom_changed)
        self.btn_play = _tb("play", "Play / pause (Space)", size=28)
        self.btn_play.clicked.connect(self.engine.toggle)
        b_pf = _tb("frame_prev", "Previous frame (Left arrow; Shift+Left = 1 second)")
        b_pf.clicked.connect(lambda: self.step(-1))
        b_nf = _tb("frame_next", "Next frame (Right arrow; Shift+Right = 1 second)")
        b_nf.clicked.connect(lambda: self.step(1))
        b_home = _tb("back5", "Back to the start (Home)")
        b_home.clicked.connect(lambda: self.seek(0))
        self.lbl_time = QLabel("00:00.00 / 00:00.00")
        self.btn_loop = _tb("loop", "Loop playback", checkable=True)
        self.btn_loop.toggled.connect(lambda on: setattr(self.engine, "loop", on))
        self.btn_mute = _tb("volume", "Mute the preview (doesn't change the video)", checkable=True)
        self.btn_mute.toggled.connect(self._mute)
        trans = QHBoxLayout(); trans.setContentsMargins(8, 2, 8, 2)
        for w in (b_home, b_pf, self.btn_play, b_nf):
            trans.addWidget(w)
        trans.addSpacing(8); trans.addWidget(self.lbl_time); trans.addStretch(1)
        trans.addWidget(self.btn_loop); trans.addWidget(self.btn_mute)
        from PySide6.QtWidgets import QSlider
        self.vol = QSlider(Qt.Horizontal); self.vol.setRange(0, 100); self.vol.setFixedWidth(80)
        self.vol.setToolTip("Preview volume (doesn't change the video)")
        from PySide6.QtCore import QSettings
        self.vol.setValue(QSettings().value("editor/preview_volume", 80, type=int))
        self.vol.valueChanged.connect(self._volume)
        trans.addWidget(self.vol)
        trans.addSpacing(12)
        b_zout = _tb("zoom_out", "Zoom the preview out (Ctrl+-, or Ctrl + mouse wheel)")
        self.zoom = QSlider(Qt.Horizontal); self.zoom.setRange(10, 800); self.zoom.setFixedWidth(110)
        self.zoom.setValue(100)
        self.zoom.setToolTip("Preview zoom. 100% fits the canvas in the view; zoom out to see the parts of clips\n"
                             "outside the canvas, zoom in for detail. Middle mouse button drags the view around.")
        b_zin = _tb("zoom_in", "Zoom the preview in (Ctrl+=, or Ctrl + mouse wheel)")
        b_zfit = _tb("fit", "Fit the canvas in the view (Ctrl+0)")
        self.lbl_zoom = QLabel("100%"); self.lbl_zoom.setFixedWidth(40)
        for w in (b_zout, self.zoom, b_zin, self.lbl_zoom, b_zfit):
            trans.addWidget(w)
        self._zoom_buttons = (b_zout, b_zin, b_zfit)
        pv = QWidget(); pl = QVBoxLayout(pv); pl.setContentsMargins(0, 0, 0, 0); pl.setSpacing(0)
        pl.addWidget(self.preview, 1)
        tw = QWidget(); tw.setObjectName("tools"); tw.setLayout(trans)
        theme.style(tw, TOOL_CSS.replace("QFrame#tools", "QWidget#tools"))
        pl.addWidget(tw)

        # ---------------- edit tools above the tracks
        tools = QFrame(); tools.setObjectName("tools")
        theme.style(tools, TOOL_CSS)
        ttl = QHBoxLayout(tools); ttl.setContentsMargins(8, 2, 8, 2)
        b_split = _tb("split", "Split the selected clip at the playhead (S).\nWith nothing selected, splits every clip under the playhead.", "Split")
        b_split.clicked.connect(self.split_here)
        b_del = _tb("trash", "Delete the selected clip and close the gap (Delete).\nShift+Delete leaves the gap.", "Delete")
        b_del.clicked.connect(lambda: self.delete_selected(True))
        b_in = _tb("mark_in", "Mark the start of a part to remove, at the playhead (I)", "Mark in")
        b_in.clicked.connect(self.set_mark_in)
        b_out = _tb("mark_out", "Mark the end of a part to remove, at the playhead (O)", "Mark out")
        b_out.clicked.connect(self.set_mark_out)
        b_rng = _tb("range_cut", "Remove the marked part from every track and close the gap,\n"
                                 "so picture and sound stay in sync (Ctrl+Delete)", "Remove marked part")
        b_rng.clicked.connect(self.remove_marked)
        self.btn_ripple = _tb("magnet", "Magnetic timeline: moving or deleting a clip closes the gap it leaves, and\n"
                                        "dropping a clip between others makes room for it. Turn off to place clips freely.",
                              "Magnetic", checkable=True)
        self.btn_ripple.setChecked(True)
        self.btn_snap = _tb("link", "Snap: clip edges stick to other clips, the playhead and the marks while dragging",
                            "Snap", checkable=True)
        self.btn_snap.setChecked(True)
        b_zo = _tb("zoom_out", "Zoom out of the timeline (−, or Ctrl + mouse wheel)")
        b_zi = _tb("zoom_in", "Zoom into the timeline (+, or Ctrl + mouse wheel)")
        b_fit = QToolButton(); b_fit.setText("Fit"); b_fit.setAutoRaise(True)
        b_fit.setToolTip("Zoom so the whole video fits the timeline")
        b_addv = QToolButton(); b_addv.setText("+ Track"); b_addv.setAutoRaise(True)
        b_addv.setToolTip("Add another video or audio track (up to 4 of each)")
        b_addv.clicked.connect(self._add_track_menu)
        for w in (b_split, b_del, b_in, b_out, b_rng):
            ttl.addWidget(w)
        ttl.addSpacing(10)
        ttl.addWidget(self.btn_ripple); ttl.addWidget(self.btn_snap)
        ttl.addStretch(1)
        ttl.addWidget(b_addv); ttl.addSpacing(10)
        ttl.addWidget(b_zo); ttl.addWidget(b_zi); ttl.addWidget(b_fit)

        self.tracks = TracksView(self)
        self.btn_snap.toggled.connect(lambda on: setattr(self.tracks, "snapping", on))
        b_zo.clicked.connect(lambda: self.tracks.zoom(0.8))
        b_zi.clicked.connect(lambda: self.tracks.zoom(1.25))
        b_fit.clicked.connect(self.tracks.fit)

        self.assets = AssetPanel(self)
        self.inspector = Inspector(self)

        upper = QSplitter(Qt.Horizontal)
        upper.addWidget(self.assets)
        upper.addWidget(pv)
        upper.addWidget(self.inspector)
        upper.setStretchFactor(1, 1)
        upper.setSizes([270, 800, 330])
        lower = QWidget(); ll = QVBoxLayout(lower); ll.setContentsMargins(0, 0, 0, 0); ll.setSpacing(0)
        ll.addWidget(tools)
        sa = QScrollArea(); sa.setWidgetResizable(True); sa.setWidget(self.tracks); sa.setFrameShape(QFrame.NoFrame)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        ll.addWidget(sa, 1)
        vsplit = QSplitter(Qt.Vertical)
        vsplit.addWidget(upper); vsplit.addWidget(lower)
        vsplit.setStretchFactor(0, 3); vsplit.setStretchFactor(1, 2)
        vsplit.setSizes([520, 330])
        lay = QVBoxLayout(self); lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(0)
        lay.addWidget(self.top); lay.addWidget(vsplit, 1)

        self.toast = QLabel(self)
        self.toast.setStyleSheet("background:rgba(20,20,20,230);color:white;padding:8px 14px;border-radius:8px;")
        self.toast.hide()
        self._toast_timer = QTimer(self, singleShot=True, interval=3500)
        self._toast_timer.timeout.connect(self.toast.hide)

        sc = lambda key, fn: QShortcut(QKeySequence(key), self, fn, context=Qt.WidgetWithChildrenShortcut)
        sc("K", self.engine.toggle)       # Space is handled in eventFilter: tap = play, hold + drag = pan
        sc(QKeySequence.Copy, self.copy_selected)
        sc(QKeySequence.Cut, self.cut_selected)
        sc(QKeySequence.Paste, lambda: self.paste())
        sc("Ctrl+D", self.duplicate_selected)
        sc("Ctrl+A", self.select_all)
        sc("S", self.split_here)
        sc("Delete", lambda: self.delete_selected(True))
        sc("Backspace", lambda: self.delete_selected(True))
        sc("Shift+Delete", lambda: self.delete_selected(False))
        sc("Ctrl+Delete", self.remove_marked)
        sc("I", self.set_mark_in)
        sc("O", self.set_mark_out)
        sc("Left", lambda: self.step(-1))
        sc("Right", lambda: self.step(1))
        sc("Shift+Left", lambda: self.seek(self.engine.t - 1))
        sc("Shift+Right", lambda: self.seek(self.engine.t + 1))
        sc("Home", lambda: self.seek(0))
        sc("End", lambda: self.seek(self.project.duration()))
        sc("+", lambda: self.tracks.zoom(1.25))
        sc("=", lambda: self.tracks.zoom(1.25))
        sc("-", lambda: self.tracks.zoom(0.8))
        sc(QKeySequence.Undo, self.undo)
        sc(QKeySequence.Redo, self.redo)
        sc("Ctrl+Shift+Z", self.redo)
        sc(QKeySequence.Save, self.save)
        sc("Ctrl+N", self.new_project)
        sc("Ctrl+O", self.open_dialog)
        sc("Escape", lambda: self.select(None))
        sc("Ctrl+=", lambda: self.preview.set_zoom(self.preview.zoom * 1.25))
        sc("Ctrl++", lambda: self.preview.set_zoom(self.preview.zoom * 1.25))
        sc("Ctrl+-", lambda: self.preview.set_zoom(self.preview.zoom / 1.25))
        sc("Ctrl+0", self.preview.fit_view)
        self.zoom.valueChanged.connect(lambda v: self.preview.set_zoom(v / 100))
        self._zoom_buttons[0].clicked.connect(lambda: self.preview.set_zoom(self.preview.zoom / 1.25))
        self._zoom_buttons[1].clicked.connect(lambda: self.preview.set_zoom(self.preview.zoom * 1.25))
        self._zoom_buttons[2].clicked.connect(self.preview.fit_view)
        self._volume(self.vol.value())
        self._space = None              # None, or {"used": bool} while Space is held
        from PySide6.QtWidgets import QApplication
        QApplication.instance().installEventFilter(self)
        self.set_project(P.Project.new())

    # ------------------------------------------------------------ Space: tap = play / pause, hold + drag = pan
    def eventFilter(self, obj, ev):
        from PySide6.QtCore import QEvent
        t = ev.type()
        if t not in (QEvent.KeyPress, QEvent.KeyRelease) or ev.key() != Qt.Key_Space:
            return False
        from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QLineEdit, QTextEdit
        fw = QApplication.focusWidget()
        if not self.isVisible() or fw is None or not (fw is self or self.isAncestorOf(fw)):
            return False
        if isinstance(fw, (QLineEdit, QTextEdit, QAbstractSpinBox)):
            return False                     # typing a space
        if obj is not fw:
            return False                     # handle each key event once (it also passes the parents)
        if ev.isAutoRepeat():
            return True
        if t == QEvent.KeyPress:
            self._space = {"used": False}
            self.preview.update()
        else:
            used = self._space is not None and self._space["used"]
            self._space = None
            if not used:
                self.engine.toggle()
        return True

    def space_held(self) -> bool:
        return self._space is not None

    def space_used(self):
        if self._space is not None:
            self._space["used"] = True

    # ------------------------------------------------------------ project lifecycle
    def set_project(self, project: P.Project, dirty=False):
        self.project = project
        self.selected = None
        self.multi = []
        self.mark_in = self.mark_out = None
        self.history = [project.clone()]
        self.hpos = 0
        self.dirty = dirty
        self._canvas_auto = not any(True for _ in project.all_clips()) and project.path is None
        self.engine.set_project(project)
        self.assets.reload()
        self._after_change()
        QTimer.singleShot(50, self.tracks.fit)

    def maybe_save(self) -> bool:
        """Ask to save unsaved changes. False = the user cancelled."""
        if not self.dirty or not any(True for _ in self.project.all_clips()):
            return True
        r = QMessageBox.question(self, "Unsaved project", f"Save the changes to “{self.project.name}” first?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if r == QMessageBox.Cancel:
            return False
        if r == QMessageBox.Save:
            return self.save()
        return True

    def new_project(self):
        if self.maybe_save():
            self.engine.stop_all()
            self.set_project(P.Project.new())

    def open_dialog(self):
        if not self.maybe_save():
            return
        start = settings().get("project/last_dir") or str(Path.home())
        f, _ = QFileDialog.getOpenFileName(self, "Open video project", start, "Video projects (*.dgproj)")
        if f:
            self.open_path(f)

    def open_path(self, f: str) -> bool:
        try:
            pr = P.Project.load(f)
        except Exception as e:
            QMessageBox.critical(self, "Can't open project", f"Couldn't open {os.path.basename(f)}:\n{e}")
            return False
        settings().set("project/last_dir", os.path.dirname(f))
        self.engine.stop_all()
        self.set_project(pr)
        if pr.offline_clips():
            self._offer_relink()
        return True

    def _offer_relink(self):
        n = len(self.project.offline_clips())
        r = QMessageBox.question(self, "Missing files",
                                 f"{n} clip{'s' if n != 1 else ''} in this project point to files that can't be found "
                                 "(they may have been moved or renamed).\n\nLook for them in a folder now?",
                                 QMessageBox.Yes | QMessageBox.No)
        if r == QMessageBox.Yes:
            d = QFileDialog.getExistingDirectory(self, "Folder to search (subfolders are included)",
                                                 os.path.dirname(self.project.path or str(Path.home())))
            if d:
                found = P.relink(self.project, d)
                left = len(self.project.offline_clips())
                self.engine.stop_all()
                self.commit()
                QMessageBox.information(self, "Missing files", f"Found {found}. "
                                        + (f"{left} still missing." if left else "Everything is back."))

    def save(self) -> bool:
        if not self.project.path:
            return self.save_as()
        try:
            self.project.save()
        except Exception as e:
            QMessageBox.critical(self, "Save failed", str(e))
            return False
        self.dirty = False
        self._update_title()
        self.show_toast(f"Saved {os.path.basename(self.project.path)}")
        return True

    def save_as(self) -> bool:
        start = settings().get("project/last_dir") or str(Path.home())
        f, _ = QFileDialog.getSaveFileName(self, "Save video project",
                                           os.path.join(start, P.safe_name(self.project.name) + P.EXT),
                                           "Video projects (*.dgproj)")
        if not f:
            return False
        if not f.lower().endswith(P.EXT):
            f += P.EXT
        self.project.name = Path(f).stem
        self.project.path = os.path.abspath(f)
        settings().set("project/last_dir", os.path.dirname(f))
        return self.save()

    def migrate_dialog(self):
        if not any(True for _ in self.project.all_clips()):
            QMessageBox.information(self, "Migrate", "Add some clips to the project first.")
            return
        from .cache import human
        size = P.migrate_size(self.project)
        n = len(P.migrate_plan(self.project))
        missing = len(self.project.offline_clips())
        msg = (f"This copies the project and the {n} file{'s' if n != 1 else ''} it uses ({human(size)}) into one new "
               f"folder, sorted into Videos, Images, Audio and Image sequences. The copy can be moved to another drive "
               f"or computer and opened there.\n\nYour original files are not changed or moved.")
        if missing:
            msg += f"\n\n{missing} missing file(s) can't be copied."
        if QMessageBox.question(self, "Migrate project", msg + "\n\nChoose where to put the project folder?",
                                QMessageBox.Ok | QMessageBox.Cancel) != QMessageBox.Ok:
            return
        d = QFileDialog.getExistingDirectory(self, "Put the project folder in…",
                                             settings().get("project/last_dir") or str(Path.home()))
        if not d:
            return
        # free space check
        import shutil
        try:
            if shutil.disk_usage(d).free < size * 1.05:
                QMessageBox.warning(self, "Not enough space", f"That drive doesn't have room for {human(size)}.")
                return
        except OSError:
            pass
        dlg = QProgressDialog("Copying files…", "Cancel", 0, 1000, self)
        dlg.setWindowTitle("Migrating project"); dlg.setWindowModality(Qt.WindowModal); dlg.setMinimumDuration(0)
        state = {"cancel": False, "out": None, "p": (0, 1, "")}
        dlg.canceled.connect(lambda: state.__setitem__("cancel", True))
        snap = self.project.clone()

        def job():
            state["out"] = P.migrate(snap, d, progress=lambda i, t, nm: state.__setitem__("p", (i, t, nm)),
                                     cancelled=lambda: state["cancel"])
        th = FnThread(job)
        self._threads = getattr(self, "_threads", []); self._threads.append(th)
        timer = QTimer(self, interval=100)

        def poll():
            i, t, nm = state["p"]
            dlg.setValue(int(i / max(1, t) * 1000))
            dlg.setLabelText(f"Copying {nm}…" if nm else "Saving the project…")
        timer.timeout.connect(poll); timer.start()

        def done(err):
            timer.stop(); dlg.close()
            if err:
                if not isinstance(err, InterruptedError):
                    QMessageBox.critical(self, "Migrate failed", str(err))
                return
            out = state["out"]
            r = QMessageBox.question(self, "Project migrated",
                                     f"The project and its files are now in:\n{os.path.dirname(out)}\n\n"
                                     "Open the migrated copy now? (Recommended, so you keep working on the copy.)",
                                     QMessageBox.Yes | QMessageBox.No)
            if r == QMessageBox.Yes:
                self.dirty = False
                self.open_path(out)
        th.done.connect(done)
        th.start()

    def _to_simple(self):
        v1 = self.project.video_tracks()[-1]
        main = next((c for c in sorted(v1.clips, key=lambda c: c.start) if c.kind == "video" and not c.offline), None)
        if main is None:
            QMessageBox.information(self, "Simple editor", "The simple editor works on one video. "
                                    "Put a video on the main track first, or open one from the Gallery.")
            return
        if not self.maybe_save():
            return
        self.engine.pause()
        self.simpleRequested.emit(main.path)

    def _update_title(self):
        name = self.project.name + (" •" if self.dirty else "")
        where = f"   ({self.project.path})" if self.project.path else "   (not saved yet)"
        self.lbl_title.setText(f"<b>{name}</b><span style='color:{theme.c('dim')}'>{where}</span>")
        self.lbl_title.setToolTip("Video project. Unsaved changes are marked with •")
        self.titleChanged.emit(self.project.name)

    # ------------------------------------------------------------ history
    def commit(self):
        """Record an undo step after a finished change."""
        snap = self.project.clone()
        if self.hpos >= 0 and self.history[self.hpos].to_dict() == snap.to_dict():
            self._after_change()
            return
        self.history = self.history[: self.hpos + 1] + [snap]
        if len(self.history) > 200:
            self.history.pop(0)
        self.hpos = len(self.history) - 1
        self.dirty = True
        self._after_change()

    def mark_dirty(self):
        self.dirty = True
        self._update_title()

    def changed(self, live=False):
        """The model changed during a slider drag etc. (no undo step yet)."""
        self.engine.refresh()
        self.tracks.area.update()
        self.preview.update()

    def _restore(self, pr):
        sel = self.selected
        self.project = pr.clone()
        self.project.path = self.history[0].path if self.project.path is None else self.project.path
        self.engine.project = self.project
        self.selected = sel if self.project.clip_by_id(sel or "") else None
        self.multi = [i for i in self.multi if self.project.clip_by_id(i)]
        self.dirty = True
        self._after_change()

    def undo(self):
        if self.hpos > 0:
            self.hpos -= 1
            self._restore(self.history[self.hpos])

    def redo(self):
        if self.hpos < len(self.history) - 1:
            self.hpos += 1
            self._restore(self.history[self.hpos])

    def _after_change(self):
        self.engine.project = self.project
        self.engine.refresh()
        self.tracks.refresh()
        self.inspector.sync()
        self.preview.update()
        self.btn_undo.setEnabled(self.hpos > 0)
        self.btn_redo.setEnabled(self.hpos < len(self.history) - 1)
        self._update_title()
        self._time(self.engine.t)

    # ------------------------------------------------------------ selection
    def selected_clip(self):
        return self.project.clip_by_id(self.selected) if self.selected else None

    def selected_clips(self) -> list:
        """All selected clips (the primary one first)."""
        ids = ([self.selected] if self.selected else []) + [i for i in self.multi if i != self.selected]
        return [c for c in (self.project.clip_by_id(i) for i in ids) if c is not None]

    def select(self, cid, mode: str | None = None):
        """mode None: select only this clip. 'toggle' (Ctrl+click): add / remove it.
        'add' (Shift+click): add it."""
        if cid is None:
            self.selected, self.multi = None, []
        elif mode == "toggle" and cid in self.multi:
            self.multi = [i for i in self.multi if i != cid]
            self.selected = self.multi[-1] if self.multi else None
        elif mode in ("toggle", "add"):
            if cid not in self.multi:
                self.multi.append(cid)
            self.selected = cid
        else:
            self.selected, self.multi = cid, [cid]
        self._selection_changed()

    def select_many(self, ids, add=False):
        ids = [i for i in ids if self.project.clip_by_id(i)]
        self.multi = list(dict.fromkeys((self.multi if add else []) + ids))
        if self.selected not in self.multi:
            self.selected = self.multi[-1] if self.multi else None
        self._selection_changed()

    def select_all(self):
        self.select_many([c.id for c in self.project.all_clips()])

    def _selection_changed(self):
        self.inspector.sync()
        self.tracks.area.update()
        self.preview.update()

    # ------------------------------------------------------------ live drags (snapshot + re-apply)
    def begin_drag(self):
        self._drag_base = self.project.clone()

    def _from_base(self):
        if self._drag_base is None:
            self.begin_drag()
        self.project = self._drag_base.clone()
        self.engine.project = self.project

    def drag_move(self, cid, start, track_id):
        self._from_base()
        c = self.project.clip_by_id(cid)
        tr = next((t for t in self.project.tracks if t.id == track_id), None)
        if c is not None:
            P.move(self.project, c, start, tr, ripple=self.btn_ripple.isChecked())
        self.changed(live=True)

    def drag_move_group(self, ids, dt, track_shift, kind):
        self._from_base()
        clips = [c for c in (self.project.clip_by_id(i) for i in ids) if c is not None]
        if clips:
            P.move_group(self.project, clips, dt, track_shift, kind)
        self.changed(live=True)

    def drag_transform_many(self, changes: dict):
        """{clip id: {field: value}} for transforming several clips at once in the preview."""
        self._from_base()
        for cid, kw in changes.items():
            c = self.project.clip_by_id(cid)
            if c is not None:
                for k, v in kw.items():
                    setattr(c, k, v)
        self.inspector.sync()
        self.changed(live=True)

    def drag_trim(self, cid, side, t):
        self._from_base()
        c = self.project.clip_by_id(cid)
        if c is not None:
            P.trim(self.project, c, side, t, ripple=self.btn_ripple.isChecked())
            self.engine.seek(c.start if side == "in" else max(c.start, c.end - 0.01))
        self.changed(live=True)

    def drag_fade(self, cid, side, v):
        self._from_base()
        c = self.project.clip_by_id(cid)
        if c is not None:
            v = max(0.0, min(v, c.length - (c.fade_out if side == "in" else c.fade_in)))
            v = 0.0 if v < 0.05 else round(v, 2)
            if side == "in":
                c.fade_in = v
            else:
                c.fade_out = v
        self.changed(live=True)

    def drag_transform(self, cid, **kw):
        self._from_base()
        c = self.project.clip_by_id(cid)
        if c is not None:
            for k, v in kw.items():
                setattr(c, k, v)
        self.inspector.sync()
        self.changed(live=True)

    def end_drag(self):
        self._drag_base = None
        self.commit()

    # ------------------------------------------------------------ transport
    def seek(self, t):
        self.engine.seek(max(0.0, t))

    def scrub_start(self):
        self._was_playing = self.engine.playing
        self.engine.pause()

    def scrub_end(self):
        if self._was_playing:
            self.engine.play()

    def step(self, n):
        self.engine.pause()
        self.seek(round((self.engine.t + n / self.project.fps) * self.project.fps) / self.project.fps)

    def _frame(self, img, t):
        self.preview.set_image(img)

    def _time(self, t):
        self.lbl_time.setText(f"{fmt_time(t, True)} / {fmt_time(self.project.duration(), True)}")
        if self.engine.playing:
            self.tracks.keep_visible(t)
        else:
            self.tracks.area.update()
        self.preview.update()

    def _playing(self, on):
        icons.set_icon(self.btn_play, "pause" if on else "play")

    def _volume(self, v):
        self.engine.master_volume = v / 100.0
        from PySide6.QtCore import QSettings
        QSettings().setValue("editor/preview_volume", v)
        self.engine.refresh_audio()

    def _zoom_changed(self, z):
        self.zoom.blockSignals(True); self.zoom.setValue(int(round(z * 100))); self.zoom.blockSignals(False)
        self.lbl_zoom.setText(f"{z * 100:.0f}%")

    def _mute(self, on):
        self.engine.muted = on
        self.engine.refresh_audio()
        icons.set_icon(self.btn_mute, "mute" if on else "volume")

    # ------------------------------------------------------------ editing commands
    def add_files(self, paths, track=None, t=None, seq_fps=None):
        """Add files to the timeline at time t (end of the main track when None)."""
        pr = self.project
        added_first = None
        from PySide6.QtWidgets import QApplication
        QApplication.setOverrideCursor(Qt.WaitCursor)
        errors = []
        try:
            for path in paths:
                if os.path.isdir(path):
                    continue
                try:
                    clips = media_probe.make_clips(path, 0.0, seq_fps=seq_fps)
                except Exception as e:
                    errors.append(str(e))
                    continue
                if not clips:
                    errors.append(f"{os.path.basename(path)}: not a photo, video or audio file")
                    continue
                main = clips[0]
                if self._canvas_auto and main.is_visual and not any(True for _ in pr.all_clips()):
                    w, h = media_probe.canvas_for(main.src_w, main.src_h)
                    fps = media_probe.standard_fps(media_probe.probe(path).get("fps", 30)) if main.kind == "video" else pr.fps
                    if (w, h) != (pr.width, pr.height) or fps != pr.fps:
                        pr.width, pr.height, pr.fps = w, h, fps
                        self.show_toast(f"The canvas was set to {w}×{h}, {fps:g} fps to match your first clip "
                                        "(change it on the Canvas tab).")
                    self._canvas_auto = False
                if main.is_visual:
                    tr = track if (track is not None and track.kind == "video") else pr.video_tracks()[-1]
                else:
                    tr = track if (track is not None and track.kind == "audio") else None
                    if tr is None:
                        tr = P.first_free_audio_track(pr, t or 0.0, main.length) or pr.audio_tracks()[0]
                start = t if t is not None else max((c.end for c in tr.clips), default=0.0)
                P.place(pr, tr, main, start)
                for extra in clips[1:]:          # the video's own sound, lined up underneath it
                    atr = P.first_free_audio_track(pr, main.start, main.length) or pr.audio_tracks()[0]
                    P.place_exact(pr, atr, extra, main.start)
                if path not in pr.bin:
                    pr.bin.append(path)
                added_first = added_first or main
                if t is not None:
                    t = main.end
        finally:
            QApplication.restoreOverrideCursor()
        if errors:
            QMessageBox.warning(self, "Some files weren't added", "\n".join(errors[:8]))
        if added_first is not None:
            self.selected, self.multi = added_first.id, [added_first.id]
            self.commit()
            if self.assets.source.currentData() == "project":
                self.assets.reload()
            if self.project.duration() > self.tracks.visible_seconds():
                pass
            else:
                self.tracks.fit()

    def split_here(self):
        t = self.engine.t
        sel = [c for c in self.selected_clips() if c.start < t < c.end]
        if sel:
            targets = sel
        else:       # nothing selected under the playhead: split everything there
            targets = [x for x in self.project.all_clips() if x.start < t < x.end]
        done = set()
        any_split = False
        for x in targets:
            if x.id in done:
                continue
            done.add(x.id)
            done.update(y.id for y in self.project.linked(x))
            if P.split(self.project, x, t) is not None:
                any_split = True
        if any_split:
            self.commit()

    def delete_selected(self, ripple=True):
        clips = self.selected_clips()
        if not clips:
            return
        for c in clips:
            for x in [c] + self.project.linked(c):
                self.engine.forget(x.id)
        P.delete_many(self.project, clips, ripple=ripple)
        self.selected, self.multi = None, []
        self.commit()

    # ------------------------------------------------------------ copy / paste
    def copy_selected(self) -> bool:
        """Copy the selected clips, the clips linked to them (e.g. their sound) and all their settings."""
        sel = self.selected_clips()
        if not sel:
            self.show_toast("Select a clip on the timeline first.")
            return False
        group = P._closure(self.project, sel)
        first = min(c.start for c in group)
        primary = sel[0]
        items = []
        for x in sorted(group, key=lambda c: (c.id != primary.id, c.start)):
            tr = self.project.track_of(x)
            same = [t for t in self.project.tracks if t.kind == tr.kind]
            items.append({"clip": copy.deepcopy(x), "track_id": tr.id, "kind": tr.kind,
                          "index": same.index(tr), "offset": x.start - first})
        global CLIPBOARD, CLIP_SINGLE
        CLIPBOARD = items
        CLIP_SINGLE = len(sel) == 1           # one clip (plus its own sound)
        if len(sel) > 1:
            self.show_toast(f"Copied {len(sel)} clips.")
        return True

    def cut_selected(self):
        if self.copy_selected():
            self.delete_selected(ripple=self.btn_ripple.isChecked())

    def duplicate_selected(self):
        sel = self.selected_clips()
        if not sel:
            self.show_toast("Select a clip on the timeline first.")
            return
        group = P._closure(self.project, sel)
        end = sel[0].end if len(sel) == 1 else max(c.end for c in group)
        tr = self.project.track_of(sel[0])
        if self.copy_selected():
            self.paste(end, tr if len(sel) == 1 else None, keep_tracks=len(sel) > 1)

    def paste(self, t: float | None = None, track=None, keep_tracks=False):
        """Paste the copied clip(s) at time t (the playhead by default). With `track` (right-click on a
        track), the first copied clip goes on that track and the others keep their places relative to it."""
        if not CLIPBOARD:
            self.show_toast("Nothing copied yet: select a clip and press Ctrl+C.")
            return
        pr = self.project
        t = self.engine.t if t is None else t
        same_of = lambda kind: [x for x in pr.tracks if x.kind == kind]
        main = CLIPBOARD[0]
        shift = 0
        if track is not None and track.kind == main["kind"] and not keep_tracks:
            cur = next((x for x in same_of(main["kind"]) if x.id == main["track_id"]), None)
            base_i = same_of(main["kind"]).index(cur) if cur is not None else main["index"]
            shift = same_of(main["kind"]).index(track) - base_i

        def pick_track(item):
            same = same_of(item["kind"])
            by_id = next((x for x in same if x.id == item["track_id"]), None)
            i = same.index(by_id) if by_id is not None else min(item["index"], len(same) - 1)
            if item["kind"] == main["kind"]:
                i = max(0, min(len(same) - 1, i + shift))
            return same[i]

        if CLIP_SINGLE:
            # one clip: inserted like a dropped clip (before the clip it lands on, if on its first half)
            c = copy.deepcopy(main["clip"]); c.id = P.new_id()
            c.link = P.new_id() if len(CLIPBOARD) > 1 else None
            keep = (c.trans_in, c.trans_out)
            P.place(pr, track if (track is not None and track.kind == main["kind"]) else pick_track(main), c, max(0.0, t))
            c.trans_in, c.trans_out = keep
            ids = [c.id]
            for item in CLIPBOARD[1:]:
                x = copy.deepcopy(item["clip"]); x.id = P.new_id(); x.link = c.link
                keep = (x.trans_in, x.trans_out)
                P.place_exact(pr, pick_track(item), x, c.start + item["offset"] - main["offset"])
                x.trans_in, x.trans_out = keep
                ids.append(x.id)
            self.selected, self.multi = c.id, [c.id]
            self.commit()
            return
        links = {}
        placements = []
        for item in CLIPBOARD:
            x = copy.deepcopy(item["clip"])
            x.id = P.new_id()
            if x.link:
                x.link = links.setdefault(x.link, P.new_id())    # pasted clips are linked among themselves
            x.start = max(0.0, t + item["offset"])
            placements.append((x, pick_track(item)))
        P.insert_group(pr, placements)
        ids = [x.id for x, _t in placements]
        self.selected, self.multi = ids[0], ids
        self.commit()

    def lane_menu(self, tr, t, pos):
        m = QMenu(self)
        a = m.addAction("Paste here (Ctrl+V pastes at the playhead)", lambda: self.paste(t, tr))
        a.setEnabled(bool(CLIPBOARD))
        m.addSeparator()
        m.addAction("Move the playhead here", lambda: self.seek(t))
        m.exec(pos)

    def set_mark_in(self):
        self.mark_in = self.engine.t
        if self.mark_out is not None and self.mark_out <= self.mark_in:
            self.mark_out = None
        self.tracks.area.update()

    def set_mark_out(self):
        self.mark_out = self.engine.t
        if self.mark_in is not None and self.mark_in >= self.mark_out:
            self.mark_in = None
        self.tracks.area.update()

    def remove_marked(self):
        if self.mark_in is None or self.mark_out is None:
            self.show_toast("Mark the part to remove first: move the playhead and press I (start) and O (end).")
            return
        P.remove_range(self.project, self.mark_in, self.mark_out)
        self.seek(self.mark_in)
        self.mark_in = self.mark_out = None
        self.commit()

    def link_candidate(self, c):
        """An unlinked clip of the other kind that starts at the same time (to link with)."""
        if c is None or c.link and self.project.linked(c):
            return None
        want = "audio" if c.kind != "audio" else "video"
        for x in self.project.all_clips():
            if x.id != c.id and (x.kind == want or (want == "video" and x.is_visual)) and abs(x.start - c.start) < 0.05 \
                    and not (x.link and self.project.linked(x)):
                return x
        return None

    def toggle_link(self):
        c = self.selected_clip()
        if c is None:
            return
        others = self.project.linked(c)
        if others:
            for x in [c] + others:
                x.link = None
        else:
            x = self.link_candidate(c)
            if x is None:
                return
            c.link = x.link = P.new_id()
        self.commit()

    def toggle_track(self, tr):
        tr.hidden = not tr.hidden
        self.commit()

    def set_canvas(self, w, h):
        ow, oh = self.project.width, self.project.height
        if (int(w), int(h)) != (ow, oh):
            P.rescale_to_canvas(self.project, ow, oh, int(w), int(h))
        self.project.width, self.project.height = int(w), int(h)
        self._canvas_auto = False
        self.commit()

    # ------------------------------------------------------------ menus
    def clip_menu(self, c, pos, t=None):
        m = QMenu(self)
        m.addAction("Copy (Ctrl+C)", self.copy_selected)
        m.addAction("Cut (Ctrl+X)", self.cut_selected)
        m.addAction("Duplicate (Ctrl+D)", self.duplicate_selected)
        a = m.addAction("Paste at the playhead (Ctrl+V)", lambda: self.paste())
        a.setEnabled(bool(CLIPBOARD))
        m.addSeparator()
        m.addAction("Split at the playhead (S)", self.split_here).setEnabled(c.start < self.engine.t < c.end)
        m.addAction("Delete and close the gap (Delete)", lambda: self.delete_selected(True))
        m.addAction("Delete and leave the gap (Shift+Delete)", lambda: self.delete_selected(False))
        m.addSeparator()
        sm = m.addMenu("Speed")
        for s in (0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 4.0):
            a = sm.addAction(f"{s:g}×", lambda s=s: (P.set_speed(self.project, c, s), self.commit()))
            a.setCheckable(True); a.setChecked(abs(c.speed - s) < 1e-3)
        if c.is_visual:
            tm = m.addMenu("Transition in")
            self._fill_transition_menu(tm, c)
            tm2 = m.addMenu("Transition out")
            self._fill_transition_menu(tm2, c, out=True)
            m.addAction("Fit to canvas", lambda: self.inspector._preset("fit"))
            m.addAction("Fill canvas", lambda: self.inspector._preset("fill"))
        if self.project.linked(c):
            m.addAction("Unlink picture and sound", self.toggle_link)
        elif self.link_candidate(c) is not None:
            m.addAction("Link with the clip above / below", self.toggle_link)
        if c.offline:
            m.addSeparator()
            m.addAction("Find missing files…", self._offer_relink)
        m.addSeparator()
        m.addAction("Show the file in File Explorer", lambda: self._show_file(c.path))
        m.exec(pos)

    def _show_file(self, path):
        import subprocess, sys
        target = os.path.dirname(path) if "%" in path else path
        if sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", os.path.normpath(target)])
        else:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(target)))

    def _fill_transition_menu(self, m, c, out=False):
        tr = self.project.track_of(c)
        m.setToolTipsVisible(True)
        if out:
            ok = tr.paired_next(c) is None
            cur = c.trans_out["type"] if c.trans_out else None
            dur = c.trans_out_dur or 1.0
            setter = lambda k, d=None: (P.set_transition_out(self.project, c, k, d or dur), self.commit())
        else:
            ok = True
            cur = c.trans_in["type"] if c.trans_in else None
            dur = c.trans_dur or 1.0
            setter = lambda k, d=None: (P.set_transition(self.project, c, k, d or dur), self.commit())
        a = m.addAction("None", lambda: setter(None))
        a.setCheckable(True); a.setChecked(cur is None); a.setEnabled(ok)
        for k, label, _x, tip in P.TRANSITIONS:
            a = m.addAction(label, lambda k=k: setter(k))
            a.setToolTip(tip); a.setCheckable(True); a.setChecked(cur == k); a.setEnabled(ok)
        if not ok:
            m.addSeparator()
            m.addAction("(the next clip already blends out of this one)").setEnabled(False)
        return setter, cur

    def transition_menu(self, c, pos, out=False):
        m = QMenu(self)
        tr = self.project.track_of(c)
        if out:
            m.addSection("Transition out (to what's below)")
        elif tr.prev_clip(c) is not None and c.start <= tr.prev_clip(c).end + 0.05:
            m.addSection("Transition from the clip before")
        else:
            m.addSection("Transition in (from what's below)")
        setter, cur = self._fill_transition_menu(m, c, out)
        dm = m.addMenu("Length")
        cur_d = c.trans_out_dur if out else c.trans_dur
        for d in (0.25, 0.5, 1.0, 1.5, 2.0, 3.0):
            a = dm.addAction(f"{d:g} s", lambda d=d: setter(cur or "crossfade", d))
            a.setCheckable(True); a.setChecked(bool(cur) and abs(cur_d - d) < 1e-3)
        m.exec(pos)

    def blend_menu(self, tr, pos):
        m = QMenu(self)
        m.setToolTipsVisible(True)
        for k, label, _f, tip in P.BLEND_MODES:
            a = m.addAction(label, lambda k=k: (setattr(tr, "blend", k), self.commit()))
            a.setToolTip(tip); a.setCheckable(True); a.setChecked(tr.blend == k)
        m.exec(pos)

    def track_menu(self, tr, pos):
        m = QMenu(self)
        m.addAction(("Show" if tr.hidden else "Hide") + " this track" if tr.kind == "video"
                    else ("Unmute" if tr.hidden else "Mute") + " this track", lambda: self.toggle_track(tr))
        m.addAction("Rename…", lambda: self._rename_track(tr))
        a = m.addAction("Remove this track", lambda: (self.project.remove_track(tr), self.commit()))
        a.setEnabled(not tr.clips and len([t for t in self.project.tracks if t.kind == tr.kind]) > 1)
        m.addSeparator()
        m.addAction("Add a video track", lambda: self._add_track("video"))
        m.addAction("Add an audio track", lambda: self._add_track("audio"))
        m.exec(pos)

    def _rename_track(self, tr):
        name, ok = QInputDialog.getText(self, "Rename track", "Name:", text=tr.name)
        if ok and name.strip():
            tr.name = name.strip()
            self.commit()

    def _add_track_menu(self):
        m = QMenu(self)
        m.addAction("Video track", lambda: self._add_track("video")).setEnabled(len(self.project.video_tracks()) < 4)
        m.addAction("Audio track", lambda: self._add_track("audio")).setEnabled(len(self.project.audio_tracks()) < 4)
        m.exec(self.cursor().pos())

    def _add_track(self, kind):
        if self.project.add_track(kind) is None:
            self.show_toast("Up to 4 video and 4 audio tracks.")
        self.commit()

    # ------------------------------------------------------------ misc
    def show_toast(self, text):
        self.toast.setText(text)
        self.toast.adjustSize()
        self.toast.move((self.width() - self.toast.width()) // 2, 60)
        self.toast.show(); self.toast.raise_()
        self._toast_timer.start()

    def pause(self):
        self.engine.pause()

    def shutdown(self):
        self.engine.shutdown()
