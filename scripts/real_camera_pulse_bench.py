#!/usr/bin/env python3
"""Short-pulse wheel bench, camera-measured (T03b): what do 0.03-0.10 s pulses really do on the robot?

Derived from the T03 camera bench (run_ugrp1_t03_bench.py, not tracked in this repo: paired
+dir/-dir pulses, 30 mm red cube on the white desk, POSE_BENCH posture). Differences, each on purpose:

* Pulses go through ``real_robot.executor.Executor`` (apply + poll), the path ACT commands take:
  4 paced motor writes, per-wheel deadlines, per-wheel stop writes. ``pulse_scale`` is forced to 1, so
  ``pulse_s`` is the commanded wheel-on time, not the sim duration times the hand-set scale.
  Set ``exec``: sim value 0.35 mapped by the robot's calibration (ugrp1: board 35/39/36/38).
  Set ``uni40``: all four wheels at board speed 40 (T03 comparable speed).
* One legacy anchor block (uniform board 35 and 40, 0.10 s forward/back, the T03 ``pulse()`` function)
  must reproduce T03 (15.3 / 20.1 mm); if it does not, the rig or battery changed and the rest is suspect.
* Pose per pulse is solved as a rigid motion (dx, dy, dyaw) from the cube's ground-projected bottom edge
  (midpoint + edge angle). The T03 ``dyaw`` is the change of the centroid bearing seen from the camera,
  which sits 0.12 m ahead of the base: it is inflated by parallax (a pure rotation of 0.134 rad reads
  0.242 rad) and a forward step toward an off-axis cube reads as "yaw". The T03 columns are kept as
  ``dx_mm, dy_mm, dyaw_rad`` for comparison; the rigid solution is ``rx_mm, ry_mm, ryaw_rad``.
* Camera model per robot (ROBOT_BENCH, chosen by the calibration file's robot_id; ugrp1: pitch +8.0 deg, stock
  K; ras2: pitch 14.0 deg, focal 516 px; ``--pitch-offset-deg`` / ``--focal-px`` override) is applied at
  measurement time, and the raw bottom contour of every observation is stored, so a later recalibration
  needs no new run (T03 stored neither, and its calibrated CSV can only be reproduced approximately).
* Seeded block-randomised order (pulse lengths interleaved inside every block) plus null trials (no pulse),
  so battery sag does not line up with pulse length and the camera noise floor is measured.
* Drift guard: the robot is only pulsed in +/- pairs but pairs do not cancel exactly (T03: strafe pair about
  3 mm, rotation pair about 2.5 mm). When the cube leaves the validated zone the script stops and asks for a
  manual reset. It never drives to recentre itself.

    python3 scripts/real_camera_pulse_bench.py plan                    # table + time estimate, no I/O
    python3 scripts/real_camera_pulse_bench.py dry-run --out DIR       # whole pipeline on a synthetic rig
    python3 scripts/real_camera_pulse_bench.py look --hardware --calibration configs/real_robot/ras2.json --out DIR
    python3 scripts/real_camera_pulse_bench.py run --hardware --calibration configs/real_robot/ugrp1.json --out DIR

``look`` puts the arm in POSE_BENCH, looks at the cube once and reports where it is and whether the camera model
reads the 30 mm cube as 30 mm; it never writes a wheel command.

``look`` and ``run`` talk to the real board and camera and only start with ``--hardware``. Stop the command
server and the camera service first (they own the camera and the I2C address). Pulses are <= 0.15 s; every
exit writes all four motors 0, including SIGHUP and SIGTERM (a dropped SSH link) in ``run``.
"""
from __future__ import annotations

import argparse
import csv
import dataclasses
import importlib.util
import json
import math
import random
import signal
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from real_robot import calibration as cal_mod  # noqa: E402
from real_robot.boards import FakeBoard  # noqa: E402
from real_robot.executor import Executor, classify_pulse_motion  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    'bench_gp', ROOT / 'solo_pipeline' / 'harness' / 'approach_survey_v1_parts' / 'ground_projection.py')
gp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gp)

POSE_UGRP1 = {1: 2000, 3: 500, 4: 2320, 5: 1320, 6: 1500}
POSE_BENCH = dict(POSE_UGRP1)  # set_camera_model rewrites it IN PLACE (default arguments and gp calls keep using this object)
PITCH_OFFSET_DEG = 8.0  # ugrp1, 30 mm cube: camera_pitch_diag.json (bot edge 30.38 mm, top edge 29.48 mm)
GP_K_DEFAULT = np.array(gp.K, dtype=float).copy()  # ground_projection's stock intrinsics (fx 619.5); focal overrides start from it
CUBE_MM = 30.0
# Per robot, keyed by the calibration file's robot_id. Nothing here is read from the calibration JSON: the
# `camera` block of ras2.json (f_real 450, pitch_offset_deg 14) feeds SimCameraWarp, and ugrp1.json's pitch 0.0 does
# not describe the 8.0 below, so the two files do not share a meaning. Every value is a starting point that
# the `look` mode checks against the real cube before any pulse (it prints the bottom-edge width, 30 mm if the model is right).
ROBOT_BENCH = {
    'ugrp1': {
        'pitch_offset_deg': PITCH_OFFSET_DEG, 'focal_px': None,  # None: ground_projection's stock K
        'camera_source': 'ugrp1 camera_pitch_diag.json: 30 mm cube bottom edge 30.38 mm at the bench posture, stock K',
        # T03 forward 0.10 s, board speed 35 / 40: the contact-proxy column dx_mm of the T03 CSV
        'anchors_mm': {'uni35': 15.3, 'uni40': 20.1},
        'anchor_source': 'T03 ugrp1 dx_mm (contact proxy)',
        'expect': 'T03 bench: centre pixel about (242, 252), about 260 mm ahead',
        'posture': POSE_UGRP1, 'home': (0.2606, 0.0248),  # `home`: where the dry-run rig puts the cube (front face, left)
    },
    'ras2': {
        'pitch_offset_deg': 14.0, 'focal_px': 516.0,
        'camera_source': 'ras2 camera_pitch_diag.json: focal 516 px from the servo bench, pitch 14.0 deg makes a 30 mm cube '
                         '30.0 mm wide at the FAR posture (servo 3 = 740), the posture of the 11/25 T03-ras2 bench, used here',
        # T03-ras2 bench_area30mm.csv, forward 0.10 s median: the cube's own pixel size sets the scale, so these do not
        # depend on the pitch value
        'anchors_mm': {'uni35': 9.265, 'uni40': 13.925},
        'anchor_source': 'T03-ras2 bench_area30mm.csv (area-based scale)',
        # T03-ras2 saw the cube with its lowest row at 324 px = front face 365 mm (its 0.61 m was the model with no pitch
        # correction). 320 mm is closer: on the rig the lateral and yaw errors of the edge fit are about half as large.
        'expect': 'ras2 far posture: centre pixel about (288, 342), lowest row about 378, front edge about 320 mm ahead',
        'posture': {1: 2000, 3: 740, 4: 2320, 5: 1320, 6: 1500}, 'home': (0.32, 0.0), 'place_mm': (290, 380),
    },
}
CAMERA = {'pitch_offset_deg': PITCH_OFFSET_DEG, 'focal_px': None}  # what set_camera_model applied last


