"""RGB-only face alignment. No simulator, plan, seed or evaluator inputs.

Public API: FaceAligner(baseline, contract, entries, index, posture),
step(jpeg, command_time) -> command; done/reason/trace/pulses are public.
Camera commands must have settled before construction. Call at 10 Hz.
"""
import math
import os
from statistics import median

from survey_observe import _validate_entry


def _red_hsv_mask(img_bgr):
    """Wood-floor-safe HSV red mask matching solo_pipeline approach_core._red_mask (opt-in via UGRP_RED_*)."""
    import cv2
    import numpy as np

    hm = int(os.environ.get('UGRP_RED_HUE_MAX', '8'))
    if not 0 <= hm <= 8:
        raise ValueError(f'UGRP_RED_HUE_MAX must be in 0..8, got {hm!r}')
    hmh = int(os.environ.get('UGRP_RED_HUE_MIN_HIGH') or 172)
    if not 150 <= hmh <= 179:
        raise ValueError(f'UGRP_RED_HUE_MIN_HIGH must be in 150..179, got {hmh!r}')
    sm = int(os.environ.get('UGRP_RED_SAT_MIN') or 150)
    if not 0 <= sm <= 255:
        raise ValueError(f'UGRP_RED_SAT_MIN must be in 0..255, got {sm!r}')
    vm = int(os.environ.get('UGRP_RED_V_MIN') or 90)
    if not 0 <= vm <= 255:
        raise ValueError(f'UGRP_RED_V_MIN must be in 0..255, got {vm!r}')
    gv = int(os.environ.get('UGRP_RED_GLARE_V_MIN') or 256)
    if not 180 <= gv <= 256:
        raise ValueError(f'UGRP_RED_GLARE_V_MIN must be in 180..256, got {gv!r}')
    gs = int(os.environ.get('UGRP_RED_GLARE_SAT_MIN') or 60)
    if not 0 <= gs <= 255:
        raise ValueError(f'UGRP_RED_GLARE_SAT_MIN must be in 0..255, got {gs!r}')

    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    base = ((h <= hm) | (h >= hmh)) & (s > sm) & (v > vm)
    if gv <= 255:
        base = base | ((h >= hmh) & (s > gs) & (v >= gv))
    return base


def _cx_target_px() -> float:
    return float(os.environ.get('UGRP_FACE_ALIGN_CX_TARGET') or 286.9)


def _target_dist_m() -> float:
    return float(os.environ.get('UGRP_FACE_ALIGN_TARGET_M') or 0.203)


def _cx_tol_px() -> float:
    return float(os.environ.get('UGRP_FACE_ALIGN_CX_TOL_PX') or 30.0)


def _wide_edge_m() -> float:
    raw = os.environ.get('UGRP_FACE_ALIGN_WIDE_EDGE_M')
    return 0.039 if (raw is None or raw == '') else float(raw)


def _yaw_tol_deg() -> float:
    return float(os.environ.get('UGRP_FACE_ALIGN_YAW_TOL_DEG') or 4.0)


def _ortho_max() -> float:
    raw = os.environ.get('UGRP_FACE_ALIGN_ORTHO_MAX')
    if raw:
        return float(raw)
    return 0.75 if os.environ.get('UGRP_CAMERA_PITCH_TABLE') else 0.35


def box_mask(r, g, b, kind):
    """COPY of harness/approach_survey_v1_parts/face_align.py with ONE change, this colour rule (p5, 2026-12-05).
    red: unchanged. cyan: the simulated cyan box renders as about (68, 209, 226) (blue only 17 above green), so the
    original blue-dominant rule (b - max(g, r) > 60) never fired and the aligner backed away blind from every cyan
    box (5 of 5 cyan development seeds). Cyan is now green and blue both more than 60 above red. The floor colour (126,144,168)
    gives 18 on this measure (not checked: walls, the robot body). A real camera needs its own check of this rule."""
    import numpy as np
    if kind == 'red':
        return (r - np.maximum(g, b) > 60) & (r > 90)
    return (np.minimum(g, b) - r > 60) & (b > 90)


