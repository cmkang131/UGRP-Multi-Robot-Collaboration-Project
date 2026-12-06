"""Offline unit tests for PR #741 downward 3-posture survey + recheck + stable corrections
integrated cleanly onto PR #738 (posture commit, first-fix wait, oscillation watchdog, PickBrain guards).
"""
from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / 'solo_pipeline') not in sys.path:
    sys.path.insert(0, str(ROOT / 'solo_pipeline'))

HARNESS_DIR = ROOT / 'solo_pipeline' / 'harness'
PARTS_DIR = HARNESS_DIR / 'approach_survey_v1_parts'


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope='module')
def survey_mod():
    return _load('approach_survey_v1', HARNESS_DIR / 'approach_survey_v1.py')


@pytest.fixture(scope='module')
def gp_mod(survey_mod):
    return survey_mod._load('ground_projection')


@pytest.fixture(scope='module')
def ac_mod(survey_mod):
    return survey_mod._load('approach_core')


@pytest.fixture()
def contract():
    from harness import grasp_act_contract as c
    return c


@pytest.fixture(autouse=True)
def _clean_survey_env(monkeypatch, gp_mod):
    for key in (
        'UGRP_SURVEY_LOOK_DOWN',
        'UGRP_SURVEY_EARLY_STOP',
        'UGRP_SURVEY_SIZE_RATIO_MIN',
        'UGRP_APPROACH_STABLE_CORRECTIONS',
        'UGRP_APPROACH_POSTURE_COMMIT',
        'UGRP_APPROACH_OSC_WATCHDOG',
        'UGRP_APPROACH_CONTACT_TARGET_M',
        'UGRP_APPROACH_VISUAL_CLOSED_LOOP',
        'UGRP_GRASP_STOP_AFTER_LIFT',
        'UGRP_CAMERA_PITCH_OFFSET_DEG',
        'UGRP_CAMERA_PITCH_TABLE',
        'UGRP_APPROACH_AREA_SCALE',
    ):
        monkeypatch.delenv(key, raising=False)
    gp_mod.set_camera_pitch_offset_deg(None)
    gp_mod.set_camera_pitch_table(None)


def _encode_jpg(rect=None, color_bgr=(30, 20, 235)) -> bytes:
    cv2 = pytest.importorskip('cv2')
    import numpy as np
    img = np.full((480, 640, 3), (90, 90, 90), dtype=np.uint8)
    if rect is not None:
        x0, y0, x1, y1 = rect
        img[y0:y1, x0:x1] = color_bgr
    ok, enc = cv2.imencode('.jpg', img)
    assert ok
    return enc.tobytes()


def _row_for_floor_x(gp_mod, posture: dict[int, int], x_m: float, col: float = 287.0) -> float | None:
    """Return image row at `col` whose floor projection under `posture` hits x_m ahead, or None if off-frame."""
    import numpy as np
    lo, hi = 5.0, 474.0
    x_lo = float(gp_mod.project_pixels(np.array([[col, lo]]), posture)[0][0])
    x_hi = float(gp_mod.project_pixels(np.array([[col, hi]]), posture)[0][0])
    if not math.isfinite(x_hi) or x_m < x_hi:
        return None
    if math.isfinite(x_lo) and x_m > x_lo:
        return None
    for _ in range(40):
        mid = 0.5 * (lo + hi)
        x = float(gp_mod.project_pixels(np.array([[col, mid]]), posture)[0][0])
        x = x if math.isfinite(x) else float('inf')
        lo, hi = (mid, hi) if x > x_m else (lo, mid)
    return 0.5 * (lo + hi)


def _assert_zero_wheels(cmd: dict) -> None:
    assert cmd['wheels'] == [0.0, 0.0, 0.0, 0.0]
    assert cmd['duration_s'] == [0.0, 0.0, 0.0, 0.0]


# ---- 1. Default-off preserves 39-frame level survey ------------------------------------------------------------

