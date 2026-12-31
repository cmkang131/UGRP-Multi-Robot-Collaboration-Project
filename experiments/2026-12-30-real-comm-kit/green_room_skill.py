#!/usr/bin/env python3
"""Unified CLI executor for all 4 green-room physical skills (ras1 / ras2 / ugrp1).

Modes:
  pick                : Stage 1 deterministic red-cube grasp (WB=3800 K) + pan-hold verify.
  pick-and-sign-place : Stage 1 pick -> Auto WB=1 -> upright carry search for ArUco DICT_4X4_50
                        sign {11,12,13} -> center & gentle approach -> floor-touch release & verify.
  pick-and-door-place : Stage 1 pick -> verify s1<=1700 -> kill -TERM remote server (STM32 PWM
                        latched closed) -> Auto WB=1 -> remote track_door_segment_v2.py
                        --place-on-door-line (spd=35, back_wall_blocked).
  door-to-pick        : Auto WB=1 doorway/sign check -> WB=3800 K -> deterministic pick
                        (--skip-far NEAR-first with automatic FAR fallback).

Mandatory hardware safety invariants:
  - ras2  (servos.4.offset_pwm = 0)    : hard cap logical/raw s4 <= 2400 in ALL poses & runtime.
  - ras1  (servos.4.offset_pwm = -100) : logical cap s4 <= 2500 (raw s4 <= 2400).
  - ugrp1 (servos.4.offset_pwm = 0)    : hard cap logical/raw s4 <= 2400 in ALL poses & runtime.
  - Battery floor >= 6850 mV (I2C glitch filter 5000..9000 mV).
  - Never call init_servos or open gripper (s1 > 1700) while carrying a cube.
  - Always restore Auto WB=1 and stop wheels in finally, and always write <out-dir>/summary.json.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np

MODES = ('pick', 'pick-and-door-place', 'pick-and-sign-place', 'door-to-pick')
COLORS = ('red', 'blue', 'yellow', 'green')
DOOR_DETECTORS = ('carpet', 'v2')
MARKER_DICTS = ('auto', 'apriltag36h11', '4x4_50')
ARUCO_DICT_MAP = {
    'apriltag36h11': cv2.aruco.DICT_APRILTAG_36h11,
    '4x4_50': cv2.aruco.DICT_4X4_50,
}
DIRECTIONS = ('left', 'right')

# Empirically calibrated HSV color profiles (OpenCV H in 0..179, S/V in 0..255).
COLOR_PROFILES: dict[str, dict[str, Any]] = {
    'red': {
        'pick_wb': 3800,
        'hue_ranges': ((0, 8), (158, 179)),
        's_min': 120,
        'v_min': 100,
        'glare_v_min': 235,
        'glare_s_min': 35,
    },
    'blue': {
        'pick_wb': 'auto',
        'hue_ranges': ((101, 116),),
        's_min': 80,
        'v_min': 105,
        'glare_v_min': 230,
        'glare_s_min': 25,
    },
    'yellow': {
        'pick_wb': 'auto',
        'hue_ranges': ((18, 36),),
        's_min': 100,
        'v_min': 110,
        'glare_v_min': 235,
        'glare_s_min': 40,
    },
    'green': {
        'pick_wb': 'auto',
        'hue_ranges': ((55, 86),),
        's_min': 95,
        'v_min': 155,
        'glare_v_min': 225,
        'glare_s_min': 25,
    },
}

REPO_ROOT_DEFAULT = os.environ.get(
    'UGRP_REPO_ROOT',
    str(Path(__file__).resolve().parents[2] if len(Path(__file__).resolve().parents) > 2 else Path.cwd()),
)
MIN_BATTERY_FLOOR_MV = 6850
BATTERY_VALID_MV = (5000, 9000)

GRIPPER_CLOSED_MAX_PULSE = 1700
GRIPPER_CLOSE_PWM = 1480
GRIPPER_OPEN_PWM = 2000
RAW_S4_HARD_CAP = 2400

DEFAULT_S3_TOUCH = 1235
DEFAULT_S5_TOUCH = 2500
DEFAULT_TARGET_CX = 304.0
DEFAULT_TARGET_CY = 386.0
DEFAULT_MAX_MISS_BACK = 2
DEFAULT_WB_TEMP = 3800
PAN_HOLD_MAX_SHIFT_PX = 45.0
DIAMOND_FLAT_ERR_DEG = 15.0
MAX_DIAMOND_ORBITS = 6
DIAMOND_ORBIT_STRAFE_PULSES = 3
DIAMOND_ORBIT_ROT_PULSES = 2
DIAMOND_ORBIT_DUR_S = 0.09
NEAR_LOCK_DX_PX = 8.0
NEAR_LOCK_DY_PX = 8.0
SIDE_WALL_PROX_Y_FRAC = 0.72
WALL_COMP_MIN_PX = 400
WALL_STALL_CONSECUTIVE_PULSES = 3
WALL_STALL_MIN_PROGRESS_PX = 4.0
WALL_STALL_MAX_STICTION_BOOST = 0.01
WALL_STALL_MAX_CUM_DIR_PULSES = 10
FRONT_WALL_Y_MAX_FRAC = 0.72
FRONT_WALL_LOWER_CENTER_FRAC = 0.35
FRONT_WALL_COMBINED_FRAC = 0.55
FRONT_WALL_SMOOTH_LAP_MAX = 40.0
FRONT_WALL_BACK_MAX_PULSES = 2
FRONT_WALL_BACK_MIN_DIFF = 2.5
BLUE_GLARE_SEED_MIN_PX = 120
BLUE_GLARE_COMP_MAX_PX = 15000
DEFAULT_SIGN_TARGET_HEIGHT_PX = 95.0
DEFAULT_DOOR_TARGET_WIDTH_PX = 340
EDGE_RECOVER_DX_PX = 80.0
EDGE_RECOVER_MAX_PULSES = 3

REMOTE_DOOR_SCRIPT_DEFAULT = '~/ugrp_door_v2/experiments/2026-11-12-green-wall/track_door_segment_v2.py'
REMOTE_RUNTIME_DEFAULT = '~/ugrp_sim2real/scripts'
REMOTE_RAS2_OPTICS_DEFAULT = '~/MasterPi/tools/red_block_20261112'
REMOTE_LENS_DEFAULTS = {
    'ras1': '~/ugrp_sim2real/configs/real_robot/ras1_lens.json',
    'ugrp1': '~/ugrp_sim2real/configs/real_robot/ugrp1_lens.json',
}

POSE_KEYS = (
    'far',
    'near',
    'pre',
    'touch',
    'mid_lift',
    'verify_closed',
    'carry_search',
    'place_pre',
    'place_touch',
    'place_release',
    'place_retract',
)


def _build_rig_preset(
    *,
    s4_offset_pwm: int,
    s4_cap: int,
    default_direction: str,
    target_cx: float,
    target_cy: float,
    stop_distance_cm: float,
    fwd_step_cm: float,
    far_s4: int,
    near_s4: int,
    pre_s4: int,
    touch_s4: int,
    mid_lift_s4: int,
    verify_s4: int,
    carry_search_s4: int,
    pan_order: list[int],
    touch_s3: int = DEFAULT_S3_TOUCH,
    touch_s5: int = DEFAULT_S5_TOUCH,
    far_stop_cy: float = 0.0,
) -> dict[str, Any]:
    return {
        's4_offset_pwm': s4_offset_pwm,
        's4_cap': s4_cap,
        'default_direction': default_direction,
        'target_cx': float(target_cx),
        'target_cy': float(target_cy),
        'far_stop_cy': float(far_stop_cy),
        'stop_distance_cm': stop_distance_cm,
        'fwd_step_cm': fwd_step_cm,
        'touch_s3': touch_s3,
        'touch_s4': touch_s4,
        'touch_s5': touch_s5,
        'mid_lift_s4': mid_lift_s4,
        'far': {'1': GRIPPER_OPEN_PWM, '3': 740, '4': far_s4, '5': 1320, '6': 1500},
        'near': {'1': GRIPPER_OPEN_PWM, '3': 500, '4': near_s4, '5': 1320, '6': 1500},
        'pre': {'1': GRIPPER_OPEN_PWM, '3': 740, '4': pre_s4, '5': 2260, '6': 1500},
        'touch': {'1': GRIPPER_OPEN_PWM, '3': touch_s3, '4': touch_s4, '5': touch_s5, '6': 1500},
        'mid_lift': {'1': GRIPPER_CLOSE_PWM, '3': 850, '4': mid_lift_s4, '5': 2180, '6': 1500},
        'verify_closed': {'1': GRIPPER_CLOSE_PWM, '3': 650, '4': verify_s4, '5': 1950, '6': 1500},
        'carry_search': {'1': GRIPPER_CLOSE_PWM, '3': 960, '4': carry_search_s4, '5': 1380, '6': 1500},
        'place_pre': {'1': GRIPPER_CLOSE_PWM, '3': 740, '4': pre_s4, '5': 2260, '6': 1500},
        'place_touch': {'1': GRIPPER_CLOSE_PWM, '3': touch_s3, '4': touch_s4, '5': touch_s5, '6': 1500},
        'place_release': {'1': GRIPPER_OPEN_PWM, '3': touch_s3, '4': touch_s4, '5': touch_s5, '6': 1500},
        'place_retract': {'1': GRIPPER_OPEN_PWM, '3': 740, '4': carry_search_s4, '5': 1500, '6': 1500},
        'pan_order': pan_order,
    }


RIG_PRESETS: dict[str, dict[str, Any]] = {
    'ras1': _build_rig_preset(
        s4_offset_pwm=-100,
        s4_cap=2500,
        default_direction='left',
        target_cx=328.0,
        target_cy=398.0,
        stop_distance_cm=28.0,
        fwd_step_cm=1.15,
        far_s4=2420,
        near_s4=2500,
        pre_s4=1820,
        touch_s4=2030,
        mid_lift_s4=2050,
        verify_s4=2100,
        carry_search_s4=2200,
        pan_order=[1500, 1750, 2000, 2250, 1250, 1000, 750],
    ),
    'ras2': _build_rig_preset(
        s4_offset_pwm=0,
        s4_cap=2400,
        default_direction='right',
        target_cx=270.0,
        target_cy=386.0,
        stop_distance_cm=28.0,
        fwd_step_cm=1.0,
        far_s4=2320,
        near_s4=2400,
        pre_s4=1720,
        touch_s3=1155,
        touch_s4=1930,
        touch_s5=2410,
        mid_lift_s4=1950,
        verify_s4=2000,
        carry_search_s4=2100,
        pan_order=[1500, 1250, 1000, 750, 1750, 2000, 2250],
    ),
    'ugrp1': _build_rig_preset(
        s4_offset_pwm=0,
        s4_cap=2400,
        default_direction='left',
        target_cx=328.0,
        target_cy=365.0,
        far_stop_cy=435.0,
        stop_distance_cm=28.0,
        fwd_step_cm=1.0,
        far_s4=2320,
        near_s4=2400,
        pre_s4=1720,
        touch_s3=1000,
        touch_s4=1930,
        touch_s5=2410,
        mid_lift_s4=1950,
        verify_s4=2000,
        carry_search_s4=2100,
        pan_order=[1500, 1750, 2000, 2250, 1250, 1000, 750],
    ),
}


def validate_rig_preset(rig: str) -> None:
    """Assert all preset poses satisfy logical s4_cap, raw s4 <= 2400, and PWM bounds."""
    preset = RIG_PRESETS[rig]
    cap = int(preset['s4_cap'])
    offset = int(preset['s4_offset_pwm'])
    if cap + offset > RAW_S4_HARD_CAP:
        raise ValueError(f'{rig}: s4_cap={cap} with offset={offset} exceeds raw cap {RAW_S4_HARD_CAP}')
    for key in POSE_KEYS:
        pose = preset[key]
        for joint, val in pose.items():
            iv = int(val)
            if not 500 <= iv <= 2500:
                raise ValueError(f'{rig}.{key} servo {joint}={iv} out of 500..2500')
        s4 = int(pose['4'])
        if s4 > cap:
            raise ValueError(f'{rig}.{key} s4={s4} exceeds s4_cap={cap}')
        if s4 + offset > RAW_S4_HARD_CAP:
            raise ValueError(f'{rig}.{key} raw s4={s4 + offset} exceeds raw cap {RAW_S4_HARD_CAP}')
    for carry_key in ('mid_lift', 'verify_closed', 'carry_search', 'place_pre', 'place_touch'):
        if int(preset[carry_key]['1']) > GRIPPER_CLOSED_MAX_PULSE:
            raise ValueError(f'{rig}.{carry_key} gripper s1={preset[carry_key]["1"]} not closed (<= {GRIPPER_CLOSED_MAX_PULSE})')


def assert_gripper_closed(pwm: dict[str, int] | dict[int, int], context: str = '') -> int:
    """Raise RuntimeError if gripper servo 1 is open (> 1700)."""
    val = pwm.get('1', pwm.get(1))
    if val is None:
        raise RuntimeError(f'missing gripper servo 1 in pose {pwm} ({context})')
    s1 = int(val)
    if s1 > GRIPPER_CLOSED_MAX_PULSE:
        raise RuntimeError(
            f'gripper s1={s1} > {GRIPPER_CLOSED_MAX_PULSE} (not closed) during {context or "carry"}'
        )
    return s1


def logical_to_raw_handoff_pose(rig: str, logical_pwm: dict[str, int]) -> dict[str, int]:
    """Convert Stage-1 logical PWM to physical STM32 PWM latched on the Pi for Stage-2 handoff."""
    preset = RIG_PRESETS[rig]
    offset = int(preset['s4_offset_pwm'])
    raw: dict[str, int] = {}
    for joint in ('1', '3', '4', '5', '6'):
        v = int(logical_pwm[joint])
        if joint == '4':
            v += offset
            if v > RAW_S4_HARD_CAP:
                raise ValueError(f'{rig} raw handoff s4={v} exceeds hard cap {RAW_S4_HARD_CAP}')
        if not 500 <= v <= 2500:
            raise ValueError(f'{rig} raw handoff servo {joint}={v} out of 500..2500')
        raw[joint] = v
    assert_gripper_closed(raw, context='stage1->stage2 handoff')
    return raw


def parse_handoff_pose_json(text: str, rig: str) -> dict[str, int]:
    """Parse and validate a latched logical PWM JSON for --skip-pick handoff."""
    raw = json.loads(text)
    if not isinstance(raw, dict):
        raise ValueError(f'--handoff-pose must be a JSON object, got {type(raw).__name__}')
    pose = {str(k): int(v) for k, v in raw.items()}
    required = {'1', '3', '4', '5', '6'}
    if set(pose) != required:
        raise ValueError(f'--handoff-pose must contain exact joints {sorted(required)}, got {sorted(pose)}')
    for joint, val in pose.items():
        if not 500 <= val <= 2500:
            raise ValueError(f'--handoff-pose servo {joint}={val} out of 500..2500')
    preset = RIG_PRESETS[rig]
    s4_cap = int(preset['s4_cap'])
    if pose['4'] > s4_cap:
        raise ValueError(f'--handoff-pose {rig} s4={pose["4"]} exceeds s4_cap={s4_cap}')
    if pose['4'] + int(preset['s4_offset_pwm']) > RAW_S4_HARD_CAP:
        raise ValueError(
            f'--handoff-pose {rig} raw s4={pose["4"] + int(preset["s4_offset_pwm"])} exceeds {RAW_S4_HARD_CAP}'
        )
    assert_gripper_closed(pose, context='skip_pick handoff_pose')
    return pose


def validate_calibration_offset(rig: str, calibration_path: str | Path) -> dict[str, Any]:
    """Verify calibration JSON servo 4 offset matches the rig preset."""
    p = Path(calibration_path)
    cfg = json.loads(p.read_text())
    expected_offset = int(RIG_PRESETS[rig]['s4_offset_pwm'])
    actual_offset = int(cfg.get('servos', {}).get('4', {}).get('offset_pwm', 0))
    if actual_offset != expected_offset:
        raise ValueError(
            f'{rig} calibration {p.name} has servos.4.offset_pwm={actual_offset}, '
            f'expected {expected_offset} for rig {rig}'
        )
    return cfg


# ---- Vision detectors -------------------------------------------------------------------------

def _color_mask_bgr(im: np.ndarray, color: str = 'red') -> np.ndarray:
    if color not in COLOR_PROFILES:
        raise ValueError(f'unsupported color={color!r}, expected one of {COLORS}')
    prof = COLOR_PROFILES[color]
    hsv = cv2.cvtColor(im, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    hue = np.zeros(h.shape, dtype=bool)
    for lo, hi in prof['hue_ranges']:
        hue |= (h >= lo) & (h <= hi)
    base = (
        hue & (((s >= prof['s_min']) & (v >= prof['v_min'])) | ((v >= prof['glare_v_min']) & (s >= prof['glare_s_min'])))
    ).astype(np.uint8)
    if color in ('red', 'blue'):
        # Recover blown-out white top-face glare (V>=220, S<=45) connected to a substantial
        # colored side-face seed (>=120 px) without letting tiny edge specks attach to wall posters.
        nb, lab_b, st_b, _ = cv2.connectedComponentsWithStats(base, 8)
        seed = np.zeros_like(base)
        for i in range(1, nb):
            if int(st_b[i, cv2.CC_STAT_AREA]) >= BLUE_GLARE_SEED_MIN_PX:
                seed[lab_b == i] = 1
        if np.any(seed):
            if color == 'blue':
                # Bridge sunlit cyan/white top faces (H=85..116, S<=115 or white S<=55, V>=205) touching blue seed.
                glare = ((v >= 205) & ((s <= 55) | ((h >= 85) & (h <= 116) & (s <= 115)))).astype(np.uint8)
                dil_k = np.ones((5, 5), np.uint8)
            else:
                glare = ((v >= 220) & (s <= 45)).astype(np.uint8)
                dil_k = np.ones((3, 3), np.uint8)
            seed_dil = cv2.dilate(seed, dil_k, iterations=1)
            n_g, lab_g, st_g, _ = cv2.connectedComponentsWithStats(glare, 8)
            filled = base.copy()
            for i in range(1, n_g):
                area = int(st_g[i, cv2.CC_STAT_AREA])
                if area <= BLUE_GLARE_COMP_MAX_PX:
                    comp = (lab_g == i)
                    if np.any(comp & (seed_dil > 0)):
                        filled[comp] = 1
            return filled
    if color == 'green':
        # Bridge thin specular top/side bevel into one unified cube blob.
        return cv2.morphologyEx(base, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    return base


def _red_mask_bgr(im: np.ndarray) -> np.ndarray:
    return _color_mask_bgr(im, color='red')


def detect_color_raw(jpeg_bytes: bytes, color: str = 'red') -> tuple[int, float, float] | None:
    """Detect colored cube in raw (unwarped) frame using glare-immune bbox center (x+w/2, y+h/2)."""
    im = cv2.imdecode(np.frombuffer(jpeg_bytes, np.uint8), cv2.IMREAD_COLOR)
    if im is None:
        return None
    h_img = im.shape[0]
    m = _color_mask_bgr(im, color=color)
    n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
    best = None
    for i in range(1, n):
        area = int(st[i, cv2.CC_STAT_AREA])
        if area < 200 or area > 65000:
            continue
        x = int(st[i, cv2.CC_STAT_LEFT])
        y = int(st[i, cv2.CC_STAT_TOP])
        w = int(st[i, cv2.CC_STAT_WIDTH])
        bh = int(st[i, cv2.CC_STAT_HEIGHT])
        if color == 'green':
            # Reject dark forest-green walls / top-edge highlights while allowing held bottom-edge cubes.
            if y <= 2 or w <= 0 or bh <= 0:
                continue
            at_bottom = (y + bh) >= (h_img - 3)
            if at_bottom:
                if area > 45000:
                    continue
            else:
                asp = w / float(bh)
                fill = area / float(w * bh)
                if area > 45000 or not (0.35 <= asp <= 2.3) or fill < 0.42:
                    continue
        if best is None or area > best[0]:
            best = (area, float(x + w / 2.0), float(y + bh / 2.0))
    return best


def detect_red_raw(jpeg_bytes: bytes) -> tuple[int, float, float] | None:
    """Backwards-compatible alias for detect_color_raw(jpeg_bytes, color='red')."""
    return detect_color_raw(jpeg_bytes, color='red')


def detect_cube_flat_err_deg(jpeg_bytes: bytes, color: str = 'red') -> float | None:
    """Compute minAreaRect flat-face angle error in [0, 45] deg on the largest colored contour.

    0 deg = flat face parallel to gripper jaws (3.0 cm span);
    45 deg = diamond orientation (4.24 cm diagonal, exceeds jaw span).
    """
    im = cv2.imdecode(np.frombuffer(jpeg_bytes, np.uint8), cv2.IMREAD_COLOR)
    if im is None:
        return None
    m = _color_mask_bgr(im, color=color)
    contours, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    largest = max(contours, key=cv2.contourArea)
    if cv2.contourArea(largest) < 200.0:
        return None
    _, _, angle = cv2.minAreaRect(largest)
    a = float(angle) % 90.0
    return round(min(a, 90.0 - a), 2)


def _green_wall_mask_bgr(im: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(im, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    # Dark forest-green walls only (V<=150), excluding bright green cube + its JPEG border halo!
    cube_green = cv2.dilate(_color_mask_bgr(im, 'green'), np.ones((9, 9), np.uint8), iterations=1)
    return (h >= 38) & (h <= 92) & (s >= 45) & (v >= 25) & (v <= 150) & (cube_green == 0)


def analyze_wall_proximity(jpeg_bytes: bytes) -> dict[str, Any]:
    """Measure green-wall proximity across left / center / right thirds of a raw frame.

    Uses bottom-most green wall y (95th percentile y / H = wall closeness) plus upper-half
    green area per third, and flags bottom-left/bottom-right proximity (> 0.72 * H).
    """
    im = cv2.imdecode(np.frombuffer(jpeg_bytes, np.uint8), cv2.IMREAD_COLOR)
    if im is None or im.size == 0:
        return {
            'left_y_max_frac': 0.0,
            'center_y_max_frac': 0.0,
            'right_y_max_frac': 0.0,
            'left_area': 0,
            'center_area': 0,
            'right_area': 0,
            'left_blocked': False,
            'right_blocked': False,
            'both_blocked': False,
        }
    h_img, w_img = im.shape[:2]
    green_raw = _green_wall_mask_bgr(im).astype(np.uint8)
    # Remove scattered dark-carpet noise specks: keep only real green wall panels (>= 400 px).
    opened = cv2.morphologyEx(green_raw, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    n_c, lab_c, st_c, _ = cv2.connectedComponentsWithStats(opened, 8)
    green = np.zeros((h_img, w_img), dtype=bool)
    for i in range(1, n_c):
        if int(st_c[i, cv2.CC_STAT_AREA]) >= WALL_COMP_MIN_PX:
            green |= (lab_c == i)
    t1 = w_img // 3
    t2 = (2 * w_img) // 3
    thirds = {
        'left': green[:, :t1],
        'center': green[:, t1:t2],
        'right': green[:, t2:],
    }
    upper_h = max(1, h_img // 2)
    info: dict[str, Any] = {}
    for name, sl in thirds.items():
        ys, _ = np.nonzero(sl)
        y_max_frac = float(np.percentile(ys, 95) / h_img) if ys.size >= 150 else 0.0
        info[f'{name}_y_max_frac'] = round(y_max_frac, 3)
        info[f'{name}_area'] = int(sl[:upper_h, :].sum())
        info[f'{name}_total_area'] = int(ys.size)
    info['left_blocked'] = info['left_y_max_frac'] > SIDE_WALL_PROX_Y_FRAC
    info['right_blocked'] = info['right_y_max_frac'] > SIDE_WALL_PROX_Y_FRAC
    info['both_blocked'] = bool(info['left_blocked'] and info['right_blocked'])
    return info


def choose_safe_orbit_direction(jpeg_bytes: bytes) -> tuple[str, str, dict[str, Any]]:
    """Choose wall-avoiding diamond orbit direction using left/center/right green-wall proximity.

    Picks the orbit side that swings the chassis toward the open room center (away from the
    closer/larger green wall), ignores sub-threshold noise (< 150 px) so open carpet never
    flips orbit direction randomly, and reports side-wall proximity flags for the stop guard.
    """
    prox = analyze_wall_proximity(jpeg_bytes)
    left_area = prox['left_area'] if prox['left_area'] >= 150 else 0
    right_area = prox['right_area'] if prox['right_area'] >= 150 else 0
    left_score = prox['left_y_max_frac'] * 1000.0 + left_area * 0.01
    right_score = prox['right_y_max_frac'] * 1000.0 + right_area * 0.01
    if prox['right_blocked'] and not prox['left_blocked']:
        return ('str_l', 'rot_r', prox)
    if prox['left_blocked'] and not prox['right_blocked']:
        return ('str_r', 'rot_l', prox)
    if right_score > left_score + 50.0:
        return ('str_l', 'rot_r', prox)
    return ('str_r', 'rot_l', prox)


def choose_open_orbit_direction(jpeg_bytes: bytes) -> tuple[str, str]:
    """Backwards-compatible wrapper returning (strafe_kind, rot_kind) away from closer green wall."""
    strafe_kind, rot_kind, _ = choose_safe_orbit_direction(jpeg_bytes)
    return (strafe_kind, rot_kind)


def analyze_front_wall_clearance(image_or_bytes: bytes | np.ndarray) -> dict[str, Any]:
    """Detect whether the robot is too close to a front wall/poster to spin or advance safely.

    Combines clean green-wall panels (`WALL_COMP_MIN_PX = 400`), AWB-shifted teal close-wall
    panels (`H in [85, 108]`, `>= 2500 px`), bright white A4 posters (`V >= 230, S <= 30`,
    below ceiling glare), smooth nose-to-wall Laplacian variance (`< 40`), and full-height
    left/right side-wall rub (`top_sky_half < 0.10` with wall frac `> 0.50`).
    """
    im = _decode_image(image_or_bytes) if not isinstance(image_or_bytes, np.ndarray) else image_or_bytes
    if im is None or im.size == 0:
        return {
            'front_blocked': False,
            'wall_frac': 0.0,
            'wall_plus_poster_frac': 0.0,
            'center_y_max_frac': 0.0,
            'lower_center_frac': 0.0,
            'top_sky': 1.0,
            'lap_full': 999.0,
            'side_wall_full_height': False,
            'poster_clipped_top': False,
        }
    h_img, w_img = im.shape[:2]
    gray = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(im, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]

    lap_full = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    top_strip = (v[:max(1, int(0.12 * h_img)), :] >= 180) & (s[:max(1, int(0.12 * h_img)), :] <= 55)
    top_sky = float(top_strip.mean())
    top_sky_l = float(top_strip[:, :w_img // 2].mean())
    top_sky_r = float(top_strip[:, w_img // 2:].mean())

    k5 = np.ones((5, 5), np.uint8)
    g1 = cv2.morphologyEx(_green_wall_mask_bgr(im).astype(np.uint8), cv2.MORPH_OPEN, k5)
    # Nose-to-wall Auto WB can shift dark green walls into teal (H=85..108, V=25..125); require huge panel >= 2500 px.
    g2_raw = ((h >= 85) & (h <= 108) & (s >= 45) & (v >= 25) & (v <= 125)).astype(np.uint8)
    g2 = cv2.morphologyEx(g2_raw, cv2.MORPH_OPEN, k5)
    wall = np.zeros((h_img, w_img), dtype=bool)
    for mask_u8, min_area in ((g1, WALL_COMP_MIN_PX), (g2, 2500)):
        n_c, lab_c, st_c, _ = cv2.connectedComponentsWithStats(mask_u8, 8)
        for i in range(1, n_c):
            if int(st_c[i, cv2.CC_STAT_AREA]) >= min_area:
                wall |= (lab_c == i)

    # White A4 poster mask (below ceiling glare y >= 0.15*H).
    pw = ((v >= 230) & (s <= 30)).astype(np.uint8)
    pw_full = cv2.morphologyEx(pw, cv2.MORPH_OPEN, k5)
    poster_clipped_top = False
    n_pf, _, st_pf, _ = cv2.connectedComponentsWithStats(pw_full, 8)
    for i in range(1, n_pf):
        y_top = int(st_pf[i, cv2.CC_STAT_TOP])
        bh = int(st_pf[i, cv2.CC_STAT_HEIGHT])
        bw = int(st_pf[i, cv2.CC_STAT_WIDTH])
        area = int(st_pf[i, cv2.CC_STAT_AREA])
        if y_top <= 3 and (y_top + bh) >= int(0.45 * h_img) and bw < int(0.75 * w_img) and area >= 2000:
            poster_clipped_top = True
            break

    pw_body = pw.copy()
    pw_body[:int(0.15 * h_img), :] = 0
    pw_body = cv2.morphologyEx(pw_body, cv2.MORPH_OPEN, k5)
    poster = np.zeros((h_img, w_img), dtype=bool)
    n_p, lab_p, st_p, _ = cv2.connectedComponentsWithStats(pw_body, 8)
    for i in range(1, n_p):
        if int(st_p[i, cv2.CC_STAT_AREA]) >= WALL_COMP_MIN_PX:
            poster |= (lab_p == i)

    combined = wall | poster
    cband = combined[:, int(0.25 * w_img):int(0.75 * w_img)]
    ys, _ = np.nonzero(cband)
    center_y_max_frac = float(np.percentile(ys, 95) / h_img) if ys.size >= WALL_COMP_MIN_PX else 0.0
    lower_center_frac = float(combined[int(FRONT_WALL_Y_MAX_FRAC * h_img):, int(0.20 * w_img):int(0.80 * w_img)].mean())
    wall_frac = float(wall.mean())
    wall_plus_poster_frac = float(combined.mean())

    wall_left_frac = float(wall[:, :w_img // 2].mean())
    wall_right_frac = float(wall[:, w_img // 2:].mean())
    side_wall_full_height = bool(
        (top_sky_l < 0.10 and wall_left_frac > 0.50)
        or (top_sky_r < 0.10 and wall_right_frac > 0.50)
    )

    front_blocked = bool(
        (wall_plus_poster_frac > FRONT_WALL_COMBINED_FRAC)
        or (
            center_y_max_frac > FRONT_WALL_Y_MAX_FRAC
            and lower_center_frac > FRONT_WALL_LOWER_CENTER_FRAC
            and wall_plus_poster_frac > 0.45
        )
        or (lap_full < FRONT_WALL_SMOOTH_LAP_MAX and top_sky < 0.25)
        or side_wall_full_height
    )
    return {
        'front_blocked': front_blocked,
        'wall_frac': round(wall_frac, 3),
        'wall_plus_poster_frac': round(wall_plus_poster_frac, 3),
        'center_y_max_frac': round(center_y_max_frac, 3),
        'lower_center_frac': round(lower_center_frac, 3),
        'top_sky': round(top_sky, 3),
        'lap_full': round(lap_full, 1),
        'side_wall_full_height': side_wall_full_height,
        'poster_clipped_top': poster_clipped_top,
    }


def _frame_gray_mean_diff(jpeg_a: bytes, jpeg_b: bytes) -> float:
    """Return mean absolute grayscale difference between two JPEG frames (for rear-wall stall checks)."""
    im_a = cv2.imdecode(np.frombuffer(jpeg_a, np.uint8), cv2.IMREAD_GRAYSCALE)
    im_b = cv2.imdecode(np.frombuffer(jpeg_b, np.uint8), cv2.IMREAD_GRAYSCALE)
    if im_a is None or im_b is None or im_a.shape != im_b.shape:
        return 999.0
    return float(np.mean(np.abs(im_a.astype(np.float32) - im_b.astype(np.float32))))


class WallContactStallError(RuntimeError):
    """Raised when consecutive pulses fail to move the robot due to physical wall contact."""


class WallContactStallTracker:
    """Detects physical wall contact when consecutive same-direction pulses yield < 4 px net progress.

    Shared by `NEAR_ALIGN` (`green_room_skill.py`) and `ACT_APPROACH` (`act_3color_pick.py`) so the
    chassis NEVER hammers a wall repeatedly.
    """

    def __init__(
        self,
        *,
        consec_limit: int = WALL_STALL_CONSECUTIVE_PULSES,
        min_progress_px: float = WALL_STALL_MIN_PROGRESS_PX,
        max_cum_dir_pulses: int = WALL_STALL_MAX_CUM_DIR_PULSES,
    ):
        self.consec_limit = int(consec_limit)
        self.min_progress_px = float(min_progress_px)
        self.max_cum_dir_pulses = int(max_cum_dir_pulses)
        self.last_dir: str | None = None
        self.consec_dir_count: int = 0
        self.pos_window: list[tuple[float, float]] = []
        self.blocked_dirs: set[str] = set()
        self.dir_counts: dict[str, int] = {}

    def reset_streak(self) -> None:
        self.last_dir = None
        self.consec_dir_count = 0
        self.pos_window = []

    def record_before_pulse(self, direction: str, cx: float, cy: float) -> None:
        if direction != self.last_dir:
            self.last_dir = direction
            self.consec_dir_count = 1
            self.pos_window = [(float(cx), float(cy))]
        else:
            self.consec_dir_count += 1
            if not self.pos_window:
                self.pos_window = [(float(cx), float(cy))]
        self.dir_counts[direction] = self.dir_counts.get(direction, 0) + 1

    def check_after_pulse(self, cx: float, cy: float) -> tuple[bool, float, str | None]:
        """Evaluate rolling-window net progress along the active direction's axis."""
        if self.last_dir is None or not self.pos_window:
            return (False, 0.0, None)
        self.pos_window.append((float(cx), float(cy)))
        if len(self.pos_window) > self.consec_limit + 1:
            self.pos_window = self.pos_window[-(self.consec_limit + 1):]
        ref_cx, ref_cy = self.pos_window[0]
        if self.last_dir in ('fwd', 'back'):
            net_prog = abs(float(cy) - ref_cy)
        else:
            net_prog = abs(float(cx) - ref_cx)
        if len(self.pos_window) >= self.consec_limit + 1 and net_prog < self.min_progress_px:
            stalled_dir = self.last_dir
            self.blocked_dirs.add(stalled_dir)
            self.reset_streak()
            return (True, round(net_prog, 2), stalled_dir)
        if (
            self.last_dir in ('str_l', 'str_r', 'back')
            and self.dir_counts.get(self.last_dir, 0) >= self.max_cum_dir_pulses
            and net_prog < self.min_progress_px * 2.0
        ):
            stalled_dir = self.last_dir
            self.blocked_dirs.add(stalled_dir)
            self.reset_streak()
            return (True, round(net_prog, 2), stalled_dir)
        return (False, round(net_prog, 2), None)


