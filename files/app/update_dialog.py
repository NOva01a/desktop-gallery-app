"""The "Updates" window shared by the apps, plus the start-up hooks.

    open_updates(cfg, prefs, parent, request_quit)   shows the window
    on_startup(cfg, prefs, parent, request_quit)     call once after the main window is shown:
                                                     reports the last update, tidies up, and
                                                     checks for updates if the user turned that on

prefs: an object with get(key, default) and set(key, value), backed by the app's settings.
request_quit: closes the main window the normal way (so unsaved-work prompts still appear)
and returns True if it closed.
"""
from __future__ import annotations

import threading
import time

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QVBoxLayout)

import app_updater as U

K_CHANNEL, K_AUTO, K_OFFLINE, K_LAST = "update/channel", "update/check_on_start", "update/offline", "update/last_check"


def _bool(v) -> bool:
    return v is True or str(v).lower() in ("1", "true", "yes")


class _Worker(QObject):
    done = Signal(object, object)       # result, error text
    progress = Signal(int, int)

    def run(self, fn):
        def go():
            try:
                res = fn(lambda got, total: self.progress.emit(got, total))
                self.done.emit(res, None)
            except U.UpdateError as e:
                self.done.emit(None, str(e))
            except Exception as e:      # never crash the app over an update problem
                self.done.emit(None, f"Unexpected problem: {type(e).__name__}: {e}")
        threading.Thread(target=go, daemon=True).start()