def test_default_off_preserves_39_frame_level_survey(survey_mod, contract):
    pytest.importorskip('cv2')
    empty = _encode_jpg(None)
    sa = survey_mod.SurveyApproach(contract, lambda entries: None)
    assert sa.look_down is False
    assert len(sa._survey_poses) == len(survey_mod.PAN_SEQUENCE) == 13

    seen_tilts = set()
    seen_levels = set()
    t = 0.0
    while not sa.arrived:
        if sa.stage == 'survey':
            seen_levels.add(sa.survey_level)
        cmd = sa.step(empty, t)
        t = round(t + 0.1, 3)
        _assert_zero_wheels(cmd)
        seen_tilts.add((cmd['pwm']['3'], cmd['pwm']['4']))

    assert sa.reason == 'not_found'
    assert sa.survey.evidence['frames'] == 39
    assert seen_levels == {'level'}
    assert seen_tilts == {(survey_mod.FAR_POSTURE[3], survey_mod.FAR_POSTURE[4])}
    rec = sa.record()
    assert 'scan_poses' not in rec['survey']
    assert rec['stage_ticks']['init'] == survey_mod.INIT_TICKS
    assert rec['stage_ticks']['survey'] == 13 * (survey_mod.POSE_SETTLE_TICKS + survey_mod.POSE_FRAMES)
    assert rec['stage_ticks']['restore'] == survey_mod.RESTORE_TICKS


def test_survey_observe_rejects_unplanned_tilt_changes(survey_mod):
    pytest.importorskip('cv2')
    empty = _encode_jpg(None)
    base = survey_mod._load('approach_core')
    student = survey_mod._load('survey_observe')

    # Default Survey permits pan changes only.
    s_level = student.Survey(base)
    s_level.observe(empty, dict(survey_mod.FAR_POSTURE))
    s_level.observe(empty, {**survey_mod.FAR_POSTURE, 6: 1250})
    with pytest.raises(ValueError, match='pan changes only'):
        s_level.observe(empty, base.posture_for(0.20))

    # Tilted Survey accepts planned postures and rejects unplanned ones.
    planned = (survey_mod.FAR_POSTURE, base.posture_for(0.25), base.posture_for(0.20))
    s_tilt = student.Survey(base, tilt_postures=planned)
    for p in planned:
        s_tilt.observe(empty, {**p, 6: 1250})
    with pytest.raises(ValueError, match='outside the planned postures'):
        s_tilt.observe(empty, {1: 2000, 3: 600, 4: 2400, 5: 1320, 6: 1500})


# ---- 2. UGRP_SURVEY_LOOK_DOWN=1 scans 3 postures (81 frames), 0 wheel cmds, returns to level -------------------

def test_look_down_scans_3_postures_81_frames_zero_wheels_and_restores_level(survey_mod, contract, monkeypatch):
    pytest.importorskip('cv2')
    monkeypatch.setenv('UGRP_SURVEY_LOOK_DOWN', '1')
    empty = _encode_jpg(None)
    sa = survey_mod.SurveyApproach(contract, lambda entries: None)
    assert sa.look_down is True
    assert len(sa._survey_poses) == 13 + 9 + 5 == 27

    expected_tilts = {
        'level': (survey_mod.FAR_POSTURE[3], survey_mod.FAR_POSTURE[4]),
        'mid': (sa.baseline.posture_for(0.25)[3], sa.baseline.posture_for(0.25)[4]),
        'down': (sa.baseline.posture_for(0.20)[3], sa.baseline.posture_for(0.20)[4]),
    }

    level_order = []
    tilts_by_level = {'level': set(), 'mid': set(), 'down': set()}
    restore_pwms = []
    t = 0.0
    while not sa.arrived:
        stage_before = sa.stage
        level_before = sa.survey_level
        cmd = sa.step(empty, t)
        t = round(t + 0.1, 3)
        _assert_zero_wheels(cmd)
        if stage_before == 'survey':
            if not level_order or level_order[-1] != level_before:
                level_order.append(level_before)
            # While dwelling on a pose (before switching to the next level/restore), posture matches its level.
            if sa.stage == 'survey' and sa.survey_level == level_before:
                tilts_by_level[level_before].add((cmd['pwm']['3'], cmd['pwm']['4']))
        elif stage_before == 'restore':
            restore_pwms.append({int(k): int(v) for k, v in cmd['pwm'].items()})

    assert sa.reason == 'not_found'
    assert sa.survey_level is None
    assert sa.survey.evidence['frames'] == 81
    assert level_order == ['level', 'mid', 'down']
    for lvl, tilt in expected_tilts.items():
        assert tilts_by_level[lvl] == {tilt}
    # Restored cleanly back to level FAR_POSTURE for RESTORE_TICKS ticks.
    assert len(restore_pwms) == survey_mod.RESTORE_TICKS
    assert all(p == survey_mod.FAR_POSTURE for p in restore_pwms)
    rec = sa.record()
    assert len(rec['survey']['scan_poses']) == 27
    assert [p['level'] for p in rec['survey']['scan_poses'][:13]] == ['level'] * 13
    assert [p['level'] for p in rec['survey']['scan_poses'][13:22]] == ['mid'] * 9
    assert [p['level'] for p in rec['survey']['scan_poses'][22:]] == ['down'] * 5