def set_camera_model(pitch_offset_deg, focal_px=None, posture=None):
    """Apply the camera model to ground_projection: pitch offset, fx = fy = focal_px (None: stock K), arm posture."""
    new = dict(POSE_UGRP1 if posture is None else posture)  # copy first: `posture` may be POSE_BENCH itself
    POSE_BENCH.clear()
    POSE_BENCH.update(new)
    K = GP_K_DEFAULT.copy()
    if focal_px is not None:
        K[0, 0] = K[1, 1] = float(focal_px)
    gp.K = K
    gp.set_camera_pitch_offset_deg(float(pitch_offset_deg))
    CAMERA.update(pitch_offset_deg=float(pitch_offset_deg), focal_px=None if focal_px is None else float(focal_px))


def camera_tag():
    return (f"camera_pitch{CAMERA['pitch_offset_deg']:g}deg" + ('' if CAMERA['focal_px'] is None else f"_f{CAMERA['focal_px']:g}px")
            + ('' if POSE_BENCH == POSE_UGRP1 else f"_servo3_{POSE_BENCH[3]}"))


def resolve_camera(robot_id, pitch_flag=None, focal_flag=None):
    """(pitch, focal, entry): explicit flags win, then the robot's table row. Unknown robot and no pitch flag: ValueError."""
    entry = ROBOT_BENCH.get(robot_id)
    pitch = pitch_flag if pitch_flag is not None else (entry or {}).get('pitch_offset_deg')
    focal = focal_flag if focal_flag is not None else (entry or {}).get('focal_px')
    if pitch is None:
        raise ValueError(f'no camera entry for robot_id {robot_id!r}: pass --pitch-offset-deg (and --focal-px if its '
                         f'focal length is not the stock {GP_K_DEFAULT[0, 0]:.0f} px)')
    return float(pitch), None if focal is None else float(focal), entry


DURATIONS = (0.03, 0.04, 0.06, 0.10)
SIM_VALUE = 0.35  # the wheel value the teacher issues; the executor maps every 0.33-0.40 to the same board speeds
SAT_MIN = 130  # T03 red mask saturation floor
SETTLE_S = 0.35  # T03: wait after a pulse before looking (coast + camera lag)
# Drift zone, measured on the cube contact against the position at the last reset.
# 20 mm: T03 y_bot moves 29 px per 15 mm step (311 -> 340 of 480 rows), so +-20 mm keeps the cube >120 px from
# the bottom border; sideways the T03 blob sat 178 px from the left border. 0.10 rad: the edge fit and the
# rigid solve are small-angle (sin x = x within 0.2% at 0.10 rad).
# Squareness of the cube at a reset. The edge model needs the front face roughly parallel to the robot's wheel axis:
# at 0.12 rad the side face is 30 mm * sin(0.12) = 3.6 mm wide = 9 px of 85, inside the trimmed 25% at each end.
# A cube turned 25 deg (the T03 start frame) gives a V-shaped envelope: tilt 0.28 rad and a line-fit rms of several mm.
SQUARE_LIMIT_RAD = 0.12
EDGE_RMS_LIMIT_MM = 1.0  # a straight 30 mm edge fits to 0.1-0.3 mm in the synthetic rig; a V or a ramp gives 3 mm or more
DRIFT_LIMIT_MM = 20.0
DRIFT_LIMIT_YAW_RAD = 0.10
# 7.30 V: the T03 / FA-7 data were taken at 7.43-7.55 V; the gain depends on the supply, so stop for a swap
# before the data leave that band by more than a few percent (not verified for ugrp1; battery model unknown).
MIN_VOLTAGE_V = 7.30
NULL_TRIALS = 10
MOTION_PATTERN = {'drive': (1, 1, 1, 1), 'strafe': (-1, 1, 1, -1), 'rotate': (-1, 1, -1, 1)}
DIRECTION_NAMES = {('drive', 1): 'forward', ('drive', -1): 'backward', ('strafe', 1): 'left',
                   ('strafe', -1): 'right', ('rotate', 1): 'rotate-left', ('rotate', -1): 'rotate-right'}
CSV_FIELDS = ['trial', 'split', 'direction', 'wheel_values', 'pulse_s', 'dx_mm', 'dy_mm', 'dyaw_rad', 'stop_mm',
              'voltage_v', 'floor', 'load_kg', 'reason', 'board_speed', 't_on', 't_off', 'measured_pulse_s', 'mode',
              'check',  # <- the T03 / real_pulse_bench columns, same order
              'cell_key', 'kind', 'block', 'speed_set', 'motion', 'rep', 'pair_order', 'board_speeds', 'eff_on_s',
              'rx_mm', 'ry_mm', 'ryaw_rad', 'obs_ok', 'drift_x_mm', 'drift_y_mm', 'drift_yaw_rad']


# --- plan ---------------------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Cell:
    """One pair of opposite pulses (kind 'pair'), a legacy-anchor pair, or a null trial (no pulse)."""
    kind: str
    block: str
    speed_set: str
    motion: str
    pulse_s: float
    rep: int
    first_sign: int  # +1 = forward/left/rotate-left first

    @property
    def key(self):
        return f'{self.kind}|{self.block}|{self.pulse_s}|{self.rep}'