class UpdateDialog(QDialog):
    def __init__(self, cfg: U.UpdateConfig, prefs, parent=None, request_quit=None, release=None):
        super().__init__(parent)
        self.cfg, self.prefs, self.request_quit = cfg, prefs, request_quit
        self.info = U.read_build_info(cfg.app_dir)
        self.release: U.Release | None = None
        self.setWindowTitle(f"{cfg.app_name} updates")
        self.setMinimumWidth(560)

        lay = QVBoxLayout(self)
        self.lbl_installed = QLabel(f"Installed: {U.describe(self.info)}")
        self.lbl_installed.setWordWrap(True)
        lay.addWidget(self.lbl_installed)

        f = QFormLayout()
        self.cmb = QComboBox()
        branch = (self.info or {}).get("branch") or "main"
        self.cmb.addItem("Stable releases", "stable")
        self.cmb.addItem(f"Test builds ({branch})", "test")
        self.cmb.setToolTip("Stable: versions published as releases.\n"
                            f"Test builds: the newest build of the '{branch}' branch, for trying changes "
                            "before they're released.")
        default = "test" if (self.info or {}).get("channel") == "test" else "stable"
        i = self.cmb.findData(prefs.get(K_CHANNEL, default))
        self.cmb.setCurrentIndex(i if i >= 0 else 0)
        self.cmb.currentIndexChanged.connect(self._channel_changed)
        f.addRow("Get:", self.cmb)
        lay.addLayout(f)

        self.chk_auto = QCheckBox("Check for updates when the app starts")
        self.chk_auto.setChecked(_bool(prefs.get(K_AUTO, False)))
        self.chk_auto.setToolTip("Off by default. When on, the app asks GitHub once at start-up whether there's\n"
                                 "a newer version, and tells you. Nothing is installed without your OK.")
        self.chk_auto.toggled.connect(lambda on: prefs.set(K_AUTO, on))
        self.chk_off = QCheckBox("Never connect to the internet")
        self.chk_off.setChecked(_bool(prefs.get(K_OFFLINE, False)))
        self.chk_off.setToolTip("Turns update checks off completely. The app then never connects to the internet.")
        self.chk_off.toggled.connect(self._offline_changed)
        lay.addWidget(self.chk_auto)
        lay.addWidget(self.chk_off)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.lbl_status)
        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setPlaceholderText("What's new appears here after checking.")
        self.notes.setMaximumHeight(170)
        self.notes.setToolTip("Release notes of the newest version")
        lay.addWidget(self.notes)
        self.bar = QProgressBar()
        self.bar.hide()
        lay.addWidget(self.bar)

        row = QHBoxLayout()
        self.b_check = QPushButton("Check now")
        self.b_check.setToolTip("Ask GitHub whether there's a newer version (nothing is installed yet)")
        self.b_check.clicked.connect(self.check)
        self.b_update = QPushButton("Update and restart")
        self.b_update.setToolTip(f"Download the new version, check it, close {cfg.app_name}, swap in the new\n"
                                 "files and start it again. Your settings and other files aren't touched.")
        self.b_update.clicked.connect(self.update_now)
        self.b_page = QPushButton("Open release page")
        self.b_page.setToolTip("Open the release on GitHub in your browser (full setup download and notes)")
        self.b_page.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.release.page_url)) if self.release
                                    else None)
        row.addWidget(self.b_check)
        row.addWidget(self.b_update)
        row.addWidget(self.b_page)
        row.addStretch(1)
        lay.addLayout(row)

        row = QHBoxLayout()
        prev = U.previous_build(cfg)
        self.b_back = QPushButton(f"Go back to the previous version ({U.describe(prev)})" if prev
                                  else "Go back to the previous version")
        self.b_back.setToolTip("Swap back to the version you had before the last update.\n"
                               "You can update forward again afterwards.")
        self.b_back.setEnabled(prev is not None and self.info is not None)
        self.b_back.clicked.connect(self.roll_back)
        b_close = QPushButton("Close")
        b_close.clicked.connect(self.close)
        row.addWidget(self.b_back)
        row.addStretch(1)
        row.addWidget(b_close)
        lay.addLayout(row)

        self._busy = False
        self._refresh()
        if release is not None:
            self._show_release(release)

    # ------------------------------------------------------------------ state
    def _refresh(self):
        off = self.chk_off.isChecked()
        installed = self.info is not None
        self.b_check.setEnabled(installed and not off and not self._busy)
        self.cmb.setEnabled(not off and not self._busy)
        self.chk_auto.setEnabled(not off)
        can = (installed and not off and not self._busy and self.release is not None
               and U.compare(self.info, self.release) == "newer" and not U.needs_setup(self.info, self.release))
        self.b_update.setEnabled(can)
        self.b_page.setEnabled(self.release is not None)
        if not installed:
            self.lbl_status.setText("This copy wasn't installed from a GitHub build, so it can't update itself. "
                                    "Install it with the setup from the release page.")
        elif off and not self._busy:
            self.lbl_status.setText("Update checks are off. The app doesn't connect to the internet.")

    def _channel_changed(self):
        self.prefs.set(K_CHANNEL, self.cmb.currentData())
        self.release = None
        self.notes.clear()
        self.lbl_status.setText("")
        self._refresh()

    def _offline_changed(self, on):
        self.prefs.set(K_OFFLINE, on)
        if on:
            self.prefs.set(K_AUTO, False)
            self.chk_auto.setChecked(False)
            self.release = None
        else:
            self.lbl_status.setText("")
        self._refresh()

    # ------------------------------------------------------------------ check
    def check(self):
        channel = self.cmb.currentData()
        branch = (self.info or {}).get("branch") or "main"
        self._busy = True
        self.lbl_status.setText("Checking GitHub…")
        self._refresh()
        w = _Worker(self)
        w.done.connect(self._checked)
        w.run(lambda _p: U.fetch_release(self.cfg, channel, branch))
        self._worker = w

    def _checked(self, rel, err):
        self._busy = False
        self.prefs.set(K_LAST, int(time.time()))
        if err:
            self.release = None
            self.lbl_status.setText(err)
        else:
            self._show_release(rel)
        self._refresh()

    def _show_release(self, rel: U.Release):
        self.release = rel
        cmp = U.compare(self.info, rel)
        self.notes.setPlainText(rel.notes or "(no notes)")
        if cmp == "newer" and U.needs_setup(self.info, rel):
            self.lbl_status.setText(f"{rel.label()} is available, but it needs updated libraries, so it can't be "
                                    "installed from inside the app. Open the release page and run the full setup "
                                    "(pick this same folder to update it).")
        elif cmp == "newer":
            self.lbl_status.setText(f"{rel.label()} is available.")
        elif cmp == "same":
            self.lbl_status.setText(f"You have the newest version: {rel.label()}.")
        else:
            self.lbl_status.setText(f"The newest {'test build' if rel.channel == 'test' else 'release'} is "
                                    f"{rel.label()}, which is older than what you have.")
        self._refresh()

    # ------------------------------------------------------------------ update
    def update_now(self):
        rel = self.release
        if rel is None:
            return
        if QMessageBox.question(
                self, self.windowTitle(),
                f"Update {self.cfg.app_name} to {rel.label()}?\n\n"
                f"It downloads and checks the new version first. Then {self.cfg.app_name} closes, the files "
                "are swapped and it starts again. If you have unsaved work, you'll be asked about it.\n\n"
                "The current version is kept, so you can go back to it.") != QMessageBox.Yes:
            return
        self._busy = True
        self.bar.setRange(0, max(1, rel.size))
        self.bar.setValue(0)
        self.bar.show()
        self.lbl_status.setText("Downloading and checking…")
        self._refresh()
        w = _Worker(self)
        w.progress.connect(lambda got, total: self.bar.setValue(got))
        w.done.connect(self._staged)
        w.run(lambda p: U.download_and_stage(self.cfg, rel, p))
        self._worker = w

    def _staged(self, new, err):
        self._busy = False
        self.bar.hide()
        if err:
            self.lbl_status.setText(err)
            self._refresh()
            return
        self.lbl_status.setText("Ready. Closing to finish the update…")
        self._finish(lambda: U.start_update(self.cfg, new))

    def roll_back(self):
        prev = U.previous_build(self.cfg)
        if QMessageBox.question(
                self, self.windowTitle(),
                f"Go back to {U.describe(prev)}?\n\n{self.cfg.app_name} closes, swaps back and starts again. "
                "The current version is kept, so you can update forward again later.") != QMessageBox.Yes:
            return
        self._finish(lambda: U.start_rollback(self.cfg))

    def _finish(self, start_helper):
        self.hide()
        closed = self.request_quit() if self.request_quit else True
        if not closed:
            self.show()
            self.lbl_status.setText("The app didn't close, so nothing was changed. Check for updates again when "
                                    "you're ready.")
            self._refresh()
            return
        try:
            start_helper()
        except (U.UpdateError, OSError) as e:
            QMessageBox.warning(None, self.windowTitle(), f"The update couldn't start: {e}\nNothing was changed.")
        QApplication.quit()


