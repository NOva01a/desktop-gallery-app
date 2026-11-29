"""In-app updates from the app's GitHub releases. Standard library only.

The same file is used by Desktop Gallery, Comfy Cleaner and Audio Converter; each app
passes an UpdateConfig with its own name, repository and folder layout.

How an update works
  1. Only when the user asks (or turned on "check when the app starts"): ask GitHub for
     the newest release of the app's repository: the latest stable release, or the
     rolling test build of a branch ("test-<branch>").
  2. Read the release's update.json and compare its build number with build_info.json in
     the installed app folder. If the new version needs different libraries, the app
     says so and points to the full setup instead of updating half-way.
  3. Download app-update.zip, check its size and SHA-256 against update.json, unpack it
     safely into <install>/.update/new, check every .py file compiles.
  4. The app closes and update_helper.py swaps the folders: app -> app.previous,
     new -> app, then starts the app again. If anything fails it puts the old folder
     back. app.previous allows rolling back.

Only the app's own files are replaced. Python, the libraries, ffmpeg, settings and caches
are never touched.

Safety
  * HTTPS only, to a fixed list of GitHub hosts (redirects to anything else are refused),
    with normal certificate checks. Nothing is uploaded; GitHub only sees an ordinary
    download request with a "<App> updater" user agent.
  * The repository is fixed in the app's code, not a setting.
  * Size limits on everything downloaded; the package must match the SHA-256 in
    update.json, and update.json must name this app and repository.
  * Zip entries can't escape the staging folder (no absolute paths, "..", drive letters
    or links) and must all be inside app/.
  * Never installs an older build unless the user explicitly rolls back.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import ssl
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

API = "https://api.github.com"
ALLOWED_HOSTS = {"api.github.com", "github.com", "objects.githubusercontent.com",
                 "release-assets.githubusercontent.com", "github-releases.githubusercontent.com"}
MANIFEST_NAME = "update.json"
PACKAGE_NAME = "app-update.zip"
BUILD_INFO = "build_info.json"
STAGING = ".update"
BACKUP = "app.previous"
RESULT_FILE = "update-result.json"
MAX_API = 2 * 1024 * 1024
MAX_MANIFEST = 64 * 1024
MAX_PACKAGE = 64 * 1024 * 1024
MAX_UNPACKED = 256 * 1024 * 1024
MAX_FILES = 5000
TIMEOUT = 20
_SHA = re.compile(r"^[0-9a-f]{64}$")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


class UpdateError(Exception):
    """Something went wrong; the message is written for the user."""


@dataclass
class UpdateConfig:
    app_id: str                 # e.g. "desktop-gallery" (must match update.json)
    app_name: str               # shown to the user
    repo: str                   # "owner/name" on GitHub, fixed in code
    root: Path                  # the installed folder (contains python/ and app/)
    launch: list[str]           # command to start the app; "{root}" is replaced
    app_folder: str = "app"     # the folder that gets replaced

    @property
    def app_dir(self) -> Path:
        return self.root / self.app_folder

    @property
    def staging(self) -> Path:
        return self.root / STAGING

    @property
    def helper_python(self) -> Path:
        pyw = self.root / "python" / "pythonw.exe"
        return pyw if pyw.is_file() else Path(sys.executable)


@dataclass
class Release:
    channel: str
    tag: str
    version: str
    build: int
    branch: str
    commit: str
    libs: str
    sha256: str
    size: int
    notes: str
    package_url: str
    page_url: str
    setup_url: str | None = None
    published: str = ""
    extra: dict = field(default_factory=dict)

    def label(self) -> str:
        kind = "test build" if self.channel == "test" else "release"
        return f"{self.version} ({kind}, build {self.build})"


# ===================================================================================== installed copy
def read_build_info(app_dir: Path) -> dict | None:
    """build_info.json is written by the GitHub build. Copies run from source don't have one
    and can't update themselves."""
    try:
        info = json.loads((app_dir / BUILD_INFO).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(info, dict) or not isinstance(info.get("build"), int):
        return None
    return info


def describe(info: dict | None) -> str:
    if not info:
        return "a copy that wasn't installed from a GitHub build (can't update itself)"
    kind = "test build" if info.get("channel") == "test" else "release"
    extra = f", branch {info.get('branch')}" if info.get("channel") == "test" else ""
    return f"{info.get('version')} ({kind}, build {info.get('build')}{extra})"


def is_installed(cfg: UpdateConfig) -> bool:
    return read_build_info(cfg.app_dir) is not None and (cfg.root / "python").is_dir()


# ===================================================================================== network
def _check_url(url: str):
    p = urllib.parse.urlparse(url)
    if p.scheme != "https" or (p.hostname or "").lower() not in ALLOWED_HOSTS or p.port not in (None, 443) \
            or p.username or p.password:
        raise UpdateError("The update server sent an unexpected address, so nothing was downloaded.")


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener():
    ctx = ssl.create_default_context()           # normal certificate and host-name checks
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), _CheckedRedirects())


