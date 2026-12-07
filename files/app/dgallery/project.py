"""Video project model for the advanced editor: tracks, clips, transitions, save / load, migrate.

Times are in seconds. A clip shows source time src_in..src_out at speed `speed`, starting at
`start` on the timeline, so it lasts (src_out - src_in) / speed seconds.

Transitions: clip.trans_in = {"type": ..., "dur": d}. When the clip touches the clip before it on
the same track, the two overlap by d seconds and blend into each other ("paired"). Otherwise the
clip blends in from transparency over its first d seconds, so whatever is below it (other tracks,
or the background) shows through. clip.trans_out does the same at the end of a clip. Audio clips
use the same fields as a crossfade / fade.

Projects are saved as JSON (.dgproj). File paths are stored relative to the project file
when possible (plus the absolute path as a fallback), so a project folder can be moved.
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
import shutil
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .utils import AUDIO_EXTS, PHOTO_EXTS, VIDEO_EXTS

VERSION = 2          # 2: crop no longer enlarges the clip; stretch, lock, transitions out
EXT = ".dgproj"
IMAGE_DEFAULT = 5.0           # seconds a dropped photo lasts
MIN_LEN = 0.1
EPS = 1e-4

TRANSITIONS = [
    # key, label, ffmpeg xfade name, tooltip
    ("crossfade", "Crossfade", "fade", "The first clip fades into the next one"),
    ("fadeblack", "Fade through black", "fadeblack", "Fade to black, then into the next clip"),
    ("fadewhite", "Fade through white", "fadewhite", "Fade to white, then into the next clip"),
    ("wipeleft", "Wipe left", "wipeleft", "The next clip is revealed from right to left"),
    ("wiperight", "Wipe right", "wiperight", "The next clip is revealed from left to right"),
    ("wipeup", "Wipe up", "wipeup", "The next clip is revealed from the bottom up"),
    ("wipedown", "Wipe down", "wipedown", "The next clip is revealed from the top down"),
    ("slideleft", "Swipe left", "slideleft", "The next clip slides in from the right, pushing the first one out"),
    ("slideright", "Swipe right", "slideright", "The next clip slides in from the left, pushing the first one out"),
    ("slideup", "Swipe up", "slideup", "The next clip slides in from the bottom"),
    ("slidedown", "Swipe down", "slidedown", "The next clip slides in from the top"),
    ("circleopen", "Circle open", "circleopen", "The next clip appears in a growing circle"),
]
TRANSITION_KEYS = [t[0] for t in TRANSITIONS]

BLEND_MODES = [
    # key, label, ffmpeg blend mode, tooltip
    ("normal", "Normal", None, "This track covers the tracks below it (transparent areas show through)"),
    ("multiply", "Multiply", "multiply", "Darkens: white disappears, dark areas darken what's below"),
    ("screen", "Screen", "screen", "Lightens: black disappears, bright areas lighten what's below"),
    ("overlay", "Overlay", "overlay", "Adds contrast: darkens dark areas and lightens bright ones"),
    ("add", "Add", "addition", "Adds brightness: great for light leaks, sparks and glows on black"),
    ("lighten", "Lighten", "lighten", "Keeps whichever is brighter"),
    ("darken", "Darken", "darken", "Keeps whichever is darker"),
    ("difference", "Difference", "difference", "Shows the difference between the layers (special effect)"),
]

CANVAS_PRESETS = [
    ("YouTube / landscape 16:9 (1920×1080)", 1920, 1080),
    ("YouTube 4K 16:9 (3840×2160)", 3840, 2160),
    ("Shorts / Reels / TikTok 9:16 (1080×1920)", 1080, 1920),
    ("Instagram square 1:1 (1080×1080)", 1080, 1080),
    ("Instagram portrait 4:5 (1080×1350)", 1080, 1350),
    ("HD 720p 16:9 (1280×720)", 1280, 720),
]


def new_id() -> str:
    return uuid.uuid4().hex[:10]


def kind_of(path: str) -> str | None:
    ext = Path(path).suffix.lower()
    if ext in VIDEO_EXTS:
        return "video"
    if ext in PHOTO_EXTS:
        return "image"
    if ext in AUDIO_EXTS:
        return "audio"
    return None


# ---------------------------------------------------------------- data
@dataclass
class Clip:
    kind: str                      # video | image | sequence | audio
    path: str                      # file (sequence: printf pattern like C:/x/frame_%04d.png)
    start: float = 0.0
    src_in: float = 0.0
    src_out: float = IMAGE_DEFAULT
    src_dur: float | None = None   # full length of the source (None = a still image: any length)
    id: str = field(default_factory=new_id)
    name: str = ""
    speed: float = 1.0
    volume: int = 100              # audio clips: 0..200 %
    muted: bool = False
    fade_in: float = 0.0           # seconds (video: from transparent, audio: from silence)
    fade_out: float = 0.0
    opacity: float = 1.0           # 0..1
    x: float = 0.0                 # centre offset as a fraction of the canvas width / height
    y: float = 0.0
    scale: float = 1.0             # 1 = fits the canvas
    rotation: float = 0.0          # degrees, clockwise
    flip_h: bool = False
    flip_v: bool = False
    crop: tuple = (0.0, 0.0, 0.0, 0.0)   # fraction cut off the left, top, right, bottom (as shown, after flips).
    #                                       Cropping hides part of the picture; it doesn't make it bigger.
    stretch_x: float = 1.0         # non-uniform scaling on top of `scale`
    stretch_y: float = 1.0
    locked: bool = False           # can't be moved / resized in the preview
    fill: str = "none"             # none | blur (blurred copy of the clip behind it fills the canvas)
    look: dict = field(default_factory=dict)   # colour: {"adj": {...}, "filter_name": str, "filter_strength": int}
    trans_in: dict | None = None   # {"type": key, "dur": seconds}
    trans_out: dict | None = None  # same, at the end of the clip (to transparent)
    link: str | None = None        # clips with the same link id move / trim together (video + its sound)
    src_w: int = 0                 # source size (for export maths)
    src_h: int = 0
    has_audio: bool = False
    seq_start: int = 0             # image sequences: first frame number
    seq_fps: float = 30.0
    offline: bool = False          # file not found when the project was opened

    # ---- derived
    @property
    def length(self) -> float:
        return max(MIN_LEN / 10, (self.src_out - self.src_in) / max(0.01, self.speed))

    @property
    def end(self) -> float:
        return self.start + self.length

    @property
    def is_visual(self) -> bool:
        return self.kind in ("video", "image", "sequence")

    @property
    def sliced(self) -> bool:
        """True when only part of the source is used (shown with cyan handles)."""
        if self.src_dur is None:
            return False
        return self.src_in > 0.04 or self.src_out < self.src_dur - 0.04

    @property
    def trans_dur(self) -> float:
        return float(self.trans_in["dur"]) if self.trans_in else 0.0

    @property
    def trans_out_dur(self) -> float:
        return float(self.trans_out["dur"]) if self.trans_out else 0.0

    def source_time(self, t: float) -> float:
        return self.src_in + (t - self.start) * self.speed

    def edit_state(self):
        """EditState carrying this clip's colour look (used by the shared colour pipeline)."""
        from .editing import EditState
        st = EditState()
        lk = self.look or {}
        st.adj.update(lk.get("adj", {}))
        st.filter_name = lk.get("filter_name", "Original")
        st.filter_strength = lk.get("filter_strength", 100)
        return st

    def set_look(self, st):
        self.look = {"adj": dict(st.adj), "filter_name": st.filter_name, "filter_strength": st.filter_strength}

    def has_look(self) -> bool:
        return self.edit_state().has_color() or bool((self.look or {}).get("adj", {}).get("sharpness"))

    def display_name(self) -> str:
        if self.name:
            return self.name
        if self.kind == "sequence":
            return Path(self.path).name.replace("%0", "#").split("d", 1)[-1] or Path(self.path).parent.name
        return Path(self.path).name