def detect_carpet_doorway_gap(
    jpeg_bytes: bytes,
    *,
    min_width_px: int = 90,
) -> dict[str, Any] | None:
    """Detect a green-wall doorway opening on dark grey carpet while rejecting white A4 posters.

    Primary pass: finds a wide vertical gap (width >= min_width_px) bounded on BOTH left and right
    by dark-green walls (H in [38, 92], S >= 45, V >= 25) where the lower strip (0.65H..0.95H) is
    continuous non-green, non-A4-paper grey carpet.

    Fallback pass (when the opposite room's green wall is visible through the doorway in carry_wall
    pose): detects a wide upper-wall green-top step-down valley (>= 30 px lower than BOTH taller
    foreground green jambs on left and right), while still rejecting solid walls with A4 posters.
    """
    im = cv2.imdecode(np.frombuffer(jpeg_bytes, np.uint8), cv2.IMREAD_COLOR)
    if im is None or im.size == 0:
        return None
    h_img, w_img = im.shape[:2]
    hsv = cv2.cvtColor(im, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    green = _green_wall_mask_bgr(im)
    paper_white = (v >= 230) & (s <= 30)

    # Primary pass: foreground green wall columns with uninterrupted carpet gap between them.
    wall_col = (
        (green[int(0.15 * h_img):int(0.75 * h_img), :].mean(axis=0) >= 0.22)
        | (green[int(0.20 * h_img):int(0.45 * h_img), :].mean(axis=0) >= 0.45)
    )
    wall_u8 = wall_col.astype(np.uint8).reshape(1, -1)
    wall_u8 = cv2.morphologyEx(wall_u8, cv2.MORPH_CLOSE, np.ones((1, 7), np.uint8))
    wall_col = wall_u8.reshape(-1) > 0

    gaps: list[dict[str, Any]] = []
    x = 0
    while x < w_img:
        if wall_col[x]:
            x += 1
            continue
        x0 = x
        while x < w_img and not wall_col[x]:
            x += 1
        x1 = x
        width = x1 - x0
        left_wall_px = int(wall_col[:x0].sum())
        right_wall_px = int(wall_col[x1:].sum())
        if width < int(min_width_px) or left_wall_px < 15 or right_wall_px < 15:
            continue
        bot_g = green[int(0.65 * h_img):int(0.95 * h_img), x0:x1]
        bot_w = paper_white[int(0.65 * h_img):int(0.95 * h_img), x0:x1]
        carpet_frac = float((~bot_g & ~bot_w).mean())
        mid_paper_frac = float(paper_white[int(0.35 * h_img):int(0.75 * h_img), x0:x1].mean())
        if carpet_frac < 0.70 or mid_paper_frac > 0.45:
            continue
        cx = (x0 + x1) / 2.0
        gaps.append({
            'method': 'carpet_gap',
            'x0': int(x0),
            'x1': int(x1),
            'cx': round(cx, 1),
            'width_px': int(width),
            'dx_px': round(cx - w_img / 2.0, 1),
            'carpet_frac': round(carpet_frac, 3),
            'mid_paper_frac': round(mid_paper_frac, 3),
        })
    if gaps:
        return max(gaps, key=lambda g: g['width_px'])

    # Fallback pass: upper-wall green-top step-down (opposite room's green wall visible through doorway).
    green_vert = cv2.blur(green.astype(np.float32), (1, 13)) >= 0.55
    top_y = np.full(w_img, h_img, dtype=np.float32)
    for col in range(w_img):
        ys = np.nonzero(green_vert[:, col])[0]
        if ys.size:
            top_y[col] = float(ys[0])
    padded = np.pad(top_y, (4, 4), mode='edge')
    top_s = np.array([np.median(padded[i:i + 9]) for i in range(w_img)], dtype=np.float32)

    span = 6
    margin = 25
    down_edges = [
        i for i in range(margin, w_img - int(min_width_px) - margin)
        if (top_s[i + span] - top_s[i - span]) >= 35.0
    ]
    up_edges = [
        i for i in range(margin + int(min_width_px), w_img - margin)
        if (top_s[i - span] - top_s[i + span]) >= 35.0
    ]

    def _cluster_peaks(idxs: list[int], sign: int) -> list[int]:
        if not idxs:
            return []
        out: list[int] = []
        grp = [idxs[0]]
        for k in idxs[1:]:
            if k - grp[-1] <= 12:
                grp.append(k)
            else:
                out.append(max(grp, key=lambda c: sign * (top_s[c + span] - top_s[c - span])))
                grp = [k]
        out.append(max(grp, key=lambda c: sign * (top_s[c + span] - top_s[c - span])))
        return out

    downs = _cluster_peaks(down_edges, +1)
    ups = _cluster_peaks(up_edges, -1)
    best_step: dict[str, Any] | None = None
    for x0 in downs:
        for x1 in ups:
            width = x1 - x0
            if width < int(min_width_px):
                continue
            ly = float(np.median(top_s[max(0, x0 - 30):max(1, x0 - 4)]))
            ry = float(np.median(top_s[min(w_img - 1, x1 + 4):min(w_img, x1 + 30)]))
            if ly >= 0.42 * h_img or ry >= 0.42 * h_img or abs(ly - ry) > 85.0:
                continue
            valley = top_s[x0 + 8:x1 - 8]
            if valley.size < 20:
                continue
            v_low = float(np.percentile(valley, 20))
            step_drop = v_low - max(ly, ry)
            if step_drop < 30.0:
                continue
            mid_paper_frac = float(paper_white[int(0.35 * h_img):int(0.75 * h_img), x0:x1].mean())
            if mid_paper_frac > 0.45:
                continue
            cx = (x0 + x1) / 2.0
            cand = {
                'method': 'upper_wall_step_down',
                'x0': int(x0),
                'x1': int(x1),
                'cx': round(cx, 1),
                'width_px': int(width),
                'dx_px': round(cx - w_img / 2.0, 1),
                'step_drop_px': round(step_drop, 1),
                'left_top_y': round(ly, 1),
                'right_top_y': round(ry, 1),
            }
            if best_step is None or cand['width_px'] > best_step['width_px']:
                best_step = cand
    return best_step


def detect_warped(
    adapter: Any,
    jpeg_bytes: bytes,
    color: str = 'red',
) -> tuple[tuple[int, float, float] | None, bytes]:
    """Detect colored cube in warped frame using glare-immune bounding-box center (x+w/2, y+h/2)."""
    warped = adapter.transform_frame(jpeg_bytes)
    return detect_color_raw(warped, color=color), warped


def _detect_shadowed_held_green_raw(jpeg_bytes: bytes) -> tuple[int, float, float] | None:
    """Bottom-edge shadowed held-green fallback for `verify_pan_hold` ONLY.

    A green cube rigidly gripped at the bottom edge (y >= 0.80*H, touching bottom edge)
    can fall into wrist-camera shadow (V ~ 110..145, just below `v_min=155`) while keeping
    vivid green chroma (H in [72, 86], S >= 160). Requiring the component to start strictly
    below `y0 = int(0.80 * H)` (`y > y0`) rejects green walls extending down from above.
    """
    arr = np.frombuffer(jpeg_bytes, dtype=np.uint8)
    im = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if im is None:
        return None
    h_img, _w_img = im.shape[:2]
    y0 = int(0.80 * h_img)
    roi = im[y0:, :]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    mask = ((h >= 72) & (h <= 86) & (s >= 160) & (v >= 95)).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    best: tuple[int, float, float] | None = None
    for i in range(1, n):
        area = int(stats[i, cv2.CC_STAT_AREA])
        x = int(stats[i, cv2.CC_STAT_LEFT])
        y = int(stats[i, cv2.CC_STAT_TOP]) + y0
        bw = int(stats[i, cv2.CC_STAT_WIDTH])
        bh = int(stats[i, cv2.CC_STAT_HEIGHT])
        if area < 400 or area > 45000:
            continue
        if y <= y0 or (y + bh) < h_img - 3:
            continue
        cand = (area, x + bw / 2.0, y + bh / 2.0)
        if best is None or cand[0] > best[0]:
            best = cand
    return best


def verify_pan_hold(
    frame_1250: bytes,
    frame_1500: bytes,
    *,
    max_shift_px: float = PAN_HOLD_MAX_SHIFT_PX,
    color: str = 'red',
) -> tuple[bool, dict[str, Any]]:
    """Verify cube is rigidly held in gripper across pan=1250 -> pan=1500.

    Uses raw (unwarped) frames because a held cube sits near the bottom edge of the camera
    (y ~ 450..470), which perspective warp can crop out. A held cube moves with the camera
    (shift < 45 px); a floor cube shifts > 60 px (typically ~200 px) or disappears.
    """
    b1250 = detect_color_raw(frame_1250, color=color)
    b1500 = detect_color_raw(frame_1500, color=color)
    shadow_fallback = False
    if color == 'green':
        if b1250 is None:
            b1250 = _detect_shadowed_held_green_raw(frame_1250)
            shadow_fallback = shadow_fallback or (b1250 is not None)
        if b1500 is None:
            b1500 = _detect_shadowed_held_green_raw(frame_1500)
            shadow_fallback = shadow_fallback or (b1500 is not None)
    info: dict[str, Any] = {
        'ok': False,
        'color': color,
        'blob_1250': list(b1250) if b1250 is not None else None,
        'blob_1500': list(b1500) if b1500 is not None else None,
        'shift_px': None,
        'max_shift_px': float(max_shift_px),
        'shadow_fallback': shadow_fallback,
    }
    if b1250 is None or b1500 is None:
        info['reason'] = 'cube_missing_in_pan_verify'
        return False, info
    shift = math.hypot(b1500[1] - b1250[1], b1500[2] - b1250[2])
    info['shift_px'] = round(shift, 2)
    ok = shift < float(max_shift_px)
    info['ok'] = ok
    if not ok:
        info['reason'] = f'cube_shifted_{shift:.1f}px_on_pan'
    return ok, info


def _decode_image(image_or_bytes: bytes | np.ndarray | str | Path) -> np.ndarray:
    if isinstance(image_or_bytes, np.ndarray):
        return image_or_bytes
    if isinstance(image_or_bytes, (bytes, bytearray, memoryview)):
        arr = np.frombuffer(image_or_bytes, np.uint8)
        im = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if im is None:
            raise ValueError('failed to decode image bytes for ArUco detection')
        return im
    im = cv2.imread(str(image_or_bytes), cv2.IMREAD_COLOR)
    if im is None:
        raise ValueError(f'failed to read image file: {image_or_bytes}')
    return im


def detect_aruco_markers(
    image_or_bytes: bytes | np.ndarray | str | Path,
    marker_dict: str = 'auto',
) -> list[dict[str, Any]]:
    """Detect ArUco/AprilTag markers using apriltag36h11, 4x4_50, or auto (both)."""
    if marker_dict not in MARKER_DICTS:
        raise ValueError(f'unsupported marker_dict={marker_dict!r}, expected one of {MARKER_DICTS}')
    im = _decode_image(image_or_bytes)
    gray = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY) if im.ndim == 3 else im
    aruco = cv2.aruco
    dict_names = ('apriltag36h11', '4x4_50') if marker_dict == 'auto' else (marker_dict,)
    found: list[dict[str, Any]] = []
    for dict_name in dict_names:
        dictionary = aruco.getPredefinedDictionary(ARUCO_DICT_MAP[dict_name])
        if hasattr(aruco, 'ArucoDetector'):
            params = aruco.DetectorParameters()
            detector = aruco.ArucoDetector(dictionary, params)
            corners_list, ids, _ = detector.detectMarkers(gray)
        else:
            params = aruco.DetectorParameters_create()
            corners_list, ids, _ = aruco.detectMarkers(gray, dictionary, parameters=params)
        if ids is None or len(ids) == 0:
            continue
        for corners, mid in zip(corners_list, ids.flatten()):
            pts = np.asarray(corners, dtype=np.float32).reshape(-1, 2)
            cx = float(pts[:, 0].mean())
            cy = float(pts[:, 1].mean())
            width_px = float(pts[:, 0].max() - pts[:, 0].min())
            height_px = float(pts[:, 1].max() - pts[:, 1].min())
            area_px = float(abs(cv2.contourArea(pts)))
            found.append({
                'id': int(mid),
                'marker_dict': dict_name,
                'cx': cx,
                'cy': cy,
                'width_px': width_px,
                'height_px': height_px,
                'area_px': area_px,
                'img_w': int(gray.shape[1]),
                'img_h': int(gray.shape[0]),
                'corners': pts.tolist(),
            })
    return found


