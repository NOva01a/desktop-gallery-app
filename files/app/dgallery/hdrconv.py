"""Turn video frames into pictures, including HDR frames Qt can't convert by itself.

Qt converts frames with the GPU when it can. Without a usable GPU path it has no CPU
conversion for 10-bit HDR frames (HDR10/HDR10+/HLG from phones), so those would show black.
Here we convert them ourselves: YUV -> RGB (BT.2020) -> linear light -> BT.709 colours ->
tone-mapped to normal range -> gamma. The heavy per-channel curves are lookup tables.
"""
from __future__ import annotations

import math

import numpy as np
from PySide6.QtGui import QImage, QTransform
from PySide6.QtMultimedia import QVideoFrame, QVideoFrameFormat

REF_WHITE = 203.0          # nits that map to "paper white" in SDR (ITU-R BT.2408)
PEAK = 1000.0              # typical mastering peak for phone HDR

_BT2020_TO_709 = np.array([[1.6605, -0.5876, -0.0728],
                           [-0.1246, 1.1329, -0.0083],
                           [-0.0182, -0.1006, 1.1187]], dtype=np.float32)


def _pq_to_nits(e):
    m1, m2, c1, c2, c3 = 0.1593017578125, 78.84375, 0.8359375, 18.8515625, 18.6875
    p = np.power(np.clip(e, 0, 1), 1 / m2)
    return 10000.0 * np.power(np.maximum(p - c1, 0) / (c2 - c3 * p), 1 / m1)


def _hlg_to_nits(e):
    a, b, c = 0.17883277, 0.28466892, 0.55991073
    e = np.clip(e, 0, 1)
    lin = np.where(e <= 0.5, e * e / 3.0, (np.exp((e - c) / a) + b) / 12.0)
    return PEAK * np.power(lin, 1.2)            # simplified HLG system gamma for a 1000-nit display


_luts: dict = {}


def _decode_lut(transfer: str) -> np.ndarray:
    """10-bit code (0..1023, full range after expansion) -> linear light relative to SDR white."""
    key = ("dec", transfer)
    if key not in _luts:
        e = np.linspace(0, 1, 1024, dtype=np.float64)
        nits = _hlg_to_nits(e) if transfer == "hlg" else _pq_to_nits(e)
        _luts[key] = (nits / REF_WHITE).astype(np.float32)
    return _luts[key]


def _tonemap_lut():
    """Linear (0..peak) -> display value 0..255 using the Hable curve and 2.2 gamma."""
    if "tm" not in _luts:
        top = PEAK / REF_WHITE
        x = np.linspace(0, top, 4096, dtype=np.float64)

        def hable(v):
            A, B, C, D, E, F = 0.15, 0.50, 0.10, 0.20, 0.02, 0.30
            return ((v * (A * v + C * B) + D * E) / (v * (A * v + B) + D * F)) - E / F
        y = hable(x * 2.0) / hable(top * 2.0) * 1.08
        y = np.power(np.clip(y, 0, 1), 1 / 2.2)
        _luts["tm"] = ((y * 255.0) + 0.5).astype(np.uint8)
        _luts["tm_scale"] = 4095.0 / top
    return _luts["tm"], _luts["tm_scale"]