def clip_layout(c: Clip, W: float, H: float):
    """Where a clip sits on a W*H canvas.
    Returns (fw, fh, vw, vh, ox, oy, px, py): the whole picture's size, the visible (cropped) part's
    size, the visible part's centre relative to the picture's centre (before rotation), and the
    picture's centre on the canvas. Rotation (c.rotation, clockwise) turns around (px, py)."""
    sw = float(c.src_w or W)
    sh = float(c.src_h or H)
    k = min(W / sw, H / sh) * c.scale
    fw, fh = sw * k * c.stretch_x, sh * k * c.stretch_y
    l, t, r, b = c.crop
    vw, vh = fw * max(0.01, 1 - l - r), fh * max(0.01, 1 - t - b)
    ox, oy = (l - r) / 2 * fw, (t - b) / 2 * fh
    return fw, fh, vw, vh, ox, oy, W / 2 + c.x * W, H / 2 + c.y * H


def rotate_pt(x: float, y: float, deg: float):
    """Rotate (x, y) clockwise on screen (y points down)."""
    a = math.radians(deg)
    return x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)


def clip_corners(c: Clip, W: float, H: float):
    """Corners of the visible part on the canvas (top-left, top-right, bottom-right, bottom-left)."""
    fw, fh, vw, vh, ox, oy, px, py = clip_layout(c, W, H)
    out = []
    for dx, dy in ((-vw / 2, -vh / 2), (vw / 2, -vh / 2), (vw / 2, vh / 2), (-vw / 2, vh / 2)):
        rx, ry = rotate_pt(ox + dx, oy + dy, c.rotation)
        out.append((px + rx, py + ry))
    return out


def visible_centre(c: Clip, W: float, H: float):
    fw, fh, vw, vh, ox, oy, px, py = clip_layout(c, W, H)
    rx, ry = rotate_pt(ox, oy, c.rotation)
    return px + rx, py + ry


def set_visible_centre(c: Clip, W: float, H: float, cx: float, cy: float):
    """Move the clip so its visible part is centred on (cx, cy)."""
    fw, fh, vw, vh, ox, oy, px, py = clip_layout(c, W, H)
    rx, ry = rotate_pt(ox, oy, c.rotation)
    c.x = (cx - rx - W / 2) / W
    c.y = (cy - ry - H / 2) / H


def rescale_to_canvas(project, old_w: float, old_h: float, new_w: float, new_h: float):
    """After a canvas size change, keep every visual clip the same size relative to the canvas HEIGHT
    (and its offset from the centre in proportion). A landscape clip that fills a 16:9 canvas still fills
    the height of a 9:16 one (sides cut off), instead of shrinking to fit the narrow width."""
    if min(old_w, old_h, new_w, new_h) <= 0:
        return
    g = new_h / old_h
    for c in project.all_clips():
        if not c.is_visual:
            continue
        sw = float(c.src_w or old_w)
        sh = float(c.src_h or old_h)
        k_old = min(old_w / sw, old_h / sh)
        k_new = min(new_w / (c.src_w or new_w), new_h / (c.src_h or new_h))
        if c.src_w and c.src_h:
            c.scale = c.scale * k_old * g / k_new
        c.x = c.x * old_w * g / new_w          # y stays: it is a fraction of the height, which scales by g