# ---- 3. Close-range cube visible ONLY in lowest posture -> projected with applied angles -> recheck -> approach -

def test_close_range_cube_only_visible_in_down_posture_projected_rechecked_and_handed_off(
    survey_mod, gp_mod, contract, monkeypatch
):
    pytest.importorskip('cv2')
    monkeypatch.setenv('UGRP_SURVEY_LOOK_DOWN', '1')

    far_post = dict(survey_mod.FAR_POSTURE)
    mid_post = survey_mod._load('approach_core').posture_for(0.25)
    down_post = survey_mod._load('approach_core').posture_for(0.20)

    # Choose a close-range floor contact x_contact_m visible ONLY in the lowest ('down') posture.
    x_contact_m = 0.175
    assert _row_for_floor_x(gp_mod, far_post, x_contact_m) is None
    assert _row_for_floor_x(gp_mod, mid_post, x_contact_m) is None
    row_down = _row_for_floor_x(gp_mod, down_post, x_contact_m)
    assert row_down is not None and 80.0 < row_down < 450.0

    y1 = int(round(row_down))
    cube_rect = (255, y1 - 55, 320, y1 + 1)
    cube_jpg = _encode_jpg(cube_rect)
    empty_jpg = _encode_jpg(None)

    # Confirm the same pixel blob would NOT project to ~0.175 m under FAR_POSTURE (proving actual down angles used).
    import numpy as np
    far_proj = gp_mod.project_pixels(np.array([[287.0, float(y1)]]), far_post)[0]
    down_proj = gp_mod.project_pixels(np.array([[287.0, float(y1)]]), down_post)[0]
    assert abs(float(down_proj[0]) - x_contact_m) < 0.005
    assert (not math.isfinite(float(far_proj[0]))) or abs(float(far_proj[0]) - x_contact_m) > 0.10

    sa = survey_mod.SurveyApproach(contract, lambda entries: 0 if entries else None)
    applied_pwm = dict(survey_mod.FAR_POSTURE)
    t = 0.0
    stages_visited = []

    while sa.stage != 'approach' and not sa.arrived:
        if not stages_visited or stages_visited[-1] != sa.stage:
            stages_visited.append(sa.stage)
        # Camera sees the close cube ONLY when the robot is actually holding the down tilt and pan=1500.
        in_down_center = (
            applied_pwm[3] == down_post[3]
            and applied_pwm[4] == down_post[4]
            and applied_pwm[6] == 1500
        )
        frame = cube_jpg if in_down_center else empty_jpg
        cmd = sa.step(frame, t)
        t = round(t + 0.1, 3)
        _assert_zero_wheels(cmd)
        applied_pwm = {int(k): int(v) for k, v in cmd['pwm'].items()}

    assert not sa.arrived
    assert sa.stage == 'approach'
    assert stages_visited == ['init', 'survey', 'restore', 'recheck']
    assert sa.survey.evidence['frames'] == 81
    assert sa.index == 0
    assert len(sa.entries) == 1

    expected_dist = x_contact_m + sa.student.CENTER_CORRECTION_M
    assert sa.entries[0]['kind'] == 'red'
    assert sa.entries[0]['distance_m'] == pytest.approx(expected_dist, abs=0.01)
    assert abs(sa.entries[0]['bearing_rad']) < 0.05

    # Recheck confirmed at the approach tilt and handed the projected distance to ApproachServo.
    recheck_logs = [e for e in sa.stage_log if e['stage'] == 'recheck']
    assert len(recheck_logs) == 1 and recheck_logs[0]['confirmed'] is True
    assert recheck_logs[0]['pwm'][3] == down_post[3] and recheck_logs[0]['pwm'][4] == down_post[4]
    assert sa.servo is not None
    assert sa.servo.hint['distance_m'] == pytest.approx(expected_dist, abs=0.01)

    # First approach step executes cleanly.
    cmd = sa.step(cube_jpg, t)
    assert cmd is not None and len(sa.trace) == 1


