"""Edit model + rendering pipeline shared by the photo and video editors.

The colour pipeline is a pure per-pixel function, so for video export it is baked into a
3D LUT (.cube) and applied by ffmpeg's lut3d filter: the exported video matches the preview.
Pipeline order: quarter-turn rotation / flips -> rotate (zoom-to-fill or free with a corner
fill) -> crop -> colour -> sharpen. Video cuts/trim are applied first, at export.
"""
from __future__ import annotations

import copy
import math
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

ADJUSTMENTS = [
    # key, label, min, max
    ("exposure", "Exposure", -100, 100),
    ("brightness", "Brightness", -100, 100),
    ("contrast", "Contrast", -100, 100),
    ("highlights", "Highlights", -100, 100),
    ("shadows", "Shadows", -100, 100),
    ("saturation", "Saturation", -100, 100),
    ("temperature", "Temperature", -100, 100),
    ("tint", "Tint", -100, 100),
    ("sharpness", "Sharpness", 0, 100),
]

FILTERS = ["Original", "Vivid", "Warm", "Cool", "Fade", "Vintage", "Dramatic", "Mono", "Noir", "Sepia"]

ASPECTS = [("Free", None), ("Original", "orig"), ("1:1", 1.0), ("4:3", 4 / 3), ("3:4", 3 / 4),
           ("16:9", 16 / 9), ("9:16", 9 / 16), ("3:2", 3 / 2), ("2:3", 2 / 3)]


@dataclass
class EditState:
    rot90: int = 0                  # clockwise quarter turns
    flip_h: bool = False
    flip_v: bool = False
    straighten: float = 0.0         # rotation angle in degrees, positive = clockwise
    rotate_fill: str = "zoom"       # zoom (crop in to hide corners) | blur | black | color | transparent
    fill_color: str = "#000000"     # used when rotate_fill == "color"
    crop: tuple = (0.0, 0.0, 1.0, 1.0)
    crop_aspect: float | None = None   # locked crop ratio (w/h), used to make the pixel box exact
    adj: dict = field(default_factory=lambda: {k: 0 for k, *_ in ADJUSTMENTS})
    filter_name: str = "Original"
    filter_strength: int = 100
    # video only
    trim_in: float = 0.0
    trim_out: float | None = None
    speed: float = 1.0
    mute: bool = False
    volume: int = 100
    cuts: list = field(default_factory=list)   # [(start, end), ...] sections removed from the video

    def clone(self) -> "EditState":
        return copy.deepcopy(self)

    def has_geometry(self) -> bool:
        return bool(self.rot90 % 4 or self.flip_h or self.flip_v or abs(self.straighten) > 0.01
                    or self.crop != (0.0, 0.0, 1.0, 1.0))

    def has_color(self) -> bool:
        return self.filter_name != "Original" or any(self.adj[k] for k, *_ in ADJUSTMENTS if k != "sharpness")

    def is_identity_photo(self) -> bool:
        return not self.has_geometry() and not self.has_color() and not self.adj["sharpness"]

    def is_identity_video(self, duration: float) -> bool:
        trimmed = (self.trim_in > 0.01 or (self.trim_out is not None and self.trim_out < duration - 0.01)
                   or bool(self.cuts))
        return (self.is_identity_photo() and not trimmed and self.speed == 1.0
                and not self.mute and self.volume == 100)


# ---------------------------------------------------------------- colour
def _luma(rgb):
    return rgb[..., 0] * 0.2126 + rgb[..., 1] * 0.7152 + rgb[..., 2] * 0.0722


