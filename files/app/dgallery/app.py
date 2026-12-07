"""Main window: gallery grid, viewer and editors."""
from __future__ import annotations

import datetime as dt
import os
import sys
from pathlib import Path

from PySide6.QtCore import QItemSelectionModel, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPixmap, QPainter, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout,
                               QLabel, QMainWindow, QMenu, QMessageBox, QPushButton, QSlider, QSplitter,
                               QStackedWidget, QTabBar, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                               QWidget)

from . import icons, theme
from .editors import PhotoEditor, VideoEditor
from .gallery_view import GalleryModel, GalleryView, forget_backup_cache, ITEM_ROLE
from .library import MediaItem, Scanner, _exif_date, folder_labels, root_of
from .thumbs import ThumbnailLoader
from .utils import APP_NAME, has_backup, media_kind, natural_key, restore_backup
from .viewer import MediaViewer

GALLERY_CSS = """
QFrame#bar { background: @panel; }
QFrame#bar QLabel { color: @text2; }
QPushButton { background:@surface; color:@text; border:1px solid @border; border-radius:5px; padding:6px 12px; }
QPushButton:hover { background:@surface_hover; }
QComboBox { background:@surface; color:@text; border:1px solid @border; border-radius:5px; padding:4px 8px; }
QTreeWidget#albums { background:@panel2; color:@text2; border:none; font-size:13px; outline:0; }
QTreeWidget#albums::item { padding:6px 4px; border-radius:5px; }
QTreeWidget#albums::item:selected { background:@accent; color:white; }
QTreeWidget#albums::item:hover:!selected { background:@hover; }
QTreeWidget#albums::branch { background:@panel2; }
"""

TABS_CSS = """
QFrame#tabs { background: @panel2; border-bottom: 1px solid @border; }
QTabBar { background: transparent; }
QTabBar::tab { background: transparent; color: @dim; padding: 9px 22px; border: none; font-size: 13px; }
QTabBar::tab:selected { color: @text; border-bottom: 3px solid @accent_border; font-weight: bold; }
QTabBar::tab:hover:!selected { color: @text; background: @hover; }
QToolButton { border-radius: 5px; padding: 4px; } QToolButton:hover { background: @surface_hover; }
"""

FAV_KEY = "\x00favourites"


def make_icon() -> QIcon:
    ico = Path(__file__).with_name("app.png")
    if ico.exists():
        return QIcon(str(ico))
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor(31, 95, 174)); p.setPen(Qt.NoPen)
    p.drawRoundedRect(4, 4, 56, 56, 14, 14)
    p.setBrush(QColor(255, 255, 255))
    p.drawEllipse(38, 14, 10, 10)
    from PySide6.QtGui import QPolygon
    from PySide6.QtCore import QPoint
    p.drawPolygon(QPolygon([QPoint(10, 50), QPoint(26, 26), QPoint(38, 42), QPoint(44, 34), QPoint(54, 50)]))
    p.end()
    return QIcon(pm)


