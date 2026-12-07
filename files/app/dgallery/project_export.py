"""Turn a Project into one ffmpeg command (used for saving projects as video).

Each video track is flattened into one transparent, canvas-sized stream: its clips and the
gaps between them are joined in order, with xfade where a clip has a transition. The tracks
are then stacked over the background from the bottom up (overlay, or blend for the blend
modes). Audio clips are each delayed to their start time and mixed.

The preview (compositor.py) follows the same rules, so what you see is what you export.
"""
from __future__ import annotations

import math
import os
from fractions import Fraction

from .editing import _atempo_chain, _hex_to_rgb, write_cube_lut
from .project import BLEND_MODES, TRANSITIONS, Clip, Project, clip_layout, rotate_pt

XFADE = {k: x for k, _l, x, _t in TRANSITIONS}
BLEND = {k: m for k, _l, m, _t in BLEND_MODES}

FORMATS = [
    # key, label, extension, keeps transparency, tooltip
    ("mp4", "MP4 video (H.264)", ".mp4", False,
     "Plays everywhere: YouTube, Instagram, TikTok, phones. Transparent areas become the background colour."),
    ("webm", "WebM with transparency (VP9)", ".webm", True,
     "Keeps transparent areas. Good for overlays and intros to use in other editors or on websites."),
    ("mov", "MOV with transparency (ProRes 4444)", ".mov", True,
     "Keeps transparent areas at very high quality. Large files; for use in other video editors."),
    ("gif", "Animated GIF", ".gif", False, "Silent looping animation, handy for short clips and memes."),
]
FORMAT_EXT = {k: e for k, _l, e, _a, _t in FORMATS}
FORMAT_ALPHA = {k: a for k, _l, _e, a, _t in FORMATS}


def fps_rational(fps: float) -> str:
    f = Fraction(fps).limit_denominator(1001)
    return f"{f.numerator}/{f.denominator}"


def even(v: float) -> int:
    return max(2, int(round(v / 2.0)) * 2)


class _G:
    def __init__(self):
        self.chains: list[str] = []
        self.n = 0

    def lab(self, p="s") -> str:
        self.n += 1
        return f"[{p}{self.n}]"

    def add(self, src: str, filters: list[str], p="s") -> str:
        if not filters:
            return src
        out = self.lab(p)
        self.chains.append(f"{src}{','.join(filters)}{out}")
        return out

    def raw(self, text: str):
        self.chains.append(text)


def _transparent(W, H, fr, d) -> str:
    return f"color=c=black@0.0:s={W}x{H}:r={fr}:d={d:.4f},format=rgba,setsar=1,settb=AVTB"


