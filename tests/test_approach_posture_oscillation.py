"""Root fix for the ras2 approach hunting loop (2026-12-05, pick try 1): posture dependent camera pitch table, posture
commit (hysteresis) and the oscillation watchdog. Everything here is opt-in, so the simulator defaults are checked too."""
import importlib.util
import json
import math
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PARTS = ROOT / 'solo_pipeline' / 'harness' / 'approach_survey_v1_parts'


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope='module')
def gp():
    return _load('gp_posture_test', PARTS / 'ground_projection.py')


@pytest.fixture(scope='module')
def ac():
    return _load('ac_posture_test', PARTS / 'approach_core.py')


@pytest.fixture()
def contract():
    from harness import grasp_act_contract as c
    return c


TABLE = [[740, 2320, 8.0], [780, 2380, 6.0], [700, 2440, 4.5], [500, 2500, -1.0]]


# ---- 1. per-posture camera pitch table -------------------------------------------------------------------------

def test_pitch_table_interpolates_on_the_posture_polyline_and_clamps(gp):
    rows = gp.parse_pitch_table(TABLE)
    assert gp.pitch_table_offset(rows, 740, 2320) == pytest.approx(8.0)
    assert gp.pitch_table_offset(rows, 780, 2380) == pytest.approx(6.0)
    assert gp.pitch_table_offset(rows, 500, 2500) == pytest.approx(-1.0)
    assert gp.pitch_table_offset(rows, 760, 2350) == pytest.approx(7.0)          # half way far -> 780/2380
    assert gp.pitch_table_offset(rows, 740, 2380) == pytest.approx(6.0 - 1.5 * 40 / 80 - 0.0, abs=1.0)  # on the next leg
    assert gp.pitch_table_offset(rows, 800, 2300) == pytest.approx(8.0, abs=1.0)  # clamped before the first row
    assert gp.pitch_table_offset(rows, 400, 2600) == pytest.approx(-1.0)          # clamped after the last row


def test_pitch_table_rejects_bad_input(gp):
    for bad in (None, [], [[740, 2320, 8.0]], [[1, 2, 3, 4], [1, 2, 3, 4]], [[740, 2320, float('nan')], [1, 2, 3]],
                [[740, 2320, True], [1, 2, 3]]):
        with pytest.raises(ValueError):
            gp.parse_pitch_table(bad)


def test_pitch_table_changes_projection_only_when_set(gp, monkeypatch):
    monkeypatch.delenv(gp.PITCH_TABLE_ENV, raising=False)
    monkeypatch.delenv(gp.PITCH_OFFSET_ENV, raising=False)
    gp.set_camera_pitch_table(None)
    near, far = {1: 2000, 3: 500, 4: 2500, 5: 1320, 6: 1500}, {1: 2000, 3: 740, 4: 2320, 5: 1320, 6: 1500}
    assert gp.camera_pitch_offset_deg(near) == 0.0 == gp.camera_pitch_offset_deg()          # simulator default untouched
    monkeypatch.setenv(gp.PITCH_OFFSET_ENV, '3.0')
    assert gp.camera_pitch_offset_deg(near) == 3.0                                           # scalar still works
    monkeypatch.setenv(gp.PITCH_TABLE_ENV, json.dumps(TABLE))
    assert gp.camera_pitch_offset_deg(far) == pytest.approx(8.0)
    assert gp.camera_pitch_offset_deg(near) == pytest.approx(-1.0)
    assert gp.camera_pitch_offset_deg() == 3.0                                               # no posture: scalar
    o_far, _ = gp.camera_extrinsics(far)[0], None
    gp.set_camera_pitch_table([[740, 2320, 0.0], [500, 2500, 0.0]])
    try:
        assert gp.camera_pitch_offset_deg(near) == 0.0                                       # explicit table wins over env
    finally:
        gp.set_camera_pitch_table(None)


def _row_at(gp, post, x_m, off):
    """Image row (column 287) whose floor point is x_m ahead, under camera pitch offset `off` (bisection)."""
    import numpy as np
    gp.set_camera_pitch_offset_deg(off)
    lo, hi = 5.0, 475.0                                        # rows: range falls as the row increases
    for _ in range(40):
        mid = 0.5 * (lo + hi)
        x = float(gp.project_pixels(np.array([[287.0, mid]]), post)[0][0])
        x = x if math.isfinite(x) else float('inf')              # above the horizon: infinitely far
        lo, hi = (mid, hi) if x > x_m else (lo, mid)
    return 0.5 * (lo + hi)