def detect_aruco_sign(
    image_or_bytes: bytes | np.ndarray | str | Path,
    sign_id: int,
    marker_dict: str = 'auto',
) -> dict[str, Any] | None:
    """Detect a specific ArUco/AprilTag sign ID; returns largest matching marker or None."""
    matches = [
        m for m in detect_aruco_markers(image_or_bytes, marker_dict=marker_dict)
        if m['id'] == int(sign_id)
    ]
    if not matches:
        return None
    return max(matches, key=lambda m: (m['area_px'], m['height_px']))


# ---- SSH helpers ------------------------------------------------------------------------------

def _ssh_cmd(ssh_target: str, ssh_config: str | None, remote_cmd: str) -> list[str]:
    cmd = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8']
    if ssh_config:
        cmd.extend(['-F', str(ssh_config)])
    cmd.extend([ssh_target, remote_cmd])
    return cmd


def check_battery_ssh(ssh_target: str, ssh_config: str | None, min_mv: int) -> int:
    """Read battery voltage via SSH with 5000..9000 mV I2C glitch filter and floor >= 6850 mV."""
    effective_min = max(MIN_BATTERY_FLOOR_MV, int(min_mv))
    remote = (
        'python3 -c "import os,sys,time; sys.path.insert(0, os.path.expanduser(\\"~/ugrp_sim2real/scripts\\")); '
        'import masterpi_control as mc; vals=[]\n'
        'for _ in range(6):\n'
        '    try:\n'
        '        v = mc.probe_hardware().get(\\"battery_mv\\")\n'
        '        if isinstance(v, (int, float)) and 5000 <= v <= 9000: vals.append(int(v))\n'
        '    except Exception:\n'
        '        pass\n'
        '    time.sleep(0.1)\n'
        'print(vals)"'
    )
    out = subprocess.run(_ssh_cmd(ssh_target, ssh_config, remote), capture_output=True, text=True, timeout=25)
    line = out.stdout.strip().splitlines()[-1] if out.stdout.strip() else ''
    raw = json.loads(line) if line.startswith('[') else []
    vals = [
        int(v) for v in raw
        if isinstance(v, (int, float)) and BATTERY_VALID_MV[0] <= v <= BATTERY_VALID_MV[1]
    ]
    if not vals:
        raise RuntimeError(f'battery read failed: stdout={out.stdout!r} stderr={out.stderr!r}')
    mv = min(vals)
    print(f'[BATTERY] {mv} mV (min {effective_min} mV)', flush=True)
    if mv < effective_min:
        raise RuntimeError(f'battery {mv} mV < {effective_min} mV cutoff!')
    return mv