def _planes_10bit(frame: QVideoFrame, step: int):
    """Returns Y, U, V as float32 arrays (10-bit code values) at 1/step resolution."""
    fmt = frame.pixelFormat()
    w, h = frame.width(), frame.height()
    PF = QVideoFrameFormat.PixelFormat
    if fmt == PF.Format_YUV420P10:
        y = np.frombuffer(frame.bits(0), np.uint16).reshape(h, frame.bytesPerLine(0) // 2)[:, :w]
        u = np.frombuffer(frame.bits(1), np.uint16).reshape(h // 2, frame.bytesPerLine(1) // 2)[:, : w // 2]
        v = np.frombuffer(frame.bits(2), np.uint16).reshape(h // 2, frame.bytesPerLine(2) // 2)[:, : w // 2]
    elif fmt in (PF.Format_P010, PF.Format_P016):
        y = np.frombuffer(frame.bits(0), np.uint16).reshape(h, frame.bytesPerLine(0) // 2)[:, :w] >> 6
        uv = np.frombuffer(frame.bits(1), np.uint16).reshape(h // 2, frame.bytesPerLine(1) // 2)[:, : (w // 2) * 2] >> 6
        u, v = uv[:, 0::2], uv[:, 1::2]
    else:
        return None
    if step >= 2:
        cs = step // 2
        y = y[::step, ::step]
        u, v = u[::cs, ::cs], v[::cs, ::cs]
    else:
        u = np.repeat(np.repeat(u, 2, 0), 2, 1)
        v = np.repeat(np.repeat(v, 2, 0), 2, 1)
    hh, ww = min(y.shape[0], u.shape[0]), min(y.shape[1], u.shape[1])
    return (np.minimum(y[:hh, :ww], 1023).astype(np.int32), np.minimum(u[:hh, :ww], 1023).astype(np.int32),
            np.minimum(v[:hh, :ww], 1023).astype(np.int32))


def _yuv_to_rgb8(Y, U, V, transfer: str, full: bool):
    """Exact (slow) conversion used to build the lookup table below."""
    if full:
        yn, cb, cr = Y / 1023.0, (U - 512) / 1023.0, (V - 512) / 1023.0
    else:
        yn, cb, cr = (Y - 64) / 876.0, (U - 512) / 896.0, (V - 512) / 896.0
    # BT.2020 non-constant luminance YCbCr -> R'G'B'
    rgb = np.stack([yn + 1.4746 * cr, yn - 0.16455 * cb - 0.57135 * cr, yn + 1.8814 * cb], axis=-1)
    codes = np.clip(rgb * 1023.0 + 0.5, 0, 1023).astype(np.int32)
    lin = _decode_lut(transfer)[codes]                    # linear light, 1.0 = SDR white
    lin = lin @ _BT2020_TO_709.T                          # wide gamut -> normal colours
    tm, scale = _tonemap_lut()
    return tm[np.clip(lin * scale, 0, 4095).astype(np.int32)]


def is_hdr_frame(frame: QVideoFrame) -> bool:
    CT = QVideoFrameFormat.ColorTransfer
    return frame.surfaceFormat().colorTransfer() in (CT.ColorTransfer_ST2084, CT.ColorTransfer_STD_B67)


def hdr_frame_to_qimage(frame: QVideoFrame, max_side: int = 1920) -> QImage:
    f = QVideoFrame(frame)
    if not f.map(QVideoFrame.ReadOnly):
        return QImage()
    try:
        w, h = f.width(), f.height()
        step = 1
        while max_side and max(w, h) / step > max_side * 1.4 and step < 8:
            step *= 2
        planes = _planes_10bit(f, step)
    finally:
        f.unmap()
    if planes is None:
        return QImage()
    Y, U, V = planes
    sf = frame.surfaceFormat()
    CT = QVideoFrameFormat.ColorTransfer
    transfer = "hlg" if sf.colorTransfer() == CT.ColorTransfer_STD_B67 else "pq"
    full = sf.colorRange() == QVideoFrameFormat.ColorRange.ColorRange_Full
    out = np.ascontiguousarray(_yuv_to_rgb8(Y.astype(np.float32), U.astype(np.float32),
                                            V.astype(np.float32), transfer, full))
    img = QImage(out.data, out.shape[1], out.shape[0], out.shape[1] * 3, QImage.Format_RGB888).copy()
    # apply the stream's rotation / mirroring, like QVideoFrame.toImage() does
    rot = {"Rotation.Clockwise90": 90, "Rotation.Clockwise180": 180, "Rotation.Clockwise270": 270}.get(
        str(frame.rotation()), 0)
    if frame.mirrored():
        img = img.mirrored(True, False)
    if rot:
        img = img.transformed(QTransform().rotate(rot))
    return img


def frame_to_image(frame: QVideoFrame, max_side: int = 0) -> QImage:
    """max_side limits the size of converted HDR frames (0 = full size)."""
    """QVideoFrame.toImage(), with our own conversion for HDR frames Qt can't convert."""
    if is_hdr_frame(frame):
        # Qt's own conversion shows HDR washed out (or black without a GPU): tone-map it ourselves
        try:
            img = hdr_frame_to_qimage(frame, max_side)
            if not img.isNull():
                return img
        except Exception:
            pass
    return frame.toImage()