def test_recheck_aborts_without_driving_when_near_target_not_reconfirmed(
    survey_mod, gp_mod, contract, monkeypatch
):
    pytest.importorskip('cv2')
    monkeypatch.setenv('UGRP_SURVEY_LOOK_DOWN', '1')

    down_post = survey_mod._load('approach_core').posture_for(0.20)
    row_down = _row_for_floor_x(gp_mod, down_post, 0.175)
    assert row_down is not None
    y1 = int(round(row_down))
    cube_jpg = _encode_jpg((255, y1 - 55, 320, y1 + 1))
    empty_jpg = _encode_jpg(None)

    sa = survey_mod.SurveyApproach(contract, lambda entries: 0 if entries else None)
    applied_pwm = dict(survey_mod.FAR_POSTURE)
    t = 0.0
    while not sa.arrived:
        in_down_survey = (
            sa.stage == 'survey'
            and applied_pwm[3] == down_post[3]
            and applied_pwm[4] == down_post[4]
            and applied_pwm[6] == 1500
        )
        # Disappears during recheck -> must abort cleanly with 0 wheel commands.
        frame = cube_jpg if in_down_survey else empty_jpg
        cmd = sa.step(frame, t)
        t = round(t + 0.1, 3)
        _assert_zero_wheels(cmd)
        applied_pwm = {int(k): int(v) for k, v in cmd['pwm'].items()}

    assert sa.arrived is True
    assert sa.reason == 'near_target_not_reconfirmed'
    assert sa.approach_reason == 'near_target_not_reconfirmed'
    assert sa.record()['stage_ticks']['approach'] == 0
    recheck_logs = [e for e in sa.stage_log if e['stage'] == 'recheck']
    assert len(recheck_logs) == 1 and recheck_logs[0]['confirmed'] is False


def test_early_stop_with_look_down_restores_before_far_approach_and_uses_recent_frames(
    survey_mod, gp_mod, contract, monkeypatch
):
    pytest.importorskip('cv2')
    monkeypatch.setenv('UGRP_SURVEY_LOOK_DOWN', '1')
    monkeypatch.setenv('UGRP_SURVEY_EARLY_STOP', '1')

    mid_post = survey_mod._load('approach_core').posture_for(0.25)
    # Place a cube at x=0.50 m (>= RELOOK_DIST_M=0.45) rendered only on the first 'mid' pose.
    row_mid = _row_for_floor_x(gp_mod, mid_post, 0.50)
    assert row_mid is not None
    y1 = int(round(row_mid))
    cube_jpg = _encode_jpg((265, y1 - 40, 310, y1 + 1))
    empty_jpg = _encode_jpg(None)

    sa = survey_mod.SurveyApproach(contract, lambda entries: 0 if entries else None)
    applied_pwm = dict(survey_mod.FAR_POSTURE)
    stages = []
    t = 0.0
    while sa.stage != 'approach' and not sa.arrived:
        if not stages or stages[-1] != sa.stage:
            stages.append(sa.stage)
        in_mid_center = (
            sa.stage == 'survey'
            and applied_pwm[3] == mid_post[3]
            and applied_pwm[4] == mid_post[4]
            and applied_pwm[6] == 1500
        )
        cmd = sa.step(cube_jpg if in_mid_center else empty_jpg, t)
        t = round(t + 0.1, 3)
        _assert_zero_wheels(cmd)
        applied_pwm = {int(k): int(v) for k, v in cmd['pwm'].items()}

    assert sa.stage == 'approach'
    assert stages == ['init', 'survey', 'restore']
    assert sa.survey.evidence['frames'] < 81  # stopped early during mid sweep
    select_log = [e for e in sa.stage_log if e['stage'] == 'select'][-1]
    assert select_log['result'] == 'selected_early' and select_log['level'] == 'mid'
    assert applied_pwm == survey_mod.FAR_POSTURE


