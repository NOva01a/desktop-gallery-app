"""Line icons drawn from small SVGs and recoloured to match the theme.

Each icon is a 24x24 SVG using "currentColor". It is rendered in the theme's text colour
(and a dimmer colour when disabled), so icons stay visible in both dark and light themes.
Buttons given an icon with set_icon() are refreshed automatically when the theme changes.
"""
from __future__ import annotations

import math
import weakref

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from . import theme

_S = 'fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"'


def _gear() -> str:
    pts = []
    teeth, r1, r2 = 8, 7.2, 9.6
    for i in range(teeth * 4):
        a = (i / (teeth * 4)) * 2 * math.pi
        r = r2 if (i % 4) in (1, 2) else r1
        pts.append(f"{12 + r * math.cos(a):.2f},{12 + r * math.sin(a):.2f}")
    return f'<polygon points="{" ".join(pts)}"/><circle cx="12" cy="12" r="3"/>'


SVG = {
    "play": '<polygon points="7,4 20,12 7,20" fill="currentColor"/>',
    "pause": '<rect x="6" y="4" width="4" height="16" rx="1" fill="currentColor" stroke="none"/>'
             '<rect x="14" y="4" width="4" height="16" rx="1" fill="currentColor" stroke="none"/>',
    "back5": '<path d="M3 12a9 9 0 1 0 3-6.7"/><polyline points="3,3 3,8 8,8"/>'
             '<text x="12" y="15.5" font-size="8" font-family="Arial" font-weight="bold" text-anchor="middle" '
             'fill="currentColor" stroke="none">5</text>',
    "fwd5": '<path d="M21 12a9 9 0 1 1-3-6.7"/><polyline points="21,3 21,8 16,8"/>'
            '<text x="12" y="15.5" font-size="8" font-family="Arial" font-weight="bold" text-anchor="middle" '
            'fill="currentColor" stroke="none">5</text>',
    "frame_prev": '<polygon points="17,5 8,12 17,19" fill="currentColor"/><line x1="6" y1="5" x2="6" y2="19"/>',
    "frame_next": '<polygon points="7,5 16,12 7,19" fill="currentColor"/><line x1="18" y1="5" x2="18" y2="19"/>',
    "loop": '<path d="M17 2l4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14"/>'
            '<path d="M7 22l-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/>',
    "volume": '<polygon points="11,5 6,9 2,9 2,15 6,15 11,19" fill="currentColor"/>'
              '<path d="M15.5 8.5a5 5 0 0 1 0 7"/><path d="M19 5a10 10 0 0 1 0 14"/>',
    "mute": '<polygon points="11,5 6,9 2,9 2,15 6,15 11,19" fill="currentColor"/>'
            '<line x1="22" y1="9" x2="16" y2="15"/><line x1="16" y1="9" x2="22" y2="15"/>',
    "camera": '<path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"/>'
              '<circle cx="12" cy="13" r="4"/>',
    "fullscreen": '<path d="M8 3H5a2 2 0 0 0-2 2v3"/><path d="M21 8V5a2 2 0 0 0-2-2h-3"/>'
                  '<path d="M3 16v3a2 2 0 0 0 2 2h3"/><path d="M16 21h3a2 2 0 0 0 2-2v-3"/>',
    "folder": '<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>',
    "folder_open": '<path d="M6 14l1.5-3h14.5l-3 8H3V5a2 2 0 0 1 2-2h4l2 3h7v2"/>',
    "refresh": '<path d="M21 12a9 9 0 1 1-2.6-6.4"/><polyline points="21,3 21,9 15,9"/>',
    "plug": '<path d="M9 2v5M15 2v5"/><path d="M6 7h12v4a6 6 0 0 1-12 0z"/><path d="M12 17v5"/>',
    "settings": _gear(),
    "edit": '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>',
    "info": '<circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="11"/><line x1="12" y1="8" x2="12" y2="8"/>',
    "arrow_left": '<line x1="20" y1="12" x2="4" y2="12"/><polyline points="10,18 4,12 10,6"/>',
    "chev_left": '<polyline points="15,18 9,12 15,6"/>',
    "chev_right": '<polyline points="9,18 15,12 9,6"/>',
    "undo": '<path d="M9 14L4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/>',
    "redo": '<path d="M15 14l5-5-5-5"/><path d="M20 9H9.5a5.5 5.5 0 0 0 0 11H13"/>',
    "revert": '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><polyline points="3,3 3,8 8,8"/>',
    "compare": '<circle cx="12" cy="12" r="9"/><path d="M12 3v18a9 9 0 0 0 0-18z" fill="currentColor"/>',
    "scissors": '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/>'
                '<line x1="20" y1="4" x2="8.1" y2="15.9"/><line x1="14.5" y1="14.5" x2="20" y2="20"/>'
                '<line x1="8.1" y1="8.1" x2="12" y2="12"/>',
    "star": '<polygon points="12,2 15.1,8.3 22,9.3 17,14.1 18.2,21 12,17.8 5.8,21 7,14.1 2,9.3 8.9,8.3"/>',
    "star_on": '<polygon points="12,2 15.1,8.3 22,9.3 17,14.1 18.2,21 12,17.8 5.8,21 7,14.1 2,9.3 8.9,8.3" '
               'fill="currentColor"/>',
    "plus": '<line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/>',
    "trash": '<polyline points="3,6 5,6 21,6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/>'
             '<path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/>',
    "magnet": '<path d="M6 15V7a6 6 0 0 1 12 0v8"/><path d="M6 15a6 6 0 0 0 12 0"/>'
              '<line x1="2.5" y1="11" x2="9.5" y2="11"/><line x1="14.5" y1="11" x2="21.5" y2="11"/>',
    "split": '<line x1="12" y1="2" x2="12" y2="22"/><rect x="2" y="7" width="7" height="10" rx="1"/>'
             '<rect x="15" y="7" width="7" height="10" rx="1"/>',
    "image": '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/>'
             '<polyline points="21,15 16,10 5,21"/>',
    "film": '<rect x="2" y="2" width="20" height="20" rx="2.2"/><line x1="7" y1="2" x2="7" y2="22"/>'
            '<line x1="17" y1="2" x2="17" y2="22"/><line x1="2" y1="12" x2="22" y2="12"/>'
            '<line x1="2" y1="7" x2="7" y2="7"/><line x1="2" y1="17" x2="7" y2="17"/>'
            '<line x1="17" y1="17" x2="22" y2="17"/><line x1="17" y1="7" x2="22" y2="7"/>',
    "music": '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
    "sequence": '<rect x="2" y="6" width="13" height="13" rx="1.5"/><path d="M6 3h13a2 2 0 0 1 2 2v13"/>',
    "export": '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7,10 12,15 17,10"/>'
              '<line x1="12" y1="15" x2="12" y2="3"/>',
    "save": '<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/>'
            '<polyline points="17,21 17,13 7,13 7,21"/><polyline points="7,3 7,8 15,8"/>',
    "close": '<line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>',
    "eye": '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/>',
    "eye_off": '<path d="M17.9 17.9A10 10 0 0 1 12 20c-7 0-11-8-11-8a18.5 18.5 0 0 1 5.1-5.9"/>'
               '<path d="M9.9 4.2A9 9 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.2 3.2"/>'
               '<line x1="1" y1="1" x2="23" y2="23"/>',
    "advanced": '<line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/>'
                '<line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/>'
                '<line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/>'
                '<line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/>'
                '<line x1="17" y1="16" x2="23" y2="16"/>',
    "migrate": '<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>'
               '<polyline points="12,10 15,13 12,16"/><line x1="7" y1="13" x2="15" y2="13"/>',
    "new": '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>'
           '<polyline points="14,2 14,8 20,8"/><line x1="12" y1="18" x2="12" y2="12"/>'
           '<line x1="9" y1="15" x2="15" y2="15"/>',
    "link": '<path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7"/>'
            '<path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7"/>',
    "zoom_in": '<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.6" y2="16.6"/>'
               '<line x1="11" y1="8" x2="11" y2="14"/><line x1="8" y1="11" x2="14" y2="11"/>',
    "zoom_out": '<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.6" y2="16.6"/>'
                '<line x1="8" y1="11" x2="14" y2="11"/>',
    "mark_in": '<polyline points="9,4 5,4 5,20 9,20"/><polygon points="10,8 17,12 10,16" fill="currentColor"/>',
    "mark_out": '<polyline points="15,4 19,4 19,20 15,20"/><polygon points="14,8 7,12 14,16" fill="currentColor"/>',
    "range_cut": '<polyline points="7,4 3,4 3,20 7,20"/><polyline points="17,4 21,4 21,20 17,20"/>'
                 '<line x1="9" y1="9" x2="15" y2="15"/><line x1="15" y1="9" x2="9" y2="15"/>',
}