def build_plan(seed: int = 20261205, reps: int = 5, durations=DURATIONS, speed_sets=('exec', 'uni40'),
               motions=('drive', 'strafe', 'rotate'), nulls: int = NULL_TRIALS, anchor: bool = True) -> list[Cell]:
    rng = random.Random(seed)
    blocks = []
    for s in speed_sets:
        for m in motions:
            cells = []
            for rep in range(1, reps + 1):
                order = list(durations)
                rng.shuffle(order)  # every rep round holds each pulse length once, in random order
                for d in order:
                    # random first direction, so a first-pulse effect is not a direction effect
                    cells.append(Cell('pair', f'{s}-{m}', s, m, d, rep, 1 if (rep + rng.randrange(2)) % 2 else -1))
            blocks.append(cells)
    rng.shuffle(blocks)  # block order random: battery sag is not tied to a motion type
    plan = [c for b in blocks for c in b]
    for n in range(nulls):
        plan.insert(rng.randrange(len(plan) + 1), Cell('null', 'null', 'none', 'none', 0.0, n + 1, 1))
    if anchor:
        anchors = [Cell('anchor', f'anchor-uni{v}', f'uni{v}', 'drive', 0.10, rep, 1) for v in (35, 40) for rep in (1, 2, 3)]
        plan = anchors + plan
    return plan


def estimate_time(plan, *, observe_s=0.25, pulse_overhead_s=0.02, resets=4, reset_s=45.0, setup_s=120.0) -> dict:
    """Wall time. observe_s is an assumption (5 camera grabs + red mask), the first block prints the real one."""
    pulses = sum(2 for c in plan if c.kind in ('pair', 'anchor'))
    per_pulse = SETTLE_S + observe_s + pulse_overhead_s
    motion = sum((c.pulse_s * 2 + 2 * per_pulse) if c.kind != 'null' else (SETTLE_S + observe_s) for c in plan)
    total = setup_s + motion + resets * reset_s
    return {'pulses': pulses, 'pairs': sum(1 for c in plan if c.kind in ('pair', 'anchor')),
            'nulls': sum(1 for c in plan if c.kind == 'null'), 'motion_s': motion, 'resets_assumed': resets,
            'total_min': total / 60.0, 'per_pulse_s': per_pulse}


# --- geometry -----------------------------------------------------------------------------------

def rot(phi: float) -> np.ndarray:
    return np.array([[math.cos(phi), -math.sin(phi)], [math.sin(phi), math.cos(phi)]])


EDGE_TRIM = 0.25  # columns dropped at each end of the lower envelope before fitting (see edge_pose)


def edge_pose(bottom_pixels, posture=POSE_BENCH):
    """Midpoint and tilt of the cube's bottom edge in the base ground frame, from the middle half of the envelope.

    The silhouette of a cube seen from above-front is wider at the top face than at the ground edge; the first and
    last columns of the lower envelope can therefore belong to top corners, which ``measure_contact`` (end columns)
    would project onto the floor at the wrong range. The middle half of the columns is the front-bottom edge only
    (top face 30% wider at this range -> about 15% of the width at each end), so the midpoint is the mean of the
    projected core points and the tilt is the direction of their least-squares line.
    tilt = atan2(dx, -dy). A world-fixed cube seen after the robot yawed by phi has tilt0 - phi.
    """
    uv = np.asarray(bottom_pixels, dtype=float)
    if len(uv) < 20:
        return None
    hits = gp.project_pixels(uv, posture)
    hits = hits[np.argsort(uv[:, 0], kind='stable')]
    k = int(EDGE_TRIM * len(hits))
    core = hits[k:len(hits) - k]
    if not np.isfinite(core).all():
        return None
    mid = core.mean(axis=0)
    direction = np.linalg.svd(core - mid, full_matrices=False)[2][0]
    if direction[1] > 0:
        direction = -direction  # image x grows to the robot's right (-y)
    normal = np.array([-direction[1], direction[0]])
    rms = float(np.sqrt(np.mean(((core - mid) @ normal) ** 2)))
    return {'mid': (float(mid[0]), float(mid[1])), 'tilt': float(math.atan2(direction[0], -direction[1])), 'rms_mm': rms * 1000.0}


EDGE_SUBPIXEL_MIN = 0.5
SUBPIXEL_PROBLEM = ("the cube's lower edge has no soft transition (glossy table: the cube's reflection runs into the mask; or a floor "
                    'of the same colour): lay matte white paper under the cube, at least 8 cm to each side and 6 cm in front and behind')


def edge_subpixel_fraction(contour):
    """Share of contour columns whose edge row came from the saturation interpolation (not a whole pixel).

    On a white desk almost every column interpolates. On the glossy ras2 table the reflection fades out over a few rows
    with no saturation step, the row stays a whole pixel and the edge tilt jumps by +-0.1 rad between frames
    (core of 15 mm, 1 px = 1.8 mm forward at 37 cm).
    """
    ys = np.asarray(contour, dtype=float)[:, 1]
    frac = np.abs(ys - np.round(ys))
    return float(np.mean(frac > 0.02)) if len(ys) else 0.0


def bottom_edge_width_mm(contour, posture=POSE_BENCH, drop_px=3.0):
    """Width of the cube's bottom edge on the floor under the current camera model (30 mm for a 30 mm cube).

    The edge is the run of contour columns within ``drop_px`` of the lowest row (the side faces' lower corners);
    both ends are projected to the floor. The model-dependent part of the reading is the pitch (range to the cube) and
    the focal length (pixels per mm), which is how ugrp1's 8.0 deg was found.
    """
    uv = np.asarray(contour, dtype=float)
    if len(uv) < 20:
        return None
    run = uv[uv[:, 1] >= uv[:, 1].max() - drop_px]
    if len(run) < 10:
        return None
    ends = run[[int(np.argmin(run[:, 0])), int(np.argmax(run[:, 0]))]]
    hits = gp.project_pixels(ends, posture)
    if not np.isfinite(hits).all():
        return None
    return float(np.linalg.norm(hits[1] - hits[0])) * 1000.0


def pitch_for_cube_width(contour, lo=0.0, hi=30.0, step=0.25):
    """Pitch offset (deg, at the current focal length) at which ``contour`` reads CUBE_MM wide, or None.

    Width and pitch are weakly linked: on the rig the width moves only 0.25 mm per degree of pitch, but 3 mm for a 10%
    focal error, so the width mainly checks focal length and range; the pitch it returns is good to about +-3 deg.
    Use it as a cross-check of the table value; the anchor rows (pixel-size scale) decide between two pitch values.
    """
    keep = CAMERA['pitch_offset_deg']
    prev, found = None, None
    try:
        for p in np.arange(lo, hi + step / 2, step):
            gp.set_camera_pitch_offset_deg(float(p))
            w = bottom_edge_width_mm(contour)
            if w is not None and prev is not None and (prev[1] - CUBE_MM) * (w - CUBE_MM) <= 0 and w != prev[1]:
                found = prev[0] + (CUBE_MM - prev[1]) * (p - prev[0]) / (w - prev[1])
                break
            prev = (p, w) if w is not None else None
    finally:
        gp.set_camera_pitch_offset_deg(keep)
    return found