# ---- 4. Reconciled approach_core.py (PR #738 + PR #741) & PickBrain UGRP_GRASP_STOP_AFTER_LIFT -----------------

def test_stable_corrections_deadbands_small_tilt_and_requires_two_ticks_for_small_pulse(
    ac_mod, contract, monkeypatch
):
    pytest.importorskip('cv2')
    monkeypatch.setenv('UGRP_APPROACH_STABLE_CORRECTIONS', '1')
    ap = ac_mod.ApproachServo('red', contract, {'distance_m': 0.50, 'bearing_rad': 0.0, 'facing_rad': 0.0})
    ap.stage = 'approach'
    ap.nav_steps = []
    ap.posture = ac_mod.posture_for(0.50)

    # Small lateral offset within (LAT_TOL_M=0.006, 2*LAT_TOL_M=0.012] requires 2 consecutive ticks before pulsing.
    # At d_hat ~ 0.486 m (A=3600), dx ~ +12 px off CX_REF_PX (286.9) gives |lat| ~ 0.0085 m in (0.006, 0.012].
    # Also posture_for(0.486) differs from posture_for(0.50) by < 24 PWM, so the deadband keeps ap.posture fixed.
    start_posture = dict(ap.posture)
    blob_slight_right = _encode_jpg((269, 220, 329, 280))
    r0 = ap.step(blob_slight_right, 0.0)
    assert r0['wheels'] == [0.0, 0.0, 0.0, 0.0]
    assert ap._pending_correction is not None
    assert ap.settled_run == 0  # correction_wait suppresses false settled_run increment
    assert ap.posture == start_posture  # < 24 PWM tilt change deadbanded

    r1 = ap.step(blob_slight_right, 0.1)
    assert any(w != 0.0 for w in r1['wheels'])
    assert ap._pending_correction is None
    assert ap.posture == start_posture


def test_combined_pr738_commit_and_pr741_stable_corrections_coexist_cleanly(ac_mod, contract, monkeypatch):
    """Verify the 3 reconciled approach_core.py conflict zones work when BOTH PR #738 and PR #741 flags are enabled."""
    pytest.importorskip('cv2')
    monkeypatch.setenv('UGRP_APPROACH_POSTURE_COMMIT', '1')
    monkeypatch.setenv('UGRP_APPROACH_CONTACT_TARGET_M', '0.18')
    monkeypatch.setenv('UGRP_APPROACH_STABLE_CORRECTIONS', '1')
    monkeypatch.setenv('UGRP_APPROACH_OSC_WATCHDOG', '1')

    ap = ac_mod.ApproachServo('red', contract, {'distance_m': 0.34, 'bearing_rad': 0.0, 'facing_rad': 0.0})
    ap.stage = 'approach'
    ap.nav_steps = []
    start_posture = dict(ap.posture)
    blob = _encode_jpg((200, 250, 260, 330))

    rows = [ap.step(blob, 0.1 * k) for k in range(ac_mod.CONTACT_SETTLE_TICKS + 3)]
    fixed_at = next(k for k, tr in enumerate(ap.trace) if tr.get('contact_m') is not None)
    assert fixed_at >= ac_mod.CONTACT_SETTLE_TICKS
    for k in range(fixed_at):
        assert rows[k]['wheels'] == [0.0, 0.0, 0.0, 0.0]
        assert ap.trace[k]['posture'] == {'3': start_posture[3], '4': start_posture[4]}
        assert ap.trace[k]['settled_run'] == 0  # correction_wait prevents premature settle during first_fix_wait
    assert ap._contact_fixed is True

    # Held-state posture retention: smooth descent enters commit and holds near posture across short loss.
    near = ac_mod.posture_for(ac_mod.D_STOP_M)
    ap._commit_update(99, 0.28)
    ap._commit_update(100, 0.22)
    assert ap._commit is not None
    ap.posture = ac_mod.posture_for(0.55)
    assert ap._commit_hold_lost(101) is True
    assert ap.posture == near