def _get(url: str, limit: int, app_name: str, accept: str = "application/octet-stream", progress=None) -> bytes:
    _check_url(url)
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": f"{app_name} updater",
                                               "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with _opener().open(req, timeout=TIMEOUT) as r:
            _check_url(r.geturl())
            total = int(r.headers.get("Content-Length") or 0)
            if total > limit:
                raise UpdateError("The download is larger than expected, so it was stopped.")
            chunks, got = [], 0
            while True:
                b = r.read(65536)
                if not b:
                    break
                got += len(b)
                if got > limit:
                    raise UpdateError("The download is larger than expected, so it was stopped.")
                chunks.append(b)
                if progress:
                    progress(got, total)
            return b"".join(chunks)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UpdateError("not-found") from None
        if e.code in (403, 429):
            raise UpdateError("GitHub is limiting requests from your connection right now. "
                              "Try again in an hour.") from None
        raise UpdateError(f"GitHub answered with an error (HTTP {e.code}). Try again later.") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise UpdateError(f"Couldn't reach GitHub. Check your internet connection. ({reason})") from None


def test_tag(branch: str) -> str:
    return "test-" + re.sub(r"[^A-Za-z0-9._-]+", "-", branch or "main").strip("-")


def fetch_release(cfg: UpdateConfig, channel: str, branch: str = "main") -> Release:
    """Looks up the newest release for a channel ("stable" or "test")."""
    if channel == "stable":
        url = f"{API}/repos/{cfg.repo}/releases/latest"
        missing = "There's no stable release yet."
    else:
        tag = test_tag(branch)
        url = f"{API}/repos/{cfg.repo}/releases/tags/{urllib.parse.quote(tag)}"
        missing = f"There's no test build for the '{branch}' branch right now."
    try:
        rel = json.loads(_get(url, MAX_API, cfg.app_name, "application/vnd.github+json"))
    except UpdateError as e:
        if str(e) == "not-found":
            raise UpdateError(missing) from None
        raise
    except ValueError:
        raise UpdateError("GitHub sent something unexpected. Try again later.") from None
    assets = {a.get("name"): a for a in rel.get("assets", []) if isinstance(a, dict)}
    if MANIFEST_NAME not in assets or PACKAGE_NAME not in assets:
        raise UpdateError("This release can't be installed from inside the app. Use the full setup from the "
                          "release page instead.")

    def asset_url(a):
        u = str(a.get("browser_download_url", ""))
        p = urllib.parse.urlparse(u)
        if p.hostname != "github.com" or not p.path.lower().startswith(f"/{cfg.repo.lower()}/releases/download/"):
            raise UpdateError("The release points to a file outside this app's repository, so it was ignored.")
        return u

    try:
        m = json.loads(_get(asset_url(assets[MANIFEST_NAME]), MAX_MANIFEST, cfg.app_name))
    except UpdateError as e:
        if str(e) == "not-found":
            raise UpdateError("The release is incomplete. Try again in a few minutes.") from None
        raise
    except ValueError:
        raise UpdateError("The release's update information is damaged.") from None
    return _validate_manifest(cfg, m, rel, asset_url(assets[PACKAGE_NAME]),
                              next((asset_url(a) for n, a in assets.items() if n and n.endswith(".zip")
                                    and n != PACKAGE_NAME), None))


def _validate_manifest(cfg, m, rel, package_url, setup_url) -> Release:
    def bad(why):
        raise UpdateError(f"The release's update information isn't valid ({why}), so nothing was installed.")
    if not isinstance(m, dict):
        bad("not an object")
    if m.get("app") != cfg.app_id:
        bad("it's for a different app")
    if str(m.get("repo", "")).lower() != cfg.repo.lower():
        bad("it's from a different repository")
    if m.get("channel") not in ("stable", "test"):
        bad("unknown channel")
    build, size = m.get("build"), m.get("size")
    if not isinstance(build, int) or isinstance(build, bool) or build <= 0:
        bad("build number")
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= MAX_PACKAGE:
        bad("size")
    for k in ("version", "branch", "commit", "libs"):
        if not isinstance(m.get(k), str) or len(m[k]) > 100:
            bad(k)
    if not _SHA.match(str(m.get("sha256", ""))):
        bad("checksum")
    notes = m.get("notes", "")
    if not isinstance(notes, str):
        notes = ""
    return Release(channel=m["channel"], tag=str(rel.get("tag_name", ""))[:100], version=m["version"],
                   build=build, branch=m["branch"], commit=m["commit"], libs=m["libs"], sha256=m["sha256"],
                   size=size, notes=notes[:20000], package_url=package_url,
                   page_url=str(rel.get("html_url", f"https://github.com/{cfg.repo}/releases")),
                   setup_url=setup_url, published=str(rel.get("published_at", ""))[:40])


# ===================================================================================== decisions
def compare(info: dict | None, rel: Release) -> str:
    """'newer', 'same' or 'older' (the release compared with what's installed)."""
    cur = (info or {}).get("build", 0)
    return "newer" if rel.build > cur else "same" if rel.build == cur else "older"


def needs_setup(info: dict | None, rel: Release) -> bool:
    """True when the new version needs different libraries than the installed ones."""
    return bool(info) and info.get("libs") != rel.libs


