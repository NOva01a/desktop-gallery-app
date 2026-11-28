"""AI control (MCP) in the app: the controller, the top-bar status button, the activity
log window and the client setup text. The server itself is in mcp_server.py, the tools
in mcp_tools.py, and the Settings page in settings_dialog.py."""
from __future__ import annotations

import json
import os
import sys
import time

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel, QMenu, QPushButton, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QHeaderView)

from . import icons, theme
from .mcp_server import DEFAULT_PORT, PATH, McpServer, new_token
from .settings import settings


def server_url(port: int) -> str:
    return f"http://127.0.0.1:{port}{PATH}"


def bridge_command() -> tuple[str, str]:
    """(python.exe, mcp_bridge.py) for clients that start a local program (Claude Desktop).
    The app runs with pythonw.exe, which has no console; the bridge needs python.exe."""
    exe = sys.executable
    d, name = os.path.split(exe)
    if name.lower() == "pythonw.exe":
        exe = os.path.join(d, "python.exe")
    bridge = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "mcp_bridge.py"))
    return exe, bridge


def claude_desktop_config(port: int, token: str) -> str:
    exe, bridge = bridge_command()
    cfg = {"mcpServers": {"desktop-gallery": {
        "command": exe, "args": [bridge],
        "env": {"DG_MCP_URL": server_url(port), "DG_MCP_TOKEN": token}}}}
    return json.dumps(cfg, indent=2)


def http_client_config(port: int, token: str) -> str:
    return (f"Server type: Streamable HTTP\n"
            f"URL: {server_url(port)}\n"
            f"Header: Authorization: Bearer {token}")


# =====================================================================================
class McpController(QObject):
    """Starts / stops the server from the settings and owns the status button."""

    def __init__(self, window):
        super().__init__(window)
        self.w = window
        from .mcp_tools import make_tools
        self.server = McpServer(make_tools(window), self)
        self.server.stateChanged.connect(self._update_button)
        self._log_dialog = None

        b = QToolButton()
        b.setAutoRaise(True)
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        b.setPopupMode(QToolButton.InstantPopup)
        icons.set_icon(b, "plug", 18)
        m = QMenu(b)
        self.act_pause = QAction("Pause AI control", m)
        self.act_pause.setToolTip("While paused, connected AI apps can't use any tools. Nothing is disconnected.")
        self.act_pause.triggered.connect(lambda: self.server.set_paused(not self.server.paused))
        act_log = QAction("Activity log…", m)
        act_log.setToolTip("Every tool the AI used, and every refused connection attempt")
        act_log.triggered.connect(self.show_log)
        act_off = QAction("Turn AI control off", m)
        act_off.setToolTip("Stops the server and disconnects every AI app. Turn it on again in Settings.")
        act_off.triggered.connect(self.turn_off)
        act_set = QAction("AI control settings…", m)
        act_set.triggered.connect(lambda: self.w.open_settings(page="AI control"))
        for a in (self.act_pause, act_log, None, act_off, act_set):
            m.addSeparator() if a is None else m.addAction(a)
        m.setToolTipsVisible(True)
        b.setMenu(m)
        self.button = b
        self._tick = QTimer(self)                # "connected" fades after the AI app goes quiet
        self._tick.setInterval(5000)
        self._tick.timeout.connect(self._update_button)
        self._tick.start()
        theme.changed.connect(self._update_button)
        self.apply_settings()

    # ------------------------------------------------------------ settings
    def apply_settings(self):
        s = settings()
        if not s.get("mcp/enabled"):
            if self.server.running:
                self.server.stop()
            self._update_button()
            return
        token = s.get("mcp/token")
        if not token:
            token = new_token()
            s.set("mcp/token", token)
        port = s.get("mcp/port") or DEFAULT_PORT
        same = port == self.server.port and token == self.server._token
        if not (self.server.running or self.server.starting) or not same:
            self.server.start(port, token)
        self._update_button()

    def turn_off(self):
        settings().set("mcp/enabled", False)
        self.apply_settings()

    def shutdown(self):
        self.server.stop()

    # ------------------------------------------------------------ status button
    def _update_button(self):
        b, srv = self.button, self.server
        if not srv.running:
            if srv.starting:
                b.setText("AI control: starting…")
                b.setToolTip(srv.error)
                theme.style(b, "QToolButton{color:@dim;}")
                b.show()
            elif srv.error and settings().get("mcp/enabled"):
                b.setText("AI control: error")
                b.setToolTip(f"AI control couldn't start.\n{srv.error}")
                theme.style(b, "QToolButton{color:@danger;}")
                b.show()
            else:
                b.hide()
            return
        b.show()
        self.act_pause.setText("Resume AI control" if srv.paused else "Pause AI control")
        clients = srv.connected_clients()
        if srv.paused:
            b.setText("AI paused")
            theme.style(b, "QToolButton{color:@warn;}")
        elif clients:
            b.setText("AI connected")
            theme.style(b, "QToolButton{color:@accent;font-weight:600;}")
        else:
            b.setText("AI control on")
            theme.style(b, "QToolButton{color:@dim;}")
        who = ", ".join(clients) if clients else "none right now"
        b.setToolTip("AI control (MCP) is on. AI apps on this PC that have the access key can look at what's "
                     "open.\nThey can't change, save, export or delete anything.\n\n"
                     f"Connected: {who}\nClick for pause, the activity log and settings.")

    # ------------------------------------------------------------ activity log
    def show_log(self):
        if self._log_dialog is None:
            self._log_dialog = ActivityDialog(self.server, self.w)
        self._log_dialog.show()
        self._log_dialog.raise_()
        self._log_dialog.activateWindow()


class ActivityDialog(QDialog):
    def __init__(self, server: McpServer, parent=None):
        super().__init__(parent)
        self.setWindowTitle("AI activity log")
        self.resize(760, 420)
        self.server = server
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Time", "App", "What happened", "Details"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.header().setSectionResizeMode(2, QHeaderView.Stretch)
        self.tree.setToolTip("Newest at the top. Red lines are refused requests or failed tool calls.")
        info = QLabel("Everything AI apps did through AI control since the app started (last 500 entries).")
        theme.style(info, "color:@dim;")
        b_copy = QPushButton("Copy"); b_copy.setToolTip("Copy the whole log as text")
        b_copy.clicked.connect(self._copy)
        b_close = QPushButton("Close"); b_close.setToolTip("Close this window (the log keeps recording)")
        b_close.clicked.connect(self.close)
        row = QHBoxLayout(); row.addStretch(1); row.addWidget(b_copy); row.addWidget(b_close)
        lay = QVBoxLayout(self)
        lay.addWidget(info); lay.addWidget(self.tree, 1); lay.addLayout(row)
        for e in server.log.snapshot():
            self._add(e)
        server.log.added.connect(self._add)
        for i in (0, 1):
            self.tree.resizeColumnToContents(i)

    def _add(self, e: dict):
        it = QTreeWidgetItem([time.strftime("%H:%M:%S", time.localtime(e["time"])), e["client"], e["text"],
                              e["detail"]])
        if not e["ok"]:
            for col in range(4):
                it.setForeground(col, theme.qc("danger"))
        it.setToolTip(3, e["detail"])
        self.tree.insertTopLevelItem(0, it)

    def _copy(self):
        lines = [time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e["time"])) + "\t"
                 + "\t".join((e["client"], e["text"], e["detail"])) for e in self.server.log.snapshot()]
        QApplication.clipboard().setText("\n".join(lines))
