"""Photo and video editors."""
from __future__ import annotations

import os
import re
import tempfile
import threading
from pathlib import Path

from PySide6.QtCore import QThread, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QListWidget, QMessageBox,
                               QProgressDialog, QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget)

from . import icons, theme
from .canvas import ImageCanvas
from .edit_panels import (PANEL_CSS, AdjustPanel, FilterPanel, SliderRow, TransformPanel, auto_enhance, section)
from .editing import (PROGRESS_RE, EditState, apply_geometry, build_export_cmd, render, save_photo)
from .thumbs import load_image, pil_to_qimage, qimage_to_pil
from .utils import ensure_backup, fmt_time, popen_hidden, safe_unique_path
from .settings import settings
from .video_player import FrameProcessor, VideoView

TOPBAR_CSS = ("QFrame{background:@panel;} QPushButton{background:@surface;color:@text;border:1px solid @border;"
              "border-radius:5px;padding:6px 12px;} QPushButton:hover{background:@surface_hover;}"
              "QPushButton:disabled{color:@disabled;} QPushButton#primary{background:@accent;border-color:@accent_border;color:white;}"
              "QPushButton#primary:hover{background:@accent_hover;} QPushButton:checked{background:@accent;color:white;}"
              "QLabel{color:@text;}")

SIDE_TABS_CSS = (PANEL_CSS + "QTabWidget::pane{border:none;background:@panel;}"
                 "QTabBar::tab{background:@panel;color:@dim;padding:8px 7px;border:none;}"
                 "QTabBar::tab:selected{color:@text;border-bottom:2px solid @accent_border;}"
                 "QScrollArea{border:none;background:@panel;} QScrollArea>QWidget>QWidget{background:@panel;}")


class FnThread(QThread):
    done = Signal(object)   # exception or None

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def run(self):
        try:
            self.fn()
            self.done.emit(None)
        except Exception as e:
            self.done.emit(e)


def _geo_key(st: EditState):
    return (st.rot90 % 4, st.flip_h, st.flip_v, round(st.straighten, 4), st.rotate_fill)