def _range_at(gp, post, row, off):
    import numpy as np
    gp.set_camera_pitch_offset_deg(off)
    return float(gp.project_pixels(np.array([[287.0, row]]), post)[0][0])


def test_a_static_cube_gives_the_same_distance_when_each_posture_has_its_own_offset(gp):
    """One floor point 0.40 m ahead seen from two postures whose true camera pitch offsets differ (8 and 3 deg): with a
    per-posture offset both give 0.40 m, with one shared offset they differ by more than 1 cm (the try-1 hunting)."""
    true = {(740, 2320): 8.0, (640, 2440): 3.0}
    posts = {k: {1: 2000, 3: k[0], 4: k[1], 5: 1320, 6: 1500} for k in true}
    rows = {k: _row_at(gp, posts[k], 0.40, off) for k, off in true.items()}
    try:
        own = {k: _range_at(gp, posts[k], rows[k], true[k]) for k in true}
        shared = {k: _range_at(gp, posts[k], rows[k], 8.0) for k in true}
    finally:
        gp.set_camera_pitch_offset_deg(None)
    assert max(abs(v - 0.40) for v in own.values()) < 0.002
    assert abs(shared[(640, 2440)] - shared[(740, 2320)]) > 0.01


# ---- 2. calibration / adapter plumbing -------------------------------------------------------------------------

def test_vision_table_and_flags_parse_and_reach_the_environment(tmp_path):
    from real_robot.adapter import Sim2RealAdapter
    from real_robot.calibration import load as load_calibration
    raw = json.loads((ROOT / 'configs' / 'real_robot' / 'ras2.json').read_text())
    raw['vision'] = dict(raw.get('vision') or {}, camera_pitch_table=TABLE, approach_posture_commit=True,
                         approach_oscillation_watchdog=True)
    p = tmp_path / 'cal.json'
    p.write_text(json.dumps(raw))
    adapter = Sim2RealAdapter.from_file(str(p))
    env = adapter.vision_env()
    assert json.loads(env['UGRP_CAMERA_PITCH_TABLE']) == [list(map(float, r)) for r in TABLE]
    assert env['UGRP_APPROACH_POSTURE_COMMIT'] == '1' and env['UGRP_APPROACH_OSC_WATCHDOG'] == '1'
    import os
    with adapter.vision_context():
        assert os.environ['UGRP_APPROACH_OSC_WATCHDOG'] == '1'
    assert 'UGRP_APPROACH_OSC_WATCHDOG' not in os.environ
    # defaults: nothing leaks into the environment
    raw['vision'].pop('camera_pitch_table'); raw['vision'].pop('approach_posture_commit'); raw['vision'].pop('approach_oscillation_watchdog')
    p.write_text(json.dumps(raw))
    env = Sim2RealAdapter.from_file(str(p)).vision_env()
    assert not {'UGRP_CAMERA_PITCH_TABLE', 'UGRP_APPROACH_POSTURE_COMMIT', 'UGRP_APPROACH_OSC_WATCHDOG'} & set(env)
    for bad in ([[740, 2320, 8.0]], [[740, 2320], [1, 2]], [[9999, 2320, 1.0], [740, 2320, 1.0]],
                [[740, 2320, 99.0], [740, 2320, 1.0]]):
        raw['vision']['camera_pitch_table'] = bad
        p.write_text(json.dumps(raw))
        with pytest.raises(ValueError):
            load_calibration(str(p))


# ---- 3. posture commit (hysteresis) ----------------------------------------------------------------------------

def _servo(ac, contract, hint_m=0.22):
    ap = ac.ApproachServo('red', contract, {'distance_m': hint_m, 'bearing_rad': 0.0, 'facing_rad': 0.0})
    ap.stage = 'approach'
    ap.nav_steps = []
    return ap


