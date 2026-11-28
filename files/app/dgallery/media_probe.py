"""Quick facts about a media file (length, picture size, sound) using Qt, plus turning a simple
video edit into an advanced project."""
from __future__ import annotations

import math
import os

from PySide6.QtCore import QElapsedTimer, QEventLoop, QUrl
from PySide6.QtMultimedia import QMediaPlayer, QVideoSink

from . import project as P

_cache: dict = {}


def probe(path: str, timeout_ms: int = 5000) -> dict:
    """{'duration', 'width', 'height', 'has_audio', 'has_video', 'fps'} - picture size as displayed
    (phone rotation applied). Images and sequences are read with Pillow."""
    key = (path, os.path.getmtime(path) if os.path.exists(path) else 0)
    if key in _cache:
        return dict(_cache[key])
    info = {"duration": 0.0, "width": 0, "height": 0, "has_audio": False, "has_video": False, "fps": 30.0}
    kind = P.kind_of(path)
    if kind == "image":
        try:
            from PIL import Image, ImageOps
            with Image.open(path) as im:
                im2 = ImageOps.exif_transpose(im)
                info["width"], info["height"] = im2.size
            info["has_video"] = True
        except Exception:
            pass
        _cache[key] = info
        return dict(info)
    from .hdrconv import frame_to_image
    from .qtgrab import frame_rate
    player = QMediaPlayer()
    sink = QVideoSink()
    got = {}

    def on_frame(fr):
        if fr.isValid() and "size" not in got:
            img = frame_to_image(fr, 0)
            if not img.isNull():
                got["size"] = (img.width(), img.height())
    sink.videoFrameChanged.connect(on_frame)
    player.setVideoSink(sink)
    player.setSource(QUrl.fromLocalFile(path))
    loop = QEventLoop()
    clock = QElapsedTimer(); clock.start()
    done = (QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia, QMediaPlayer.InvalidMedia)
    while player.mediaStatus() not in done and clock.elapsed() < timeout_ms:
        loop.processEvents(QEventLoop.AllEvents, 20)
    if player.mediaStatus() != QMediaPlayer.InvalidMedia:
        info["duration"] = max(0.0, player.duration() / 1000.0)
        info["has_audio"] = player.hasAudio()
        info["has_video"] = player.hasVideo()
        info["fps"] = frame_rate(player)
        if player.hasVideo():
            player.pause()
            while "size" not in got and clock.elapsed() < timeout_ms:
                loop.processEvents(QEventLoop.AllEvents, 20)
            info["width"], info["height"] = got.get("size", (0, 0))
    player.stop()
    player.setSource(QUrl())
    player.deleteLater(); sink.deleteLater()
    _cache[key] = info
    return dict(info)


def make_clips(path: str, start: float = 0.0, seq_fps: float | None = None) -> list[P.Clip]:
    """Clips for one file: a picture clip (and its sound, linked) or a sound clip."""
    kind = P.kind_of(path)
    if kind is None:
        return []
    if kind == "image":
        seq = None
        if seq_fps:
            seq = P.detect_sequence(path)
        if seq:
            pattern, first, n = seq
            info = probe(P.sequence_frame_path(pattern, first))
            d = n / seq_fps
            return [P.Clip("sequence", pattern, start, 0.0, d, d, src_w=info["width"], src_h=info["height"],
                           seq_start=first, seq_fps=seq_fps, name=os.path.basename(os.path.dirname(pattern))
                           or os.path.basename(pattern))]
        info = probe(path)
        return [P.Clip("image", path, start, 0.0, P.IMAGE_DEFAULT, None, src_w=info["width"], src_h=info["height"])]
    info = probe(path)
    d = info["duration"]
    if d <= 0:
        raise ValueError(f"Couldn't read {os.path.basename(path)} (unsupported or damaged file).")
    if kind == "audio" or not info["has_video"]:
        return [P.Clip("audio", path, start, 0.0, d, d)]
    out = [P.Clip("video", path, start, 0.0, d, d, src_w=info["width"], src_h=info["height"],
                  has_audio=info["has_audio"])]
    if info["has_audio"]:
        link = P.new_id()
        out[0].link = link
        out.append(P.Clip("audio", path, start, 0.0, d, d, link=link))
    return out


