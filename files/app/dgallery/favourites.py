"""Favourites, stored in a small hidden file in each folder (.gallery_favourites.json).

Keeping them next to the files means favourites stay with the folder when it's moved,
copied to another drive or opened from a different parent folder.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

FILE_NAME = ".gallery_favourites.json"

_cache: dict[str, set[str]] = {}       # folder (normcase) -> set of file names


def _folder_key(folder: str) -> str:
    return os.path.normcase(os.path.normpath(folder))


def _load(folder: str) -> set[str]:
    k = _folder_key(folder)
    s = _cache.get(k)
    if s is None:
        s = set()
        try:
            data = json.loads((Path(folder) / FILE_NAME).read_text(encoding="utf-8"))
            s = set(data.get("favourites", []))
        except Exception:
            pass
        _cache[k] = s
    return s


def _save(folder: str, names: set[str]):
    f = Path(folder) / FILE_NAME
    try:
        if not names:
            if f.exists():
                f.unlink()
            return
        if sys.platform == "win32" and f.exists():
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(f), 0x80)    # normal, so it can be rewritten
        f.write_text(json.dumps({"favourites": sorted(names)}, indent=1), encoding="utf-8")
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(f), 0x02)    # hidden
    except Exception as e:
        print("favourites: couldn't save", f, e)


def is_favourite(path: str) -> bool:
    return os.path.basename(path) in _load(os.path.dirname(path))


def set_favourite(path: str, on: bool):
    folder, name = os.path.dirname(path), os.path.basename(path)
    names = _load(folder)
    if on:
        names.add(name)
    else:
        names.discard(name)
    _save(folder, names)


def toggle(path: str) -> bool:
    on = not is_favourite(path)
    set_favourite(path, on)
    return on


def rename(old: str, new: str):
    """Keep the star when a file gets a new name (e.g. saved as a copy is NOT a rename)."""
    if is_favourite(old):
        set_favourite(old, False)
        set_favourite(new, True)


def forget_cache():
    _cache.clear()
