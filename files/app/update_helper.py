"""Swaps in an update (or rolls one back) after the app has closed. Standard library only.

Started by app_updater.py from a copy in <install>/.update, so it can rename the app folder:
    pythonw.exe -I update_helper.py --mode update|rollback --root <install> --app-folder app
                --pid <app pid> --launch '["{root}/python/pythonw.exe", ...]' [--new <staged folder>]

update:    app -> app.previous (an older app.previous is removed first), new -> app
rollback:  app and app.previous trade places (so you can also go forward again)
If a step fails, the original app folder is put back. The result is written to
<install>/update-result.json, which the app shows once when it starts, then the app is
started again.
"""
import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

BACKUP = "app.previous"
STAGING = ".update"


def wait_for_exit(pid: int, timeout: float = 60.0) -> bool:
    if os.name == "nt":
        import ctypes
        SYNCHRONIZE, WAIT_OBJECT_0 = 0x00100000, 0
        k = ctypes.windll.kernel32
        h = k.OpenProcess(SYNCHRONIZE, False, pid)
        if not h:
            return True                     # already gone
        try:
            return k.WaitForSingleObject(h, int(timeout * 1000)) == WAIT_OBJECT_0
        finally:
            k.CloseHandle(h)
    end = time.time() + timeout
    while time.time() < end:
        try:
            os.kill(pid, 0)
        except OSError:
            return True
        time.sleep(0.2)
    return False


def retry(fn, what: str, tries: int = 40):
    """Antivirus scanners and Explorer windows can hold files for a moment; keep trying ~20 s."""
    for i in range(tries):
        try:
            return fn()
        except OSError:
            if i == tries - 1:
                raise
            time.sleep(0.5)


def rmtree(p: Path):
    def onerror(func, path, _exc):
        os.chmod(path, stat.S_IWRITE)
        func(path)
    if p.exists():
        retry(lambda: shutil.rmtree(p, onerror=onerror), f"remove {p}")


def build_of(folder: Path):
    try:
        return json.loads((folder / "build_info.json").read_text(encoding="utf-8")).get("build")
    except (OSError, ValueError, AttributeError):
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("update", "rollback"), required=True)
    ap.add_argument("--root", required=True)
    ap.add_argument("--app-folder", default="app")
    ap.add_argument("--pid", type=int, required=True)
    ap.add_argument("--launch", required=True)
    ap.add_argument("--new")
    a = ap.parse_args()

    root = Path(a.root).resolve()
    if a.app_folder != "app":                 # all three apps use "app"; refuse anything else
        return 2
    app, prev = root / a.app_folder, root / BACKUP
    result = {"mode": a.mode, "ok": False, "time": time.time(), "from_build": build_of(app)}

    def finish(ok: bool, message: str):
        result.update(ok=ok, message=message, to_build=build_of(app))
        try:
            (root / "update-result.json").write_text(json.dumps(result), encoding="utf-8")
        except OSError:
            pass

    if not (root / "python").is_dir() or not app.is_dir():
        finish(False, "The app folder wasn't where it was expected, so nothing was changed.")
        return 1
    if not wait_for_exit(a.pid):
        finish(False, "The app didn't close in time, so nothing was changed.")
        return 1

    try:
        if a.mode == "update":
            new = Path(a.new or "").resolve()
            staging = (root / STAGING).resolve()
            if staging not in new.parents or not new.is_dir():
                finish(False, "The update files weren't in the expected place, so nothing was changed.")
                return 1
            rmtree(prev)
            retry(lambda: app.rename(prev), "move app aside")
            try:
                retry(lambda: new.rename(app), "move update in")
            except OSError:
                retry(lambda: prev.rename(app), "restore app")      # put the old version back
                raise
            finish(True, "Updated")
        else:
            if not prev.is_dir():
                finish(False, "There's no previous version to go back to.")
                return 1
            tmp = root / (BACKUP + ".swap")
            rmtree(tmp)
            retry(lambda: app.rename(tmp), "move app aside")
            try:
                retry(lambda: prev.rename(app), "restore previous")
            except OSError:
                retry(lambda: tmp.rename(app), "restore app")
                raise
            retry(lambda: tmp.rename(prev), "keep the newer version")
            finish(True, "Rolled back")
    except OSError as e:
        finish(False, f"Couldn't swap the app files ({e}). The previous version was kept.")

    try:   # start the app again, whatever happened
        cmd = [part.replace("{root}", str(root)) for part in json.loads(a.launch)]
        if not cmd or not Path(cmd[0]).resolve().is_relative_to(root):   # only the app's own Python
            return 0
        flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0   # DETACHED_PROCESS | NEW_PROCESS_GROUP
        subprocess.Popen(cmd, cwd=str(root), close_fds=True, creationflags=flags)
    except (OSError, ValueError):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