def set_wb_ssh(ssh_target: str, ssh_config: str | None, mode: str | int) -> str:
    """Switch camera white balance via v4l2-ctl over SSH ('auto' or Kelvin int e.g. 3800)."""
    if mode == 'auto':
        remote = 'v4l2-ctl -d /dev/video0 -c white_balance_automatic=1 -c auto_exposure=3'
    else:
        remote = (
            f'v4l2-ctl -d /dev/video0 -c white_balance_automatic=0 '
            f'-c white_balance_temperature={int(mode)} -c auto_exposure=3'
        )
    res = subprocess.run(_ssh_cmd(ssh_target, ssh_config, remote), capture_output=True, text=True, timeout=10)
    if res.returncode != 0:
        raise RuntimeError(f'v4l2-ctl WB={mode} failed (rc={res.returncode}): {res.stderr.strip()}')
    status_proc = subprocess.run(
        _ssh_cmd(
            ssh_target,
            ssh_config,
            'v4l2-ctl -d /dev/video0 -C white_balance_automatic,white_balance_temperature,auto_exposure',
        ),
        capture_output=True,
        text=True,
        timeout=10,
    )
    status = status_proc.stdout.strip().replace('\n', ' | ')
    print(f'[WB {mode}] {status}', flush=True)
    return status


def stop_remote_server_keep_latch_ssh(ssh_target: str, ssh_config: str | None) -> None:
    """Send SIGTERM to remote masterpi_robot_server.py so STM32 keeps closed-gripper PWM latched."""
    remote = 'pkill -TERM -f masterpi_robot_server.py || true; sleep 1'
    subprocess.run(_ssh_cmd(ssh_target, ssh_config, remote), capture_output=True, text=True, timeout=15)


def build_remote_door_place_cmd(
    *,
    rig: str,
    direction: str,
    handoff_pose: dict[str, int],
    min_battery_mv: int,
    remote_door_script: str = REMOTE_DOOR_SCRIPT_DEFAULT,
    remote_runtime: str = REMOTE_RUNTIME_DEFAULT,
    remote_ras2_optics: str = REMOTE_RAS2_OPTICS_DEFAULT,
    remote_lens: str | None = None,
    stop_distance_cm: float | None = None,
    fwd_step_cm: float | None = None,
    remote_out_dir: str | None = None,
) -> str:
    """Build remote shell command for track_door_segment_v2.py --place-on-door-line."""
    assert_gripper_closed(handoff_pose, context='remote door place handoff')
    if int(handoff_pose['4']) > RAW_S4_HARD_CAP:
        raise ValueError(f'raw handoff s4={handoff_pose["4"]} > {RAW_S4_HARD_CAP}')
    preset = RIG_PRESETS[rig]
    stop_cm = float(preset['stop_distance_cm'] if stop_distance_cm is None else stop_distance_cm)
    step_cm = float(preset['fwd_step_cm'] if fwd_step_cm is None else fwd_step_cm)
    out_dir = remote_out_dir or f'~/ugrp_door_v2/run_place_{rig}_{time.strftime("%Y%m%dT%H%M%S")}'
    pose_json = json.dumps(handoff_pose, separators=(',', ':'))

    parts = [
        'python3',
        remote_door_script,
        out_dir,
        '--rig', rig,
        '--runtime', remote_runtime,
    ]
    if rig in ('ras1', 'ras2'):
        parts.extend(['--ras2-optics', remote_ras2_optics])
    if rig in ('ras1', 'ugrp1'):
        lens_path = remote_lens or REMOTE_LENS_DEFAULTS[rig]
        parts.extend(['--lens', lens_path])
    parts.extend([
        '--direction', direction,
        '--stop-distance-cm', f'{stop_cm:.1f}',
        '--fwd-step-cm', f'{step_cm:.2f}',
        '--handoff-pose', shlex.quote(pose_json),
        '--min-battery-mv', str(max(MIN_BATTERY_FLOOR_MV, int(min_battery_mv))),
        '--prepare-camera',
        '--move',
        '--place-on-door-line',
    ])
    return ' '.join(parts)


def run_remote_door_place_ssh(
    ssh_target: str,
    ssh_config: str | None,
    remote_cmd: str,
    timeout_s: float,
) -> tuple[int, str, str]:
    proc = subprocess.run(
        _ssh_cmd(ssh_target, ssh_config, remote_cmd),
        capture_output=True,
        text=True,
        timeout=max(30, int(timeout_s)),
    )
    return proc.returncode, proc.stdout, proc.stderr


# ---- RobotSession with runtime s4 cap + carry gripper guard -----------------------------------

class RobotSession:
    """Safe wrapper over RobotLink + CameraLink enforcing s4 caps, carry lock, and wall-time cap."""

    def __init__(
        self,
        host: str,
        cmd_port: int,
        cam_port: int,
        init_pwm: dict[str, int],
        s4_cap: int,
        do_init: bool,
        out_dir: Path,
        *,
        cap_s: float = 240.0,
        link: Any = None,
        cam: Any = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ):
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.s4_cap = int(s4_cap)
        self._sleep = sleep_fn
        self._cap_s = float(cap_s)
        self._deadline = time.monotonic() + self._cap_s
        self.carrying = False
        self._closed = False
        self.init_servos_calls = 0

        if link is None or cam is None:
            from real_robot.camera import CameraLink
            from real_robot.server import RobotLink
            if link is None:
                link = RobotLink(host, cmd_port)
                link.seq = int(time.time() * 100) % 1_000_000_000
            if cam is None:
                cam = CameraLink(host, cam_port)
        self.link = link
        self.cam = cam

        self.pwm = {str(k): int(v) for k, v in init_pwm.items()}
        self._validate_pwm_dict(self.pwm, context='init')

        if do_init:
            self.init_servos_calls += 1
            res = self.link.init_servos(dict(self.pwm), 1.5)
            print('init', res, flush=True)
            self._sleep(1.65)

    def _validate_pwm_dict(self, target: dict[str, int], *, context: str) -> None:
        for k, v in target.items():
            iv = int(v)
            if not 500 <= iv <= 2500:
                raise ValueError(f'servo {k}={iv} out of 500..2500 ({context})')
        if '4' in target and int(target['4']) > self.s4_cap:
            raise ValueError(f'servo 4 cap {self.s4_cap} exceeded in {context}: {target["4"]}')
        if self.carrying and '1' in target and int(target['1']) > GRIPPER_CLOSED_MAX_PULSE:
            raise RuntimeError(
                f'refused gripper open s1={target["1"]} > {GRIPPER_CLOSED_MAX_PULSE} while carrying ({context})'
            )

    def check_deadline(self) -> None:
        if time.monotonic() > self._deadline:
            raise TimeoutError(f'wall-time cap {self._cap_s:.1f}s exceeded')

    def lock_gripper_for_carry(self) -> None:
        assert_gripper_closed(self.pwm, context='lock_gripper_for_carry')
        self.carrying = True

    def arm_release(self) -> None:
        self.carrying = False

    def _row(self, wheels=(0.0, 0.0, 0.0, 0.0), dur: float = 0.0) -> dict[str, Any]:
        self._validate_pwm_dict(self.pwm, context='send_row')
        return {
            't': time.monotonic(),
            'wheels': list(wheels),
            'duration_s': [dur if w else 0.0 for w in wheels],
            'pwm': dict(self.pwm),
        }

    def smooth_to(
        self,
        target: dict[str, int],
        max_step: int = 180,
        pause: float = 0.16,
        settle: float = 0.20,
    ) -> None:
        self.check_deadline()
        norm = {str(k): int(v) for k, v in target.items()}
        self._validate_pwm_dict(norm, context='smooth_to')
        moved = False
        while True:
            self.check_deadline()
            done = True
            for k, v in norm.items():
                d = v - self.pwm[k]
                if d:
                    done = False
                    moved = True
                    self.pwm[k] += max(-max_step, min(max_step, d))
            if done:
                break
            res = self.link.send(self._row())
            assert res['status'] == 'applied', res
            self._sleep(pause)
        if moved and settle > 0:
            self._sleep(settle)

    def pulse(self, kind: str, n: int = 1, speed: float = 0.35, dur: float = 0.09, gap: float = 0.08) -> None:
        self.check_deadline()
        s = float(speed)
        w = {
            'fwd': (s, s, s, s),
            'back': (-s, -s, -s, -s),
            'rot_r': (s, -s, s, -s),
            'rot_l': (-s, s, -s, s),
            'str_r': (s, -s, -s, s),
            'str_l': (-s, s, s, -s),
        }[kind]
        if not (0.03 <= dur <= 0.15 and 0.33 <= s <= 0.40):
            raise ValueError(f'unsafe pulse speed={s} dur={dur}')
        for _ in range(n):
            self.check_deadline()
            res = self.link.send(self._row(w, dur))
            assert res['status'] == 'applied', res
            self._sleep(dur + gap)
        self.link.stop('pulse end')
        self._sleep(0.08)

    def frame(self, name: str | None = None, wait: float = 0.20, *, flush: bool = False) -> bytes:
        self.check_deadline()
        if wait > 0:
            self._sleep(wait)
        t0 = time.monotonic()
        while True:
            self.check_deadline()
            f = self.cam.newest()
            if f and f[0]['t_arrival_laptop'] > t0:
                break
            self._sleep(0.03)
        # On live cameras, optionally discard 1 post-motion JPEG and wait for the next fresh one
        # to eliminate stale-frame double-firing without long blind sleeps.
        if flush and (f[0]['t_arrival_laptop'] - time.monotonic()) < 1.0:
            t1 = f[0]['t_arrival_laptop']
            deadline_flush = time.monotonic() + 0.35
            while time.monotonic() < deadline_flush:
                self.check_deadline()
                f2 = self.cam.newest()
                if f2 and f2[0]['t_arrival_laptop'] > t1:
                    f = f2
                    break
                self._sleep(0.03)
        if name:
            (self.out_dir / name).write_bytes(f[1])
        return f[1]

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            print('stop', self.link.stop('script end'), flush=True)
        finally:
            self.link.close()
            self.cam.close()


# ---- Skill stages -----------------------------------------------------------------------------

def _run_far_search_and_approach(
    session: RobotSession,
    adapter: Any,
    preset: dict[str, Any],
    rig: str,
    *,
    color: str = 'red',
) -> None:
    """FAR pan scan (warped + raw fallback + 360 chassis search) -> rotate to center -> approach -> NEAR."""
    def _detect_far(raw_jpg: bytes) -> tuple[tuple[int, float, float] | None, bool]:
        bw, _ = detect_warped(adapter, raw_jpg, color=color)
        if bw is not None:
            return bw, False
        br = detect_color_raw(raw_jpg, color=color)
        if br is not None:
            return br, True
        return None, False

    found_pan = None
    for pan in preset['pan_order']:
        session.smooth_to({'6': pan}, max_step=250, pause=0.14, settle=0.15)
        raw_p = session.frame(wait=0.18, flush=True)
        b, is_raw = _detect_far(raw_p)
        print(f'[FAR_SEARCH] color={color} pan={pan} blob={b} raw_fallback={is_raw}', flush=True)
        if b is not None:
            found_pan = pan
            break
    session.smooth_to({'6': 1500}, max_step=250, pause=0.14, settle=0.20)
    if found_pan is None:
        # Re-check pan=1500 in FAR after sweep (catches a cube placed/settled during scan).
        b_recheck, is_raw_rc = _detect_far(session.frame(wait=0.22, flush=True))
        print(f'[FAR_RECHECK_1500] color={color} blob={b_recheck} raw_fallback={is_raw_rc}', flush=True)
        if b_recheck is not None:
            found_pan = 1500
    if found_pan is None:
        # Probe NEAR once in case the cube is sitting right under the robot's nose (< 15 cm, below FAR FOV).
        session.smooth_to(preset['near'], max_step=180, pause=0.16, settle=0.35)
        b_near, is_raw_n = _detect_far(session.frame(wait=0.45, flush=True))
        print(f'[FAR_NOSE_PROBE] color={color} blob={b_near} raw_fallback={is_raw_n}', flush=True)
        if b_near is not None:
            return
        # Return to FAR and run a wall-guarded 360-deg chassis rotation search so a cube behind the robot is found.
        session.smooth_to(preset['far'], max_step=180, pause=0.16, settle=0.25)
        for spin in range(18):
            raw_s = session.frame(wait=0.16, flush=True)
            b_spin, is_raw_s = _detect_far(raw_s)
            print(f'[FAR_SPIN360] spin={spin} color={color} blob={b_spin} raw_fallback={is_raw_s}', flush=True)
            if b_spin is not None:
                found_pan = 1500
                break
            if analyze_front_wall_clearance(raw_s).get('front_blocked'):
                session.pulse('back', n=1, speed=0.35, dur=0.07, gap=0.08)
            else:
                session.pulse('rot_l', n=1, speed=0.40, dur=0.12, gap=0.08)
    if found_pan is None:
        session.frame('far_not_found.jpg', wait=0.20)
        raise RuntimeError(f'{color} cube not found in {rig} FAR pan/360 scan')

    if found_pan != 1500:
        rot_kind = 'rot_r' if found_pan < 1500 else 'rot_l'
        for i in range(22):
            raw_r = session.frame(wait=0.14, flush=True)
            b, is_raw = _detect_far(raw_r)
            print(f'[FAR_ROT] i={i} kind={rot_kind} blob={b} raw_fallback={is_raw}', flush=True)
            if b is not None and 220 <= b[1] <= 420:
                break
            if b is None and analyze_front_wall_clearance(raw_r).get('front_blocked'):
                session.pulse('back', n=1, speed=0.35, dur=0.07, gap=0.08)
            else:
                session.pulse(rot_kind, n=1 if b is not None else 2, speed=0.40, dur=0.10, gap=0.08)

    far_stop_cy = float(preset.get('far_stop_cy', 0.0))
    for i in range(32):
        raw_f = session.frame(wait=0.14, flush=True)
        b, is_raw = _detect_far(raw_f)
        print(f'[FAR_FWD] i={i} blob={b} raw_fallback={is_raw}', flush=True)
        if b is None:
            print('[FAR_FWD] lost at bottom (close!), switching to NEAR', flush=True)
            break
        area, cx, cy = b
        if is_raw and cy >= 420.0 and 220 <= cx <= 420:
            print('[FAR_FWD] raw cube already close at bottom -> NEAR!', flush=True)
            break
        if (not is_raw) and area >= 5000 and cy >= far_stop_cy:
            print('[FAR_FWD] close enough for NEAR!', flush=True)
            break
        if cx < 245:
            session.pulse('rot_l', n=1, speed=0.40, dur=0.07, gap=0.08)
        elif cx > 375:
            session.pulse('rot_r', n=1, speed=0.40, dur=0.07, gap=0.08)
        elif area < 2500:
            session.pulse('fwd', n=1, speed=0.40, dur=0.14, gap=0.08)
        else:
            session.pulse('fwd', n=1, speed=0.40, dur=0.10, gap=0.08)

    session.frame('after_far.jpg', wait=0.16)
    session.smooth_to(preset['near'], max_step=180, pause=0.16, settle=0.35)


class PickVerifyFailedError(RuntimeError):
    """Raised when automatic pan-hold verification detects a missed or dropped cube."""

    def __init__(self, hold_info: dict[str, Any]):
        super().__init__('pick_verify_failed')
        self.hold_info = hold_info