def rigid_motion(before, after):
    """Robot displacement (forward m, left m) in its start frame and yaw (rad, left +) from two edge poses."""
    phi = before['tilt'] - after['tilt']
    t = np.array(before['mid']) - rot(phi) @ np.array(after['mid'])
    return float(t[0]), float(t[1]), float(phi)


# --- camera -------------------------------------------------------------------------------------

def observe_cube(cam, cv2, ref_xy=(242.0, 252.0), grabs=5):
    """T03 red-cube blob (same thresholds) plus the bottom contour; None when no usable blob."""
    jpg = None
    for _ in range(grabs):
        _, jpg, _, _ = cam.grab()
    arr = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
    hsv = cv2.cvtColor(arr, cv2.COLOR_BGR2HSV)
    mask = cv2.bitwise_or(cv2.inRange(hsv, (0, SAT_MIN, 70), (4, 255, 255)), cv2.inRange(hsv, (170, SAT_MIN, 70), (180, 255, 255)))
    n, labels, stats, centroids = cv2.connectedComponentsWithStats(mask)
    best = None
    for i in range(1, n):
        if int(stats[i, cv2.CC_STAT_AREA]) < 1500 or centroids[i][1] < 110:  # T03: wheels near the top of the frame
            continue
        dist = math.hypot(centroids[i][0] - ref_xy[0], centroids[i][1] - ref_xy[1])
        if best is None or dist < best[0]:
            best = (dist, i)
    if best is None:
        return None
    i = best[1]
    x0, y0 = int(stats[i, cv2.CC_STAT_LEFT]), int(stats[i, cv2.CC_STAT_TOP])
    w, h = int(stats[i, cv2.CC_STAT_WIDTH]), int(stats[i, cv2.CC_STAT_HEIGHT])
    ys, xs = np.where(labels == i)
    bottom = {}
    for x, y in zip(xs.tolist(), ys.tolist()):
        if x not in bottom or y > bottom[x]:
            bottom[x] = y
    sat = hsv[:, :, 1].astype(float)
    contour = []
    for x in sorted(bottom):
        y = bottom[x]
        if y + 1 < sat.shape[0] and sat[y, x] > sat[y + 1, x]:
            # sub-pixel edge: where the saturation falls through the mask threshold between rows y and y + 1
            y = y + min(1.0, max(0.0, (sat[y, x] - SAT_MIN) / (sat[y, x] - sat[y + 1, x])))
        contour.append([x, round(float(y), 3)])
    clipped = bool(x0 <= 1 or y0 <= 1 or x0 + w >= 638 or y0 + h >= 478)
    blob = {'cx': float(centroids[i][0]), 'cy': float(centroids[i][1]), 'w': w, 'h': h, 'clipped': clipped,
            'bottom_pixels': contour}
    contact = gp.measure_contact(blob, POSE_BENCH)
    bearing = gp.blob_body_bearing(blob, POSE_BENCH)
    pose = None if contact is None else edge_pose(contour)
    return {'cx': round(blob['cx'], 2), 'cy': round(blob['cy'], 2), 'w': w, 'h': h, 'y_bot': y0 + h - 1,
            'area': int(stats[i, cv2.CC_STAT_AREA]), 'clipped': clipped,
            'contact_m': None if contact is None else [round(contact[0], 5), round(contact[1], 5)],
            'bearing_rad': None if bearing is None else round(bearing, 5), 'edge': pose, 'contour': contour}


def legacy_delta(o0, o1):
    if not (o0 and o1 and o0['contact_m'] and o1['contact_m']):
        return None, None, None
    dx = round((o0['contact_m'][0] - o1['contact_m'][0]) * 1000.0, 2)
    dy = round((o0['contact_m'][1] - o1['contact_m'][1]) * 1000.0, 2)
    dyaw = None if o0['bearing_rad'] is None or o1['bearing_rad'] is None else round(o0['bearing_rad'] - o1['bearing_rad'], 5)
    return dx, dy, dyaw


# --- pulses -------------------------------------------------------------------------------------

class Clock:
    """Real time. Tests inject a fake clock with the same two methods."""
    def now(self):
        return time.monotonic()

    def sleep(self, s):
        time.sleep(s)


def make_calibrations(path):
    """exec: the robot's own file with pulse_scale forced to 1. uni40: same wheels, board speed 40 everywhere."""
    data = json.loads(Path(path).read_text())
    exec_cal = dataclasses.replace(cal_mod.parse(data), pulse_scale=dict(cal_mod.DEFAULT_PULSE_SCALE))
    uni = dict(data)
    uni['wheels'] = {n: {'motor': w['motor'], 'sign': w['sign'], 'points': [[0.31, 40], [0.40, 40]]}
                     for n, w in data['wheels'].items()}
    uni['sim_no_motion_max'] = None
    uni['pulse_scale'] = {k: 1.0 for k in cal_mod.PULSE_SCALE_KEYS}
    return {'exec': exec_cal, 'uni40': cal_mod.parse(uni)}