def test_commit_enters_at_near_range_holds_through_short_loss_and_releases(ac, contract, monkeypatch):
    monkeypatch.setenv('UGRP_APPROACH_POSTURE_COMMIT', '1')
    ap = _servo(ac, contract)
    near = ac.posture_for(ac.D_STOP_M)
    for k, d in enumerate((0.40, 0.36, 0.32, 0.28)):
        ap._commit_update(k, d)
        assert ap._commit is None                               # too far to commit
    ap._commit_update(4, 0.24)
    assert ap._commit is not None and ap._commit['posture'] == near
    for k in range(ac.COMMIT_LOST_TICKS):                       # short loss: the arm stays at the near posture
        ap.posture = ac.posture_for(0.55)
        assert ap._commit_hold_lost(2 + k) is True
        assert ap.posture == near
    assert ap._commit_hold_lost(99) is False                    # long loss: released
    assert ap._commit is None
    assert [e['kind'] for e in ap.commit_events] == ['enter', 'release']
    assert ap.commit_events[-1]['why'] == 'lost'


def test_commit_releases_on_a_distance_jump_and_does_not_reenter_on_the_same_tick(ac, contract, monkeypatch):
    monkeypatch.setenv('UGRP_APPROACH_POSTURE_COMMIT', '1')
    ap = _servo(ac, contract)
    ap._commit_update(0, 0.24)
    ap._commit_update(1, 0.24)
    assert ap._commit is not None
    ap._commit_update(2, 0.24 + ac.COMMIT_JUMP_M + 0.02)        # the blob was swapped / the range jumped
    assert ap._commit is None and ap.commit_events[-1]['why'] == 'distance_jump'
    for k, d in enumerate((0.30, 0.26, 0.24)):
        ap._commit_update(3 + k, d)
    assert ap._commit is not None                               # a stable reading after the jump can commit again


def test_commit_is_off_by_default(ac, contract, monkeypatch):
    monkeypatch.delenv('UGRP_APPROACH_POSTURE_COMMIT', raising=False)
    ap = _servo(ac, contract)
    ap._commit_update(0, 0.20)
    assert ap._commit is None and ap._commit_hold_lost(1) is False and ap.commit_events == []


def _jpg(rect):
    cv2 = pytest.importorskip('cv2')
    import numpy as np
    img = np.full((480, 640, 3), (90, 90, 90), dtype=np.uint8)
    if rect is not None:
        x0, y0, x1, y1 = rect
        img[y0:y1, x0:x1] = (30, 20, 235)
    ok, enc = cv2.imencode('.jpg', img)
    assert ok
    return enc.tobytes()


def test_posture_does_not_toggle_when_the_blob_flickers_near_the_cube(ac, contract, monkeypatch):
    """Whole blob, lost, whole, lost ... at near range: with the commit the arm posture never changes; without it the
    lost ticks send the arm to the odometry posture (the try-1 toggling)."""
    cv2 = pytest.importorskip('cv2')
    blob = _jpg((225, 290, 355, 420))
    empty = _jpg(None)
    postures = {}
    for commit in (True, False):
        if commit:
            monkeypatch.setenv('UGRP_APPROACH_POSTURE_COMMIT', '1')
        else:
            monkeypatch.delenv('UGRP_APPROACH_POSTURE_COMMIT', raising=False)
        ap = _servo(ac, contract, hint_m=0.23)
        seq = []
        for k in range(24):
            ap.step(blob if (k % 6) < 3 else empty, 0.1 * k)
            seq.append(ap.posture[3])
        postures[commit] = seq
    committed = postures[True][3:]
    assert len(set(committed)) <= 2 and committed.count(ac.posture_for(ac.D_STOP_M)[3]) >= len(committed) - 2
    flips = lambda s: sum(1 for a, b in zip(s, s[1:]) if a != b)
    assert flips(postures[True]) <= flips(postures[False])


# ---- 4. oscillation watchdog -----------------------------------------------------------------------------------

def _fwd(sign):
    return ('fwd', 0.35 * sign, 0.10)


def test_watchdog_fires_on_alternating_pulses_within_three_seconds(ac, contract):
    ap = _servo(ac, contract)
    why = None
    for tick in range(30):
        why = ap._osc_check(tick, _fwd(1 if tick % 2 == 0 else -1), None)
        if why:
            break
    assert why is not None and tick < 30
    assert (tick + 1) * ac.PERIOD_S <= 3.0


