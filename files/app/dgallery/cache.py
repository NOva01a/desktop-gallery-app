"""On-disk cache locations, sizes, clearing and the automatic size limit.

Layout inside the cache folder:
    photos/   thumbnails of photos
    videos/   thumbnails of videos (+ a small .json with the duration)
    strips/   timeline thumbnail strips of videos you have opened
    waves/    audio waveforms (audio files and the sound of video clips)
"""
from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path

from .settings import settings
from .utils import app_data_dir

KINDS = ("photos", "videos", "strips", "waves")


def default_root() -> Path:
    return app_data_dir() / "cache"


def root() -> Path:
    custom = settings().get("cache/dir")
    p = Path(custom) if custom else default_root()
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError:          # e.g. a removed USB drive: fall back to the default
        p = default_root()
        p.mkdir(parents=True, exist_ok=True)
    return p


def folder(kind: str) -> Path:
    p = root() / kind
    p.mkdir(parents=True, exist_ok=True)
    return p


def _files(kind: str):
    p = root() / kind
    if not p.exists():
        return []
    out = []
    with os.scandir(p) as it:
        for e in it:
            if e.is_file():
                try:
                    st = e.stat()
                    out.append((e.path, st.st_size, st.st_mtime))
                except OSError:
                    pass
    return out


def size_of(kind: str) -> int:
    return sum(s for _, s, _ in _files(kind))


def clear(kind: str):
    p = root() / kind
    if p.exists():
        shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True, exist_ok=True)
    # remove the old (pre-settings) cache location too, if it is still around
    legacy = app_data_dir() / "thumbs"
    if legacy.exists():
        shutil.rmtree(legacy, ignore_errors=True)


def touch(path: str | Path):
    """Mark a cache file as recently used (the size limit removes least recently used first)."""
    try:
        os.utime(path, None)
    except OSError:
        pass


def enforce_limit(limit_mb: int | None = None):
    limit = (limit_mb if limit_mb is not None else settings().get("cache/limit_mb")) * 1024 * 1024
    if limit <= 0:
        return
    files = [f for k in KINDS for f in _files(k)]
    total = sum(s for _, s, _ in files)
    if total <= limit:
        return
    files.sort(key=lambda f: f[2])              # oldest use first
    target = limit * 0.8                         # trim to 80% so we don't clean on every start
    for path, size, _ in files:
        if total <= target:
            break
        try:
            os.remove(path)
            total -= size
        except OSError:
            pass


def enforce_limit_in_background():
    threading.Thread(target=enforce_limit, daemon=True).start()


def human(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)