class PulseRunner:
    def __init__(self, board, calibrations, clock, log):
        self.board, self.clock, self.log = board, clock, log
        self.events = []
        self.executors = {k: Executor(board, c, log=self.events.append) for k, c in calibrations.items()}
        self.cals = calibrations
        self.seq = 0

    def init_servos(self):
        for ex in self.executors.values():
            ex.initialize_servos(dict(POSE_BENCH), 0.8, self.clock.now())
        self.clock.sleep(0.9)

    def pulse(self, speed_set, motion, sign, duration_s):
        """One Executor pulse. Returns commanded speeds, per-wheel on-times and the write/stop times."""
        ex = self.executors[speed_set]
        row = {'t': self.clock.now(), 'wheels': [sign * SIM_VALUE * p for p in MOTION_PATTERN[motion]],
               'duration_s': [duration_s] * 4, 'pwm': {str(k): v for k, v in POSE_BENCH.items()}}
        self.events.clear()
        self.seq += 1
        event = ex.apply(self.seq, row, self.clock.now())
        if event['status'] != 'applied':
            raise RuntimeError(f"executor rejected the bench command: {event.get('reason')}")
        while ex.next_deadline() is not None:
            ex.poll(self.clock.now())
        starts = {m['motor']: m['t_write'] for m in event['motors']}
        stops = {s['motor']: s['t_write'] for e in self.events if e.get('event') == 'pulse_end' for s in e['stops']}
        on = [round(stops[m['motor']] - starts[m['motor']], 5) for m in event['motors']]
        assert classify_pulse_motion(row['wheels']) == {'drive': 'drive', 'strafe': 'strafe', 'rotate': 'rotate'}[motion]
        return {'board_speeds': [m['speed'] for m in event['motors']], 'eff_on_s': on,
                't_on': min(starts.values()), 't_off': max(stops.values())}

    def legacy(self, speed, sign, duration_s):
        """T03 pulse(): write the four motors, busy-wait, write zeros. Board pattern from the wheel map."""
        cal = self.cals['uni40']
        motors = [(cal.wheels[n].motor, cal.wheels[n].sign * p * sign * speed)
                  for n, p in zip(cal_mod.SIM_WHEELS, MOTION_PATTERN['drive'])]
        t_on = self.clock.now()
        for m, s in motors:
            self.board.write_motor(m, s)
        while self.clock.now() < t_on + duration_s:
            pass
        t_off = self.clock.now()
        for m, _ in motors:
            self.board.write_motor(m, 0)
        return {'board_speeds': [s for _, s in motors], 'eff_on_s': [round(t_off - t_on, 5)] * 4,
                't_on': t_on, 't_off': t_off}

    def stop_all(self):
        for m in (1, 2, 3, 4):
            self.board.write_motor(m, 0)


# --- the run ------------------------------------------------------------------------------------

def battery_mv(board):
    """STM32 battery register (T03 read_mv); None on a fake board or when the read keeps failing."""
    bus = getattr(board, 'bus', None)
    if bus is None:
        return None
    try:
        from smbus2 import i2c_msg  # only on the Pi
    except ImportError:
        return None
    for _ in range(3):
        try:
            w, r = i2c_msg.write(0x7A, [0x00]), i2c_msg.read(0x7A, 2)
            bus.i2c_rdwr(w)
            bus.i2c_rdwr(r)
            b = list(r)
            mv = b[0] | (b[1] << 8)
            if 4500 <= mv <= 9500:
                time.sleep(0.01)  # the board drops frames that follow too closely; the next write is a motor start
                return mv
        except Exception:
            pass
        time.sleep(0.01)
    return None


def square_problem(o):
    """Why the cube cannot be used as a straight front edge (``o`` from observe_cube with an edge fit), or None."""
    e = o['edge']
    if abs(e['tilt']) > SQUARE_LIMIT_RAD:
        return (f"the cube's front face is turned {math.degrees(e['tilt']):+.0f} deg from the robot's wheel axis "
                f"(limit {math.degrees(SQUARE_LIMIT_RAD):.0f}); turn the cube until a flat face looks straight at the robot")
    if e['rms_mm'] > EDGE_RMS_LIMIT_MM:
        return (f"the cube's front edge is not straight in the image (fit rms {e['rms_mm']:.1f} mm, limit {EDGE_RMS_LIMIT_MM}); "
                'turn the cube so a flat face, not a corner, points at the robot')
    return None