def _smoothstep(a, b, x):
    t = np.clip((x - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)


def _sat(rgb, amount):
    L = _luma(rgb)[..., None]
    return L + (rgb - L) * (1 + amount)


def _contrast(rgb, amount):
    return (rgb - 0.5) * (1 + amount) + 0.5


def _temp(rgb, t, tint=0.0):
    out = rgb.copy()
    out[..., 0] += t * 0.10 + tint * 0.04
    out[..., 2] += -t * 0.10 + tint * 0.04
    out[..., 1] += -tint * 0.08
    return out


def _fade(rgb, amount):
    return amount * 0.12 + rgb * (1 - amount * 0.22)


def _preset(rgb, name):
    if name == "Vivid":
        return _sat(_contrast(rgb, 0.12), 0.40)
    if name == "Warm":
        return _sat(_temp(rgb, 0.45, 0.05), 0.08)
    if name == "Cool":
        return _temp(rgb, -0.45, -0.05)
    if name == "Fade":
        return _sat(_fade(_contrast(rgb, -0.10), 1.0), -0.15)
    if name == "Vintage":
        return _temp(_sat(_fade(rgb, 0.9), -0.30), 0.30, 0.10)
    if name == "Dramatic":
        r = _contrast(rgb, 0.35)
        L = _luma(r)[..., None]
        r = r - 0.10 * (1 - _smoothstep(0.0, 0.5, L))
        return _sat(r, -0.20)
    if name == "Mono":
        L = _luma(rgb)[..., None]
        return np.repeat(L, 3, axis=-1)
    if name == "Noir":
        L = _luma(_contrast(rgb, 0.45))[..., None]
        return np.repeat(L, 3, axis=-1)
    if name == "Sepia":
        L = np.clip(_luma(rgb), 0, 1)[..., None]
        return np.concatenate([L * 1.07 + 0.05, L * 0.90 + 0.03, L * 0.68], axis=-1)
    return rgb


def apply_color(rgb: np.ndarray, st: EditState) -> np.ndarray:
    """rgb: float32 array in 0..1, shape (...,3). Returns float32 0..1."""
    a = {k: st.adj.get(k, 0) / 100.0 for k, *_ in ADJUSTMENTS}
    out = rgb
    if st.filter_name != "Original" and st.filter_strength > 0:
        f = np.clip(_preset(out, st.filter_name), 0, 1)
        k = st.filter_strength / 100.0
        out = out + (f - out) * k
    if a["exposure"]:
        out = out * (2.0 ** (a["exposure"] * 1.5))
    if a["brightness"]:
        out = np.clip(out, 0, None) ** (2.0 ** (-a["brightness"] * 0.8))
    if a["contrast"]:
        c = a["contrast"]
        out = _contrast(out, c if c < 0 else c * 1.2)
    if a["highlights"] or a["shadows"]:
        L = np.clip(_luma(out), 0, 1)[..., None]
        out = out + a["highlights"] * 0.30 * _smoothstep(0.45, 1.0, L) \
                  + a["shadows"] * 0.30 * (1 - _smoothstep(0.0, 0.55, L))
    if a["saturation"]:
        out = _sat(out, a["saturation"])
    if a["temperature"] or a["tint"]:
        out = _temp(out, a["temperature"], a["tint"])
    return np.clip(out, 0, 1).astype(np.float32, copy=False)


def write_cube_lut(st: EditState, path: str, size: int = 33):
    g = np.linspace(0, 1, size, dtype=np.float32)
    # .cube order: red changes fastest, then green, then blue
    b, gg, r = np.meshgrid(g, g, g, indexing="ij")
    rgb = np.stack([r, gg, b], axis=-1).reshape(-1, 3)
    out = apply_color(rgb, st)
    with open(path, "w", newline="\n") as f:
        f.write(f"LUT_3D_SIZE {size}\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 1 1\n")
        np.savetxt(f, out, fmt="%.6f")


# ---------------------------------------------------------------- geometry
def straighten_scale(w: float, h: float, deg: float) -> float:
    """Zoom factor so a w*h frame rotated by deg still covers a w*h window."""
    t = math.radians(abs(deg))
    c, s = math.cos(t), math.sin(t)
    return max(c + (h / w) * s, (w / h) * s + c)


def rotated_bounds(w: float, h: float, deg: float) -> tuple[int, int]:
    """Size of the canvas that holds a w*h picture rotated by deg without cutting anything off."""
    t = math.radians(deg)
    c, s = abs(math.cos(t)), abs(math.sin(t))
    bw, bh = w * c + h * s, w * s + h * c
    return int(math.ceil(bw - 1e-6)), int(math.ceil(bh - 1e-6))


def free_rotate(st: EditState) -> bool:
    return abs(st.straighten) > 0.01 and st.rotate_fill != "zoom"


def geometry_size(w: int, h: int, st: EditState, skip_crop=False):
    if st.rot90 % 2:
        w, h = h, w
    if free_rotate(st):
        w, h = rotated_bounds(w, h, st.straighten)
    elif abs(st.straighten) > 0.01:
        k = straighten_scale(w, h, st.straighten)
        w, h = w / k, h / k
    if not skip_crop:
        x, y, cw, ch = st.crop
        w, h = w * cw, h * ch
    return max(1, int(round(w))), max(1, int(round(h)))


def apply_geometry(im: Image.Image, st: EditState, skip_crop=False, fast=False) -> Image.Image:
    q = st.rot90 % 4
    if q == 1:
        im = im.transpose(Image.ROTATE_270)
    elif q == 2:
        im = im.transpose(Image.ROTATE_180)
    elif q == 3:
        im = im.transpose(Image.ROTATE_90)
    if st.flip_h:
        im = im.transpose(Image.FLIP_LEFT_RIGHT)
    if st.flip_v:
        im = im.transpose(Image.FLIP_TOP_BOTTOM)
    if free_rotate(st):
        im = rotate_with_fill(im, st.straighten, st.rotate_fill, st.fill_color, fast)
    elif abs(st.straighten) > 0.01:
        w, h = im.size
        k = straighten_scale(w, h, st.straighten)
        im = im.rotate(-st.straighten, resample=Image.BILINEAR if fast else Image.BICUBIC, expand=False)
        nw, nh = w / k, h / k
        l, t = (w - nw) / 2, (h - nh) / 2
        im = im.crop((int(round(l)), int(round(t)), int(round(l + nw)), int(round(t + nh))))
    if not skip_crop and st.crop != (0.0, 0.0, 1.0, 1.0):
        w, h = im.size
        x, y, cw, ch = st.crop
        box = (int(round(x * w)), int(round(y * h)), int(round((x + cw) * w)), int(round((y + ch) * h)))
        if st.crop_aspect:
            bw, bh = box[2] - box[0], box[3] - box[1]
            if bw / max(1, bh) > st.crop_aspect:
                nbw = max(1, int(round(bh * st.crop_aspect)))
                l = box[0] + (bw - nbw) // 2
                box = (l, box[1], l + nbw, box[3])
            else:
                nbh = max(1, int(round(bw / st.crop_aspect)))
                t = box[1] + (bh - nbh) // 2
                box = (box[0], t, box[2], t + nbh)
        box = (box[0], box[1], max(box[0] + 1, box[2]), max(box[1] + 1, box[3]))
        im = im.crop(box)
    return im


def _hex_to_rgb(c: str) -> tuple[int, int, int]:
    c = (c or "#000000").lstrip("#")
    try:
        return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    except (ValueError, IndexError):
        return 0, 0, 0


def blur_background(im: Image.Image, bw: int, bh: int) -> Image.Image:
    """The picture scaled to cover bw*bh and heavily blurred (done small, then enlarged: fast)."""
    from PIL import ImageFilter
    src = im.convert("RGB")
    w, h = src.size
    k = max(bw / w, bh / h)
    sw, sh = max(2, bw // 16), max(2, bh // 16)
    small = src.resize((max(sw, int(math.ceil(w * k / 16))), max(sh, int(math.ceil(h * k / 16)))), Image.BILINEAR)
    l, t = (small.width - sw) // 2, (small.height - sh) // 2
    small = small.crop((l, t, l + sw, t + sh)).filter(ImageFilter.GaussianBlur(4))
    small = small.point(lambda v: int(v * 0.8))       # slightly darker so the picture stands out
    return small.resize((bw, bh), Image.BILINEAR)


def rotate_with_fill(im: Image.Image, deg: float, mode: str, color: str, fast=False) -> Image.Image:
    """Rotate without zooming; the canvas grows to fit and the empty corners get filled."""
    rot = im.convert("RGBA").rotate(-deg, resample=Image.BILINEAR if fast else Image.BICUBIC, expand=True)
    if mode == "transparent":
        return rot
    bw, bh = rot.size
    if mode == "blur":
        bg = blur_background(im, bw, bh)
    else:
        bg = Image.new("RGB", (bw, bh), (0, 0, 0) if mode == "black" else _hex_to_rgb(color))
    bg.paste(rot, (0, 0), rot)
    return bg


_preview_lut_cache: dict = {}


def _preview_lut(st: EditState) -> np.ndarray:
    """64^3 colour lookup table for fast (live video) previews."""
    key = (tuple(sorted(st.adj.items())), st.filter_name, st.filter_strength)
    lut = _preview_lut_cache.get(key)
    if lut is None:
        g = (np.arange(64, dtype=np.float32) * 4 + 1.5) / 255.0
        r, gg, b = np.meshgrid(g, g, g, indexing="ij")
        rgb = np.stack([r, gg, b], axis=-1).reshape(-1, 3)
        lut = (apply_color(rgb, st) * 255.0 + 0.5).astype(np.uint8)
        if len(_preview_lut_cache) > 8:
            _preview_lut_cache.clear()
        _preview_lut_cache[key] = lut
    return lut


def render(im: Image.Image, st: EditState, skip_crop=False, sharpen_scale: float = 1.0,
           fast: bool = False) -> Image.Image:
    """Full pipeline on a PIL image (RGB or RGBA). fast=True trades a little precision for speed."""
    im = apply_geometry(im, st, skip_crop=skip_crop, fast=fast)
    alpha = None
    if im.mode == "RGBA":
        alpha = im.getchannel("A")
        im = im.convert("RGB")
    elif im.mode != "RGB":
        im = im.convert("RGB")
    if st.has_color() and fast:
        a = np.asarray(im)
        idx = ((a[..., 0] >> 2).astype(np.int32) << 12) | ((a[..., 1] >> 2).astype(np.int32) << 6) | (a[..., 2] >> 2)
        im = Image.fromarray(_preview_lut(st)[idx])
    elif st.has_color():
        arr = np.asarray(im, dtype=np.float32) / 255.0
        arr = apply_color(arr, st)
        im = Image.fromarray((arr * 255.0 + 0.5).astype(np.uint8))
    if st.adj.get("sharpness"):
        amt = st.adj["sharpness"]
        im = im.filter(ImageFilter.UnsharpMask(radius=max(0.6, 2.0 * sharpen_scale), percent=int(amt * 1.6), threshold=1))
    if alpha is not None:
        im.putalpha(alpha.resize(im.size) if alpha.size != im.size else alpha)
    return im


# ---------------------------------------------------------------- photo save
def save_photo(src_path: str, st: EditState, out_path: str, quality: int = 95):
    from .thumbs import load_image
    im = Image.open(src_path)
    exif = None
    icc = im.info.get("icc_profile")
    try:
        ex = im.getexif()
        ex[0x0112] = 1  # orientation: upright after we bake it
        exif = ex.tobytes()
    except Exception:
        exif = None
    im.close()
    im = load_image(src_path)
    out = render(im, st)
    ext = Path(out_path).suffix.lower()
    kw = {}
    if icc:
        kw["icc_profile"] = icc
    if ext in (".jpg", ".jpeg"):
        if out.mode == "RGBA":
            out = out.convert("RGB")
        kw.update(quality=quality, subsampling=0)
        if exif:
            kw["exif"] = exif
        out.save(out_path, "JPEG", **kw)
    elif ext == ".png":
        out.save(out_path, "PNG", **kw)
    elif ext == ".webp":
        out.save(out_path, "WEBP", quality=quality, **kw)
    elif ext in (".heic", ".heif"):
        if exif:
            kw["exif"] = exif
        out.save(out_path, "HEIF", quality=90, **kw)
    elif ext in (".tif", ".tiff"):
        out.save(out_path, "TIFF", compression="tiff_lzw", **kw)
    elif ext == ".bmp":
        out.convert("RGB").save(out_path, "BMP")
    else:
        out.convert("RGB").save(out_path, "JPEG", quality=quality)


# ---------------------------------------------------------------- video export
def _atempo_chain(speed: float) -> list[str]:
    parts = []
    s = speed
    while s > 2.0:
        parts.append("atempo=2.0"); s /= 2.0
    while s < 0.5:
        parts.append("atempo=0.5"); s /= 0.5
    parts.append(f"atempo={s:.6f}")
    return parts


def kept_segments(st: EditState, duration: float) -> list[tuple[float, float]]:
    """The parts of the source that end up in the output: trim range minus the cuts."""
    a = max(0.0, st.trim_in)
    b = duration if st.trim_out is None else min(duration, st.trim_out)
    segs = [(a, b)]
    for ca, cb in sorted(st.cuts):
        out = []
        for s, e in segs:
            if cb <= s or ca >= e:
                out.append((s, e))
                continue
            if ca > s:
                out.append((s, ca))
            if cb < e:
                out.append((cb, e))
        segs = out
    return [(s, e) for s, e in segs if e - s > 0.04]


def output_duration(st: EditState, duration: float) -> float:
    return sum(e - s for s, e in kept_segments(st, duration)) / st.speed


class _Graph:
    """Small helper that strings ffmpeg filter chains together with unique labels."""
    def __init__(self):
        self.chains: list[str] = []
        self.n = 0

    def label(self) -> str:
        self.n += 1
        return f"[g{self.n}]"

    def add(self, src: str, filters: list[str]) -> str:
        if not filters:
            return src
        out = self.label()
        self.chains.append(f"{src}{','.join(filters)}{out}")
        return out

    def text(self) -> str:
        return ";".join(self.chains)


def _geometry_filters(g: _Graph, cur: str, st: EditState, w: int, h: int, keep_alpha: bool = False) -> str:
    """w, h: display-oriented source size. Mirrors apply_geometry().
    keep_alpha: transparent corners stay transparent (for WebM / MOV exports)."""
    pre = []
    q = st.rot90 % 4
    if q == 1: pre.append("transpose=1")
    elif q == 2: pre += ["hflip", "vflip"]
    elif q == 3: pre.append("transpose=2")
    if st.flip_h: pre.append("hflip")
    if st.flip_v: pre.append("vflip")
    if q % 2:
        w, h = h, w
    rad = math.radians(st.straighten)
    if free_rotate(st):
        bw, bh = rotated_bounds(w, h, st.straighten)
        if st.rotate_fill == "blur":
            cur = g.add(cur, pre)
            fg_in, bg_in = g.label(), g.label()
            g.chains.append(f"{cur}split=2{fg_in}{bg_in}")
            k = max(bw / w, bh / h)
            sw, sh = max(2, bw // 16), max(2, bh // 16)
            tw = max(sw, int(math.ceil(w * k / 16)))
            th = max(sh, int(math.ceil(h * k / 16)))
            bg = g.add(bg_in, [f"scale={tw}:{th}", f"crop={sw}:{sh}", "gblur=sigma=4", "format=rgb24",
                               "colorchannelmixer=rr=0.8:gg=0.8:bb=0.8",
                               f"scale={bw}:{bh}:flags=bilinear", "format=yuv420p"])
            fg = g.add(fg_in, ["format=rgba", f"rotate={rad:.8f}:ow={bw}:oh={bh}:c=none"])
            out = g.label()
            g.chains.append(f"{bg}{fg}overlay=0:0:format=auto{out}")
            cur, pre = out, []
        elif st.rotate_fill == "transparent" and keep_alpha:
            pre += ["format=rgba", f"rotate={rad:.8f}:ow={bw}:oh={bh}:c=none"]
        else:
            r, gg, b = (0, 0, 0) if st.rotate_fill in ("black", "transparent") else _hex_to_rgb(st.fill_color)
            pre.append(f"rotate={rad:.8f}:ow={bw}:oh={bh}:c=0x{r:02x}{gg:02x}{b:02x}")
    elif abs(st.straighten) > 0.01:
        k = straighten_scale(w, h, st.straighten)
        pre += [f"rotate={rad:.8f}:ow=iw:oh=ih:c=black", f"crop=iw/{k:.6f}:ih/{k:.6f}"]
    if st.crop != (0.0, 0.0, 1.0, 1.0):
        x, y, cw, ch = st.crop
        pre.append(f"crop=iw*{cw:.6f}:ih*{ch:.6f}:iw*{x:.6f}:ih*{y:.6f}")
    return g.add(cur, pre)


def build_export_cmd(src: str, out: str, st: EditState, info: dict, workdir: str, fmt: str = "mp4",
                     gif_width: int = 480, gif_fps: int = 15, crf: int = 18, *,
                     encoder: tuple[str, str] = ("cpu", "libx264"), color: dict | None = None,
                     hdr_mode: str = "sdr", hw_decode: bool = False,
                     out_size: tuple[int, int] | None = None, loudnorm: bool = False) -> tuple[list[str], float]:
    """Returns (ffmpeg args, expected output duration in seconds).

    encoder: (key, codec) from encoders.choose(); color: encoders.probe_color() result.
    hdr_mode: "sdr" converts HDR sources to normal range, "keep" writes 10-bit HEVC HDR.
    """
    from .encoders import TONEMAP_TO_SDR, hdr_keep_args, video_codec_args
    from .utils import ffmpeg_exe
    duration, has_audio = info["duration"], info["has_audio"]
    color = color or {}
    is_hdr = bool(color.get("hdr"))
    keep_hdr = is_hdr and hdr_mode == "keep" and fmt == "mp4"
    keep_alpha = fmt in ("webm", "mov") and st.rotate_fill == "transparent" and free_rotate(st)
    segs = kept_segments(st, duration) or [(st.trim_in, st.trim_in + 0.1)]
    t0, t1 = segs[0][0], segs[-1][1]
    audio = has_audio and not st.mute and fmt != "gif"

    args = [ffmpeg_exe(), "-hide_banner", "-y", "-nostdin"]
    if hw_decode:
        args += ["-hwaccel", "auto"]
    if t0 > 0:
        args += ["-ss", f"{t0:.3f}"]
    args += ["-t", f"{t1 - t0:.3f}", "-i", os.path.abspath(src)]

    g = _Graph()
    v, a = "[0:v]", "[0:a]"
    if len(segs) > 1:      # cut-out sections: trim each kept part and join them
        n = len(segs)
        vs = [f"[sv{i}]" for i in range(n)]
        g.chains.append(f"[0:v]split={n}{''.join(vs)}")
        if audio:
            as_ = [f"[sa{i}]" for i in range(n)]
            g.chains.append(f"[0:a]asplit={n}{''.join(as_)}")
        pads = ""
        for i, (s, e) in enumerate(segs):
            s, e = s - t0, e - t0
            g.chains.append(f"{vs[i]}trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS[kv{i}]")
            pads += f"[kv{i}]"
            if audio:
                g.chains.append(f"{as_[i]}atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS[ka{i}]")
                pads += f"[ka{i}]"
        g.chains.append(f"{pads}concat=n={n}:v=1:a={1 if audio else 0}[cv]" + ("[ca]" if audio else ""))
        v, a = "[cv]", "[ca]"

    if is_hdr and not keep_hdr:
        v = g.add(v, [TONEMAP_TO_SDR])
    v = _geometry_filters(g, v, st, info["width"], info["height"], keep_alpha)
    post = []
    if st.has_color() and not keep_hdr:
        write_cube_lut(st, os.path.join(workdir, "edit_lut.cube"))
        post.append("lut3d=file=edit_lut.cube:interp=tetrahedral")
    if st.adj.get("sharpness"):
        post.append(f"unsharp=5:5:{st.adj['sharpness'] / 100 * 1.4:.3f}:5:5:0")
    if st.speed != 1.0:
        post.append(f"setpts=PTS/{st.speed:.6f}")
        if fmt != "gif":
            post.append(f"fps={min(60.0, info.get('fps') or 30.0):.4f}")
    out_dur = sum(e - s for s, e in segs) / st.speed
    if out_size:
        post.append(f"scale={out_size[0]}:{out_size[1]}:flags=lanczos")

    if fmt == "gif":
        post += [f"fps={gif_fps}", f"scale='min({gif_width},iw)':-2:flags=lanczos"]
        v = g.add(v, post)
        p1, p2, pal, gout = g.label(), g.label(), g.label(), g.label()
        g.chains.append(f"{v}split{p1}{p2}")
        g.chains.append(f"{p1}palettegen=stats_mode=diff{pal}")
        g.chains.append(f"{p2}{pal}paletteuse=dither=sierra2_4a{gout}")
        args += ["-filter_complex", g.text(), "-map", gout, "-an", "-loop", "0"]
    elif fmt in ("webm", "mov"):
        if fmt == "webm":
            pix = "yuva420p" if keep_alpha else "yuv420p"
            post += ["scale=trunc(iw/2)*2:trunc(ih/2)*2", f"format={pix}"]
            v = g.add(v, post)
            args += ["-filter_complex", g.text(), "-map", v, "-c:v", "libvpx-vp9", "-pix_fmt", pix, "-b:v", "0",
                     "-crf", str(min(63, crf + 13)), "-row-mt", "1", "-deadline", "good", "-cpu-used", "4"]
            acodec = ["-c:a", "libopus", "-b:a", "160k"]
        else:
            pix = "yuva444p10le" if keep_alpha else "yuv422p10le"
            post += ["scale=trunc(iw/2)*2:trunc(ih/2)*2", f"format={pix}"]
            v = g.add(v, post)
            args += ["-filter_complex", g.text(), "-map", v, "-c:v", "prores_ks",
                     "-profile:v", "4" if keep_alpha else "3", "-pix_fmt", pix, "-vendor", "apl0"]
            acodec = ["-c:a", "pcm_s16le"]
        if is_hdr:
            args += ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
        if audio:
            af = _atempo_chain(st.speed) if st.speed != 1.0 else []
            if st.volume != 100:
                af.append(f"volume={st.volume / 100:.3f}")
            if loudnorm:
                af += ["loudnorm=I=-14:TP=-1.5:LRA=11", "aresample=48000"]
            if af:
                a = g.add(a, af)
                args[args.index("-filter_complex") + 1] = g.text()
            args += ["-map", a if a.startswith("[") and a != "[0:a]" else "0:a:0"] + acodec
        else:
            args += ["-an"]
    else:
        key, codec = encoder
        ten_bit = keep_hdr
        if key == "cpu":
            pix = "yuv420p10le" if ten_bit else "yuv420p"
        else:
            pix = "p010le" if ten_bit else "nv12"
        post += ["scale=trunc(iw/2)*2:trunc(ih/2)*2", f"format={pix}"]
        v = g.add(v, post)
        args += ["-filter_complex", g.text(), "-map", v]
        args += video_codec_args(key, codec, crf, ten_bit)
        if keep_hdr:
            args += hdr_keep_args(color)
        elif is_hdr:
            args += ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
        if audio:
            af = []
            if st.speed != 1.0:
                af += _atempo_chain(st.speed)
            if st.volume != 100:
                af.append(f"volume={st.volume / 100:.3f}")
            if loudnorm:
                af += ["loudnorm=I=-14:TP=-1.5:LRA=11", "aresample=48000"]
            if af:
                a = g.add(a, af)
                args[args.index("-filter_complex") + 1] = g.text()
            args += ["-map", a if a.startswith("[") and a != "[0:a]" else "0:a:0", "-c:a", "aac", "-b:a", "192k"]
        else:
            args += ["-an"]
        args += ["-movflags", "+faststart", "-map_metadata", "0"]
    args += ["-progress", "pipe:1", "-nostats", os.path.abspath(out)]
    return args, out_dur


PROGRESS_RE = re.compile(r"out_time_(?:ms|us)=(\d+)")
