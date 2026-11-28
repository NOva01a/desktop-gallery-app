"""Shared helpers: paths, ffmpeg location, media probing, time formatting."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np

PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".3gp", ".wmv", ".mts", ".m2ts"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma"}

APP_NAME = "Desktop Gallery"
BACKUP_DIR_NAME = ".gallery_originals"

# Hide console windows for ffmpeg calls on Windows
CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def app_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(Path.home(), ".local", "share")
    p = Path(base) / "DesktopGallery"
    p.mkdir(parents=True, exist_ok=True)
    return p


def media_kind(path: str | Path) -> str | None:
    ext = Path(path).suffix.lower()
    if ext in PHOTO_EXTS:
        return "photo"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in AUDIO_EXTS:
        return "audio"
    return None


_ffmpeg_cache: str | None = None


def ffmpeg_exe() -> str:
    """Bundled ffmpeg (imageio-ffmpeg) first, then PATH."""
    global _ffmpeg_cache
    if _ffmpeg_cache:
        return _ffmpeg_cache
    exe = None
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        exe = None
    if not exe:
        exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("ffmpeg not found. Install the 'imageio-ffmpeg' package or put ffmpeg on PATH.")
    _ffmpeg_cache = exe
    return exe


def run_hidden(args, **kw):
    return subprocess.run(args, creationflags=CREATE_NO_WINDOW, **kw)


def popen_hidden(args, **kw):
    return subprocess.Popen(args, creationflags=CREATE_NO_WINDOW, **kw)


def fmt_time(seconds: float, show_ms: bool = False) -> str:
    if seconds is None or seconds != seconds or seconds < 0:
        seconds = 0.0
    total_ms = int(round(seconds * 1000))
    h, rem = divmod(total_ms, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    base = f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
    return f"{base}.{ms // 10:02d}" if show_ms else base


def safe_unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem, suf = path.stem, path.suffix
    i = 1
    while True:
        cand = path.with_name(f"{stem}_{i}{suf}")
        if not cand.exists():
            return cand
        i += 1


def backup_path_for(path: Path) -> Path:
    return path.parent / BACKUP_DIR_NAME / path.name


def ensure_backup(path: Path) -> Path:
    """Keep a copy of the untouched original before the first overwrite."""
    bp = backup_path_for(path)
    if not bp.exists():
        bp.parent.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.kernel32.SetFileAttributesW(str(bp.parent), 0x02)  # hidden
            except Exception:
                pass
        shutil.copy2(path, bp)
    return bp


def has_backup(path: Path) -> bool:
    return backup_path_for(Path(path)).exists()


def restore_backup(path: Path) -> bool:
    bp = backup_path_for(Path(path))
    if not bp.exists():
        return False
    shutil.copy2(bp, path)
    bp.unlink()
    try:
        bp.parent.rmdir()
    except OSError:
        pass
    return True


def natural_key(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]
