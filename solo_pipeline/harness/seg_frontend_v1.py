"""seg5_v1: fixed colour-class front end for the own RGB frame (no learning, no teacher input).

Input : one own frame as uint8 RGB (3, 240, 320), exactly the array harness.grasp_act_data.image_array
        returns for a 640x480 student JPEG (the dataset stores the same array in images.npy), and the
        observation's object_kind, which must be 'red' or 'cyan' (the target kind of the episode).
Output: uint8 RGB (3, 240, 320) painted with flat classes:
          floor  (128,128,128)  default for everything not listed below
          wall   (  0,140,  0)  dark green wall paint, HSV hue 55..85
          target (255,  0,  0)  the box whose paint matches object_kind (red paint for red, blue for cyan)
          other  (  0,  0,255)  the other box paint (blue for red targets, red for cyan targets)
          body   (255,255,255)  own robot body, orange paint, hue 9..24
          dark   (  0,  0,  0)  pixels with V < 45 (outlines and dark parts), applied last
Only numpy is needed here; OpenCV is imported lazily inside segment(), so the option-off path never imports it.
Thresholds are those of the 2026-11-12 draft (OpenCV 8-bit HSV: H 0..179, S 0..255, V 0..255).
"""
from __future__ import annotations

from functools import lru_cache
import os

import numpy as np

FRONTEND = 'seg5_v1'
TARGET_KINDS = ('red', 'cyan')
FLOOR = (128, 128, 128)
WALL = (0, 140, 0)
TARGET = (255, 0, 0)
OTHER = (0, 0, 255)
BODY = (255, 255, 255)
BLACK = (0, 0, 0)
RED_HUE_MAX_DEFAULT = 8
RED_HUE_MAX_ENV = 'UGRP_RED_HUE_MAX'
_RED_HUE_MAX = None
RED_SAT_MIN_DEFAULT = 150
RED_SAT_MIN_ENV = 'UGRP_RED_SAT_MIN'
_RED_SAT_MIN = None
SEG5_SIM_RIM_ENV = 'UGRP_SEG5_SIM_RIM'

# Archived simulator 640x480 fisheye intrinsics (sim/masterpi_camera_profile.py) used only
# when opt-in UGRP_SEG5_SIM_RIM=1 restores the simulator's circular black lens rim on real frames.
_SIM_RIM_W = 640
_SIM_RIM_H = 480
_SIM_RIM_K = (
    (619.5194540517232, 0.0, 287.68910608896766),
    (0.0, 622.1654884818748, 218.69686648455726),
    (0.0, 0.0, 1.0),
)
_SIM_RIM_D = (-0.0199819517209417, -0.1707593617153504, -0.2568318201202376, 0.9650933421665181)


@lru_cache(maxsize=1)
def sim_rim_mask() -> np.ndarray:
    """Return the (240, 320) bool mask of the simulator's fisheye circular black lens border.

    Matches `sim.masterpi_camera_profile.raw_fisheye_remap(640, 480)` with borderValue=(0,0,0),
    downsampled via INTER_AREA to (320, 240) and thresholded at V < 45 (13,391 corner pixels;
    IoU 0.992 against rendered sim frames, 0 false positives in the active FOV).
    """
    import cv2

    k = np.asarray(_SIM_RIM_K, dtype=np.float64)
    d = np.asarray(_SIM_RIM_D, dtype=np.float64).reshape(4, 1)
    ys, xs = np.indices((_SIM_RIM_H, _SIM_RIM_W), dtype=np.float64)
    raw_pixels = np.stack((xs, ys), axis=-1).reshape(-1, 1, 2)
    ideal = cv2.fisheye.undistortPoints(
        raw_pixels, k, d, R=np.eye(3, dtype=np.float64), P=k
    ).reshape(_SIM_RIM_H, _SIM_RIM_W, 2)
    white = np.full((_SIM_RIM_H, _SIM_RIM_W), 255, dtype=np.uint8)
    warped = cv2.remap(
        white,
        ideal[..., 0].astype(np.float32),
        ideal[..., 1].astype(np.float32),
        cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0,
    )
    down = cv2.resize(warped, (320, 240), interpolation=cv2.INTER_AREA)
    mask = down < 45
    mask.setflags(write=False)
    return mask


def red_hue_max() -> int:
    """Opt-in upper bound on OpenCV low-red hue [0..8] (default 8; set 0 on real MasterPi so orange wheels map to BODY)."""
    if _RED_HUE_MAX is not None:
        return _RED_HUE_MAX
    raw = os.environ.get(RED_HUE_MAX_ENV)
    if not raw:
        return RED_HUE_MAX_DEFAULT
    val = int(raw)
    if str(val) != raw.strip() or not 0 <= val <= RED_HUE_MAX_DEFAULT:
        raise ValueError(f'{RED_HUE_MAX_ENV} must be an integer in 0..{RED_HUE_MAX_DEFAULT}, got {raw!r}')
    return val


def set_red_hue_max(hue_max: int | None) -> int:
    """Explicitly set (or clear with None) the module-level red hue upper bound (0..8)."""
    global _RED_HUE_MAX
    if hue_max is None:
        _RED_HUE_MAX = None
        return red_hue_max()
    if type(hue_max) is not int or not 0 <= hue_max <= RED_HUE_MAX_DEFAULT:
        raise ValueError(f'red hue max must be an integer in 0..{RED_HUE_MAX_DEFAULT}, got {hue_max!r}')
    _RED_HUE_MAX = hue_max
    return _RED_HUE_MAX