def test_pick_brain_grasp_stop_after_lift_sets_15_row_hold(monkeypatch):
    from real_robot.pick_brain import ACT_HANDOVER_PWM, PickBrain
    from harness import grasp_act_contract as c

    row = c.command({'t': 0.0, 'wheels': [0.0] * 4, 'duration_s': [0.0] * 4, 'pwm': dict(ACT_HANDOVER_PWM)})
    vec = c.encode_action(row, done=False)
    empty = _encode_jpg(None)

    # Default off -> standard 45-row hold.
    b_default = PickBrain(lambda obs, jpegs: [list(vec) for _ in range(c.CHUNK)], kind='red', act_only=True)
    b_default.begin(0.0)
    b_default.step(empty, 0.1)
    assert b_default.sequence.rule is not None
    assert b_default.sequence.rule.hold_rows == b_default.GraspTransitionRule.HOLD_ROWS == 45

    # Opt-in UGRP_GRASP_STOP_AFTER_LIFT=1 (solo pickup, with_release=False) -> 15-row hold.
    monkeypatch.setenv('UGRP_GRASP_STOP_AFTER_LIFT', '1')
    b_short = PickBrain(lambda obs, jpegs: [list(vec) for _ in range(c.CHUNK)], kind='red', act_only=True)
    b_short.begin(0.0)
    b_short.step(empty, 0.1)
    assert b_short.sequence.rule is not None
    assert b_short.sequence.rule.hold_rows == 15

    # With release enabled, UGRP_GRASP_STOP_AFTER_LIFT=1 does NOT shorten hold_rows.
    b_rel = PickBrain(
        lambda obs, jpegs: [list(vec) for _ in range(c.CHUNK)], kind='red', with_release=True, act_only=True
    )
    b_rel.begin(0.0)
    b_rel.step(empty, 0.1)
    assert b_rel.sequence.rule is not None
    assert b_rel.sequence.rule.hold_rows == 45


# ---- 5. Suite 4 bug fixes: aimed-pan/posture recheck & sim cyan color rule -------------------------------------

def _render_projected_cube_jpg(gp_mod, posture: dict[int, int], cube_xy: tuple[float, float], *,
                               color_bgr=(30, 20, 235), bg_bgr=(168, 144, 126), with_rim: bool = True) -> bytes:
    """Render a 3D floor-resting 34x40x32 mm cube projected through the real fisheye camera model for `posture`."""
    cv2 = pytest.importorskip('cv2')
    import numpy as np

    img = np.full((480, 640, 3), bg_bgr, dtype=np.uint8)
    origin, axes = gp_mod.camera_extrinsics(posture)
    cx, cy = cube_xy
    hx, hy, hz = 0.017, 0.020, 0.032
    corners = np.array([
        [cx + sx * hx, cy + sy * hy, sz * hz]
        for sx in (-1.0, 1.0) for sy in (-1.0, 1.0) for sz in (0.0, 1.0)
    ], dtype=float)
    cam = (corners - origin) @ axes.T
    if np.all(cam[:, 2] > 0.02):
        norm = cam[:, :2] / cam[:, 2:3]
        uv = cv2.fisheye.distortPoints(norm[:, None, :], gp_mod.K, gp_mod.D).reshape(-1, 2)
        hull = cv2.convexHull(np.round(uv).astype(np.int32))
        cv2.fillConvexPoly(img, hull, color_bgr)
    if with_rim:
        yy, xx = np.ogrid[:480, :640]
        # Match sim fisheye lens surround (black outside the image circle, bottom rim near row 462).
        outside = ((xx - 310.0) ** 2 + (yy - 235.0) ** 2) > (245.0 ** 2)
        img[outside] = (0, 0, 0)
    ok, enc = cv2.imencode('.jpg', img)
    assert ok
    return enc.tobytes()


