"""Side-panel widgets shared by the photo and video editors."""
from __future__ import annotations

import re

from PIL import Image
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSlider,
                               QToolButton, QVBoxLayout, QWidget)

from . import theme
from .editing import ADJUSTMENTS, ASPECTS, FILTERS, EditState, render
from .thumbs import pil_to_qimage

PANEL_CSS = """
QWidget { color: @text2; font-size: 12px; }
QLabel.section { color: @dim; font-size: 11px; text-transform: uppercase; margin-top: 8px; }
QPushButton, QToolButton { background: @surface; border: 1px solid @border; border-radius: 5px; padding: 5px 8px; color: @text; }
QPushButton:hover, QToolButton:hover { background: @surface_hover; }
QPushButton:checked, QToolButton:checked { background: @accent; border-color: @accent_border; color: white; }
QPushButton:disabled { color: @disabled; }
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit { background: @surface; color: @text; border: 1px solid @border; border-radius: 5px; padding: 3px 6px; }
QListWidget { background: @panel2; color: @text2; border: 1px solid @border; border-radius: 4px; }
QCheckBox { color: @text2; }
QSlider::groove:horizontal { height: 4px; background: @slider_groove; border-radius: 2px; }
QSlider::handle:horizontal { background: @slider_handle; border: 1px solid @border; width: 14px; margin: -6px 0; border-radius: 7px; }
QSlider::sub-page:horizontal { background: @accent_border; border-radius: 2px; }
"""


def section(text: str) -> QLabel:
    l = QLabel(text.upper())
    l.setProperty("class", "section")
    theme.style(l, "color:@dim;font-size:10px;letter-spacing:1px;margin-top:10px;")
    return l