def test_watchdog_fires_when_forward_and_back_pulses_make_no_net_progress(ac, contract):
    ap = _servo(ac, contract)
    pulses = {0: _fwd(1), 4: _fwd(-1), 8: _fwd(1), 12: _fwd(-1), 16: _fwd(1)}
    why = None
    for tick in range(30):
        why = ap._osc_check(tick, pulses.get(tick), None)
        if why:
            break
    assert why and why.startswith('no_progress')


def test_watchdog_fires_on_posture_flips(ac, contract):
    ap = _servo(ac, contract)
    why, p3 = None, 700
    for tick in range(30):
        before = p3
        p3 = 500 if p3 == 700 else 700
        ap.posture = dict(ap.posture); ap.posture[3] = p3
        why = ap._osc_check(tick, None, before)
        if why:
            break
    assert why and why.startswith('posture_flips') and tick < 12


def test_watchdog_stays_quiet_on_a_normal_approach(ac, contract):
    ap = _servo(ac, contract)
    for tick in range(120):
        pulse = _fwd(1) if tick % 3 == 0 else None                 # steady forward pulses, then a settle
        before = 740 if tick < 40 else 500
        ap.posture = dict(ap.posture); ap.posture[3] = 740 if tick < 40 else 500
        assert ap._osc_check(tick, pulse, before) is None


def test_watchdog_ends_the_approach_with_approach_oscillation_and_the_pick_aborts(ac, contract, monkeypatch):
    monkeypatch.setenv('UGRP_APPROACH_OSC_WATCHDOG', '1')
    monkeypatch.delenv('UGRP_ABORT_ON_APPROACH_FAIL', raising=False)
    ap = _servo(ac, contract)
    monkeypatch.setattr(ap, '_osc_check', lambda tick, pulse, p3: 'alternating_pulses: test')
    row = ap.step(_jpg((235, 300, 345, 410)), 0.0)
    assert ap.arrived and ap.reason == 'approach_oscillation'
    assert ap.oscillation['why'] == 'alternating_pulses: test'
    assert all(w == 0.0 for w in row['wheels'])                  # wheels stopped
    assert ap.summary()['oscillation']['why'] if hasattr(ap, 'summary') else True

    from real_robot.pick_brain import PickBrain
    from harness import grasp_act_contract as c
    brain = PickBrain(lambda obs, jpegs: [[0.0] * 1], kind='red')
    brain.begin(0.0)
    brain.approach.arrived = True
    brain.approach.reason = 'approach_oscillation'
    val, src = brain.step(_jpg(None), 0.1)
    assert src == 'abort' and brain.abort_reason == 'approach_failed:approach_oscillation' and brain.finished
    assert all(w == 0.0 for w in val['wheels'])


def test_watchdog_is_off_by_default(ac, contract, monkeypatch):
    monkeypatch.delenv('UGRP_APPROACH_OSC_WATCHDOG', raising=False)
    ap = _servo(ac, contract)
    monkeypatch.setattr(ap, '_osc_check', lambda *a: 'must not be called')
    ap.step(_jpg((235, 300, 345, 410)), 0.0)
    assert ap.reason != 'approach_oscillation'


def test_first_contact_fix_comes_before_any_motion_or_tilt_change(ac, contract, monkeypatch):
    """Try 2 on ras2: the area distance changed with the arm posture, so the tilt flipped from tick 2. With commit and
    contact mode the robot first stands still at its start posture until a floor-contact range is measured."""
    monkeypatch.setenv('UGRP_APPROACH_POSTURE_COMMIT', '1')
    monkeypatch.setenv('UGRP_APPROACH_CONTACT_TARGET_M', '0.18')
    ap = _servo(ac, contract, hint_m=0.34)
    start = dict(ap.posture)
    blob = _jpg((200, 250, 260, 330))               # whole cube at the far tilt, ~0.3 m
    rows = [ap.step(blob, 0.1 * k) for k in range(ac.CONTACT_SETTLE_TICKS + 3)]
    fixed_at = next(k for k, t in enumerate(ap.trace) if t.get('contact_m') is not None)
    assert fixed_at >= ac.CONTACT_SETTLE_TICKS
    for k in range(fixed_at):                        # still, arm unchanged until the first fix
        assert all(w == 0.0 for w in rows[k]['wheels']), k
        assert ap.trace[k]['posture'] == {3: start[3], 4: start[4]} or ap.trace[k]['posture'] == {'3': start[3], '4': start[4]}, k
    assert ap._contact_fixed is True


