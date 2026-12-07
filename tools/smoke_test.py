"""Quick automated check that the app still loads and its core editing model works.

Run from the repository root:
    python tools/smoke_test.py

It imports every module in files/app/dgallery, builds a small video project in memory,
runs the main editing operations, and checks a save -> load round trip. It doesn't open
any windows (Qt runs offscreen) and needs no media files.
"""
import importlib
import os
import pkgutil
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "files", "app")
sys.path.insert(0, APP)

failures = []


def check(name, cond):
    print(("  ok    " if cond else "  FAIL  ") + name)
    if not cond:
        failures.append(name)


print("Importing modules")
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([])
import dgallery  # noqa: E402

for mod in sorted(m.name for m in pkgutil.iter_modules(dgallery.__path__)):
    try:
        importlib.import_module(f"dgallery.{mod}")
        check(f"import dgallery.{mod}", True)
    except Exception as e:  # report every broken module, not just the first
        print(f"        {type(e).__name__}: {e}")
        check(f"import dgallery.{mod}", False)

print("Project model")
from dgallery import project as P  # noqa: E402

pr = P.Project.new("Smoke test", 1920, 1080, 30.0)
v1 = pr.main_track()
fields = P.Clip.__dataclass_fields__
kw = dict(kind="video", path=os.path.join(ROOT, "missing.mp4"), src_in=0.0, src_out=10.0)
if "src_dur" in fields:
    kw["src_dur"] = 10.0
clip = P.Clip(**{k: v for k, v in kw.items() if k in fields})
P.place(pr, v1, clip, 0.0)
check("place a clip", abs(pr.duration() - 10.0) < 1e-6)

right = P.split(pr, clip, 4.0)
check("split at 4 s", right is not None and len(v1.clips) == 2)

P.set_speed(pr, right, 2.0)
check("speed 2x halves the right part", abs(right.length - 3.0) < 1e-6)

P.delete(pr, clip, ripple=True)
check("delete with ripple closes the gap", len(v1.clips) == 1 and abs(v1.clips[0].start) < 1e-6)

with tempfile.TemporaryDirectory() as tmp:
    path = os.path.join(tmp, "smoke.dgproj")
    pr.save(path)
    back = P.Project.load(path)
    check("save -> load keeps the clips", len(list(back.all_clips())) == 1)
    check("save -> load keeps the canvas", (back.width, back.height) == (1920, 1080))
    pr.output_scale = 200
    pr.save(path)
    back = P.Project.load(path)
    check("save -> load keeps the output size", back.output_scale == 200 and back.output_size() == (3840, 2160))

sq = P.Project.new(w=1920, h=1080)
wide = P.Clip(kind="image", path="x.png", src_w=1920, src_h=1080, start=0.0)
sq.main_track().clips.append(wide)
P.rescale_to_canvas(sq, 1920, 1080, 1080, 1920)
fh = P.clip_layout(wide, 1080, 1920)[1]
check("switching to portrait keeps the clip filling the height", abs(fh - 1920) < 0.5)

from dgallery.library import folder_labels, root_of
labs = folder_labels([os.path.join("D:", "Videos"), os.path.join("E:", "x", "Videos"), os.path.join("E:", "Photos")])
check("same-named gallery folders get unique labels", sorted(labs.values()) == ["Photos", "Videos", "Videos (2)"])
check("root_of picks the folder that holds a file",
      root_of(os.path.join("E:", "Photos", "a", "b.jpg"), list(labs)) == os.path.join("E:", "Photos")
      and root_of(os.path.join("F:", "c.jpg"), list(labs)) is None)

odd = P.Project.new(w=1920, h=976)
odd.output_scale = 50
check("output size is rounded to even numbers", odd.output_size() == (960, 488))

print()
if failures:
    print(f"{len(failures)} check(s) failed")
    sys.exit(1)
print("All checks passed")