def fit_clip(c: Clip, W: float, H: float, mode: str = "fit"):
    """Size the visible part to fit inside ('fit') or cover ('fill') the canvas, centred."""
    sw = float(c.src_w or W)
    sh = float(c.src_h or H)
    l, t, r, b = c.crop
    vsw = sw * (1 - l - r) * c.stretch_x
    vsh = sh * (1 - t - b) * c.stretch_y
    k0 = min(W / sw, H / sh)
    want = (min if mode == "fit" else max)(W / vsw, H / vsh)
    c.scale = want / k0
    set_visible_centre(c, W, H, W / 2, H / 2)


@dataclass
class Track:
    kind: str                      # video | audio
    name: str = ""
    clips: list = field(default_factory=list)
    hidden: bool = False           # video: don't show; audio: muted
    blend: str = "normal"          # video tracks above the first
    id: str = field(default_factory=new_id)

    def sort(self):
        self.clips.sort(key=lambda c: (c.start, c.id))

    def index_of(self, clip) -> int:
        return next(i for i, c in enumerate(self.clips) if c.id == clip.id)

    def prev_clip(self, clip):
        self.sort()
        i = self.index_of(clip)
        return self.clips[i - 1] if i > 0 else None

    def next_clip(self, clip):
        self.sort()
        i = self.index_of(clip)
        return self.clips[i + 1] if i + 1 < len(self.clips) else None

    def paired_prev(self, clip):
        """The clip this one blends from (they overlap by its transition length), or None."""
        if not clip.trans_in:
            return None
        prev = self.prev_clip(clip)
        if prev is not None and prev.end - clip.start >= clip.trans_dur - 0.02:
            return prev
        return None

    def paired_next(self, clip):
        nxt = self.next_clip(clip)
        return nxt if nxt is not None and self.paired_prev(nxt) is clip else None

    def overlap_in(self, clip) -> float:
        return clip.trans_dur if self.paired_prev(clip) is not None else 0.0