class ResetSlider(QSlider):
    """Slider that resets to its default on double-click and reports when the user lets go."""
    def __init__(self, lo, hi, default=0, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self.setRange(lo, hi)
        self.default = default
        self.setValue(default)

    def mouseDoubleClickEvent(self, ev):
        self.setValue(self.default)
        self.sliderReleased.emit()


ADJ_TIPS = {
    "exposure": "Exposure: makes the whole picture lighter or darker, like letting more or less light into the camera.",
    "brightness": "Brightness: lightens or darkens the mid-tones while keeping blacks and whites in place.",
    "contrast": "Contrast: increases or reduces the difference between light and dark areas.",
    "highlights": "Highlights: drag left to recover detail in bright areas (sky, windows), right to brighten them.",
    "shadows": "Shadows: drag right to reveal detail in dark areas, left to deepen them.",
    "saturation": "Saturation: colour intensity. All the way left gives black and white.",
    "temperature": "Temperature: right makes colours warmer (yellow/orange), left makes them cooler (blue).",
    "tint": "Tint: right shifts colours towards magenta, left towards green. Useful for fixing odd lighting.",
    "sharpness": "Sharpness: makes edges and fine detail crisper. Too much can look grainy.",
}

FILTER_TIPS = {
    "Original": "No filter",
    "Vivid": "Vivid: punchier colours and a little more contrast",
    "Warm": "Warm: golden, sunny tones",
    "Cool": "Cool: bluish, crisp tones",
    "Fade": "Fade: soft, washed-out matte look",
    "Vintage": "Vintage: faded, warm, slightly desaturated film look",
    "Dramatic": "Dramatic: strong contrast with deep shadows and muted colour",
    "Mono": "Mono: black and white",
    "Noir": "Noir: high-contrast black and white",
    "Sepia": "Sepia: warm brown old-photo tone",
}

RESET_HINT = "\nDouble-click the slider to reset it."


class ValueEdit(QLineEdit):
    """The value next to a slider: looks like a label; double-click to type a value."""
    submitted = Signal(str)

    def __init__(self, text=""):
        super().__init__(text)
        self.setReadOnly(True)
        self.setFrame(False)
        self.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.setFocusPolicy(Qt.NoFocus)
        self.setContextMenuPolicy(Qt.NoContextMenu)
        self._shown = text
        self._idle_style()
        self.editingFinished.connect(self._finish)

    def _idle_style(self):
        theme.style(self, "QLineEdit{color:@accent_text;background:transparent;border:none;padding:0;}")
        self._fit()

    def _fit(self):
        self.setFixedWidth(max(44, self.fontMetrics().horizontalAdvance(self.text() + "000") + 6))

    def show_value(self, text):
        self._shown = text
        if self.isReadOnly():
            self.setText(text)
            self._fit()

    def mouseDoubleClickEvent(self, ev):
        if self.isReadOnly():
            self.setReadOnly(False)
            self.setFocusPolicy(Qt.StrongFocus)
            theme.style(self, "QLineEdit{color:@text;background:@surface;border:1px solid @accent_border;"
                              "border-radius:3px;padding:0 2px;}")
            self.setFixedWidth(max(64, self.width()))
            self.setFocus(Qt.MouseFocusReason)
            self.selectAll()
            return
        super().mouseDoubleClickEvent(ev)

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key_Escape and not self.isReadOnly():
            self._end(None)
            return
        super().keyPressEvent(ev)

    def _finish(self):
        if not self.isReadOnly():
            self._end(self.text())

    def _end(self, typed):
        self.setReadOnly(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.clearFocus()
        self.setText(self._shown)
        self._idle_style()
        self.deselect()
        if typed is not None:
            self.submitted.emit(typed)


_NUM = re.compile(r"[-+]?\d*[.,]?\d+")


def _number(text: str):
    m = _NUM.search(text or "")
    return float(m.group(0).replace(",", ".")) if m else None


class SliderRow(QWidget):
    changed = Signal(int)
    committed = Signal()

    def __init__(self, label, lo, hi, default=0, fmt=lambda v: f"{v:+d}" if v else "0", tip=""):
        super().__init__()
        self.fmt = fmt
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(2)
        top = QHBoxLayout()
        self.name = QLabel(label)
        self.val = ValueEdit(fmt(default))
        self.val.submitted.connect(self._typed)
        top.addWidget(self.name); top.addStretch(1); top.addWidget(self.val)
        self.slider = ResetSlider(lo, hi, default)
        full_tip = (tip or label) + RESET_HINT
        self.slider.setToolTip(full_tip)
        self.name.setToolTip(full_tip)
        self.val.setToolTip("Double-click to type a value, then press Enter (Esc cancels).\n"
                            f"From {fmt(lo)} to {fmt(hi)}.")
        self.slider.valueChanged.connect(self._ch)
        self.slider.sliderReleased.connect(self.committed)
        lay.addLayout(top)
        lay.addWidget(self.slider)

    def _typed(self, text):
        """Turn a typed number into a slider position. The shown value is a straight-line function of the
        slider position (v, v/10, …), so it is worked out from the two ends of the range."""
        n = _number(text)
        lo, hi = self.slider.minimum(), self.slider.maximum()
        a, b = _number(self.fmt(lo)), _number(self.fmt(hi))
        if n is None or a is None or b is None or a == b:
            return
        v = int(round(lo + (n - a) * (hi - lo) / (b - a)))
        v = max(lo, min(hi, v))
        if v == self.slider.value():
            self.val.show_value(self.fmt(v))
        else:
            self.slider.setValue(v)       # same path as moving the slider: changed + committed

    def _ch(self, v):
        self.val.show_value(self.fmt(v))
        self.changed.emit(v)
        if not self.slider.isSliderDown():
            self.committed.emit()

    def set_value(self, v):
        self.slider.blockSignals(True)
        self.slider.setValue(int(v))
        self.slider.blockSignals(False)
        self.val.show_value(self.fmt(int(v)))


FILL_MODES = [
    # key, label, tooltip
    ("zoom", "Zoom in (no corners)", "Zoom in just enough that no empty corners show (like the phone's straighten tool)"),
    ("blur", "Blurred picture", "Keep the whole picture and fill the empty corners with a blurred, enlarged copy of it"),
    ("black", "Black", "Keep the whole picture and fill the empty corners with black"),
    ("color", "Colour…", "Keep the whole picture and fill the empty corners with a colour you choose"),
    ("transparent", "Transparent", "Keep the whole picture and leave the corners transparent "
                                   "(photos saved as PNG/WEBP; a JPG is saved as a PNG copy)"),
]


class TransformPanel(QWidget):
    changed = Signal()          # state modified (preview needed)
    committed = Signal()        # push undo step
    aspectChosen = Signal(object)
    frameRequested = Signal(str)   # "orig" | "full" (free rotation: output frame size)

    def __init__(self, state_getter, video: bool = False):
        super().__init__()
        self.state = state_getter
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.addWidget(section("Rotate & flip"))
        row = QHBoxLayout()
        for text, tip, fn in (("⟲ 90°", "Rotate left", lambda: self._rot(-1)),
                              ("⟳ 90°", "Rotate right", lambda: self._rot(1)),
                              ("⇆", "Flip horizontal", lambda: self._flip("h")),
                              ("⇅", "Flip vertical", lambda: self._flip("v"))):
            b = QPushButton(text); b.setToolTip(tip + " (also resets the crop)" if "Rotate" in tip else tip); b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)

        lay.addWidget(section("Rotate freely"))
        self.straighten = SliderRow("Angle", -450, 450, 0, fmt=lambda v: f"{v / 10:+.1f}°" if v else "0°",
                                    tip="Rotation angle. You can also drag just outside a corner of the crop frame "
                                        "(the cursor turns into a curved arrow). Hold Shift while dragging to snap to 15° steps.")
        self.straighten.changed.connect(self._straighten)
        self.straighten.committed.connect(self.committed)
        lay.addWidget(self.straighten)

        lbl = QLabel("Corners after rotating")
        lbl.setToolTip("What to do with the empty corners a rotation creates")
        lay.addWidget(lbl)
        frow = QHBoxLayout()
        self.fill = QComboBox()
        for key, label, tip in FILL_MODES:
            if video and key == "transparent":
                tip = ("Keep the whole picture and leave the corners transparent. Export as WebM or MOV in the "
                       "Export tab to keep the transparency (an MP4 saves them black).")
            self.fill.addItem(label, key)
            self.fill.setItemData(self.fill.count() - 1, tip, Qt.ToolTipRole)
        self.fill.setToolTip("What to do with the empty corners a rotation creates.\n"
                             "Zoom in hides them; the other choices keep the whole picture and fill the corners.")
        self.fill.currentIndexChanged.connect(self._fill_changed)
        self.btn_color = QPushButton()
        self.btn_color.setFixedWidth(44)
        self.btn_color.setToolTip("Choose the fill colour")
        self.btn_color.clicked.connect(self._pick_color)
        frow.addWidget(self.fill, 1)
        frow.addWidget(self.btn_color)
        lay.addLayout(frow)

        self.frame_box = QWidget()
        fb = QHBoxLayout(self.frame_box); fb.setContentsMargins(0, 2, 0, 0)
        b_orig = QPushButton("Original size")
        b_orig.setToolTip("Set the crop frame back to the original picture size (corners partly filled)")
        b_orig.clicked.connect(lambda: self.frameRequested.emit("orig"))
        b_full = QPushButton("Whole picture")
        b_full.setToolTip("Make the frame big enough to show the entire rotated picture")
        b_full.clicked.connect(lambda: self.frameRequested.emit("full"))
        fb.addWidget(b_orig); fb.addWidget(b_full)
        lay.addWidget(self.frame_box)

        lay.addWidget(section("Crop ratio"))
        grid = QGridLayout()
        self.aspect_group = QButtonGroup(self)
        self.aspect_group.setExclusive(True)
        for i, (name, val) in enumerate(ASPECTS):
            b = QPushButton(name); b.setCheckable(True)
            if val is None:
                b.setToolTip("Free: crop to any shape")
            elif val == "orig":
                b.setToolTip("Original: keep the picture's original shape while cropping")
            else:
                b.setToolTip(f"Lock the crop frame to a {name} shape")
            b.clicked.connect(lambda _=False, v=val: self.aspectChosen.emit(v))
            self.aspect_group.addButton(b, i)
            grid.addWidget(b, i // 3, i % 3)
        self.aspect_group.button(0).setChecked(True)
        lay.addLayout(grid)
        b_reset = QPushButton("Reset crop && rotation")
        b_reset.setToolTip("Undo all cropping, rotating, flipping and straightening")
        b_reset.clicked.connect(self._reset)
        lay.addWidget(b_reset)
        hint = QLabel("Drag the corners or edges of the frame to crop, or inside it to move it. "
                      "Drag just outside a corner to rotate.")
        hint.setWordWrap(True); theme.style(hint, "color:@dim;margin-top:8px;")
        lay.addWidget(hint)
        lay.addStretch(1)
        self._update_fill_widgets()

    # ------------------------------------------------------------------
    def _update_fill_widgets(self):
        st = self.state()
        free = st.rotate_fill != "zoom"
        self.btn_color.setVisible(st.rotate_fill == "color")
        self.btn_color.setStyleSheet(f"background:{st.fill_color};border:1px solid #666;border-radius:5px;")
        self.frame_box.setVisible(free)
        limit = 1800 if free else 450
        self.straighten.slider.setRange(-limit, limit)

    def sync(self):
        st = self.state()
        i = self.fill.findData(st.rotate_fill)
        self.fill.blockSignals(True); self.fill.setCurrentIndex(max(0, i)); self.fill.blockSignals(False)
        self._update_fill_widgets()
        self.straighten.set_value(round(st.straighten * 10))
        from .editing import ASPECTS
        idx = 0
        for i, (_n, v) in enumerate(ASPECTS):
            if isinstance(v, float) and st.crop_aspect and abs(v - st.crop_aspect) < 1e-6:
                idx = i
        self.aspect_group.button(idx).setChecked(True)

    def _fill_changed(self, _i):
        st = self.state()
        st.rotate_fill = self.fill.currentData()
        if st.rotate_fill == "zoom" and abs(st.straighten) > 45:
            st.straighten = max(-45.0, min(45.0, st.straighten))
        self._update_fill_widgets()
        self.straighten.set_value(round(st.straighten * 10))
        if st.rotate_fill == "color" and st.fill_color == "#000000":
            self._pick_color()
        self.changed.emit(); self.committed.emit()

    def _pick_color(self):
        from PySide6.QtGui import QColor
        from PySide6.QtWidgets import QColorDialog
        st = self.state()
        c = QColorDialog.getColor(QColor(st.fill_color), self, "Corner fill colour")
        if c.isValid():
            st.fill_color = c.name()
            self._update_fill_widgets()
            self.changed.emit(); self.committed.emit()

    def _rot(self, d):
        st = self.state()
        st.rot90 = (st.rot90 + d) % 4
        st.crop = (0.0, 0.0, 1.0, 1.0)
        st.crop_aspect = None
        self.aspect_group.button(0).setChecked(True)
        self.aspectChosen.emit(None)
        self.changed.emit(); self.committed.emit()

    def _flip(self, axis):
        st = self.state()
        x, y, w, h = st.crop
        if axis == "h":
            st.flip_h = not st.flip_h
            st.crop = (1 - x - w, y, w, h)
        else:
            st.flip_v = not st.flip_v
            st.crop = (x, 1 - y - h, w, h)
        self.changed.emit(); self.committed.emit()

    def _straighten(self, v):
        self.state().straighten = v / 10.0
        self.changed.emit()

    def _reset(self):
        st = self.state()
        st.rot90, st.flip_h, st.flip_v, st.straighten = 0, False, False, 0.0
        st.crop = (0.0, 0.0, 1.0, 1.0)
        st.crop_aspect = None
        self.aspect_group.button(0).setChecked(True)
        self.aspectChosen.emit(None)
        self.sync()
        self.changed.emit(); self.committed.emit()


class AdjustPanel(QWidget):
    changed = Signal()
    committed = Signal()
    autoRequested = Signal()

    def __init__(self, state_getter):
        super().__init__()
        self.state = state_getter
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        top = QHBoxLayout()
        b_auto = QPushButton("✨ Auto enhance")
        b_auto.setToolTip("Automatically balance brightness, contrast and colour. You can fine-tune the sliders afterwards.")
        b_auto.clicked.connect(self.autoRequested)
        b_reset = QPushButton("Reset")
        b_reset.setToolTip("Set every adjustment slider back to zero")
        b_reset.clicked.connect(self._reset)
        top.addWidget(b_auto, 1); top.addWidget(b_reset)
        lay.addLayout(top)
        self.rows: dict[str, SliderRow] = {}
        groups = {"exposure": "Light", "saturation": "Colour", "sharpness": "Detail"}
        for key, label, lo, hi in ADJUSTMENTS:
            if key in groups:
                lay.addWidget(section(groups[key]))
            fmt = (lambda v: str(v)) if lo == 0 else (lambda v: f"{v:+d}" if v else "0")
            r = SliderRow(label, lo, hi, 0, fmt, tip=ADJ_TIPS.get(key, label))
            r.changed.connect(lambda v, k=key: self._set(k, v))
            r.committed.connect(self.committed)
            self.rows[key] = r
            lay.addWidget(r)
        lay.addStretch(1)

    def _set(self, k, v):
        self.state().adj[k] = v
        self.changed.emit()

    def sync(self):
        for k, r in self.rows.items():
            r.set_value(self.state().adj.get(k, 0))

    def _reset(self):
        for k in self.state().adj:
            self.state().adj[k] = 0
        self.sync()
        self.changed.emit(); self.committed.emit()


class FilterPanel(QWidget):
    changed = Signal()
    committed = Signal()

    def __init__(self, state_getter):
        super().__init__()
        self.state = state_getter
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        grid = QGridLayout()
        grid.setSpacing(6)
        self.group = QButtonGroup(self)
        self.buttons: dict[str, QToolButton] = {}
        for i, name in enumerate(FILTERS):
            b = QToolButton()
            b.setText(name)
            b.setCheckable(True)
            b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            b.setIconSize(QSize(80, 80))
            b.setFixedSize(92, 112)
            b.setToolTip(FILTER_TIPS.get(name, name))
            b.clicked.connect(lambda _=False, n=name: self._pick(n))
            self.group.addButton(b)
            self.buttons[name] = b
            grid.addWidget(b, i // 3, i % 3)
        lay.addLayout(grid)
        self.strength = SliderRow("Strength", 0, 100, 100, fmt=lambda v: f"{v}%",
                                  tip="Filter strength: how strongly the chosen filter is applied")
        self.strength.changed.connect(self._strength)
        self.strength.committed.connect(self.committed)
        lay.addWidget(self.strength)
        lay.addStretch(1)
        self.buttons["Original"].setChecked(True)

    def set_source(self, im: Image.Image | None):
        """Build the little preview thumbnails from the current (geometry-applied) image."""
        if im is None:
            return
        small = im.copy()
        small.thumbnail((160, 160))
        w, h = small.size
        s = min(w, h)
        small = small.crop(((w - s) // 2, (h - s) // 2, (w - s) // 2 + s, (h - s) // 2 + s)).resize((80, 80))
        for name, b in self.buttons.items():
            st = EditState(filter_name=name)
            b.setIcon(QIcon(QPixmap.fromImage(pil_to_qimage(render(small.convert("RGB"), st)))))

    def _pick(self, name):
        self.state().filter_name = name
        self.changed.emit(); self.committed.emit()

    def _strength(self, v):
        self.state().filter_strength = v
        self.changed.emit()

    def sync(self):
        st = self.state()
        if st.filter_name in self.buttons:
            self.buttons[st.filter_name].setChecked(True)
        self.strength.set_value(st.filter_strength)


def auto_enhance(im: Image.Image) -> dict:
    """Simple histogram-based auto adjustment (exposure / contrast / shadows / saturation)."""
    import numpy as np
    small = im.convert("RGB").copy()
    small.thumbnail((400, 400))
    a = np.asarray(small, dtype=np.float32) / 255.0
    L = a[..., 0] * 0.2126 + a[..., 1] * 0.7152 + a[..., 2] * 0.0722
    lo, mid, hi = np.percentile(L, [1, 50, 99])
    adj = {}
    # aim the median at ~0.45
    if mid > 0.01:
        adj["exposure"] = int(np.clip(np.log2(0.45 / mid) / 1.5 * 100 * 0.6, -60, 60))
    spread = hi - lo
    adj["contrast"] = int(np.clip((0.85 - spread) * 60, -10, 35))
    dark = float((L < 0.12).mean())
    adj["shadows"] = int(np.clip(dark * 120, 0, 40))
    bright = float((L > 0.92).mean())
    adj["highlights"] = -int(np.clip(bright * 150, 0, 40))
    mx, mn = a.max(axis=-1), a.min(axis=-1)
    sat = float(((mx - mn) / (mx + 1e-4)).mean())
    adj["saturation"] = int(np.clip((0.35 - sat) * 80, -10, 25))
    return adj