def canvas_for(w: int, h: int) -> tuple[int, int]:
    """A standard canvas matching a clip's shape."""
    if not w or not h:
        return 1920, 1080
    a = w / h
    big = max(w, h) >= 3000
    if a > 1.2:
        return (3840, 2160) if big else (1920, 1080)
    if a < 0.85:
        return (2160, 3840) if big else (1080, 1920)
    return 1080, 1080


def standard_fps(fps: float) -> float:
    best = min((23.976, 24, 25, 29.97, 30, 50, 59.94, 60), key=lambda f: abs(fps - f))
    return float(best) if abs(fps - best) < 0.5 else 30.0


def project_from_simple(path: str, st, info: dict) -> P.Project:
    """Turn a simple edit (trim, removed parts, speed, sound, transform, colour) into a project
    with the same result, so you can carry on with the advanced tools."""
    from .editing import geometry_size, kept_segments, straighten_scale
    dur = info.get("duration") or 0.0
    w, h = info.get("width") or 1920, info.get("height") or 1080
    W, H = geometry_size(w, h, st)
    pr = P.Project.new(os.path.splitext(os.path.basename(path))[0], W + W % 2, H + H % 2,
                       standard_fps(info.get("fps") or 30.0))
    V1 = pr.video_tracks()[-1]
    A1 = pr.audio_tracks()[0]
    # geometry -> clip transform
    q = st.rot90 % 4
    x, y, cw, ch = st.crop
    # The simple editor rotates, then flips, then crops. A clip flips, crops (on the flipped
    # picture), then rotates. After a quarter turn a left-right flip becomes an up-down flip.
    flip_h, flip_v = (st.flip_v, st.flip_h) if q % 2 else (st.flip_h, st.flip_v)
    if q == 0:
        crop = (x, y, 1 - x - cw, 1 - y - ch)
    elif q == 1:
        crop = (y, 1 - x - cw, 1 - y - ch, x)
    elif q == 2:
        crop = (1 - x - cw, 1 - y - ch, x, y)
    else:
        crop = (1 - y - ch, x, y, 1 - x - cw)
    if abs(st.straighten) > 0.01 and st.rotate_fill != "zoom":
        crop = (0.0, 0.0, 0.0, 0.0)
    crop = tuple(max(0.0, min(0.45, v)) for v in crop)
    rotation = q * 90 + st.straighten
    sw, sh = w * (1 - crop[0] - crop[2]), h * (1 - crop[1] - crop[3])
    fit_unrot = min(pr.width / sw, pr.height / sh)
    rad = math.radians(rotation)
    bw = abs(sw * math.cos(rad)) + abs(sh * math.sin(rad))
    bh = abs(sw * math.sin(rad)) + abs(sh * math.cos(rad))
    fit_rot = min(pr.width / bw, pr.height / bh)
    scale = fit_rot / fit_unrot
    if abs(st.straighten) > 0.01 and st.rotate_fill == "zoom":
        # the simple editor zooms in so no corners show: the rotated clip must cover the canvas
        rw, rh = (w, h) if q % 2 == 0 else (h, w)
        k = straighten_scale(rw, rh, st.straighten)
        scale = pr.width * k / ((sw if q % 2 == 0 else sh) * fit_unrot)
    if st.rotate_fill == "transparent" and abs(st.straighten) > 0.01:
        pr.background = "transparent"
    elif st.rotate_fill == "color" and abs(st.straighten) > 0.01:
        pr.background, pr.bg_color = "color", st.fill_color
    fill = "blur" if (st.rotate_fill == "blur" and abs(st.straighten) > 0.01) else "none"
    look = {"adj": dict(st.adj), "filter_name": st.filter_name, "filter_strength": st.filter_strength}
    t = 0.0
    for a, b in kept_segments(st, dur):
        c = P.Clip("video", path, t, a, b, dur, src_w=w, src_h=h, has_audio=bool(info.get("has_audio")),
                   speed=st.speed, rotation=rotation, flip_h=flip_h, flip_v=flip_v, crop=crop,
                   scale=scale, fill=fill, look=dict(look))
        P._upgrade_v1_crop(c, pr.width, pr.height)    # the maths above used the older crop rules
        V1.clips.append(c)
        if info.get("has_audio") and not st.mute:
            c.link = P.new_id()
            A1.clips.append(P.Clip("audio", path, t, a, b, dur, speed=st.speed, volume=st.volume, link=c.link))
        t = c.end
    return pr