# ===================================================================================== hooks
def open_updates(cfg, prefs, parent=None, request_quit=None, release=None):
    dlg = UpdateDialog(cfg, prefs, parent, request_quit, release)
    dlg.exec()


def on_startup(cfg, prefs, parent, request_quit=None):
    res = U.take_result(cfg)
    if res:
        info = U.read_build_info(cfg.app_dir)
        if res.get("ok"):
            what = "Updated to" if res.get("mode") == "update" else "Went back to"
            QTimer.singleShot(300, lambda: QMessageBox.information(parent, cfg.app_name,
                                                                   f"{what} {U.describe(info)}."))
        else:
            QTimer.singleShot(300, lambda: QMessageBox.warning(
                parent, cfg.app_name, f"The update didn't finish: {res.get('message')}\n\n"
                                      f"You're still on {U.describe(info)}."))
    QTimer.singleShot(15000, lambda: _quiet(U.cleanup, cfg))
    if _bool(prefs.get(K_OFFLINE, False)) or not _bool(prefs.get(K_AUTO, False)) or not U.is_installed(cfg):
        return
    info = U.read_build_info(cfg.app_dir)
    channel = prefs.get(K_CHANNEL, "test" if info.get("channel") == "test" else "stable")
    branch = info.get("branch") or "main"
    w = _Worker(parent)

    def done(rel, err):
        prefs.set(K_LAST, int(time.time()))
        if rel is not None and U.compare(info, rel) == "newer":
            box = QMessageBox(QMessageBox.Information, cfg.app_name,
                              f"{cfg.app_name} {rel.label()} is available.", parent=parent)
            box.setInformativeText("Open the updates window to see what's new and install it?")
            box.setStandardButtons(QMessageBox.Open | QMessageBox.Close)
            if box.exec() == QMessageBox.Open:
                open_updates(cfg, prefs, parent, request_quit, rel)
    w.done.connect(done)
    QTimer.singleShot(4000, lambda: w.run(lambda _p: U.fetch_release(cfg, channel, branch)))
    parent._update_worker = w


def _quiet(fn, *a):
    try:
        fn(*a)
    except Exception:
        pass