class Bench:
    def __init__(self, runner, cam, cv2, out_dir, clock, voltage=lambda: None, ask=input, say=print, resume=False,
                 floor='white_desk', expect=ROBOT_BENCH['ugrp1']['expect']):
        self.r, self.cam, self.cv2, self.clock = runner, cam, cv2, clock
        self.floor, self.expect = floor, expect
        self.out, self.voltage, self.ask, self.say = Path(out_dir), voltage, ask, say
        self.out.mkdir(parents=True, exist_ok=True)
        self.csv_path, self.raw_path = self.out / 'bench_short_pulse.csv', self.out / 'raw_observations.jsonl'
        self.done = set()
        self.trial = 0
        self.home = None
        self.resets = 0
        self.voltage_warned = False
        self.ref_xy = (242.0, 252.0)
        new = not (resume and self.csv_path.exists())
        if not new:
            old = list(csv.DictReader(self.csv_path.open()))
            self.trial = len(old)
            self.done = {r['cell_key'] for r in old if r['cell_key']}
        self._csv = self.csv_path.open('w' if new else 'a', newline='')
        self._writer = csv.DictWriter(self._csv, CSV_FIELDS)
        if new:
            self._writer.writeheader()
        self._raw = self.raw_path.open('w' if new else 'a')

    def close(self):
        self._csv.close()
        self._raw.close()

    def look(self):
        o = observe_cube(self.cam, self.cv2, self.ref_xy)
        if o and not o['clipped']:
            self.ref_xy = (o['cx'], o['cy'])
        return o

    def valid(self, o):
        return bool(o and not o['clipped'] and o['contact_m'] and o['edge'])

    def drift(self, o):
        if not self.valid(o) or self.home is None:
            return None
        hx, hy = self.home['edge']['mid']
        return ((o['edge']['mid'][0] - hx) * 1000.0, (o['edge']['mid'][1] - hy) * 1000.0,
                self.home['edge']['tilt'] - o['edge']['tilt'])

    def out_of_zone(self, o):
        d = self.drift(o)
        if d is None:
            return 'cube not measurable'
        if abs(d[0]) > DRIFT_LIMIT_MM or abs(d[1]) > DRIFT_LIMIT_MM:
            return f'cube moved {d[0]:+.0f} / {d[1]:+.0f} mm from the reset position (limit {DRIFT_LIMIT_MM:.0f})'
        if abs(d[2]) > DRIFT_LIMIT_YAW_RAD:
            return f'robot turned {d[2]:+.3f} rad from the reset position (limit {DRIFT_LIMIT_YAW_RAD})'
        return None

    def square_problem(self, o):
        """Why the cube cannot be used as a straight front edge, or None."""
        return square_problem(o)

    def reset(self, why):
        self.r.stop_all()
        self.resets += 1
        self.say(f'\nRESET NEEDED: {why}\n  Put the robot back on its mark with the cube straight in front, hands away, then press Enter.')
        while True:
            self.ask('  [Enter] when placed ... ')
            o = self.look()
            if not self.valid(o):
                self.say('  cube not seen cleanly (clipped or missing); move the robot so the whole red cube is in view')
                continue
            problem = self.square_problem(o)
            if problem:
                self.say('  ' + problem)
                continue
            if self.home is None:
                self.home = o
                break
            d = self.drift(o)
            if abs(d[0]) <= 5.0 and abs(d[1]) <= 5.0 and abs(d[2]) <= 0.03:
                break
            self.say(f'  still {d[0]:+.1f} / {d[1]:+.1f} mm, {d[2]:+.3f} rad off the first mark; tolerance 5 mm / 0.03 rad')
        self.clock.sleep(1.0)  # hands away
        return o

    def write(self, cell, direction, spd, o0, o1, cell_key, v, extra):
        dx, dy, dyaw = legacy_delta(o0, o1)
        rigid = (None, None, None)
        if self.valid(o0) and self.valid(o1):
            rigid = rigid_motion(o0['edge'], o1['edge'])
        d = self.drift(o1)
        ok = bool(rigid[0] is not None and d is not None)
        why = 'ok' if ok else ('no_cube_before_pulse' if not self.valid(o0) else 'no_cube_after_pulse')
        self.trial += 1
        row = {'trial': self.trial, 'split': 'holdout' if cell.rep % 3 == 0 else 'fit', 'direction': direction,
               'wheel_values': json.dumps(extra.get('board_speeds')), 'pulse_s': cell.pulse_s, 'dx_mm': dx, 'dy_mm': dy,
               'dyaw_rad': dyaw, 'voltage_v': None if v is None else round(v / 1000.0, 3), 'floor': self.floor,
               'load_kg': 0, 'reason': why + f'; {camera_tag()}_30mm_cube',
               'board_speed': spd, 't_on': extra.get('t_on'), 't_off': extra.get('t_off'),
               'measured_pulse_s': None if not extra.get('eff_on_s') else round(float(np.mean(extra['eff_on_s'])), 5),
               'mode': 'floor', 'check': '', 'cell_key': cell_key, 'kind': cell.kind, 'block': cell.block, 'speed_set': cell.speed_set,
               'motion': cell.motion, 'rep': cell.rep, 'pair_order': '+-' if cell.first_sign > 0 else '-+',
               'board_speeds': json.dumps(extra.get('board_speeds')), 'eff_on_s': json.dumps(extra.get('eff_on_s')),
               'rx_mm': None if not ok else round(rigid[0] * 1000.0, 2), 'ry_mm': None if not ok else round(rigid[1] * 1000.0, 2),
               'ryaw_rad': None if not ok else round(rigid[2], 5), 'obs_ok': ok,
               'drift_x_mm': None if d is None else round(d[0], 2), 'drift_y_mm': None if d is None else round(d[1], 2),
               'drift_yaw_rad': None if d is None else round(d[2], 4)}
        self._writer.writerow(row)
        self._csv.flush()
        self._raw.write(json.dumps({'trial': self.trial, 'cell_key': cell_key, 'o0': o0, 'o1': o1, 'extra': extra}) + '\n')
        self._raw.flush()

    def run_cell(self, cell, o0):
        if cell.kind == 'null':
            self.clock.sleep(SETTLE_S)
            o1 = self.look()
            self.write(cell, 'none', 0, o0, o1, f'{cell.key}', self.voltage(), {})
            return o1
        signs = (cell.first_sign, -cell.first_sign)
        for n, sign in enumerate(signs):
            v = self.voltage()
            if cell.kind == 'anchor':
                extra, spd = self.r.legacy(int(cell.speed_set[3:]), sign, cell.pulse_s), int(cell.speed_set[3:])
            else:
                extra = self.r.pulse(cell.speed_set, cell.motion, sign, cell.pulse_s)
                spd = round(float(np.mean([abs(s) for s in extra['board_speeds']])))
            self.clock.sleep(SETTLE_S)
            o1 = self.look()
            self.write(cell, DIRECTION_NAMES[(cell.motion, sign)], spd, o0, o1, f'{cell.key}|{n}', v, extra)
            o0 = o1
        return o0

    def run(self, plan):
        t_start = self.clock.now()
        self.r.init_servos()
        o = self.look()
        if not self.valid(o) or self.square_problem(o):
            o = self.reset('no clean, square cube view at start' if not self.valid(o) else self.square_problem(o))
        self.home = self.home or o
        e = self.home['edge']
        self.say(f"reference view: cube centre pixel ({self.home['cx']:.0f}, {self.home['cy']:.0f}), front edge "
                 f"{e['mid'][0] * 1000:.0f} mm ahead / {e['mid'][1] * 1000:+.0f} mm left, face turned {e['tilt']:+.3f} rad, "
                 f"edge fit {e['rms_mm']:.2f} mm ({self.expect})")
        sharp = edge_subpixel_fraction(self.home['contour'])
        if sharp < EDGE_SUBPIXEL_MIN:
            self.say(f'WARNING: only {sharp:.0%} of the edge columns have a soft (sub-pixel) transition. {SUBPIXEL_PROBLEM}. '
                     'The edge tilt, and with it the rotation and sideways numbers, will be noisy.')
        pulses_done = 0
        try:
            for i, cell in enumerate(plan):
                if f'{cell.key}|1' in self.done or (cell.kind == 'null' and cell.key in self.done):
                    continue
                v = self.voltage()
                if v is None and not self.voltage_warned:
                    self.voltage_warned = True
                    self.say(f'\nWARNING: the battery voltage cannot be read, so the {MIN_VOLTAGE_V} V auto-stop is OFF. '
                             'Watch the battery yourself (the voltage_v column stays empty).')
                if v is not None and v / 1000.0 < MIN_VOLTAGE_V:
                    self.r.stop_all()
                    self.say(f'\nBATTERY {v / 1000.0:.2f} V < {MIN_VOLTAGE_V} V: swap/charge the battery, then rerun with --resume.')
                    return 'battery'
                why = self.out_of_zone(o)
                if why:
                    o = self.reset(why)
                o = self.run_cell(cell, o)
                pulses_done += 0 if cell.kind == 'null' else 2
                if i % 10 == 0:
                    el = self.clock.now() - t_start
                    self.say(f'  cell {i + 1}/{len(plan)}  {cell.block} {cell.pulse_s:.2f}s  elapsed {el / 60:.1f} min, '
                             f'{el / max(1, i + 1):.1f} s per cell, voltage {self.voltage()}')
        finally:
            self.r.stop_all()
            self.close()
        return 'done'