def wrap90(a):
    return (a + math.pi / 4) % (math.pi / 2) - math.pi / 4


# Discrete turn-pulse duration ladder: preserves existing 0.050-0.150 s steps for nominal/low gain,
# while allowing sub-50 ms shortening (down to 0.020 s) when high rotation gain causes sign-flip oscillation.
TURN_DURATION_LADDER = (0.020, 0.025, 0.035, 0.050, 0.075, 0.100, 0.125, 0.150)


def _turn_step_down(duration_s):
    for d in reversed(TURN_DURATION_LADDER):
        if d < duration_s - 1e-9:
            return d
    return TURN_DURATION_LADDER[0]


def _turn_step_up(duration_s):
    for d in TURN_DURATION_LADDER:
        if d > duration_s + 1e-9:
            return d
    return TURN_DURATION_LADDER[-1]


# Real-robot (pitch-table) corner-edge hysteresis, 2026-12-09. On a 45-deg "diamond" cube the two visible bottom edges
# are both ~40 mm with ~1.0-1.5 mm residuals, so the crisper-edge pick (r1 <= r2) flips between them frame to frame.
# The ground projection is sheared (projected corner 55-78 deg, |d1@d2| 0.20-0.58 on elephant_r01 rows 134-200), so
# the two edges' mod-90 yaws differ by 13-35 deg instead of 0, and the 3-frame spread (7 deg tol on ras1) failed in
# 24 of 30 settled batches (6 unstable batches in a row -> quality_exhausted). With a reference, keep the edge whose
# yaw is circularly nearest the previous frame's yaw. Sim never sets UGRP_CAMERA_PITCH_TABLE, so sim is unchanged.
def _edge_hysteresis_on() -> bool:
    return bool(os.environ.get('UGRP_CAMERA_PITCH_TABLE')) and os.environ.get('UGRP_FACE_ALIGN_EDGE_HYST', '1') != '0'


def edge_yaw(d) -> float:
    """Box yaw (rad, wrapped to [-45, 45) deg) read from one ground-plane edge direction."""
    return wrap90(math.atan2(d[1], d[0]) - math.pi / 2)


def pick_corner_edge(edge1, edge2, yaw_ref=None):
    """edge = (yaw_rad, residual_m, length_m). No reference: the crisper edge (lower residual, the existing rule).
    Reference: the edge whose yaw is circularly (mod 90 deg) nearest to it; ties keep edge1."""
    if yaw_ref is not None:
        return edge1 if abs(wrap90(edge1[0] - yaw_ref)) <= abs(wrap90(edge2[0] - yaw_ref)) else edge2
    return edge1 if edge1[1] <= edge2[1] else edge2


def next_yaw_ref(yaw_ref, e, tol_rad):
    """Hysteresis reference after one own estimate. Two-edge frames always update it. A single-edge frame updates it
    only when it agrees with the current reference within the batch spread tolerance: a corner classified as one
    flat edge yields a whole-contour fit between the two edges (08l rows 212/213/216 read +10..+14 deg against
    -20..-28 deg corner frames), which would otherwise move the lock to the other edge."""
    if not e.get('valid'):
        return yaw_ref
    if e.get('two_edges') or (yaw_ref is not None and abs(wrap90(e['yaw_rad'] - yaw_ref)) <= tol_rad):
        return e['yaw_rad']
    return yaw_ref


def _env_int(name, default, lo, hi):
    raw = os.environ.get(name)
    if raw is None or raw == '':
        return default
    v = int(raw)
    if not lo <= v <= hi:
        raise ValueError(f'{name} must be in {lo}..{hi}, got {v!r}')
    return v


def _env_float(name, default, lo, hi):
    raw = os.environ.get(name)
    if raw is None or raw == '':
        return default
    v = float(raw)
    if not (math.isfinite(v) and lo <= v <= hi):
        raise ValueError(f'{name} must be in {lo}..{hi}, got {v!r}')
    return v