@dataclass
class Project:
    name: str = "Untitled"
    width: int = 1920
    height: int = 1080
    fps: float = 30.0
    background: str = "black"      # black | color | transparent | blur (blurred copy of the main track)
    bg_color: str = "#000000"
    output_scale: int = 100        # the exported video is this % of the canvas size (canvas 1920x1080 at 200% -> 3840x2160)
    tracks: list = field(default_factory=list)
    bin: list = field(default_factory=list)       # files added to the project's media list
    path: str | None = None        # the .dgproj file (not saved inside it)

    @staticmethod
    def new(name="Untitled", w=1920, h=1080, fps=30.0) -> "Project":
        p = Project(name=name, width=w, height=h, fps=fps)
        # two video tracks above two audio tracks; V1 is the main track
        p.tracks = [Track("video", "Video 2"), Track("video", "Video 1"),
                    Track("audio", "Audio 1"), Track("audio", "Audio 2")]
        return p

    # ---- output size
    def output_size(self) -> tuple[int, int]:
        """Size of the finished video: the canvas times output_scale, rounded to even numbers (video encoders need them)."""
        k = max(10, min(400, int(self.output_scale))) / 100.0
        return (max(2, int(round(self.width * k / 2.0)) * 2), max(2, int(round(self.height * k / 2.0)) * 2))

    # ---- tracks
    def video_tracks(self) -> list[Track]:
        """Top to bottom as shown (the last one is drawn first, at the bottom)."""
        return [t for t in self.tracks if t.kind == "video"]

    def audio_tracks(self) -> list[Track]:
        return [t for t in self.tracks if t.kind == "audio"]

    def track_of(self, clip) -> Track | None:
        return next((t for t in self.tracks if any(c.id == clip.id for c in t.clips)), None)

    def clip_by_id(self, cid) -> Clip | None:
        for t in self.tracks:
            for c in t.clips:
                if c.id == cid:
                    return c
        return None

    def all_clips(self):
        for t in self.tracks:
            yield from t.clips

    def linked(self, clip) -> list[Clip]:
        """Other clips moving together with this one (e.g. a video clip and its sound)."""
        if not clip.link:
            return []
        return [c for c in self.all_clips() if c.link == clip.link and c.id != clip.id]

    def duration(self) -> float:
        return max((c.end for c in self.all_clips()), default=0.0)

    def add_track(self, kind: str) -> Track | None:
        same = [t for t in self.tracks if t.kind == kind]
        if len(same) >= 4:
            return None
        n = len(same) + 1
        t = Track(kind, f"{'Video' if kind == 'video' else 'Audio'} {n}")
        if kind == "video":
            self.tracks.insert(0, t)            # new video tracks go on top
        else:
            idx = max(i for i, x in enumerate(self.tracks) if x.kind == "audio") + 1
            self.tracks.insert(idx, t)
        return t

    def remove_track(self, track: Track) -> bool:
        same = [t for t in self.tracks if t.kind == track.kind]
        if len(same) <= 1 or track.clips:
            return False
        self.tracks.remove(track)
        return True

    def clone(self) -> "Project":
        return copy.deepcopy(self)

    # ---- save / load
    def to_dict(self) -> dict:
        base = os.path.dirname(self.path) if self.path else None

        def rel(p):
            if not base:
                return None
            try:
                return os.path.relpath(p, base).replace("\\", "/")
            except ValueError:        # different drive on Windows
                return None

        tracks = []
        for t in self.tracks:
            clips = []
            for c in t.clips:
                d = asdict(c)
                d.pop("offline", None)
                d["crop"] = list(c.crop)
                d["rel"] = rel(c.path)
                clips.append(d)
            tracks.append({"kind": t.kind, "name": t.name, "hidden": t.hidden, "blend": t.blend,
                           "id": t.id, "clips": clips})
        return {"app": "Desktop Gallery", "version": VERSION, "name": self.name, "width": self.width,
                "height": self.height, "fps": self.fps, "background": self.background,
                "bg_color": self.bg_color, "output_scale": self.output_scale, "tracks": tracks,
                "bin": [{"path": p, "rel": rel(p)} for p in self.bin]}

    def save(self, path: str | None = None):
        if path:
            self.path = os.path.abspath(path)
        if not self.path:
            raise ValueError("No file name for the project")
        data = json.dumps(self.to_dict(), indent=1)
        tmp = self.path + ".saving"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(data)
        os.replace(tmp, self.path)

    @staticmethod
    def load(path: str) -> "Project":
        path = os.path.abspath(path)
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        base = os.path.dirname(path)

        def resolve(rel, absolute, is_seq=False):
            cands = []
            if rel:
                cands.append(os.path.normpath(os.path.join(base, rel)))
            if absolute:
                cands.append(absolute)
            for p in cands:
                if (os.path.isdir(os.path.dirname(p)) and first_sequence_frame(p)) if is_seq else os.path.exists(p):
                    return p, False
            return (cands[0] if cands else absolute or ""), True

        p = Project(name=d.get("name", Path(path).stem), width=int(d.get("width", 1920)),
                    height=int(d.get("height", 1080)), fps=float(d.get("fps", 30.0)),
                    background=d.get("background", "black"), bg_color=d.get("bg_color", "#000000"), path=path)
        try:
            p.output_scale = max(10, min(400, int(d.get("output_scale", 100))))
        except (TypeError, ValueError):
            p.output_scale = 100
        fields = set(Clip.__dataclass_fields__)
        for td in d.get("tracks", []):
            t = Track(td.get("kind", "video"), td.get("name", ""), hidden=td.get("hidden", False),
                      blend=td.get("blend", "normal"), id=td.get("id") or new_id())
            for cd in td.get("clips", []):
                rel = cd.pop("rel", None)
                kw = {k: v for k, v in cd.items() if k in fields}
                kw["crop"] = tuple(kw.get("crop", (0, 0, 0, 0)))
                c = Clip(**kw)
                c.path, c.offline = resolve(rel, c.path, c.kind == "sequence")
                t.clips.append(c)
            t.sort()
            p.tracks.append(t)
        if int(d.get("version", 1)) < 2:
            for c in p.all_clips():
                _upgrade_v1_crop(c, p.width, p.height)
        for b in d.get("bin", []):
            bp, off = resolve(b.get("rel"), b.get("path"))
            if not off:
                p.bin.append(bp)
        if not p.video_tracks():
            p.tracks.insert(0, Track("video", "Video 1"))
        if not p.audio_tracks():
            p.tracks.append(Track("audio", "Audio 1"))
        return p

    def main_track(self) -> Track:
        return self.video_tracks()[-1]

    def offline_clips(self) -> list[Clip]:
        return [c for c in self.all_clips() if c.offline]


def _upgrade_v1_crop(c: Clip, W: float, H: float):
    """Version 1 fitted the cropped part to the canvas and centred it on (x, y). Keep the same look."""
    if not c.is_visual or not any(v > 0.0005 for v in c.crop):
        return
    sw, sh = float(c.src_w or W), float(c.src_h or H)
    l, t, r, b = c.crop
    vsw, vsh = sw * (1 - l - r), sh * (1 - t - b)
    old_k = min(W / vsw, H / vsh) * c.scale        # canvas px per source px in v1
    cx, cy = W / 2 + c.x * W, H / 2 + c.y * H      # v1: the visible part's centre
    c.scale = old_k / min(W / sw, H / sh)
    set_visible_centre(c, W, H, cx, cy)


# ---------------------------------------------------------------- image sequences
_SEQ_RE = re.compile(r"^(.*?)(\d+)(\.[A-Za-z0-9]+)$")


def detect_sequence(file: str) -> tuple[str, int, int] | None:
    """For frame_0007.png returns (printf pattern, first number, frame count) if the folder has
    at least 2 numbered frames with the same name, otherwise None."""
    folder, name = os.path.split(file)
    m = _SEQ_RE.match(name)
    if not m:
        return None
    prefix, digits, ext = m.groups()
    width = len(digits)
    nums = []
    pat = re.compile(re.escape(prefix) + r"(\d{%d})" % width + re.escape(ext) + "$", re.I)
    try:
        for fn in os.listdir(folder):
            mm = pat.match(fn)
            if mm:
                nums.append(int(mm.group(1)))
    except OSError:
        return None
    if len(nums) < 2:
        return None
    nums.sort()
    first = nums[0]
    # use the unbroken run starting at the first frame
    count = 1
    for a, b in zip(nums, nums[1:]):
        if b != a + 1:
            break
        count += 1
    pattern = os.path.join(folder, f"{prefix}%0{width}d{ext}")
    return pattern, first, count