def build(project: Project, out: str, workdir: str, fmt: str = "mp4", crf: int = 18,
          encoder: tuple[str, str] = ("cpu", "libx264"), out_size: tuple[int, int] | None = None,
          loudnorm: bool = False, gif_width: int = 480, gif_fps: int = 15,
          range_: tuple[float, float] | None = None) -> tuple[list[str], float]:
    """Returns (ffmpeg arguments, output duration). Run with cwd=workdir (LUT files live there)."""
    from .encoders import video_codec_args
    from .utils import ffmpeg_exe
    # Render straight at the output size (canvas x output scale): everything is placed in fractions of the
    # canvas, so 200% gets the sources' real detail instead of an enlarged 100% render.
    W, H = (even(v) for v in project.output_size())
    fr = fps_rational(project.fps)
    total = project.duration()
    if total <= 0:
        raise ValueError("The project is empty: drag some clips onto the tracks first.")
    alpha_out = FORMAT_ALPHA.get(fmt, False) and project.background == "transparent"

    args = [ffmpeg_exe(), "-hide_banner", "-y", "-nostdin"]
    g = _G()
    n_in = 0

    def add_input(opts: list[str], path: str) -> int:
        nonlocal n_in
        args.extend(opts + ["-i", os.path.abspath(path)])
        n_in += 1
        return n_in - 1

    # ------------------------------------------------------------ one visual clip -> element
    def element(c: Clip, idx: int, blur_bg: bool = False, solo_in: bool = False, solo_out: bool = False) -> str:
        src_len = max(0.04, c.src_out - c.src_in)
        if c.kind == "video":
            i = add_input(["-ss", f"{c.src_in:.4f}", "-t", f"{src_len + 0.1:.4f}"], c.path)
            pre = ["setpts=PTS-STARTPTS"]
        elif c.kind == "sequence":
            first = c.seq_start + int(round(c.src_in * c.seq_fps))
            i = add_input(["-framerate", fps_rational(c.seq_fps), "-start_number", str(first),
                           "-t", f"{src_len + 0.1:.4f}"], c.path)
            pre = ["setpts=PTS-STARTPTS"]
        else:   # image
            i = add_input(["-loop", "1", "-framerate", fr, "-t", f"{c.length + 0.1:.4f}"], c.path)
            pre = []
        v = f"[{i}:v]"
        if c.flip_h:
            pre.append("hflip")
        if c.flip_v:
            pre.append("vflip")
        l, t, r, b = c.crop
        if any(x > 0.0005 for x in c.crop):
            pre.append(f"crop=iw*{1 - l - r:.6f}:ih*{1 - t - b:.6f}:iw*{l:.6f}:ih*{t:.6f}")
        st = c.edit_state()
        if st.has_color():
            lut = f"lut_{idx}.cube"
            write_cube_lut(st, os.path.join(workdir, lut))
            pre += ["format=rgb24", f"lut3d=file={lut}:interp=tetrahedral"]
        if st.adj.get("sharpness"):
            pre.append(f"unsharp=5:5:{st.adj['sharpness'] / 100 * 1.4:.3f}:5:5:0")
        if c.kind in ("video", "sequence") and abs(c.speed - 1.0) > 1e-6:
            pre.append(f"setpts=PTS/{c.speed:.6f}")
        pre += [f"fps={fr}", "format=rgba"]
        v = g.add(v, pre)
        fw, fh, vw, vh, ox, oy, px, py = clip_layout(c, W, H)
        sw, sh = even(vw), even(vh)
        fg = [f"scale={sw}:{sh}:flags=bicubic", "setsar=1"]
        rad = math.radians(c.rotation)
        if abs(c.rotation) > 0.01:
            fg.append(f"rotate={rad:.8f}:ow='rotw({rad:.8f})':oh='roth({rad:.8f})':c=none")
            cs, sn = abs(math.cos(rad)), abs(math.sin(rad))
            rw, rh = sw * cs + sh * sn, sw * sn + sh * cs
        else:
            rw, rh = sw, sh
        if c.opacity < 0.999:
            fg.append(f"colorchannelmixer=aa={max(0.0, c.opacity):.4f}")
        if c.fill == "blur" or blur_bg:
            a_, b_ = g.lab(), g.lab()
            g.raw(f"{v}split=2{a_}{b_}")
            base = g.add(b_, [f"scale={W}:{H}:force_original_aspect_ratio=increase", f"crop={W}:{H}",
                              f"scale={max(2, W // 16)}:{max(2, H // 16)}", "gblur=sigma=3",
                              "colorchannelmixer=rr=0.8:gg=0.8:bb=0.8", f"scale={W}:{H}:flags=bilinear",
                              "format=rgba", "setsar=1"])
            v = a_
        else:
            base = g.lab()
            g.raw(f"{_transparent(W, H, fr, c.length + 0.1)}{base}")
        v = g.add(v, fg)
        rx, ry = rotate_pt(ox, oy, c.rotation)      # centre of the visible part on the canvas
        x = px + rx - rw / 2
        y = py + ry - rh / 2
        comp = g.lab()
        g.raw(f"{base}{v}overlay=x={x:.2f}:y={y:.2f}:format=auto:eof_action=pass{comp}")
        post = [f"trim=duration={c.length:.4f}", "setpts=PTS-STARTPTS"]
        if c.fade_in > 0.01:
            post.append(f"fade=t=in:st=0:d={c.fade_in:.3f}:alpha=1")
        if c.fade_out > 0.01:
            post.append(f"fade=t=out:st={max(0.0, c.length - c.fade_out):.3f}:d={c.fade_out:.3f}:alpha=1")
        post += ["format=rgba", f"fps={fr}", "setsar=1", "settb=AVTB"]
        e = g.add(comp, post, "e")
        # transitions to / from transparency (what's below the clip shows through)
        if solo_in and c.trans_in:
            d = min(c.trans_dur, c.length - 0.04)
            o = g.lab("e")
            g.raw(f"{gap(d)}{e}xfade=transition={XFADE.get(c.trans_in['type'], 'fade')}:duration={d:.4f}:offset=0{o}")
            e = o
        if solo_out and c.trans_out:
            d = min(c.trans_out_dur, c.length - 0.04)
            o = g.lab("e")
            g.raw(f"{e}{gap(d)}xfade=transition={XFADE.get(c.trans_out['type'], 'fade')}:duration={d:.4f}:"
                  f"offset={max(0.0, c.length - d):.4f}{o}")
            e = o
        return e

    def gap(d: float) -> str:
        lab = g.lab("e")
        g.raw(f"{_transparent(W, H, fr, d)}{lab}")
        return lab

    # ------------------------------------------------------------ flatten each video track
    layers = []      # (label, blend) bottom first
    idx = 0
    for tr in reversed(project.video_tracks()):
        if tr.hidden:
            continue
        clips = sorted([c for c in tr.clips if c.is_visual and not c.offline], key=lambda c: c.start)
        if not clips:
            continue
        cur, cur_len = None, 0.0
        blur_bg = project.background == "blur" and tr is project.main_track()
        for c in clips:
            d = tr.overlap_in(c) if cur is not None else 0.0
            if cur is None and c.start > 0.001:
                cur, cur_len = gap(c.start), c.start
            elif cur is not None and c.start - (cur_len - d) > 0.001 and not d:
                gl = c.start - cur_len
                if gl > 0.001:
                    o = g.lab("t")
                    g.raw(f"{cur}{gap(gl)}concat=n=2:v=1:a=0{o}")
                    cur, cur_len = o, cur_len + gl
            e = element(c, idx, blur_bg, solo_in=not d, solo_out=tr.paired_next(c) is None)
            idx += 1
            if cur is None:
                cur, cur_len = e, c.length
            elif d > 0:
                o = g.lab("t")
                g.raw(f"{cur}{e}xfade=transition={XFADE.get(c.trans_in['type'], 'fade')}:"
                      f"duration={d:.4f}:offset={max(0.0, cur_len - d):.4f}{o}")
                cur, cur_len = o, cur_len + c.length - d
            else:
                o = g.lab("t")
                g.raw(f"{cur}{e}concat=n=2:v=1:a=0{o}")
                cur, cur_len = o, cur_len + c.length
        if total - cur_len > 0.001:
            o = g.lab("t")
            g.raw(f"{cur}{gap(total - cur_len)}concat=n=2:v=1:a=0{o}")
            cur = o
        layers.append((cur, tr.blend))

    # ------------------------------------------------------------ stack the layers
    if project.background == "transparent" and alpha_out:
        bgc = "black@0.0"
    elif project.background == "color":
        r, gg, b = _hex_to_rgb(project.bg_color)
        bgc = f"0x{r:02x}{gg:02x}{b:02x}"
    else:
        bgc = "black"
    cur = g.lab("b")
    g.raw(f"color=c={bgc}:s={W}x{H}:r={fr}:d={total:.4f},format=rgba,setsar=1{cur}")
    for lab, blend in layers:
        mode = BLEND.get(blend)
        o = g.lab("c")
        if not mode:
            g.raw(f"{cur}{lab}overlay=0:0:format=auto:eof_action=pass,format=rgba{o}")
        else:
            b1, b2, t1, t2, ta, bl = (g.lab() for _ in range(6))
            g.raw(f"{cur}split=2{b1}{b2}")
            g.raw(f"{lab}split=2{t1}{t2}")
            g.raw(f"{t2}alphaextract{ta}")
            b1g = g.add(b1, ["format=gbrp"])
            t1g = g.add(t1, ["format=gbrp"])
            g.raw(f"{b1g}{t1g}blend=all_mode={mode},format=gbrap{bl}")
            blA = g.lab()
            g.raw(f"{bl}{ta}alphamerge{blA}")
            g.raw(f"{b2}{blA}overlay=0:0:format=auto,format=rgba{o}")
        cur = o
    out_dur = total
    post = []
    if range_:
        a, b = range_
        post += [f"trim=start={a:.4f}:end={b:.4f}", "setpts=PTS-STARTPTS"]
        out_dur = b - a
    if out_size and (out_size[0] != W or out_size[1] != H):
        post.append(f"scale={even(out_size[0])}:{even(out_size[1])}:flags=lanczos")

    # ------------------------------------------------------------ audio
    amix = []
    for tr in project.audio_tracks():
        if tr.hidden or fmt == "gif":         # GIFs have no sound
            continue
        clips = sorted([c for c in tr.clips if c.kind == "audio" and not c.offline and not c.muted
                        and c.volume > 0], key=lambda c: c.start)
        for j, c in enumerate(clips):
            src_len = max(0.04, c.src_out - c.src_in)
            i = add_input(["-ss", f"{c.src_in:.4f}", "-t", f"{src_len:.4f}"], c.path)
            af = ["asetpts=PTS-STARTPTS", "aresample=48000", "aformat=channel_layouts=stereo"]
            if abs(c.speed - 1.0) > 1e-6:
                af += _atempo_chain(c.speed)
            if c.volume != 100:
                af.append(f"volume={c.volume / 100:.3f}")
            fi = max(c.fade_in, c.trans_dur if c.trans_in else 0.0)
            nxt = clips[j + 1] if j + 1 < len(clips) else None
            fo = max(c.fade_out, c.trans_out_dur if c.trans_out else 0.0)
            if nxt is not None and nxt.trans_in and nxt.start < c.end:
                fo = max(fo, min(nxt.trans_dur, c.end - nxt.start))
            if fi > 0.01:
                af.append(f"afade=t=in:st=0:d={fi:.3f}")
            if fo > 0.01:
                af.append(f"afade=t=out:st={max(0.0, c.length - fo):.3f}:d={fo:.3f}")
            af.append(f"atrim=0:{c.length:.4f}")
            ms = int(round(c.start * 1000))
            if ms > 0:
                af.append(f"adelay={ms}:all=1")
            amix.append(g.add(f"[{i}:a]", af, "a"))
    alab = None
    if amix and fmt != "gif":
        alab = g.lab("am")
        mix = f"amix=inputs={len(amix)}:normalize=0:dropout_transition=0," if len(amix) > 1 else ""
        af = f"{mix}apad,atrim=0:{total:.4f}"
        if range_:
            af += f",atrim=start={range_[0]:.4f}:end={range_[1]:.4f},asetpts=PTS-STARTPTS"
        if loudnorm:
            af += ",loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000"
        g.raw(f"{''.join(amix)}{af}{alab}")

    # ------------------------------------------------------------ encode
    if fmt == "gif":
        post += [f"fps={gif_fps}", f"scale='min({gif_width},iw)':-2:flags=lanczos"]
        v = g.add(cur, post)
        p1, p2, pal, gout = g.lab(), g.lab(), g.lab(), g.lab()
        g.raw(f"{v}split{p1}{p2}")
        g.raw(f"{p1}palettegen=stats_mode=diff{pal}")
        g.raw(f"{p2}{pal}paletteuse=dither=sierra2_4a{gout}")
        args += ["-filter_complex", ";".join(g.chains), "-map", gout, "-an", "-loop", "0"]
    else:
        if fmt == "webm":
            pix = "yuva420p" if alpha_out else "yuv420p"
            post.append(f"format={pix}")
            v = g.add(cur, post)
            args += ["-filter_complex", ";".join(g.chains), "-map", v,
                     "-c:v", "libvpx-vp9", "-pix_fmt", pix, "-b:v", "0", "-crf", str(min(63, crf + 13)),
                     "-row-mt", "1", "-deadline", "good", "-cpu-used", "4"]
            if alab:
                args += ["-map", alab, "-c:a", "libopus", "-b:a", "160k"]
        elif fmt == "mov":
            pix = "yuva444p10le" if alpha_out else "yuv422p10le"
            post.append(f"format={pix}")
            v = g.add(cur, post)
            args += ["-filter_complex", ";".join(g.chains), "-map", v,
                     "-c:v", "prores_ks", "-profile:v", "4" if alpha_out else "3", "-pix_fmt", pix,
                     "-vendor", "apl0"]
            if alab:
                args += ["-map", alab, "-c:a", "pcm_s16le"]
        else:
            key, codec = encoder
            pix = "yuv420p" if key == "cpu" else "nv12"
            post += [f"format={pix}"]
            v = g.add(cur, post)
            args += ["-filter_complex", ";".join(g.chains), "-map", v]
            args += video_codec_args(key, codec, crf, False)
            if alab:
                args += ["-map", alab, "-c:a", "aac", "-b:a", "192k"]
            args += ["-movflags", "+faststart"]
        if not alab:
            args += ["-an"]
        args += ["-r", fr]
    args += ["-progress", "pipe:1", "-nostats", os.path.abspath(out)]
    return args, out_dur
