"""Settings window: storage/cache, performance and export options."""
from __future__ import annotations

import os
import threading

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox,
                               QTabWidget, QVBoxLayout, QWidget)

from . import theme
from . import cache
from .settings import settings

RESTART = "  (takes effect after restarting the app)"


class _Bridge(QObject):
    detected = Signal(list)


class SettingsDialog(QDialog):
    cacheCleared = Signal(str)        # "photos" | "videos"

    def __init__(self, parent=None, gl_available: bool = True, page: str | None = None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(560)
        self.s = settings()
        tabs = QTabWidget()
        tabs.addTab(self._appearance_tab(), "Appearance")
        tabs.addTab(self._storage_tab(), "Storage")
        tabs.addTab(self._shortcuts_tab(), "Shortcuts")
        tabs.addTab(self._performance_tab(gl_available), "Performance")
        tabs.addTab(self._export_tab(), "Export")
        tabs.addTab(self._ai_tab(), "AI control")
        tabs.addTab(self._updates_tab(), "Updates")
        for i in range(tabs.count()):
            if tabs.tabText(i) == page:
                tabs.setCurrentIndex(i)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setToolTip("Save these settings")
        buttons.button(QDialogButtonBox.Cancel).setToolTip("Close without changing anything")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(tabs)
        lay.addWidget(buttons)
        self._bridge = _Bridge()
        self._bridge.detected.connect(self._show_detected)
        self._refresh_sizes()

    # ------------------------------------------------------------------ appearance
    def _appearance_tab(self):
        from .theme import MODES
        w = QWidget()
        lay = QVBoxLayout(w)
        g = QGroupBox("Theme")
        f = QFormLayout(g)
        self.cmb_theme = QComboBox()
        for key, label in MODES:
            self.cmb_theme.addItem(label, key)
        self.cmb_theme.setCurrentIndex(max(0, self.cmb_theme.findData(self.s.get("ui/theme"))))
        self.cmb_theme.setToolTip("Dark or light colours. \"Follow Windows\" uses the app mode set in\n"
                                  "Windows Settings > Personalisation > Colours. Icons adjust to the theme.")
        f.addRow("Colours:", self.cmb_theme)
        lay.addWidget(g)
        g = QGroupBox("Viewer")
        gl = QVBoxLayout(g)
        self.chk_autoplay = QCheckBox("Start videos and music automatically when opened in the Gallery")
        self.chk_autoplay.setToolTip("When off, a video waits on its first frame until you press play.\n"
                                     "Videos never start by themselves in the Edit tab.")
        self.chk_autoplay.setChecked(self.s.get("ui/autoplay"))
        gl.addWidget(self.chk_autoplay)
        lay.addWidget(g)
        lay.addStretch(1)
        return w

    # ------------------------------------------------------------------ shortcuts
    def _shortcuts_tab(self):
        from PySide6.QtWidgets import QHeaderView, QTreeWidget, QTreeWidgetItem
        from .shortcuts import SHORTCUTS
        w = QWidget()
        lay = QVBoxLayout(w)
        tree = QTreeWidget()
        tree.setHeaderLabels(["Keys / mouse", "What it does"])
        tree.setRootIsDecorated(False)
        tree.setAlternatingRowColors(True)
        tree.setToolTip("Every keyboard and mouse shortcut in the app")
        for group, rows in SHORTCUTS:
            g = QTreeWidgetItem([group, ""])
            f = g.font(0); f.setBold(True); g.setFont(0, f)
            g.setFirstColumnSpanned(True) if hasattr(g, "setFirstColumnSpanned") else None
            tree.addTopLevelItem(g)
            for keys, what in rows:
                g.addChild(QTreeWidgetItem([keys, what]))
            g.setExpanded(True)
        for i in range(tree.topLevelItemCount()):
            tree.topLevelItem(i).setFirstColumnSpanned(True)
        tree.header().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        tree.header().setStretchLastSection(True)
        lay.addWidget(tree)
        return w

    # ------------------------------------------------------------------ storage
    def _storage_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)

        g = QGroupBox("Cache folder")
        gl = QVBoxLayout(g)
        info = QLabel("Thumbnails and timeline strips are saved here so folders and videos open instantly "
                      "the next time. Pick a fast drive (SSD) if you can.")
        info.setWordWrap(True); theme.style(info, "color:@dim;")
        gl.addWidget(info)
        row = QHBoxLayout()
        self.ed_dir = QLineEdit(self.s.get("cache/dir") or str(cache.default_root()))
        self.ed_dir.setToolTip("Folder where the cache files are stored")
        b_browse = QPushButton("Browse…"); b_browse.setToolTip("Choose a different cache folder")
        b_browse.clicked.connect(self._browse)
        b_def = QPushButton("Default"); b_def.setToolTip(f"Use the default location:\n{cache.default_root()}")
        b_def.clicked.connect(lambda: self.ed_dir.setText(str(cache.default_root())))
        b_open = QPushButton("Open"); b_open.setToolTip("Open the cache folder in File Explorer")
        b_open.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(cache.root()))))
        row.addWidget(self.ed_dir, 1); row.addWidget(b_browse); row.addWidget(b_def); row.addWidget(b_open)
        gl.addLayout(row)
        lay.addWidget(g)

        g = QGroupBox("Cache size")
        f = QFormLayout(g)
        self.lbl_photos = QLabel()
        b_cp = QPushButton("Clear photo cache")
        b_cp.setToolTip("Delete all saved photo thumbnails. They are recreated when needed.")
        b_cp.clicked.connect(lambda: self._clear("photos"))
        r1 = QHBoxLayout(); r1.addWidget(self.lbl_photos, 1); r1.addWidget(b_cp)
        f.addRow("Photo thumbnails:", r1)
        self.lbl_videos = QLabel()
        b_cv = QPushButton("Clear video cache")
        b_cv.setToolTip("Delete all saved video thumbnails, timeline strips and audio waveforms.\nThey are recreated when needed.")
        b_cv.clicked.connect(lambda: self._clear("videos"))
        r2 = QHBoxLayout(); r2.addWidget(self.lbl_videos, 1); r2.addWidget(b_cv)
        f.addRow("Video / audio thumbnails:", r2)
        self.sp_limit = QSpinBox()
        self.sp_limit.setRange(100, 100000)
        self.sp_limit.setSingleStep(256)
        self.sp_limit.setSuffix(" MB")
        self.sp_limit.setValue(self.s.get("cache/limit_mb"))
        self.sp_limit.setToolTip("When the cache grows bigger than this, the files used least recently are "
                                 "removed automatically (checked when the app starts).")
        f.addRow("Maximum size:", self.sp_limit)
        lay.addWidget(g)
        lay.addStretch(1)
        return w

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Choose cache folder", self.ed_dir.text())
        if d:
            self.ed_dir.setText(d)

    def _refresh_sizes(self):
        self.lbl_photos.setText(cache.human(cache.size_of("photos")))
        self.lbl_videos.setText(cache.human(cache.size_of("videos") + cache.size_of("strips") + cache.size_of("waves")))

    def _clear(self, which: str):
        if which == "photos":
            cache.clear("photos")
        else:
            cache.clear("videos")
            cache.clear("strips")
            cache.clear("waves")
        self._refresh_sizes()
        self.cacheCleared.emit(which)

    # ------------------------------------------------------------------ performance
    def _performance_tab(self, gl_available: bool):
        w = QWidget()
        lay = QVBoxLayout(w)
        g = QGroupBox("Graphics card (GPU)")
        gl = QVBoxLayout(g)
        self.chk_hwdec = QCheckBox("Use the GPU to decode video during playback" + RESTART)
        self.chk_hwdec.setChecked(self.s.get("perf/hw_decode"))
        self.chk_hwdec.setToolTip("Decoding on the graphics chip (including laptop integrated graphics) uses much less "
                                  "CPU and battery.\nTurn off only if videos show glitches, green frames or fail to play.")
        gl.addWidget(self.chk_hwdec)
        self.chk_gldraw = QCheckBox("Use the GPU to draw photos and video (OpenGL)" + RESTART)
        self.chk_gldraw.setChecked(self.s.get("perf/gpu_draw"))
        self.chk_gldraw.setToolTip("Scaling and drawing pictures on the graphics chip keeps 4K video smooth.\n"
                                   "Turn off if the picture stays black or flickers (some remote desktops and old drivers).")
        gl.addWidget(self.chk_gldraw)
        status = QLabel("OpenGL is available on this PC." if gl_available else
                        "OpenGL isn't available on this PC, so drawing uses the CPU.")
        theme.style(status, "color:#5a5;" if gl_available else "color:@warn;")
        gl.addWidget(status)
        lay.addWidget(g)

        g = QGroupBox("Speed vs. quality")
        f = QFormLayout(g)
        self.cmb_preview = QComboBox()
        for key, label in (("fast", "Fast (480p) - slower PCs and laptops"), ("balanced", "Balanced (720p)"),
                           ("best", "Best (1080p) - fast PCs")):
            self.cmb_preview.addItem(label, key)
        self.cmb_preview.setCurrentIndex(max(0, self.cmb_preview.findData(self.s.get("perf/preview_quality"))))
        self.cmb_preview.setToolTip("Resolution of the live preview while editing a video. Lower is smoother on slower PCs.\n"
                                    "Saved videos are always full resolution.")
        f.addRow("Video edit preview:", self.cmb_preview)
        self.cmb_threads = QComboBox()
        auto_n = max(2, min(6, (os.cpu_count() or 4) // 2))
        self.cmb_threads.addItem(f"Automatic ({auto_n} on this PC)", 0)
        for n in (1, 2, 4, 6, 8):
            self.cmb_threads.addItem(str(n), n)
        self.cmb_threads.setCurrentIndex(max(0, self.cmb_threads.findData(self.s.get("perf/thumb_threads"))))
        self.cmb_threads.setToolTip("How many photo thumbnails are made at the same time.\n"
                                    "Fewer keeps a slow PC responsive while a big folder loads.")
        f.addRow("Thumbnail workers:", self.cmb_threads)
        row = QHBoxLayout()
        b_low = QPushButton("Slower PC preset")
        b_low.setToolTip("Fast preview and 2 thumbnail workers - good for older laptops")
        b_low.clicked.connect(lambda: (self.cmb_preview.setCurrentIndex(self.cmb_preview.findData("fast")),
                                       self.cmb_threads.setCurrentIndex(self.cmb_threads.findData(2))))
        b_hi = QPushButton("Fast PC preset")
        b_hi.setToolTip("Best preview and automatic thumbnail workers")
        b_hi.clicked.connect(lambda: (self.cmb_preview.setCurrentIndex(self.cmb_preview.findData("best")),
                                      self.cmb_threads.setCurrentIndex(0)))
        row.addWidget(b_low); row.addWidget(b_hi); row.addStretch(1)
        f.addRow("", row)
        lay.addWidget(g)
        lay.addStretch(1)
        return w

    # ------------------------------------------------------------------ export
    def _export_tab(self):
        from .encoders import GPU_ENCODERS
        w = QWidget()
        lay = QVBoxLayout(w)
        g = QGroupBox("Video encoder")
        f = QFormLayout(g)
        self.cmb_enc = QComboBox()
        self.cmb_enc.addItem("Automatic - use the GPU if it works, else the CPU", "auto")
        self.cmb_enc.addItem("CPU only (best quality per MB, slowest)", "cpu")
        for key, (label, *_r) in GPU_ENCODERS.items():
            self.cmb_enc.addItem(label, key)
        self.cmb_enc.setCurrentIndex(max(0, self.cmb_enc.findData(self.s.get("export/encoder"))))
        self.cmb_enc.setToolTip("GPU encoders save videos several times faster with slightly bigger files.\n"
                                "If the GPU fails on a video, the app automatically falls back to the CPU.")
        f.addRow("Encoder:", self.cmb_enc)
        row = QHBoxLayout()
        self.lbl_detected = QLabel(self._detected_text())
        self.lbl_detected.setWordWrap(True)
        b_det = QPushButton("Detect again")
        b_det.setToolTip("Test which GPU encoders work on this PC (takes a few seconds)")
        b_det.clicked.connect(self._detect)
        row.addWidget(self.lbl_detected, 1); row.addWidget(b_det)
        f.addRow("Found on this PC:", row)
        self.chk_exp_hw = QCheckBox("Use the GPU to decode while exporting")
        self.chk_exp_hw.setChecked(self.s.get("export/hw_decode"))
        self.chk_exp_hw.setToolTip("Reads the source video on the graphics chip during export. "
                                   "Falls back to the CPU automatically if it doesn't work.")
        f.addRow("", self.chk_exp_hw)
        lay.addWidget(g)

        g = QGroupBox("HDR videos")
        f = QFormLayout(g)
        self.cmb_hdr = QComboBox()
        self.cmb_hdr.addItem("Convert to standard range (SDR) - looks right everywhere", "sdr")
        self.cmb_hdr.addItem("Keep HDR (10-bit HEVC) - for HDR screens", "keep")
        self.cmb_hdr.setCurrentIndex(max(0, self.cmb_hdr.findData(self.s.get("export/hdr"))))
        self.cmb_hdr.setToolTip("Default choice when saving an HDR video (phones often record HDR10+ or HLG).\n"
                                "You can still change it per video on the editor's Export tab.")
        f.addRow("Default:", self.cmb_hdr)
        lay.addWidget(g)
        lay.addStretch(1)
        return w

    def _detected_text(self) -> str:
        from .encoders import GPU_ENCODERS
        raw = self.s.get("export/detected")
        if not raw:
            return "Not checked yet"
        found = [k for k in raw.split("|", 1)[-1].split(",") if k]
        return ", ".join(GPU_ENCODERS[k][0] for k in found if k in GPU_ENCODERS) or "No GPU encoder - the CPU will be used"

    def _detect(self):
        self.lbl_detected.setText("Testing…")

        def run():
            from .encoders import detect
            self._bridge.detected.emit(detect(force=True))
        threading.Thread(target=run, daemon=True).start()

    def _show_detected(self, _found):
        self.lbl_detected.setText(self._detected_text())

    # ------------------------------------------------------------------ updates
    def _updates_tab(self):
        from .updates import describe_installed
        w = QWidget()
        lay = QVBoxLayout(w)
        g = QGroupBox("Updates")
        gl = QVBoxLayout(g)
        info = QLabel(f"Installed: {describe_installed()}\n\n"
                      "Desktop Gallery can update itself from its GitHub page. It only connects to GitHub when you "
                      "check (or when you turn on checking at start-up), and installs nothing without your OK. "
                      "Only the app's own files are replaced: your settings, projects and photos aren't touched, "
                      "and the previous version is kept so you can go back.")
        info.setWordWrap(True)
        gl.addWidget(info)
        b = QPushButton("Check for updates…")
        b.setToolTip("Saves these settings, closes this window and opens the updates window\n"
                     "(choose stable releases or test builds, check, update, or go back a version)")
        b.clicked.connect(self._open_updates)
        row = QHBoxLayout(); row.addWidget(b); row.addStretch(1)
        gl.addLayout(row)
        lay.addWidget(g)
        lay.addStretch(1)
        return w

    def _open_updates(self):
        self.wants_updates = True
        self.accept()

    # ------------------------------------------------------------------ AI control (MCP)
    def _ai_tab(self):
        from .mcp_server import DEFAULT_PORT, new_token
        w = QWidget()
        lay = QVBoxLayout(w)
        g = QGroupBox("AI control (MCP)")
        gl = QVBoxLayout(g)
        info = QLabel("Lets AI apps on this computer, such as Claude Desktop, look at what's open in Desktop "
                      "Gallery: the video project, its clips, the media in your gallery folders and the preview.\n"
                      "Folders are shown to them by name only, never by their full location on your drives.\n\n"
                      "In this version AI apps can only look. They can't change, save, export or delete anything. "
                      "Only apps you give the access key to can connect, and only from this PC.")
        info.setWordWrap(True)
        gl.addWidget(info)
        self.chk_mcp = QCheckBox("Allow AI apps to connect")
        self.chk_mcp.setChecked(self.s.get("mcp/enabled"))
        self.chk_mcp.setToolTip("Off by default. When on, a small server runs inside the app that only programs\n"
                                "on this PC can reach, and only with the access key below.")
        gl.addWidget(self.chk_mcp)
        f = QFormLayout()
        self.sp_port = QSpinBox()
        self.sp_port.setRange(1024, 65535)
        self.sp_port.setValue(self.s.get("mcp/port") or DEFAULT_PORT)
        self.sp_port.setToolTip(f"The local port the AI apps connect to (default {DEFAULT_PORT}).\n"
                                "Only change it if another program already uses it, then copy the setup again.")
        f.addRow("Port:", self.sp_port)
        gl.addLayout(f)
        lay.addWidget(g)

        g = QGroupBox("Access key")
        gl = QVBoxLayout(g)
        if not self.s.get("mcp/token"):
            self.s.set("mcp/token", new_token())
        self.ed_key = QLineEdit(self.s.get("mcp/token"))
        self.ed_key.setReadOnly(True)
        self.ed_key.setCursorPosition(0)
        self.ed_key.setEchoMode(QLineEdit.Password)
        self.ed_key.setToolTip("AI apps must send this key with every request. Treat it like a password.")
        b_show = QPushButton("Show"); b_show.setCheckable(True)
        b_show.setToolTip("Show or hide the access key")
        b_show.toggled.connect(lambda on: (self.ed_key.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password),
                                           b_show.setText("Hide" if on else "Show")))
        b_new = QPushButton("New key")
        b_new.setToolTip("Make a new access key straight away. Every AI app using the old key is disconnected\n"
                         "and needs the new setup.")
        b_new.clicked.connect(self._new_key)
        row = QHBoxLayout(); row.addWidget(self.ed_key, 1); row.addWidget(b_show); row.addWidget(b_new)
        gl.addLayout(row)
        note = QLabel("Anyone with this key and access to this PC could read what's open in the app. "
                      "If it may have leaked, make a new one.")
        note.setWordWrap(True); theme.style(note, "color:@dim;")
        gl.addWidget(note)
        lay.addWidget(g)

        g = QGroupBox("Connect an AI app")
        gl = QVBoxLayout(g)
        b_cd = QPushButton("Copy setup for Claude Desktop")
        b_cd.setToolTip("Copies the entry for Claude Desktop's claude_desktop_config.json (with the access key)")
        b_cd.clicked.connect(self._copy_claude)
        b_http = QPushButton("Copy setup for other AI apps")
        b_http.setToolTip("Copies the address and header for AI apps that connect to MCP servers over HTTP")
        b_http.clicked.connect(self._copy_http)
        row = QHBoxLayout(); row.addWidget(b_cd); row.addWidget(b_http); row.addStretch(1)
        gl.addLayout(row)
        how = QLabel("Claude Desktop: Settings > Developer > Edit Config, paste the copied text into "
                     "claude_desktop_config.json (if it already has \"mcpServers\", add just the "
                     "\"desktop-gallery\" part), save, then restart Claude Desktop. Desktop Gallery must be "
                     "running with AI control on.")
        how.setWordWrap(True); theme.style(how, "color:@dim;")
        gl.addWidget(how)
        self.lbl_copied = QLabel("")
        theme.style(self.lbl_copied, "color:@accent;")
        gl.addWidget(self.lbl_copied)
        lay.addWidget(g)

        row = QHBoxLayout()
        self.lbl_mcp_status = QLabel(self._mcp_status())
        b_log = QPushButton("Activity log…")
        b_log.setToolTip("Every tool AI apps used, and every refused connection attempt")
        b_log.clicked.connect(lambda: self.parent().mcp.show_log() if hasattr(self.parent(), "mcp") else None)
        row.addWidget(self.lbl_mcp_status, 1); row.addWidget(b_log)
        lay.addLayout(row)
        lay.addStretch(1)
        return w

    def _mcp_status(self) -> str:
        mcp = getattr(self.parent(), "mcp", None)
        if mcp is None or not mcp.server.running:
            err = mcp.server.error if mcp is not None else ""
            return f"Status: off. {err}" if err else "Status: off"
        clients = mcp.server.connected_clients()
        return (f"Status: on, port {mcp.server.port}" + (f". Connected: {', '.join(clients)}" if clients else "")
                + (" (paused)" if mcp.server.paused else ""))

    def _new_key(self):
        from .mcp_server import new_token
        self.s.set("mcp/token", new_token())
        self.ed_key.setText(self.s.get("mcp/token"))
        self.ed_key.setCursorPosition(0)
        mcp = getattr(self.parent(), "mcp", None)
        if mcp is not None:
            mcp.apply_settings()           # restarts with the new key if it's running
        self.lbl_copied.setText("New key made. Copy the setup again for your AI apps.")

    def _copy_claude(self):
        from PySide6.QtWidgets import QApplication
        from .mcp_ui import claude_desktop_config
        QApplication.clipboard().setText(claude_desktop_config(self.sp_port.value(), self.ed_key.text()))
        self.lbl_copied.setText("Copied the Claude Desktop setup. It contains the access key: don't share it.")

    def _copy_http(self):
        from PySide6.QtWidgets import QApplication
        from .mcp_ui import http_client_config
        QApplication.clipboard().setText(http_client_config(self.sp_port.value(), self.ed_key.text()))
        self.lbl_copied.setText("Copied the address and header. They contain the access key: don't share them.")

    # ------------------------------------------------------------------ save
    def _save(self):
        d = self.ed_dir.text().strip()
        if os.path.normcase(os.path.normpath(d)) == os.path.normcase(os.path.normpath(str(cache.default_root()))):
            d = ""
        if d:
            try:
                os.makedirs(d, exist_ok=True)
                test = os.path.join(d, ".write_test")
                open(test, "w").close()
                os.remove(test)
            except OSError as e:
                QMessageBox.warning(self, "Cache folder", f"Can't write to that folder:\n{e}")
                return
        self.s.set("cache/dir", d)
        self.s.set("cache/limit_mb", self.sp_limit.value())
        self.s.set("ui/theme", self.cmb_theme.currentData())
        self.s.set("ui/autoplay", self.chk_autoplay.isChecked())
        self.s.set("perf/hw_decode", self.chk_hwdec.isChecked())
        self.s.set("perf/gpu_draw", self.chk_gldraw.isChecked())
        self.s.set("perf/preview_quality", self.cmb_preview.currentData())
        self.s.set("perf/thumb_threads", self.cmb_threads.currentData())
        self.s.set("export/encoder", self.cmb_enc.currentData())
        self.s.set("export/hw_decode", self.chk_exp_hw.isChecked())
        self.s.set("export/hdr", self.cmb_hdr.currentData())
        self.s.set("mcp/enabled", self.chk_mcp.isChecked())
        self.s.set("mcp/port", self.sp_port.value())
        self.accept()
