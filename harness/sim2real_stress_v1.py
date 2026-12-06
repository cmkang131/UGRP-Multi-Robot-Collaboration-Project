"""sim2real_stress_v1: opt-in MuJoCo evaluation helpers for real-robot stress suites.

Evaluation side only, DEFAULT OFF. Supports:
1. Target box physical scaling in MuJoCo XML (e.g. 30x30x30 mm real cube vs 34x40x32 mm sim box).
2. Stripping the simulator's fisheye black lens corners to gray (128,128,128) to replicate
   real_robot/camera_warp.py's borderValue=(128,128,128) for closed-loop UGRP_SEG5_SIM_RIM A/B tests.
3. Wrapping AlignOnlyApproach's FaceAligner estimate() contact_x_m offset to sweep true handover
   standoff distances (e.g. 16/17/18/20 cm) without modifying face_align.py.
4. Post-episode metrics & safety aggregation (lift, full success, arm reach, gripper close,
   handover truth + seg5 A/cy/rim, and pre-ACT approach bump / finger-contact safety).
"""
from __future__ import annotations

import collections
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import statistics as st
import xml.etree.ElementTree as ET

import numpy as np

SIM_BOX_HALF_M = (0.017, 0.020, 0.016)
REAL_CUBE_HALF_M = (0.015, 0.015, 0.015)
NOMINAL_ALIGNER_TRUE_STOP_M = 0.208


def parse_box_size_mm(spec: str | tuple[float, float, float] | list[float]) -> tuple[float, float, float]:
    """Parse 'L,W,H' (or single 'S' for cube) in millimetres into MuJoCo half-extents in metres."""
    if isinstance(spec, (tuple, list)):
        vals = [float(x) for x in spec]
    else:
        parts = [p.strip() for p in str(spec).split(',') if p.strip()]
        if len(parts) == 1:
            parts = parts * 3
        vals = [float(p) for p in parts]
    if len(vals) != 3 or any(not math.isfinite(v) or not 10.0 <= v <= 80.0 for v in vals):
        raise ValueError(f'box_size_mm must be 1 or 3 finite values in [10, 80] mm, got {spec!r}')
    return tuple(v / 2000.0 for v in vals)


def scale_target_box_xml(xml: str, body_name: str, half_extents_m: tuple[float, float, float]) -> str:
    """Scale target box geom half-extents and sit the body flush on z=0 in MuJoCo XML."""
    hx, hy, hz = (float(v) for v in half_extents_m)
    if any(not math.isfinite(v) or v <= 0.0 for v in (hx, hy, hz)):
        raise ValueError(f'invalid half_extents_m {half_extents_m!r}')
    root = ET.fromstring(xml)
    found_body = None
    for body in root.iter('body'):
        if body.get('name') == body_name:
            found_body = body
            break
    if found_body is None:
        raise ValueError(f'target body {body_name!r} not found in scene XML')
    pos_str = found_body.get('pos')
    if pos_str:
        pos = [float(x) for x in pos_str.split()]
        if len(pos) == 3:
            pos[2] = hz
            found_body.set('pos', f'{pos[0]:.6g} {pos[1]:.6g} {pos[2]:.6g}')
    scaled_geoms = 0
    for geom in found_body.findall('geom'):
        gtype = (geom.get('type') or 'sphere').strip().lower()
        if gtype == 'box' and geom.get('size'):
            geom.set('size', f'{hx:.6g} {hy:.6g} {hz:.6g}')
            scaled_geoms += 1
    if scaled_geoms == 0:
        raise ValueError(f'no box geom found under body {body_name!r}')
    return ET.tostring(root, encoding='unicode')


@lru_cache(maxsize=1)
def _sim_rim_mask_640() -> np.ndarray:
    """Return the (480, 640) bool mask of out-of-FOV pixels in the simulator's fisheye remap."""
    import cv2
    from harness.seg_frontend_v1 import _SIM_RIM_D, _SIM_RIM_H, _SIM_RIM_K, _SIM_RIM_W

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
    mask = warped < 128
    mask.setflags(write=False)
    return mask


