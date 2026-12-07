"""The tools AI apps can use through MCP. All of them only *read*.

Each handler runs on the Qt main thread (mcp_server makes sure of that) and returns MCP
tool-result content. Arguments are already checked against the tool's schema.

Privacy: the user adds folders to the gallery from any drive. The AI only ever sees each
folder by its own name ("Videos", or "Videos (2)" when two share a name) and paths inside
it as "<folder name>/sub/file.mp4", so it doesn't see drive letters, the user's Windows
user name or the rest of the disk layout. Files outside the gallery folders are named by
file name only. The AI can't add, remove or browse folders.
"""
from __future__ import annotations

import base64
import json
import os

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt

from .mcp_server import LEVEL_READ, Tool, ToolError

MAX_CLIPS = 500
R = lambda x: round(float(x), 3)       # noqa: E731  (times in seconds, to the millisecond)


def _json(data) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=1)}],
            "structuredContent": data}


class ToolContext:
    """What the tools can see: the main window, plus the last preview frame."""

    def __init__(self, window):
        self.w = window
        self.last_frame = None          # (QImage, time)
        window.project_editor.engine.frameReady.connect(self._frame)

    def _frame(self, img, t):
        self.last_frame = (img, t)

    # ------------------------------------------------------------ paths
    def rel(self, path: str) -> str | None:
        """"<folder name>/path inside it" for a file in one of the gallery folders, otherwise None."""
        from .library import root_of
        if not path or not self.w.roots:
            return None
        root = root_of(path, self.w.roots)
        if root is None:
            return None
        try:
            inner = os.path.relpath(os.path.abspath(path), os.path.abspath(root)).replace("\\", "/")
        except ValueError:
            return None
        return f"{self.w.root_labels()[root]}/{inner}"

    def folder_names(self) -> list[str]:
        labels = self.w.root_labels()
        return [labels[r] for r in self.w.roots]

    def file_info(self, path: str) -> dict:
        return {"file": os.path.basename(path or ""), "in_gallery": self.rel(path)}


# =====================================================================================
def _app_state(ctx: ToolContext, _args) -> dict:
    w = ctx.w
    tab = ("gallery", "edit", "export")[w.pages.currentIndex()]
    cur = w.edit_stack.currentWidget()
    if cur is w.project_editor:
        pe = w.project_editor
        edit = {"mode": "video_project", "project": pe.project.name, "saved_to_file": bool(pe.project.path),
                "unsaved_changes": bool(pe.dirty)}
    elif cur is w.video_editor and w.video_editor.path:
        edit = {"mode": "simple_video_edit", **ctx.file_info(w.video_editor.path),
                "duration": R(w.video_editor.view.duration()), "unsaved_changes": bool(w.video_editor.is_dirty())}
    elif cur is w.photo_editor and w.photo_editor.path:
        edit = {"mode": "photo_edit", **ctx.file_info(w.photo_editor.path),
                "unsaved_changes": bool(w.photo_editor.is_dirty())}
    else:
        edit = {"mode": "nothing_open"}
    counts = {}
    for it in w.all_items:
        counts[it.kind] = counts.get(it.kind, 0) + 1
    return _json({"app": "Desktop Gallery", "current_tab": tab,
                  "gallery_folders": ctx.folder_names(),
                  "gallery_counts": counts, "edit_tab": edit,
                  "ai_access": "read-only (this version can't change, save, export or delete anything)"})


def _clip_summary(ctx, c) -> dict:
    d = {"id": c.id, "kind": c.kind, **ctx.file_info(c.path), "start": R(c.start), "end": R(c.end),
         "length": R(c.length)}
    if c.src_dur is not None or c.kind != "image":
        d["source_in"], d["source_out"] = R(c.src_in), R(c.src_out)
    if c.speed != 1.0:
        d["speed"] = c.speed
    if c.link:
        d["linked_group"] = c.link
    if c.offline:
        d["missing_file"] = True
    if c.trans_in:
        d["transition_in"] = c.trans_in
    if c.trans_out:
        d["transition_out"] = c.trans_out
    if c.name:
        d["name"] = c.name
    return d


def _project(ctx: ToolContext, _args) -> dict:
    pe = ctx.w.project_editor
    pr = pe.project
    tracks, n = [], 0
    for t in pr.tracks:
        clips = []
        for c in t.clips:
            if n >= MAX_CLIPS:
                break
            clips.append(_clip_summary(ctx, c))
            n += 1
        tr = {"id": t.id, "kind": t.kind, "name": t.name, "clips": clips}
        if t.hidden:
            tr["hidden" if t.kind == "video" else "muted"] = True
        if t.kind == "video" and t.blend != "normal":
            tr["blend"] = t.blend
        tracks.append(tr)
    data = {"name": pr.name,
            "open_in_edit_tab": ctx.w.edit_stack.currentWidget() is pe,
            "saved_to_file": bool(pr.path), "unsaved_changes": bool(pe.dirty),
            "canvas": {"width": pr.width, "height": pr.height, "fps": pr.fps, "background": pr.background,
                       "output_scale_percent": pr.output_scale,
                       "output_size": {"width": pr.output_size()[0], "height": pr.output_size()[1]}},
            "duration": R(pr.duration()), "playhead": R(pe.engine.t),
            "mark_in": None if pe.mark_in is None else R(pe.mark_in),
            "mark_out": None if pe.mark_out is None else R(pe.mark_out),
            "tracks_note": "Video tracks are listed top to bottom; the last video track is the main track.",
            "tracks": tracks}
    if n >= MAX_CLIPS:
        data["truncated"] = f"Only the first {MAX_CLIPS} clips are listed"
    return _json(data)