def test_offcenter_near_target_recheck_aims_pan_and_down_posture_and_confirms(
    survey_mod, gp_mod, ac_mod, contract, monkeypatch
):
    """Suite 4 Bug 1 (e.g. seed 91004): off-center near cube rescued in `down` posture must NOT fail recheck
    by aiming fixed pan=1500 at an intermediate tilt (which clipped at the fisheye rim)."""
    pytest.importorskip('cv2')
    monkeypatch.setenv('UGRP_SURVEY_LOOK_DOWN', '1')

    # Off-center near cube matching Suite 4 seed 91004 (d ~ 0.245 m, bearing ~ +17 deg).
    cube_xy = (0.234, 0.071)
    down_post = ac_mod.posture_for(0.20)

    # Confirm the old buggy recheck posture (posture_for(0.245) with pan=1500) clips at the fisheye rim.
    old_recheck_post = ac_mod.posture_for(0.245)
    old_jpg = _render_projected_cube_jpg(gp_mod, old_recheck_post, cube_xy)
    old_survey = survey_mod._load('survey_observe').Survey(ac_mod, tilt_postures=(old_recheck_post,))
    old_survey.observe(old_jpg, old_recheck_post)
    assert old_survey.evidence['whole'] == 0

    sa = survey_mod.SurveyApproach(contract, lambda entries: 0 if entries else None)
    applied_pwm = dict(survey_mod.FAR_POSTURE)
    stages_visited = []
    t = 0.0

    while sa.stage != 'approach' and not sa.arrived:
        if not stages_visited or stages_visited[-1] != sa.stage:
            stages_visited.append(sa.stage)
        frame = _render_projected_cube_jpg(gp_mod, applied_pwm, cube_xy)
        cmd = sa.step(frame, t)
        t = round(t + 0.1, 3)
        _assert_zero_wheels(cmd)
        applied_pwm = {int(k): int(v) for k, v in cmd['pwm'].items()}

    assert not sa.arrived
    assert sa.stage == 'approach'
    # After aimed-pan recheck confirms, SurveyApproach restores pan back to 1500 with 0 wheel cmds before approach.
    assert stages_visited == ['init', 'survey', 'restore', 'recheck', 'restore']
    assert applied_pwm == survey_mod.FAR_POSTURE

    recheck_logs = [e for e in sa.stage_log if e['stage'] == 'recheck']
    assert len(recheck_logs) == 1
    rc = recheck_logs[0]
    assert rc['confirmed'] is True
    assert rc['evidence']['whole'] == survey_mod.POSE_FRAMES
    assert rc['pwm'][3] == down_post[3] and rc['pwm'][4] == down_post[4]
    assert min(survey_mod.NEAR_PAN_SEQUENCE) <= rc['pwm'][6] <= max(survey_mod.NEAR_PAN_SEQUENCE)
    assert rc['pwm'][6] > 1600  # aimed left toward +17 deg bearing


def test_offcenter_mid_target_recheck_aims_pan_and_mid_posture_and_confirms(
    survey_mod, gp_mod, ac_mod, contract, monkeypatch
):
    """Suite 4 Bug 1 (e.g. seed 91010): off-center mid-range cube (< RELOOK_DIST_M) uses `mid` tilt + aimed pan."""
    pytest.importorskip('cv2')
    monkeypatch.setenv('UGRP_SURVEY_LOOK_DOWN', '1')

    cube_xy = (0.339, -0.065)  # d ~ 0.345 m, bearing ~ -11 deg
    mid_post = ac_mod.posture_for(0.25)

    sa = survey_mod.SurveyApproach(contract, lambda entries: 0 if entries else None)
    applied_pwm = dict(survey_mod.FAR_POSTURE)
    t = 0.0

    while sa.stage != 'approach' and not sa.arrived:
        frame = _render_projected_cube_jpg(gp_mod, applied_pwm, cube_xy)
        cmd = sa.step(frame, t)
        t = round(t + 0.1, 3)
        _assert_zero_wheels(cmd)
        applied_pwm = {int(k): int(v) for k, v in cmd['pwm'].items()}

    assert not sa.arrived and sa.stage == 'approach'
    assert applied_pwm == survey_mod.FAR_POSTURE
    recheck_logs = [e for e in sa.stage_log if e['stage'] == 'recheck']
    assert len(recheck_logs) == 1
    rc = recheck_logs[0]
    assert rc['confirmed'] is True
    assert rc['pwm'][3] == mid_post[3] and rc['pwm'][4] == mid_post[4]
    assert min(survey_mod.MID_PAN_SEQUENCE) <= rc['pwm'][6] <= max(survey_mod.MID_PAN_SEQUENCE)
    assert rc['pwm'][6] < 1450  # aimed right toward -11 deg bearing