def strip_sim_camera_rim(jpeg: bytes, *, fill_bgr: tuple[int, int, int] = (128, 128, 128),
                         jpeg_quality: int = 90) -> bytes:
    """Replace the simulator's fisheye black lens corners with gray (matching SimCameraWarp)."""
    import cv2

    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if img is None or img.shape != (480, 640, 3):
        raise ValueError(f'expected 640x480 JPEG, got {None if img is None else img.shape}')
    out = img.copy()
    out[_sim_rim_mask_640()] = fill_bgr
    ok, buf = cv2.imencode('.jpg', out, [int(cv2.IMWRITE_JPEG_QUALITY), int(jpeg_quality)])
    if not ok:
        raise RuntimeError('failed to encode gray-corner JPEG')
    return buf.tobytes()


def wrap_aligner_target_distance(approach, target_m: float, *,
                                 nominal_true_m: float = NOMINAL_ALIGNER_TRUE_STOP_M) -> float:
    """Shift FaceAligner's contact_x_m estimate so it converges at `target_m` without editing face_align.py."""
    target_m = float(target_m)
    if not math.isfinite(target_m) or not 0.12 <= target_m <= 0.26:
        raise ValueError(f'handover_distance_m must be in [0.12, 0.26] m, got {target_m!r}')
    delta = float(nominal_true_m) - target_m
    align_mod = getattr(approach, 'align_mod', None)
    if align_mod is None or not hasattr(align_mod, 'estimate'):
        raise ValueError('approach must expose align_mod.estimate')
    orig_estimate = getattr(align_mod, '_ugrp_orig_estimate', align_mod.estimate)
    align_mod._ugrp_orig_estimate = orig_estimate

    def shifted_estimate(jpeg, kind, posture, previous=None):
        res = orig_estimate(jpeg, kind, posture, previous)
        if res.get('valid') and 'contact_x_m' in res:
            res = dict(res)
            res['contact_x_m'] = float(res['contact_x_m']) + delta
        return res

    align_mod.estimate = shifted_estimate
    approach.D_STOP_M = target_m
    return delta


def _wrap_deg(rad: float) -> float:
    return math.degrees((rad + math.pi) % (2.0 * math.pi) - math.pi)


def _wrap90_deg(rad: float) -> float:
    return math.degrees((rad + math.pi / 4.0) % (math.pi / 2.0) - math.pi / 4.0)


def _pose_errors_mm_deg(pose_row: dict) -> dict:
    bx, by, bh = pose_row['base']
    cx, cy = pose_row['cargo'][:2]
    dx, dy = cx - bx, cy - by
    fwd_mm = (math.cos(bh) * dx + math.sin(bh) * dy) * 1000.0
    base_lat_mm = (-math.sin(bh) * dx + math.cos(bh) * dy) * 1000.0
    yaw_deg = _wrap90_deg(float(pose_row['cargo_yaw']) - float(bh))
    out = {'fwd_mm': fwd_mm, 'base_lat_mm': base_lat_mm, 'yaw_deg': yaw_deg}
    fingers = pose_row.get('fingers')
    if fingers and len(fingers) >= 2:
        fx = 0.5 * (fingers[0][0] + fingers[1][0])
        fy = 0.5 * (fingers[0][1] + fingers[1][1])
        fdx, fdy = cx - fx, cy - fy
        out['finger_lat_mm'] = (-math.sin(bh) * fdx + math.cos(bh) * fdy) * 1000.0
    else:
        out['finger_lat_mm'] = base_lat_mm
    return out