def _clip(ctx: ToolContext, args) -> dict:
    pe = ctx.w.project_editor
    c = pe.project.clip_by_id(args["clip_id"])
    if c is None:
        raise ToolError("No clip with that id in the open project (use get_project to see the ids)")
    t = pe.project.track_of(c)
    d = _clip_summary(ctx, c)
    d["track"] = {"id": t.id, "name": t.name, "kind": t.kind} if t else None
    d["settings"] = {
        "volume_percent": c.volume, "muted": c.muted, "fade_in": c.fade_in, "fade_out": c.fade_out,
        "opacity": c.opacity, "position": {"x": c.x, "y": c.y}, "scale": c.scale,
        "stretch": {"x": c.stretch_x, "y": c.stretch_y}, "rotation": c.rotation,
        "flip": {"horizontal": c.flip_h, "vertical": c.flip_v},
        "crop": dict(zip(("left", "top", "right", "bottom"), c.crop)),
        "locked": c.locked, "background_fill": c.fill, "colour_look": c.look or None,
        "source_size": [c.src_w, c.src_h] if c.src_w else None, "has_sound": c.has_audio}
    d["settings_note"] = ("position x/y are offsets of the centre as fractions of the canvas; scale 1 fits the "
                          "canvas; rotation is clockwise degrees; crop is the fraction hidden on each side")
    return _json(d)


def _media(ctx: ToolContext, args) -> dict:
    w = ctx.w
    if not w.roots:
        raise ToolError("No folders have been added to the gallery in Desktop Gallery")
    kind = args.get("kind", "all")
    q = (args.get("name_contains") or "").lower()
    offset, limit = args.get("offset", 0), args.get("limit", 50)
    items = [it for it in w.all_items if (kind == "all" or it.kind == kind) and (not q or q in it.name.lower())]
    items.sort(key=lambda it: it.date, reverse=True)
    page = items[offset: offset + limit]
    out = []
    for it in page:
        d = {"path": ctx.rel(it.path), "kind": it.kind, "date": it.date.isoformat(timespec="seconds"),
             "size_mb": round(it.size / 1e6, 2)}
        if it.duration:
            d["duration"] = R(it.duration)
        out.append(d)
    return _json({"gallery_folders": ctx.folder_names(), "total_matching": len(items),
                  "offset": offset, "returned": len(out), "items": out})


def _preview(ctx: ToolContext, args) -> dict:
    pe = ctx.w.project_editor
    if ctx.w.edit_stack.currentWidget() is not pe:
        raise ToolError("The video project isn't open in the Edit tab, so there's no preview to show")
    if ctx.last_frame is None:
        raise ToolError("No preview frame has been drawn yet. Ask the user to open the Edit tab")
    img, t = ctx.last_frame
    m = args.get("max_size", 768)
    if max(img.width(), img.height()) > m:
        img = img.scaled(m, m, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    text = (f"Preview of '{pe.project.name}' at {t:.2f} s ({img.width()}×{img.height()}). "
            "Guides and selection boxes aren't included.")
    return {"content": [{"type": "image", "data": base64.b64encode(bytes(ba)).decode("ascii"),
                         "mimeType": "image/png"}, {"type": "text", "text": text}]}


# =====================================================================================
NOARGS = {"type": "object", "properties": {}, "additionalProperties": False}


def make_tools(window) -> list[Tool]:
    ctx = ToolContext(window)
    b = lambda fn: (lambda args: fn(ctx, args))      # noqa: E731
    return [
        Tool("get_app_state", "App state",
             "What's open in Desktop Gallery: the current tab, the names of the folders added to the gallery and "
             "how many photos, videos and audio files they hold, and what's open in the Edit tab.",
             NOARGS, b(_app_state), LEVEL_READ),
        Tool("get_project", "Video project",
             "The video project in the advanced editor: canvas size and frame rate, duration, playhead, marks, "
             "and every track with its clips (ids, files, start/end times in seconds, speed, transitions).",
             NOARGS, b(_project), LEVEL_READ),
        Tool("get_clip", "Clip details",
             "All settings of one clip in the video project: volume, fades, opacity, position, scale, rotation, "
             "flips, crop, colour look. Get clip ids from get_project.",
             {"type": "object", "additionalProperties": False, "required": ["clip_id"],
              "properties": {"clip_id": {"type": "string", "maxLength": 64,
                                         "description": "Clip id from get_project"}}},
             b(_clip), LEVEL_READ),
        Tool("list_media", "Gallery media",
             "Photos, videos and audio files in the gallery folders (paths as '<folder name>/path inside it'), "
             "newest first, with dates, sizes and lengths. Use offset/limit to page through large folders.",
             {"type": "object", "additionalProperties": False, "properties": {
                 "kind": {"type": "string", "enum": ["all", "photo", "video", "audio"], "default": "all"},
                 "name_contains": {"type": "string", "maxLength": 100,
                                   "description": "Only files whose name contains this text"},
                 "offset": {"type": "integer", "minimum": 0, "maximum": 1000000, "default": 0},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50}}},
             b(_media), LEVEL_READ),
        Tool("get_preview_image", "Preview image",
             "A PNG of the video project's preview at the playhead, as the user currently sees it.",
             {"type": "object", "additionalProperties": False, "properties": {
                 "max_size": {"type": "integer", "minimum": 128, "maximum": 1280, "default": 768,
                              "description": "Longest side in pixels"}}},
             b(_preview), LEVEL_READ),
    ]