def test_first_fix_wait_is_off_without_the_flags(ac, contract, monkeypatch):
    monkeypatch.delenv('UGRP_APPROACH_POSTURE_COMMIT', raising=False)
    monkeypatch.setenv('UGRP_APPROACH_CONTACT_TARGET_M', '0.18')
    ap = _servo(ac, contract, hint_m=0.34)
    blob = _jpg((200, 250, 260, 330))
    rows = [ap.step(blob, 0.1 * k) for k in range(4)]
    assert any(any(w != 0.0 for w in r['wheels']) for r in rows)      # old behaviour: it moves at once


# ---- 5. ACT lateral-run and cube-shift guards (ras2 pick-08: ACT strafed right for 11 ticks, cube left the view) -----

def _brain(wheels, monkeypatch, **env):
    from real_robot.pick_brain import ACT_HANDOVER_PWM, PickBrain
    from harness import grasp_act_contract as c
    for k, v in env.items():
        monkeypatch.setenv(k, str(v))
    row = c.command({'t': 0.0, 'wheels': list(wheels), 'duration_s': [0.1 if any(wheels) else 0.0] * 4,
                     'pwm': dict(ACT_HANDOVER_PWM)})
    vec = c.encode_action(row, done=False)
    brain = PickBrain(lambda obs, jpegs: [list(vec) for _ in range(c.CHUNK)], kind='red', act_only=True)
    brain.begin(0.0)
    return brain


def test_act_lateral_run_guard_stops_after_more_than_n_same_direction_strafe_ticks(monkeypatch):
    strafe = [0.35, -0.35, -0.35, 0.35]
    brain = _brain(strafe, monkeypatch, UGRP_ACT_MAX_LATERAL_RUN=3)
    cube = _jpg((240, 200, 340, 300))
    srcs = []
    for tick in range(1, 9):
        val, src = brain.step(cube, tick * 0.1)
        srcs.append(src)
        if src == 'abort':
            break
    assert srcs[-1] == 'abort' and brain.abort_reason == 'act_lateral_run'
    assert srcs.count('act') == 3                                     # three strafe ticks are allowed, the 4th aborts
    assert val['wheels'] == [0.0, 0.0, 0.0, 0.0]


def test_act_lateral_run_guard_ignores_forward_drive_and_alternating_strafe(monkeypatch):
    cube = _jpg((240, 200, 340, 300))
    brain = _brain([0.35] * 4, monkeypatch, UGRP_ACT_MAX_LATERAL_RUN=3)         # straight drive is not lateral
    for tick in range(1, 9):
        _, src = brain.step(cube, tick * 0.1)
    assert src == 'act' and brain.abort_reason is None
    from real_robot.pick_brain import _lateral_sign
    assert _lateral_sign([0.35, -0.35, -0.35, 0.35]) == 1 and _lateral_sign([-0.35, 0.35, 0.35, -0.35]) == -1
    assert _lateral_sign([0.35] * 4) == 0 and _lateral_sign([0.35, 0, 0, 0.35]) == 0 and _lateral_sign([0.0] * 4) == 0


def test_act_cube_shift_guard_stops_when_the_cube_slides_while_the_wheels_drive(monkeypatch):
    pytest.importorskip('cv2')
    brain = _brain([0.35, 0.35, 0.35, 0.35], monkeypatch, UGRP_ACT_MAX_CUBE_SHIFT_PX=40)
    base = _jpg((240, 200, 340, 300))
    moved = _jpg((140, 200, 240, 300))                                   # cube 100 px to the left
    for tick in range(1, 4):
        _, src = brain.step(base, tick * 0.1)
        assert src == 'act'
    for tick in range(4, 7):
        val, src = brain.step(moved, tick * 0.1)
        if src == 'abort':
            break
    assert src == 'abort' and brain.abort_reason == 'act_cube_shift'
    # arm-only motion (wheels still) must not trip it
    brain2 = _brain([0.0] * 4, monkeypatch, UGRP_ACT_MAX_CUBE_SHIFT_PX=40)
    brain2.step(base, 0.1)
    for tick in range(2, 6):
        _, src = brain2.step(moved, tick * 0.1)
    assert src == 'act' and brain2.abort_reason is None