def run_stage1_pick(
    session: RobotSession,
    adapter: Any,
    rig: str,
    *,
    color: str = 'red',
    skip_far: bool = False,
    far_fallback: bool = False,
    target_cx: float | None = None,
    target_cy: float | None = None,
    max_miss_back: int = DEFAULT_MAX_MISS_BACK,
    s1_close: int = GRIPPER_CLOSE_PWM,
    skip_hold_check: bool = False,
    hold_max_shift_px: float = PAN_HOLD_MAX_SHIFT_PX,
) -> tuple[dict[str, int], dict[str, Any]]:
    """Run Stage 1 deterministic pick + pan-hold verify; leaves gripper locked closed (s1<=1700)."""
    preset = RIG_PRESETS[rig]
    cx_tgt = float(preset['target_cx'] if target_cx is None else target_cx)
    cy_tgt = float(preset['target_cy'] if target_cy is None else target_cy)
    if s1_close > GRIPPER_CLOSED_MAX_PULSE:
        raise ValueError(f's1_close={s1_close} must be <= {GRIPPER_CLOSED_MAX_PULSE}')

    if skip_far and far_fallback:
        # Check NEAR first; if cube not immediately visible at handover boundary, fall back to FAR.
        session.smooth_to(preset['near'], max_step=150, pause=0.25)
        probe_blob, _ = detect_warped(adapter, session.frame(wait=0.45), color=color)
        print(f'[NEAR_PROBE] color={color} blob={probe_blob}', flush=True)
        if probe_blob is None:
            print('[NEAR_PROBE] not visible in NEAR -> falling back to FAR search', flush=True)
            session.smooth_to(preset['far'], max_step=150, pause=0.25)
            _run_far_search_and_approach(session, adapter, preset, rig, color=color)
    elif not skip_far:
        _run_far_search_and_approach(session, adapter, preset, rig, color=color)
    else:
        session.smooth_to(preset['near'], max_step=150, pause=0.25)

    miss_streak = 0
    raw_fwd_steps = 0
    diamond_orbits = 0
    committed_orbit_dir: tuple[str, str] | None = None
    prev_orbit_err: float | None = None
    orbit_flipped_once = False
    last_axis: str | None = None
    last_err_val: float | None = None
    stiction_boost = {'dx': 0.0, 'dy': 0.0}
    stall_tracker = WallContactStallTracker()
    pending_pulse_check = False
    locked = False
    for step in range(55):
        raw_step = session.frame(wait=0.14, flush=True)
        b, warped_step = detect_warped(adapter, raw_step, color=color)
        print(f'[NEAR_ALIGN] step={step} color={color} blob={b}', flush=True)
        if b is None:
            last_axis = None
            pending_pulse_check = False
            raw_b = detect_color_raw(raw_step, color=color)
            if raw_b is not None and raw_b[2] < 240.0 and raw_fwd_steps < 10:
                clr_raw = analyze_front_wall_clearance(raw_step)
                if clr_raw['front_blocked'] or 'fwd' in stall_tracker.blocked_dirs:
                    session.frame('near_wall_stall.jpg', wait=0.20)
                    raise WallContactStallError('wall_contact_stall: front wall or fwd blocked during raw upper-half creep')
                raw_fwd_steps += 1
                miss_streak = 0
                raw_cx = float(raw_b[1])
                if abs(raw_cx - 320.0) > 120.0:
                    rot_kind = 'rot_l' if raw_cx < 320.0 else 'rot_r'
                    print(
                        f'[NEAR_ALIGN] warped=None but raw upper-half {raw_b} (off-center) '
                        f'-> gentle {rot_kind} ({raw_fwd_steps}/10)',
                        flush=True,
                    )
                    session.pulse(rot_kind, n=1, speed=0.38, dur=0.07, gap=0.08)
                else:
                    print(
                        f'[NEAR_ALIGN] warped=None but raw upper-half {raw_b} '
                        f'-> creep fwd ({raw_fwd_steps}/10)',
                        flush=True,
                    )
                    session.pulse('fwd', n=1, speed=0.35, dur=0.08, gap=0.08)
                continue
            miss_streak += 1
            stall_tracker.reset_streak()
            if 'back' in stall_tracker.blocked_dirs:
                session.frame('near_wall_stall.jpg', wait=0.20)
                raise WallContactStallError('wall_contact_stall: back blocked during miss_streak')
            if miss_streak > max_miss_back:
                session.frame('near_not_found.jpg', wait=0.20)
                raise RuntimeError(f'{color} cube not visible in NEAR after {max_miss_back} back pulses')
            session.pulse('back', n=1, speed=0.35, dur=0.06, gap=0.08)
            continue
        miss_streak = 0
        raw_fwd_steps = 0
        _, cx, cy = b
        dx, dy = cx - cx_tgt, cy - cy_tgt

        if pending_pulse_check:
            stalled, net_prog, stalled_dir = stall_tracker.check_after_pulse(cx, cy)
            pending_pulse_check = False
            if stalled and stalled_dir is not None:
                print(
                    f'[NEAR_ALIGN] WALL_CONTACT_STALL dir={stalled_dir} net_prog={net_prog:.1f}px '
                    f'< {WALL_STALL_MIN_PROGRESS_PX}px -> blocking {stalled_dir}',
                    flush=True,
                )
                stiction_boost = {'dx': 0.0, 'dy': 0.0}
                last_axis, last_err_val = None, None

        if abs(dx) <= 60.0 and abs(dy) <= 60.0 and diamond_orbits < MAX_DIAMOND_ORBITS:
            flat_err = detect_cube_flat_err_deg(warped_step, color=color)
            if flat_err is not None and flat_err > DIAMOND_FLAT_ERR_DEG:
                safe_s, safe_r, prox = choose_safe_orbit_direction(raw_step)
                if prox['both_blocked'] or (
                    safe_s in stall_tracker.blocked_dirs
                    and ('str_l' if safe_s == 'str_r' else 'str_r') in stall_tracker.blocked_dirs
                ):
                    print(
                        f'[NEAR_ALIGN] side-wall proximity stop guard (left={prox["left_y_max_frac"]}, '
                        f'right={prox["right_y_max_frac"]} > {SIDE_WALL_PROX_Y_FRAC}) -> stop orbiting',
                        flush=True,
                    )
                    diamond_orbits = MAX_DIAMOND_ORBITS
                else:
                    if committed_orbit_dir is None:
                        committed_orbit_dir = (safe_s, safe_r)
                    elif (
                        prev_orbit_err is not None
                        and flat_err > prev_orbit_err + 4.0
                        and not orbit_flipped_once
                    ):
                        # Orbit moved angle toward 45 deg instead of 0 deg -> flip once and commit monotonically.
                        committed_orbit_dir = (
                            ('str_l', 'rot_r') if committed_orbit_dir[0] == 'str_r' else ('str_r', 'rot_l')
                        )
                        orbit_flipped_once = True
                    strafe_kind, rot_kind = committed_orbit_dir
                    if strafe_kind == 'str_r' and (prox['right_blocked'] or 'str_r' in stall_tracker.blocked_dirs):
                        strafe_kind, rot_kind = ('str_l', 'rot_r')
                        committed_orbit_dir = (strafe_kind, rot_kind)
                    elif strafe_kind == 'str_l' and (prox['left_blocked'] or 'str_l' in stall_tracker.blocked_dirs):
                        strafe_kind, rot_kind = ('str_r', 'rot_l')
                        committed_orbit_dir = (strafe_kind, rot_kind)
                    prev_orbit_err = flat_err
                    diamond_orbits += 1
                    last_axis = None
                    stall_tracker.reset_streak()
                    print(
                        f'[NEAR_ALIGN] diamond detected (flat_err={flat_err:.1f}deg > {DIAMOND_FLAT_ERR_DEG}) '
                        f'-> monotonic wall-safe orbit {diamond_orbits}/{MAX_DIAMOND_ORBITS} ({strafe_kind}x{DIAMOND_ORBIT_STRAFE_PULSES}+{rot_kind}x{DIAMOND_ORBIT_ROT_PULSES}, '
                        f'wall_y=L:{prox["left_y_max_frac"]}/C:{prox["center_y_max_frac"]}/R:{prox["right_y_max_frac"]})',
                        flush=True,
                    )
                    session.pulse(strafe_kind, n=DIAMOND_ORBIT_STRAFE_PULSES, speed=0.38, dur=DIAMOND_ORBIT_DUR_S, gap=0.08)
                    session.pulse(rot_kind, n=DIAMOND_ORBIT_ROT_PULSES, speed=0.38, dur=DIAMOND_ORBIT_DUR_S, gap=0.08)
                    continue

        if abs(dx) <= NEAR_LOCK_DX_PX and abs(dy) <= NEAR_LOCK_DY_PX:
            print(f'[NEAR_ALIGN] LOCKED! (dx={dx:+.1f}, dy={dy:+.1f})', flush=True)
            locked = True
            break

        # Cap stiction boost to at most ONE single +0.01s bump (never hammer into a wall!).
        if last_axis == 'dy' and last_err_val is not None:
            if abs(dy - last_err_val) < 2.0 and (dy * last_err_val > 0) and stiction_boost['dy'] <= 0.0:
                stiction_boost['dy'] = WALL_STALL_MAX_STICTION_BOOST
            elif dy * last_err_val < 0:
                stiction_boost['dy'] = -0.01
            else:
                stiction_boost['dy'] = 0.0
        elif last_axis == 'dx' and last_err_val is not None:
            if abs(dx - last_err_val) < 2.0 and (dx * last_err_val > 0) and stiction_boost['dx'] <= 0.0:
                stiction_boost['dx'] = WALL_STALL_MAX_STICTION_BOOST
            elif dx * last_err_val < 0:
                stiction_boost['dx'] = -0.01
            else:
                stiction_boost['dx'] = 0.0

        # Prioritize large yaw offset first, then max(|dx|, |dy|) with wall-proximity + stall guards.
        if abs(dx) > 120.0:
            kind = 'rot_l' if dx < 0 else 'rot_r'
            if kind in stall_tracker.blocked_dirs:
                session.frame('near_wall_stall.jpg', wait=0.20)
                raise WallContactStallError(f'wall_contact_stall: {kind} blocked during large-dx align')
            last_axis, last_err_val = None, None
            stall_tracker.record_before_pulse(kind, cx, cy)
            pending_pulse_check = True
            session.pulse(kind, n=1, speed=0.40, dur=0.09, gap=0.08)
        elif abs(dx) > NEAR_LOCK_DX_PX and (abs(dx) >= abs(dy) or abs(dy) <= NEAR_LOCK_DY_PX):
            kind = 'str_r' if dx > 0 else 'str_l'
            prox_step = analyze_wall_proximity(raw_step)
            side_blocked = (kind == 'str_l' and prox_step['left_blocked']) or (
                kind == 'str_r' and prox_step['right_blocked']
            )
            if side_blocked or kind in stall_tracker.blocked_dirs:
                rot_sub = 'rot_l' if kind == 'str_l' else 'rot_r'
                if rot_sub in stall_tracker.blocked_dirs:
                    session.frame('near_wall_stall.jpg', wait=0.20)
                    raise WallContactStallError(f'wall_contact_stall: {kind} and {rot_sub} blocked')
                print(
                    f'[NEAR_ALIGN] {kind} blocked (side_wall={side_blocked}, stalled={kind in stall_tracker.blocked_dirs}) '
                    f'-> substituting gentle {rot_sub}',
                    flush=True,
                )
                last_axis, last_err_val = None, None
                stall_tracker.record_before_pulse(rot_sub, cx, cy)
                pending_pulse_check = True
                session.pulse(rot_sub, n=1, speed=0.38, dur=0.07, gap=0.08)
            else:
                if abs(dx) > 45.0:
                    spd, base_dur, max_d = 0.40, 0.10, 0.11
                else:
                    spd, base_dur, max_d = 0.35, 0.06, 0.09
                dur = round(min(max_d, max(0.04, base_dur + stiction_boost['dx'])), 3)
                last_axis, last_err_val = 'dx', dx
                stall_tracker.record_before_pulse(kind, cx, cy)
                pending_pulse_check = True
                session.pulse(kind, n=1, speed=spd, dur=dur, gap=0.08)
        elif abs(dy) > NEAR_LOCK_DY_PX:
            kind = 'back' if dy > 0 else 'fwd'
            if kind in stall_tracker.blocked_dirs:
                session.frame('near_wall_stall.jpg', wait=0.20)
                raise WallContactStallError(f'wall_contact_stall: {kind} blocked')
            if abs(dy) > 45.0:
                spd, base_dur, max_d = 0.40, 0.09, 0.11
            else:
                spd, base_dur, max_d = 0.35, 0.05, 0.09
            dur = round(min(max_d, max(0.04, base_dur + stiction_boost['dy'])), 3)
            last_axis, last_err_val = 'dy', dy
            stall_tracker.record_before_pulse(kind, cx, cy)
            pending_pulse_check = True
            session.pulse(kind, n=1, speed=spd, dur=dur, gap=0.08)

    b, warped = detect_warped(adapter, session.frame(wait=0.20, flush=True), color=color)
    (session.out_dir / f'golden_{rig}.jpg').write_bytes(warped)
    print(f'[GOLDEN_{rig.upper()}] color={color} blob={b} locked={locked}', flush=True)
    if not locked:
        raise RuntimeError('NEAR_ALIGN did not lock before lowering arm')

    pre = dict(preset['pre'])
    touch = dict(preset['touch'])
    pinch = dict(preset['touch'])
    pinch['1'] = s1_close
    mid_lift = dict(preset['mid_lift'])
    mid_lift['1'] = s1_close
    verify_closed = dict(preset['verify_closed'])
    verify_closed['1'] = s1_close

    session.smooth_to(pre, max_step=160, pause=0.20, settle=0.20)
    session.smooth_to(touch, max_step=140, pause=0.22, settle=0.25)
    session._sleep(0.45)
    session.frame('fb_straddle.jpg', wait=0.20)
    session.smooth_to(pinch, max_step=140, pause=0.22, settle=0.25)
    session._sleep(0.50)
    session.frame('fb_pinch.jpg', wait=0.20)

    # Lock carry guard immediately after pinch so gripper cannot open accidentally.
    session.lock_gripper_for_carry()

    session.smooth_to(mid_lift, max_step=160, pause=0.22, settle=0.20)
    session.smooth_to(verify_closed, max_step=160, pause=0.22, settle=0.25)
    session.frame('verify_pick_closed.jpg', wait=0.35)
    session.smooth_to({'6': 1250}, max_step=200, pause=0.20, settle=0.20)
    frame_1250 = session.frame('verify_pan_1250.jpg', wait=0.30, flush=True)
    session.smooth_to({'6': 1500}, max_step=200, pause=0.20, settle=0.20)
    frame_1500 = session.frame('verify_pan_1500.jpg', wait=0.30, flush=True)
    assert_gripper_closed(session.pwm, context='post-pick verify')
    print(f'[VERIFY_PWM_LOGICAL] {json.dumps(session.pwm)}', flush=True)

    hold_ok, hold_info = verify_pan_hold(frame_1250, frame_1500, max_shift_px=hold_max_shift_px, color=color)
    hold_info['skipped'] = bool(skip_hold_check)
    print(f'[PAN_HOLD_CHECK] {json.dumps(hold_info)}', flush=True)
    if not skip_hold_check and not hold_ok:
        raise PickVerifyFailedError(hold_info)
    return dict(session.pwm), hold_info


def _clear_front_wall_before_spin(
    session: RobotSession,
    *,
    check_fn: Any = None,
    label: str = 'SCAN',
) -> Any:
    """Back 1-2 short pulses if nose-to-wall before chassis rotation scan; stop early if rear-stalled or target appears."""
    prev_raw = session.frame(wait=0.16, flush=True)
    clr = analyze_front_wall_clearance(prev_raw)
    if not clr['front_blocked'] and not clr['poster_clipped_top']:
        return None
    print(f'[{label}_WALL_CLEAR] front_blocked={clr["front_blocked"]} poster_clipped={clr["poster_clipped_top"]} clr={clr} -> backing up before spin', flush=True)
    for b_idx in range(FRONT_WALL_BACK_MAX_PULSES):
        session.pulse('back', n=1, speed=0.35, dur=0.07, gap=0.08)
        after_raw = session.frame(wait=0.18, flush=True)
        diff = _frame_gray_mean_diff(prev_raw, after_raw)
        if check_fn is not None:
            found = check_fn(after_raw)
            if found is not None:
                print(f'[{label}_WALL_CLEAR] target appeared after back {b_idx + 1} (diff={diff:.1f})', flush=True)
                return found
        after_clr = analyze_front_wall_clearance(after_raw)
        print(f'[{label}_WALL_CLEAR] back {b_idx + 1}/{FRONT_WALL_BACK_MAX_PULSES} diff={diff:.1f} front_blocked={after_clr["front_blocked"]}', flush=True)
        if diff < FRONT_WALL_BACK_MIN_DIFF:
            print(f'[{label}_WALL_CLEAR] back stalled (diff={diff:.1f} < {FRONT_WALL_BACK_MIN_DIFF}) -> stop backing', flush=True)
            break
        if not after_clr['front_blocked'] and not after_clr['poster_clipped_top']:
            break
        prev_raw = after_raw
    return None


