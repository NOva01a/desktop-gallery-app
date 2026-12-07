"""Packages a build for GitHub releases (run by the GitHub Actions workflow).

Writes to dist/:
  <setup name>.zip    the full setup, as before, with build_info.json in the app folder
  app-update.zip      only the app folder (top-level "app/"), for the in-app updater
  update.json         what the updater checks: app, repo, version, build, libraries, size, SHA-256
  notes.txt           release notes (the commit message)

python tools/make_release.py --app-id desktop-gallery --repo owner/name --version 0.7.0 --build 42
    --channel test --branch mcp --commit <sha> --setup-name "Desktop Gallery Setup v0.7.0"
    --app-rel files/app --requirements requirements.txt --include "Install Desktop Gallery.bat" files ...
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

SKIP_DIRS = {"__pycache__", ".git", ".github", ".update", "app.previous"}


def libs_fingerprint(path: Path) -> str:
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    lines = [ln.strip() for ln in text.split("\n") if ln.strip() and not ln.strip().startswith("#")]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16]


# Commit-message trailers that are bookkeeping, not "what's new" (kept in git, left out of notes).
TRAILERS = re.compile(r"^\s*(co-authored-by|claude-session|signed-off-by)\s*:", re.I)


def clean_notes(msg: str) -> str:
    """The commit message without trailer lines, for the release page and the app's "What's new"."""
    lines = [ln for ln in msg.replace("\r\n", "\n").split("\n") if not TRAILERS.match(ln)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def markdown_safe(text: str) -> str:
    """GitHub hides <words> in release notes as HTML tags; show them as written.
    Text inside `backticks` is already shown as written, so it's left alone."""
    parts = text.split("`")
    for i in range(0, len(parts), 2):          # even parts are outside backticks
        parts[i] = parts[i].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return "`".join(parts)


def copy_item(src: Path, dst: Path):
    if src.is_dir():
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns(*SKIP_DIRS, "*.pyc"))
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def zip_dir(src: Path, out: Path, prefix: str):
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in sorted(src.rglob("*")):
            if any(part in SKIP_DIRS for part in p.relative_to(src).parts) or p.suffix == ".pyc":
                continue
            arc = f"{prefix}/{p.relative_to(src).as_posix()}"
            if p.is_dir():
                z.writestr(arc + "/", "")
            else:
                z.write(p, arc)


def main():
    ap = argparse.ArgumentParser()
    for k in ("app-id", "repo", "version", "channel", "branch", "commit", "setup-name", "app-rel", "requirements"):
        ap.add_argument(f"--{k}", required=True)
    ap.add_argument("--build", type=int, required=True)
    ap.add_argument("--include", nargs="+", required=True, help="files/folders that make up the setup")
    ap.add_argument("--out", default="dist")
    a = ap.parse_args()

    out = Path(a.out)
    shutil.rmtree(out, ignore_errors=True)
    kit = out / a.setup_name
    kit.mkdir(parents=True)
    for item in a.include:
        copy_item(Path(item), kit / item)
    libs = libs_fingerprint(Path(a.requirements))
    info = {"app": a.app_id, "version": a.version, "build": a.build, "channel": a.channel,
            "branch": a.branch, "commit": a.commit[:12], "libs": libs}
    app_dir = kit / a.app_rel
    if not app_dir.is_dir():
        raise SystemExit(f"App folder {a.app_rel} isn't in the setup")
    (app_dir / "build_info.json").write_text(json.dumps(info, indent=1), encoding="utf-8")

    setup_zip = out / f"{a.setup_name}.zip"
    zip_dir(kit, setup_zip, a.setup_name)
    pkg = out / "app-update.zip"
    zip_dir(app_dir, pkg, "app")
    data = pkg.read_bytes()

    try:
        notes = subprocess.run(["git", "log", "-1", "--pretty=%B"], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", check=True).stdout   # Windows defaults to cp1252
        notes = clean_notes(notes)
    except (OSError, subprocess.CalledProcessError):
        notes = ""
    manifest = {**info, "repo": a.repo, "commit": a.commit, "sha256": hashlib.sha256(data).hexdigest(),
                "size": len(data), "notes": notes[:20000]}
    (out / "update.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    kind = "Test build" if a.channel == "test" else "Release"
    head = (f"{kind} {a.version}, build {a.build}" + (f", branch `{a.branch}`" if a.channel == "test" else "")
            + f".\n\n**To install:** download **{setup_zip.name}** below, unzip it and run the setup.\n"
            "(Not \"Source code\": GitHub adds those links to every release; they're the raw project files.)\n"
            "**Already installed?** Use the app's update button instead.\n\n---\n\n")
    (out / "notes.txt").write_text(head + markdown_safe(notes), encoding="utf-8")
    shutil.rmtree(kit)
    for p in sorted(out.iterdir()):
        print(f"{p.name}  {p.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
