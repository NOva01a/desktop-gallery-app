"""The Export tab: turn what's open in the Edit tab into a video file, with presets and a queue."""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QProgressBar, QPushButton,
                               QScrollArea, QVBoxLayout, QWidget)

from . import icons, theme
from .edit_panels import PANEL_CSS, section
from .editors import ExportThread, export_error_text
from .project_export import FORMAT_ALPHA, FORMAT_EXT, FORMATS
from .settings import settings
from .utils import safe_unique_path

PRESETS = [
    # key, label, format, quality crf, target size (None = canvas), loudnorm, tooltip
    ("custom", "Choose settings myself", None, None, None, None, ""),
    ("youtube", "YouTube (1080p)", "mp4", 18, (1920, 1080), True,
     "Full HD MP4 with sound levelled the way YouTube expects"),
    ("youtube4k", "YouTube (4K)", "mp4", 18, (3840, 2160), True, "4K MP4 for YouTube (best for 4K footage)"),
    ("vertical", "Shorts / Reels / TikTok (1080×1920)", "mp4", 20, (1080, 1920), True,
     "Vertical HD MP4 for phone apps, with sound levelled for them"),
    ("square", "Instagram square (1080×1080)", "mp4", 20, (1080, 1080), True, "Square MP4 for Instagram posts"),
    ("portrait", "Instagram portrait (1080×1350)", "mp4", 20, (1080, 1350), True, "4:5 MP4 for Instagram posts"),
    ("share", "Small file for sharing (720p)", "mp4", 26, (1280, 720), False,
     "Smaller MP4 that's quick to send in chats and e-mail"),
    ("gif", "Animated GIF", "gif", None, None, False, "Silent looping GIF"),
    ("overlay", "Transparent overlay / intro (WebM)", "webm", 18, None, False,
     "Keeps transparent areas: for titles, logos and intros to use in other editors"),
]

RESOLUTIONS = [("Same as the project", None), ("2160p (4K)", 2160), ("1440p", 1440), ("1080p (Full HD)", 1080),
               ("720p", 720), ("480p", 480)]


def fit_size(w: int, h: int, target) -> tuple[int, int]:
    """None = unchanged. An int = that many lines on the short side (never enlarges).
    A (W, H) box = exactly that size when the shape matches, otherwise as big as fits inside it."""
    if target is None:
        return w, h
    if isinstance(target, int):
        if min(w, h) <= target:
            return w, h
        k = target / min(w, h)
    else:
        if abs(w / h - target[0] / target[1]) < 0.01:
            return tuple(target)
        k = min(target[0] / w, target[1] / h)
    return max(2, int(round(w * k / 2)) * 2), max(2, int(round(h * k / 2)) * 2)


class Job:
    def __init__(self, title, out, build, kind):
        self.title, self.out, self.build, self.kind = title, out, build, kind
        self.state = "waiting"       # waiting | running | done | failed | cancelled
        self.progress = 0.0
        self.error = ""
        self.thread = None
        self.workdir = None
        self.retried = False