def sequence_frame_path(pattern: str, n: int) -> str:
    return pattern % n


def first_sequence_frame(pattern: str) -> str | None:
    folder = os.path.dirname(pattern)
    m = re.search(r"%0(\d+)d", pattern)
    if not m or not os.path.isdir(folder):
        return None
    head, tail = pattern.split(m.group(0), 1)
    head = os.path.basename(head)
    width = int(m.group(1))
    best = None
    for fn in os.listdir(folder):
        if fn.startswith(head) and fn.endswith(tail):
            mid = fn[len(head): len(fn) - len(tail)]
            if len(mid) == width and mid.isdigit():
                n = int(mid)
                if best is None or n < best:
                    best = n
    return None if best is None else os.path.join(folder, f"{head}{best:0{width}d}{tail}")


def sequence_files(clip: Clip) -> list[str]:
    n = int(round((clip.src_dur or 0) * clip.seq_fps))
    return [clip.path % (clip.seq_start + i) for i in range(n)]


# ---------------------------------------------------------------- editing operations
def _shift(clips, dt):
    for c in clips:
        c.start = max(0.0, c.start + dt)


def _closure(project: Project | None, clips) -> list[Clip]:
    """The clips plus everything linked to them (so picture and sound move together)."""
    seen: dict[str, Clip] = {}
    stack = list(clips)
    while stack:
        c = stack.pop()
        if c.id in seen:
            continue
        seen[c.id] = c
        if project is not None:
            stack.extend(project.linked(c))
    return list(seen.values())


def ripple_shift(project: Project, clips, dt: float):
    """Move clips (and their linked clips on other tracks) by dt, then tidy up the tracks."""
    if abs(dt) < EPS or not clips:
        return
    allc = _closure(project, clips)
    _shift(allc, dt)
    tracks = {}
    for c in allc:
        t = project.track_of(c)
        if t is not None:
            tracks[t.id] = t
    for t in tracks.values():
        resolve_overlaps(t, project)


def _overlap_allowed(track: Track, a: Clip, b: Clip) -> float:
    """How much clip b may overlap the clip a just before it: its transition length if they
    are blending into each other, otherwise nothing."""
    if b.trans_in and a.end - b.start >= b.trans_dur - 0.02:
        return b.trans_dur
    return 0.0


def resolve_overlaps(track: Track, project: Project | None = None, _depth: int = 0):
    """Make sure clips on a track don't cover each other (except where a transition makes them
    overlap): later clips are pushed to the right as needed, with their linked clips.
    Repeats until nothing overlaps, since pushing a clip can change the order."""
    for _ in range(500):
        track.sort()
        cs = track.clips
        bad = None
        for i in range(1, len(cs)):
            a, b = cs[i - 1], cs[i]
            need = a.end - _overlap_allowed(track, a, b) - b.start
            if need > EPS:
                bad = (i, need)
                break
        if bad is None:
            return
        i, need = bad
        if project is not None and _depth < 4:
            # push the later clips and what's linked to them, but never the clip being made room
            # for (or anything tied to it), or the overlap could never go away
            keep = {x.id for x in _closure(project, [cs[i - 1]])}
            group = [x for x in _closure(project, cs[i:]) if x.id not in keep]
            if cs[i] not in group:
                group = cs[i:]
            _shift(group, need)
            others = {}
            for x in group:
                t = project.track_of(x)
                if t is not None and t is not track:
                    others[t.id] = t
            for t in others.values():
                resolve_overlaps(t, project, _depth + 1)
        else:
            _shift(cs[i:], need)


def place(project: Project, track: Track, clip: Clip, start: float):
    """Put clip on track at start. If it lands on another clip it is inserted before it (when
    dropped on that clip's first half) or after it, and the clips after it move along."""
    start = max(0.0, start)
    for t in project.tracks:
        t.clips = [c for c in t.clips if c.id != clip.id]
    clip.trans_in = None
    track.sort()
    for c in track.clips:
        if start < c.end - EPS and start + clip.length > c.start + EPS:
            start = c.start if start < c.start + c.length / 2 else c.end
            break
    clip.start = start
    later = [c for c in track.clips if c.start >= start - EPS]
    track.clips.append(clip)
    if later:
        need = clip.end - min(c.start for c in later)
        if need > EPS:
            ripple_shift(project, later, need)
    resolve_overlaps(track, project)


def place_exact(project: Project, track: Track, clip: Clip, start: float):
    """Put clip at exactly start (used for the sound that belongs to a picture). Clips in the way
    are pushed along; if something is already playing there, another free track is used."""
    for t in project.tracks:
        t.clips = [c for c in t.clips if c.id != clip.id]
    clip.start = max(0.0, start)
    clip.trans_in = None
    conflict = [c for c in track.clips if c.start < clip.end - EPS and c.end > clip.start + EPS]
    if any(c.start < clip.start - EPS for c in conflict):
        alt = free_track(project, track.kind, clip.start, clip.length) or project.add_track(track.kind)
        if alt is not None:
            track, conflict = alt, []
    track.clips.append(clip)
    if conflict:
        later = [c for c in track.clips if c.id != clip.id and c.start >= clip.start - EPS]
        if later:
            ripple_shift(project, later, clip.end - min(c.start for c in later))
    resolve_overlaps(track, project)


