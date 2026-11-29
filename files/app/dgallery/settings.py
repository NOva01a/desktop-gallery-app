"""Typed access to the app's persistent settings (stored by Qt in the Windows registry)."""
from __future__ import annotations

import os

from PySide6.QtCore import QSettings

DEFAULTS = {
    "cache/dir": "",                 # "" = default location
    "cache/limit_mb": 2048,
    "perf/hw_decode": True,          # GPU video decoding for playback (Qt)
    "perf/gpu_draw": True,           # draw pictures/video frames with OpenGL
    "perf/preview_quality": "balanced",   # fast | balanced | best (video edit preview)
    "perf/thumb_threads": 0,         # 0 = automatic
    "export/encoder": "auto",        # auto | cpu | nvenc | qsv | amf
    "export/hw_decode": True,        # let ffmpeg decode on the GPU while exporting
    "export/hdr": "sdr",             # sdr (convert) | keep
    "export/detected": "",           # cached encoder detection result: "ffmpegpath|nvenc,qsv"
    "ui/theme": "system",            # system | dark | light
    "ui/autoplay": True,             # start videos automatically in the viewer (never in the editor)
    "project/last_dir": "",          # where projects were last saved / opened
    "export/out_dir": "",            # default output folder for project exports ("" = next to the project)
    "export/loudnorm": False,        # even out loudness on project export
    "update/channel": "",            # "stable" / "test"; empty = match the installed build
    "update/check_on_start": False,  # ask GitHub for a newer version at start-up
    "update/offline": False,         # never connect to the internet (no update checks at all)
    "update/last_check": 0,
    "mcp/enabled": False,            # AI control (MCP server): off until the user turns it on
    "mcp/port": 47615,               # local port (127.0.0.1 only)
    "mcp/token": "",                 # access key; made when AI control is first turned on
}

PREVIEW_SIZES = {"fast": 854, "balanced": 1280, "best": 1920}


def _bool(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).lower() in ("1", "true", "yes", "on")


class AppSettings:
    def __init__(self):
        self.q = QSettings()

    def get(self, key):
        d = DEFAULTS[key]
        v = self.q.value(key, d)
        if isinstance(d, bool):
            return _bool(v)
        if isinstance(d, int):
            try:
                return int(v)
            except (TypeError, ValueError):
                return d
        return v if v is not None else d

    def set(self, key, value):
        self.q.setValue(key, value)

    # convenience
    def preview_max_side(self) -> int:
        return PREVIEW_SIZES.get(self.get("perf/preview_quality"), 1280)

    def thumb_threads(self) -> int:
        n = self.get("perf/thumb_threads")
        if n > 0:
            return n
        # leave headroom on small laptops: half the cores, between 2 and 6
        return max(2, min(6, (os.cpu_count() or 4) // 2))


_instance: AppSettings | None = None


def settings() -> AppSettings:
    global _instance
    if _instance is None:
        _instance = AppSettings()
    return _instance


def apply_startup_environment():
    """Must run before QApplication/Qt Multimedia start: hardware decoding is chosen at load time."""
    s = QSettings("DesktopGallery", "Desktop Gallery")
    hw = _bool(s.value("perf/hw_decode", True))
    if not hw:
        # A defined-but-empty list of device types tells Qt's FFmpeg backend to use no GPU decoder.
        # (A lone comma is used because an empty value can't be stored in a Windows environment.)
        os.environ["QT_FFMPEG_DECODING_HW_DEVICE_TYPES"] = ","
