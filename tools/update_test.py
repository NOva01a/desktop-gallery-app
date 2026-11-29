"""Tests the in-app updater without touching the internet: GitHub is simulated, then a
good update, tampered downloads, hostile zip files, the folder swap and rolling back are
checked on a fake install in a temporary folder.

Run from the repository root:   python tools/update_test.py
"""
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
APP_DIR = HERE / os.environ.get("UPDATE_TEST_APP_DIR", "app")
sys.path.insert(0, str(APP_DIR))
import app_updater as U  # noqa: E402

REPO = "Example/test-app"
failures = []


def check(name, cond, info=""):
    print(("  ok    " if cond else "  FAIL  ") + name + ("" if cond else f"   [{info}]"), flush=True)
    if not cond:
        failures.append(name)


def raises(fn, text=""):
    try:
        fn()
    except U.UpdateError as e:
        return text.lower() in str(e).lower()
    return False


def make_zip(files: dict, attrs: dict | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            zi = zipfile.ZipInfo(name)
            if attrs and name in attrs:
                zi.external_attr = attrs[name]
            z.writestr(zi, data)
    return buf.getvalue()


def build_info(build, libs="L1"):
    return json.dumps({"app": "test-app", "version": f"1.{build}", "build": build, "channel": "test",
                       "branch": "main", "commit": "abc", "libs": libs})


class FakeGitHub:
    def __init__(self):
        self.files = {}

    def publish(self, build, package: bytes, libs="L1", app="test-app", repo=REPO, sha=None, size=None):
        base = f"https://github.com/{REPO}/releases/download/test-main/"
        manifest = {"app": app, "repo": repo, "channel": "test", "version": f"1.{build}", "build": build,
                    "branch": "main", "commit": "abc", "libs": libs, "notes": "Fixes",
                    "sha256": sha or hashlib.sha256(package).hexdigest(), "size": size or len(package)}
        self.files = {
            f"{U.API}/repos/{REPO}/releases/tags/test-main": json.dumps({
                "tag_name": "test-main", "html_url": "https://github.com/x", "assets": [
                    {"name": "update.json", "browser_download_url": base + "update.json"},
                    {"name": "app-update.zip", "browser_download_url": base + "app-update.zip"}]}).encode(),
            base + "update.json": json.dumps(manifest).encode(),
            base + "app-update.zip": package,
        }

    def get(self, url, limit, app_name, accept="", progress=None):
        U._check_url(url)
        if url not in self.files:
            raise U.UpdateError("not-found")
        data = self.files[url]
        if len(data) > limit:
            raise U.UpdateError("larger than expected")
        if progress:
            progress(len(data), len(data))
        return data


def fake_install(tmp: Path, build=5) -> U.UpdateConfig:
    root = tmp / "Install"
    (root / "python").mkdir(parents=True)
    app = root / "app"
    app.mkdir()
    (app / "build_info.json").write_text(build_info(build))
    (app / "main.py").write_text("print('old')\n")
    (app / "update_helper.py").write_text((APP_DIR / "update_helper.py").read_text())
    return U.UpdateConfig(app_id="test-app", app_name="Test App", repo=REPO, root=root,
                          launch=["{root}/python/pythonw.exe", "{root}/app/main.py"])


def good_package(build=6, libs="L1"):
    return make_zip({"app/build_info.json": build_info(build, libs), "app/main.py": "print('new')\n",
                     "app/update_helper.py": (APP_DIR / "update_helper.py").read_text(),
                     "app/sub/data.txt": "x"})


def run_helper(cfg, mode, new=None):
    dummy = subprocess.Popen([sys.executable, "-c", "pass"])
    dummy.wait()
    shutil_helper = cfg.root / ".update" / "update_helper.py"
    shutil_helper.parent.mkdir(exist_ok=True)
    shutil_helper.write_text((cfg.app_dir / "update_helper.py").read_text())
    args = [sys.executable, "-I", str(shutil_helper), "--mode", mode, "--root", str(cfg.root),
            "--pid", str(dummy.pid), "--launch", json.dumps([sys.executable, "-c", "pass"])]
    if new:
        args += ["--new", str(new)]
    return subprocess.run(args, timeout=120).returncode


def main():
    gh = FakeGitHub()
    U._get = gh.get

    print("Addresses")
    check("https GitHub API allowed", not raises(lambda: U._check_url("https://api.github.com/x")))
    check("http refused", raises(lambda: U._check_url("http://api.github.com/x")))
    check("other host refused", raises(lambda: U._check_url("https://evil.example/x")))
    check("look-alike host refused", raises(lambda: U._check_url("https://github.com.evil.example/x")))
    check("odd port refused", raises(lambda: U._check_url("https://github.com:8443/x")))
    check("user:pass in address refused", raises(lambda: U._check_url("https://a:b@github.com/x")))
    h = U._CheckedRedirects()
    check("redirect to another site refused",
          raises(lambda: h.redirect_request(None, None, 302, "", {}, "https://evil.example/a.zip")))

    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        cfg = fake_install(tmp)
        info = U.read_build_info(cfg.app_dir)

        print("Finding the release")
        gh.publish(6, good_package())
        rel = U.fetch_release(cfg, "test", "main")
        check("release found", rel.build == 6 and rel.version == "1.6")
        check("newer than installed", U.compare(info, rel) == "newer")
        check("same libraries", not U.needs_setup(info, rel))
        check("missing stable release explained", raises(lambda: U.fetch_release(cfg, "stable"), "no stable"))
        gh.publish(6, good_package(), app="other-app")
        check("release for another app refused", raises(lambda: U.fetch_release(cfg, "test", "main"),
                                                         "different app"))
        gh.publish(6, good_package(), repo="Evil/fork")
        check("release from another repo refused", raises(lambda: U.fetch_release(cfg, "test", "main"),
                                                          "different repository"))
        gh.publish(6, good_package())
        gh.files[next(k for k in gh.files if k.endswith("tags/test-main"))] = json.dumps({"assets": [
            {"name": "update.json", "browser_download_url": "https://github.com/Evil/fork/releases/download/x/u"},
            {"name": "app-update.zip", "browser_download_url": "https://github.com/Evil/fork/releases/download/x/a"}
        ]}).encode()
        check("assets outside the repo refused", raises(lambda: U.fetch_release(cfg, "test", "main"),
                                                        "outside this app"))

        print("Checks before installing")
        pkg = good_package()
        gh.publish(6, pkg, sha="0" * 64)
        rel = U.fetch_release(cfg, "test", "main")
        check("checksum mismatch refused", raises(lambda: U.download_and_stage(cfg, rel), "checksum"))
        check("nothing changed after refusal", (cfg.app_dir / "main.py").read_text() == "print('old')\n")
        gh.publish(6, pkg, libs="L2")
        rel = U.fetch_release(cfg, "test", "main")
        check("new libraries -> asks for full setup", U.needs_setup(info, rel) and
              raises(lambda: U.download_and_stage(cfg, rel), "libraries"))
        gh.publish(4, good_package(4))
        rel = U.fetch_release(cfg, "test", "main")
        check("older build not installed", U.compare(info, rel) == "older" and
              raises(lambda: U.download_and_stage(cfg, rel), "isn't newer"))

        for name, files, attrs, why in [
            ("'..' path", {"app/../../evil.txt": "x"}, None, "outside"),
            ("absolute path", {"/etc/evil": "x"}, None, "outside"),
            ("drive letter", {"C:/evil.txt": "x"}, None, "outside"),
            ("file outside app/", {"python/python.exe": "x"}, None, "outside"),
            ("link", {"app/link": "/etc/passwd"}, {"app/link": 0o120777 << 16}, "link"),
        ]:
            bad = make_zip({"app/build_info.json": build_info(6), **files}, attrs)
            gh.publish(6, bad)
            rel = U.fetch_release(cfg, "test", "main")
            check(f"hostile zip refused: {name}", raises(lambda: U.download_and_stage(cfg, rel), why))
        check("nothing escaped the staging folder", not (tmp / "evil.txt").exists())
        gh.publish(6, make_zip({"app/build_info.json": build_info(6), "app/main.py": "def (:\n"}))
        rel = U.fetch_release(cfg, "test", "main")
        check("broken Python file refused", raises(lambda: U.download_and_stage(cfg, rel), "broken file"))
        gh.publish(6, make_zip({"app/build_info.json": build_info(7), "app/main.py": "x=1\n"}))
        rel = U.fetch_release(cfg, "test", "main")
        check("package that doesn't match its release refused",
              raises(lambda: U.download_and_stage(cfg, rel), "don't match"))

        print("Updating")
        gh.publish(6, good_package())
        rel = U.fetch_release(cfg, "test", "main")
        new = U.download_and_stage(cfg, rel)
        check("staged next to the app", new.resolve() == (cfg.staging / "new" / "app").resolve()
              and (new / "sub" / "data.txt").exists(), new)
        check("running app untouched while staged", (cfg.app_dir / "main.py").read_text() == "print('old')\n")
        rc = run_helper(cfg, "update", new)
        res = U.take_result(cfg)
        check("helper swapped in the update", rc == 0 and res and res["ok"] and
              (cfg.app_dir / "main.py").read_text() == "print('new')\n", res)
        check("old version kept for rolling back", U.previous_build(cfg).get("build") == 5)
        check("result shown only once", U.take_result(cfg) is None)

        print("Rolling back and forward")
        rc = run_helper(cfg, "rollback")
        res = U.take_result(cfg)
        check("rolled back", rc == 0 and res["ok"] and U.read_build_info(cfg.app_dir)["build"] == 5, res)
        check("newer version kept to go forward", U.previous_build(cfg)["build"] == 6)
        run_helper(cfg, "rollback")
        check("forward again", U.read_build_info(cfg.app_dir)["build"] == 6)

        print("Helper refuses odd requests")
        outside = tmp / "elsewhere"
        outside.mkdir()
        (outside / "build_info.json").write_text(build_info(9))
        run_helper(cfg, "update", outside)
        res = U.take_result(cfg)
        check("update folder outside .update refused", res and not res["ok"] and
              U.read_build_info(cfg.app_dir)["build"] == 6, res)

        print("Clean-up")
        os.utime(cfg.staging, (time.time() - 120, time.time() - 120))
        U.cleanup(cfg)
        check("leftovers removed", not cfg.staging.exists())

    print()
    if failures:
        print(f"{len(failures)} check(s) failed")
        sys.exit(1)
    print("All update checks passed")


if __name__ == "__main__":
    main()