class EditorBase(QWidget):
    IS_VIDEO = False
    closed = Signal()
    saved = Signal(str, bool)       # path, is_new_file
    TRANSFORM_TAB = "Transform"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.path: str | None = None
        self.st = EditState()
        self.history: list[EditState] = []
        self.hpos = -1
        self._busy = None

        self.top = QFrame()
        theme.style(self.top, TOPBAR_CSS)
        tl = QHBoxLayout(self.top)
        tl.setContentsMargins(8, 6, 8, 6)
        self.btn_cancel = QPushButton("Close")
        icons.set_icon(self.btn_cancel, "close", 18)
        self.btn_cancel.setToolTip("Close the editor without saving and go back to the gallery (Esc)")
        self.btn_cancel.clicked.connect(self.request_close)
        self.lbl_title = QLabel()
        self.btn_undo = QPushButton("Undo"); self.btn_undo.clicked.connect(self.undo)
        icons.set_icon(self.btn_undo, "undo", 18)
        self.btn_undo.setToolTip("Undo the last change (Ctrl+Z)")
        self.btn_redo = QPushButton("Redo"); self.btn_redo.clicked.connect(self.redo)
        icons.set_icon(self.btn_redo, "redo", 18)
        self.btn_redo.setToolTip("Redo the change you just undid (Ctrl+Y)")
        self.btn_reset = QPushButton("Reset all"); self.btn_reset.clicked.connect(self.reset_all)
        self.btn_reset.setToolTip("Remove every edit and start again from the original (you can still Undo)")
        self.btn_compare = QPushButton("Compare")
        icons.set_icon(self.btn_compare, "compare", 18)
        self.btn_compare.setToolTip("Press and hold to see the original for comparison (or hold the \\ key)")
        self.btn_compare.pressed.connect(lambda: self.show_original(True))
        self.btn_compare.released.connect(lambda: self.show_original(False))
        self.btn_copy = QPushButton("Save as copy"); self.btn_copy.clicked.connect(lambda: self.save(copy=True))
        self.btn_copy.setToolTip("Save the edited version as a new file next to the original. The original is not changed.")
        self.btn_save = QPushButton("Save"); self.btn_save.setObjectName("primary")
        icons.set_icon(self.btn_save, "save", 18, "slider_handle")
        self.btn_save.setToolTip("Save over this file (Ctrl+S). The untouched original is kept,\n"
                                 "so you can use \"Revert to original\" later.")
        self.btn_save.clicked.connect(lambda: self.save(copy=False))
        tl.addWidget(self.btn_cancel); tl.addSpacing(12); tl.addWidget(self.lbl_title, 1)
        for b in (self.btn_undo, self.btn_redo, self.btn_reset, self.btn_compare, self.btn_copy, self.btn_save):
            tl.addWidget(b)

        self.tabs = QTabWidget()
        theme.style(self.tabs, SIDE_TABS_CSS)
        self.tabs.setFixedWidth(372)
        self.tabs.tabBar().setExpanding(False)
        self.tabs.currentChanged.connect(self._tab_changed)

        self.transform = TransformPanel(lambda: self.st, video=self.IS_VIDEO)
        self.adjust = AdjustPanel(lambda: self.st)
        self.filters = FilterPanel(lambda: self.st)
        for p in (self.transform, self.adjust, self.filters):
            p.changed.connect(self.on_state_changed)
            p.committed.connect(self.commit)
        self.transform.aspectChosen.connect(self._aspect)
        self.transform.frameRequested.connect(self._frame_request)
        self._geo_prev = None
        self.adjust.autoRequested.connect(self._auto)

        self._commit_timer = QTimer(self, singleShot=True, interval=500)
        self._commit_timer.timeout.connect(self.commit)
        QShortcut(QKeySequence.Undo, self, self.undo)
        QShortcut(QKeySequence.Redo, self, self.redo)
        QShortcut(QKeySequence("Ctrl+Shift+Z"), self, self.redo)
        QShortcut(QKeySequence.Save, self, lambda: self.save(copy=False))

    def _keep_thread(self, th):
        """Hold a reference until the thread has fully finished (avoids 'QThread destroyed' crashes)."""
        self._threads = getattr(self, "_threads", [])
        self._threads.append(th)
        th.finished.connect(lambda t=th: self._threads.remove(t) if t in self._threads else None)

    def add_tab(self, widget, name):
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setWidget(widget)
        self.tabs.addTab(sa, name)

    def tab_name(self):
        return self.tabs.tabText(self.tabs.currentIndex())

    def crop_mode(self) -> bool:
        return self.tab_name() == self.TRANSFORM_TAB

    # ---------------------------------------------------------- history
    def reset_history(self):
        self._geo_prev = _geo_key(self.st)
        self.history = [self.st.clone()]
        self.hpos = 0
        self._update_history_buttons()

    def commit(self):
        if self.hpos >= 0 and self.history[self.hpos] == self.st:
            return
        self.history = self.history[: self.hpos + 1] + [self.st.clone()]
        self.hpos = len(self.history) - 1
        self._update_history_buttons()

    def _restore(self, st: EditState):
        self.st = st.clone()
        self._geo_prev = _geo_key(self.st)
        self.sync_panels()
        self.on_state_changed()
        self._update_history_buttons()

    def undo(self):
        self.commit()
        if self.hpos > 0:
            self.hpos -= 1
            self._restore(self.history[self.hpos])

    def redo(self):
        if self.hpos < len(self.history) - 1:
            self.hpos += 1
            self._restore(self.history[self.hpos])

    def reset_all(self):
        base = self.initial_state()
        self.st = base
        self._geo_prev = _geo_key(self.st)
        self.sync_panels()
        self.on_state_changed()
        self.commit()

    def initial_state(self) -> EditState:
        return EditState()

    def _update_history_buttons(self):
        self.btn_undo.setEnabled(self.hpos > 0)
        self.btn_redo.setEnabled(self.hpos < len(self.history) - 1)

    def is_dirty(self) -> bool:
        return self.st != self.initial_state()

    def sync_panels(self):
        self.transform.sync()
        self.adjust.sync()
        self.filters.sync()

    # ---------------------------------------------------------- geometry bookkeeping
    def geometry_source_size(self):
        src = self.geometry_source()
        return src.size if src is not None else None

    def _guard_geometry(self):
        """Rotation changes the size of the picture the crop frame sits on. Keep the frame's
        real size and position, so rotating doesn't make the crop jump around."""
        new_key = _geo_key(self.st)
        old_key, self._geo_prev = self._geo_prev, new_key
        if old_key is None or old_key == new_key or old_key[0] != new_key[0]:
            return
        size = self.geometry_source_size()
        if not size:
            return
        from .editing import geometry_size
        w, h = size
        old = self.st.clone()
        old.rot90, old.flip_h, old.flip_v, old.straighten, old.rotate_fill = old_key
        W0, H0 = geometry_size(w, h, old, skip_crop=True)
        W1, H1 = geometry_size(w, h, self.st, skip_crop=True)
        entering_free = old_key[4] == "zoom" and new_key[4] != "zoom"
        if entering_free and self.st.crop == (0.0, 0.0, 1.0, 1.0):
            self._set_frame("orig")
            return
        x, y, cw, ch = self.st.crop
        cx, cy = (x + cw / 2) * W0 - W0 / 2, (y + ch / 2) * H0 - H0 / 2
        pw, ph = cw * W0, ch * H0
        f = min(1.0, W1 / pw, H1 / ph)            # shrink proportionally if it no longer fits
        pw, ph = pw * f, ph * f
        ncw, nch = pw / W1, ph / H1
        nx = min(max(0.0, (cx + W1 / 2) / W1 - ncw / 2), 1 - ncw)
        ny = min(max(0.0, (cy + H1 / 2) / H1 - nch / 2), 1 - nch)
        self.st.crop = (nx, ny, ncw, nch)

    def _set_frame(self, which: str):
        """Free rotation: frame = original picture size (centred) or the whole rotated picture."""
        size = self.geometry_source_size()
        if which == "full" or not size:
            self.st.crop = (0.0, 0.0, 1.0, 1.0)
        else:
            from .editing import geometry_size
            w, h = size
            plain = self.st.clone(); plain.straighten = 0.0
            W0, H0 = geometry_size(w, h, plain, skip_crop=True)
            W1, H1 = geometry_size(w, h, self.st, skip_crop=True)
            cw, ch = min(1.0, W0 / W1), min(1.0, H0 / H1)
            self.st.crop = ((1 - cw) / 2, (1 - ch) / 2, cw, ch)
        self.st.crop_aspect = None
        self.transform.aspect_group.button(0).setChecked(True)
        self.canvas().crop_aspect = None

    def _frame_request(self, which: str):
        self._set_frame(which)
        self.on_state_changed()
        self.commit()

    # rotate by dragging outside the crop corners
    def _connect_canvas(self, cv):
        cv.rotate_enabled = True
        cv.rotateStarted.connect(self._rot_start)
        cv.rotateDragged.connect(self._rot_drag)
        cv.rotateFinished.connect(self._rot_end)

    def _rot_start(self):
        self._rot_base = self.st.straighten

    def _rot_drag(self, delta: float, snap: bool):
        a = getattr(self, "_rot_base", 0.0) + delta
        if self.st.rotate_fill == "zoom":
            a = max(-45.0, min(45.0, a))
        else:
            a = (a + 180.0) % 360.0 - 180.0
        if snap:
            a = round(a / 15.0) * 15.0
        elif abs(a) < 0.6:
            a = 0.0                                  # gentle snap back to level
        self.st.straighten = round(a, 1)
        self.transform.straighten.set_value(round(self.st.straighten * 10))
        self.canvas().overlay_text = f"{self.st.straighten:+.1f}°"
        self.on_state_changed()

    def _rot_end(self):
        self.canvas().overlay_text = ""
        self.canvas().update()
        self.commit()

    # ---------------------------------------------------------- hooks
    def on_state_changed(self):
        self._guard_geometry()
        self.refresh_preview()

    def refresh_preview(self):
        raise NotImplementedError

    def show_original(self, on: bool):
        raise NotImplementedError

    def save(self, copy: bool):
        raise NotImplementedError

    def geometry_source(self):
        """PIL image used for aspect/auto/filter thumbnails (before edits)."""
        raise NotImplementedError

    def canvas(self) -> ImageCanvas:
        raise NotImplementedError

    def _tab_changed(self, _i):
        cv = self.canvas()
        cv.crop_mode = self.crop_mode()
        cv.crop = self.st.crop
        cv.crop_aspect = self.st.crop_aspect
        if self.tab_name() == "Filters":
            src = self.geometry_source()
            if src is not None:
                st = self.st.clone()
                st.filter_name = "Original"
                self.filters.set_source(render(src, st))
        self.on_state_changed()

    def _aspect(self, val):
        cv = self.canvas()
        if val == "orig":
            src = self.geometry_source()
            if src is not None:
                g = apply_geometry(src, self.st, skip_crop=True)
                val = g.width / g.height
            else:
                val = None
        self.st.crop_aspect = val
        if val is None:
            cv.crop_aspect = None
            if self.st.crop == (0.0, 0.0, 1.0, 1.0):
                cv.crop = self.st.crop
            cv.update()
            return
        cv.set_crop_aspect(val)
        self.st.crop = tuple(cv.crop)
        self.commit()

    def _on_crop_changed(self, crop):
        self.st.crop = tuple(float(v) for v in crop)
        self._commit_timer.start()

    def _auto(self):
        src = self.geometry_source()
        if src is None:
            return
        vals = auto_enhance(src)
        for k, v in vals.items():
            self.st.adj[k] = v
        self.adjust.sync()
        self.on_state_changed()
        self.commit()

    def request_close(self):
        if self.is_dirty():
            r = QMessageBox.question(self, "Discard changes?", "You have unsaved edits. Discard them?",
                                     QMessageBox.Discard | QMessageBox.Cancel)
            if r != QMessageBox.Discard:
                return
        self.teardown()
        self.closed.emit()

    def teardown(self):
        pass

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key_Escape:
            self.request_close()
        elif ev.key() == Qt.Key_Backslash:
            if not ev.isAutoRepeat():
                self.show_original(True)
        else:
            super().keyPressEvent(ev)

    def keyReleaseEvent(self, ev):
        if ev.key() == Qt.Key_Backslash and not ev.isAutoRepeat():
            self.show_original(False)
        else:
            super().keyReleaseEvent(ev)