def split(project: Project, clip: Clip, t: float, with_links: bool = True) -> Clip | None:
    """Cut clip in two at timeline time t. Returns the new right-hand clip."""
    if not (clip.start + MIN_LEN / 2 < t < clip.end - MIN_LEN / 2):
        return None
    track = project.track_of(clip)
    right = copy.deepcopy(clip)
    right.id = new_id()
    st = clip.source_time(t)
    if clip.kind == "image":
        clip.src_out = clip.src_in + (t - clip.start)
        right.src_in, right.src_out = 0.0, right.length - (t - clip.start)
    else:
        clip.src_out = st
        right.src_in = st
    right.start = t
    right.trans_in = None
    right.fade_in = 0.0
    clip.fade_out = 0.0
    clip.trans_out = None           # the end (and its transition) now belongs to the right part
    track.clips.append(right)
    track.sort()
    if with_links and clip.link:
        new_link = new_id()
        right.link = new_link
        for other in project.linked(clip):
            if other.id == right.id:
                continue
            r2 = split(project, other, t, with_links=False)
            if r2 is not None:
                r2.link = new_link
    return right


def delete(project: Project, clip: Clip, ripple: bool = True, with_links: bool = True):
    """Remove a clip. With ripple the clips after it move left to close the gap (on its track and,
    to stay in sync, the clips linked to them)."""
    group = [clip] + (project.linked(clip) if with_links else [])
    following: list[Clip] = []
    amount = None
    touched = {}
    for c in group:
        tr = project.track_of(c)
        if tr is None:
            continue
        touched[tr.id] = tr
        nxt = tr.next_clip(c)
        ov = tr.overlap_in(c)
        tr.clips = [x for x in tr.clips if x.id != c.id]
        if nxt is not None:
            # a transition into the next clip stays: it now blends in from transparency
            if ripple:
                target = c.start + ov                # where the space this clip used begins
                gap = nxt.start - target
                if gap > EPS:
                    following += [x for x in tr.clips if x.start >= nxt.start - EPS]
                    if c is clip or amount is None:
                        amount = gap if c is clip else (amount if amount is not None else gap)
    if ripple and following and amount:
        ripple_shift(project, following, -amount)
    for tr in touched.values():
        resolve_overlaps(tr, project)


def remove_range(project: Project, a: float, b: float):
    """Cut the time a..b out of every track and close the gap (keeps everything in sync)."""
    if b - a < 0.02:
        return
    for t in (a, b):
        relinked: dict[str, str] = {}
        for tr in project.tracks:
            for c in list(tr.clips):
                if c.start < t < c.end:
                    r = split(project, c, t, with_links=False)
                    if r is not None and c.link:
                        # right-hand pieces of linked clips stay linked to each other
                        r.link = relinked.setdefault(c.link, new_id())
    for tr in project.tracks:
        tr.clips = [c for c in tr.clips if not (c.start >= a - EPS and c.end <= b + EPS)]
        for c in tr.clips:
            if c.start >= b - EPS:
                c.start -= (b - a)
        resolve_overlaps(tr)


def trim(project: Project, clip: Clip, side: str, new_t: float, ripple: bool = True, with_links: bool = True):
    """Drag a clip edge to timeline time new_t. side = 'in' or 'out'.
    The source can't be extended beyond its real length (photos can be any length)."""
    group = [clip] + (project.linked(clip) if with_links else [])
    tr = project.track_of(clip)
    if side == "in":
        prev = tr.prev_clip(clip)
        lo = (prev.end - tr.overlap_in(clip)) if prev else 0.0
        new_t = min(max(new_t, lo), clip.end - MIN_LEN)
        d = (new_t - clip.start) * clip.speed
        for c in group:                      # how far every clip in the group can go
            if c.src_dur is not None:
                d = max(d, -c.src_in)
        for c in group:
            if c.kind == "image":
                c.src_out = max(MIN_LEN, c.src_out - d)
            else:
                c.src_in += d
            c.start += d / c.speed
    else:
        new_t = max(new_t, clip.start + MIN_LEN)
        d = (new_t - clip.end) * clip.speed
        for c in group:
            if c.src_dur is not None:
                d = min(d, c.src_dur - c.src_out)
        old_end = clip.end
        for c in group:
            c.src_out = max(c.src_in + MIN_LEN, c.src_out + d)
        if ripple:
            ids = {c.id for c in group}
            after = []
            for c in group:
                t2 = project.track_of(c)
                after += [x for x in t2.clips if x.id not in ids and x.start > c.start + EPS]
            ripple_shift(project, after, clip.end - old_end)
    for c in group:
        resolve_overlaps(project.track_of(c), project)


def move(project: Project, clip: Clip, new_start: float, track: Track | None = None, ripple: bool = False):
    """Move a clip, and its linked clips by the same amount on their own tracks.
    ripple: close the gap it leaves behind, so moving reorders clips (a magnetic timeline)."""
    partners = project.linked(clip)
    offs = {p.id: p.start - clip.start for p in partners}
    ptracks = {p.id: project.track_of(p) for p in partners}
    src = project.track_of(clip)
    dst = track or src
    new_start = max(new_start, -min([0.0] + list(offs.values())))
    if ripple:
        old_start, length = clip.start, clip.length
        had_next = src.next_clip(clip) is not None
        delete(project, clip, ripple=True, with_links=True)
        if dst is src and had_next and new_start > old_start:
            new_start = max(old_start, new_start - length)    # the clips after it moved left
    else:
        for c in [clip] + partners:
            t = project.track_of(c)
            t.clips = [x for x in t.clips if x.id != c.id]
    place(project, dst, clip, new_start)
    for p in partners:
        place_exact(project, ptracks[p.id], p, clip.start + offs[p.id])


