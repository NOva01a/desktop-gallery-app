"""Desktop Gallery's link to the shared in-app updater (app_updater.py / update_dialog.py)."""
from __future__ import annotations

from pathlib import Path

import app_updater as U

from .settings import settings

ROOT = Path(__file__).resolve().parent.parent.parent      # <install>  (…\app\dgallery\updates.py)
REPO = "NOva01a/desktop-gallery-app"                       # fixed: updates only ever come from here

CONFIG = U.UpdateConfig(app_id="desktop-gallery", app_name="Desktop Gallery", repo=REPO, root=ROOT,
                        launch=["{root}/python/pythonw.exe", "{root}/app/main.py"])


class _Prefs:
    def get(self, key, default=None):
        v = settings().get(key)
        return default if v in ("", None) else v

    def set(self, key, value):
        settings().set(key, value)


PREFS = _Prefs()


def describe_installed() -> str:
    return U.describe(U.read_build_info(CONFIG.app_dir))


def show(window):
    from update_dialog import open_updates
    open_updates(CONFIG, PREFS, window, window.close)


def startup(window):
    from update_dialog import on_startup
    on_startup(CONFIG, PREFS, window, window.close)