SVG.update({
    "rotate": '<path d="M20 11a8 8 0 1 0-2.3 6.4"/><polyline points="21,4 21,10 15,10"/>',
    "crop": '<path d="M6 2v14a2 2 0 0 0 2 2h14"/><path d="M18 22V8a2 2 0 0 0-2-2H2"/>',
    "lock": '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
    "grid": '<rect x="3" y="3" width="18" height="18" rx="1"/><line x1="9" y1="3" x2="9" y2="21"/>'
            '<line x1="15" y1="3" x2="15" y2="21"/><line x1="3" y1="9" x2="21" y2="9"/><line x1="3" y1="15" x2="21" y2="15"/>',
    "fit": '<path d="M8 3H5a2 2 0 0 0-2 2v3"/><path d="M21 8V5a2 2 0 0 0-2-2h-3"/>'
           '<path d="M3 16v3a2 2 0 0 0 2 2h3"/><path d="M16 21h3a2 2 0 0 0 2-2v-3"/><rect x="8" y="8" width="8" height="8" rx="1"/>',
})

_cache: dict = {}
_cursors: dict = {}


def cursor(name: str, size: int = 26):
    """A mouse cursor drawn from an icon: white lines with a dark outline, visible on any picture."""
    from PySide6.QtGui import QCursor
    c = _cursors.get((name, size))
    if c is not None:
        return c
    body = SVG[name]
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="-2 -2 28 28">'
           f'<g fill="none" stroke="#000000" stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round">'
           f'{body.replace("currentColor", "#000000")}</g>'
           f'<g fill="none" stroke="#ffffff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
           f'{body.replace("currentColor", "#ffffff")}</g></svg>')
    r = QSvgRenderer(QByteArray(svg.encode()))
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    r.render(p, QRectF(0, 0, size, size))
    p.end()
    c = QCursor(pm, size // 2, size // 2)
    _cursors[(name, size)] = c
    return c
_buttons: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def _render(name: str, color: str, px: int) -> QPixmap:
    key = (name, color, px)
    pm = _cache.get(key)
    if pm is not None:
        return pm
    body = SVG[name].replace("currentColor", color)
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" {_S.replace("currentColor", color)}>{body}</svg>'
    r = QSvgRenderer(QByteArray(svg.encode()))
    pm = QPixmap(px, px)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    r.render(p, QRectF(0, 0, px, px))
    p.end()
    _cache[key] = pm
    return pm


def icon(name: str, color_key: str = "text", checked_white: bool = True) -> QIcon:
    """Theme-coloured icon. Rendered at 1x and 2x for sharp results on high-DPI screens."""
    ic = QIcon()
    col = theme.c(color_key)
    dis = theme.c("disabled")
    for px in (24, 32, 48, 64):
        ic.addPixmap(_render(name, col, px), QIcon.Normal, QIcon.Off)
        ic.addPixmap(_render(name, dis, px), QIcon.Disabled, QIcon.Off)
        ic.addPixmap(_render(name, "#ffffff" if checked_white else col, px), QIcon.Normal, QIcon.On)
    return ic


def set_icon(button, name: str, size: int | None = None, color_key: str = "text"):
    """Give a button a theme-following icon. size = icon size in px."""
    _buttons[button] = (name, color_key)
    button.setIcon(icon(name, color_key))
    if size:
        button.setIconSize(QSize(size, size))


def _retheme():
    _cache.clear()
    for b, (name, ck) in list(_buttons.items()):
        try:
            b.setIcon(icon(name, ck))
        except RuntimeError:
            pass


theme.changed.connect(_retheme)