def insert_group(project: Project, placements):
    """Put several clips on tracks at once, keeping their arrangement: placements = [(clip, track)]
    with clip.start already set. Clips in the way are pushed to the right (with their linked clips);
    if something already playing would be covered, the whole group moves after it, together."""
    group = [c for c, _t in placements]
    old_links = {c.id: c.link for c in group}
    tmp = "group-" + new_id()
    for c, tr in placements:
        for t in project.tracks:
            t.clips = [x for x in t.clips if x.id != c.id]
    for c, tr in placements:
        c.link = tmp                       # one unit while making room, so it can only move as a whole
        tr.clips.append(c)
    touched = {tr.id: tr for _c, tr in placements}
    for tr in touched.values():
        resolve_overlaps(tr, project)
    for c in group:
        c.link = old_links[c.id]


def move_group(project: Project, clips, dt: float, track_shift: int = 0, shift_kind: str | None = None):
    """Move several clips (and the clips linked to them) by dt seconds. Selected clips of kind
    `shift_kind` ('video' / 'audio' tracks) also move track_shift tracks down (+) or up (-).
    Their old places are left empty."""
    sel_ids = {c.id for c in clips}
    group = _closure(project, clips)
    dt = max(dt, -min(c.start for c in group))
    dest = {}
    for c in group:
        tr = project.track_of(c)
        dest[c.id] = tr
    if track_shift:
        ok = True
        moved = {}
        for c in group:
            tr = project.track_of(c)
            if c.id in sel_ids and tr.kind == shift_kind:
                same = [t for t in project.tracks if t.kind == tr.kind]
                i = same.index(tr) + track_shift
                if not 0 <= i < len(same):
                    ok = False
                    break
                if same[i].kind == "video" and not c.is_visual:
                    ok = False
                    break
                moved[c.id] = same[i]
        if ok:
            dest.update(moved)
    for c in group:
        c.start = max(0.0, c.start + dt)
    insert_group(project, [(c, dest[c.id]) for c in group])


def delete_many(project: Project, clips, ripple: bool = True):
    """Delete several clips (latest first, so closing gaps doesn't disturb the others)."""
    done = set()
    for c in sorted(clips, key=lambda c: c.start, reverse=True):
        if c.id in done or project.clip_by_id(c.id) is None:
            continue
        done.add(c.id)
        done.update(x.id for x in project.linked(c))
        delete(project, c, ripple=ripple)


def set_speed(project: Project, clip: Clip, speed: float, ripple: bool = True):
    group = [clip] + project.linked(clip)
    old_end = clip.end
    ids = {c.id for c in group}
    after = []
    for c in group:
        c.speed = max(0.25, min(4.0, speed))
        t = project.track_of(c)
        after += [x for x in t.clips if x.id not in ids and x.start >= old_end - c.trans_dur - EPS and x.start > c.start]
    if ripple:
        ripple_shift(project, after, clip.end - old_end)
    for c in group:
        resolve_overlaps(project.track_of(c), project)


def set_transition(project: Project, clip: Clip, kind: str | None, dur: float = 1.0) -> bool:
    """Add / change / remove the transition at the start of a clip.
    If the clip touches the clip before it, the two overlap and blend into each other (the
    sequence gets shorter by the transition length). Otherwise the clip blends in from
    transparency, showing what's below it (other tracks or the background)."""
    tr = project.track_of(clip)
    prev = tr.prev_clip(clip)
    old = tr.overlap_in(clip)
    touching = prev is not None and clip.start <= prev.end + 0.05
    partners = project.linked(clip)
    if kind is None:
        clip.trans_in = None
        for c in partners:
            if c.kind == "audio":
                c.trans_in = None
        if old > 0:
            ripple_shift(project, [x for x in tr.clips if x.start >= clip.start - EPS], old)
        resolve_overlaps(tr, project)
        return True
    if touching:
        dur = max(0.1, min(dur, prev.length - prev.trans_dur - 0.05, clip.length - clip.trans_out_dur - 0.05))
    else:
        dur = max(0.1, min(dur, clip.length - clip.trans_out_dur - 0.05))
    # set the transitions first, so the overlap they need is allowed while things move
    clip.trans_in = {"type": kind, "dur": round(dur, 3)}
    for c in partners:
        if c.kind == "audio":       # the clip's own sound crossfades / fades along with the picture
            c.trans_in = {"type": "crossfade", "dur": round(dur, 3)}
    if touching:
        prev.trans_out = None       # the pair transition replaces the previous clip's own ending
        delta = dur - old
        if abs(delta) > EPS:
            ripple_shift(project, [x for x in tr.clips if x.start >= clip.start - EPS], -delta)
    resolve_overlaps(tr, project)
    return True


def set_transition_out(project: Project, clip: Clip, kind: str | None, dur: float = 1.0) -> bool:
    """Transition at the end of a clip, to transparency (showing what's below). Not possible when
    the next clip already blends out of this one."""
    tr = project.track_of(clip)
    if kind is not None and tr.paired_next(clip) is not None:
        return False
    partners = project.linked(clip)
    if kind is None:
        clip.trans_out = None
    else:
        dur = max(0.1, min(dur, clip.length - clip.trans_dur - 0.05))
        clip.trans_out = {"type": kind, "dur": round(dur, 3)}
    for c in partners:
        if c.kind == "audio":
            c.trans_out = None if kind is None else {"type": "crossfade", "dur": clip.trans_out["dur"]}
    return True