def summarize(csv_path) -> list[dict]:
    """Median and spread of the rigid displacement per (speed set, direction, pulse length), plus the null floor."""
    rows = list(csv.DictReader(Path(csv_path).open()))
    groups = {}
    for r in rows:
        if r['obs_ok'] != 'True':
            continue
        groups.setdefault((r['kind'], r['speed_set'], r['direction'], float(r['pulse_s'])), []).append(r)
    out = []
    for (kind, s, d, t), g in sorted(groups.items()):
        row = {'kind': kind, 'speed_set': s, 'direction': d, 'pulse_s': t, 'n': len(g)}
        for k in ('rx_mm', 'ry_mm', 'ryaw_rad', 'dx_mm'):  # dx_mm: the T03 contact-proxy column, for comparison
            vals = [float(x[k]) for x in g]
            row[k + '_median'] = float(np.median(vals))
            row[k + '_sd'] = float(np.std(vals, ddof=1)) if len(vals) > 1 else None
        out.append(row)
    return out


T03_ANCHOR_MM = ROBOT_BENCH['ugrp1']['anchors_mm']  # T03 forward 0.10 s, board speed 35 / 40: the contact-proxy dx column


def anchor_report(csv_path, anchors=None) -> list[dict]:
    """The T03 reproduction check (``anchors``: speed set -> reference mm, default ugrp1's 15.3 / 20.1). Compare ``dx_mm``
    (same contact proxy as T03) and ``rx_mm`` (rigid solve) with the reference; their ratio says how far the T03 proxy
    sits from the cube's true forward step. ras2's references are area-scale values, so ``rx_vs_t03`` is the one to read."""
    rows = [r for r in csv.DictReader(Path(csv_path).open())
            if r['kind'] == 'anchor' and r['direction'] == 'forward' and r['obs_ok'] == 'True']
    out = []
    for speed_set, t03 in (T03_ANCHOR_MM if anchors is None else anchors).items():
        g = [r for r in rows if r['speed_set'] == speed_set]
        if not g:
            continue
        dx = float(np.median([float(r['dx_mm']) for r in g]))
        rx = float(np.median([float(r['rx_mm']) for r in g]))
        out.append({'speed_set': speed_set, 'n': len(g), 'dx_mm_median': dx, 'rx_mm_median': rx, 't03_mm': t03,
                    'dx_vs_t03': dx / t03, 'rx_vs_t03': rx / t03, 'dx_over_rx': dx / rx if rx else None})
    return out


# --- CLI ----------------------------------------------------------------------------------------

def print_plan(plan):
    est = estimate_time(plan)
    by = {}
    for c in plan:
        by.setdefault((c.kind, c.block), []).append(c)
    for (kind, block), cells in by.items():
        print(f'  {kind:6} {block:16} cells {len(cells):3}  pulses {2 * len(cells) if kind != "null" else 0:3}')
    print(f"\npairs {est['pairs']}, pulses {est['pulses']}, nulls {est['nulls']}")
    print(f"estimated {est['total_min']:.0f} min (setup 2 min + {est['motion_s'] / 60:.1f} min of pulses and looks + "
          f"{est['resets_assumed']} resets x 45 s; looks assumed {0.25} s each, measured on the first block)")
    return est


WIDTH_TOL_MM = 2.0  # `look`: a bottom edge more than this far from 30 mm means the camera model is off at this posture