# =====================================================================================
class PhotoEditor(EditorBase):
    PROXY = 1800

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cv = ImageCanvas()
        self.cv.checker = True
        self.cv.setToolTip("Preview of your edits.\nOn the Transform tab: drag the frame's corners or edges to crop, "
                           "drag inside it to move it,\nor drag just outside a corner to rotate.")
        self.cv.cropChanged.connect(self._on_crop_changed)
        self._connect_canvas(self.cv)
        self.proxy = None
        self.proxy_scale = 1.0
        self.full_size = (0, 0)
        self._showing_original = False
        self.add_tab(self.transform, "Transform")
        self.add_tab(self.adjust, "Adjust")
        self.add_tab(self.filters, "Filters")
        self.worker = FrameProcessor(self._render_job)
        self.worker.processed.connect(self._rendered)
        self.worker.start()
        self._job_state = None
        self._lock = threading.Lock()

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self.cv, 1)
        body.addWidget(self.tabs)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.top)
        lay.addLayout(body, 1)
        self.tabs.setCurrentIndex(1)

    def canvas(self):
        return self.cv

    def open(self, path: str):
        self.path = path
        self.lbl_title.setText(f"Editing  {Path(path).name}")
        from PIL import Image
        with Image.open(path) as raw:
            self.full_size = raw.size
        self.proxy = load_image(path, max_side=self.PROXY)
        self.proxy_scale = max(self.proxy.size) / max(1, max(self.full_size))
        self.st = EditState()
        self.sync_panels()
        self.reset_history()
        self.cv.setImage(pil_to_qimage(self.proxy))
        self._tab_changed(self.tabs.currentIndex())

    def geometry_source(self):
        return self.proxy

    def _render_job(self, _img):
        with self._lock:
            st, crop_mode = self._job_state
        out = render(self.proxy, st, skip_crop=crop_mode, sharpen_scale=self.proxy_scale)
        return pil_to_qimage(out)

    def refresh_preview(self):
        if self.proxy is None or self._showing_original:
            return
        with self._lock:
            self._job_state = (self.st.clone(), self.crop_mode())
        self.worker.submit(None, 0)
        self.cv.crop = self.st.crop

    def _rendered(self, img, _t):
        if not self._showing_original:
            self.cv.setImage(img, keep_view=True)

    def show_original(self, on: bool):
        self._showing_original = on
        if on and self.proxy is not None:
            self.cv.crop_mode = False
            self.cv.setImage(pil_to_qimage(self.proxy), keep_view=True)
        else:
            self.cv.crop_mode = self.crop_mode()
            self.refresh_preview()

    def save(self, copy: bool):
        if self.path is None:
            return
        self.commit()
        src = Path(self.path)
        from .editing import free_rotate
        ext = src.suffix
        if (self.st.rotate_fill == "transparent" and free_rotate(self.st)
                and ext.lower() not in (".png", ".webp", ".tif", ".tiff")):
            # JPG/BMP can't hold transparency: save a PNG copy and leave the original alone
            copy, ext = True, ".png"
        if copy:
            out = safe_unique_path(src.with_name(f"{src.stem}_edited{ext}"))
        else:
            out = src
        st = self.st.clone()
        tmp = out.with_name(f".{out.stem}.saving{out.suffix}")

        def job():
            save_photo(str(src), st, str(tmp))
            if not copy:
                ensure_backup(src)
            os.replace(tmp, out)

        dlg = QProgressDialog("Saving full-resolution photo…", None, 0, 0, self)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(200)
        th = FnThread(job)
        self._keep_thread(th)

        def done(err):
            dlg.close()
            if err:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
                QMessageBox.critical(self, "Save failed", str(err))
                return
            self.teardown()
            self.saved.emit(str(out), copy)
        th.done.connect(done)
        th.start()
        dlg.show()

    def teardown(self):
        self.proxy = None
        self.cv.setImage(None)

    def shutdown(self):
        self.worker.stop()