def _inspect_handover_seg5(jpg_path: Path, kind: str, seg5_env: dict | None = None) -> dict:
    import cv2
    from harness.seg_frontend_v1 import segment

    img = cv2.imread(str(jpg_path))
    if img is None:
        return {}
    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    rgb320 = cv2.resize(rgb, (320, 240), interpolation=cv2.INTER_AREA)
    old = {}
    if seg5_env:
        for k, v in seg5_env.items():
            old[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(v)
    try:
        seg = segment(np.ascontiguousarray(rgb320.transpose(2, 0, 1)), kind).transpose(1, 2, 0)
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    tgt = (seg[:, :, 0] == 255) & (seg[:, :, 1] == 0) & (seg[:, :, 2] == 0)
    blk = (seg[:, :, 0] == 0) & (seg[:, :, 1] == 0) & (seg[:, :, 2] == 0)
    ys, xs = np.where(tgt)
    return {
        'handover_seg5_area_640': int(tgt.sum()) * 4,
        'handover_seg5_cx': float(xs.mean()) * 2.0 if len(xs) else None,
        'handover_seg5_cy': float(ys.mean()) * 2.0 if len(ys) else None,
        'handover_seg5_black_px': int(blk.sum()),
    }


def summarize_episode(ep_dir: Path, *, seg5_env: dict | None = None) -> dict:
    """Extract lift, grasp execution, handover geometry/seg5, and approach-bump safety for one episode."""
    ep_dir = Path(ep_dir)
    summary = json.loads((ep_dir / 'summary.json').read_text())
    plan = json.loads((ep_dir / 'plan.json').read_text())
    cmds = [json.loads(l) for l in (ep_dir / 'commands.jsonl').read_text().splitlines() if l.strip()]
    evals = ([json.loads(l) for l in (ep_dir / 'eval-only.jsonl').read_text().splitlines() if l.strip()]
             if (ep_dir / 'eval-only.jsonl').exists() else [])
    poses = ([json.loads(l) for l in (ep_dir / 'pose.jsonl').read_text().splitlines() if l.strip()]
             if (ep_dir / 'pose.jsonl').exists() else [])

    kind = summary.get('object_kind') or plan.get('object_kind') or plan.get('kind')
    ap = summary.get('approach_survey_v1') or {}
    al = ap.get('alignment') or {}
    first_act_idx = next((i for i, r in enumerate(cmds) if r.get('source', 'act') == 'act'), None)
    t0 = cmds[0]['command']['t'] if cmds else 0.0
    align_s = (cmds[first_act_idx]['command']['t'] - t0) if first_act_idx is not None else float(summary.get('sim_s', 0.0))

    # Grasp execution metrics across ACT ticks
    act_cmds = [r['command'] for r in cmds if r.get('source', 'act') == 'act']
    max_p3 = max((int(cm['pwm']['3']) for cm in act_cmds), default=0)
    min_p4 = min((int(cm['pwm']['4']) for cm in act_cmds), default=9999)
    max_p5 = max((int(cm['pwm']['5']) for cm in act_cmds), default=0)
    min_p1 = min((int(cm['pwm']['1']) for cm in act_cmds), default=9999)
    arm_reached = bool(act_cmds) and (max_p3 >= 650 and min_p4 <= 2100 and max_p5 >= 1900)
    gripper_closed = bool(act_cmds) and (min_p1 <= 1700)

    # First close tick (gripper PWM ch1 < 1700)
    close_idx = next((i for i, r in enumerate(cmds)
                      if r.get('source', 'act') == 'act' and int(r['command']['pwm']['1']) < 1700), None)

    # Finger forces and pre-ACT approach contact / bump safety
    max_force = 0.0
    approach_contact_ticks = 0
    approach_min_ext_gap = None
    for i, ev in enumerate(evals):
        forces = ev.get('forces') or [0.0, 0.0]
        fmax = max(float(x) for x in forces)
        if fmax > max_force:
            max_force = fmax
        if first_act_idx is None or i < first_act_idx:
            if fmax > 0.05:
                approach_contact_ticks += 1
            for ec in ev.get('external_contacts') or ():
                g = float(ec['gap_m'])
                if approach_min_ext_gap is None or g < approach_min_ext_gap:
                    approach_min_ext_gap = g

    out = {
        'seed': int(summary.get('seed', plan.get('seed', -1))),
        'object_kind': kind,
        'lift_success': bool(summary.get('lift_success')),
        'full_success': bool(summary.get('physical_success')),
        'failure_reason': summary.get('failure_reason'),
        'align_reason': al.get('reason'),
        'align_s': round(float(align_s), 2),
        'align_pulses': len(al.get('pulses') or ()),
        'sim_s': round(float(summary.get('sim_s', 0.0)), 2),
        'arm_reached': arm_reached,
        'gripper_closed': gripper_closed,
        'max_finger_force_N': round(max_force, 3),
        'approach_finger_contact_ticks': approach_contact_ticks,
        'approach_min_ext_gap_m': round(approach_min_ext_gap, 4) if approach_min_ext_gap is not None else None,
        'approach_bump_mm': None,
        'approach_bump_detected': False,
    }

    if poses:
        c0 = poses[0]['cargo'][:2]
        pre_end = first_act_idx if first_act_idx is not None else len(poses)
        bump_mm = max(
            (math.hypot(p['cargo'][0] - c0[0], p['cargo'][1] - c0[1]) * 1000.0 for p in poses[:max(1, pre_end)]),
            default=0.0,
        )
        out['approach_bump_mm'] = round(bump_mm, 2)
        out['approach_bump_detected'] = bump_mm > 5.0
        if first_act_idx is not None and first_act_idx < len(poses):
            he = _pose_errors_mm_deg(poses[first_act_idx])
            out['handover_fwd_mm'] = round(he['fwd_mm'], 2)
            out['handover_finger_lat_mm'] = round(he['finger_lat_mm'], 2)
            out['handover_yaw_deg'] = round(he['yaw_deg'], 2)
        if close_idx is not None and close_idx < len(poses):
            ce = _pose_errors_mm_deg(poses[close_idx])
            out['close_finger_lat_mm'] = round(ce['finger_lat_mm'], 2)

    if first_act_idx is not None:
        # Runner writes rgb/<rid>/<tick:06d>.jpg
        rid = plan.get('robot_id', 'r1')
        jpg_cand = ep_dir / 'rgb' / rid / f'{first_act_idx:06d}.jpg'
        if jpg_cand.exists() and kind in ('red', 'cyan'):
            out.update(_inspect_handover_seg5(jpg_cand, kind, seg5_env=seg5_env))

    return out


def _wilson95(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (float('nan'), float('nan'))
    p = k / n
    d = 1.0 + z * z / n
    c = (p + z * z / (2.0 * n)) / d
    h = z * math.sqrt(p * (1.0 - p) / n + z * z / (4.0 * n * n)) / d
    return (round(c - h, 3), round(c + h, 3))


def _med(xs: list[float]) -> float | None:
    vals = [float(x) for x in xs if x is not None and math.isfinite(float(x))]
    return round(st.median(vals), 2) if vals else None


def aggregate_condition(rows: list[dict]) -> dict:
    """Aggregate per-episode dicts into a summary dict for one experimental condition."""
    n = len(rows)
    lift_k = sum(1 for r in rows if r.get('lift_success'))
    full_k = sum(1 for r in rows if r.get('full_success'))
    arm_k = sum(1 for r in rows if r.get('arm_reached'))
    close_k = sum(1 for r in rows if r.get('gripper_closed'))
    bump_k = sum(1 for r in rows if r.get('approach_bump_detected'))
    contact_k = sum(1 for r in rows if int(r.get('approach_finger_contact_ticks', 0)) > 0)
    by_color = collections.defaultdict(lambda: [0, 0])
    for r in rows:
        by_color[r.get('object_kind', 'unknown')][0] += int(bool(r.get('lift_success')))
        by_color[r.get('object_kind', 'unknown')][1] += 1
    return {
        'n': n,
        'lift_k': lift_k,
        'lift_wilson95': list(_wilson95(lift_k, n)),
        'full_k': full_k,
        'arm_reached_k': arm_k,
        'gripper_closed_k': close_k,
        'by_color_lift': {k: f'{v[0]}/{v[1]}' for k, v in sorted(by_color.items())},
        'align_reasons': dict(collections.Counter(r.get('align_reason') for r in rows)),
        'failure_reasons': dict(collections.Counter(r.get('failure_reason') for r in rows)),
        'align_s_med': _med([r.get('align_s') for r in rows]),
        'handover_fwd_mm_med': _med([r.get('handover_fwd_mm') for r in rows]),
        'handover_abs_lat_mm_med': _med([abs(r['handover_finger_lat_mm']) for r in rows if 'handover_finger_lat_mm' in r]),
        'handover_abs_yaw_deg_med': _med([abs(r['handover_yaw_deg']) for r in rows if 'handover_yaw_deg' in r]),
        'handover_seg5_area_640_med': _med([r.get('handover_seg5_area_640') for r in rows]),
        'handover_seg5_cy_med': _med([r.get('handover_seg5_cy') for r in rows]),
        'max_finger_force_N_med': _med([r.get('max_finger_force_N') for r in rows]),
        'approach_bump_k': bump_k,
        'approach_bump_mm_med': _med([r.get('approach_bump_mm') for r in rows]),
        'approach_finger_contact_k': contact_k,
    }