def preview(runner, cam, cv2, voltage, out_dir, expect, say=print, place_mm=None):
    """`look`: no wheel command. Arm to POSE_BENCH, one look at the cube, placement and camera-model report. Returns an exit code."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    runner.init_servos()
    o = observe_cube(cam, cv2, grabs=8)
    _, jpg, _, _ = cam.grab()
    (out / 'look.jpg').write_bytes(jpg)
    v = voltage()
    say(f"camera model: {camera_tag()}; battery {'unreadable' if v is None else f'{v / 1000.0:.2f} V (stop below {MIN_VOLTAGE_V} V)'}")
    report = {'camera': dict(CAMERA), 'battery_mv': v, 'cube': None, 'problems': []}
    if o is None:
        say('no red cube found in the frame (area >= 1500 px, below row 110): put the 30 mm cube in front of the robot, flat face toward it')
        report['problems'].append('no cube')
    else:
        report['cube'] = {k: o[k] for k in ('cx', 'cy', 'w', 'h', 'y_bot', 'area', 'clipped', 'contact_m', 'edge')}
        say(f"cube: centre pixel ({o['cx']:.0f}, {o['cy']:.0f}), {o['w']} x {o['h']} px, lowest row {o['y_bot']}"
            + (', CLIPPED by the frame border' if o['clipped'] else ''))
        if o['clipped']:
            report['problems'].append('cube touches the frame border: move it so it is fully inside with margin')
        if o['edge'] is None:
            report['problems'].append('no edge fit')
        else:
            e = o['edge']
            say(f"front edge {e['mid'][0] * 1000:.0f} mm ahead / {e['mid'][1] * 1000:+.0f} mm left, face turned {e['tilt']:+.3f} rad, "
                f"fit rms {e['rms_mm']:.2f} mm   (expected {expect})")
            problem = square_problem(o)
            if problem:
                report['problems'].append(problem)
            if place_mm and not place_mm[0] <= e['mid'][0] * 1000 <= place_mm[1]:
                report['problems'].append(f"the cube's front edge is {e['mid'][0] * 1000:.0f} mm ahead; put it between {place_mm[0]} and "
                                          f"{place_mm[1]} mm ({'closer' if e['mid'][0] * 1000 > place_mm[1] else 'farther away'})")
            if abs(e['mid'][1]) > 0.08:
                report['problems'].append(f"the cube is {e['mid'][1] * 1000:+.0f} mm to the left; put it within 80 mm of straight ahead")
        sharp = edge_subpixel_fraction(o['contour'])
        report['edge_subpixel_fraction'] = sharp
        say(f"edge columns with a soft (sub-pixel) transition: {sharp:.0%} (need at least {EDGE_SUBPIXEL_MIN:.0%})")
        if sharp < EDGE_SUBPIXEL_MIN:
            report['problems'].append(SUBPIXEL_PROBLEM)
        width = bottom_edge_width_mm(o['contour'])
        report['bottom_edge_width_mm'] = width
        if width is not None:
            fit = pitch_for_cube_width(o['contour'])
            report['pitch_for_30mm_width_deg'] = fit
            hint = 'none in 0..30 deg' if fit is None else f"{fit:.1f} deg (model uses {CAMERA['pitch_offset_deg']:g}; good to about +-3 deg)"
            say(f"bottom edge reads {width:.1f} mm for a {CUBE_MM:.0f} mm cube; pitch that makes it exactly {CUBE_MM:.0f} mm at "
                f"this focal length: {hint}")
            if abs(width - CUBE_MM) > WIDTH_TOL_MM and not o['clipped']:
                report['problems'].append(f'bottom edge {width:.1f} mm vs {CUBE_MM:.0f}: the camera model is off at this posture')
    for why in report['problems']:
        say('PROBLEM: ' + why)
    say('look done: no wheel was commanded. ' + ('ready to `run`.' if not report['problems'] else 'fix the problems above, then look again.'))
    (out / 'look.json').write_text(json.dumps(report, indent=1))
    return 0 if not report['problems'] else 3


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('mode', choices=('plan', 'dry-run', 'look', 'run'))
    ap.add_argument('--out', default='short_pulse_bench')
    ap.add_argument('--calibration', default=str(ROOT / 'configs' / 'real_robot' / 'ugrp1.json'))
    ap.add_argument('--hardware', action='store_true', help='required for `look` and `run`: use the real board and camera')
    ap.add_argument('--reps', type=int, default=5)
    ap.add_argument('--seed', type=int, default=20261205)
    ap.add_argument('--sets', nargs='+', default=['exec', 'uni40'], choices=['exec', 'uni40'])
    ap.add_argument('--pitch-offset-deg', type=float, default=None, help='camera pitch offset (default: the robot_id row of ROBOT_BENCH)')
    ap.add_argument('--focal-px', type=float, default=None, help='camera focal length for fx = fy (default: the row; none = stock 620 px)')
    ap.add_argument('--floor', default='white_desk', help='surface name written to the CSV `floor` column')
    ap.add_argument('--resume', action='store_true')
    a = ap.parse_args(argv)
    plan = build_plan(a.seed, a.reps, speed_sets=tuple(a.sets))
    if a.mode == 'plan':
        print_plan(plan)
        return 0
    if a.mode in ('look', 'run') and not a.hardware:
        ap.error(f'`{a.mode}` uses the real robot: add --hardware (use dry-run to test)')
    robot_id = json.loads(Path(a.calibration).read_text()).get('robot_id')
    try:
        pitch, focal, entry = resolve_camera(robot_id, a.pitch_offset_deg, a.focal_px)
    except ValueError as err:
        ap.error(str(err))
    set_camera_model(pitch, focal, (entry or {}).get('posture'))
    import cv2
    calibrations = make_calibrations(a.calibration)
    anchors = (entry or {}).get('anchors_mm', {})
    expect = (entry or {}).get('expect', 'no placement reference for this robot')
    print(f"robot {robot_id}: {camera_tag()}, fx {gp.K[0, 0]:.1f} fy {gp.K[1, 1]:.1f}, arm servos {dict(POSE_BENCH)}; "
          f"{(entry or {}).get('camera_source', 'camera model from the command line')}")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / 'run_config.json').write_text(json.dumps({
        'mode': a.mode, 'robot_id': robot_id, 'calibration': Path(a.calibration).name, 'argv': list(argv if argv is not None else sys.argv[1:]),
        'camera': {**CAMERA, 'K': np.asarray(gp.K).tolist(), 'source': (entry or {}).get('camera_source', 'command line')},
        'posture': POSE_BENCH, 'anchors_mm': anchors, 'anchor_source': (entry or {}).get('anchor_source'), 'floor': a.floor,
        'sim_value': SIM_VALUE, 'exec_board_speeds': [calibrations['exec'].board_speed(i, SIM_VALUE) for i in range(4)],
        'reps': a.reps, 'seed': a.seed, 'sets': a.sets}, indent=1))
    if a.mode == 'dry-run':
        from real_robot.bench_sim import make_rig  # synthetic robot + cube + camera, no hardware
        rig = make_rig(calibrations['exec'], gp, pitch_offset_deg=pitch, posture=POSE_BENCH, cube_home=(entry or {}).get('home'))
        runner = PulseRunner(rig.board, calibrations, rig.clock, print)
        bench = Bench(runner, rig.camera, cv2, a.out, rig.clock, voltage=rig.voltage, ask=lambda _: rig.reset_to_home(), resume=a.resume,
                      floor=a.floor, expect=expect)
    else:
        from real_robot.boards import I2CBoard
        from real_robot.camera import OpenCVSource
        board, cam, clock = I2CBoard(), OpenCVSource(), Clock()
        runner = PulseRunner(board, calibrations, clock, print)
        if a.mode == 'look':
            try:
                return preview(runner, cam, cv2, lambda: battery_mv(board), a.out, expect, place_mm=(entry or {}).get('place_mm'))
            finally:
                board.close()
                cam.close()
        bench = Bench(runner, cam, cv2, a.out, clock, voltage=lambda: battery_mv(board), resume=a.resume, floor=a.floor, expect=expect)
    if a.mode == 'run':
        def hangup(signum, _frame):
            raise KeyboardInterrupt(f'signal {signum}')  # unwinds through Bench.run's finally: all four motors 0
        signal.signal(signal.SIGHUP, hangup)
        signal.signal(signal.SIGTERM, hangup)
    try:
        status = bench.run(plan)
    finally:
        if a.mode == 'run':
            board.close()
            cam.close()
    print(f'status {status}, resets {bench.resets}')
    for row in summarize(bench.csv_path):
        print(row)
    if a.mode == 'dry-run':
        print('dry-run: the synthetic rig responds with ugrp1-like gains, so the anchor ratios below only check the pipeline')
    for a_row in anchor_report(bench.csv_path, anchors):
        print(f"anchor {a_row['speed_set']} forward 0.10 s, n={a_row['n']}: dx_mm (T03 proxy) median {a_row['dx_mm_median']:.1f} "
              f"vs reference {a_row['t03_mm']:.1f} (ratio {a_row['dx_vs_t03']:.2f}); rx_mm (rigid) median {a_row['rx_mm_median']:.1f} "
              f"(ratio {a_row['rx_vs_t03']:.2f}); dx/rx {a_row['dx_over_rx']:.2f}")
    return 0 if status == 'done' else 3


if __name__ == '__main__':
    raise SystemExit(main())