# =====================================================================================
def export_error_text(rc: int, err: str) -> str:
    low = (err or "").lower()
    if rc == -1 and ("4551" in low or "application control" in low or "blocked" in low or "winerror 5" in low):
        return ("Windows blocked the video encoder (ffmpeg.exe), probably Smart App Control.\n\n"
                "Viewing, scrubbing and editing still work, but saving edited videos and GIFs "
                "needs ffmpeg.exe.\n\nDetails: " + err.strip()[-400:])
    if rc == -1:
        return "Couldn't start the video encoder (ffmpeg.exe):\n\n" + err.strip()[-600:]
    msg = err.strip().splitlines()[-6:] if err else []
    return "ffmpeg reported an error:\n\n" + "\n".join(msg)


class ExportThread(QThread):
    progress = Signal(float)
    done = Signal(int, str)

    def __init__(self, args, cwd, total):
        super().__init__()
        self.args, self.cwd, self.total = args, cwd, max(0.01, total)
        self.proc = None
        self._cancel = False

    def cancel(self):
        self._cancel = True
        if self.proc and self.proc.poll() is None:
            self.proc.kill()

    def run(self):
        import subprocess
        errf = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
        try:
            self.proc = popen_hidden(self.args, cwd=self.cwd, stdout=subprocess.PIPE, stderr=errf,
                                     stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace")
            for line in self.proc.stdout:
                m = PROGRESS_RE.match(line.strip())
                if m:
                    self.progress.emit(min(1.0, int(m.group(1)) / 1e6 / self.total))
            rc = self.proc.wait()
        except Exception as e:
            self.done.emit(-1, str(e))
            return
        errf.seek(0)
        err = errf.read()[-3000:]
        self.done.emit(-2 if self._cancel else rc, err)


class VideoEditor(EditorBase):
    IS_VIDEO = True
    advancedRequested = Signal()
    exportRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.view = VideoView(show_capture=True, show_fullscreen=False)
        self.view.timeline.trim_enabled = True
        self.view.timeline.trimChanged.connect(self._trim_changed)
        self.view.captureRequested.connect(self._capture)
        self.view.btn_loop.blockSignals(True)
        self.view.btn_loop.setChecked(True)
        self.view.btn_loop.blockSignals(False)
        self.view.loop = True
        self.view.btn_loop.toggled.disconnect()
        self.view.btn_loop.toggled.connect(lambda on: setattr(self.view, "loop", on))
        self.view.speed.hide()          # speed is an edit here (Trim tab), not a playback setting
        self.view.canvas.cropChanged.connect(self._on_crop_changed)
        self.view.canvas.checker = True           # transparent corners show as a checkerboard
        self._connect_canvas(self.view.canvas)
        self.btn_advanced = QPushButton("Advanced")
        icons.set_icon(self.btn_advanced, "advanced", 18)
        self.btn_advanced.setToolTip("Switch to the advanced editor: tracks for video and sound, transitions, titles\n"
                                     "and overlays, speed changes, blend modes and more. Your edits so far come along.")
        self.btn_advanced.clicked.connect(self.advancedRequested)
        self.top.layout().insertWidget(3, self.btn_advanced)
        self._snap = (EditState(), False)
        self._snap_lock = threading.Lock()
        self._showing_original = False

        # --- Trim & speed tab
        trim = QWidget()
        tl = QVBoxLayout(trim)
        tl.setContentsMargins(10, 6, 10, 6)
        tl.addWidget(section("What the handles do"))
        mrow = QHBoxLayout()
        self.btn_mode_trim = QPushButton("Keep a part")
        self.btn_mode_trim.setToolTip("Trim: the yellow handles mark the part you KEEP; everything outside is removed")
        self.btn_mode_cut = QPushButton("Remove parts")
        icons.set_icon(self.btn_mode_cut, "scissors", 18)
        self.btn_mode_cut.setToolTip("Cut out: the red handles mark a part to REMOVE. You can remove as many parts as you like;\n"
                                     "the rest of the video is joined together.")
        for b in (self.btn_mode_trim, self.btn_mode_cut):
            b.setCheckable(True)
            b.setAutoExclusive(True)
            mrow.addWidget(b)
        self.btn_mode_trim.setChecked(True)
        self.btn_mode_trim.clicked.connect(lambda: self._set_mode("trim"))
        self.btn_mode_cut.clicked.connect(lambda: self._set_mode("cut"))
        tl.addLayout(mrow)

        # trim (keep) controls
        self.trim_box = QWidget()
        tb = QVBoxLayout(self.trim_box); tb.setContentsMargins(0, 0, 0, 0)
        tb.addWidget(section("Trim"))
        self.lbl_trim = QLabel()
        tb.addWidget(self.lbl_trim)
        row = QHBoxLayout()
        b_in = QPushButton("Set start ⟦  (I)"); b_in.clicked.connect(self.set_in_here)
        b_in.setToolTip("Cut everything before the current playhead position (I)")
        b_out = QPushButton("Set end ⟧  (O)"); b_out.clicked.connect(self.set_out_here)
        b_out.setToolTip("Cut everything after the current playhead position (O)")
        row.addWidget(b_in); row.addWidget(b_out)
        tb.addLayout(row)
        b_tr = QPushButton("Reset trim"); b_tr.clicked.connect(self._reset_trim)
        b_tr.setToolTip("Use the whole video again")
        tb.addWidget(b_tr)
        hint = QLabel("Drag the yellow handles on the timeline to trim. Drag anywhere else to scrub.")
        hint.setWordWrap(True); theme.style(hint, "color:@dim;")
        tb.addWidget(hint)
        tl.addWidget(self.trim_box)

        # cut-out controls
        self.cut_box = QWidget()
        cb = QVBoxLayout(self.cut_box); cb.setContentsMargins(0, 0, 0, 0)
        cb.addWidget(section("Remove parts"))
        self.lbl_sel = QLabel()
        cb.addWidget(self.lbl_sel)
        row = QHBoxLayout()
        b_sa = QPushButton("Set start ⟦  (I)"); b_sa.clicked.connect(self.set_in_here)
        b_sa.setToolTip("Start the red selection at the playhead (I)")
        b_sb = QPushButton("Set end ⟧  (O)"); b_sb.clicked.connect(self.set_out_here)
        b_sb.setToolTip("End the red selection at the playhead (O)")
        row.addWidget(b_sa); row.addWidget(b_sb)
        cb.addLayout(row)
        self.btn_remove = QPushButton("Remove selected part  (Del)")
        icons.set_icon(self.btn_remove, "scissors", 18, "slider_handle")
        self.btn_remove.setObjectName("danger")
        theme.style(self.btn_remove, "QPushButton{background:@danger;border-color:@danger_border;color:white;}"
                                     "QPushButton:hover{background:@danger_hover;}")
        self.btn_remove.setToolTip("Remove the part between the red handles. The video before and after it is joined. (Delete key)")
        self.btn_remove.clicked.connect(self._remove_selection)
        cb.addWidget(self.btn_remove)
        cb.addWidget(QLabel("Removed parts:"))
        self.cut_list = QListWidget()
        self.cut_list.setMaximumHeight(130)
        self.cut_list.setToolTip("Parts that will be left out of the saved video. Double-click one to jump to it.")
        self.cut_list.itemDoubleClicked.connect(self._jump_to_cut)
        cb.addWidget(self.cut_list)
        row = QHBoxLayout()
        b_rs = QPushButton("Restore selected"); b_rs.clicked.connect(self._restore_cut)
        b_rs.setToolTip("Put the selected removed part back into the video")
        b_ra = QPushButton("Restore all"); b_ra.clicked.connect(self._restore_all_cuts)
        b_ra.setToolTip("Put every removed part back")
        row.addWidget(b_rs); row.addWidget(b_ra)
        cb.addLayout(row)
        hint2 = QLabel("Drag the red handles over a part you don't want, then press Remove. Repeat for as many "
                       "parts as you like. Removed parts close up on the timeline; drag the cyan handles at a "
                       "join to bring some of it back, or to remove a little more.")
        hint2.setWordWrap(True); theme.style(hint2, "color:@dim;")
        cb.addWidget(hint2)
        tl.addWidget(self.cut_box)
        self.cut_box.hide()
        self.view.timeline.selectionChanged.connect(lambda a, b: self._update_labels())
        self.view.timeline.cutsChanged.connect(self._cuts_dragged)
        self.view.timeline.cutsEdited.connect(self.commit)
        tl.addWidget(section("Speed"))
        self.speed = QComboBox()
        for s in (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0, 4.0):
            self.speed.addItem(f"{s:g}×", s)
        self.speed.setCurrentIndex(3)
        self.speed.setToolTip("Speed of the saved video. Below 1× is slow motion, above 1× is fast forward.\n"
                              "The sound keeps its normal pitch.")
        self.speed.currentIndexChanged.connect(self._speed_changed)
        tl.addWidget(self.speed)
        self.lbl_outdur = QLabel()
        theme.style(self.lbl_outdur, "color:@accent_text;")
        tl.addWidget(self.lbl_outdur)
        tl.addStretch(1)

        # --- Audio tab
        audio = QWidget()
        al = QVBoxLayout(audio)
        al.setContentsMargins(10, 6, 10, 6)
        al.addWidget(section("Audio"))
        self.chk_mute = QCheckBox("Remove sound")
        self.chk_mute.setToolTip("Save the video without any audio")
        self.chk_mute.toggled.connect(self._mute)
        al.addWidget(self.chk_mute)
        self.vol = SliderRow("Volume", 0, 200, 100, fmt=lambda v: f"{v}%",
                             tip="Volume of the saved video. 100% is unchanged, 200% is twice as loud.")
        self.vol.changed.connect(self._volume)
        self.vol.committed.connect(self.commit)
        al.addWidget(self.vol)
        self.lbl_noaudio = QLabel("This video has no audio track.")
        theme.style(self.lbl_noaudio, "color:@dim;")
        al.addWidget(self.lbl_noaudio)
        al.addStretch(1)

        # --- Export tab
        exp = QWidget()
        el = QVBoxLayout(exp)
        el.setContentsMargins(10, 6, 10, 6)
        more = QLabel("“Save” and “Save as copy” make an MP4 in high quality. For other formats (GIF, WebM or MOV "
                      "with transparency), smaller sizes and presets for YouTube, TikTok and Instagram, use the "
                      "Export tab.")
        more.setWordWrap(True)
        el.addWidget(section("Saving"))
        el.addWidget(more)
        b_exp = QPushButton("Open the Export tab")
        icons.set_icon(b_exp, "export", 16)
        b_exp.setToolTip("More formats, sizes, presets and an export queue")
        b_exp.clicked.connect(self.exportRequested)
        el.addWidget(b_exp)
        self.fmt = QComboBox()
        self.fmt.addItem("MP4 video (H.264)", "mp4")
        self.fmt.addItem("Animated GIF", "gif")
        self.fmt.setToolTip("MP4 keeps sound and full quality. A GIF is a silent looping animation,\n"
                            "handy for sharing short clips. A GIF is always saved as a new file.")
        self.fmt.currentIndexChanged.connect(self._fmt_changed)
        self.fmt.hide()
        self.quality = QComboBox()
        for name, crf in (("High", 18), ("Medium", 23), ("Small file", 28)):
            self.quality.addItem(name, crf)
        self.quality.setToolTip("High looks best. Small file is good for sending to others.")
        self.quality.hide()
        self.gif_box = QWidget()
        gl = QVBoxLayout(self.gif_box); gl.setContentsMargins(0, 0, 0, 0)
        gl.addWidget(section("GIF size"))
        self.gif_w = QComboBox()
        for w in (320, 480, 640, 800):
            self.gif_w.addItem(f"{w} px wide", w)
        self.gif_w.setCurrentIndex(1)
        self.gif_w.setToolTip("Width of the GIF. Bigger looks sharper but makes a much larger file.")
        gl.addWidget(self.gif_w)
        self.gif_fps = QComboBox()
        for f in (10, 15, 20, 25):
            self.gif_fps.addItem(f"{f} fps", f)
        self.gif_fps.setCurrentIndex(1)
        self.gif_fps.setToolTip("Frames per second. Higher is smoother but makes a larger file.")
        gl.addWidget(self.gif_fps)
        self.gif_box.hide()
        self.hdr_box = QWidget()
        hl = QVBoxLayout(self.hdr_box); hl.setContentsMargins(0, 0, 0, 0)
        hl.addWidget(section("HDR"))
        self.lbl_hdr = QLabel()
        self.lbl_hdr.setWordWrap(True)
        hl.addWidget(self.lbl_hdr)
        self.hdr_mode = QComboBox()
        self.hdr_mode.addItem("Convert to standard range (SDR)", "sdr")
        self.hdr_mode.addItem("Keep HDR (10-bit HEVC)", "keep")
        self.hdr_mode.setToolTip("SDR: colours are tone-mapped so the video looks right on every screen and app.\n"
                                 "Keep HDR: brightest highlights are preserved for HDR screens; saved as 10-bit HEVC.\n"
                                 "Colour adjustments and filters are not applied when keeping HDR.")
        self.hdr_mode.currentIndexChanged.connect(self._hdr_changed)
        hl.addWidget(self.hdr_mode)
        self.lbl_hdr_note = QLabel("Colour adjustments and filters aren't applied when keeping HDR.")
        self.lbl_hdr_note.setWordWrap(True); theme.style(self.lbl_hdr_note, "color:@warn;")
        hl.addWidget(self.lbl_hdr_note)
        el.addWidget(self.hdr_box)
        self.hdr_box.hide()
        self.color: dict = {}
        el.addWidget(section("Frame"))
        b_cap = QPushButton("📷  Save current frame as photo")
        b_cap.setToolTip("Save the frame under the playhead as a JPG photo, with your edits applied (C)")
        b_cap.clicked.connect(lambda: self._capture(self.view.position()))
        el.addWidget(b_cap)
        note = QLabel("“Save” replaces the video and keeps the original so you can revert. "
                      "“Save as copy” writes a new file next to it.")
        note.setWordWrap(True); theme.style(note, "color:@dim;margin-top:10px;")
        el.addWidget(note)
        el.addStretch(1)

        self.add_tab(trim, "Trim")
        self.add_tab(self.transform, "Transform")
        self.add_tab(self.adjust, "Adjust")
        self.add_tab(self.filters, "Filters")
        self.add_tab(audio, "Audio")
        self.add_tab(exp, "Save")

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self.view, 1)
        body.addWidget(self.tabs)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.top)
        lay.addLayout(body, 1)

    def canvas(self):
        return self.view.canvas

    def initial_state(self):
        return EditState(trim_in=0.0, trim_out=self.view.duration() if self.path else None)

    def open(self, path: str):
        self.path = path
        self.lbl_title.setText(f"Editing  {Path(path).name}")
        self.view.load(path, autoplay=False)
        self.st = self.initial_state()
        self.view.set_play_range((0.0, self.view.duration()))
        self.view.set_frame_filter(self._filter_frame)
        self.lbl_noaudio.setVisible(not self.view.info.get("has_audio"))
        self.speed.blockSignals(True); self.speed.setCurrentIndex(3); self.speed.blockSignals(False)
        self.btn_mode_trim.setChecked(True)
        self._set_mode("trim")
        self.view.timeline.set_selection(self.view.duration() * 0.4, self.view.duration() * 0.6)
        self.sync_panels()
        self.reset_history()
        self.tabs.setCurrentIndex(0)
        self._tab_changed(0)
        self._probe_hdr(path)

    def _probe_hdr(self, path):
        """Ask ffmpeg (in the background) whether this is an HDR video."""
        self.color = {}
        self.hdr_box.hide()
        from .encoders import probe_color
        result = {}

        def job():
            result.update(probe_color(path))
        th = FnThread(job)
        self._keep_thread(th)

        def done(_err):
            if self.path != path:
                return
            self.color = result
            if result.get("hdr"):
                kind = "HDR10 / HDR10+" if result["hdr"] == "pq" else "HLG"
                self.lbl_hdr.setText(f"This is an HDR video ({kind}).")
                self.hdr_mode.blockSignals(True)
                self.hdr_mode.setCurrentIndex(max(0, self.hdr_mode.findData(settings().get("export/hdr"))))
                self.hdr_mode.blockSignals(False)
                self._hdr_changed()
                self.hdr_box.show()
        th.done.connect(done)
        th.start()

    def _hdr_changed(self, *_):
        keep = self.hdr_mode.currentData() == "keep"
        self.lbl_hdr_note.setVisible(keep)
        self.fmt.setItemText(0, "MP4 video (HEVC, HDR)" if keep and self.color.get("hdr") else "MP4 video (H.264)")

    # ---------------------------------------------------------- preview
    def _filter_frame(self, img):
        with self._snap_lock:
            st, crop_mode, orig = self._snap
        if orig or (not st.has_geometry() and not st.has_color() and not st.adj.get("sharpness")):
            return img
        m = settings().preview_max_side()           # keep live preview fast; export is full resolution
        if max(img.width(), img.height()) > m:
            img = img.scaled(m, m, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        im = qimage_to_pil(img)
        return pil_to_qimage(render(im, st, skip_crop=crop_mode, fast=True,
                                    sharpen_scale=im.width / max(1, self.view.info.get("width") or im.width)))

    def refresh_preview(self):
        with self._snap_lock:
            self._snap = (self.st.clone(), self.crop_mode(), self._showing_original)
        self.view.canvas.crop = self.st.crop
        self.view.refresh_frame()
        self._update_labels()

    def show_original(self, on: bool):
        self._showing_original = on
        self.view.canvas.crop_mode = (not on) and self.crop_mode()
        self.on_state_changed()

    def geometry_source_size(self):
        f = self.view.raw_frame
        return (f.width(), f.height()) if f is not None else None

    def geometry_source(self):
        if self.view.raw_frame is None:
            return None
        return qimage_to_pil(self.view.raw_frame)

    def sync_panels(self):
        super().sync_panels()
        d = self.view.duration()
        out = self.st.trim_out if self.st.trim_out is not None else d
        self.view.timeline.set_trim(self.st.trim_in, out)
        self.view.set_play_range((self.st.trim_in, out))
        idx = self.speed.findData(self.st.speed)
        self.speed.blockSignals(True); self.speed.setCurrentIndex(max(0, idx)); self.speed.blockSignals(False)
        self.view.player.setPlaybackRate(self.st.speed)
        self.chk_mute.blockSignals(True); self.chk_mute.setChecked(self.st.mute); self.chk_mute.blockSignals(False)
        self.vol.set_value(self.st.volume)
        self._apply_audio_preview()
        self._apply_cuts()

    def _update_labels(self):
        from .editing import output_duration
        d = self.view.duration()
        a = self.st.trim_in
        b = self.st.trim_out if self.st.trim_out is not None else d
        self.lbl_trim.setText(f"Start {fmt_time(a, True)}   ·   End {fmt_time(b, True)}   ·   Length {fmt_time(b - a, True)}")
        tlw = self.view.timeline
        self.lbl_sel.setText(f"Selected: {fmt_time(tlw.sel_a, True)} – {fmt_time(tlw.sel_b, True)}"
                             f"  ({max(0.0, tlw.sel_b - tlw.sel_a):.1f} s)")
        n = len(self.st.cuts)
        extra = f"  ·  {n} part{'s' if n != 1 else ''} removed" if n else ""
        self.lbl_outdur.setText(f"Output length: {fmt_time(output_duration(self.st, d or 0.0), True)}{extra}")

    # ---------------------------------------------------------- trim / speed / audio
    def _trim_changed(self, a, b):
        self.st.trim_in, self.st.trim_out = a, b
        self.view.set_play_range((a, b))
        pos = self.view.position()
        if not self.view.timeline._drag and not (a <= pos <= b):
            self.view.seek(a)
        self._update_labels()
        self._commit_timer.start()

    # ---------------------------------------------------------- cut-out mode
    def _set_mode(self, mode: str):
        self.view.timeline.set_mode(mode)
        self.trim_box.setVisible(mode == "trim")
        self.cut_box.setVisible(mode == "cut")
        self._update_labels()

    def _remove_selection(self):
        tlw = self.view.timeline
        a, b = tlw.sel_a, tlw.sel_b
        if b - a < 0.05:
            return
        cuts = sorted(self.st.cuts + [(a, b)])
        merged = []
        for s, e in cuts:                       # merge overlapping / touching parts
            if merged and s <= merged[-1][1] + 0.01:
                merged[-1] = (merged[-1][0], max(merged[-1][1], e))
            else:
                merged.append((s, e))
        self.st.cuts = merged
        self._apply_cuts()
        # move the selection just after the removed part, ready for the next one
        span = min(b - a, max(0.2, tlw.trim_out - b))
        if b + 0.2 < tlw.trim_out:
            tlw.set_selection(b + min(0.5, (tlw.trim_out - b) / 4), min(tlw.trim_out, b + min(0.5, (tlw.trim_out - b) / 4) + span))
        self.view.seek(min(b, tlw.trim_out))
        self._update_labels()
        self.commit()

    def _apply_cuts(self):
        self.view.timeline.set_cuts(self.st.cuts)
        self.view.skip_ranges = list(self.st.cuts)
        self.cut_list.clear()
        for s, e in self.st.cuts:
            self.cut_list.addItem(f"{fmt_time(s, True)}  –  {fmt_time(e, True)}    ({e - s:.1f} s)")
        self._update_labels()

    def _cuts_dragged(self, cuts):
        self.st.cuts = [tuple(c) for c in cuts]
        self.view.skip_ranges = list(self.st.cuts)
        self.cut_list.clear()
        for s, e in self.st.cuts:
            self.cut_list.addItem(f"{fmt_time(s, True)}  –  {fmt_time(e, True)}    ({e - s:.1f} s)")
        self._update_labels()

    def _restore_cut(self):
        row = self.cut_list.currentRow()
        if 0 <= row < len(self.st.cuts):
            del self.st.cuts[row]
            self._apply_cuts()
            self.commit()

    def _restore_all_cuts(self):
        if self.st.cuts:
            self.st.cuts = []
            self._apply_cuts()
            self.commit()

    def _jump_to_cut(self, item):
        row = self.cut_list.row(item)
        if 0 <= row < len(self.st.cuts):
            s, e = self.st.cuts[row]
            self.view.timeline.set_selection(s, e)
            self.view.pause()
            self.view.seek(max(0.0, s - 1.0))
            self._update_labels()

    def set_in_here(self):
        if self.view.timeline.mode == "cut":
            tlw, t = self.view.timeline, self.view.position()
            if t < tlw.sel_b - 0.1:
                tlw.set_selection(t, tlw.sel_b)
            self._update_labels()
            return
        t = self.view.position()
        b = self.st.trim_out if self.st.trim_out is not None else self.view.duration()
        if t < b - 0.1:
            self.view.timeline.set_trim(t, b)
            self._trim_changed(t, b)

    def set_out_here(self):
        if self.view.timeline.mode == "cut":
            tlw, t = self.view.timeline, self.view.position()
            if t > tlw.sel_a + 0.1:
                tlw.set_selection(tlw.sel_a, t)
            self._update_labels()
            return
        t = self.view.position()
        if t > self.st.trim_in + 0.1:
            self.view.timeline.set_trim(self.st.trim_in, t)
            self._trim_changed(self.st.trim_in, t)

    def _reset_trim(self):
        d = self.view.duration()
        self.view.timeline.set_trim(0.0, d)
        self._trim_changed(0.0, d)

    def _speed_changed(self, _i):
        self.st.speed = self.speed.currentData()
        self.view.player.setPlaybackRate(self.st.speed)
        self._update_labels()
        self.commit()

    def _mute(self, on):
        self.st.mute = on
        self._apply_audio_preview()
        self.commit()

    def _volume(self, v):
        self.st.volume = v
        self._apply_audio_preview()

    def _apply_audio_preview(self):
        self.view.audio.setMuted(self.st.mute or self.view.btn_mute.isChecked())
        base = self.view.vol.value() / 100
        self.view.audio.setVolume(min(1.0, base * self.st.volume / 100))

    def _fmt_changed(self, _i):
        gif = self.fmt.currentData() == "gif"
        self.gif_box.setVisible(gif)
        self.quality.setEnabled(not gif)
        self.btn_save.setEnabled(not gif and self._can_replace())

    def _can_replace(self):
        return self.path is not None and Path(self.path).suffix.lower() in (".mp4", ".mov", ".m4v", ".mkv")

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key_Delete and self.view.timeline.mode == "cut":
            self._remove_selection()
        elif ev.key() == Qt.Key_I:
            self.set_in_here()
        elif ev.key() == Qt.Key_O:
            self.set_out_here()
        else:
            super().keyPressEvent(ev)

    # ---------------------------------------------------------- capture & export
    def _capture(self, t: float):
        try:
            st = self.st.clone()
            frame = self.view.capture_image()
            if frame is None:
                raise RuntimeError("No video frame is showing yet.")
            im = render(qimage_to_pil(frame), st)
            src = Path(self.path)
            ms = int(t * 1000)
            out = safe_unique_path(src.with_name(f"{src.stem}_frame_{ms // 60000:02d}m{ms // 1000 % 60:02d}s{ms % 1000:03d}.jpg"))
            im.convert("RGB").save(out, quality=95)
            self.frameSaved.emit(str(out))
        except Exception as e:
            QMessageBox.warning(self, "Capture failed", str(e))

    frameSaved = Signal(str)

    def save(self, copy: bool):
        if self.path is None:
            return
        self.commit()
        fmt = self.fmt.currentData()
        if not copy and (fmt == "gif" or not self._can_replace()):
            copy = True
        if not copy and self.st.is_identity_video(self.view.duration()):
            QMessageBox.information(self, "Nothing to save", "You haven't made any changes yet.")
            return
        from .editing import kept_segments
        if not kept_segments(self.st, self.view.duration()):
            QMessageBox.information(self, "Nothing left", "Every part of the video has been removed.")
            return
        src = Path(self.path)
        if fmt == "gif":
            out = safe_unique_path(src.with_name(f"{src.stem}.gif"))
        elif copy:
            ext = src.suffix if self._can_replace() else ".mp4"
            out = safe_unique_path(src.with_name(f"{src.stem}_edited{ext}"))
        else:
            out = src
        tmp = out.with_name(f".{out.stem}.exporting{out.suffix}")
        keep_hdr = bool(self.color.get("hdr")) and self.hdr_mode.currentData() == "keep" and fmt == "mp4"
        from PySide6.QtWidgets import QApplication
        from . import encoders
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            enc = encoders.choose(hevc=keep_hdr)       # first time: quick test of the GPU encoders
        finally:
            QApplication.restoreOverrideCursor()
        self.view.pause()
        self._export(src, out, tmp, copy, fmt, enc, keep_hdr, settings().get("export/hw_decode"), retry_note="")

    def _export(self, src, out, tmp, copy, fmt, enc, keep_hdr, hw_decode, retry_note):
        from . import encoders
        workdir = tempfile.mkdtemp(prefix="dgallery_")
        try:
            args, total = build_export_cmd(str(src), str(tmp), self.st.clone(), self.view.info, workdir, fmt=fmt,
                                           gif_width=self.gif_w.currentData(), gif_fps=self.gif_fps.currentData(),
                                           crf=self.quality.currentData(), encoder=enc, color=self.color,
                                           hdr_mode="keep" if keep_hdr else "sdr", hw_decode=hw_decode)
        except Exception as e:
            QMessageBox.critical(self, "Export failed", str(e))
            return
        how = "GIF" if fmt == "gif" else (encoders.GPU_ENCODERS[enc[0]][0] if enc[0] in encoders.GPU_ENCODERS
                                          else "CPU encoder")
        dlg = QProgressDialog(f"Exporting {out.name}…\n({how}{', HDR' if keep_hdr else ''}){retry_note}",
                              "Cancel", 0, 1000, self)
        dlg.setWindowTitle("Exporting")
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        th = ExportThread(args, workdir, total)
        self._keep_thread(th)
        th.progress.connect(lambda f: dlg.setValue(int(f * 1000)))
        dlg.canceled.connect(th.cancel)

        def done(rc, err):
            dlg.close()
            import shutil
            shutil.rmtree(workdir, ignore_errors=True)
            if rc != 0:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
                if rc == -2:
                    return
                if fmt != "gif" and (enc[0] != "cpu" or hw_decode) and rc > 0:
                    # GPU encoding/decoding failed (driver, unsupported size...): do it on the CPU instead
                    cpu = ("cpu", "libx265" if keep_hdr else "libx264")
                    self._export(src, out, tmp, copy, fmt, cpu, keep_hdr, False,
                                 retry_note="\nThe GPU couldn't handle this video - using the CPU instead.")
                    return
                QMessageBox.critical(self, "Export failed", export_error_text(rc, err))
                return
            try:
                if not copy:
                    self.view.unload()
                    ensure_backup(src)
                os.replace(tmp, out)
            except Exception as e:
                QMessageBox.critical(self, "Save failed", str(e))
                return
            self.teardown()
            self.saved.emit(str(out), copy)
        th.done.connect(done)
        th.start()

    def teardown(self):
        self.view.unload()

    def shutdown(self):
        self.view.shutdown()