# Opt-in real-robot speed knobs. Defaults are the exact previous constants (settle 3 ticks, 3-frame batch, scale 1.0).
# Post-pulse settle, measured offline on 7 ras1 runs (elephant_r01, 08i/j/l/m/n, trial_01_live; box cx within 4.5 px
# of the batch median): frames from p+3 on were settled for lat 97/119, turn 44/47, fwd 16/23 pulses
# (from p+4 on: 104/119, 45/47, 19/23), so 2 settle ticks keeps most batches clean and the batch median absorbs one
# late frame. Pulse durations always stay <= 0.15 s (MAX_PULSE_S), the existing adapt cap.
MAX_PULSE_S = 0.15


def _settle_ticks() -> int:
    return _env_int('UGRP_FACE_ALIGN_SETTLE_TICKS', 3, 1, 10)


def _batch_frames() -> int:
    return _env_int('UGRP_FACE_ALIGN_BATCH_FRAMES', 3, 2, 5)


def _pulse_scale() -> float:
    return _env_float('UGRP_FACE_ALIGN_PULSE_SCALE', 1.0, 0.5, 2.0)


def _initial_durations(scale):
    base = {'turn': .075, 'fwd': .05, 'lat': .10}
    if scale == 1.0:
        return base
    turn = min(TURN_DURATION_LADDER, key=lambda d: abs(d - base['turn'] * scale))
    return {'turn': turn, 'fwd': round(min(MAX_PULSE_S, base['fwd'] * scale), 3),
            'lat': round(min(MAX_PULSE_S, base['lat'] * scale), 3)}