def free_track(project: Project, kind: str, start: float, length: float) -> Track | None:
    for t in project.tracks:
        if t.kind == kind and not any(c.start < start + length - EPS and c.end > start + EPS for c in t.clips):
            return t
    return None


def first_free_audio_track(project: Project, start: float, length: float) -> Track | None:
    for t in project.audio_tracks():
        if not any(c.start < start + length - EPS and c.end > start + EPS for c in t.clips):
            return t
    return None


def snap_points(project: Project, exclude: set) -> list[float]:
    pts = {0.0}
    for c in project.all_clips():
        if c.id in exclude:
            continue
        pts.add(round(c.start, 4))
        pts.add(round(c.end, 4))
    return sorted(pts)


# ---------------------------------------------------------------- migrate
FOLDERS = {"video": "Videos", "image": "Images", "audio": "Audio", "sequence": "Image sequences"}


def _unique(dest: Path) -> Path:
    if not dest.exists():
        return dest
    i = 1
    while True:
        cand = dest.with_name(f"{dest.stem}_{i}{dest.suffix}")
        if not cand.exists():
            return cand
        i += 1


def migrate_plan(project: Project) -> list[tuple[str, str]]:
    """(kind, source path) of every file the project uses, once each."""
    seen, out = set(), []
    for c in project.all_clips():
        key = os.path.normcase(c.path)
        if key not in seen and not c.offline:
            seen.add(key)
            out.append((c.kind, c.path))
    for b in project.bin:
        key = os.path.normcase(b)
        if key not in seen and os.path.exists(b):
            seen.add(key)
            out.append((kind_of(b) or "image", b))
    return out


def migrate_size(project: Project) -> int:
    total = 0
    for kind, src in migrate_plan(project):
        try:
            if kind == "sequence":
                c = next(c for c in project.all_clips() if c.path == src)
                total += sum(os.path.getsize(f) for f in sequence_files(c) if os.path.exists(f))
            else:
                total += os.path.getsize(src)
        except (OSError, StopIteration):
            pass
    return total


def migrate(project: Project, dest_dir: str, progress=lambda done, total, name: None, cancelled=lambda: False) -> str:
    """Copy the project and every file it uses into dest_dir/<project name>/, sorted into
    Videos / Images / Audio / Image sequences, and save the project there with the new paths.
    Returns the new project file path. The original files are not touched."""
    root = Path(dest_dir) / safe_name(project.name)
    root.mkdir(parents=True, exist_ok=True)
    plan = migrate_plan(project)
    mapping: dict[str, str] = {}
    total = max(1, len(plan))
    for i, (kind, src) in enumerate(plan):
        if cancelled():
            raise InterruptedError("cancelled")
        progress(i, total, os.path.basename(src))
        sub = root / FOLDERS.get(kind, "Other")
        sub.mkdir(exist_ok=True)
        if kind == "sequence":
            c = next(c for c in project.all_clips() if c.path == src)
            seq_dir = _unique(sub / safe_name(Path(src).parent.name or "sequence"))
            if Path(src).parent.resolve() == seq_dir.resolve():
                mapping[src] = src
                continue
            seq_dir.mkdir(parents=True, exist_ok=True)
            for f in sequence_files(c):
                if os.path.exists(f):
                    shutil.copy2(f, seq_dir / os.path.basename(f))
            mapping[src] = str(seq_dir / os.path.basename(src))
        else:
            if Path(src).resolve().parent == sub.resolve():
                mapping[src] = src        # already in place
                continue
            dest = _unique(sub / os.path.basename(src))
            shutil.copy2(src, dest)
            mapping[src] = str(dest)
    progress(total, total, "")
    newp = project.clone()
    for c in newp.all_clips():
        if c.path in mapping:
            c.path = mapping[c.path]
    newp.bin = [mapping.get(b, b) for b in newp.bin]
    out = root / (safe_name(project.name) + EXT)
    newp.save(str(out))
    return str(out)


def safe_name(s: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s).strip(" .")
    return s or "Project"


def relink(project: Project, folder: str) -> int:
    """Look for missing files (by name) inside folder and its subfolders. Returns how many were found."""
    want = {}
    for c in project.offline_clips():
        name = os.path.basename(c.path) if c.kind != "sequence" else os.path.basename(os.path.dirname(c.path))
        want.setdefault(name.lower(), []).append(c)
    found = 0
    for dirpath, dirnames, filenames in os.walk(folder):
        names = [n.lower() for n in filenames] + [d.lower() for d in dirnames]
        for n in names:
            for c in want.get(n, []):
                if not c.offline:
                    continue
                if c.kind == "sequence":
                    cand = os.path.join(dirpath, n, os.path.basename(c.path))
                    real = [d for d in dirnames if d.lower() == n]
                    if real:
                        cand = os.path.join(dirpath, real[0], os.path.basename(c.path))
                    if first_sequence_frame(cand):
                        c.path, c.offline = cand, False
                        found += 1
                else:
                    real = next(f for f in filenames if f.lower() == n) if n in [f.lower() for f in filenames] else None
                    if real:
                        c.path, c.offline = os.path.join(dirpath, real), False
                        found += 1
    return found