def run_stage2_sign_place(
    session: RobotSession,
    rig: str,
    sign: int,
    direction: str,
    *,
    marker_dict: str = 'auto',
    target_height_px: float = DEFAULT_SIGN_TARGET_HEIGHT_PX,
    max_scan_rot_steps: int = 20,
    max_approach_steps: int = 120,
) -> dict[str, Any]:
    """Carry cube (never init_servos or open s1) -> find ArUco/AprilTag sign -> align/approach -> floor-touch release."""
    preset = RIG_PRESETS[rig]
    assert_gripper_closed(session.pwm, context='sign_place_start')
    if not session.carrying:
        session.lock_gripper_for_carry()

    # Smoothly move to upright forward search pose while preserving current closed gripper PWM.
    carry_s1 = int(session.pwm['1'])
    carry_search = {**preset['carry_search'], '1': carry_s1}
    session.smooth_to(carry_search, max_step=180, pause=0.16, settle=0.20)

    # Phase A: Pan sweep for sign ID.
    found_pan = None
    found_marker = None
    for pan in preset['pan_order']:
        session.smooth_to({'6': pan}, max_step=250, pause=0.14, settle=0.15)
        m = detect_aruco_sign(session.frame(wait=0.18, flush=True), sign, marker_dict=marker_dict)
        print(f'[SIGN_PAN] sign={sign} pan={pan} marker={m is not None}', flush=True)
        if m is not None:
            found_pan = pan
            found_marker = m
            break
    session.smooth_to({'6': 1500}, max_step=250, pause=0.14, settle=0.15)

    # Phase B: If not found via pan, clear close front wall/clipped poster first, then bounded rotation scan.
    if found_marker is None:
        m_cleared = _clear_front_wall_before_spin(
            session,
            check_fn=lambda raw: detect_aruco_sign(raw, sign, marker_dict=marker_dict),
            label='SIGN',
        )
        if m_cleared is not None:
            found_pan = 1500
            found_marker = m_cleared
    if found_marker is None:
        scan_kind = 'rot_l' if direction == 'left' else 'rot_r'
        for step in range(max_scan_rot_steps):
            m = detect_aruco_sign(session.frame(wait=0.18, flush=True), sign, marker_dict=marker_dict)
            print(f'[SIGN_SCAN] sign={sign} step={step} marker={m is not None}', flush=True)
            if m is not None:
                found_pan = 1500
                found_marker = m
                break
            session.pulse(scan_kind, n=1, speed=0.40, dur=0.12, gap=0.08)
    if found_marker is None:
        session.frame(f'sign{sign}_not_found.jpg', wait=0.20)
        raise RuntimeError(f'ArUco/AprilTag sign {sign} not found (dict={marker_dict})')

    # Phase C: If found off-center pan, rotate chassis to bring sign into front view (pan=1500).
    phase_c_seen_dx: float | None = None
    if found_pan != 1500:
        rot_kind = 'rot_r' if found_pan < 1500 else 'rot_l'
        for step in range(18):
            m = detect_aruco_sign(session.frame(wait=0.16, flush=True), sign, marker_dict=marker_dict)
            if m is not None:
                img_cx = m['img_w'] / 2.0
                phase_c_seen_dx = m['cx'] - img_cx
                found_marker = m
                if abs(phase_c_seen_dx) <= 85.0:
                    break
            session.pulse(rot_kind, n=1, speed=0.40, dur=0.11, gap=0.08)

    # Phase D: Center & coarse-to-fine approach until marker height reaches target standoff.
    aligned_marker = None
    lost_streak = 0
    blind_back_count = 0
    last_seen_marker = found_marker
    last_h_px = float(found_marker['height_px'])
    if phase_c_seen_dx is not None:
        last_dx: float | None = phase_c_seen_dx
    elif found_pan != 1500:
        # Panned frame's internal dx has the opposite sign relative to pan=1500; use pan side (#395).
        last_dx = float(100 if found_pan < 1500 else -100)
    else:
        last_dx = found_marker['cx'] - (found_marker['img_w'] / 2.0)

    for step in range(max_approach_steps):
        assert_gripper_closed(session.pwm, context=f'sign_approach_step_{step}')
        raw_step = session.frame(wait=0.14, flush=True)
        m = detect_aruco_sign(raw_step, sign, marker_dict=marker_dict)
        clr = analyze_front_wall_clearance(raw_step)
        if m is None:
            if (
                clr['front_blocked']
                and last_h_px >= target_height_px * 0.80
                and last_dx is not None
                and abs(last_dx) <= 65.0
            ):
                print(
                    f'[SIGN_APPROACH] step={step} front_blocked while centered tag was close '
                    f'(last_h={last_h_px:.1f}px >= {target_height_px * 0.80:.1f}, last_dx={last_dx:+.1f}px) -> arrived cleanly!',
                    flush=True,
                )
                aligned_marker = last_seen_marker
                session.frame(f'sign{sign}_aligned.jpg', wait=0.20)
                break
            lost_streak += 1
            if lost_streak > 6:
                print(f'[SIGN_APPROACH] step={step} lost_streak={lost_streak} -> abort', flush=True)
                session.frame(f'sign{sign}_lost.jpg', wait=0.20)
                raise RuntimeError(f'lost sign {sign} during approach')
            if last_dx is not None and abs(last_dx) > EDGE_RECOVER_DX_PX and lost_streak <= EDGE_RECOVER_MAX_PULSES:
                rot_kind = 'rot_r' if last_dx > 0 else 'rot_l'
                print(
                    f'[SIGN_APPROACH] step={step} lost_streak={lost_streak} '
                    f'edge_recover={rot_kind} (last_dx={last_dx:+.1f}px)',
                    flush=True,
                )
                session.pulse(rot_kind, n=1, speed=0.40, dur=0.08, gap=0.08)
            elif clr['front_blocked']:
                if blind_back_count < 1:
                    blind_back_count += 1
                    print(f'[SIGN_APPROACH] step={step} front_blocked & m=None -> single gentle back', flush=True)
                    session.pulse('back', n=1, speed=0.35, dur=0.07, gap=0.08)
                    continue
                session.frame(f'sign{sign}_lost.jpg', wait=0.20)
                raise WallContactStallError(f'wall_contact_stall: front wall blocked while searching sign {sign}')
            elif blind_back_count < 1:
                blind_back_count += 1
                print(f'[SIGN_APPROACH] step={step} lost_streak={lost_streak} fallback=back (1/1)', flush=True)
                session.pulse('back', n=1, speed=0.35, dur=0.07, gap=0.08)
            else:
                session.frame(f'sign{sign}_lost.jpg', wait=0.20)
                raise RuntimeError(f'lost sign {sign} during approach')
            continue
        lost_streak = 0
        blind_back_count = 0
        last_seen_marker = m
        img_cx = m['img_w'] / 2.0
        dx = m['cx'] - img_cx
        last_dx = dx
        h_px = m['height_px']
        last_h_px = float(h_px)
        print(f'[SIGN_APPROACH] step={step} dict={m["marker_dict"]} dx={dx:+.1f}px h={h_px:.1f}px (target {target_height_px:.1f})', flush=True)
        if (h_px >= target_height_px and abs(dx) <= 45.0) or (
            clr['front_blocked'] and h_px >= target_height_px * 0.85 and abs(dx) <= 65.0
        ):
            aligned_marker = m
            session.frame(f'sign{sign}_aligned.jpg', wait=0.20)
            break
        if abs(dx) > 45.0:
            rot_kind = 'rot_l' if dx < 0 else 'rot_r'
            if abs(dx) > 90.0:
                session.pulse(rot_kind, n=1, speed=0.40, dur=0.11, gap=0.08)
            else:
                session.pulse(rot_kind, n=1, speed=0.38, dur=0.07, gap=0.08)
        else:
            if clr['front_blocked'] and h_px >= target_height_px * 0.80:
                print(f'[SIGN_APPROACH] step={step} front_blocked at h={h_px:.1f}px -> stop advancing & place', flush=True)
                aligned_marker = m
                session.frame(f'sign{sign}_aligned.jpg', wait=0.20)
                break
            if h_px < target_height_px * 0.75:
                session.pulse('fwd', n=1, speed=0.40, dur=0.13, gap=0.08)
            else:
                session.pulse('fwd', n=1, speed=0.35, dur=0.06, gap=0.08)
    if aligned_marker is None:
        raise RuntimeError(f'sign {sign} approach step budget ({max_approach_steps}) exceeded')

    # Phase E: Lower smoothly to floor-touch with gripper closed, then arm release and open s1=2000.
    assert_gripper_closed(session.pwm, context='before_place_lower')
    session.smooth_to({**preset['place_pre'], '1': carry_s1}, max_step=160, pause=0.20, settle=0.20)
    session.smooth_to({**preset['place_touch'], '1': carry_s1}, max_step=140, pause=0.22, settle=0.25)
    session._sleep(0.45)

    session.arm_release()
    session.smooth_to(preset['place_release'], max_step=140, pause=0.22, settle=0.25)
    session._sleep(0.50)

    # Lift & retract cleanly, back up slightly, and snap post-place verification frame.
    retract_mid = dict(preset['place_pre'])
    retract_mid['1'] = GRIPPER_OPEN_PWM
    session.smooth_to(retract_mid, max_step=180, pause=0.16, settle=0.15)
    session.smooth_to(preset['place_retract'], max_step=180, pause=0.16, settle=0.15)
    session.pulse('back', n=2, speed=0.35, dur=0.07, gap=0.08)
    verify_file = f'post_place_verify_sign{sign}.jpg'
    session.frame(verify_file, wait=0.25)
    return {
        'sign': sign,
        'marker_dict': aligned_marker['marker_dict'],
        'aligned_marker': {
            'id': aligned_marker['id'],
            'marker_dict': aligned_marker['marker_dict'],
            'cx': round(aligned_marker['cx'], 1),
            'height_px': round(aligned_marker['height_px'], 1),
        },
        'verify_image': verify_file,
    }


def run_stage2_carpet_door_place(
    session: RobotSession,
    rig: str,
    direction: str,
    *,
    target_width_px: int = DEFAULT_DOOR_TARGET_WIDTH_PX,
    max_scan_rot_steps: int = 20,
    max_approach_steps: int = 35,
) -> dict[str, Any]:
    """Carry cube on masterpi_robot_server.py -> lock green-wall/carpet doorway -> approach -> soft-place."""
    preset = RIG_PRESETS[rig]
    assert_gripper_closed(session.pwm, context='carpet_door_place_start')
    if not session.carrying:
        session.lock_gripper_for_carry()

    carry_s1 = int(session.pwm['1'])
    carry_wall = {**preset['carry_search'], '1': carry_s1}
    session.smooth_to(carry_wall, max_step=180, pause=0.16, settle=0.20)

    # Phase A: Pan sweep in wall-seeing pose for carpet doorway gap.
    found_pan = None
    found_gap = None
    for pan in preset['pan_order']:
        session.smooth_to({'6': pan}, max_step=250, pause=0.14, settle=0.15)
        g = detect_carpet_doorway_gap(session.frame(wait=0.18, flush=True))
        print(f'[DOOR_PAN] pan={pan} gap={g}', flush=True)
        if g is not None:
            found_pan = pan
            found_gap = g
            break
    session.smooth_to({'6': 1500}, max_step=250, pause=0.14, settle=0.15)

    # Phase B: If not seen during pan sweep, clear close front wall before rotating in --direction.
    if found_gap is None:
        g_cleared = _clear_front_wall_before_spin(
            session,
            check_fn=detect_carpet_doorway_gap,
            label='DOOR',
        )
        if g_cleared is not None:
            found_pan = 1500
            found_gap = g_cleared
    if found_gap is None:
        scan_kind = 'rot_l' if direction == 'left' else 'rot_r'
        for step in range(max_scan_rot_steps):
            raw_scan = session.frame(wait=0.18, flush=True)
            g = detect_carpet_doorway_gap(raw_scan)
            print(f'[DOOR_SCAN] step={step} dir={direction} gap={g}', flush=True)
            if g is not None:
                found_pan = 1500
                found_gap = g
                break
            clr_scan = analyze_front_wall_clearance(raw_scan)
            if clr_scan.get('front_blocked'):
                print(f'[DOOR_SCAN] step={step} front_blocked -> back 1 short pulse', flush=True)
                session.pulse('back', n=1, speed=0.35, dur=0.07, gap=0.08)
            else:
                session.pulse(scan_kind, n=1, speed=0.40, dur=0.12, gap=0.08)
    if found_gap is None:
        session.frame('doorway_not_found.jpg', wait=0.20)
        raise RuntimeError(f'carpet doorway gap not found (direction={direction})')

    # Phase C: Bring off-center doorway into front view (pan=1500) and center |dx| <= 80 before approaching.
    phase_c_seen_dx: float | None = None
    if found_pan != 1500:
        rot_kind = 'rot_r' if found_pan < 1500 else 'rot_l'
        for _ in range(18):
            raw_c = session.frame(wait=0.16, flush=True)
            g = detect_carpet_doorway_gap(raw_c)
            if g is not None:
                phase_c_seen_dx = float(g['dx_px'])
                found_gap = g
                if abs(phase_c_seen_dx) <= 80.0:
                    break
            if analyze_front_wall_clearance(raw_c).get('front_blocked'):
                session.pulse('back', n=1, speed=0.35, dur=0.07, gap=0.08)
            else:
                session.pulse(rot_kind, n=1, speed=0.40, dur=0.11, gap=0.08)
    elif abs(float(found_gap['dx_px'])) > 80.0:
        # Center far off-center scan gap (|dx| > 80) before approaching (same last_dx sign rule as SIGN #395).
        cur_dx = float(found_gap['dx_px'])
        for cstep in range(10):
            rot_kind = 'rot_r' if cur_dx >= 0 else 'rot_l'
            raw_c = session.frame(wait=0.14, flush=True)
            if analyze_front_wall_clearance(raw_c).get('front_blocked'):
                print(f'[DOOR_CENTER] step={cstep} front_blocked -> back 1 short pulse', flush=True)
                session.pulse('back', n=1, speed=0.35, dur=0.07, gap=0.08)
                continue
            session.pulse(rot_kind, n=1, speed=0.38, dur=0.08, gap=0.08)
            g_c = detect_carpet_doorway_gap(session.frame(wait=0.14, flush=True))
            if g_c is not None:
                cur_dx = float(g_c['dx_px'])
                phase_c_seen_dx = cur_dx
                found_gap = g_c
                print(f'[DOOR_CENTER] step={cstep} dx={cur_dx:+.1f}px', flush=True)
                if abs(cur_dx) <= 80.0:
                    break
            else:
                break

    # Phase D: Center |dx| <= 40 px and coarse-to-fine approach with front-wall guard & bounded lost recovery.
    aligned_gap = None
    lost_streak = 0
    lost_rot_count = 0
    lost_back_pan_count = 0
    if phase_c_seen_dx is not None:
        last_dx: float = phase_c_seen_dx
    elif found_pan != 1500:
        last_dx = float(100 if found_pan < 1500 else -100)
    else:
        last_dx = float(found_gap['dx_px'])
    for step in range(max_approach_steps):
        assert_gripper_closed(session.pwm, context=f'door_approach_step_{step}')
        raw_step = session.frame(wait=0.14, flush=True)
        clr = analyze_front_wall_clearance(raw_step)
        g = detect_carpet_doorway_gap(raw_step)
        if g is None:
            (session.out_dir / f'door_lost_step{step}.jpg').write_bytes(raw_step)
            lost_streak += 1
            if clr.get('front_blocked'):
                print(f'[DOOR_APPROACH] step={step} lost_streak={lost_streak} front_blocked -> back 1 pulse', flush=True)
                session.pulse('back', n=1, speed=0.35, dur=0.07, gap=0.08)
                if lost_streak <= 5:
                    continue
                session.frame('doorway_lost.jpg', wait=0.20)
                raise RuntimeError('lost carpet doorway gap during approach')
            if lost_streak == 1 or (lost_rot_count >= 2 and lost_back_pan_count < 2):
                lost_back_pan_count += 1
                print(f'[DOOR_APPROACH] step={step} lost_streak={lost_streak} recover=back+pan_rescan', flush=True)
                session.pulse('back', n=1, speed=0.35, dur=0.07, gap=0.08)
                pan_found = None
                for rpan in (1500, 1250, 1750, 1000, 2000):
                    session.smooth_to({'6': rpan}, max_step=250, pause=0.14, settle=0.12)
                    gp = detect_carpet_doorway_gap(session.frame(wait=0.14, flush=True))
                    if gp is not None:
                        pan_found = (rpan, gp)
                        break
                session.smooth_to({'6': 1500}, max_step=250, pause=0.14, settle=0.12)
                if pan_found is not None:
                    rpan, gp = pan_found
                    last_dx = float(gp['dx_px']) if rpan == 1500 else (120.0 if rpan < 1500 else -120.0)
                    lost_rot_count = 0
                continue
            if lost_rot_count < 2:
                lost_rot_count += 1
                rot_kind = 'rot_r' if last_dx >= 0 else 'rot_l'
                print(
                    f'[DOOR_APPROACH] step={step} lost_streak={lost_streak} '
                    f'recover={rot_kind} ({lost_rot_count}/2)',
                    flush=True,
                )
                session.pulse(rot_kind, n=1, speed=0.38, dur=0.08, gap=0.08)
                continue
            session.frame('doorway_lost.jpg', wait=0.20)
            raise RuntimeError('lost carpet doorway gap during approach')
        lost_streak = 0
        lost_rot_count = 0
        lost_back_pan_count = 0
        dx = float(g['dx_px'])
        last_dx = dx
        width_px = int(g['width_px'])
        print(
            f'[DOOR_APPROACH] step={step} dx={dx:+.1f}px width={width_px}px (target {target_width_px})',
            flush=True,
        )
        if width_px >= int(target_width_px) and abs(dx) <= 40.0:
            aligned_gap = g
            session.frame('doorway_aligned.jpg', wait=0.20)
            break
        if clr.get('front_blocked') and not (g.get('method') == 'carpet_gap' and abs(dx) <= 40.0):
            print(f'[DOOR_APPROACH] step={step} front_blocked before move -> back 1 pulse', flush=True)
            session.pulse('back', n=1, speed=0.35, dur=0.07, gap=0.08)
            continue
        if abs(dx) > 40.0:
            rot_kind = 'rot_l' if dx < 0 else 'rot_r'
            if abs(dx) > 90.0:
                session.pulse(rot_kind, n=1, speed=0.40, dur=0.11, gap=0.08)
            else:
                session.pulse(rot_kind, n=1, speed=0.38, dur=0.07, gap=0.08)
        elif width_px < int(target_width_px * 0.78):
            session.pulse('fwd', n=1, speed=0.40, dur=0.13, gap=0.08)
        else:
            session.pulse('fwd', n=1, speed=0.35, dur=0.08, gap=0.08)
    if aligned_gap is None:
        raise RuntimeError(f'carpet doorway approach step budget ({max_approach_steps}) exceeded')

    # Phase E: Soft-place at rig touch pose, open s1=2000, retract, back 2 short pulses, snap post_place_doorway.jpg.
    assert_gripper_closed(session.pwm, context='before_door_place_lower')
    session.smooth_to({**preset['place_pre'], '1': carry_s1}, max_step=160, pause=0.20, settle=0.20)
    session.smooth_to({**preset['place_touch'], '1': carry_s1}, max_step=140, pause=0.22, settle=0.25)
    session._sleep(0.45)

    session.arm_release()
    session.smooth_to(preset['place_release'], max_step=140, pause=0.22, settle=0.25)
    session._sleep(0.50)

    retract_mid = dict(preset['place_pre'])
    retract_mid['1'] = GRIPPER_OPEN_PWM
    session.smooth_to(retract_mid, max_step=180, pause=0.16, settle=0.15)
    session.smooth_to(preset['place_retract'], max_step=180, pause=0.16, settle=0.15)
    session.pulse('back', n=2, speed=0.35, dur=0.07, gap=0.08)
    verify_file = 'post_place_doorway.jpg'
    session.frame(verify_file, wait=0.25)
    return {
        'detector': 'carpet',
        'aligned_gap': aligned_gap,
        'verify_image': verify_file,
    }