# ===================================================================================== staging
def _rmtree(p: Path):
    def onerror(func, path, _exc):
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except OSError:
            pass
    if p.exists():
        shutil.rmtree(p, onerror=onerror)


def safe_extract(zip_path: Path, dest: Path, top: str = "app") -> Path:
    """Unpacks only entries under '<top>/' into dest/<top>, refusing anything that could
    land outside it. Returns dest/<top>."""
    dest = dest.resolve()
    out = dest / top
    with zipfile.ZipFile(zip_path) as z:
        infos = z.infolist()
        if len(infos) > MAX_FILES:
            raise UpdateError("The update has too many files.")
        if sum(i.file_size for i in infos) > MAX_UNPACKED:
            raise UpdateError("The update is too large when unpacked.")
        for i in infos:
            name = i.filename
            mode = (i.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise UpdateError("The update contains a link, which isn't allowed.")
            parts = name.replace("\\", "/").split("/")
            if name.startswith(("/", "\\")) or ":" in name or ".." in parts or parts[0] != top:
                raise UpdateError("The update contains a file outside the app folder, which isn't allowed.")
            target = (dest / name).resolve()
            if dest != target and dest not in target.parents:
                raise UpdateError("The update contains a file outside the app folder, which isn't allowed.")
            if name.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(i) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, 65536)
    if not out.is_dir():
        raise UpdateError("The update is empty.")
    return out


def download_and_stage(cfg: UpdateConfig, rel: Release, progress=None) -> Path:
    """Downloads and checks the update, then unpacks it next to the app. Nothing in the
    running app changes. Returns the folder that will replace the app folder."""
    info = read_build_info(cfg.app_dir)
    if info is None:
        raise UpdateError("This copy wasn't installed from a GitHub build, so it can't update itself.")
    if compare(info, rel) != "newer":
        raise UpdateError("That isn't newer than what's installed.")
    if needs_setup(info, rel):
        raise UpdateError("This version needs updated libraries. Download the full setup from the release page.")
    data = _get(rel.package_url, MAX_PACKAGE, cfg.app_name, progress=progress)
    if len(data) != rel.size or hashlib.sha256(data).hexdigest() != rel.sha256:
        raise UpdateError("The download doesn't match the release's checksum, so it wasn't installed. "
                          "Nothing was changed.")
    _rmtree(cfg.staging)
    cfg.staging.mkdir(parents=True)
    zpath = cfg.staging / PACKAGE_NAME
    zpath.write_bytes(data)
    try:
        new = safe_extract(zpath, cfg.staging / "new", top=cfg.app_folder)
    except zipfile.BadZipFile:
        raise UpdateError("The download is damaged. Nothing was changed.") from None
    zpath.unlink()
    new_info = read_build_info(new)
    if not new_info or new_info.get("build") != rel.build or new_info.get("app") != cfg.app_id:
        raise UpdateError("The update's contents don't match the release. Nothing was changed.")
    for py in new.rglob("*.py"):          # catches a broken package before the app closes
        try:
            compile(py.read_text(encoding="utf-8"), str(py), "exec")
        except (SyntaxError, UnicodeDecodeError, ValueError) as e:
            raise UpdateError(f"The update has a broken file ({py.name}: {e}). Nothing was changed.") from None
    return new


# ===================================================================================== swap / roll back
def previous_build(cfg: UpdateConfig) -> dict | None:
    return read_build_info(cfg.root / BACKUP)


def _launch_helper(cfg: UpdateConfig, mode: str, new: Path | None):
    helper_src = cfg.app_dir / "update_helper.py"
    if not helper_src.is_file():
        raise UpdateError("update_helper.py is missing from the app folder.")
    cfg.staging.mkdir(exist_ok=True)
    helper = cfg.staging / "update_helper.py"
    shutil.copy2(helper_src, helper)          # run a copy: the app folder itself gets renamed
    args = [str(cfg.helper_python), "-I", str(helper), "--mode", mode, "--root", str(cfg.root),
            "--app-folder", cfg.app_folder, "--pid", str(os.getpid()), "--launch", json.dumps(cfg.launch)]
    if new is not None:
        args += ["--new", str(new)]
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | 0x08000000  # no window
    subprocess.Popen(args, cwd=str(cfg.staging), close_fds=True, creationflags=flags,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def start_update(cfg: UpdateConfig, new: Path):
    """Call right before the app quits."""
    _launch_helper(cfg, "update", new)


def start_rollback(cfg: UpdateConfig):
    if previous_build(cfg) is None:
        raise UpdateError("There's no previous version to go back to.")
    _launch_helper(cfg, "rollback", None)


def take_result(cfg: UpdateConfig) -> dict | None:
    """The outcome of the last update / roll back (shown once after the app starts)."""
    p = cfg.root / RESULT_FILE
    try:
        res = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        p.unlink()
    except OSError:
        pass
    return res if isinstance(res, dict) else None


def cleanup(cfg: UpdateConfig):
    """Removes leftovers from an earlier update (called a while after start-up)."""
    if cfg.staging.exists() and time.time() - cfg.staging.stat().st_mtime > 60:
        _rmtree(cfg.staging)
