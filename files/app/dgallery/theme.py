"""Dark / light / system colour themes.

All colours used by the app live here. Style sheets are written as templates with
@name tokens (e.g. "background:@panel;"), filled in from the current palette. Widgets
styled through style() are restyled automatically when the theme changes, and custom
painted widgets read their colours with qc() at paint time.
"""
from __future__ import annotations

import re
import weakref

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QPalette

PALETTES = {
    "dark": {
        "window": "#181818",       # main window background
        "panel": "#1b1b1b",        # top bars, side panels
        "panel2": "#161616",       # album list, status bar
        "base": "#121212",         # gallery grid background
        "canvas": "#101010",       # behind photos and video
        "surface": "#2a2a2a",      # buttons, combo boxes
        "surface_hover": "#353535",
        "border": "#3a3a3a",
        "text": "#eeeeee",
        "text2": "#cccccc",        # secondary text
        "dim": "#999999",          # hints
        "muted": "#777777",
        "disabled": "#666666",
        "accent": "#1f5fae",
        "accent_hover": "#2a6fc4",
        "accent_border": "#2d7be0",
        "accent_text": "#9cc8ff",
        "danger": "#7a1f1a",
        "danger_hover": "#93271f",
        "danger_border": "#b0352c",
        "warn": "#e0a040",
        "hover": "#262626",
        "tile": "#262626",         # thumbnail placeholder
        "tooltip": "#2b2b2b",
        "tooltip_border": "#555555",
        "slider_groove": "#444444",
        "slider_handle": "#ffffff",
        "strip": "#2d2d2d",        # timeline strip background
        # tracks (advanced editor): darker than the controls, lighter than the window
        "track_video": "#34373b",
        "track_audio": "#323844",
        "track_header": "#222428",
        "ruler": "#202124",
        "ruler_text": "#a0a0a0",
        "clip_video": "#4f6077",
        "clip_image": "#6a5a86",
        "clip_audio": "#3f6f7f",
        "clip_text": "#f2f2f2",
    },
    "light": {
        "window": "#f3f3f3",
        "panel": "#e9e9e9",
        "panel2": "#efefef",
        "base": "#fafafa",
        "canvas": "#dcdcdc",
        "surface": "#ffffff",
        "surface_hover": "#f0f4fa",
        "border": "#c4c4c4",
        "text": "#1d1d1d",
        "text2": "#333333",
        "dim": "#666666",
        "muted": "#7a7a7a",
        "disabled": "#a8a8a8",
        "accent": "#2f74d0",
        "accent_hover": "#3d82de",
        "accent_border": "#2565ba",
        "accent_text": "#1f5fae",
        "danger": "#d9534a",
        "danger_hover": "#e2645b",
        "danger_border": "#b8423a",
        "warn": "#b06a00",
        "hover": "#e2e8f0",
        "tile": "#e2e2e2",
        "tooltip": "#ffffff",
        "tooltip_border": "#b0b0b0",
        "slider_groove": "#c8c8c8",
        "slider_handle": "#ffffff",
        "strip": "#d6d6d6",
        "track_video": "#c9ccd0",
        "track_audio": "#c3cad6",
        "track_header": "#dedfe2",
        "ruler": "#e4e5e7",
        "ruler_text": "#555555",
        "clip_video": "#7d97b8",
        "clip_image": "#9c88bd",
        "clip_audio": "#6ea2b3",
        "clip_text": "#ffffff",
    },
}

MODES = [("system", "Follow Windows"), ("dark", "Dark"), ("light", "Light")]

_TOKEN = re.compile(r"@([a-z_0-9]+)")


class _Notifier(QObject):
    changed = Signal()


_notifier = _Notifier()
changed = _notifier.changed            # connect to repaint custom widgets
_mode = "dark"                         # resolved: "dark" | "light"
_styled: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def name() -> str:
    """The resolved theme in use: 'dark' or 'light'."""
    return _mode


def is_dark() -> bool:
    return _mode == "dark"


def c(key: str) -> str:
    return PALETTES[_mode][key]


def qc(key: str, alpha: int | None = None) -> QColor:
    col = QColor(PALETTES[_mode][key])
    if alpha is not None:
        col.setAlpha(alpha)
    return col


def css(template: str) -> str:
    return _TOKEN.sub(lambda m: PALETTES[_mode].get(m.group(1), m.group(0)), template)


def style(widget, template: str):
    """Set a themed style sheet that follows theme changes."""
    _styled[widget] = template
    widget.setStyleSheet(css(template))


def _system_mode() -> str:
    try:
        from PySide6.QtGui import QGuiApplication
        hints = QGuiApplication.styleHints()
        if hints.colorScheme() == Qt.ColorScheme.Light:
            return "light"
    except Exception:
        pass
    return "dark"


def resolve(setting: str) -> str:
    if setting in ("dark", "light"):
        return setting
    return _system_mode()


def _palette() -> QPalette:
    p = QPalette()
    g = lambda k: QColor(c(k))
    p.setColor(QPalette.Window, g("window"))
    p.setColor(QPalette.WindowText, g("text"))
    p.setColor(QPalette.Base, g("surface"))
    p.setColor(QPalette.AlternateBase, g("hover"))
    p.setColor(QPalette.ToolTipBase, g("tooltip"))
    p.setColor(QPalette.ToolTipText, g("text"))
    p.setColor(QPalette.Text, g("text"))
    p.setColor(QPalette.Button, g("surface"))
    p.setColor(QPalette.ButtonText, g("text"))
    p.setColor(QPalette.Highlight, g("accent"))
    p.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    p.setColor(QPalette.PlaceholderText, g("muted"))
    p.setColor(QPalette.Disabled, QPalette.Text, g("disabled"))
    p.setColor(QPalette.Disabled, QPalette.ButtonText, g("disabled"))
    p.setColor(QPalette.Disabled, QPalette.WindowText, g("disabled"))
    return p


APP_CSS = """
QToolTip { color: @text; background-color: @tooltip; border: 1px solid @tooltip_border; padding: 5px; border-radius: 4px; }
QMenu { background: @panel; color: @text; border: 1px solid @border; }
QMenu::item:selected { background: @accent; color: white; }
"""


def apply(setting: str | None = None):
    """Apply a theme ('system' | 'dark' | 'light') to the whole app and restyle registered widgets."""
    global _mode
    from PySide6.QtWidgets import QApplication
    from .settings import settings
    if setting is None:
        setting = settings().get("ui/theme")
    _mode = resolve(setting)
    app = QApplication.instance()
    if app is not None:
        app.setStyle("Fusion")
        app.setPalette(_palette())
        app.setStyleSheet(css(APP_CSS))
    for w, tpl in list(_styled.items()):
        try:
            w.setStyleSheet(css(tpl))
        except RuntimeError:          # widget already deleted on the C++ side
            pass
    changed.emit()
    if app is not None:
        for w in app.allWidgets():
            w.update()


def follow_system(app):
    """Re-apply when Windows switches between dark and light (only matters for 'system')."""
    try:
        def on_change(*_):
            from .settings import settings
            if settings().get("ui/theme") == "system":
                apply("system")
        app.styleHints().colorSchemeChanged.connect(on_change)
    except Exception:
        pass