def run_door_check_auto_wb(
    session: RobotSession,
    sign: int | None,
    *,
    marker_dict: str = 'auto',
) -> dict[str, Any]:
    """Auto WB=1 doorway/sign check before switching to WB=3800 K for handover pick."""
    frame_bytes = session.frame('door_check_auto_wb.jpg', wait=0.45)
    info: dict[str, Any] = {'image': 'door_check_auto_wb.jpg', 'sign_detected': False, 'marker_dict': None}
    if sign is None:
        return info

    marker = detect_aruco_sign(frame_bytes, sign, marker_dict=marker_dict)
    found_pan = 1500
    if marker is None:
        for pan in (1250, 1750):
            session.smooth_to({'6': pan}, max_step=200, pause=0.25)
            m = detect_aruco_sign(session.frame(wait=0.40), sign, marker_dict=marker_dict)
            if m is not None:
                marker = m
                found_pan = pan
                break
        session.smooth_to({'6': 1500}, max_step=200, pause=0.25)

    if marker is not None:
        info['sign_detected'] = True
        info['marker_dict'] = marker['marker_dict']
        info['pan'] = found_pan
        info['cx'] = round(marker['cx'], 1)
        info['height_px'] = round(marker['height_px'], 1)
        if found_pan != 1500:
            rot_kind = 'rot_r' if found_pan < 1500 else 'rot_l'
            for _ in range(6):
                m = detect_aruco_sign(session.frame(wait=0.35), sign, marker_dict=marker_dict)
                if m is not None and abs(m['cx'] - m['img_w'] / 2.0) <= 90.0:
                    break
                session.pulse(rot_kind, n=1, speed=0.35, dur=0.07, gap=0.20)
    return info


# ---- Unified orchestrator ---------------------------------------------------------------------

def build_dry_run_plan(
    *,
    mode: str,
    rig: str,
    sign: int | None,
    direction: str,
    min_battery_mv: int,
    skip_far: bool,
    door_detector: str = 'carpet',
    remote_door_script: str = REMOTE_DOOR_SCRIPT_DEFAULT,
    remote_runtime: str = REMOTE_RUNTIME_DEFAULT,
    remote_ras2_optics: str = REMOTE_RAS2_OPTICS_DEFAULT,
    remote_lens: str | None = None,
    stop_distance_cm: float | None = None,
    fwd_step_cm: float | None = None,
) -> dict[str, Any]:
    preset = RIG_PRESETS[rig]
    handoff_pose = logical_to_raw_handoff_pose(rig, preset['verify_closed'])
    plan: dict[str, Any] = {
        'mode': mode,
        'rig': rig,
        'sign': sign,
        'direction': direction,
        's4_cap': preset['s4_cap'],
        's4_offset_pwm': preset['s4_offset_pwm'],
        'min_battery_mv': max(MIN_BATTERY_FLOOR_MV, int(min_battery_mv)),
        'handoff_pose': handoff_pose,
    }
    if mode == 'pick':
        plan['planned_steps'] = [
            'battery_check_ssh',
            'set_wb_3800K',
            'stage1_pick_skip_far' if skip_far else 'stage1_pick_far_and_near',
            'verify_pan_1250_and_1500',
            'restore_auto_wb',
        ]
    elif mode == 'pick-and-sign-place':
        plan['planned_steps'] = [
            'battery_check_ssh',
            'set_wb_3800K',
            'stage1_pick_skip_far' if skip_far else 'stage1_pick_far_and_near',
            'assert_gripper_closed_no_init_servos',
            'set_wb_auto',
            f'carry_search_aruco_sign_{sign}',
            'center_and_gentle_approach',
            'floor_touch_open_s1_2000_retract',
            f'snap_post_place_verify_sign{sign}.jpg',
            'restore_auto_wb',
        ]
    elif mode == 'pick-and-door-place':
        if door_detector == 'v2':
            plan['remote_door_cmd'] = build_remote_door_place_cmd(
                rig=rig,
                direction=direction,
                handoff_pose=handoff_pose,
                min_battery_mv=min_battery_mv,
                remote_door_script=remote_door_script,
                remote_runtime=remote_runtime,
                remote_ras2_optics=remote_ras2_optics,
                remote_lens=remote_lens,
                stop_distance_cm=stop_distance_cm,
                fwd_step_cm=fwd_step_cm,
            )
            plan['planned_steps'] = [
                'battery_check_ssh',
                'set_wb_3800K',
                'stage1_pick_skip_far' if skip_far else 'stage1_pick_far_and_near',
                'assert_gripper_closed',
                'kill_term_remote_server_keep_stm32_latch',
                'set_wb_auto',
                'remote_track_door_segment_v2_place_on_door_line',
                'restore_auto_wb',
            ]
        else:
            plan['planned_steps'] = [
                'battery_check_ssh',
                'set_pick_wb',
                'stage1_pick_skip_far' if skip_far else 'stage1_pick_far_and_near',
                'assert_gripper_closed_no_init_servos',
                'set_wb_auto',
                'carry_wall_detect_carpet_doorway_gap',
                'center_and_approach_doorway_no_back_retreat',
                'soft_place_open_s1_2000_retract_back2',
                'snap_post_place_doorway.jpg',
                'restore_auto_wb',
            ]
    elif mode == 'door-to-pick':
        plan['planned_steps'] = [
            'battery_check_ssh',
            'set_wb_auto',
            'doorway_sign_check_auto_wb',
            'set_wb_3800K',
            'stage1_pick_near_first_with_far_fallback',
            'verify_pan_1250_and_1500',
            'restore_auto_wb',
        ]
    return plan


