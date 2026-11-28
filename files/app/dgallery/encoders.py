"""Video encoder selection (GPU with CPU fallback) and HDR detection for exports."""
from __future__ import annotations

import re
import subprocess

from .settings import settings
from .utils import ffmpeg_exe, run_hidden

GPU_ENCODERS = {
    # key: (label, h264 encoder, hevc encoder)
    "nvenc": ("NVIDIA (NVENC)", "h264_nvenc", "hevc_nvenc"),
    "qsv": ("Intel Quick Sync", "h264_qsv", "hevc_qsv"),
    "amf": ("AMD (AMF)", "h264_amf", "hevc_amf"),
}


def _try_encoder(exe: str, codec: str, ten_bit=False) -> bool:
    pix = "p010le" if ten_bit else "nv12"
    args = [exe, "-hide_banner", "-nostdin", "-loglevel", "error", "-f", "lavfi",
            "-i", "color=black:s=256x256:r=30:d=0.2", "-vf", f"format={pix}", "-c:v", codec,
            "-frames:v", "5", "-f", "null", "-"]
    try:
        r = run_hidden(args, capture_output=True, timeout=20)
        return r.returncode == 0
    except Exception:
        return False


def detect(force: bool = False) -> list[str]:
    """Which GPU encoders actually work on this PC (tests a tiny encode with each)."""
    try:
        exe = ffmpeg_exe()
    except Exception:
        return []
    cached = settings().get("export/detected")
    if not force and cached and cached.split("|")[0] == exe:
        part = cached.split("|", 1)[1]
        return [k for k in part.split(",") if k]
    found = [k for k, (_l, h264, _h) in GPU_ENCODERS.items() if _try_encoder(exe, h264)]
    settings().set("export/detected", f"{exe}|{','.join(found)}")
    return found


def choose(hevc: bool = False) -> tuple[str, str]:
    """Returns (key, codec) for the encoder to use, per the user's setting."""
    pref = settings().get("export/encoder")
    if pref == "cpu":
        return "cpu", "libx265" if hevc else "libx264"
    avail = detect()
    order = [pref] if pref in GPU_ENCODERS else ["nvenc", "qsv", "amf"]
    for k in order:
        if k in avail:
            return k, GPU_ENCODERS[k][2 if hevc else 1]
    return "cpu", "libx265" if hevc else "libx264"


def video_codec_args(key: str, codec: str, crf: int, ten_bit: bool) -> list[str]:
    """Quality-based (constant quality) settings that look alike across encoders."""
    if key == "cpu":
        if codec == "libx265":
            return ["-c:v", "libx265", "-preset", "medium", "-crf", str(crf + 4), "-tag:v", "hvc1"]
        return ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf)]
    q = crf + 2
    if key == "nvenc":
        a = ["-c:v", codec, "-preset", "p5", "-tune", "hq", "-rc", "vbr", "-cq", str(q), "-b:v", "0"]
    elif key == "qsv":
        a = ["-c:v", codec, "-preset", "medium", "-global_quality", str(q)]
    else:  # amf
        a = ["-c:v", codec, "-quality", "balanced", "-rc", "cqp", "-qp_i", str(q), "-qp_p", str(q + 2)]
        if "hevc" not in codec:
            a += ["-qp_b", str(q + 4)]
    if ten_bit and "hevc" in codec:
        a += ["-profile:v", "main10"]
    if "hevc" in codec:
        a += ["-tag:v", "hvc1"]
    return a


# ------------------------------------------------------------------ HDR detection
_STREAM_RE = re.compile(r"Stream #\d+:\d+.*?: Video: (.*)")


def probe_color(path: str) -> dict:
    """Read the video's colour description with ffmpeg. hdr = 'pq' (HDR10/HDR10+), 'hlg' or ''."""
    info = {"hdr": "", "transfer": "", "primaries": "", "matrix": "", "ten_bit": False, "codec": ""}
    try:
        r = run_hidden([ffmpeg_exe(), "-hide_banner", "-nostdin", "-i", path], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=20)
    except Exception:
        return info
    m = _STREAM_RE.search(r.stderr or "")
    if not m:
        return info
    line = m.group(1)
    info["codec"] = line.split()[0].strip(",")
    info["ten_bit"] = bool(re.search(r"p10|p12|10le|12le", line))
    cm = re.search(r"\(([^()]*?)/([^()]*?)/([^()]*?)\)", line)       # (matrix/primaries/transfer)
    if cm:
        info["matrix"], info["primaries"], info["transfer"] = (x.strip() for x in cm.groups())
    t = line.lower()
    if "smpte2084" in t:
        info["hdr"] = "pq"
    elif "arib-std-b67" in t:
        info["hdr"] = "hlg"
    return info


# zimg-based HDR -> SDR conversion (Hable curve keeps highlights soft instead of clipping)
TONEMAP_TO_SDR = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
                  "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p")


def hdr_keep_args(info: dict) -> list[str]:
    trc = "arib-std-b67" if info.get("hdr") == "hlg" else "smpte2084"
    return ["-color_primaries", "bt2020", "-color_trc", trc, "-colorspace", "bt2020nc"]