class MainWindow(QMainWindow):
    TAB_GALLERY, TAB_EDIT, TAB_EXPORT = range(3)

    def __init__(self, start_folder: str | None = None):
        super().__init__()
        from .updates import version_label
        self.app_title = f"{APP_NAME} {version_label()}"     # e.g. "Desktop Gallery 0.7.0 (test build 7)"
        self.setWindowTitle(self.app_title)
        self.setWindowIcon(make_icon())
        self.resize(1440, 920)
        self.settings = QSettings()
        self.roots: list[str] = []            # the folders added to the gallery (each with its subfolders)
        self.hidden: dict[str, set] = {}      # root -> subfolders taken off the list (relative; "" = top level)
        self.all_items: list[MediaItem] = []
        self.visible_items: list[MediaItem] = []

        self.loader = ThumbnailLoader(self)
        self.model = GalleryModel(self.loader, self)
        self.scanner = Scanner(self)
        self.scanner.scanned.connect(self._scanned)

        # ---------------- gallery page
        bar = QFrame(); bar.setObjectName("bar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(10, 6, 10, 6)
        b_open = QPushButton("Add folder…"); b_open.clicked.connect(self.choose_folder)
        icons.set_icon(b_open, "plus", 18)
        b_open.setToolTip("Add a folder of photos, videos and music to the gallery (Ctrl+O).\n"
                          "Add as many folders as you like, from any drive. Their subfolders are included.\n"
                          "Nothing is copied or moved: the gallery shows the files where they are.")
        self.b_remove = QPushButton("Remove"); icons.set_icon(self.b_remove, "close", 16)
        self.b_remove.setToolTip("Take the selected folders off the list (Delete). The files themselves stay\n"
                                 "where they are on disk; nothing is deleted.\n"
                                 "Ctrl+click or Shift+click in the list to select several folders.")
        self.b_remove.clicked.connect(self.remove_selected_folders)
        self.b_remove.setEnabled(False)
        b_refresh = QPushButton(); icons.set_icon(b_refresh, "refresh", 18)
        b_refresh.setToolTip("Rescan all folders (F5)"); b_refresh.clicked.connect(self.rescan)
        self.lbl_root = QLabel("No folders added")
        self.cmb_kind = QComboBox()
        for label, k in (("All media", "all"), ("Photos", "photo"), ("Videos", "video"), ("Audio", "audio")):
            self.cmb_kind.addItem(label, k)
        self.cmb_kind.setToolTip("Show everything, or only photos, videos or audio")
        self.cmb_kind.currentIndexChanged.connect(self.apply_filter)
        self.cmb_group = QComboBox()
        self.cmb_group.addItem("Group by day", "day"); self.cmb_group.addItem("Group by month", "month")
        self.cmb_group.addItem("Group by year", "year")
        self.cmb_group.setCurrentIndex(max(0, self.cmb_group.findData(self.settings.value("gallery/group", "day"))))
        self.cmb_group.setToolTip("How to group the timeline: by day, month or year")
        self.cmb_group.currentIndexChanged.connect(self.apply_filter)
        self.size_slider = QSlider(Qt.Horizontal)
        self.size_slider.setRange(80, 360)
        self.size_slider.setFixedWidth(110)
        self.size_slider.setToolTip("Thumbnail size (Ctrl + mouse wheel)")
        bl.addWidget(b_open); bl.addWidget(self.b_remove); bl.addWidget(b_refresh); bl.addSpacing(8)
        bl.addWidget(self.lbl_root, 1)
        bl.addWidget(self.cmb_kind); bl.addWidget(self.cmb_group)
        bl.addWidget(QLabel("  Size")); bl.addWidget(self.size_slider)

        self.albums = QTreeWidget(); self.albums.setObjectName("albums")
        self.albums.setFixedWidth(250)
        self.albums.setHeaderHidden(True)
        self.albums.setIndentation(14)
        self.albums.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.albums.setToolTip("Favourites, the folders you added and their subfolders. Click one to show only its\n"
                               "items; Ctrl+click or Shift+click to show (or remove) several at once.\n"
                               "Delete takes the selected folders off the list (the files stay on disk).")
        self.albums.itemSelectionChanged.connect(self._albums_selected)
        self.albums.itemExpanded.connect(lambda it: self._expanded.add(it.data(0, Qt.UserRole)))
        self.albums.itemCollapsed.connect(lambda it: self._expanded.discard(it.data(0, Qt.UserRole)))
        self.albums.setContextMenuPolicy(Qt.CustomContextMenu)
        self.albums.customContextMenuRequested.connect(self._albums_menu)
        self._expanded: set = set()
        sc_del = QShortcut(QKeySequence(Qt.Key_Delete), self.albums)
        sc_del.setContext(Qt.WidgetShortcut)
        sc_del.activated.connect(self.remove_selected_folders)

        self.grid = GalleryView(self.model)
        self.grid.openItem.connect(self.open_item)
        self.grid.favouriteToggled.connect(lambda _it: self._favourites_changed())
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self._grid_menu)
        self.size_slider.valueChanged.connect(self.grid.set_cell_size)
        self.size_slider.setValue(int(self.settings.value("gallery/cell", 170)))

        self.empty = QWidget()
        el = QVBoxLayout(self.empty)
        lbl = QLabel("Add a folder of photos, videos and music to get started.\n\n"
                     "You can add several folders from different drives, or drag folders onto this window.")
        lbl.setAlignment(Qt.AlignCenter); theme.style(lbl, "color:@dim;font-size:15px;")
        b2 = QPushButton("Add folder…"); b2.clicked.connect(self.choose_folder); b2.setFixedWidth(200)
        icons.set_icon(b2, "plus", 18)
        b2.setToolTip("Add a folder of photos, videos and music to the gallery (Ctrl+O)")
        el.addStretch(1); el.addWidget(lbl); el.addSpacing(12); el.addWidget(b2, 0, Qt.AlignCenter); el.addStretch(1)
        self.grid_stack = QStackedWidget()
        self.grid_stack.addWidget(self.empty)
        self.grid_stack.addWidget(self.grid)
        self.lbl_scanning = QLabel("Scanning…")

        split = QSplitter()
        split.addWidget(self.albums)
        split.addWidget(self.grid_stack)
        split.setStretchFactor(1, 1)
        split.setHandleWidth(1)

        gallery = QWidget()
        gl = QVBoxLayout(gallery)
        gl.setContentsMargins(0, 0, 0, 0); gl.setSpacing(0)
        gl.addWidget(bar); gl.addWidget(split, 1)
        theme.style(gallery, GALLERY_CSS)
        self.gallery_page = gallery

        # ---------------- viewer, editors, export
        self.viewer = MediaViewer()
        self.viewer.thumb_lookup = lambda p: self.model.pixmaps.get(p)
        self.viewer.backRequested.connect(self.show_gallery)
        self.viewer.editRequested.connect(self.edit_item)
        self.viewer.fullscreenToggled.connect(self.toggle_fullscreen)
        self.viewer.fileCreated.connect(self._file_created)
        self.viewer.reverted.connect(self._reverted)
        self.viewer.favouriteChanged.connect(lambda _p: self._favourites_changed())
        self.photo_editor = PhotoEditor()
        self.video_editor = VideoEditor()
        for ed in (self.photo_editor, self.video_editor):
            ed.closed.connect(self._editor_closed)
            ed.saved.connect(self._editor_saved)
        self.video_editor.frameSaved.connect(self._frame_saved_in_editor)
        self.video_editor.advancedRequested.connect(self.to_advanced)
        self.video_editor.exportRequested.connect(lambda: self.set_tab(self.TAB_EXPORT))
        from .project_editor import ProjectEditor
        self.project_editor = ProjectEditor(self.loader, lambda: list(self.all_items))
        self.project_editor.simpleRequested.connect(self._project_to_simple)
        self.project_editor.exportRequested.connect(lambda: self.set_tab(self.TAB_EXPORT))
        from .export_page import ExportPage
        self.export_page = ExportPage(self)
        self.export_page.goEdit.connect(lambda: self.set_tab(self.TAB_EDIT))
        self.export_page.fileExported.connect(self._exported)

        self.gallery_stack = QStackedWidget()
        self.gallery_stack.addWidget(gallery)
        self.gallery_stack.addWidget(self.viewer)
        self.edit_empty = self._make_edit_empty()
        self.edit_stack = QStackedWidget()
        for w in (self.edit_empty, self.photo_editor, self.video_editor, self.project_editor):
            self.edit_stack.addWidget(w)
        self.pages = QStackedWidget()
        for w in (self.gallery_stack, self.edit_stack, self.export_page):
            self.pages.addWidget(w)

        # ---------------- tabs at the top
        self.tabs_bar = QFrame(); self.tabs_bar.setObjectName("tabs")
        theme.style(self.tabs_bar, TABS_CSS)
        tl = QHBoxLayout(self.tabs_bar); tl.setContentsMargins(6, 0, 8, 0)
        self.tabbar = QTabBar()
        self.tabbar.setDrawBase(False)
        self.tabbar.setExpanding(False)
        for text, icon, tip in (("Gallery", "image", "Browse and view your photos, videos and music (Ctrl+1)"),
                                ("Edit", "edit", "Edit a photo or video, or work on a video project (Ctrl+2)"),
                                ("Export", "export", "Save what you're editing as a video file, with presets (Ctrl+3)")):
            i = self.tabbar.addTab(text)
            self.tabbar.setTabToolTip(i, tip)
        self._tab_icons = ("image", "edit", "export")
        self._retheme_tabs()
        theme.changed.connect(self._retheme_tabs)
        self.tabbar.currentChanged.connect(self._tab_changed)
        b_settings = QToolButton(); icons.set_icon(b_settings, "settings", 22)
        b_settings.setToolTip("Settings: theme, cache folder, GPU acceleration, export options (Ctrl+,)")
        b_settings.setAutoRaise(True)
        b_settings.clicked.connect(self.open_settings)
        from .mcp_ui import McpController
        self.mcp = McpController(self)          # AI control (MCP): off unless turned on in Settings
        from .updates import startup as _update_startup
        QTimer.singleShot(1000, lambda: _update_startup(self))   # last update's result; optional check
        tl.addWidget(self.tabbar); tl.addStretch(1); tl.addWidget(self.mcp.button); tl.addWidget(b_settings)

        central = QWidget()
        cl = QVBoxLayout(central); cl.setContentsMargins(0, 0, 0, 0); cl.setSpacing(0)
        cl.addWidget(self.tabs_bar); cl.addWidget(self.pages, 1)
        self.setCentralWidget(central)
        theme.style(self.statusBar(), "QStatusBar{background:@panel2;color:@dim;}")
        self.statusBar().addPermanentWidget(self.lbl_scanning)
        self.lbl_scanning.hide()

        sc = lambda key, fn, w=None: QShortcut(QKeySequence(key), w or self, fn,
                                               context=Qt.WidgetWithChildrenShortcut if w else Qt.WindowShortcut)
        sc("F5", self.rescan, self.gallery_stack)
        sc("Ctrl+O", self.choose_folder, self.gallery_stack)
        sc("Ctrl+,", self.open_settings)
        sc("Ctrl+1", lambda: self.set_tab(self.TAB_GALLERY))
        sc("Ctrl+2", lambda: self.set_tab(self.TAB_EDIT))
        sc("Ctrl+3", lambda: self.set_tab(self.TAB_EXPORT))
        # housekeeping in the background: trim the cache, find out which GPU encoders work
        from . import cache, encoders
        import threading
        cache.enforce_limit_in_background()
        threading.Thread(target=encoders.detect, daemon=True).start()
        self.setAcceptDrops(True)

        geo = self.settings.value("window/geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        if start_folder:                        # e.g. tests: show just this folder, don't change the saved list
            self.roots = [os.path.normpath(start_folder)]
            self._save_roots = False
        else:
            self.roots = self._load_roots()
            self.hidden = self._load_hidden()
        if self.roots:
            QTimer.singleShot(0, self._roots_changed)

    def _retheme_tabs(self):
        for i, name in enumerate(self._tab_icons):
            self.tabbar.setTabIcon(i, icons.icon(name, "text2", checked_white=False))
        self.tabbar.setIconSize(QSize(18, 18))

    def _make_edit_empty(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        title = QLabel("Nothing open for editing")
        theme.style(title, "color:@text;font-size:20px;font-weight:bold;")
        txt = QLabel("Open a photo or video in the Gallery and press <b>Edit</b> for quick edits,\n"
                     "or start a video project to combine clips, photos, titles and music on tracks.")
        txt.setTextFormat(Qt.RichText)
        theme.style(txt, "color:@dim;font-size:13px;")
        b_new = QPushButton("New video project"); icons.set_icon(b_new, "new", 18)
        b_new.setToolTip("Start an empty project with two video and two audio tracks")
        b_new.clicked.connect(self.new_project)
        b_open = QPushButton("Open video project…"); icons.set_icon(b_open, "folder_open", 18)
        b_open.setToolTip("Open a project you saved before (.dgproj)")
        b_open.clicked.connect(self.open_project_dialog)
        b_gal = QPushButton("Go to the Gallery"); icons.set_icon(b_gal, "image", 18)
        b_gal.clicked.connect(lambda: self.set_tab(self.TAB_GALLERY))
        self.btn_continue = QPushButton(); icons.set_icon(self.btn_continue, "film", 18)
        self.btn_continue.setToolTip("Go back to the video project you were working on")
        self.btn_continue.clicked.connect(self._continue_project)
        row = QHBoxLayout(); row.addStretch(1)
        for b in (self.btn_continue, b_new, b_open, b_gal):
            row.addWidget(b)
        row.addStretch(1)
        for x in (title, txt):
            x.setAlignment(Qt.AlignCenter)
        lay.addStretch(1); lay.addWidget(title); lay.addSpacing(8); lay.addWidget(txt); lay.addSpacing(18)
        lay.addLayout(row); lay.addStretch(1)
        theme.style(w, "QPushButton{background:@surface;color:@text;border:1px solid @border;border-radius:6px;"
                       "padding:9px 16px;font-size:13px;} QPushButton:hover{background:@surface_hover;}")
        return w

    def _update_edit_empty(self):
        pe = self.project_editor
        has = any(True for _ in pe.project.all_clips())
        self.btn_continue.setVisible(has)
        if has:
            self.btn_continue.setText(f"Continue “{pe.project.name}”" + (" •" if pe.dirty else ""))

    def _continue_project(self):
        self.edit_stack.setCurrentWidget(self.project_editor)
        self.project_editor.assets.reload()
        self.project_editor.setFocus()

    # ------------------------------------------------------------ tabs
    def set_tab(self, i: int):
        self.tabbar.setCurrentIndex(i)

    def _tab_changed(self, i: int):
        prev = self.pages.currentIndex()
        if prev == self.TAB_EDIT and i != self.TAB_EDIT:
            self.video_editor.view.pause()
            self.project_editor.pause()
        if prev == self.TAB_GALLERY and i != self.TAB_GALLERY:
            self.viewer.stop_media()
        self.pages.setCurrentIndex(i)
        if i == self.TAB_GALLERY and self.gallery_stack.currentWidget() is self.viewer:
            self.viewer.reload_current()
        if i == self.TAB_EXPORT:
            self.export_page.refresh()
        if i == self.TAB_EDIT:
            self._update_edit_empty()
            w = self.edit_stack.currentWidget()
            if w is self.project_editor:
                self.project_editor.assets.reload()
            w.setFocus()

    def edit_target(self):
        w = self.edit_stack.currentWidget()
        if w is self.project_editor:
            return "project", self.project_editor
        if w is self.video_editor and self.video_editor.path:
            return "video", self.video_editor
        return None, None

    # ------------------------------------------------------------ settings
    def open_settings(self, page: str | None = None):
        from .canvas import gpu_drawing_available
        from .settings_dialog import SettingsDialog
        from .settings import settings
        from . import cache
        dlg = SettingsDialog(self, gl_available=gpu_drawing_available(), page=page)
        dlg.cacheCleared.connect(self._cache_cleared)
        if dlg.exec():
            self.mcp.apply_settings()
            self.loader.pool.setMaxThreadCount(settings().thumb_threads())
            cache.enforce_limit_in_background()
            theme.apply()
            self.project_editor.engine.set_max_side(settings().preview_max_side())
        if getattr(dlg, "wants_updates", False):
            from .updates import show
            QTimer.singleShot(0, lambda: show(self))

    def _cache_cleared(self, which: str):
        kinds = ("photo",) if which == "photos" else ("video", "audio")
        self.loader.clear_queue()
        for it in self.all_items:
            if it.kind in kinds:
                self.model.pixmaps.pop(it.path, None)
                self.model.failed.discard(it.path)
        self.grid.viewport().update()

    # ------------------------------------------------------------ library
    _save_roots = True

    def _load_roots(self) -> list[str]:
        import json
        raw = self.settings.value("library/folders")
        roots = []
        if raw:
            try:
                roots = [os.path.normpath(r) for r in json.loads(raw) if isinstance(r, str) and r]
            except (ValueError, TypeError):
                roots = []
        elif self.settings.value("library/root"):           # before 0.7.3: one open folder
            roots = [os.path.normpath(self.settings.value("library/root"))]
        out = []
        for r in roots:
            if os.path.normcase(r) not in {os.path.normcase(x) for x in out}:
                out.append(r)
        return out

    def _store_roots(self):
        import json
        if self._save_roots:
            self.settings.setValue("library/folders", json.dumps(self.roots))
            self.settings.setValue("library/hidden_subfolders",
                                   json.dumps({r: sorted(v) for r, v in self.hidden.items() if v and r in self.roots}))

    def _load_hidden(self) -> dict:
        import json
        try:
            raw = json.loads(self.settings.value("library/hidden_subfolders") or "{}")
            return {os.path.normpath(r): {os.path.normpath(x) if x else "" for x in v if isinstance(x, str)}
                    for r, v in raw.items() if isinstance(v, list)}
        except (ValueError, TypeError, AttributeError):
            return {}

    def _is_hidden(self, root, album) -> bool:
        return os.path.normcase(album) in {os.path.normcase(h) for h in self.hidden.get(root, ())}

    def choose_folder(self):
        start = self.roots[-1] if self.roots else str(Path.home() / "Pictures")
        d = QFileDialog.getExistingDirectory(self, "Add a folder to the gallery", start)
        if d:
            self.add_folder(d)

    def add_folder(self, folder: str) -> bool:
        folder = os.path.normpath(folder)
        if not os.path.isdir(folder):
            return False
        inside = root_of(folder, self.roots)
        if inside is not None:
            rel = os.path.relpath(folder, inside)
            rel = "" if rel == "." else rel
            hid = self.hidden.get(inside, set())
            back = {h for h in hid if os.path.normcase(h) == os.path.normcase(rel) or (not rel) or
                    os.path.normcase(h).startswith(os.path.normcase(rel) + os.sep)}
            if back:                          # adding a subfolder that was taken off the list: show it again
                hid -= back
                self._roots_changed()
                return True
            if os.path.normcase(inside) != os.path.normcase(folder):
                QMessageBox.information(self, "Add folder", f"{folder}\n\nis already in the gallery: it's inside\n"
                                                            f"{inside}\n\nwhich includes its subfolders.")
            self._select_root(inside)
            return False
        nested = [r for r in self.roots if root_of(r, [folder])]
        if nested:
            # the new folder contains folders already on the list: it replaces them
            self.roots = [r for r in self.roots if r not in nested]
        self.roots.append(folder)
        self._pending_select = folder
        self._roots_changed()
        return True

    def remove_folders(self, folders):
        drop = {os.path.normcase(f) for f in folders}
        self.roots = [r for r in self.roots if os.path.normcase(r) not in drop]
        self.hidden = {r: v for r, v in self.hidden.items() if r in self.roots}
        self._roots_changed()

    def hide_subfolders(self, subs):
        """Take subfolders ((root, relative path) pairs) off the list. Their files stay on disk."""
        for root, rel in subs:
            if root in self.roots:
                self.hidden.setdefault(root, set()).add(rel)
        self._roots_changed()

    def show_hidden_subfolders(self, root):
        self.hidden.pop(root, None)
        self._roots_changed()

    def _selected_roots(self) -> list[str]:
        out = []
        for li in self.albums.selectedItems():
            key = li.data(0, Qt.UserRole)
            if isinstance(key, tuple) and key[0] == "root" and key[1] not in out:
                out.append(key[1])
        return out

    def _selected_subs(self) -> list[tuple[str, str]]:
        """Selected subfolder rows, leaving out those whose added folder is selected too."""
        roots = set(self._selected_roots())
        out = []
        for li in self.albums.selectedItems():
            key = li.data(0, Qt.UserRole)
            if isinstance(key, tuple) and key[0] == "dir" and key[1] not in roots and key[1:] not in out:
                out.append(key[1:])
        return out

    def remove_selected_folders(self):
        roots, subs = self._selected_roots(), self._selected_subs()
        if not roots and not subs:
            return
        lines = list(roots) + [os.path.join(r, a) if a else f"{r}  (only the files directly in it)" for r, a in subs]
        n = len(lines)
        shown = "\n".join(lines[:12]) + (f"\n… and {n - 12} more" if n > 12 else "")
        q = (f"Take {'this folder' if n == 1 else f'these {n} folders'} off the gallery list?\n\n{shown}\n\n"
             "The files stay where they are on disk; nothing is deleted.")
        if subs:
            q += ("\n\nA removed subfolder only hides its own files, not its subfolders. To bring removed "
                  "subfolders back, right-click the folder they belong to.")
        if QMessageBox.question(self, "Remove from the gallery", q) == QMessageBox.Yes:
            for r, a in subs:
                self.hidden.setdefault(r, set()).add(a)
            if roots:
                self.remove_folders(roots)
            else:
                self._roots_changed()

    def _albums_menu(self, pos):
        li = self.albums.itemAt(pos)
        if li is None:
            m = QMenu(self)
            m.addAction("Add folder…", self.choose_folder)
            m.exec(self.albums.viewport().mapToGlobal(pos))
            return
        if not li.isSelected():
            self.albums.setCurrentItem(li)
        key = li.data(0, Qt.UserRole)
        m = QMenu(self)
        n = len(self._selected_roots()) + len(self._selected_subs())
        if n:
            m.addAction("Remove from the list (Delete)" if n == 1 else
                        f"Remove {n} folders from the list (Delete)", self.remove_selected_folders)
        if isinstance(key, tuple):
            path = key[1] if key[0] == "root" else os.path.join(key[1], key[2])
            m.addAction("Show in Explorer", lambda: self._show_in_folder(path, select=False))
            nh = len(self.hidden.get(key[1], ()))
            if nh:
                m.addAction(f"Show removed subfolders again ({nh})",
                            lambda r=key[1]: self.show_hidden_subfolders(r))
        m.addSeparator()
        m.addAction("Add folder…", self.choose_folder)
        m.exec(self.albums.viewport().mapToGlobal(pos))

    def _roots_changed(self):
        self._store_roots()
        if not self.roots:
            self.lbl_root.setText("No folders added")
            self.lbl_root.setToolTip("")
        elif len(self.roots) == 1:
            self.lbl_root.setText(self.roots[0])
            self.lbl_root.setToolTip(self.roots[0])
        else:
            self.lbl_root.setText(f"{len(self.roots)} folders")
            self.lbl_root.setToolTip("\n".join(self.roots))
        self.loader.clear_queue()
        if not self.roots:
            self.all_items = []
            self._rebuild_albums()
            self.apply_filter()
            return
        self.rescan()

    def rescan(self):
        if not self.roots:
            return
        self.lbl_scanning.show()
        forget_backup_cache()
        from . import favourites
        favourites.forget_cache()
        self.scanner.scan(list(self.roots), {r: set(v) for r, v in self.hidden.items()})

    def _scanned(self, roots, items):
        if list(roots) != self.roots:
            return
        self.lbl_scanning.hide()
        self.all_items = items
        self._rebuild_albums()
        self.apply_filter()

    def root_labels(self) -> dict[str, str]:
        return folder_labels(self.roots)

    def _album_keys(self) -> list:
        return [li.data(0, Qt.UserRole) for li in self.albums.selectedItems()]

    def _select_root(self, root):
        for i in range(self.albums.topLevelItemCount()):
            li = self.albums.topLevelItem(i)
            if li.data(0, Qt.UserRole) == ("root", root):
                self.albums.setCurrentItem(li)
                return

    def _albums_selected(self):
        self.b_remove.setEnabled(bool(self._selected_roots() or self._selected_subs()))
        self.apply_filter()

    def _rebuild_albums(self):
        from . import favourites
        keep = set(self._album_keys())
        want = getattr(self, "_pending_select", None)
        self._pending_select = None
        if want:
            keep = {("root", want)}
        counts: dict = {}
        root_counts: dict = {}
        for it in self.all_items:
            counts[(it.root, it.album)] = counts.get((it.root, it.album), 0) + 1
            root_counts[it.root] = root_counts.get(it.root, 0) + 1
        n_fav = sum(1 for it in self.all_items if favourites.is_favourite(it.path))
        self.albums.blockSignals(True)
        self.albums.clear()
        top = QTreeWidgetItem([f"All items   ({len(self.all_items)})"])
        top.setData(0, Qt.UserRole, None)
        top.setToolTip(0, "Everything in all the folders you added")
        fav = QTreeWidgetItem([f"Favourites   ({n_fav})"])
        fav.setIcon(0, icons.icon("star_on", "warn"))
        fav.setData(0, Qt.UserRole, FAV_KEY)
        fav.setToolTip(0, "Everything you starred. Click the star on a thumbnail (or press Ctrl+D in the viewer)\n"
                          "to add or remove a favourite.")
        self.albums.addTopLevelItem(top)
        self.albums.addTopLevelItem(fav)
        labels = self.root_labels()
        # same-named folders (D:\Videos, E:\Videos): show the folder above too, so you can tell them apart
        names = [os.path.basename(r).lower() for r in self.roots]
        shown = {r: (f"{os.path.basename(r)} — {os.path.basename(os.path.dirname(r)) or os.path.dirname(r)}"
                     if names.count(os.path.basename(r).lower()) > 1 else labels[r]) for r in self.roots}
        selected = []
        if None in keep or not keep:
            selected.append(top)
        if FAV_KEY in keep:
            selected.append(fav)
        for root in sorted(self.roots, key=lambda r: natural_key(shown[r])):
            missing = not os.path.isdir(root)
            text = f"{shown[root]}   ({root_counts.get(root, 0)})" + ("   — not found" if missing else "")
            ri = QTreeWidgetItem([text])
            ri.setIcon(0, icons.icon("folder", "warn" if missing else "text2"))
            ri.setData(0, Qt.UserRole, ("root", root))
            ri.setToolTip(0, root + ("\n\nThis folder can't be found right now (unplugged drive?). "
                                     "It stays on the list." if missing else
                                     "\n\nEverything in this folder and its subfolders. Right-click or press "
                                     "Delete to take it off the list.")
                          + (f"\n\n{len(self.hidden[root])} subfolder(s) taken off the list. Right-click to "
                             "show them again." if self.hidden.get(root) else ""))
            f = ri.font(0); f.setBold(True); ri.setFont(0, f)
            self.albums.addTopLevelItem(ri)
            if ("root", root) in keep:
                selected.append(ri)
            subs = sorted({a for (r, a) in counts if r == root}, key=natural_key)
            if subs and subs != [""]:
                for album in subs:
                    ci = QTreeWidgetItem([f"{album or '(top level)'}   ({counts[(root, album)]})"])
                    ci.setIcon(0, icons.icon("folder", "dim"))
                    ci.setData(0, Qt.UserRole, ("dir", root, album))
                    ci.setToolTip(0, (os.path.join(root, album) if album else
                                      f"{root}\n\nOnly the files directly in this folder, not in its subfolders")
                                  + "\n\nRight-click or press Delete to take it off the list (only its own files; "
                                    "its subfolders stay).")
                    ri.addChild(ci)
                    if ("dir", root, album) in keep:
                        selected.append(ci)
                        self._expanded.add(("root", root))
            ri.setExpanded(("root", root) in self._expanded)
        self.albums.clearSelection()
        for li in selected:
            li.setSelected(True)
        if selected:
            self.albums.setCurrentItem(selected[0], 0, QItemSelectionModel.NoUpdate)
        else:
            top.setSelected(True)
        self.albums.blockSignals(False)
        self.b_remove.setEnabled(bool(self._selected_roots() or self._selected_subs()))

    def _favourites_changed(self):
        self._rebuild_albums()
        if FAV_KEY in self._album_keys():
            self.apply_filter()
        self.grid.viewport().update()

    def apply_filter(self):
        from . import favourites
        kind = self.cmb_kind.currentData()
        group = self.cmb_group.currentData()
        self.settings.setValue("gallery/group", group)
        keys = self._album_keys()
        show_all = not keys or None in keys
        fav = FAV_KEY in keys
        roots = {k[1] for k in keys if isinstance(k, tuple) and k[0] == "root"}
        dirs = {(k[1], k[2]) for k in keys if isinstance(k, tuple) and k[0] == "dir"}

        def wanted(it):
            return (show_all or it.root in roots or (it.root, it.album) in dirs
                    or (fav and favourites.is_favourite(it.path)))
        items = [it for it in self.all_items if (kind == "all" or it.kind == kind) and wanted(it)]
        self.visible_items = items
        self.model.set_items(items, group)
        self.grid_stack.setCurrentWidget(self.grid if self.roots else self.empty)
        n_p = sum(1 for i in items if i.kind == "photo")
        n_v = sum(1 for i in items if i.kind == "video")
        n_a = len(items) - n_p - n_v
        self.statusBar().showMessage(f"{len(items)} items  ·  {n_p} photos  ·  {n_v} videos  ·  {n_a} audio")

    def _make_item(self, path: str, date_from: MediaItem | None = None) -> MediaItem | None:
        kind = media_kind(path)
        root = root_of(path, self.roots)
        if not kind or root is None:
            return None                     # outside the gallery folders
        st = os.stat(path)
        date = (_exif_date(path) if kind == "photo" else None) or (date_from.date if date_from else None) \
            or dt.datetime.fromtimestamp(st.st_mtime)
        try:
            rel = os.path.relpath(os.path.dirname(path), root)
        except ValueError:
            return None
        return MediaItem(path, kind, date, st.st_size, st.st_mtime, "" if rel == "." else rel, root=root)

    def _insert(self, it: MediaItem):
        if self._is_hidden(it.root, it.album):
            return
        self.all_items = [x for x in self.all_items if x.path != it.path] + [it]
        self.all_items.sort(key=lambda x: (x.date, x.path), reverse=True)
        self._rebuild_albums()
        self.apply_filter()

    def _find(self, path) -> MediaItem | None:
        return next((x for x in self.all_items if os.path.normcase(x.path) == os.path.normcase(path)), None)

    # ------------------------------------------------------------ navigation
    def show_gallery(self):
        if self.isFullScreen():
            self.toggle_fullscreen()
        self.viewer.stop_media()
        cur = self.viewer.current()
        self.gallery_stack.setCurrentWidget(self.gallery_page)
        self.set_tab(self.TAB_GALLERY)
        if cur:
            self.grid.scroll_to_item(cur)
        self.grid.setFocus()

    def open_item(self, it: MediaItem):
        self.gallery_stack.setCurrentWidget(self.viewer)
        self.set_tab(self.TAB_GALLERY)
        self.viewer.open(self.visible_items, it)

    def _simple_editor_busy(self) -> bool:
        """True if the user wants to keep their unsaved simple edit (and so cancels what they asked)."""
        for ed in (self.photo_editor, self.video_editor):
            if self.edit_stack.currentWidget() is ed and ed.path and ed.is_dirty():
                r = QMessageBox.question(self, "Unsaved edits",
                                         f"You have unsaved edits to {Path(ed.path).name}. Discard them?",
                                         QMessageBox.Discard | QMessageBox.Cancel)
                if r != QMessageBox.Discard:
                    return True
        return False

    def edit_item(self, it: MediaItem):
        if self.isFullScreen():
            self.toggle_fullscreen()
        if it.kind == "audio":
            self._edit_audio(it.path)
            return
        if self._simple_editor_busy():
            self.set_tab(self.TAB_EDIT)
            return
        self.viewer.stop_media()
        try:
            for ed in (self.photo_editor, self.video_editor):
                ed.teardown()
            if it.kind == "photo":
                self.photo_editor.open(it.path)
                self.edit_stack.setCurrentWidget(self.photo_editor)
            else:
                self.video_editor.open(it.path)
                self.edit_stack.setCurrentWidget(self.video_editor)
            self.set_tab(self.TAB_EDIT)
            self.edit_stack.currentWidget().setFocus()
        except Exception as e:
            QMessageBox.critical(self, "Can't edit", f"Couldn't open {it.name} for editing:\n{e}")
            self._editor_closed()

    def _edit_audio(self, path):
        """Audio is edited on a project's audio track."""
        pe = self.project_editor
        if self.edit_stack.currentWidget() is not pe or not any(True for _ in pe.project.all_clips()):
            if not pe.maybe_save():
                return
            from . import project as P
            pe.set_project(P.Project.new(Path(path).stem))
        self.viewer.stop_media()
        self.edit_stack.setCurrentWidget(pe)
        self.set_tab(self.TAB_EDIT)
        pe.add_files([path], pe.project.audio_tracks()[0], None)

    def new_project(self):
        pe = self.project_editor
        if self.edit_stack.currentWidget() is pe and not pe.maybe_save():
            return
        if self._simple_editor_busy():
            return
        from . import project as P
        pe.set_project(P.Project.new())
        self.edit_stack.setCurrentWidget(pe)
        self.set_tab(self.TAB_EDIT)

    def open_project_dialog(self):
        pe = self.project_editor
        from .settings import settings
        f, _ = QFileDialog.getOpenFileName(self, "Open video project", settings().get("project/last_dir") or str(Path.home()),
                                           "Video projects (*.dgproj)")
        if f:
            self.open_project(f)

    def open_project(self, f: str):
        pe = self.project_editor
        if self.edit_stack.currentWidget() is pe and not pe.maybe_save():
            return
        if self._simple_editor_busy():
            return
        if pe.open_path(f):
            self.edit_stack.setCurrentWidget(pe)
            self.set_tab(self.TAB_EDIT)

    def to_advanced(self):
        """Simple video editor -> advanced: carry the edits over into a project."""
        ve = self.video_editor
        pe = self.project_editor
        if any(True for _ in pe.project.all_clips()) and pe.dirty:
            if not pe.maybe_save():
                return
        from .media_probe import project_from_simple
        ve.commit()
        try:
            pr = project_from_simple(ve.path, ve.st.clone(), dict(ve.view.info))
        except Exception as e:
            QMessageBox.critical(self, "Advanced editor", f"Couldn't switch to the advanced editor:\n{e}")
            return
        ve.teardown()
        ve.path = None
        pe.set_project(pr, dirty=True)
        self.edit_stack.setCurrentWidget(pe)
        pe.show_toast("Your edits are now clips on the tracks. Save the project to carry on later (Ctrl+S).")

    def _project_to_simple(self, path: str):
        it = self._find(path)
        try:
            self.video_editor.open(path)
        except Exception as e:
            QMessageBox.critical(self, "Can't edit", f"Couldn't open {Path(path).name}:\n{e}")
            return
        self.edit_stack.setCurrentWidget(self.video_editor)
        if it is not None:
            self.viewer.items = self.visible_items
            self.viewer.index = next((i for i, x in enumerate(self.visible_items) if x.path == it.path), 0)

    def _editor_closed(self):
        self.edit_stack.setCurrentWidget(self.edit_empty)
        self._update_edit_empty()
        if self.viewer.current() is not None:
            self.gallery_stack.setCurrentWidget(self.viewer)
        self.set_tab(self.TAB_GALLERY)

    def _editor_saved(self, path: str, is_new: bool):
        src = self.viewer.current()
        if src is not None and os.path.exists(path):
            try:   # keep the file's place in the timeline
                os.utime(path, (src.mtime, src.mtime))
            except OSError:
                pass
        forget_backup_cache(path)
        self.edit_stack.setCurrentWidget(self.edit_empty)
        self._update_edit_empty()
        self.gallery_stack.setCurrentWidget(self.viewer)
        self.set_tab(self.TAB_GALLERY)
        if is_new:
            it = self._make_item(path, date_from=src)
            if it:
                self._insert(it)
                self.viewer.open(self.visible_items, it)
                self.viewer.show_toast(f"Saved as {Path(path).name}")
                return
        existing = self._find(path)
        if existing:
            existing.size = os.path.getsize(path)
            self.model.refresh_path(path)
        self.viewer.reload_current()
        self.viewer.show_toast("Saved · original kept (use “Revert to original” to undo)")

    def _exported(self, path: str):
        it = self._make_item(path)
        if it:
            self._insert(it)

    def _file_created(self, path: str):
        src = self.viewer.current()
        if src is not None:
            try:
                os.utime(path, (src.mtime, src.mtime))
            except OSError:
                pass
        it = self._make_item(path, date_from=src)
        if it:
            cur = self.viewer.current()
            self._insert(it)
            # keep the viewer on the same item with the refreshed list
            self.viewer.items = self.visible_items
            if cur:
                self.viewer.index = next((i for i, x in enumerate(self.visible_items) if x.path == cur.path), 0)

    def _frame_saved_in_editor(self, path: str):
        self._file_created(path)
        QMessageBox.information(self, "Frame saved", f"Saved {Path(path).name} next to the video.")

    def _reverted(self, path: str):
        forget_backup_cache(path)
        it = self._find(path)
        if it:
            it.size = os.path.getsize(path)
        self.model.refresh_path(path)

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
            if self._was_max:
                self.showMaximized()
            self.viewer.set_chrome_visible(True)
            self.tabs_bar.show()
            self.statusBar().show()
        elif self.pages.currentIndex() == self.TAB_GALLERY and self.gallery_stack.currentWidget() is self.viewer:
            self._was_max = self.isMaximized()
            self.viewer.set_chrome_visible(False)
            self.tabs_bar.hide()
            self.statusBar().hide()
            self.showFullScreen()

    _was_max = False

    # ------------------------------------------------------------ context menu
    def _grid_menu(self, pos):
        from . import favourites
        idx = self.grid.indexAt(pos)
        it = idx.data(ITEM_ROLE) if idx.isValid() else None
        if it is None:
            return
        m = QMenu(self)
        m.addAction("Open", lambda: self.open_item(it))
        m.addAction("Edit" if it.kind != "audio" else "Use in a new video project",
                    lambda: (self.open_item(it), self.edit_item(it)))
        fav = favourites.is_favourite(it.path)
        m.addAction("Remove from Favourites" if fav else "Add to Favourites",
                    lambda: (favourites.set_favourite(it.path, not fav), self._favourites_changed()))
        m.addAction("Add to the video project", lambda: self._add_to_project(it))
        m.addAction("Show in folder", lambda: self._show_in_folder(it.path))
        if has_backup(Path(it.path)):
            m.addSeparator()
            m.addAction("Revert to original", lambda: self._revert(it))
        m.exec(self.grid.viewport().mapToGlobal(pos))

    def _add_to_project(self, it):
        pe = self.project_editor
        if self.edit_stack.currentWidget() is not pe:
            if self._simple_editor_busy():
                return
            self.edit_stack.setCurrentWidget(pe)
        self.set_tab(self.TAB_EDIT)
        pe.add_files([it.path], None, None)

    def _show_in_folder(self, path, select=True):
        import subprocess
        if sys.platform == "win32":
            if select:
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            else:
                subprocess.Popen(["explorer", os.path.normpath(path)])

    def _revert(self, it: MediaItem):
        if QMessageBox.question(self, "Revert to original", f"Restore the original of {it.name}?") == QMessageBox.Yes:
            restore_backup(Path(it.path))
            self._reverted(it.path)

    # ------------------------------------------------------------ misc events
    def dragEnterEvent(self, ev):
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        for url in ev.mimeData().urls():
            p = url.toLocalFile()
            if p.lower().endswith(".dgproj"):
                self.open_project(p)
                return
            if os.path.isdir(p):
                folders = [u.toLocalFile() for u in ev.mimeData().urls() if os.path.isdir(u.toLocalFile())]
                for f in folders:
                    self.add_folder(f)
                self.set_tab(self.TAB_GALLERY)
                return
            if media_kind(p):
                if root_of(p, self.roots) is None:
                    self.add_folder(os.path.dirname(p))
                QTimer.singleShot(800, lambda p=p: self._open_path_when_ready(p))
                return

    def _open_path_when_ready(self, p, tries=20):
        it = self._find(p)
        if it:
            self.open_item(it)
        elif tries:
            QTimer.singleShot(300, lambda: self._open_path_when_ready(p, tries - 1))

    def keyPressEvent(self, ev):
        if self.gallery_stack.currentWidget() is self.viewer and ev.key() == Qt.Key_Escape and self.isFullScreen():
            self.toggle_fullscreen()
            return
        super().keyPressEvent(ev)

    def closeEvent(self, ev):
        for ed in (self.photo_editor, self.video_editor):
            if self.edit_stack.currentWidget() is ed and ed.path and ed.is_dirty():
                r = QMessageBox.question(self, "Quit", "You have unsaved edits. Quit anyway?")
                if r != QMessageBox.Yes:
                    ev.ignore()
                    return
        if not self.project_editor.maybe_save():
            ev.ignore()
            return
        if self.export_page.busy():
            r = QMessageBox.question(self, "Quit", "Videos are still being exported. Stop them and quit?")
            if r != QMessageBox.Yes:
                ev.ignore()
                return
        self.settings.setValue("window/geometry", self.saveGeometry())
        self.settings.setValue("gallery/cell", self.grid.cell)
        self.export_page.shutdown()
        self.viewer.stop_media()
        self.video_editor.shutdown()
        self.photo_editor.shutdown()
        self.mcp.shutdown()
        self.project_editor.shutdown()
        self.scanner.shutdown()
        self.loader.pool.clear()
        self.loader.pool.waitForDone(2000)
        super().closeEvent(ev)


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("DesktopGallery.App")
        except Exception:
            pass
    QApplication.setOrganizationName("DesktopGallery")
    QApplication.setApplicationName(APP_NAME)
    from .settings import apply_startup_environment
    apply_startup_environment()          # GPU decoding on/off must be decided before Qt Multimedia loads
    app = QApplication(sys.argv)
    app.setWindowIcon(make_icon())
    theme.apply()
    theme.follow_system(app)
    start = sys.argv[1] if len(sys.argv) > 1 else None
    if start and start.lower().endswith(".dgproj") and os.path.isfile(start):
        w = MainWindow(None)
        w.show()
        QTimer.singleShot(300, lambda: w.open_project(start))
        sys.exit(app.exec())
    if start and os.path.isfile(start):
        start_file = start
        start = os.path.dirname(start)
    else:
        start_file = None
    w = MainWindow(start)
    w.show()
    if start_file:
        QTimer.singleShot(500, lambda: w._open_path_when_ready(start_file))
    sys.exit(app.exec())