def execute_skill(
    *,
    mode: str,
    rig: str,
    host: str | None,
    cmd_port: int = 8765,
    cam_port: int = 8766,
    ssh_target: str | None = None,
    ssh_config: str | None = None,
    calibration: str | None = None,
    repo_root: str = REPO_ROOT_DEFAULT,
    sign: int | None = None,
    color: str = 'red',
    marker_dict: str = 'auto',
    door_detector: str = 'carpet',
    door_target_width_px: int = DEFAULT_DOOR_TARGET_WIDTH_PX,
    direction: str | None = None,
    out_dir: str | Path = './green_room_out',
    min_battery_mv: int = MIN_BATTERY_FLOOR_MV,
    skip_far: bool = False,
    skip_pick: bool = False,
    handoff_pose_json: str | None = None,
    dry_run: bool = False,
    cap_s: float = 240.0,
    wb_temp: str | int | None = None,
    cx: float | None = None,
    cy: float | None = None,
    skip_hold_check: bool = False,
    target_height_px: float = DEFAULT_SIGN_TARGET_HEIGHT_PX,
    remote_door_script: str = REMOTE_DOOR_SCRIPT_DEFAULT,
    remote_runtime: str = REMOTE_RUNTIME_DEFAULT,
    remote_ras2_optics: str = REMOTE_RAS2_OPTICS_DEFAULT,
    remote_lens: str | None = None,
    stop_distance_cm: float | None = None,
    fwd_step_cm: float | None = None,
    # Dependency-injection hooks for offline testing
    check_battery_fn: Callable[[str, str | None, int], int] = check_battery_ssh,
    set_wb_fn: Callable[[str, str | None, str | int], Any] = set_wb_ssh,
    stop_server_fn: Callable[[str, str | None], None] = stop_remote_server_keep_latch_ssh,
    run_door_fn: Callable[[str, str | None, str, float], tuple[int, str, str]] = run_remote_door_place_ssh,
    adapter_factory: Callable[[str, str], Any] | None = None,
    session_factory: Callable[..., RobotSession] | None = None,
) -> dict[str, Any]:
    """Execute one green-room physical skill and always write <out_dir>/summary.json."""
    t_start = time.monotonic()
    out_path = Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)

    resolved_direction = direction or RIG_PRESETS[rig]['default_direction']
    resolved_cx = float(RIG_PRESETS[rig]['target_cx'] if cx is None else cx)
    resolved_cy = float(RIG_PRESETS[rig]['target_cy'] if cy is None else cy)
    resolved_pick_wb: str | int = (
        ('auto' if str(wb_temp).lower() == 'auto' else int(wb_temp))
        if wb_temp is not None
        else (COLOR_PROFILES[color]['pick_wb'] if color in COLOR_PROFILES else DEFAULT_WB_TEMP)
    )
    summary: dict[str, Any] = {
        'finished': False,
        'abort_reason': None,
        'mode': mode,
        'rig': rig,
        'color': color,
        'pick_wb': resolved_pick_wb,
        'sign': sign,
        'marker_dict': marker_dict,
        'marker_dict_requested': marker_dict,
        'door_detector': door_detector,
        'direction': resolved_direction,
        'target_cx': resolved_cx,
        'target_cy': resolved_cy,
        'wb_restored': False,
        'dry_run': bool(dry_run),
        'wall_s': 0.0,
        'handoff_pose': None,
    }

    session: RobotSession | None = None
    wb_dirty = False

    def _apply_pick_wb() -> None:
        nonlocal wb_dirty
        if not ssh_target:
            return
        set_wb_fn(ssh_target, ssh_config, resolved_pick_wb)
        if resolved_pick_wb == 'auto':
            wb_dirty = False
            summary['wb_restored'] = True
        else:
            wb_dirty = True
            summary['wb_restored'] = False
        if session is not None:
            session._sleep(0.5)

    try:
        if mode not in MODES:
            raise ValueError(f'unsupported mode: {mode}')
        if rig not in RIG_PRESETS:
            raise ValueError(f'unsupported rig: {rig}')
        if color not in COLORS:
            raise ValueError(f'unsupported color: {color} (expected one of {COLORS})')
        if door_detector not in DOOR_DETECTORS:
            raise ValueError(f'unsupported door_detector: {door_detector} (expected one of {DOOR_DETECTORS})')
        if marker_dict not in MARKER_DICTS:
            raise ValueError(f'unsupported marker_dict: {marker_dict} (expected one of {MARKER_DICTS})')
        if int(min_battery_mv) < MIN_BATTERY_FLOOR_MV:
            raise ValueError(f'min_battery_mv={min_battery_mv} is below hardware floor {MIN_BATTERY_FLOOR_MV} mV')
        if float(cap_s) <= 0:
            raise ValueError(f'cap_s must be positive, got {cap_s}')
        if mode == 'pick-and-sign-place' and (sign is None or int(sign) < 0):
            raise ValueError('mode pick-and-sign-place requires non-negative integer --sign')
        if sign is not None and int(sign) < 0:
            raise ValueError(f'--sign must be a non-negative integer, got {sign}')

        validate_rig_preset(rig)

        skip_pick_pose: dict[str, int] | None = None
        if skip_pick:
            if not (mode == 'pick-and-sign-place' or (mode == 'pick-and-door-place' and door_detector == 'carpet')):
                raise ValueError('--skip-pick is supported with pick-and-sign-place or pick-and-door-place (--door-detector carpet)')
            if not handoff_pose_json:
                raise ValueError('--skip-pick requires --handoff-pose JSON with s1 <= 1700')
            skip_pick_pose = parse_handoff_pose_json(handoff_pose_json, rig)

        if calibration and Path(calibration).exists():
            validate_calibration_offset(rig, calibration)

        if dry_run:
            plan = build_dry_run_plan(
                mode=mode,
                rig=rig,
                sign=sign,
                direction=resolved_direction,
                min_battery_mv=min_battery_mv,
                skip_far=skip_far,
                door_detector=door_detector,
                remote_door_script=remote_door_script,
                remote_runtime=remote_runtime,
                remote_ras2_optics=remote_ras2_optics,
                remote_lens=remote_lens,
                stop_distance_cm=stop_distance_cm,
                fwd_step_cm=fwd_step_cm,
            )
            if skip_pick and skip_pick_pose is not None:
                summary['handoff_pose'] = logical_to_raw_handoff_pose(rig, skip_pick_pose)
                if mode == 'pick-and-door-place':
                    summary['planned_steps'] = [
                        'battery_check_ssh',
                        'attach_session_no_init_servos_lock_gripper',
                        'set_wb_auto',
                        'carry_wall_detect_carpet_doorway_gap',
                        'center_and_approach_doorway_no_back_retreat',
                        'soft_place_open_s1_2000_retract_back2',
                        'snap_post_place_doorway.jpg',
                        'restore_auto_wb',
                    ]
                else:
                    summary['planned_steps'] = [
                        'battery_check_ssh',
                        'attach_session_no_init_servos_lock_gripper',
                        'set_wb_auto',
                        f'carry_search_aruco_sign_{sign}',
                        'center_and_gentle_approach',
                        'floor_touch_open_s1_2000_retract',
                        f'snap_post_place_verify_sign{sign}.jpg',
                        'restore_auto_wb',
                    ]
            else:
                summary['handoff_pose'] = plan['handoff_pose']
                summary['planned_steps'] = plan['planned_steps']
            if 'remote_door_cmd' in plan:
                summary['remote_door_cmd'] = plan['remote_door_cmd']
            summary['wb_restored'] = True
            summary['finished'] = True
            return summary

        # Live validation
        if not host:
            raise ValueError('--host is required for live execution')
        if not skip_pick:
            if not calibration:
                raise ValueError('--calibration is required for live execution')
            if not Path(calibration).exists() and adapter_factory is None:
                raise FileNotFoundError(f'calibration file not found: {calibration}')
        if mode == 'pick-and-door-place' and door_detector == 'v2' and not ssh_target:
            raise ValueError('pick-and-door-place (--door-detector v2) requires --ssh-target for Stage 2 remote handoff')

        if ssh_target:
            summary['battery_mv'] = check_battery_fn(ssh_target, ssh_config, int(min_battery_mv))

        adapter = None
        if not skip_pick:
            if adapter_factory is not None:
                adapter = adapter_factory(repo_root, calibration)
            else:
                repo_resolved = str(Path(repo_root).resolve())
                if repo_resolved not in sys.path:
                    sys.path.insert(0, repo_resolved)
                from real_robot.adapter import Sim2RealAdapter
                adapter = Sim2RealAdapter.from_file(calibration)

        preset = RIG_PRESETS[rig]
        do_init = not skip_pick
        if skip_pick and skip_pick_pose is not None:
            init_pose = dict(skip_pick_pose)
        elif mode == 'door-to-pick':
            init_pose = dict(preset['far'])
        else:
            init_pose = dict(preset['near'] if skip_far else preset['far'])

        if session_factory is not None:
            session = session_factory(
                host=host,
                cmd_port=cmd_port,
                cam_port=cam_port,
                init_pwm=init_pose,
                s4_cap=preset['s4_cap'],
                do_init=do_init,
                out_dir=out_path,
                cap_s=cap_s,
            )
        else:
            repo_resolved = str(Path(repo_root).resolve())
            if repo_resolved not in sys.path:
                sys.path.insert(0, repo_resolved)
            session = RobotSession(
                host,
                cmd_port,
                cam_port,
                init_pose,
                preset['s4_cap'],
                do_init,
                out_path,
                cap_s=cap_s,
            )

        if mode == 'door-to-pick':
            # Step 1: Auto WB=1 doorway/sign check
            if ssh_target:
                set_wb_fn(ssh_target, ssh_config, 'auto')
                summary['wb_restored'] = True
            door_check = run_door_check_auto_wb(session, sign, marker_dict=marker_dict)
            summary['door_check'] = door_check
            if door_check.get('marker_dict'):
                summary['marker_dict'] = door_check['marker_dict']
            # Step 2: Switch to color pick WB and run deterministic pick (--skip-far with FAR fallback)
            _apply_pick_wb()
            logical_pwm, hold_info = run_stage1_pick(
                session,
                adapter,
                rig,
                color=color,
                skip_far=True,
                far_fallback=True,
                target_cx=resolved_cx,
                target_cy=resolved_cy,
                skip_hold_check=skip_hold_check,
            )
            summary['pan_hold_check'] = hold_info
            summary['handoff_pose'] = logical_to_raw_handoff_pose(rig, logical_pwm)
            summary['finished'] = True

        elif mode == 'pick':
            _apply_pick_wb()
            logical_pwm, hold_info = run_stage1_pick(
                session,
                adapter,
                rig,
                color=color,
                skip_far=skip_far,
                far_fallback=False,
                target_cx=resolved_cx,
                target_cy=resolved_cy,
                skip_hold_check=skip_hold_check,
            )
            summary['pan_hold_check'] = hold_info
            summary['handoff_pose'] = logical_to_raw_handoff_pose(rig, logical_pwm)
            summary['finished'] = True

        elif mode == 'pick-and-sign-place':
            if skip_pick and skip_pick_pose is not None:
                session.lock_gripper_for_carry()
                summary['handoff_pose'] = logical_to_raw_handoff_pose(rig, skip_pick_pose)
                if ssh_target:
                    set_wb_fn(ssh_target, ssh_config, 'auto')
                    wb_dirty = False
                    summary['wb_restored'] = True
                    session._sleep(0.5)
            else:
                _apply_pick_wb()
                logical_pwm, hold_info = run_stage1_pick(
                    session,
                    adapter,
                    rig,
                    color=color,
                    skip_far=skip_far,
                    far_fallback=False,
                    target_cx=resolved_cx,
                    target_cy=resolved_cy,
                    skip_hold_check=skip_hold_check,
                )
                summary['pan_hold_check'] = hold_info
                summary['handoff_pose'] = logical_to_raw_handoff_pose(rig, logical_pwm)
                # Switch to Auto WB=1 before searching for wall sign (never init_servos / open s1!)
                if ssh_target:
                    set_wb_fn(ssh_target, ssh_config, 'auto')
                    wb_dirty = False
                    summary['wb_restored'] = True
                    session._sleep(0.5)
            sign_res = run_stage2_sign_place(
                session,
                rig,
                int(sign),
                resolved_direction,
                marker_dict=marker_dict,
                target_height_px=target_height_px,
            )
            summary['sign_place'] = sign_res
            if sign_res.get('marker_dict'):
                summary['marker_dict'] = sign_res['marker_dict']
            summary['finished'] = True

        elif mode == 'pick-and-door-place':
            if door_detector == 'carpet':
                if skip_pick and skip_pick_pose is not None:
                    session.lock_gripper_for_carry()
                    summary['handoff_pose'] = logical_to_raw_handoff_pose(rig, skip_pick_pose)
                    if ssh_target:
                        set_wb_fn(ssh_target, ssh_config, 'auto')
                        wb_dirty = False
                        summary['wb_restored'] = True
                        session._sleep(0.5)
                else:
                    _apply_pick_wb()
                    logical_pwm, hold_info = run_stage1_pick(
                        session,
                        adapter,
                        rig,
                        color=color,
                        skip_far=skip_far,
                        far_fallback=False,
                        target_cx=resolved_cx,
                        target_cy=resolved_cy,
                        skip_hold_check=skip_hold_check,
                    )
                    summary['pan_hold_check'] = hold_info
                    summary['handoff_pose'] = logical_to_raw_handoff_pose(rig, logical_pwm)
                    if ssh_target:
                        set_wb_fn(ssh_target, ssh_config, 'auto')
                        wb_dirty = False
                        summary['wb_restored'] = True
                        session._sleep(0.5)
                summary['door_place'] = run_stage2_carpet_door_place(
                    session,
                    rig,
                    resolved_direction,
                    target_width_px=int(door_target_width_px),
                )
                summary['finished'] = True
            else:
                _apply_pick_wb()
                logical_pwm, hold_info = run_stage1_pick(
                    session,
                    adapter,
                    rig,
                    color=color,
                    skip_far=skip_far,
                    far_fallback=False,
                    target_cx=resolved_cx,
                    target_cy=resolved_cy,
                    skip_hold_check=skip_hold_check,
                )
                summary['pan_hold_check'] = hold_info
                assert_gripper_closed(logical_pwm, context='before_door_handoff')
                handoff_pose = logical_to_raw_handoff_pose(rig, logical_pwm)
                summary['handoff_pose'] = handoff_pose

                # Close local client without init_servos, then SIGTERM server so STM32 keeps gripper latched.
                session.close()
                stop_server_fn(ssh_target, ssh_config)

                # Restore Auto WB=1 before Stage 2 doorway tracker.
                set_wb_fn(ssh_target, ssh_config, 'auto')
                wb_dirty = False
                summary['wb_restored'] = True

                remote_cmd = build_remote_door_place_cmd(
                    rig=rig,
                    direction=resolved_direction,
                    handoff_pose=handoff_pose,
                    min_battery_mv=min_battery_mv,
                    remote_door_script=remote_door_script,
                    remote_runtime=remote_runtime,
                    remote_ras2_optics=remote_ras2_optics,
                    remote_lens=remote_lens,
                    stop_distance_cm=stop_distance_cm,
                    fwd_step_cm=fwd_step_cm,
                )
                summary['remote_door_cmd'] = remote_cmd
                remaining_s = max(30.0, float(cap_s) - (time.monotonic() - t_start))
                rc, stdout, stderr = run_door_fn(ssh_target, ssh_config, remote_cmd, remaining_s)
                stage2_out: dict[str, Any] = {'rc': rc, 'stdout_tail': stdout[-1000:], 'stderr_tail': stderr[-500:]}
                lines = [ln.strip() for ln in stdout.splitlines() if ln.strip()]
                if lines and lines[-1].startswith('{'):
                    try:
                        stage2_out['parsed'] = json.loads(lines[-1])
                    except json.JSONDecodeError:
                        pass
                (out_path / 'stage2_door_result.json').write_text(json.dumps(stage2_out, indent=2) + '\n')
                summary['stage2_door_rc'] = rc
                if rc != 0:
                    raise RuntimeError(f'Stage 2 track_door_segment_v2.py failed (rc={rc}): {stderr.strip()[-200:]}')
                summary['finished'] = True

    except PickVerifyFailedError as exc:
        summary['pan_hold_check'] = exc.hold_info
        summary['abort_reason'] = 'pick_verify_failed'
        summary['finished'] = False
    except WallContactStallError as exc:
        summary['abort_reason'] = 'wall_contact_stall'
        summary['wall_stall_detail'] = str(exc)
        summary['finished'] = False
    except Exception as exc:
        summary['abort_reason'] = str(exc)
        summary['finished'] = False
    finally:
        if session is not None:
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
                # No SSH target -> WB was never changed from Auto.
                summary['wb_restored'] = True

        summary['wall_s'] = round(time.monotonic() - t_start, 2)
        (out_path / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')

    return summary


# ---- CLI --------------------------------------------------------------------------------------

def _non_negative_int(value: str) -> int:
    iv = int(value)
    if iv < 0:
        raise argparse.ArgumentTypeError(f'expected non-negative integer, got {value}')
    return iv


def _wb_mode_arg(value: str) -> str | int:
    if value.strip().lower() == 'auto':
        return 'auto'
    iv = int(value)
    if not 2000 <= iv <= 8000:
        raise argparse.ArgumentTypeError(f'WB Kelvin must be in 2000..8000 or "auto", got {value}')
    return iv


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description='Unified CLI executor for all 4 green-room physical skills (ras1/ras2/ugrp1).'
    )
    ap.add_argument(
        'mode_pos',
        nargs='?',
        choices=MODES,
        default=None,
        metavar='MODE',
        help=f'Skill mode (positional): {", ".join(MODES)}',
    )
    ap.add_argument(
        '--mode',
        dest='mode_opt',
        choices=MODES,
        default=None,
        help=f'Skill mode (flag form): {", ".join(MODES)}',
    )
    ap.add_argument('--rig', choices=sorted(RIG_PRESETS), required=True)
    ap.add_argument('--color', choices=COLORS, default='red', help='Target cube color: red (default), blue, yellow, or green')
    ap.add_argument('--host', default=None, help='Robot IP/hostname (required for live runs)')
    ap.add_argument('--cmd-port', type=int, default=8765)
    ap.add_argument('--cam-port', type=int, default=8766)
    ap.add_argument('--ssh-target', default=None, help='Optional SSH alias for battery/WB/Stage-2')
    ap.add_argument('--ssh-config', default=None, help='Optional SSH config file path')
    ap.add_argument('--calibration', default=None, help='Calibration JSON path')
    ap.add_argument('--repo-root', default=REPO_ROOT_DEFAULT, help='Repo root containing real_robot/')
    ap.add_argument('--sign', type=_non_negative_int, default=None, help='Marker sign ID (non-negative int, e.g. 0, 1, 2, 11, 12, 13)')
    ap.add_argument('--marker-dict', choices=MARKER_DICTS, default='auto', help='Marker dictionary: auto (apriltag36h11 + 4x4_50), apriltag36h11, or 4x4_50')
    ap.add_argument('--door-detector', choices=DOOR_DETECTORS, default='carpet', help='Doorway detector for pick-and-door-place: carpet (default, stays on server) or v2 (remote track_door_segment_v2.py)')
    ap.add_argument('--door-target-width-px', type=int, default=DEFAULT_DOOR_TARGET_WIDTH_PX, help=f'Target doorway opening width in px for carpet detector standoff (default: {DEFAULT_DOOR_TARGET_WIDTH_PX})')
    ap.add_argument('--direction', choices=DIRECTIONS, default=None, help='Search direction (default: left for ras1/ugrp1, right for ras2)')
    ap.add_argument('--out-dir', default='./green_room_out', help='Output directory (writes summary.json)')
    ap.add_argument('--min-battery-mv', type=int, default=MIN_BATTERY_FLOOR_MV, help='Battery cutoff mV (>= 6850)')
    ap.add_argument('--skip-far', action='store_true', help='Skip FAR pan search and start in NEAR pose')
    ap.add_argument('--skip-pick', action='store_true', help='Skip Stage 1 pick and carry already-held cube (pick-and-sign-place; requires --handoff-pose; no init_servos)')
    ap.add_argument('--handoff-pose', default=None, help='JSON logical PWM {"1":..,"3":..,"4":..,"5":..,"6":..} latched on robot (for --skip-pick)')
    ap.add_argument('--dry-run', action='store_true', help='Validate config/plan and write summary.json without robot contact')
    ap.add_argument('--cap-s', type=float, default=240.0, help='Wall-time cap in seconds (default: 240)')
    ap.add_argument('--wb-temp', type=_wb_mode_arg, default=None, help='Override pick WB ("auto" or Kelvin e.g. 3800; default: red=3800, blue/yellow/green=auto)')
    ap.add_argument('--cx', type=float, default=None, help='NEAR_ALIGN target cx in warped px (default: rig preset: ras1=328, ras2=270, ugrp1=328)')
    ap.add_argument('--cy', type=float, default=None, help='NEAR_ALIGN target cy in warped px (default: rig preset: ras1=398, ras2=386, ugrp1=365)')
    ap.add_argument('--skip-hold-check', action='store_true', help='Skip automatic pan-hold verification after Stage 1 pick (debug only)')
    ap.add_argument('--sign-target-height-px', type=float, default=DEFAULT_SIGN_TARGET_HEIGHT_PX, help=f'Target marker height in px before floor-touch (default: {DEFAULT_SIGN_TARGET_HEIGHT_PX:.0f} for 80mm tags at ~25-30cm standoff)')
    ap.add_argument('--remote-door-script', default=REMOTE_DOOR_SCRIPT_DEFAULT)
    ap.add_argument('--remote-runtime', default=REMOTE_RUNTIME_DEFAULT)
    ap.add_argument('--remote-ras2-optics', default=REMOTE_RAS2_OPTICS_DEFAULT)
    ap.add_argument('--remote-lens', default=None)
    ap.add_argument('--stop-distance-cm', type=float, default=None)
    ap.add_argument('--fwd-step-cm', type=float, default=None)
    ap.add_argument('--pick-policy', choices=('deterministic', 'act'), default='deterministic',
                    help='Stage-1 pick policy: deterministic (default) or act (3-color ACT via act_3color_pick.py)')
    ap.add_argument('--act-python', default=os.environ.get('UGRP_ACTOR_PYTHON', sys.executable),
                    help='Python venv with torch+lerobot used when --pick-policy act')
    ap.add_argument('--act-model', default=os.environ.get('UGRP_ACT_MODEL', str(Path.home() / 'models/solo-act-model-wide1-histmask-seg-step8000/actor')),
                    help='ACT actor checkpoint dir used when --pick-policy act')
    return ap


def resolve_mode(ap: argparse.ArgumentParser, args: argparse.Namespace) -> str:
    if args.mode_pos and args.mode_opt and args.mode_pos != args.mode_opt:
        ap.error(f'conflicting modes: positional={args.mode_pos!r} vs --mode={args.mode_opt!r}')
    mode = args.mode_pos or args.mode_opt
    if not mode:
        ap.error('skill mode is required (pass positional MODE or --mode MODE)')
    return mode


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    mode = resolve_mode(ap, args)
    if args.pick_policy == 'act' and not args.skip_pick:
        act_script = Path(__file__).resolve().with_name('act_3color_pick.py')
        act_mode = 'pick' if mode == 'door-to-pick' else mode
        cmd = [
            args.act_python, str(act_script), act_mode,
            '--rig', args.rig, '--color', args.color,
            '--cmd-port', str(args.cmd_port), '--cam-port', str(args.cam_port),
            '--repo-root', str(args.repo_root), '--model', str(args.act_model),
            '--marker-dict', args.marker_dict, '--door-detector', args.door_detector,
            '--door-target-width-px', str(args.door_target_width_px),
            '--out-dir', str(args.out_dir), '--min-battery-mv', str(args.min_battery_mv),
            '--cap-s', str(args.cap_s),
        ]
        if args.host:
            cmd += ['--host', args.host]
        if args.ssh_target:
            cmd += ['--ssh-target', args.ssh_target]
        if args.ssh_config:
            cmd += ['--ssh-config', args.ssh_config]
        if args.calibration:
            cmd += ['--calibration', args.calibration]
        if args.sign is not None:
            cmd += ['--sign', str(args.sign)]
        if args.direction:
            cmd += ['--direction', args.direction]
        if args.cx is not None:
            cmd += ['--cx', str(args.cx)]
        if args.cy is not None:
            cmd += ['--cy', str(args.cy)]
        if args.skip_far:
            cmd.append('--skip-far')
        if args.skip_hold_check:
            cmd.append('--skip-hold-check')
        if args.dry_run:
            cmd.append('--dry-run')
        return int(subprocess.run(cmd).returncode)
    summary = execute_skill(
        mode=mode,
        rig=args.rig,
        host=args.host,
        cmd_port=args.cmd_port,
        cam_port=args.cam_port,
        ssh_target=args.ssh_target,
        ssh_config=args.ssh_config,
        calibration=args.calibration,
        repo_root=args.repo_root,
        sign=args.sign,
        color=args.color,
        marker_dict=args.marker_dict,
        door_detector=args.door_detector,
        door_target_width_px=args.door_target_width_px,
        direction=args.direction,
        out_dir=args.out_dir,
        min_battery_mv=args.min_battery_mv,
        skip_far=args.skip_far,
        skip_pick=args.skip_pick,
        handoff_pose_json=args.handoff_pose,
        dry_run=args.dry_run,
        cap_s=args.cap_s,
        wb_temp=args.wb_temp,
        cx=args.cx,
        cy=args.cy,
        skip_hold_check=args.skip_hold_check,
        target_height_px=args.sign_target_height_px,
        remote_door_script=args.remote_door_script,
        remote_runtime=args.remote_runtime,
        remote_ras2_optics=args.remote_ras2_optics,
        remote_lens=args.remote_lens,
        stop_distance_cm=args.stop_distance_cm,
        fwd_step_cm=args.fwd_step_cm,
    )
    print(json.dumps(summary), flush=True)
    return 0 if summary['finished'] and summary['abort_reason'] is None else 1


if __name__ == '__main__':
    raise SystemExit(main())