def red_sat_min() -> int:
    """Opt-in lower bound on OpenCV red HSV saturation [0..255] (default 150)."""
    if _RED_SAT_MIN is not None:
        return _RED_SAT_MIN
    raw = os.environ.get(RED_SAT_MIN_ENV)
    if not raw:
        return RED_SAT_MIN_DEFAULT
    val = int(raw)
    if str(val) != raw.strip() or not 0 <= val <= 255:
        raise ValueError(f'{RED_SAT_MIN_ENV} must be an integer in 0..255, got {raw!r}')
    return val


def set_red_sat_min(sat_min: int | None) -> int:
    """Explicitly set (or clear with None) the module-level red saturation lower bound (0..255)."""
    global _RED_SAT_MIN
    if sat_min is None:
        _RED_SAT_MIN = None
        return red_sat_min()
    if type(sat_min) is not int or not 0 <= sat_min <= 255:
        raise ValueError(f'red sat min must be an integer in 0..255, got {sat_min!r}')
    _RED_SAT_MIN = sat_min
    return _RED_SAT_MIN


def masks(hsv):
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    rm = red_hue_max()
    raw_rmh = os.environ.get('UGRP_RED_HUE_MIN_HIGH')
    rmh = int(raw_rmh) if raw_rmh else 172
    rs = red_sat_min()
    raw_rv = os.environ.get('UGRP_RED_V_MIN')
    rv = int(raw_rv) if raw_rv else 90
    raw_gv = os.environ.get('UGRP_RED_GLARE_V_MIN')
    gv = int(raw_gv) if raw_gv else 256
    raw_gs = os.environ.get('UGRP_RED_GLARE_SAT_MIN')
    gs = int(raw_gs) if raw_gs else 60
    red = ((h <= rm) | (h >= rmh)) & (s > rs) & (v > rv)
    if gv <= 255:
        red = red | ((h >= rmh) & (s > gs) & (v >= gv))
    raw_bv = os.environ.get('UGRP_BLUE_V_MIN')
    bv = int(raw_bv) if raw_bv not in (None, '') else 70
    blue = (h >= 110) & (h <= 124) & (s > 170) & (v > bv)
    wall = (h >= 55) & (h <= 85) & (s > 110) & (v < 140)
    raw_bs = os.environ.get('UGRP_BODY_SAT_MIN')
    bs = int(raw_bs) if raw_bs not in (None, '') else 140
    body = (h > rm) & (h <= 24) & (s > bs) & (v > 120)
    raw_dv = os.environ.get('UGRP_DARK_V_MAX')
    dv = int(raw_dv) if raw_dv not in (None, '') else 45
    dark = v < dv
    return red, blue, wall, body, dark


def segment(frame_chw, object_kind):
    """Return the colour-class image (3, 240, 320) uint8 RGB for one frame."""
    if object_kind not in TARGET_KINDS:
        raise ValueError('seg5_v1 needs object_kind red or cyan, got %r' % (object_kind,))
    frame = np.asarray(frame_chw)
    if frame.shape != (3, 240, 320) or frame.dtype != np.uint8:
        raise ValueError('seg5_v1 expects uint8 (3, 240, 320) RGB')
    import cv2  # lazy: only the seg option needs OpenCV
    hwc = np.ascontiguousarray(frame.transpose(1, 2, 0))
    hsv = cv2.cvtColor(hwc, cv2.COLOR_RGB2HSV)
    red, blue, wall, body, dark = masks(hsv)
    target, other = (red, blue) if object_kind == 'red' else (blue, red)
    if os.environ.get('UGRP_SEG5_CLEAN') == '1':
        # Real-robot opt-in cleanup: drop tiny floor-seam speckles (<40 px at 320x240)
        # and close/fill internal 1px glare seams inside the target cube so ACT sees a solid sim-like box.
        tm = target.astype(np.uint8) * 255
        n_cc, labels, stats, _ = cv2.connectedComponentsWithStats(tm, 8)
        cleaned = np.zeros_like(tm)
        for i in range(1, n_cc):
            if int(stats[i, cv2.CC_STAT_AREA]) >= 40:
                cleaned[labels == i] = 255
        if cleaned.any():
            closed = cv2.morphologyEx(cleaned, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
            cnts, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            filled = np.zeros_like(closed)
            cv2.drawContours(filled, cnts, -1, 255, -1)
            target = filled > 127
        else:
            target = np.zeros_like(target, dtype=bool)
    out = np.empty_like(hwc)
    out[:] = FLOOR
    out[wall] = WALL
    out[other] = OTHER
    out[target] = TARGET
    out[body] = BODY
    out[dark] = BLACK
    if os.environ.get(SEG5_SIM_RIM_ENV) == '1':
        out[sim_rim_mask()] = BLACK
    return np.ascontiguousarray(out.transpose(2, 0, 1))


def apply_frontend(frame_chw, object_kind, frontend):
    """The single entry point used by both GraspActor.predict and GraspDataset.__getitem__."""
    if frontend is None:
        return frame_chw
    if frontend != FRONTEND:
        raise ValueError('unknown image frontend %r' % (frontend,))
    return segment(frame_chw, object_kind)