def test_sim_cyan_detected_and_sim_floor_rejected_across_survey_approach_and_align(
    survey_mod, gp_mod, ac_mod
):
    """Suite 4 Bug 2: simulated cyan RGB (68, 209, 226) is detected cleanly while floor RGB (126, 144, 168)
    produces zero false detections in survey_observe, approach_core, and face_align."""
    pytest.importorskip('cv2')
    student = survey_mod._load('survey_observe')
    align_mod = survey_mod._load('face_align')

    sim_floor_bgr = (168, 144, 126)   # RGB (126, 144, 168)
    sim_cyan_bgr = (226, 209, 68)     # RGB (68, 209, 226)
    legacy_blue_bgr = (220, 40, 20)   # RGB (20, 40, 220)
    down_post = ac_mod.posture_for(0.20)
    cube_xy = (0.21, 0.0)

    # 1. Pure sim-floor background: zero detections everywhere.
    import cv2, numpy as np
    floor_img = np.full((480, 640, 3), sim_floor_bgr, dtype=np.uint8)
    ok, enc = cv2.imencode('.jpg', floor_img)
    assert ok
    floor_only_jpg = enc.tobytes()

    s_floor = student.Survey(ac_mod, tilt_postures=(down_post,))
    s_floor.observe(floor_only_jpg, down_post)
    assert s_floor.evidence['components'] == 0 and s_floor.entries() == []
    assert ac_mod.components(floor_only_jpg, 'cyan') == []
    assert align_mod.estimate(floor_only_jpg, 'cyan', down_post)['valid'] is False

    # 2. Sim cyan cube RGB (68, 209, 226) on sim floor RGB (126, 144, 168): detected cleanly in all 3 modules.
    cyan_jpg = _render_projected_cube_jpg(
        gp_mod, down_post, cube_xy, color_bgr=sim_cyan_bgr, bg_bgr=sim_floor_bgr, with_rim=True
    )
    s_cyan = student.Survey(ac_mod, tilt_postures=(down_post,))
    for _ in range(3):
        s_cyan.observe(cyan_jpg, down_post)
    entries = s_cyan.entries()
    assert len(entries) == 1
    assert entries[0]['kind'] == 'cyan'
    assert entries[0]['observations'] == 3
    assert entries[0]['distance_m'] == pytest.approx(0.21, abs=0.03)

    ac_blobs = ac_mod.components(cyan_jpg, 'cyan')
    assert len(ac_blobs) == 1 and ac_blobs[0]['A'] > 500

    est = align_mod.estimate(cyan_jpg, 'cyan', down_post)
    assert est['valid'] is True

    # 3. Legacy deep-blue target RGB (20, 40, 220) also still detected cleanly.
    blue_jpg = _render_projected_cube_jpg(
        gp_mod, down_post, cube_xy, color_bgr=legacy_blue_bgr, bg_bgr=sim_floor_bgr, with_rim=True
    )
    s_blue = student.Survey(ac_mod, tilt_postures=(down_post,))
    for _ in range(2):
        s_blue.observe(blue_jpg, down_post)
    assert len(s_blue.entries()) == 1 and s_blue.entries()[0]['kind'] == 'cyan'
    assert len(ac_mod.components(blue_jpg, 'cyan')) == 1