class ExportPage(QWidget):
    fileExported = Signal(str)
    goEdit = Signal()

    def __init__(self, main, parent=None):
        super().__init__(parent)
        self.main = main
        self.jobs: list[Job] = []
        self._threads = []

        self.lbl_what = QLabel()
        self.lbl_what.setWordWrap(True)
        theme.style(self.lbl_what, "font-size:15px;color:@text;")
        self.btn_go_edit = QPushButton("Go to the Edit tab")
        self.btn_go_edit.setToolTip("Open something to edit first: a video from the Gallery, or a video project")
        self.btn_go_edit.clicked.connect(self.goEdit)

        self.preset = QComboBox()
        for key, label, *_rest, tip in PRESETS:
            self.preset.addItem(label, key)
            self.preset.setItemData(self.preset.count() - 1, tip, Qt.ToolTipRole)
        self.preset.setToolTip("Ready-made settings for where the video is going. Pick one, then adjust if you like.")
        self.preset.currentIndexChanged.connect(self._preset)
        self.fmt = QComboBox()
        for key, label, _e, _a, tip in FORMATS:
            self.fmt.addItem(label, key)
            self.fmt.setItemData(self.fmt.count() - 1, tip, Qt.ToolTipRole)
        self.fmt.setToolTip("File type. MP4 plays everywhere. WebM and MOV can keep transparent areas.")
        self.quality = QComboBox()
        for name, crf in (("High", 18), ("Medium", 23), ("Small file", 28)):
            self.quality.addItem(name, crf)
        self.quality.setToolTip("High looks best. Small file is good for sending to others.")
        self.res = QComboBox()
        for name, v in RESOLUTIONS:
            self.res.addItem(name, v)
        self.res.setToolTip("Size of the saved video. Smaller sizes give smaller files. Videos are never enlarged\n"
                            "unless a preset asks for an exact size.")
        self.range = QComboBox()
        self.range.addItem("The whole video", "all")
        self.range.addItem("Only the marked part (I … O)", "marked")
        self.range.setToolTip("Export everything, or only the part between the in and out marks of a video project")
        self.chk_loud = QCheckBox("Even out the loudness (recommended for YouTube, TikTok, Instagram)")
        self.chk_loud.setToolTip("Adjusts the overall volume to the level streaming apps use (−14 LUFS), so your video\n"
                                 "isn't much quieter or louder than others. Doesn't change the balance between sounds.")
        self.chk_loud.setChecked(settings().get("export/loudnorm"))
        self.gif_w = QComboBox()
        for w in (320, 480, 640, 800):
            self.gif_w.addItem(f"{w} px wide", w)
        self.gif_w.setCurrentIndex(1)
        self.gif_w.setToolTip("Width of the GIF. Bigger looks sharper but makes a much larger file.")
        self.gif_fps = QComboBox()
        for f in (10, 15, 20, 25):
            self.gif_fps.addItem(f"{f} fps", f)
        self.gif_fps.setCurrentIndex(1)
        self.gif_fps.setToolTip("Frames per second. Higher is smoother but makes a larger file.")
        self.hdr = QComboBox()
        self.hdr.addItem("Convert to standard range (SDR)", "sdr")
        self.hdr.addItem("Keep HDR (10-bit HEVC)", "keep")
        self.hdr.setToolTip("SDR looks right on every screen. Keep HDR preserves bright highlights for HDR screens\n"
                            "(colour adjustments and filters aren't applied then). MP4 only.")
        self.lbl_warn = QLabel(); self.lbl_warn.setWordWrap(True)
        theme.style(self.lbl_warn, "color:@warn;")
        self.out_dir = QLineEdit()
        self.out_dir.setToolTip("Folder the video is saved in")
        b_dir = QPushButton("Browse…"); b_dir.setToolTip("Choose the folder to save in"); b_dir.clicked.connect(self._browse)
        self.out_name = QLineEdit()
        self.out_name.setToolTip("File name (the extension is added for you)")
        for w in (self.fmt, self.quality, self.res, self.range):
            w.currentIndexChanged.connect(self._update)
        self.chk_loud.toggled.connect(self._update)

        self.btn_now = QPushButton("Export now"); self.btn_now.setObjectName("primary")
        icons.set_icon(self.btn_now, "export", 18, "slider_handle")
        self.btn_now.setToolTip("Make the video file with these settings")
        self.btn_now.clicked.connect(lambda: self.add_job(start=True))
        self.btn_queue = QPushButton("Add to queue")
        self.btn_queue.setToolTip("Remember this export and run it after the ones before it.\n"
                                  "Handy for making several versions (e.g. YouTube and TikTok) in one go.")
        self.btn_queue.clicked.connect(lambda: self.add_job(start=False))

        form = QFormLayout()
        form.addRow("Preset", self.preset)
        form.addRow("Format", self.fmt)
        form.addRow("Quality", self.quality)
        form.addRow("Size", self.res)
        self.range_row_label = QLabel("Part")
        form.addRow(self.range_row_label, self.range)
        self.gif_row = QWidget(); gr = QHBoxLayout(self.gif_row); gr.setContentsMargins(0, 0, 0, 0)
        gr.addWidget(self.gif_w); gr.addWidget(self.gif_fps)
        self.gif_label = QLabel("GIF")
        form.addRow(self.gif_label, self.gif_row)
        self.hdr_label = QLabel("HDR")
        form.addRow(self.hdr_label, self.hdr)
        drow = QHBoxLayout(); drow.addWidget(self.out_dir, 1); drow.addWidget(b_dir)
        form.addRow("Save in", drow)
        form.addRow("File name", self.out_name)

        left = QWidget(); ll = QVBoxLayout(left); ll.setContentsMargins(24, 18, 24, 18)
        ll.addWidget(section("Export"))
        ll.addWidget(self.lbl_what)
        ll.addWidget(self.btn_go_edit, 0, Qt.AlignLeft)
        self.settings_box = QWidget(); sl = QVBoxLayout(self.settings_box); sl.setContentsMargins(0, 8, 0, 0)
        sl.addLayout(form)
        sl.addWidget(self.chk_loud)
        sl.addWidget(self.lbl_warn)
        brow = QHBoxLayout(); brow.addStretch(1); brow.addWidget(self.btn_queue); brow.addWidget(self.btn_now)
        sl.addLayout(brow)
        ll.addWidget(self.settings_box)
        ll.addStretch(1)

        right = QWidget(); rl = QVBoxLayout(right); rl.setContentsMargins(18, 18, 24, 18)
        rl.addWidget(section("Queue"))
        self.queue = QListWidget()
        self.queue.setToolTip("Exports run one after another. Double-click a finished one to show it in File Explorer.")
        self.queue.itemDoubleClicked.connect(self._open_item)
        rl.addWidget(self.queue, 1)
        qrow = QHBoxLayout()
        self.btn_cancel = QPushButton("Cancel selected"); self.btn_cancel.clicked.connect(self._cancel_selected)
        self.btn_cancel.setToolTip("Stop the selected export (or take it out of the queue)")
        self.btn_clear = QPushButton("Clear finished"); self.btn_clear.clicked.connect(self._clear_done)
        self.btn_clear.setToolTip("Remove finished, failed and cancelled exports from the list")
        self.btn_show = QPushButton("Show in folder"); self.btn_show.clicked.connect(lambda: self._open_item(self.queue.currentItem()))
        self.btn_show.setToolTip("Show the selected finished video in File Explorer")
        for b in (self.btn_show, self.btn_cancel, self.btn_clear):
            qrow.addWidget(b)
        rl.addLayout(qrow)

        lay = QHBoxLayout(self); lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(0)
        sa = QScrollArea(); sa.setWidgetResizable(True); sa.setWidget(left); sa.setFrameShape(QFrame.NoFrame)
        lay.addWidget(sa, 3)
        lay.addWidget(right, 2)
        theme.style(self, PANEL_CSS + "ExportPage, QScrollArea, QScrollArea>QWidget>QWidget{background:@window;}"
                          "QPushButton#primary{background:@accent;border-color:@accent_border;color:white;padding:7px 16px;}"
                          "QPushButton#primary:hover{background:@accent_hover;}")
        self._timer = QTimer(self, interval=200)
        self._timer.timeout.connect(self._refresh_queue)

    # ------------------------------------------------------------ target
    def target(self):
        """('project', ProjectEditor) | ('video', VideoEditor) | (None, None) for what's open in the Edit tab."""
        return self.main.edit_target()

    def refresh(self):
        kind, ed = self.target()
        has = kind is not None
        self.btn_go_edit.setVisible(not has)
        self.settings_box.setVisible(has)
        if kind == "project":
            pr = ed.project
            scaled = "" if pr.output_scale == 100 else \
                " (output {}×{} at {}%)".format(*pr.output_size(), pr.output_scale)
            self.lbl_what.setText(f"Video project <b>{pr.name}</b> · {pr.width}×{pr.height}{scaled}, {pr.fps:g} fps · "
                                  f"{_dur(pr.duration())}")
            base = os.path.dirname(pr.path) if pr.path else (settings().get("export/out_dir") or str(Path.home() / "Videos"))
            name = pr.name
        elif kind == "video":
            self.lbl_what.setText(f"Edited video <b>{Path(ed.path).name}</b> (from the simple editor)")
            base = os.path.dirname(ed.path)
            name = Path(ed.path).stem + "_edited"
        else:
            self.lbl_what.setText("Nothing to export yet. Open a video in the Edit tab (or start a video project), "
                                  "then come back here to save it as a file.")
            return
        if self._last_target != (kind, id(ed), getattr(ed, "path", None) if kind == "video" else ed.project.path):
            self._last_target = (kind, id(ed), getattr(ed, "path", None) if kind == "video" else ed.project.path)
            self.out_dir.setText(settings().get("export/out_dir") or base)
            self.out_name.setText(name)
        hdr = kind == "video" and bool(getattr(ed, "color", {}).get("hdr"))
        self.hdr.setVisible(hdr); self.hdr_label.setVisible(hdr)
        if hdr:
            self.hdr.setCurrentIndex(max(0, self.hdr.findData(settings().get("export/hdr"))))
        self.range.setVisible(kind == "project"); self.range_row_label.setVisible(kind == "project")
        self._update()

    _last_target = None

    def _preset(self, _i):
        key = self.preset.currentData()
        p = next(x for x in PRESETS if x[0] == key)
        _k, _l, fmt, crf, size, loud, _t = p
        if fmt:
            self.fmt.setCurrentIndex(self.fmt.findData(fmt))
        if crf:
            self.quality.setCurrentIndex(max(0, self.quality.findData(crf)) if self.quality.findData(crf) >= 0 else
                                         (0 if crf <= 20 else 1 if crf <= 25 else 2))
        if loud is not None:
            self.chk_loud.setChecked(loud)
        self._preset_size = size
        self.res.setCurrentIndex(0)
        self._update()

    _preset_size = None

    def _out_size(self, w, h):
        if self.preset.currentData() not in ("custom", None) and self._preset_size and self.res.currentIndex() == 0:
            return fit_size(w, h, self._preset_size)
        return fit_size(w, h, self.res.currentData())

    def _update(self, *_):
        kind, ed = self.target()
        fmt = self.fmt.currentData()
        gif = fmt == "gif"
        self.gif_row.setVisible(gif); self.gif_label.setVisible(gif)
        self.quality.setEnabled(not gif)
        self.chk_loud.setEnabled(not gif)
        warn = []
        if kind == "project":
            pr = ed.project
            w, h = self._out_size(*pr.output_size())
            if pr.background == "transparent" and not FORMAT_ALPHA.get(fmt):
                warn.append("The canvas background is transparent, but this format can't store transparency: it "
                            "will be black. Choose WebM or MOV to keep it.")
            if self._preset_size and self.preset.currentData() not in ("custom", None) and \
                    abs(pr.width / pr.height - self._preset_size[0] / self._preset_size[1]) > 0.01:
                warn.append(f"This preset is made for {self._preset_size[0]}×{self._preset_size[1]}, but the project's "
                            f"canvas has a different shape ({pr.width}×{pr.height}). The video keeps the project's "
                            "shape; change the canvas on the Canvas tab in the Edit tab if you want the preset's shape.")
            if self.range.currentData() == "marked" and (ed.mark_in is None or ed.mark_out is None):
                warn.append("No part is marked: set the in and out marks with I and O on the timeline.")
            if pr.offline_clips():
                warn.append(f"{len(pr.offline_clips())} clip(s) point to missing files and will be left out.")
            if not gif:
                ow, oh = pr.output_size()
                self.res.setItemText(0, f"Same as the project ({ow}×{oh})" if pr.output_scale == 100 else
                                     f"Same as the project ({ow}×{oh}, {pr.output_scale}% of the canvas)")
            self._size_info = (w, h)
        elif kind == "video":
            from .editing import free_rotate, geometry_size
            inf = ed.view.info
            w, h = geometry_size(inf.get("width") or 2, inf.get("height") or 2, ed.st)
            if ed.st.rotate_fill == "transparent" and free_rotate(ed.st) and not FORMAT_ALPHA.get(fmt):
                warn.append("The rotated corners are set to transparent, but this format can't store transparency: "
                            "they will be black. Choose WebM or MOV to keep them.")
            self.res.setItemText(0, f"Same as the video ({w}×{h})")
            self._size_info = self._out_size(w, h)
        self.lbl_warn.setText("\n\n".join(warn))
        self.lbl_warn.setVisible(bool(warn))

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Save videos in", self.out_dir.text() or str(Path.home()))
        if d:
            self.out_dir.setText(d)
            settings().set("export/out_dir", d)

    # ------------------------------------------------------------ jobs
    def add_job(self, start=True):
        kind, ed = self.target()
        if kind is None:
            return
        fmt = self.fmt.currentData()
        folder = self.out_dir.text().strip() or str(Path.home())
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            QMessageBox.critical(self, "Export", f"Can't use that folder:\n{e}")
            return
        name = (self.out_name.text().strip() or "video").rstrip(".")
        for ext in (".mp4", ".webm", ".mov", ".gif"):
            if name.lower().endswith(ext):
                name = name[: -len(ext)]
        taken = {os.path.normcase(j.out) for j in self.jobs if j.state in ("waiting", "running")}
        out = safe_unique_path(Path(folder) / (name + FORMAT_EXT[fmt]))
        while os.path.normcase(str(out)) in taken:
            out = safe_unique_path(Path(folder) / (out.stem + "_1" + out.suffix))
        crf = self.quality.currentData()
        loud = self.chk_loud.isChecked() and fmt != "gif"
        settings().set("export/loudnorm", self.chk_loud.isChecked())
        gif_w, gif_fps = self.gif_w.currentData(), self.gif_fps.currentData()
        if kind == "project":
            pr = ed.project.clone()
            if pr.duration() <= 0:
                QMessageBox.information(self, "Export", "The project is empty: put some clips on the tracks first.")
                return
            rng = None
            if self.range.currentData() == "marked":
                if ed.mark_in is None or ed.mark_out is None:
                    QMessageBox.information(self, "Export", "Mark the part first with I and O on the timeline.")
                    return
                rng = (ed.mark_in, ed.mark_out)
            size = self._out_size(*pr.output_size())

            def build(workdir, encoder):
                from .project_export import build as pbuild
                return pbuild(pr, str(out), workdir, fmt=fmt, crf=crf, encoder=encoder, out_size=size,
                              loudnorm=loud, gif_width=gif_w, gif_fps=gif_fps, range_=rng)
            title = pr.name
        else:
            from .editing import kept_segments
            st = ed.st.clone()
            if not kept_segments(st, ed.view.duration()):
                QMessageBox.information(self, "Export", "Every part of the video has been removed.")
                return
            info = dict(ed.view.info)
            color = dict(ed.color)
            hdr_mode = self.hdr.currentData() if color.get("hdr") else "sdr"
            src = ed.path
            from .editing import geometry_size
            w, h = geometry_size(info.get("width") or 2, info.get("height") or 2, st)
            size = self._out_size(w, h)
            size = None if size == (w, h) else size

            def build(workdir, encoder):
                from .editing import build_export_cmd
                return build_export_cmd(src, str(out), st, info, workdir, fmt=fmt, gif_width=gif_w, gif_fps=gif_fps,
                                        crf=crf, encoder=encoder, color=color, hdr_mode=hdr_mode,
                                        hw_decode=settings().get("export/hw_decode") and encoder[0] != "cpu",
                                        out_size=size, loudnorm=loud)
            title = Path(src).name
        job = Job(title, str(out), build, fmt)
        job.hevc = kind == "video" and fmt == "mp4" and bool(ed.color.get("hdr")) and self.hdr.currentData() == "keep"
        self.jobs.append(job)
        self._refresh_queue()
        if start or not any(j.state == "running" for j in self.jobs):
            self._run_next()
        self._timer.start()

    def _run_next(self):
        if any(j.state == "running" for j in self.jobs):
            return
        job = next((j for j in self.jobs if j.state == "waiting"), None)
        if job is None:
            self._timer.stop()
            self._refresh_queue()
            return
        from . import encoders
        from PySide6.QtWidgets import QApplication
        if job.kind == "mp4" and not job.retried:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                enc = encoders.choose(hevc=getattr(job, "hevc", False))
            finally:
                QApplication.restoreOverrideCursor()
        else:
            enc = ("cpu", "libx265" if getattr(job, "hevc", False) else "libx264")
        job.encoder = enc
        job.workdir = tempfile.mkdtemp(prefix="dgallery_")
        tmp = str(Path(job.out).with_name(f".{Path(job.out).stem}.exporting{Path(job.out).suffix}"))
        job.tmp = tmp
        try:
            args, total = job.build(job.workdir, enc)
        except Exception as e:
            job.state, job.error = "failed", str(e)
            self._refresh_queue()
            QTimer.singleShot(0, self._run_next)
            return
        args[-1] = os.path.abspath(tmp)
        th = ExportThread(args, job.workdir, total)
        job.thread = th
        job.state = "running"
        self._threads.append(th)
        th.finished.connect(lambda t=th: self._threads.remove(t) if t in self._threads else None)
        th.progress.connect(lambda f, j=job: setattr(j, "progress", f))
        th.done.connect(lambda rc, err, j=job: self._done(j, rc, err))
        th.start()
        self._refresh_queue()

    def _done(self, job, rc, err):
        shutil.rmtree(job.workdir or "", ignore_errors=True)
        if rc == 0:
            try:
                os.replace(job.tmp, job.out)
                job.state, job.progress = "done", 1.0
                self.fileExported.emit(job.out)
            except Exception as e:
                job.state, job.error = "failed", str(e)
        else:
            try:
                os.remove(job.tmp)
            except OSError:
                pass
            if rc == -2:
                job.state = "cancelled"
            elif job.kind == "mp4" and job.encoder[0] != "cpu" and not job.retried and rc > 0:
                job.retried = True             # GPU encoder failed: try again on the CPU
                job.state = "waiting"
                job.progress = 0.0
            else:
                job.state, job.error = "failed", export_error_text(rc, err)
        self._refresh_queue()
        QTimer.singleShot(0, self._run_next)

    def _refresh_queue(self):
        cur = self.queue.currentRow()
        self.queue.clear()
        for j in self.jobs:
            if j.state == "running":
                how = "" if getattr(j, "encoder", ("cpu",))[0] == "cpu" else " (GPU)"
                st = f"exporting{how}… {j.progress * 100:.0f}%"
            elif j.state == "done":
                st = "done ✓"
            elif j.state == "failed":
                st = "failed"
            else:
                st = {"waiting": "waiting", "cancelled": "cancelled"}[j.state]
            it = QListWidgetItem(f"{Path(j.out).name}   —   {st}")
            it.setToolTip(f"{j.title} → {j.out}" + (f"\n\n{j.error}" if j.error else ""))
            it.setData(Qt.UserRole, j)
            self.queue.addItem(it)
        if 0 <= cur < self.queue.count():
            self.queue.setCurrentRow(cur)
        failed = [j for j in self.jobs if j.state == "failed" and not getattr(j, "_shown", False)]
        for j in failed:
            j._shown = True
            QMessageBox.critical(self, "Export failed", f"{Path(j.out).name}:\n\n{j.error}")

    def _cancel_selected(self):
        it = self.queue.currentItem()
        if not it:
            return
        j = it.data(Qt.UserRole)
        if j.state == "running" and j.thread:
            j.thread.cancel()
        elif j.state == "waiting":
            j.state = "cancelled"
        self._refresh_queue()

    def _clear_done(self):
        self.jobs = [j for j in self.jobs if j.state in ("waiting", "running")]
        self._refresh_queue()

    def _open_item(self, it):
        if not it:
            return
        j = it.data(Qt.UserRole)
        if j.state == "done" and os.path.exists(j.out):
            import subprocess, sys
            if sys.platform == "win32":
                subprocess.Popen(["explorer", "/select,", os.path.normpath(j.out)])
            else:
                from PySide6.QtCore import QUrl
                from PySide6.QtGui import QDesktopServices
                QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(j.out)))

    def busy(self) -> bool:
        return any(j.state in ("running", "waiting") for j in self.jobs)

    def shutdown(self):
        for j in self.jobs:
            if j.state == "running" and j.thread:
                j.thread.cancel()
                j.thread.wait(3000)


def _dur(s):
    from .utils import fmt_time
    return fmt_time(s, True)