def estimate(jpeg, kind, posture, previous=None, yaw_ref=None):
    """Lower-envelope TLS, derived from main_yaw_feasibility. Returns rejects too.
    yaw_ref: previous own yaw estimate; used only by the real-robot corner-edge hysteresis (pitch table set)."""
    import cv2
    import numpy as np
    from ground_projection import project_pixels
    if type(jpeg) is not bytes or kind not in ('red', 'cyan'):
        raise ValueError('only JPEG and observed kind accepted')
    if (type(posture) is not dict or set(posture) != {1, 3, 4, 5, 6}
            or any(type(k) is not int or type(v) is not int or not 500 <= v <= 2500
                   for k, v in posture.items())):
        raise ValueError('issued PWM only')
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if img is None or img.shape != (480, 640, 3):
        raise ValueError('expected own 640x480 JPEG')
    if kind == 'red' and os.environ.get('UGRP_RED_HUE_MAX') is not None:
        m = _red_hsv_mask(img).astype(np.uint8)
    else:
        b, g, r = [img[:, :, i].astype(int) for i in range(3)]
        m = box_mask(r, g, b, kind).astype(np.uint8)
    n, labels, stats, cents = cv2.connectedComponentsWithStats(m, 8)
    big = max(range(1, n), key=lambda k: stats[k, 4]) if n > 1 else None
    hint = None
    if big is not None and stats[big, 4] > 150:
        hx, hy, hw, hh = (int(stats[big, i]) for i in range(4))
        hint = {'cx': float(cents[big, 0]), 'x0': hx, 'y0': hy, 'x1': hx + hw, 'y1': hy + hh}
    cx_ref = _cx_target_px()
    candidates = [k for k in range(1, n) if stats[k, 4] > 300
                  and abs(cents[k, 0] - cx_ref) < 120]
    if previous is not None:
        near = [k for k in candidates if math.dist(cents[k], previous) < 80]
        # Use the 80 px gate to disambiguate multiple central candidates, but do not drop a
        # sole unambiguous central target after a high-gain turn/strafe jump (95-120+ px).
        candidates = near if (near or len(candidates) != 1) else candidates
    if len(candidates) != 1:
        return {'valid': False, 'hint': hint, 'reject': 'missing_or_ambiguous_component'}
    k = candidates[0]
    comp = labels == k
    rim = cv2.dilate((img.max(axis=2) < 6).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    x, y, w, h, area = map(int, stats[k])
    if x <= 2 or y <= 2 or x+w >= 638 or y+h >= 478 or rim[comp].any():
        return {'valid': False, 'hint': hint, 'reject': 'clipped'}
    xs = np.flatnonzero(comp.any(axis=0))
    ys = np.array([np.flatnonzero(comp[:, x]).max() for x in xs])
    hits = project_pixels(np.column_stack([xs, ys]).astype(float)[2:-2], posture)
    if len(hits) < 24 or not np.isfinite(hits).all():
        return {'valid': False, 'hint': hint, 'reject': 'projection_or_short_contour'}

    def fit(p):
        _, _, vt = np.linalg.svd(p-p.mean(axis=0), full_matrices=False)
        residual = float(np.sqrt(np.mean(((p-p.mean(axis=0)) @ vt[1])**2)))
        return vt[0], residual, float(np.linalg.norm(p[-1]-p[0]))

    d0, r0, l0 = fit(hits)
    best = None
    for s in range(6, len(hits)-6):
        d1, r1, l1 = fit(hits[:s])
        d2, r2, l2 = fit(hits[s:])
        cost = r1*s+r2*(len(hits)-s)
        if best is None or cost < best[0]:
            best = cost, d1, r1, l1, d2, r2, l2
    cost, d1, r1, l1, d2, r2, l2 = best
    pitch_table = bool(os.environ.get('UGRP_CAMERA_PITCH_TABLE'))
    two = r0*len(hits) >= 1.6*cost + 1e-4*len(hits)
    if pitch_table and two and r0 <= .0055 and l0 < .036:
        two = False
    hyst_pick = None
    if two:
        if pitch_table and min(l1, l2) >= .012:
            if yaw_ref is not None and _edge_hysteresis_on():
                y1, y2 = edge_yaw(d1), edge_yaw(d2)
                hyst_pick = 1 if pick_corner_edge((y1, r1, l1), (y2, r2, l2), yaw_ref)[0] == y1 else 2
                d, residual, length = (d1, r1, l1) if hyst_pick == 1 else (d2, r2, l2)
            else:
                d, residual, length = (d1, r1, l1) if r1 <= r2 else (d2, r2, l2)
        else:
            d, residual, length = (d1, r1, l1) if l1 >= l2 else (d2, r2, l2)
    else:
        d, residual, length = d0, r0, l0
    orthogonal = abs(float(d1 @ d2)) < _ortho_max()
    # 2x was too strict: 39 mm against 21 mm was rejected for ever while the robot stood still (90820).
    dominant = max(l1, l2) >= 1.4 * min(l1, l2)
    res_cap = .006 if (pitch_table and not two) else .004
    if length < .018 or residual > res_cap or (two and (min(l1, l2) < .006 or (not orthogonal and not dominant))):
        return {'valid': False, 'hint': hint, 'reject': 'edge_quality', 'lengths_m': [l1, l2], 'residual_m': residual}
    contact = (np.median(hits[:3], axis=0)+np.median(hits[-3:], axis=0))/2
    out = {'valid': True, 'yaw_rad': wrap90(math.atan2(d[1], d[0])-math.pi/2),
            'two_edges': two, 'lengths_m': [l1, l2], 'residual_m': residual,
            'long_edge_m': float(max(l1, l2)) if two else None,
            'contact_x_m': float(contact[0]), 'contact_y_m': float(contact[1]),
            'cx': float(cents[k, 0]), 'cy': float(cents[k, 1]), 'area': area,
            'face_type': 'see FaceAligner.face'}
    if hyst_pick is not None:
        out['edge_pick'] = {'edge': hyst_pick, 'yaws_rad': [edge_yaw(d1), edge_yaw(d2)]}
    return out


class FaceAligner:
    def __init__(self, baseline, contract, entries, index, posture):
        if type(entries) is not list:
            raise ValueError('observed list required')
        for e in entries:
            _validate_entry(e)
        if type(index) is not int or not 0 <= index < len(entries):
            raise ValueError('observed index required')
        if type(posture) is not dict or set(posture) != {1, 3, 4, 5, 6}:
            raise ValueError('issued posture required')
        self.kind = entries[index]['kind']
        self.base, self.contract, self.posture = baseline, contract, dict(posture)
        self.done, self.reason = False, None
        self.trace, self.pulses, self.samples = [], [], []
        self.rest, self.previous, self.pending_turn = 3, None, False
        self.ticks, self.bad_batches = 0, 0
        self.settle_ticks, self.batch_frames = _settle_ticks(), _batch_frames()
        self.duration = _initial_durations(_pulse_scale())
        self.edge_hyst = _edge_hysteresis_on()
        self.yaw_ref = None
        self.last = None
        # Face type: the teacher always grasped across the 40 mm face. Measured at |tilt| < 5 deg with two
        # visible edges, the long edge reads 42-43 mm on that face and 35.6-36.2 mm on the 34 mm face
        # (10 development runs), so 39 mm separates them. On the narrow face: orbit a quarter turn once.
        self.long_edges, self.face = [], 'unverified'
        self.force, self.force_prev, self.quarter_used = 0, None, False
        self.wrapped = False
        self.last_lat = 0.0
        self.recover_budget, self.recover_used = 16, 0
        self.max_consecutive_recover_reverse = 3
        self.consecutive_recover_reverse = 0
        self.max_consecutive_recover_fwd = 3
        self.consecutive_recover_fwd = 0
        self.last_turn_sign = 0.0
        self.turn_flips = 0
        self.turn_osc_at_min = 0
        self.min_turn_step_px = 0.0
        self.strafe_center_used = 0

    def step(self, jpeg, now):
        if type(jpeg) is not bytes or type(now) not in (int, float) or not math.isfinite(now):
            raise ValueError('JPEG and own finite command clock only')
        if self.done:
            raise RuntimeError('alignment already ended')
        cmd = {'t': now, 'wheels': [0.]*4, 'duration_s': [0.]*4,
               'pwm': {str(k): v for k, v in self.posture.items()}}
        row = {'tick': self.ticks, 't': now, 'posture': dict(self.posture), 'pulse': None}
        self.ticks += 1
        if self.rest:
            self.rest -= 1
            row['state'] = 'settle'
        else:
            e = estimate(jpeg, self.kind, self.posture, self.previous, self.yaw_ref)
            row['estimate'] = e
            self.samples.append(e)
            if e['valid']:
                self.previous = [e['cx'], e['cy']]
                if self.edge_hyst:
                    self.yaw_ref = next_yaw_ref(self.yaw_ref, e, math.radians(max(3.0, 0.7 * _yaw_tol_deg())))
                if e.get('long_edge_m') and abs(e['yaw_rad']) < math.radians(5):
                    self.long_edges = (self.long_edges + [e['long_edge_m']])[-12:]
            if len(self.samples) == self.batch_frames:
                batch = self.samples
                valid = [v for v in batch if v['valid']]
                self.samples = []
                mean = math.atan2(sum(math.sin(4*v['yaw_rad']) for v in valid),
                                  sum(math.cos(4*v['yaw_rad']) for v in valid))/4 if valid else 0
                spread_tol_deg = max(3.0, 0.7 * _yaw_tol_deg())
                stable = len(valid) >= 2 and max(abs(wrap90(v['yaw_rad']-mean)) for v in valid) < math.radians(spread_tol_deg)
                recovered = False
                if not valid and self.recover_budget > 0:
                    # Nothing usable in view: bring the box back with own commands only.
                    # Turn toward off-centre colour; look down if not already in look-down posture;
                    # step forward if clipped at the top edge (box too far); otherwise back up,
                    # capped at max_consecutive_recover_reverse to prevent blind reverse runaways.
                    hints = [v['hint'] for v in batch if v.get('hint')]
                    h = hints[-1] if hints else None
                    off = (h['cx'] - 286.9) if h else 0.
                    top_clipped = bool(h and h['y0'] <= 10 and h['y1'] < 470)
                    unclipped_edge_reject = bool(
                        h and h['y0'] > 20 and h['y1'] < 460
                        and all(v.get('reject') == 'edge_quality' for v in batch)
                    )
                    action = None
                    if h and (abs(off) > 120 or h['x0'] <= 2 or h['x1'] >= 638) and abs(off) > 40:
                        action = ('turn', -math.copysign(1, off), min(.075, max(.035, self.duration['turn'])))
                    elif (self.posture[3], self.posture[4]) != (500, 2500):
                        self.posture[3], self.posture[4] = 500, 2500
                        cmd['pwm'] = {str(k): v for k, v in self.posture.items()}
                        row['recover'] = 'look_down'
                        self.rest = 5
                        self.consecutive_recover_reverse = 0
                        self.consecutive_recover_fwd = 0
                        recovered = True
                    elif top_clipped:
                        if self.consecutive_recover_fwd < self.max_consecutive_recover_fwd:
                            action = ('fwd', 1.0, .075)
                            self.consecutive_recover_fwd += 1
                            self.consecutive_recover_reverse = 0
                    elif not unclipped_edge_reject and self.consecutive_recover_reverse < self.max_consecutive_recover_reverse:
                        action = ('fwd', -1.0, .10)
                        self.consecutive_recover_reverse += 1
                        self.consecutive_recover_fwd = 0
                    if action:
                        mode, sign, duration = action
                        if mode == 'turn':
                            self.consecutive_recover_reverse = 0
                            self.consecutive_recover_fwd = 0
                        pattern = {'fwd': [1, 1, 1, 1], 'turn': [-1, 1, -1, 1]}[mode]
                        cmd['wheels'] = [.35 * sign * q for q in pattern]
                        cmd['duration_s'] = [duration] * 4
                        row['pulse'] = {'mode': mode, 'sign': sign, 'duration_s': duration, 'recover': True}
                        self.pulses.append(dict(row['pulse'], tick=row['tick']))
                        self.rest = self.settle_ticks
                        recovered = True
                    if recovered:
                        self.recover_budget -= 1
                        self.recover_used += 1
                        self.previous = None
                        self.yaw_ref = None
                        row['state'] = 'recover'
                if recovered:
                    pass
                elif not stable:
                    self.bad_batches += 1
                    row['state'] = 'unstable_batch'
                    # Standing still shows the same rejected frame again. After two bad batches take one
                    # short step in the last sideways direction so the view changes, then look again.
                    if self.bad_batches in (2, 4) and self.last_lat:
                        cmd['wheels'] = [.35 * self.last_lat * q for q in (-1, 1, 1, -1)]
                        cmd['duration_s'] = [.10] * 4
                        row['pulse'] = {'mode': 'lat', 'sign': self.last_lat, 'duration_s': .10, 'nudge': True}
                        self.pulses.append(dict(row['pulse'], tick=row['tick']))
                        self.rest = self.settle_ticks
                    if self.bad_batches >= 6:
                        self.done, self.reason = True, 'quality_exhausted'
                else:
                    self.bad_batches = 0
                    self.consecutive_recover_reverse = 0
                    self.consecutive_recover_fwd = 0
                    cx_ref = _cx_target_px()
                    target_m = _target_dist_m()
                    cx = median(v['cx'] for v in valid) - cx_ref
                    distance = median(v['contact_x_m'] for v in valid)
                    area = median(v['area'] for v in valid)
                    row['aggregate'] = {'yaw_rad': mean, 'cx_error_px': cx,
                                        'contact_x_m': distance, 'area': area, 'frames': len(valid)}
                    pulse = None
                    center_strafe = False
                    # Did the previous pulse move what it was meant to move? A 0.05 s pulse can be
                    # too short to overcome the wheel deadband (90800: 99 forward pulses, no motion),
                    # so a pulse that changes nothing is lengthened, and an overshoot is shortened.
                    measure = {'turn': cx, 'fwd': distance, 'lat': mean}
                    # Within one spread tolerance of the +-45 deg cut the sign of the batch yaw is not resolvable
                    # (elephant_r01: the same edge read -44.7 and +44.9 deg on consecutive frames).
                    near_cut = self.edge_hyst and abs(mean) > math.pi / 4 - math.radians(spread_tol_deg)
                    if self.last is not None:
                        mode0, before, sign0 = self.last
                        change = measure[mode0] - before
                        if self.edge_hyst and mode0 == 'lat':
                            change = wrap90(change)
                        dead = {'turn': 3.0, 'fwd': .002, 'lat': math.radians(.6)}[mode0]
                        if abs(change) < dead:
                            if mode0 == 'turn':
                                self.duration['turn'] = _turn_step_up(self.duration['turn'])
                                self.turn_osc_at_min = 0
                            else:
                                self.duration[mode0] = min(.15, self.duration[mode0] + .025)
                        elif mode0 == 'turn' and before * measure['turn'] < 0:
                            cur_turn = self.duration['turn']
                            if cur_turn > .05 + 1e-9:
                                self.duration['turn'] = _turn_step_down(cur_turn)
                            elif self.turn_flips >= 1 or abs(cx) > 30 or abs(change) > 60:
                                next_turn = _turn_step_down(cur_turn)
                                if next_turn < cur_turn - 1e-9:
                                    self.duration['turn'] = next_turn
                                    self.turn_osc_at_min = 0
                                    self.strafe_center_used = 0
                                else:
                                    self.turn_osc_at_min += 1
                                    self.min_turn_step_px = max(self.min_turn_step_px, abs(change))
                        elif mode0 == 'lat' and before * measure['lat'] < 0 and not (
                                self.edge_hyst and max(abs(before), abs(measure['lat'])) > math.pi / 4 - math.radians(spread_tol_deg)):
                            self.duration['lat'] = max(.05, self.duration['lat'] - .025)
                        elif mode0 == 'fwd' and (before - target_m) * (distance - target_m) < 0:
                            self.duration['fwd'] = max(.05, self.duration['fwd'] - .025)
                        self.last = None
                    # Order: keep the box in view, orbit to the face, centre, then fix the range.
                    # A 0.05 s wheel pulse barely moves the base and a 0.10 s turn moves the box
                    # by about 65 px, so the centring band is 30 px, not 16 (90810 oscillated).
                    # The range estimate reads about 5 mm short of the true base-to-box distance when squared up
                    # (13 runs), and the grasp held at 0.206-0.220 m true distance but not always at 0.219 m, so the
                    # target is 0.203 m estimated (0.208 m true) with a 0.196-0.210 m band.
                    # The range band was +/-1 cm: 90810 stood 3 cm too far with a +/-2 cm band and
                    # the grasp failed; with range pulses it stood 1.3 cm off and the grasp held.
                    if self.force:
                        # Quarter orbit towards the next face: keep stepping sideways in one direction.
                        # The tilt estimate climbs to 45 deg and wraps to -45 deg. Right at the diagonal the
                        # estimate flips sign from frame to frame (90800: -42 deg, then +41 deg), and the
                        # nearest-face rule then walked back to the narrow face. So the forced direction is
                        # kept until the estimate is clearly past the diagonal: wrapped, and within 25 deg of
                        # the next face on its far side.
                        if self.force_prev is not None and self.force * (mean - self.force_prev) < -.5:
                            self.wrapped = True
                        self.force_prev = mean
                        if self.wrapped and -math.radians(25) < self.force * mean < 0:
                            self.force, self.long_edges = 0, []
                            self.turn_osc_at_min, self.strafe_center_used = 0, 0
                    turn_stalled = self.turn_osc_at_min >= 2
                    min_turn_tol = min(60.0, 0.55 * self.min_turn_step_px) if turn_stalled else 30.0
                    if self.force:
                        if abs(cx) > 60:
                            pulse = ('turn', -math.copysign(1, cx), self.duration['turn'])
                        else:
                            pulse = ('lat', float(self.force), self.duration['lat'])
                    elif abs(cx) > 60:
                        if turn_stalled and abs(cx) <= max(60.0, 0.55 * self.min_turn_step_px) and self.strafe_center_used < 2:
                            pulse = ('lat', -math.copysign(1, cx), .05)
                            center_strafe = True
                            self.strafe_center_used += 1
                        else:
                            pulse = ('turn', -math.copysign(1, cx), self.duration['turn'])
                    elif abs(mean) > math.radians(_yaw_tol_deg()):
                        lat_sign = self.last_lat if (near_cut and self.last_lat) else -math.copysign(1, mean)
                        pulse = ('lat', lat_sign, self.duration['lat'])
                    elif abs(cx) > 30 and not (turn_stalled and self.strafe_center_used >= 2 and abs(cx) <= min_turn_tol):
                        if turn_stalled and self.strafe_center_used < 2:
                            pulse = ('lat', -math.copysign(1, cx), .05)
                            center_strafe = True
                            self.strafe_center_used += 1
                        else:
                            pulse = ('turn', -math.copysign(1, cx), self.duration['turn'])
                    elif _cx_tol_px() < 30.0 and _cx_tol_px() < abs(cx) <= 30.0 and self.strafe_center_used < 6:
                        pulse = ('lat', -math.copysign(1, cx), .075 if abs(cx) > 18 else .06)
                        center_strafe = True
                        self.strafe_center_used += 1
                    elif distance < (target_m - .007) or distance > (target_m + .007):
                        pulse = ('fwd', math.copysign(1, distance - target_m), self.duration['fwd'])
                        self.turn_osc_at_min, self.strafe_center_used = 0, 0
                    else:
                        width = median(self.long_edges) if len(self.long_edges) >= 3 else None
                        row['face_check'] = {'long_edge_m': width, 'samples': len(self.long_edges)}
                        wide_thresh = _wide_edge_m()
                        if wide_thresh > 0.0 and width is not None and width < wide_thresh and not self.quarter_used:
                            self.quarter_used, self.force, self.force_prev = True, 1, mean
                            self.face = 'narrow_seen'
                            self.turn_osc_at_min, self.strafe_center_used = 0, 0
                            pulse = ('lat', 1.0, self.duration['lat'])
                        else:
                            self.face = ('unverified' if width is None else
                                         'wide' if width >= wide_thresh else 'narrow_after_quarter')
                            self.done, self.reason = True, 'aligned_' + self.face + '_face'
                    if pulse:
                        if not center_strafe:
                            self.last = (pulse[0], measure[pulse[0]], pulse[1])
                            if pulse[0] == 'lat':
                                self.last_lat = pulse[1]
                        if pulse[0] == 'turn':
                            if self.last_turn_sign and pulse[1] != self.last_turn_sign:
                                self.turn_flips += 1
                            else:
                                self.turn_flips = 0
                                self.turn_osc_at_min = 0
                                self.strafe_center_used = 0
                            self.last_turn_sign = pulse[1]
                    if pulse:
                        mode, sign, duration = pulse
                        pattern = {'fwd': [1,1,1,1], 'lat': [-1,1,1,-1], 'turn': [-1,1,-1,1]}[mode]
                        cmd['wheels'] = [.35*sign*p for p in pattern]
                        cmd['duration_s'] = [duration]*4
                        row['pulse'] = {'mode': mode, 'sign': sign, 'duration_s': duration}
                        if center_strafe:
                            row['pulse']['center_strafe'] = True
                        self.pulses.append(dict(row['pulse'], tick=row['tick']))
                        if mode == 'turn':
                            self.previous = None
                        self.rest = self.settle_ticks
        if len(self.pulses) >= 260 or self.ticks >= 1600:
            self.done, self.reason = True, 'alignment_budget'
        row['command'] = cmd
        self.trace.append(row)
        return self.contract.command(cmd)
