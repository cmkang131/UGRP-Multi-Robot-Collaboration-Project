#!/usr/bin/env python3
"""3-Color Color-Agnostic ACT Policy Executor across ALL 3 MasterPi rigs (ras1 / ras2 / ugrp1).

Runs the trained ACT Transformer policy (`solo-act-model-wide1-histmask-seg-step8000/actor`) with
ZERO retraining across red, blue, green, and yellow cubes on ras1, ras2, and ugrp1:
  1. Color-agnostic `seg5_v1` injection: replaces the seg5 target channel with green_room_skill's
     empirically verified 0-FP `_color_mask_bgr(im, color)` (with seeded white-glare fill &
     dark-green-wall rejection) painted as canonical TARGET (255, 0, 0), plus per-rig optical
     canonicalization (cx shift + ugrp1 f=420 scale match) and `sim_rim_mask()`.
  2. Bidirectional per-rig canonical servo calibration:
     - Canonical ACT space = ras1 logical (touch s3=1235, s4=2030 [raw 1930], s5=2500).
     - ras1  : ds3=0,    ds4=0,    ds5=0   (server offset_pwm=-100 -> raw s4 <= 2400)
     - ras2  : ds3=-80,  ds4=-100, ds5=-90 (touch -> raw 1155/1930/2410, hard raw s4 <= 2400)
     - ugrp1 : ds3=-235, ds4=-100, ds5=-90 (touch -> raw 1000/1930/2410, hard raw s4 <= 2400)
     Applies +delta on servo commands sent to the robot and -delta on proprioception fed back
     into ACT's OwnHistory so ACT stays 100% in-distribution closed-loop.
  3. Wall-safe FAR -> NEAR + diamond orbit approach -> HANDOVER_FAR (10 ticks) -> real ACT
     closed-loop grasp -> RAW pan-hold check -> optional carpet doorway / AprilTag sign place
     (ZERO init_servos while carrying, s1 <= 1700 locked, Auto WB=1 restored in finally).

Run with:
  python act_3color_pick.py ...
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np

KIT = Path(__file__).resolve().parent
if str(KIT) not in sys.path:
    sys.path.insert(0, str(KIT))

import green_room_skill as grs  # noqa: E402

REPO_ROOT_DEFAULT = grs.REPO_ROOT_DEFAULT
MODEL_DEFAULT = os.environ.get('UGRP_ACT_MODEL', str(Path.home() / 'models/solo-act-model-wide1-histmask-seg-step8000/actor'))
ACT_PYTHON_DEFAULT = os.environ.get('UGRP_ACTOR_PYTHON', sys.executable)
MODES = ('pick', 'pick-and-door-place', 'pick-and-sign-place')
COLORS = ('red', 'blue', 'green', 'yellow')

# Canonical ACT handover postures (ras1 logical space; server s4 offset=-100 -> raw 2400 / 2220).
NEAR_CANON_PWM: dict[str, int] = {'1': 2000, '3': 500, '4': 2500, '5': 1320, '6': 1500}
FAR_CANON_PWM: dict[str, int] = {'1': 2000, '3': 740, '4': 2320, '5': 1320, '6': 1500}
HANDOVER_NEAR_TICKS = 6
HANDOVER_FAR_TICKS = 10
ACT_TICK_S = 0.10
ACT_EFFECTIVE_WHEEL_THRESHOLD = 0.32
DEFAULT_MAX_ACT_TICKS = 120
DEFAULT_MAX_ACT_DRIVE_TICKS = 12
DEFAULT_MAX_ACT_LATERAL_RUN = 3
MAX_ACT_SLEW_PWM = 120
CANONICAL_ACT_CX = 305.0
CANONICAL_ACT_CY = 380.0

# Bidirectional canonical (ras1 logical) <-> rig logical servo calibration from live carpet Z-probes:
# - ras1  : piecewise-linear s3/s4/s5 touch calibration so FAR (740/2320/1320) & NEAR (500/2500/1320) stay
#           exact while ACT's deepest canonical output (1307/2098/2456) maps dead-on to ras1's proven
#           1.58 px carpet touch (1235/2030 [raw 1930]/2500; server offset_pwm=-100 -> raw s4 <= 2400).
# - ras2  : live-verified ACT winning flat delta (-80, -100, -90; Dec 31 shift_px=1.58 px, max_raw_s4=2236!).
# - ugrp1 : piecewise-linear s3/s5 (keeps FAR s3=740/s5=1320 intact instead of collapsing to NEAR 505,
#           ramping linearly to calibrated carpet touch 1000/1930/2410 at canonical 1235/2030/2500) + flat s4=-100
CANON_S3_FAR = 740
CANON_S3_TOUCH = 1235
CANON_S4_FAR = 2320
CANON_S5_FAR = 1320
CANON_S5_TOUCH = 2500
PIECEWISE_S3_S5_RIGS = {'ras1', 'ugrp1'}

# Anchor points for piecewise-linear touch calibration: (canon_touch, rig_touch)
RAS1_ACT_ANCHOR = {
    '3': (1307, 1235),
    '4': (2098, 2030),
    '5': (2456, 2500),
}

RIG_SERVO_DELTAS: dict[str, dict[str, int]] = {
    'ras1': {'1': 0, '3': 0, '4': 0, '5': 0, '6': 0},
    'ras2': {'1': 0, '3': -80, '4': -100, '5': -90, '6': 0},
    'ugrp1': {'1': 0, '3': -235, '4': -100, '5': -90, '6': 0},
}

RIG_SERVO_SCALES: dict[str, dict[str, float]] = {
    'ras1': {
        'k3': (RAS1_ACT_ANCHOR['3'][1] - CANON_S3_FAR) / float(RAS1_ACT_ANCHOR['3'][0] - CANON_S3_FAR),
        'k4': (CANON_S4_FAR - RAS1_ACT_ANCHOR['4'][1]) / float(CANON_S4_FAR - RAS1_ACT_ANCHOR['4'][0]),
        'k5': (RAS1_ACT_ANCHOR['5'][1] - CANON_S5_FAR) / float(RAS1_ACT_ANCHOR['5'][0] - CANON_S5_FAR),
    },
    'ras2': {'k3': 1.0, 'k4': 1.0, 'k5': 1.0},
    'ugrp1': {
        'k3': ((CANON_S3_TOUCH + RIG_SERVO_DELTAS['ugrp1']['3']) - CANON_S3_FAR) / float(CANON_S3_TOUCH - CANON_S3_FAR),
        'k4': 1.0,
        'k5': ((CANON_S5_TOUCH + RIG_SERVO_DELTAS['ugrp1']['5']) - CANON_S5_FAR) / float(CANON_S5_TOUCH - CANON_S5_FAR),
    },
}

# Per-rig ACT NEAR_ALIGN handover targets (cx, cy) and 2D seg5 canonicalization to match ACT (cx~305, f_sim=620).
# - ras1: (312, 394) proven live cy=393.6 blue_v2 winner (shift=1.41px) + jan1 red lift (fixes cy=384 jaws-behind-cube miss).
# - ras2: (270, 386) proven first-try 1.58 px ACT winner (#363).
# - ugrp1: (328, 365) + scale=0.78 proven 0.00 px ACT winner (#373).
RIG_ACT_TARGET: dict[str, tuple[float, float]] = {
    'ras1': (312.0, 394.0),
    'ras2': (grs.RIG_PRESETS['ras2']['target_cx'], grs.RIG_PRESETS['ras2']['target_cy']),
    'ugrp1': (grs.RIG_PRESETS['ugrp1']['target_cx'], grs.RIG_PRESETS['ugrp1']['target_cy']),
}

RIG_SEG5_CANON: dict[str, dict[str, float]] = {
    'ras1': {'cx_shift_px': CANONICAL_ACT_CX - RIG_ACT_TARGET['ras1'][0], 'scale': 1.0},
    'ras2': {'cx_shift_px': CANONICAL_ACT_CX - RIG_ACT_TARGET['ras2'][0], 'scale': 1.0},
    'ugrp1': {'cx_shift_px': CANONICAL_ACT_CX - RIG_ACT_TARGET['ugrp1'][0], 'scale': 0.78},
}

# seg5_v1 RGB palette (matches harness/seg_frontend_v1.py exactly)
SEG5_FLOOR = (128, 128, 128)
SEG5_WALL = (0, 140, 0)
SEG5_TARGET = (255, 0, 0)
SEG5_BLACK = (0, 0, 0)


def _ensure_repo_on_path(repo_root: str | Path = REPO_ROOT_DEFAULT) -> Path:
    rp = Path(repo_root).resolve()
    if str(rp) not in sys.path:
        sys.path.insert(0, str(rp))
    return rp


# ---- Bidirectional Per-Rig Canonical Servo Mapping --------------------------------------------

def canonical_to_rig_pwm(rig: str, canon_pwm: dict[str, int] | dict[int, int]) -> dict[str, int]:
    """Map canonical (ras1-logical) servo PWM -> rig logical PWM with hard raw s4 <= 2400 cap.

    Preserves FAR/NEAR poses (s3<=740, s5<=1320) across all rigs while ramping s3/s5 linearly to
    each rig's calibrated carpet touch pose (ras2: 1155/1930/2410, ugrp1: 1000/1930/2410).
    """
    if rig not in RIG_SERVO_DELTAS or rig not in grs.RIG_PRESETS:
        raise ValueError(f'unsupported rig={rig!r}')
    delta = RIG_SERVO_DELTAS[rig]
    scales = RIG_SERVO_SCALES[rig]
    preset = grs.RIG_PRESETS[rig]
    s4_cap = int(preset['s4_cap'])
    s4_offset = int(preset['s4_offset_pwm'])
    out: dict[str, int] = {}
    for joint in ('1', '3', '4', '5', '6'):
        raw_val = canon_pwm.get(joint, canon_pwm.get(int(joint)))
        if raw_val is None:
            raise ValueError(f'missing servo {joint} in canon_pwm={canon_pwm}')
        fv = float(raw_val)
        if rig in PIECEWISE_S3_S5_RIGS and joint == '3':
            val = int(round(CANON_S3_FAR + (fv - CANON_S3_FAR) * scales['k3'])) if fv > CANON_S3_FAR else int(round(fv))
        elif rig == 'ras1' and joint == '4':
            val = int(round(CANON_S4_FAR - (CANON_S4_FAR - fv) * scales['k4'])) if fv < CANON_S4_FAR else int(round(fv))
        elif rig in PIECEWISE_S3_S5_RIGS and joint == '5':
            val = int(round(CANON_S5_FAR + (fv - CANON_S5_FAR) * scales['k5'])) if fv > CANON_S5_FAR else int(round(fv))
        else:
            val = int(round(fv)) + delta[joint]
        val = max(500, min(2500, val))
        if joint == '4':
            val = min(val, s4_cap, grs.RAW_S4_HARD_CAP - s4_offset)
        out[joint] = val
    raw_s4 = out['4'] + s4_offset
    if raw_s4 > grs.RAW_S4_HARD_CAP:
        raise ValueError(f'{rig} raw s4={raw_s4} exceeds hard cap {grs.RAW_S4_HARD_CAP}')
    return out


def rig_to_canonical_pwm(rig: str, rig_pwm: dict[str, int] | dict[int, int]) -> dict[str, int]:
    """Exact inverse of canonical_to_rig_pwm for ACT OwnHistory proprioception."""
    if rig not in RIG_SERVO_DELTAS:
        raise ValueError(f'unsupported rig={rig!r}')
    delta = RIG_SERVO_DELTAS[rig]
    scales = RIG_SERVO_SCALES[rig]
    out: dict[str, int] = {}
    for joint in ('1', '3', '4', '5', '6'):
        raw_val = rig_pwm.get(joint, rig_pwm.get(int(joint)))
        if raw_val is None:
            raise ValueError(f'missing servo {joint} in rig_pwm={rig_pwm}')
        fv = float(raw_val)
        if rig in PIECEWISE_S3_S5_RIGS and joint == '3':
            val = int(round(CANON_S3_FAR + (fv - CANON_S3_FAR) / scales['k3'])) if fv > CANON_S3_FAR else int(round(fv))
        elif rig == 'ras1' and joint == '4':
            val = int(round(CANON_S4_FAR - (CANON_S4_FAR - fv) / scales['k4'])) if fv < CANON_S4_FAR else int(round(fv))
        elif rig in PIECEWISE_S3_S5_RIGS and joint == '5':
            val = int(round(CANON_S5_FAR + (fv - CANON_S5_FAR) / scales['k5'])) if fv > CANON_S5_FAR else int(round(fv))
        else:
            val = int(round(fv)) - delta[joint]
        out[joint] = max(500, min(2500, val))
    return out


# ---- 3-Color Color-Agnostic seg5 Frontend -----------------------------------------------------

def build_seg5_3color(
    im_bgr: np.ndarray,
    color: str,
    *,
    rig: str = 'ras1',
    cx_shift_px: float | None = None,
    scale: float | None = None,
    sim_rim: bool = True,
    paint_walls: bool = False,
    repo_root: str | Path = REPO_ROOT_DEFAULT,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Convert a 640x480 warped BGR frame into a color-agnostic (3, 240, 320) uint8 RGB seg5 frame.

    Target cube (red/blue/green/yellow) is extracted with green_room_skill's empirically verified
    0-FP mask + wall-rejection geometry and painted as canonical TARGET (255, 0, 0) on neutral
    FLOOR (128, 128, 128) + sim_rim_mask(). Close 60 cm room walls are kept neutral FLOOR by
    default (`paint_walls=False`, proven via ras1 v3-v6 A/B + ras2 #363 so close walls do not
    cause ACT to retract s5 short above the cube; wall safety is enforced in ACT_APPROACH).
    """
    if color not in COLORS:
        raise ValueError(f'unsupported color={color!r}, expected one of {COLORS}')
    if im_bgr is None or im_bgr.ndim != 3:
        raise ValueError('expected HxWx3 BGR image')
    h_img, w_img = im_bgr.shape[:2]

    canon_cfg = RIG_SEG5_CANON.get(rig, {'cx_shift_px': 0.0, 'scale': 1.0})
    dx_shift = float(canon_cfg['cx_shift_px'] if cx_shift_px is None else cx_shift_px)
    sc = float(canon_cfg['scale'] if scale is None else scale)

    raw_mask = grs._color_mask_bgr(im_bgr, color=color)
    n_cc, labels, stats, _ = cv2.connectedComponentsWithStats(raw_mask, 8)
    clean = np.zeros((h_img, w_img), dtype=np.uint8)
    for i in range(1, n_cc):
        area = int(stats[i, cv2.CC_STAT_AREA])
        x = int(stats[i, cv2.CC_STAT_LEFT])
        y = int(stats[i, cv2.CC_STAT_TOP])
        w = int(stats[i, cv2.CC_STAT_WIDTH])
        bh = int(stats[i, cv2.CC_STAT_HEIGHT])
        at_bottom = (y + bh) >= (h_img - 3) and y >= int(0.30 * h_img)
        max_area = 150000 if at_bottom else 65000
        if area < 150 or area > max_area:
            continue
        if color == 'green':
            # Strict forest-green wall & top-border highlight rejection, while allowing
            # close-up bottom-edge green cubes (>45k px on wide-angle ugrp1 at pinch).
            if y <= 2 or w <= 0 or bh <= 0:
                continue
            if not at_bottom:
                asp = w / float(bh)
                fill = area / float(w * bh)
                if area > 45000 or not (0.35 <= asp <= 2.3) or fill < 0.42:
                    continue
        clean[labels == i] = 255

    if clean.any():
        # Close-up bottom-edge glare recovery for blue/red/green (>15k px sunlit top face at pinch/lift, #390/B7/#521).
        if color in ('blue', 'red', 'green') and np.any(clean[max(0, h_img - 25):, :] > 0):
            hsv_c = cv2.cvtColor(im_bgr, cv2.COLOR_BGR2HSV)
            hc, sc_img, vc = hsv_c[:, :, 0], hsv_c[:, :, 1], hsv_c[:, :, 2]
            if color == 'blue':
                glare_hi = ((vc >= 200) & ((sc_img <= 65) | ((hc >= 85) & (hc <= 122) & (sc_img <= 125)))).astype(np.uint8)
            elif color == 'green':
                glare_hi = ((vc >= 215) & ((sc_img <= 55) | ((hc >= 55) & (hc <= 95) & (sc_img <= 115)))).astype(np.uint8)
            else:
                glare_hi = ((vc >= 215) & (sc_img <= 55)).astype(np.uint8)
            seed_dil = cv2.dilate(clean, np.ones((7, 7), np.uint8), iterations=1) > 0
            ng, lab_g, st_g, _ = cv2.connectedComponentsWithStats(glare_hi, 8)
            for gi in range(1, ng):
                ga = int(st_g[gi, cv2.CC_STAT_AREA])
                gy = int(st_g[gi, cv2.CC_STAT_TOP])
                gbw = int(st_g[gi, cv2.CC_STAT_WIDTH])
                gbh = int(st_g[gi, cv2.CC_STAT_HEIGHT])
                top_ok = (gy >= int(0.30 * h_img)) or (color == 'blue' and gbw < int(0.95 * w_img))
                if 200 <= ga <= 220000 and top_ok and (gy + gbh) >= (h_img - 35):
                    comp = lab_g == gi
                    if np.any(comp & seed_dil):
                        clean[comp] = 255
        closed = cv2.morphologyEx(clean, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
        cnts, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        filled = np.zeros_like(closed)
        cv2.drawContours(filled, cnts, -1, 255, -1)
        target_hi = filled > 127
    else:
        target_hi = np.zeros((h_img, w_img), dtype=bool)

    if paint_walls:
        excl_k = 19 if color == 'green' else 9
        target_excl = cv2.dilate(target_hi.astype(np.uint8), np.ones((excl_k, excl_k), np.uint8), iterations=1) > 0
        wall_hi = grs._green_wall_mask_bgr(im_bgr) & (~target_excl)
    else:
        wall_hi = np.zeros((h_img, w_img), dtype=bool)

    if abs(dx_shift) > 1e-3 or abs(sc - 1.0) > 1e-3:
        mat = np.array(
            [
                [sc, 0.0, (1.0 - sc) * (w_img / 2.0) + dx_shift],
                [0.0, sc, (1.0 - sc) * CANONICAL_ACT_CY],
            ],
            dtype=np.float32,
        )
        target_hi = (
            cv2.warpAffine(target_hi.astype(np.uint8) * 255, mat, (w_img, h_img), flags=cv2.INTER_NEAREST) > 127
        )
        wall_hi = (
            cv2.warpAffine(wall_hi.astype(np.uint8) * 255, mat, (w_img, h_img), flags=cv2.INTER_NEAREST) > 127
        )

    target = cv2.resize(target_hi.astype(np.uint8) * 255, (320, 240), interpolation=cv2.INTER_AREA) >= 96
    wall = (cv2.resize(wall_hi.astype(np.uint8) * 255, (320, 240), interpolation=cv2.INTER_AREA) >= 128) & (~target)

    out_hwc = np.empty((240, 320, 3), dtype=np.uint8)
    out_hwc[:] = SEG5_FLOOR
    out_hwc[wall] = SEG5_WALL
    out_hwc[target] = SEG5_TARGET
    if sim_rim:
        _ensure_repo_on_path(repo_root)
        from harness.seg_frontend_v1 import sim_rim_mask
        out_hwc[sim_rim_mask()] = SEG5_BLACK

    t_ys, t_xs = np.nonzero((out_hwc[:, :, 0] == 255) & (out_hwc[:, :, 1] == 0) & (out_hwc[:, :, 2] == 0))
    w_px = int(((out_hwc[:, :, 0] == 0) & (out_hwc[:, :, 1] == 140) & (out_hwc[:, :, 2] == 0)).sum())
    meta = {
        'color': color,
        'rig': rig,
        'cx_shift_px': round(dx_shift, 2),
        'scale': round(sc, 3),
        'target_px_320': int(t_xs.size),
        'wall_px_320': w_px,
        'target_cx_640': round(float(t_xs.mean()) * 2.0, 1) if t_xs.size else None,
        'target_cy_640': round(float(t_ys.mean()) * 2.0, 1) if t_ys.size else None,
    }
    return np.ascontiguousarray(out_hwc.transpose(2, 0, 1)), meta


def save_seg5_overlay(
    im_bgr: np.ndarray,
    seg5_chw: np.ndarray,
    out_path: str | Path,
    *,
    label: str = '',
) -> Path:
    """Save side-by-side visual debug JPEG: left=real warped RGB, right=seg5 ACT input."""
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    left = cv2.resize(im_bgr, (320, 240), interpolation=cv2.INTER_AREA)
    seg_rgb = np.ascontiguousarray(seg5_chw.transpose(1, 2, 0))
    right = cv2.cvtColor(seg_rgb, cv2.COLOR_RGB2BGR)
    # Draw target contour from seg5 onto left frame for instant alignment check.
    t_mask = ((seg_rgb[:, :, 0] == 255) & (seg_rgb[:, :, 1] == 0) & (seg_rgb[:, :, 2] == 0)).astype(np.uint8) * 255
    cnts, _ = cv2.findContours(t_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(left, cnts, -1, (0, 255, 255), 1)
    canvas = np.hstack([left, right])
    if label:
        cv2.putText(canvas, label[:72], (8, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (255, 255, 255), 2, cv2.LINE_AA)
        cv2.putText(canvas, label[:72], (8, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (20, 20, 20), 1, cv2.LINE_AA)
    cv2.imwrite(str(p), canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
    return p


# ---- Color-Agnostic ACT Policy Wrapper --------------------------------------------------------

class ColorAgnosticACTActor:
    """Loads audited solo-act-model-wide1-histmask-seg-step8000 and runs inference on 3-color seg5."""

    def __init__(
        self,
        model_path: str | Path = MODEL_DEFAULT,
        *,
        repo_root: str | Path = REPO_ROOT_DEFAULT,
        threads: int = 2,
        device: str = 'cpu',
    ):
        _ensure_repo_on_path(repo_root)
        import torch
        from harness import grasp_act_contract as c
        from harness.beamact_input import transform_batch
        from harness.grasp_act_data import IMAGE_KEYS, history_image
        from harness.grasp_act_policy import GraspActor

        torch.set_num_threads(int(threads))
        self.model_path = Path(model_path).resolve()
        self.device = device
        self._torch = torch
        self._c = c
        self._transform_batch = transform_batch
        self._history_image = history_image
        self._image_key = IMAGE_KEYS[0]

        t0 = time.monotonic()
        self.actor = GraspActor.load(self.model_path, device=device)
        self.load_s = round(time.monotonic() - t0, 3)
        self.latencies_s: list[float] = []
        self.daemon_used: bool = False

    def predict_from_seg5(self, observation: dict[str, Any], seg5_frames: list[np.ndarray]) -> list[list[float]]:
        """Run one ACT chunk forward pass given canonical observation + 4 seg5 (3,240,320) frames."""
        c = self._c
        c.validate_observation(observation)
        if len(seg5_frames) != c.RGB_HISTORY:
            raise ValueError(f'expected {c.RGB_HISTORY} seg5 frames, got {len(seg5_frames)}')
        t0 = time.monotonic()
        batch = {
            self._image_key: self._history_image(seg5_frames, blank=self.actor.blank),
            'observation.state': (
                np.asarray(c.context(observation), np.float32)
                - np.asarray(self.actor.stats['state_mean'], np.float32)
            ) / np.asarray(self.actor.stats['state_std'], np.float32),
        }
        if self.actor.history_mask != 'off':
            batch = self._transform_batch(batch, self.actor.history_mask)
        t_batch = {
            k: self._torch.from_numpy(v.copy()).unsqueeze(0).to(self.device)
            for k, v in batch.items()
        }
        with self._torch.inference_mode():
            values = self.actor.policy.predict_action_chunk(t_batch)[0].cpu().numpy()
        decoded = self.actor.decode_predictions(values)
        if decoded.shape != (c.CHUNK, c.ACTION_DIM) or not np.isfinite(decoded).all():
            raise ValueError('nonfinite or wrong-sized ACT chunk')
        self.latencies_s.append(round(time.monotonic() - t0, 4))
        return decoded.tolist()


def _lateral_sign(wheels: list[float]) -> int:
    w0, w1, w2, w3 = (float(w) for w in wheels)
    if min(abs(w0), abs(w1), abs(w2), abs(w3)) <= ACT_EFFECTIVE_WHEEL_THRESHOLD:
        return 0
    if w0 * w3 > 0 and w1 * w2 > 0 and w0 * w1 < 0:
        return 1 if w0 > 0 else -1
    return 0


# ---- Stage 1A (Approach) + Stage 1B (ACT Closed-Loop Grasp) + Pan-Hold Verify ----------------

WALL_STALL_CONSECUTIVE = 3
WALL_STALL_MIN_NET_PX = 4.0
MAX_STICTION_BOOST_S = 0.01
MAX_SAME_DIR_TRANSLATION_PULSES = 6   # cumulative STAGNANT (<2 px) pulses per direction
MAX_WALL_ROT_SUBSTITUTIONS = 4
NEAR_RAW_AHEAD_MAX_CY = 240.0     # raw NEAR blob in upper half = cube still ahead of warp ROI
MAX_NEAR_FWD_RECOVER = 10
NEAR_FWD_RECOVER_DUR_S = 0.08


def _progress_toward_zero(start_err: float, curr_err: float) -> float:
    """Positive progress means curr_err moved toward (or past) zero relative to start_err."""
    if start_err > 0.0:
        return float(start_err - curr_err)
    if start_err < 0.0:
        return float(curr_err - start_err)
    return 0.0


class WallStallTracker:
    """Visual stall / wall-jam guard for NEAR_ALIGN / ACT_APPROACH.

    Replaces unbounded stiction_boost ramping (which hammered walls when the chassis was pinned):
    - Caps stiction_boost to at most ONE single +0.01s bump (never ramps repeatedly).
    - Tracks a rolling window of consecutive pulses in the same direction; if 3 consecutive pulses
      produce < 4.0 px net progress along that axis, flags WALL_CONTACT_STALL and permanently
      blocks that direction for the rest of the approach.
    - Also enforces a cumulative same-direction translation cap (12 pulses) for 60 cm rooms.
    """

    def __init__(
        self,
        *,
        stall_consecutive: int = WALL_STALL_CONSECUTIVE,
        min_net_px: float = WALL_STALL_MIN_NET_PX,
        max_same_dir_pulses: int = MAX_SAME_DIR_TRANSLATION_PULSES,
    ):
        self.stall_consecutive = int(stall_consecutive)
        self.min_net_px = float(min_net_px)
        self.max_same_dir_pulses = int(max_same_dir_pulses)
        self.run_kind: str | None = None
        self.run_errs: list[float] = []
        self.run_durs: list[float] = []
        self.total_pulses: dict[str, int] = {}
        self.stagnant_pulses: dict[str, int] = {}
        self.blocked_dirs: set[str] = set()
        self.stiction_boost: dict[str, float] = {'dx': 0.0, 'dy': 0.0}
        self.stiction_used: dict[str, bool] = {'dx': False, 'dy': False}

    @staticmethod
    def _axis_for(kind: str) -> str:
        return 'dx' if kind in ('str_l', 'str_r', 'rot_l', 'rot_r') else 'dy'

    def reset_run(self) -> None:
        self.run_kind = None
        self.run_errs = []
        self.run_durs = []

    def record_before_pulse(self, kind: str, err: float, dur: float | None = None) -> None:
        if kind != self.run_kind:
            self.run_kind = kind
            self.run_errs = [float(err)]
            self.run_durs = []
        self.run_durs.append(0.08 if dur is None else float(dur))
        self.total_pulses[kind] = self.total_pulses.get(kind, 0) + 1

    def observe_after_pulse(self, dx: float, dy: float) -> tuple[bool, str | None]:
        """Update stall state after observing post-pulse (dx, dy). Returns (stalled, kind)."""
        if self.run_kind is None:
            return (False, None)
        kind = self.run_kind
        axis = self._axis_for(kind)
        curr_err = float(dx if axis == 'dx' else dy)
        prev_err = self.run_errs[-1]
        self.run_errs.append(curr_err)

        step_prog = _progress_toward_zero(prev_err, curr_err)
        last_dur = self.run_durs[-1] if self.run_durs else 0.08
        step_stagnant_px = 1.0 if last_dur <= 0.06 else 2.0
        if step_prog < step_stagnant_px:
            self.stagnant_pulses[kind] = self.stagnant_pulses.get(kind, 0) + 1
        if step_prog < step_stagnant_px and (prev_err * curr_err > 0.0):
            if not self.stiction_used[axis]:
                self.stiction_boost[axis] = MAX_STICTION_BOOST_S
                self.stiction_used[axis] = True
        elif prev_err * curr_err < 0.0:
            self.stiction_boost[axis] = -0.01
            self.stiction_used[axis] = False
        else:
            self.stiction_boost[axis] = 0.0
            self.stiction_used[axis] = False

        if len(self.run_errs) >= self.stall_consecutive + 1:
            net_prog = _progress_toward_zero(self.run_errs[-(self.stall_consecutive + 1)], curr_err)
            recent_durs = self.run_durs[-self.stall_consecutive:]
            eff_min_net = min(self.min_net_px, 2.0) if (recent_durs and all(d <= 0.06 for d in recent_durs)) else self.min_net_px
            if kind == 'fwd' and curr_err < -80.0:
                eff_min_net = min(eff_min_net, 1.0)
            if net_prog < eff_min_net and step_prog < 4.0:
                self.blocked_dirs.add(kind)
                self.stiction_boost[axis] = 0.0
                self.reset_run()
                return (True, kind)

        # Cumulative cap counts only STAGNANT pulses (< 2 px progress), so long productive interleaved
        # fwd/str alignment (live Trial 1 r1: +26 px per fwd) never false-triggers a wall stall.
        if kind in ('str_l', 'str_r', 'back', 'fwd') and self.stagnant_pulses.get(kind, 0) >= self.max_same_dir_pulses:
            self.blocked_dirs.add(kind)
            self.stiction_boost[axis] = 0.0
            self.reset_run()
            return (True, kind)

        return (False, None)


def _is_front_wall_blocked(raw_jpg: bytes) -> bool:
    """Query green_room_skill.analyze_front_wall_clearance (bytes or BGR ndarray) if available."""
    fn = getattr(grs, 'analyze_front_wall_clearance', None)
    if fn is None:
        return False
    try:
        res = fn(raw_jpg)
        return bool(res.get('front_blocked', False)) if isinstance(res, dict) else bool(res)
    except Exception:
        im = cv2.imdecode(np.frombuffer(raw_jpg, np.uint8), cv2.IMREAD_COLOR)
        if im is None:
            return False
        res = fn(im)
        return bool(res.get('front_blocked', False)) if isinstance(res, dict) else bool(res)


def _run_wall_safe_approach_to_near(
    session: grs.RobotSession,
    adapter: Any,
    rig: str,
    *,
    color: str,
    skip_far: bool,
    target_cx: float,
    target_cy: float,
    max_miss_back: int = grs.DEFAULT_MAX_MISS_BACK,
) -> bytes:
    """Run green_room_skill's wall-safe FAR -> NEAR + wall-stall-guarded alignment until locked."""
    preset = grs.RIG_PRESETS[rig]
    if not skip_far:
        grs._run_far_search_and_approach(session, adapter, preset, rig, color=color)
        getattr(session, '_sleep', time.sleep)(0.45)
    else:
        session.smooth_to(preset['near'], max_step=150, pause=0.25)
        getattr(session, '_sleep', time.sleep)(0.45)
    # Drain stale FAR / mid-tilt V4L2 frames before ACT_APPROACH step=0 (#576).
    for _ in range(3):
        session.frame(wait=0.06, flush=True)

    miss_streak = 0
    diamond_orbits = 0
    committed_orbit_dir: tuple[str, str] | None = None
    prev_orbit_err: float | None = None
    orbit_flipped_once = False
    stall = WallStallTracker()
    rot_sub_count = 0
    fwd_sidestep_count = 0
    fwd_recover = 0
    prev_cx: float | None = None
    prev_jump_sign = 0
    twin_jump_count = 0
    locked = False

    for step in range(70):
        raw_step = session.frame(wait=0.14, flush=True)
        b, warped_step = grs.detect_warped(adapter, raw_step, color=color)
        if b is None:
            # Re-read once on transient motion blur before retreating.
            raw_retry = session.frame(wait=0.18, flush=True)
            b_retry, warped_retry = grs.detect_warped(adapter, raw_retry, color=color)
            if b_retry is not None:
                raw_step, b, warped_step = raw_retry, b_retry, warped_retry
        print(f'[ACT_APPROACH] step={step} rig={rig} color={color} blob={b}', flush=True)
        if b is None:
            prev_cx = None
            # Cube beyond the warp ROI at the TOP of the raw NEAR frame (still ahead of the gripper,
            # e.g. ugrp1 FAR stop at cy>=400 leaves it at raw cy~55): creep FORWARD, never back away.
            raw_b = grs.detect_color_raw(raw_step, color=color)
            if raw_b is not None and raw_b[2] < NEAR_RAW_AHEAD_MAX_CY and fwd_recover < MAX_NEAR_FWD_RECOVER:
                if 'fwd' in stall.blocked_dirs or _is_front_wall_blocked(raw_step):
                    session.frame('near_ahead_blocked.jpg', wait=0.10)
                    raise RuntimeError(f'ACT_APPROACH wall_contact_stall: fwd blocked while {color} cube ahead (raw={raw_b})')
                fwd_recover += 1
                miss_streak = 0
                stall.reset_run()
                print(f'[ACT_APPROACH] cube ahead of warp ROI raw={raw_b} -> fwd recover {fwd_recover}/{MAX_NEAR_FWD_RECOVER}', flush=True)
                session.pulse('fwd', n=1, speed=0.35, dur=NEAR_FWD_RECOVER_DUR_S, gap=0.08)
                continue
            miss_streak += 1
            stall.reset_run()
            if 'back' in stall.blocked_dirs:
                session.frame('near_not_found.jpg', wait=0.18)
                raise RuntimeError(f'ACT_APPROACH wall_contact_stall: back blocked while {color} cube lost')
            if miss_streak > max_miss_back:
                session.frame('near_not_found.jpg', wait=0.18)
                raise RuntimeError(f'{color} cube not visible in NEAR after {max_miss_back} back pulses')
            session.pulse('back', n=1, speed=0.35, dur=0.06, gap=0.08)
            continue
        miss_streak = 0
        _, cx, cy = b
        dx, dy = cx - target_cx, cy - target_cy

        # Twin-target oscillation guard (#470 BUG 3): abort cleanly if cx alternates >= 180 px sign-flip jumps
        # (e.g., ping-ponging between a neighbor robot's left & right orange wheels).
        if prev_cx is not None:
            dcx = float(cx) - prev_cx
            if abs(dcx) >= 180.0:
                jsign = 1 if dcx > 0 else -1
                if prev_jump_sign != 0 and jsign == -prev_jump_sign:
                    twin_jump_count += 1
                    print(
                        f'[ACT_APPROACH] twin-target sign-flip jump #{twin_jump_count} '
                        f'(cx {prev_cx:.1f} -> {cx:.1f}, dcx={dcx:+.1f}px)',
                        flush=True,
                    )
                    if twin_jump_count >= 3:
                        session.frame('near_twin_oscillation.jpg', wait=0.12)
                        raise RuntimeError(
                            f'ACT_APPROACH twin_target_oscillation: {twin_jump_count} sign-flip jumps >= 180px '
                            f'(cx={prev_cx:.1f}->{cx:.1f})'
                        )
                prev_jump_sign = jsign
        prev_cx = float(cx)

        stalled_now, stalled_kind = stall.observe_after_pulse(dx, dy)
        if stalled_now:
            print(
                f'[ACT_APPROACH] WALL_CONTACT_STALL on {stalled_kind} '
                f'(dx={dx:+.1f}, dy={dy:+.1f}) — blocking {stalled_kind}!',
                flush=True,
            )

        # Square diamond-angled cubes (flat_err > 15 deg) before ACT handover so 4.24 cm corners fit open jaws (#527).
        if abs(dx) <= 45.0 and abs(dy) <= 55.0 and diamond_orbits < grs.MAX_DIAMOND_ORBITS:
            flat_err = grs.detect_cube_flat_err_deg(warped_step, color=color)
            if flat_err is not None and flat_err > 15.0:
                safe_s, safe_r, prox = grs.choose_safe_orbit_direction(raw_step)
                if prox['both_blocked']:
                    diamond_orbits = grs.MAX_DIAMOND_ORBITS
                else:
                    if committed_orbit_dir is None:
                        committed_orbit_dir = (safe_s, safe_r)
                    elif prev_orbit_err is not None and flat_err > prev_orbit_err + 0.5 and not orbit_flipped_once:
                        committed_orbit_dir = (
                            ('str_l', 'rot_r') if committed_orbit_dir[0] == 'str_r' else ('str_r', 'rot_l')
                        )
                        orbit_flipped_once = True
                    strafe_kind, rot_kind = committed_orbit_dir
                    if strafe_kind == 'str_r' and (prox['right_blocked'] or 'str_r' in stall.blocked_dirs):
                        strafe_kind, rot_kind = ('str_l', 'rot_r')
                        committed_orbit_dir = (strafe_kind, rot_kind)
                    elif strafe_kind == 'str_l' and (prox['left_blocked'] or 'str_l' in stall.blocked_dirs):
                        strafe_kind, rot_kind = ('str_r', 'rot_l')
                        committed_orbit_dir = (strafe_kind, rot_kind)
                    if (
                        strafe_kind in stall.blocked_dirs
                        or (strafe_kind == 'str_l' and prox['left_blocked'])
                        or (strafe_kind == 'str_r' and prox['right_blocked'])
                    ):
                        diamond_orbits = grs.MAX_DIAMOND_ORBITS
                    else:
                        prev_orbit_err = flat_err
                        diamond_orbits += 1
                        stall.reset_run()
                        print(
                            f'[ACT_APPROACH] diamond flat_err={flat_err:.1f}deg -> orbit '
                            f'{diamond_orbits}/{grs.MAX_DIAMOND_ORBITS} ({strafe_kind}+{rot_kind})',
                            flush=True,
                        )
                        session.pulse(strafe_kind, n=grs.DIAMOND_ORBIT_STRAFE_PULSES, speed=0.38, dur=grs.DIAMOND_ORBIT_DUR_S, gap=0.08)
                        session.pulse(rot_kind, n=grs.DIAMOND_ORBIT_ROT_PULSES, speed=0.38, dur=grs.DIAMOND_ORBIT_DUR_S, gap=0.08)
                        continue

        # Upgrade C (#629): tighter center-grasp lock band for real ugrp1 (dx<=8, dy<=5) & ras2 (dx<=6, dy<=4)
        # while keeping canonical NEAR_LOCK tolerances on native sim camera or ras1.
        if os.environ.get('UGRP_SIM_TWIN') == '1':
            lock_dx, lock_dy = grs.NEAR_LOCK_DX_PX, grs.NEAR_LOCK_DY_PX
        elif rig == 'ugrp1':
            lock_dx, lock_dy = 8.0, 5.0
        elif rig == 'ras2':
            lock_dx, lock_dy = 6.0, 4.0
        else:
            lock_dx, lock_dy = grs.NEAR_LOCK_DX_PX, grs.NEAR_LOCK_DY_PX
        if abs(dx) <= lock_dx and abs(dy) <= lock_dy:
            print(f'[ACT_APPROACH] LOCKED! (dx={dx:+.1f}, dy={dy:+.1f}, tol={lock_dx}/{lock_dy})', flush=True)
            locked = True
            break

        want_dx = abs(dx) > lock_dx
        want_dy = abs(dy) > lock_dy
        dy_kind = 'back' if dy > 0 else 'fwd'

        if abs(dx) > 120.0:
            rot_kind = 'rot_l' if dx < 0 else 'rot_r'
            if rot_kind in stall.blocked_dirs:
                raise RuntimeError(f'ACT_APPROACH wall_contact_stall: {rot_kind} blocked (dx={dx:+.1f}, dy={dy:+.1f})')
            stall.record_before_pulse(rot_kind, dx, dur=0.08)
            session.pulse(rot_kind, n=1, speed=0.40, dur=0.08, gap=0.08)
            continue

        if want_dx and (abs(dx) >= abs(dy) or not want_dy):
            kind = 'str_r' if dx > 0 else 'str_l'
            prox = grs.analyze_wall_proximity(raw_step)
            vis_blocked = (kind == 'str_l' and prox['left_blocked']) or (kind == 'str_r' and prox['right_blocked'])
            if vis_blocked or kind in stall.blocked_dirs:
                rot_kind = 'rot_l' if dx < 0 else 'rot_r'
                if rot_kind not in stall.blocked_dirs and rot_sub_count < MAX_WALL_ROT_SUBSTITUTIONS:
                    rot_sub_count += 1
                    stall.record_before_pulse(rot_kind, dx, dur=0.06)
                    print(
                        f'[ACT_APPROACH] {kind} wall-blocked -> substituting gentle {rot_kind} '
                        f'({rot_sub_count}/{MAX_WALL_ROT_SUBSTITUTIONS})',
                        flush=True,
                    )
                    session.pulse(rot_kind, n=1, speed=0.36, dur=0.06, gap=0.08)
                    continue
                if want_dy and dy_kind not in stall.blocked_dirs:
                    pass  # Fall through to dy correction if unblocked.
                else:
                    raise RuntimeError(
                        f'ACT_APPROACH wall_contact_stall: {kind} & {rot_kind} blocked (dx={dx:+.1f}, dy={dy:+.1f})'
                    )
            else:
                coarse = abs(dx) > 45.0
                base_dur = 0.09 if coarse else 0.06
                dur = round(min(0.10, max(0.04, base_dur + stall.stiction_boost['dx'])), 3)
                stall.record_before_pulse(kind, dx, dur=dur)
                session.pulse(kind, n=1, speed=0.40 if coarse else 0.35, dur=dur, gap=0.08)
                continue

        if want_dy:
            kind = dy_kind
            front_blocked = (kind == 'fwd') and _is_front_wall_blocked(raw_step)
            if front_blocked or kind in stall.blocked_dirs:
                # If fwd is blocked by a side obstacle (e.g. another placed cube) while target is off-center,
                # pivot toward the target (bounded by MAX_WALL_ROT_SUBSTITUTIONS) to route cleanly around it.
                if kind == 'fwd' and abs(dx) > 45.0 and rot_sub_count < MAX_WALL_ROT_SUBSTITUTIONS:
                    rot_kind = 'rot_l' if dx < 0 else 'rot_r'
                    if rot_kind not in stall.blocked_dirs:
                        rot_sub_count += 1
                        stall.blocked_dirs.discard('fwd')
                        stall.reset_run()
                        stall.record_before_pulse(rot_kind, dx, dur=0.08)
                        print(
                            f'[ACT_APPROACH] fwd blocked with dx={dx:+.1f} -> pivoting {rot_kind} '
                            f'({rot_sub_count}/{MAX_WALL_ROT_SUBSTITUTIONS})',
                            flush=True,
                        )
                        session.pulse(rot_kind, n=1, speed=0.40, dur=0.08, gap=0.08)
                        continue
                # Floor-cube obstacle sidestep (#650/#659): when fwd stalls on a floor cube with NO front wall
                # (`not front_blocked`), back 2 short pulses to un-snag wheel + strafe n=4 around obstacle!
                if kind == 'fwd' and not front_blocked and fwd_sidestep_count < 4:
                    prox_fs = grs.analyze_wall_proximity(raw_step)
                    pref_s = 'str_r' if dx >= 0.0 else 'str_l'
                    alt_s = 'str_l' if pref_s == 'str_r' else 'str_r'
                    chosen_s = None
                    for cand_s in (pref_s, alt_s):
                        blk = (cand_s == 'str_l' and prox_fs['left_blocked']) or (cand_s == 'str_r' and prox_fs['right_blocked'])
                        if not blk and cand_s not in stall.blocked_dirs:
                            chosen_s = cand_s
                            break
                    if chosen_s is not None:
                        fwd_sidestep_count += 1
                        stall.blocked_dirs.discard('fwd')
                        stall.reset_run()
                        print(
                            f'[ACT_APPROACH] fwd stalled on floor obstacle (dx={dx:+.1f}, dy={dy:+.1f}) '
                            f'-> sidestep back(2) + {chosen_s}(4) ({fwd_sidestep_count}/4)',
                            flush=True,
                        )
                        session.pulse('back', n=2, speed=0.35, dur=0.06, gap=0.06)
                        session.pulse(chosen_s, n=4, speed=0.38, dur=0.09, gap=0.06)
                        continue
                raise RuntimeError(f'ACT_APPROACH wall_contact_stall: {kind} blocked (dx={dx:+.1f}, dy={dy:+.1f})')
            coarse = abs(dy) > 45.0
            base_dur = 0.09 if coarse else 0.05
            dur = round(min(0.10, max(0.04, base_dur + stall.stiction_boost['dy'])), 3)
            stall.record_before_pulse(kind, dy, dur=dur)
            session.pulse(kind, n=1, speed=0.40 if coarse else 0.35, dur=dur, gap=0.08)

    b, warped = grs.detect_warped(adapter, session.frame(wait=0.18), color=color)
    (session.out_dir / f'golden_{rig}.jpg').write_bytes(warped)
    print(f'[GOLDEN_{rig.upper()}] color={color} blob={b} locked={locked}', flush=True)
    if not locked:
        raise RuntimeError('ACT approach NEAR_ALIGN did not lock before ACT handover')
    return warped


def _grab_fast_frame(session: grs.RobotSession) -> bytes:
    """Grab newest camera JPEG without long blocking sleep (for 10 Hz ACT closed-loop)."""
    session.check_deadline()
    f = session.cam.newest()
    if f is not None:
        return f[1]
    return session.frame(wait=0.10)


def _send_act_tick(
    session: grs.RobotSession,
    rig: str,
    wheels: list[float],
    duration_s: list[float],
    rig_pwm: dict[str, int],
) -> dict[str, Any]:
    """Send one 10 Hz ACT command row to masterpi_robot_server.py with hard s4 cap validation."""
    session.check_deadline()
    preset = grs.RIG_PRESETS[rig]
    s4_offset = int(preset['s4_offset_pwm'])
    if int(rig_pwm['4']) + s4_offset > grs.RAW_S4_HARD_CAP:
        raise ValueError(f'{rig} raw s4={int(rig_pwm["4"]) + s4_offset} > {grs.RAW_S4_HARD_CAP}')
    session._validate_pwm_dict(rig_pwm, context='act_tick')
    session.pwm = {str(k): int(v) for k, v in rig_pwm.items()}
    safe_wheels = [
        0.0 if abs(float(w)) < 0.31 else math.copysign(min(0.40, abs(float(w))), float(w))
        for w in wheels
    ]
    safe_dur = [min(0.10, max(0.0, float(d))) if abs(w) > 1e-6 else 0.0 for w, d in zip(safe_wheels, duration_s)]
    row = {
        't': time.monotonic(),
        'wheels': safe_wheels,
        'duration_s': safe_dur,
        'pwm': dict(session.pwm),
    }
    res = session.link.send(row)
    if res.get('status') != 'applied':
        raise RuntimeError(f'ACT tick rejected by server: {res}')
    return res


def _guard_open_gripper_retract(
    canon_pwm: dict[str, int],
    prev_canon_pwm: dict[str, int],
    *,
    descended_near_touch: bool,
    reached_pinch: bool,
    max_slew: int = MAX_ACT_SLEW_PWM,
) -> dict[str, int]:
    """Smooth single-tick canonical slew and prevent noisy OOD chunks from yanking an open arm
    into mid-air after reaching near-touch (fixes ras1 v7 step=16 643-PWM upward spike while
    leaving ras2/ugrp1/ras1-v3 winning trajectories 100% untouched).
    """
    guarded = {str(k): int(v) for k, v in canon_pwm.items()}
    # Apply physical servo slew cap on arm joints (3, 4, 5) once ACT is underway.
    for j in ('3', '4', '5'):
        prev_v = int(prev_canon_pwm[j])
        delta = guarded[j] - prev_v
        if abs(delta) > max_slew:
            guarded[j] = prev_v + (max_slew if delta > 0 else -max_slew)
    # If ACT has descended near touch and has NOT pinched yet (s1 > 1750), block wild upward retract.
    if descended_near_touch and not reached_pinch and guarded['1'] > 1750:
        guarded['3'] = max(1200, guarded['3'])
        guarded['4'] = min(2200, guarded['4'])
        guarded['5'] = max(2250, guarded['5'])
    return guarded


def run_act_closed_loop_pick(
    session: grs.RobotSession,
    adapter: Any,
    actor: ColorAgnosticACTActor | Any,
    rig: str,
    *,
    color: str = 'red',
    skip_far: bool = False,
    skip_approach: bool = False,
    target_cx: float | None = None,
    target_cy: float | None = None,
    max_act_ticks: int = DEFAULT_MAX_ACT_TICKS,
    max_act_drive_ticks: int = DEFAULT_MAX_ACT_DRIVE_TICKS,
    act_no_wheels: bool = False,
    skip_hold_check: bool = False,
    native_sim_cam: bool = False,
    repo_root: str | Path = REPO_ROOT_DEFAULT,
    actor_future: Any = None,
) -> tuple[dict[str, int], dict[str, Any]]:
    """Approach cube -> HANDOVER_FAR -> real ACT Transformer closed-loop grasp -> pan-hold verify."""
    _ensure_repo_on_path(repo_root)
    from harness import grasp_act_contract as c
    from harness.grasp_act_policy import ChunkExecutor
    from harness.grasp_act_rollout import GraspTransitionRule, OwnHistory

    preset = grs.RIG_PRESETS[rig]
    if native_sim_cam:
        default_cx, default_cy = (288.0, 347.0)
    else:
        default_cx, default_cy = RIG_ACT_TARGET[rig]
    cx_tgt = float(default_cx if target_cx is None else target_cx)
    cy_tgt = float(default_cy if target_cy is None else target_cy)
    s4_offset = int(preset['s4_offset_pwm'])

    # Stage 1A: Wall-safe approach & diamond alignment into NEAR pose (overlaps background ACT load!).
    if not skip_approach:
        warped_near = _run_wall_safe_approach_to_near(
            session, adapter, rig, color=color, skip_far=skip_far, target_cx=cx_tgt, target_cy=cy_tgt
        )
    else:
        near_rig = canonical_to_rig_pwm(rig, NEAR_CANON_PWM)
        session.smooth_to(near_rig, max_step=180, pause=0.18)
        _, warped_near = grs.detect_warped(adapter, session.frame(wait=0.20), color=color)
        (session.out_dir / f'golden_{rig}.jpg').write_bytes(warped_near)

    if actor is None and actor_future is not None:
        actor = actor_future.result()

    im_near = cv2.imdecode(np.frombuffer(warped_near, np.uint8), cv2.IMREAD_COLOR)
    seg_near, seg_near_meta = build_seg5_3color(
        im_near,
        color,
        rig=rig,
        cx_shift_px=0.0 if native_sim_cam else None,
        scale=1.0 if native_sim_cam else None,
        repo_root=repo_root,
    )
    overlay_handover = save_seg5_overlay(
        im_near, seg_near, session.out_dir / 'seg5_overlay_handover.jpg',
        label=f'{rig} {color} handover px={seg_near_meta["target_px_320"]}',
    )

    # Lazy seg5 cache: warp + build_seg5_3color only on frames ACT actually queries (4x less CPU!).
    raw_cache: dict[bytes, bytes] = {}
    seg_cache: dict[bytes, np.ndarray] = {}
    seg_meta_cache: dict[bytes, dict[str, Any]] = {}

    def _get_seg5(key: bytes) -> tuple[np.ndarray, dict[str, Any], np.ndarray | None]:
        if key in seg_cache:
            return seg_cache[key], seg_meta_cache.get(key, {}), None
        warped_jpg = adapter.transform_frame(raw_cache[key])
        im_b = cv2.imdecode(np.frombuffer(warped_jpg, np.uint8), cv2.IMREAD_COLOR)
        seg_arr, meta = build_seg5_3color(
            im_b,
            color,
            rig=rig,
            cx_shift_px=0.0 if native_sim_cam else None,
            scale=1.0 if native_sim_cam else None,
            repo_root=repo_root,
        )
        seg_cache[key] = seg_arr
        seg_meta_cache[key] = meta
        return seg_arr, meta, im_b

    # Stage 1B: Build HANDOVER_FAR transition history (6 ticks NEAR + 10 ticks FAR) in canonical space.
    prev_cmd = {'t': 0.0, 'wheels': [0.0] * 4, 'duration_s': [0.0] * 4, 'pwm': dict(NEAR_CANON_PWM)}
    hist = OwnHistory('r1', f'act3c-{rig}-{color}', prev_cmd)
    now = 0.0

    for k in range(HANDOVER_NEAR_TICKS):
        tk = round(now, 4)
        key = f'near_{k}'.encode()
        seg_cache[key] = seg_near
        seg_meta_cache[key] = seg_near_meta
        hist.observe(tk, key, skill='grasp', object_kind='red', role='west', destination_zone='none')
        hist.issue({'t': tk, 'wheels': [0.0] * 4, 'duration_s': [0.0] * 4, 'pwm': dict(NEAR_CANON_PWM)})
        now = round(now + ACT_TICK_S, 4)

    far_rig = canonical_to_rig_pwm(rig, FAR_CANON_PWM)
    far_canon_fb = rig_to_canonical_pwm(rig, far_rig)
    # Move smoothly to far_rig + drain V4L2/TCP camera queue until seg5 confirms empty FAR view
    # (target_px < 400), preventing stale NEAR frames in HANDOVER_FAR & t=0 (#565).
    session.smooth_to(far_rig, max_step=240, pause=0.14, settle=0.45)
    raw_far = session.frame(wait=0.15, flush=True)
    far_px = 999999
    for drain_i in range(12):
        warped_far_chk = adapter.transform_frame(raw_far)
        im_far_chk = cv2.imdecode(np.frombuffer(warped_far_chk, np.uint8), cv2.IMREAD_COLOR)
        _, far_meta_chk = build_seg5_3color(
            im_far_chk,
            color,
            rig=rig,
            cx_shift_px=0.0 if native_sim_cam else None,
            scale=1.0 if native_sim_cam else None,
            repo_root=repo_root,
        )
        far_px = int(far_meta_chk.get('target_px_320', 0))
        if far_px < 400:
            print(f'[HANDOVER_FAR] drained to empty FAR in {drain_i + 1}/12 frames (px={far_px})', flush=True)
            break
        raw_far = session.frame(wait=0.15, flush=True)
    else:
        print(f'[HANDOVER_FAR] WARNING: still px={far_px} after 12 drain frames', flush=True)
    for k in range(HANDOVER_FAR_TICKS):
        tk = round(now, 4)
        key = f'far_{k}'.encode()
        raw_cache[key] = raw_far
        hist.observe(tk, key, skill='grasp', object_kind='red', role='west', destination_zone='none')
        hist.issue({'t': tk, 'wheels': [0.0] * 4, 'duration_s': [0.0] * 4, 'pwm': dict(far_canon_fb)})
        now = round(now + ACT_TICK_S, 4)

    # Rebase clock to match PickBrain's post-approach elapsed time (~15s).
    clock = c.IssuedClock()
    clock.skill = ('grasp', 'red', 'west', 'none')
    clock.started = now + ACT_TICK_S - 15.0
    hist.clock = clock

    fallback_actor: list[Any] = [None]

    def _predict(obs: dict[str, Any], jpegs: list[bytes]) -> list[list[float]]:
        seg_frames = [_get_seg5(j)[0] for j in jpegs]
        active = fallback_actor[0] or actor
        try:
            return active.predict_from_seg5(obs, seg_frames)
        except (OSError, EOFError, RuntimeError) as exc:
            if not getattr(active, 'daemon_used', False):
                raise
            print(
                f'[ACT_DAEMON] mid-grasp socket error ({exc}) -> falling back to in-process ColorAgnosticACTActor',
                flush=True,
            )
            if hasattr(active, 'close'):
                try:
                    active.close()
                except Exception:
                    pass
            local_act = ColorAgnosticACTActor(
                actor.model_path,
                repo_root=repo_root,
                threads=int(getattr(actor, 'threads', 2)),
            )
            fallback_actor[0] = local_act
            return local_act.predict_from_seg5(obs, seg_frames)

    executor = ChunkExecutor(_predict, n_action_steps=c.CHUNK, temporal_ensemble_coeff=None)
    rule = GraspTransitionRule(hold_rows=8)

    act_steps = 0
    act_drive_ticks = 0
    act_skipped_tcp_ticks = 0
    act_lat_sign = 0
    act_lat_run = 0
    max_canon_s3 = 0
    max_canon_s5 = 0
    min_s1 = 9999
    max_raw_s4 = 0
    deepest_canon_pwm: dict[str, int] | None = None
    deepest_rig_pwm: dict[str, int] | None = None
    last_rig_pwm = dict(far_rig)
    prev_canon_pwm = dict(far_canon_fb)
    stop_reason = 'max_act_ticks'
    descended_near_touch = False
    reached_pinch = False
    closed_lift_hold = 0
    ignored_done_count = 0
    stall_ticks = 0
    prev_rig_key: tuple[int, ...] | None = None
    saved_overlays = [str(overlay_handover)]
    cmd_log_path = session.out_dir / 'act_commands.jsonl'

    with cmd_log_path.open('w') as log_f:
        for step_idx in range(int(max_act_ticks)):
            t_tick0 = time.monotonic()
            raw_jpg = session.frame(wait=0.05, flush=True) if step_idx == 0 else _grab_fast_frame(session)
            key = f'act_{step_idx}'.encode()
            raw_cache[key] = raw_jpg
            obs, jpegs, _ = hist.observe(now, key, skill='grasp', object_kind='red', role='west', destination_zone='none')
            canon_val, done_req = executor.step(obs, jpegs)
            if done_req:
                # Never let ChunkExecutor permanently latch & freeze on premature learned `done` during grasp!
                executor.done_requested = False
                ignored_done_count += 1
            act_steps += 1

            wheels = [0.0, 0.0, 0.0, 0.0] if act_no_wheels else list(canon_val['wheels'])
            dur_s = [0.0, 0.0, 0.0, 0.0] if act_no_wheels else list(canon_val['duration_s'])
            driving = any(abs(w) > ACT_EFFECTIVE_WHEEL_THRESHOLD for w in wheels)
            if driving:
                act_drive_ticks += 1
                lat = _lateral_sign(wheels)
                act_lat_run = (act_lat_run + 1) if (lat and lat == act_lat_sign) else (1 if lat else 0)
                act_lat_sign = lat
                if act_drive_ticks > int(max_act_drive_ticks) or act_lat_run > DEFAULT_MAX_ACT_LATERAL_RUN:
                    # Freeze wheels safely instead of driving into 60 cm green walls; let ACT arm continue.
                    wheels = [0.0, 0.0, 0.0, 0.0]
                    dur_s = [0.0, 0.0, 0.0, 0.0]
            else:
                act_lat_run = 0
                act_lat_sign = 0

            guarded_canon_pwm = _guard_open_gripper_retract(
                canon_val['pwm'],
                prev_canon_pwm,
                descended_near_touch=descended_near_touch,
                reached_pinch=reached_pinch,
            )
            rig_pwm = canonical_to_rig_pwm(rig, guarded_canon_pwm)
            canon_fb_pwm = rig_to_canonical_pwm(rig, rig_pwm)
            raw_s4 = int(rig_pwm['4']) + s4_offset
            max_raw_s4 = max(max_raw_s4, raw_s4)

            # Never allow ACT to re-open gripper and drop an already-lifted cube past episode horizon!
            if closed_lift_hold >= 3 and int(rig_pwm['1']) > 1650:
                stop_reason = 'prevented_post_lift_reopen'
                break

            # Skip redundant TCP roundtrip on flat zero-wheel plateau ticks (max delta <= 6 PWM).
            max_pwm_delta = max(abs(int(rig_pwm[j]) - int(last_rig_pwm[j])) for j in ('1', '3', '4', '5', '6'))
            if (not driving) and step_idx > 0 and max_pwm_delta <= 6:
                if raw_s4 > grs.RAW_S4_HARD_CAP:
                    raise ValueError(f'{rig} raw s4={raw_s4} > {grs.RAW_S4_HARD_CAP}')
                act_skipped_tcp_ticks += 1
            else:
                _send_act_tick(session, rig, wheels, dur_s, rig_pwm)
                last_rig_pwm = dict(rig_pwm)
            prev_canon_pwm = dict(canon_fb_pwm)

            if int(guarded_canon_pwm['3']) > max_canon_s3:
                max_canon_s3 = int(guarded_canon_pwm['3'])
                deepest_canon_pwm = dict(guarded_canon_pwm)
                deepest_rig_pwm = dict(rig_pwm)
            if int(guarded_canon_pwm['5']) > max_canon_s5:
                max_canon_s5 = int(guarded_canon_pwm['5'])
            if max_canon_s3 >= 1200 and max_canon_s5 >= 2350:
                descended_near_touch = True
            if int(rig_pwm['1']) < min_s1:
                min_s1 = int(rig_pwm['1'])
            if max_canon_s5 >= 2350 and int(rig_pwm['1']) <= 1600:
                reached_pinch = True

            if step_idx in (0, 15, 25, 35, 50) or (step_idx > 0 and step_idx % 25 == 0):
                seg_t, seg_meta, im_b = _get_seg5(key)
                if im_b is None:
                    warped_jpg = adapter.transform_frame(raw_jpg)
                    im_b = cv2.imdecode(np.frombuffer(warped_jpg, np.uint8), cv2.IMREAD_COLOR)
                ov = save_seg5_overlay(
                    im_b, seg_t, session.out_dir / f'seg5_overlay_t{step_idx:03d}.jpg',
                    label=f'{rig} {color} t={step_idx} s1={rig_pwm["1"]} s3={rig_pwm["3"]} s4={rig_pwm["4"]} s5={rig_pwm["5"]}',
                )
                saved_overlays.append(str(ov))
            else:
                seg_meta = seg_meta_cache.get(key, {})

            fb_cmd = {'t': now, 'wheels': wheels, 'duration_s': dur_s, 'pwm': canon_fb_pwm}
            hist.issue(fb_cmd)

            log_f.write(json.dumps({
                'step': step_idx,
                't': now,
                'wheels': [round(w, 3) for w in wheels],
                'canon_pwm': guarded_canon_pwm,
                'rig_pwm': rig_pwm,
                'raw_s4': raw_s4,
                'seg5_target_px': seg_meta.get('target_px_320'),
            }) + '\n')

            # Check GraspTransitionRule OR settled closed-lift criterion OR early open-gripper stall.
            if rule.observe(now, fb_cmd):
                stop_reason = 'grasp_transition_rule'
                break
            if (
                reached_pinch
                and int(rig_pwm['1']) <= 1650
                and (int(canon_fb_pwm['3']) <= 1120 or (max_canon_s3 - int(canon_fb_pwm['3'])) >= 150)
                and int(canon_fb_pwm['5']) <= 2320
                and not driving
            ):
                closed_lift_hold += 1
                if closed_lift_hold >= 5:
                    stop_reason = 'closed_lift_settled'
                    break
            else:
                closed_lift_hold = 0

            rig_key = (rig_pwm['1'], rig_pwm['3'], rig_pwm['4'], rig_pwm['5'], rig_pwm['6'])
            if int(rig_pwm['1']) > grs.GRIPPER_CLOSED_MAX_PULSE and rig_key == prev_rig_key and not driving:
                stall_ticks += 1
                if stall_ticks >= 20:
                    stop_reason = 'open_gripper_stall'
                    break
            else:
                stall_ticks = 0
                prev_rig_key = rig_key

            if step_idx >= 40 and max_canon_s3 < 900 and min_s1 > 1900:
                stop_reason = 'act_frozen_open'
                break

            now = round(now + ACT_TICK_S, 4)
            rem = ACT_TICK_S - (time.monotonic() - t_tick0)
            if rem > 0:
                session._sleep(rem)

    session.link.stop('act grasp complete')

    # Ensure gripper is firmly closed (s1 <= 1700) before locking carry guard & pan-hold verify.
    if int(last_rig_pwm['1']) > grs.GRIPPER_CLOSED_MAX_PULSE:
        raise RuntimeError(
            f'ACT did not close gripper (final s1={last_rig_pwm["1"]}, min_s1={min_s1}, steps={act_steps})'
        )
    # Firmer carry clamp on ras2 (s1=1360) & ugrp1 (s1=1380) so cube never slips during rotation (#579/#603).
    close_target = 1360 if rig == 'ras2' else (1380 if rig == 'ugrp1' else grs.GRIPPER_CLOSE_PWM)
    s1_hold = min(int(last_rig_pwm['1']), close_target)
    if s1_hold < int(last_rig_pwm['1']):
        session.smooth_to({'1': s1_hold}, max_step=120, pause=0.14)
    session.lock_gripper_for_carry()

    verify_closed = dict(preset['verify_closed'])
    if rig == 'ras1':
        # Default ras1 verify_closed (650/2100/1950) pitches a tightly-gripped cube below y=480
        # (cy=455.5 on blue_v2, off-screen on jan1 red cy=394); 850/1960/2180 keeps cube solidly in FOV.
        verify_closed.update({'3': 850, '4': 1960, '5': 2180})
    elif rig == 'ugrp1':
        # Default ugrp1 verify_closed (650/2000/1950) pitches a tightly-gripped cube below y=480 (Take 4);
        # 880/1910/2240 keeps the cube lifted cleanly off the carpet AND solidly visible in lower FOV.
        verify_closed.update({'3': 880, '4': 1910, '5': 2240})
    verify_closed['1'] = int(session.pwm['1'])
    session.smooth_to(verify_closed, max_step=200, pause=0.14, settle=0.16)
    session.smooth_to({'6': 1320}, max_step=100, pause=0.14, settle=0.12)
    frame_1250 = session.frame('verify_pan_1250.jpg', wait=0.15, flush=True)
    session.smooth_to({'6': 1500}, max_step=100, pause=0.14, settle=0.12)
    frame_1500 = session.frame('verify_pan_1500.jpg', wait=0.15, flush=True)
    grs.assert_gripper_closed(session.pwm, context='post-act-pick verify')

    hold_ok, hold_info = grs.verify_pan_hold(
        frame_1250,
        frame_1500,
        color=color,
        allow_empty_floor_hold=native_sim_cam,
        min_blue_area_px=(0 if native_sim_cam else 5000),
    )
    hold_info['skipped'] = bool(skip_hold_check)
    print(f'[ACT_PAN_HOLD] {json.dumps(hold_info)}', flush=True)

    all_latencies = list(actor.latencies_s) + (list(fallback_actor[0].latencies_s) if fallback_actor[0] is not None else [])
    act_info = {
        'policy': 'act',
        'act_policy_path': str(actor.model_path),
        'act_daemon_used': bool(getattr(actor, 'daemon_used', False) and fallback_actor[0] is None),
        'act_daemon_fallback': fallback_actor[0] is not None,
        'act_load_s': actor.load_s,
        'act_steps': act_steps,
        'act_chunks': len(all_latencies),
        'act_mean_latency_s': round(sum(all_latencies) / max(1, len(all_latencies)), 4),
        'act_drive_ticks': act_drive_ticks,
        'act_skipped_tcp_ticks': act_skipped_tcp_ticks,
        'act_ignored_done': ignored_done_count,
        'act_stop_reason': stop_reason,
        'deepest_canon_pwm': deepest_canon_pwm,
        'deepest_rig_pwm': deepest_rig_pwm,
        'min_s1': min_s1,
        'max_raw_s4': max_raw_s4,
        'seg5_handover': seg_near_meta,
        'seg5_overlays': saved_overlays,
        'pan_hold_check': hold_info,
    }
    if not skip_hold_check and not hold_ok:
        err = grs.PickVerifyFailedError(hold_info)
        err.act_info = act_info  # type: ignore[attr-defined]
        raise err
    return dict(session.pwm), act_info


# ---- Top-Level Skill Execution ----------------------------------------------------------------

def _resolve_act_actor(
    model_path: str | Path,
    *,
    repo_root: str | Path = REPO_ROOT_DEFAULT,
    threads: int = 2,
    act_daemon: str = 'auto',
    actor_factory: Callable[..., ColorAgnosticACTActor] | None = None,
) -> Any:
    """Connect to persistent local ACT daemon if enabled & alive; else load in-process."""
    if actor_factory is not None:
        return actor_factory(model_path, repo_root=repo_root, threads=threads)
    mode = str(act_daemon or 'auto').strip()
    if mode.lower() != 'off':
        import act_daemon as _ad
        sock_path = _ad.ACT_DAEMON_SOCK_DEFAULT if mode.lower() == 'auto' else mode
        client = _ad.connect_act_daemon(sock_path, expected_model_path=model_path)
        if client is not None:
            print(f'[ACT_DAEMON] connected {sock_path} in {client.load_s:.4f}s (0 reload)', flush=True)
            return client
    return ColorAgnosticACTActor(model_path, repo_root=repo_root, threads=threads)


def execute_act_skill(
    *,
    mode: str = 'pick',
    rig: str,
    color: str = 'red',
    host: str | None = None,
    cmd_port: int = 8765,
    cam_port: int = 8766,
    ssh_target: str | None = None,
    ssh_config: str | None = None,
    calibration: str | None = None,
    repo_root: str = REPO_ROOT_DEFAULT,
    model_path: str = MODEL_DEFAULT,
    threads: int = 2,
    act_daemon: str = 'auto',
    sign: int | None = None,
    marker_dict: str = 'apriltag36h11',
    door_detector: str = 'carpet',
    door_target_width_px: int = grs.DEFAULT_DOOR_TARGET_WIDTH_PX,
    direction: str | None = None,
    out_dir: str | Path = './act_3color_out',
    min_battery_mv: int = grs.MIN_BATTERY_FLOOR_MV,
    skip_far: bool = False,
    skip_approach: bool = False,
    max_act_ticks: int = DEFAULT_MAX_ACT_TICKS,
    max_act_drive_ticks: int = DEFAULT_MAX_ACT_DRIVE_TICKS,
    act_no_wheels: bool = False,
    cx: float | None = None,
    cy: float | None = None,
    wb_temp: str | int | None = None,
    skip_hold_check: bool = False,
    skip_battery_check: bool = False,
    skip_wb_init: bool = False,
    middle_room: bool | None = None,
    max_pick_attempts: int = 2,
    dry_run: bool = False,
    cap_s: float = 240.0,
    # Test injection hooks
    check_battery_fn: Callable[[str, str | None, int], int] = grs.check_battery_ssh,
    set_wb_fn: Callable[[str, str | None, str | int], Any] = grs.set_wb_ssh,
    adapter_factory: Callable[[str, str], Any] | None = None,
    session_factory: Callable[..., grs.RobotSession] | None = None,
    actor_factory: Callable[..., ColorAgnosticACTActor] | None = None,
) -> dict[str, Any]:
    t_start = time.monotonic()
    out_path = Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)

    resolved_direction = direction or grs.RIG_PRESETS[rig]['default_direction']
    resolved_pick_wb = (
        ('auto' if str(wb_temp).lower() == 'auto' else int(wb_temp))
        if wb_temp is not None
        else (grs.COLOR_PROFILES[color]['pick_wb'] if color in grs.COLOR_PROFILES else grs.DEFAULT_WB_TEMP)
    )
    summary: dict[str, Any] = {
        'finished': False,
        'abort_reason': None,
        'policy': 'act',
        'act_policy_path': str(Path(model_path).resolve()),
        'act_daemon_used': False,
        'act_steps': 0,
        'mode': mode,
        'rig': rig,
        'color': color,
        'pick_wb': resolved_pick_wb,
        'sign': sign,
        'marker_dict': marker_dict,
        'door_detector': door_detector,
        'direction': resolved_direction,
        'rig_servo_delta': dict(RIG_SERVO_DELTAS[rig]),
        'rig_seg5_canon': dict(RIG_SEG5_CANON[rig]),
        'wb_restored': False,
        'dry_run': bool(dry_run),
        'wall_s': 0.0,
        'handoff_pose': None,
        'pan_hold_check': None,
    }

    session: grs.RobotSession | None = None
    wb_dirty = False

    try:
        if mode not in MODES:
            raise ValueError(f'unsupported mode={mode!r}, expected one of {MODES}')
        if rig not in grs.RIG_PRESETS:
            raise ValueError(f'unsupported rig={rig!r}')
        if color not in COLORS:
            raise ValueError(f'unsupported color={color!r}, expected one of {COLORS}')
        if int(min_battery_mv) < grs.MIN_BATTERY_FLOOR_MV:
            raise ValueError(f'min_battery_mv={min_battery_mv} < floor {grs.MIN_BATTERY_FLOOR_MV}')
        if mode == 'pick-and-sign-place' and (sign is None or int(sign) < 0):
            raise ValueError('pick-and-sign-place requires non-negative integer --sign')

        grs.validate_rig_preset(rig)
        if calibration and Path(calibration).exists():
            grs.validate_calibration_offset(rig, calibration)

        # Verify canonical -> rig mapping safety on canonical touch pose.
        canon_touch = {'1': 1480, '3': 1235, '4': 2030, '5': 2500, '6': 1500}
        mapped_touch = canonical_to_rig_pwm(rig, canon_touch)
        summary['mapped_canon_touch_pwm'] = mapped_touch

        if dry_run:
            preset = grs.RIG_PRESETS[rig]
            summary['handoff_pose'] = grs.logical_to_raw_handoff_pose(rig, preset['verify_closed'])
            steps = [
                'battery_check_ssh',
                f'set_pick_wb_{resolved_pick_wb}',
                'wall_safe_far_near_diamond_align',
                'handover_far_10_ticks',
                f'act_3color_seg5_closed_loop_grasp_{color}',
                'verify_pan_hold_raw',
            ]
            if mode == 'pick-and-door-place':
                steps += ['set_wb_auto', f'stage2_door_place_{door_detector}']
            elif mode == 'pick-and-sign-place':
                steps += ['set_wb_auto', f'stage2_sign_place_{marker_dict}_id{sign}']
            steps.append('restore_auto_wb')
            summary['planned_steps'] = steps
            summary['wb_restored'] = True
            summary['finished'] = True
            return summary

        if not host:
            raise ValueError('--host is required for live execution')
        if not calibration:
            raise ValueError('--calibration is required for live execution')
        if not Path(calibration).exists() and adapter_factory is None:
            raise FileNotFoundError(f'calibration file not found: {calibration}')

        # Overlap ACT daemon connect / checkpoint load with SSH battery + init_servos + approach!
        load_pool = ThreadPoolExecutor(max_workers=1)
        actor_future = load_pool.submit(
            _resolve_act_actor,
            model_path,
            repo_root=repo_root,
            threads=threads,
            act_daemon=act_daemon,
            actor_factory=actor_factory,
        )

        if ssh_target and not skip_battery_check:
            summary['battery_mv'] = check_battery_fn(ssh_target, ssh_config, int(min_battery_mv))

        if adapter_factory is not None:
            adapter = adapter_factory(repo_root, calibration)
        else:
            _ensure_repo_on_path(repo_root)
            from real_robot.adapter import Sim2RealAdapter
            adapter = Sim2RealAdapter.from_file(calibration)

        preset = grs.RIG_PRESETS[rig]
        init_pose = dict(preset['near'] if (skip_far or skip_approach) else preset['far'])
        if session_factory is not None:
            session = session_factory(
                host=host, cmd_port=cmd_port, cam_port=cam_port, init_pwm=init_pose,
                s4_cap=preset['s4_cap'], do_init=True, out_dir=out_path, cap_s=cap_s,
            )
        else:
            _ensure_repo_on_path(repo_root)
            session = grs.RobotSession(
                host, cmd_port, cam_port, init_pose, preset['s4_cap'], True, out_path, cap_s=cap_s,
            )

        if ssh_target:
            if skip_wb_init and resolved_pick_wb == 'auto':
                wb_dirty = False
                summary['wb_restored'] = True
            else:
                set_wb_fn(ssh_target, ssh_config, resolved_pick_wb)
                wb_dirty = resolved_pick_wb != 'auto'
                summary['wb_restored'] = not wb_dirty
                if wb_dirty:
                    session._sleep(0.35)

        try:
            attempts_allowed = max(1, int(max_pick_attempts))
            last_pick_err: grs.PickVerifyFailedError | None = None
            logical_pwm: dict[str, int] | None = None
            act_info: dict[str, Any] = {}
            native_sim_cam = bool(getattr(getattr(adapter, 'camera', None), 'enabled', True) is False)
            for attempt in range(1, attempts_allowed + 1):
                try:
                    logical_pwm, act_info = run_act_closed_loop_pick(
                        session,
                        adapter,
                        None,
                        rig,
                        color=color,
                        skip_far=(skip_far if attempt == 1 else False),
                        skip_approach=skip_approach,
                        target_cx=cx,
                        target_cy=cy,
                        max_act_ticks=max_act_ticks,
                        max_act_drive_ticks=max_act_drive_ticks,
                        act_no_wheels=act_no_wheels,
                        skip_hold_check=skip_hold_check,
                        native_sim_cam=native_sim_cam,
                        repo_root=repo_root,
                        actor_future=actor_future,
                    )
                    summary['pick_attempts'] = attempt
                    last_pick_err = None
                    break
                except grs.PickVerifyFailedError as exc:
                    last_pick_err = exc
                    summary['pick_attempts'] = attempt
                    # Lower over carpet BEFORE opening gripper (never drop a false-negative held cube onto chassis!).
                    session.arm_release()
                    cur_s1 = int(session.pwm.get('1', grs.GRIPPER_CLOSE_PWM))
                    touch_safe = {**preset['place_touch'], '1': cur_s1}
                    session.smooth_to(touch_safe, max_step=240, pause=0.10, settle=0.12)
                    session.smooth_to({'1': grs.GRIPPER_OPEN_PWM}, max_step=260, pause=0.10, settle=0.12)
                    if attempt < attempts_allowed and not skip_approach:
                        print(
                            f'[ACT_RETRY] pick_verify_failed on attempt {attempt}/{attempts_allowed} '
                            f'({exc.hold_info.get("reason")}) -> retreating & retrying REAL ACT grasp',
                            flush=True,
                        )
                        session.smooth_to(dict(preset['far']), max_step=240, pause=0.12, settle=0.15)
                        session.pulse('back', n=2, speed=0.36, dur=0.09, gap=0.08)
                        continue
                    raise
            assert logical_pwm is not None
        finally:
            try:
                if actor_future.done() and not actor_future.cancelled() and actor_future.exception() is None:
                    act_obj = actor_future.result()
                    if hasattr(act_obj, 'close'):
                        act_obj.close()
            except Exception:
                pass
            load_pool.shutdown(wait=False)
        summary.update(act_info)
        summary['handoff_pose'] = grs.logical_to_raw_handoff_pose(rig, logical_pwm)

        if mode == 'pick-and-sign-place':
            if ssh_target and (wb_dirty or not summary['wb_restored']):
                set_wb_fn(ssh_target, ssh_config, 'auto')
                wb_dirty = False
                summary['wb_restored'] = True
                session._sleep(0.4)
            sign_res = grs.run_stage2_sign_place(
                session, rig, int(sign), resolved_direction, marker_dict=marker_dict,
            )
            summary['sign_place'] = sign_res
        elif mode == 'pick-and-door-place':
            if door_detector != 'carpet':
                raise ValueError('act_3color_pick.py pick-and-door-place supports --door-detector carpet')
            if ssh_target and (wb_dirty or not summary['wb_restored']):
                set_wb_fn(ssh_target, ssh_config, 'auto')
                wb_dirty = False
                summary['wb_restored'] = True
                session._sleep(0.4)
            summary['door_place'] = grs.run_stage2_carpet_door_place(
                session, rig, resolved_direction, target_width_px=int(door_target_width_px),
                middle_room=middle_room, own_sign=sign, marker_dict=marker_dict,
            )

        summary['finished'] = True

    except grs.PickVerifyFailedError as exc:
        if hasattr(exc, 'act_info'):
            summary.update(getattr(exc, 'act_info'))
        summary['pan_hold_check'] = exc.hold_info
        summary['abort_reason'] = 'pick_verify_failed'
        summary['finished'] = False
    except Exception as exc:
        summary['abort_reason'] = str(exc)
        summary['finished'] = False
    finally:
        if session is not None:
            summary['gripper_closed_at_exit'] = bool(
                session.carrying or int(session.pwm.get('1', grs.GRIPPER_OPEN_PWM)) <= grs.GRIPPER_CLOSED_MAX_PULSE
            )
            try:
                session.close()
            except Exception as close_exc:
                if summary['abort_reason'] is None:
                    summary['abort_reason'] = f'session_close_failed: {close_exc}'
                    summary['finished'] = False

        if not dry_run:
            if ssh_target:
                if wb_dirty or not summary['wb_restored']:
                    try:
                        set_wb_fn(ssh_target, ssh_config, 'auto')
                        summary['wb_restored'] = True
                    except Exception as wb_exc:
                        summary['wb_restored'] = False
                        if summary['abort_reason'] is None:
                            summary['abort_reason'] = f'wb_restore_failed: {wb_exc}'
                            summary['finished'] = False
            else:
                summary['wb_restored'] = True

        summary['wall_s'] = round(time.monotonic() - t_start, 2)
        (out_path / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')

    return summary


# ---- CLI --------------------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('mode_pos', nargs='?', choices=MODES, default=None, metavar='MODE')
    ap.add_argument('--mode', dest='mode_opt', choices=MODES, default=None)
    ap.add_argument('--rig', choices=sorted(grs.RIG_PRESETS), required=True)
    ap.add_argument('--color', choices=COLORS, default='red')
    ap.add_argument('--host', default=None)
    ap.add_argument('--cmd-port', type=int, default=8765)
    ap.add_argument('--cam-port', type=int, default=8766)
    ap.add_argument('--ssh-target', default=None)
    ap.add_argument('--ssh-config', default=os.environ.get('UGRP_SSH_CONFIG', str(Path.home() / '.ssh/ugrp_robots.conf')))
    ap.add_argument('--calibration', default=None)
    ap.add_argument('--repo-root', default=REPO_ROOT_DEFAULT)
    ap.add_argument('--model', default=MODEL_DEFAULT)
    ap.add_argument('--threads', type=int, default=2)
    ap.add_argument('--act-daemon', default='auto',
                    help='ACT inference daemon: "auto" (use /tmp/ugrp_act_daemon.sock if alive, else in-process), "off", or socket path')
    ap.add_argument('--sign', type=grs._non_negative_int, default=None)
    ap.add_argument('--marker-dict', choices=grs.MARKER_DICTS, default='apriltag36h11')
    ap.add_argument('--door-detector', choices=grs.DOOR_DETECTORS, default='carpet')
    ap.add_argument('--door-target-width-px', type=int, default=grs.DEFAULT_DOOR_TARGET_WIDTH_PX)
    ap.add_argument('--direction', choices=grs.DIRECTIONS, default=None)
    ap.add_argument('--out-dir', default='./act_3color_out')
    ap.add_argument('--min-battery-mv', type=int, default=grs.MIN_BATTERY_FLOOR_MV)
    ap.add_argument('--skip-far', action='store_true')
    ap.add_argument('--skip-approach', action='store_true')
    ap.add_argument('--max-act-ticks', type=int, default=DEFAULT_MAX_ACT_TICKS)
    ap.add_argument('--max-act-drive-ticks', type=int, default=DEFAULT_MAX_ACT_DRIVE_TICKS)
    ap.add_argument('--act-no-wheels', action='store_true')
    ap.add_argument('--cx', type=float, default=None)
    ap.add_argument('--cy', type=float, default=None)
    ap.add_argument('--wb-temp', type=grs._wb_mode_arg, default=None,
                    help='Override pick WB ("auto" or Kelvin e.g. 3800; default: color profile)')
    ap.add_argument('--skip-hold-check', action='store_true')
    ap.add_argument('--skip-battery-check', action='store_true',
                    help='Skip SSH battery check when caller just verified battery >= 6850 mV')
    ap.add_argument('--skip-wb-init', action='store_true',
                    help='Skip initial Auto WB=1 SSH call when pick WB is auto and camera is already Auto WB=1')
    ap.add_argument('--middle-room', dest='middle_room', action='store_true', default=None,
                    help='Force middle-room 180deg doorway pre-turn (two opposite doorways)')
    ap.add_argument('--end-room', dest='middle_room', action='store_false',
                    help='Force end-room behavior (no 180deg doorway pre-turn)')
    ap.add_argument('--max-pick-attempts', type=int, default=2,
                    help='Max REAL ACT pick attempts on pan-hold slip (default: 2)')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--cap-s', type=float, default=240.0)
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    a = ap.parse_args(argv)
    if a.mode_pos and a.mode_opt and a.mode_pos != a.mode_opt:
        ap.error(f'conflicting modes: {a.mode_pos!r} vs {a.mode_opt!r}')
    mode = a.mode_pos or a.mode_opt or 'pick'
    summary = execute_act_skill(
        mode=mode,
        rig=a.rig,
        color=a.color,
        host=a.host,
        cmd_port=a.cmd_port,
        cam_port=a.cam_port,
        ssh_target=a.ssh_target,
        ssh_config=a.ssh_config,
        calibration=a.calibration,
        repo_root=a.repo_root,
        model_path=a.model,
        threads=a.threads,
        act_daemon=a.act_daemon,
        sign=a.sign,
        marker_dict=a.marker_dict,
        door_detector=a.door_detector,
        door_target_width_px=a.door_target_width_px,
        direction=a.direction,
        out_dir=a.out_dir,
        min_battery_mv=a.min_battery_mv,
        skip_far=a.skip_far,
        skip_approach=a.skip_approach,
        max_act_ticks=a.max_act_ticks,
        max_act_drive_ticks=a.max_act_drive_ticks,
        act_no_wheels=a.act_no_wheels,
        cx=a.cx,
        cy=a.cy,
        wb_temp=a.wb_temp,
        skip_hold_check=a.skip_hold_check,
        skip_battery_check=a.skip_battery_check,
        skip_wb_init=a.skip_wb_init,
        middle_room=a.middle_room,
        max_pick_attempts=a.max_pick_attempts,
        dry_run=a.dry_run,
        cap_s=a.cap_s,
    )
    print(json.dumps(summary), flush=True)
    return 0 if (summary.get('finished') and summary.get('abort_reason') is None) else 1


if __name__ == '__main__':
    sys.exit(main())
