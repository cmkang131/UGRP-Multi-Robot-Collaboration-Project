"""Offline unit and smoke tests for align_only_v1, exec_gain_v1, and PickBrain/CLI integration."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import cv2
import numpy as np
import pytest

from harness import exec_gain_v1 as eg
from harness import grasp_act_contract as c
from harness.approach_align_only_v1 import AlignOnlyApproach, FAR_POSTURE, LOOK_DOWN_POSTURE
from real_robot.pick_brain import INITIAL_PWM, PickBrain
from scripts import real_skill_test

ROOT = Path(__file__).resolve().parents[1]


def _encode_jpeg(bgr: np.ndarray) -> bytes:
    ok, buf = cv2.imencode('.jpg', bgr)
    assert ok
    return buf.tobytes()


def _floor_bgr() -> np.ndarray:
    # Floor RGB (126, 144, 168) -> BGR (168, 144, 126)
    return np.full((480, 640, 3), (168, 144, 126), dtype=np.uint8)


def _load_align_face_mod():
    p = ROOT / 'harness' / 'approach_align_only_parts' / 'face_align.py'
    spec = importlib.util.spec_from_file_location('test_align_face_mod', str(p))
    mod = importlib.util.module_from_spec(spec)
    # Ensure survey_observe is loadable when loading face_align directly
    parts = ROOT / 'harness' / 'approach_survey_v1_parts'
    for dep in ('ground_projection', 'approach_core', 'survey_observe'):
        dspec = importlib.util.spec_from_file_location(dep, str(parts / f'{dep}.py'))
        dmod = importlib.util.module_from_spec(dspec)
        import sys
        sys.modules[dep] = dmod
        dspec.loader.exec_module(dmod)
    spec.loader.exec_module(mod)
    return mod


# --- exec_gain_v1 tests ---

def test_exec_gain_parse_defaults_and_full():
    assert eg.parse('') == {'fwd': 1.0, 'strafe': 1.0, 'rot': 1.0, 'leak': 0.0, 'lat': 0.0, 'carry': 0.0}
    g = eg.parse('fwd=1.5,strafe=1.5,rot=2.5,leak=0.05,lat=-0.14,carry=1')
    assert g == {'fwd': 1.5, 'strafe': 1.5, 'rot': 2.5, 'leak': 0.05, 'lat': -0.14, 'carry': 1.0}


@pytest.mark.parametrize('spec', [
    'unknown=1',
    'fwd=0',
    'fwd=-1',
    'rot=nan',
    'leak=0.5',
    'leak=-0.6',
    'lat=0.5',
    'lat=-0.5',
    'carry=2',
    'carry=0.5',
])
def test_exec_gain_parse_rejects_bad_inputs(spec):
    with pytest.raises(ValueError):
        eg.parse(spec)


def test_exec_gain_scale_durations_axes_and_leaks():
    g = eg.parse('fwd=1.5,strafe=0.7,rot=2.5,leak=0.05,lat=0.14,carry=1')
    # Pure forward [0.35]*4 with 0.1 s -> mix=1.5, m=(-0.19, +0.19, +0.09, -0.09)
    out_fwd = eg.scale_durations([0.35, 0.35, 0.35, 0.35], [0.1, 0.1, 0.1, 0.1], g)
    expected_m = (-0.19, 0.19, 0.09, -0.09)
    assert out_fwd == pytest.approx([0.1 * 1.5 * (1.0 + mi) for mi in expected_m])

    # Pure strafe [-0.35, 0.35, 0.35, -0.35] -> mix=0.7
    out_str = eg.scale_durations([-0.35, 0.35, 0.35, -0.35], [0.1, 0.1, 0.1, 0.1], eg.parse('strafe=0.7'))
    assert out_str == pytest.approx([0.07] * 4)

    # Pure turn [-0.35, 0.35, -0.35, 0.35] -> mix=2.5
    out_rot = eg.scale_durations([-0.35, 0.35, -0.35, 0.35], [0.05, 0.05, 0.05, 0.05], eg.parse('rot=2.5'))
    assert out_rot == pytest.approx([0.125] * 4)

    # Zero durations stay zero
    assert eg.scale_durations([0.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 0.0], g) == [0.0, 0.0, 0.0, 0.0]


def test_pulse_carry_carries_across_rest_and_preempts_on_new_cmd():
    pc = eg.PulseCarry()
    # Tick 0 (t=0.0 -> until=0.1): pulse lasts until 0.15 s (outlives tick)
    w0, d0 = pc.resolve([0.35, 0.35, 0.35, 0.35], [0.15, 0.15, 0.15, 0.15], until=0.10)
    assert w0 == [0.35, 0.35, 0.35, 0.35]
    assert d0 == [0.15, 0.15, 0.15, 0.15]

    # Tick 1 (t=0.1 -> until=0.2): rest row continues previous pulse until 0.15, then clears carry
    w1, d1 = pc.resolve([0.0, 0.0, 0.0, 0.0], [0.10, 0.10, 0.10, 0.10], until=0.20)
    assert w1 == [0.35, 0.35, 0.35, 0.35]
    assert d1 == [0.15, 0.15, 0.15, 0.15]

    # Tick 2 (t=0.2 -> until=0.3): carry is cleared, rest row stays zero
    w2, d2 = pc.resolve([0.0, 0.0, 0.0, 0.0], [0.20, 0.20, 0.20, 0.20], until=0.30)
    assert w2 == [0.0, 0.0, 0.0, 0.0]

    # Preemption: active pulse replaced immediately by a new non-zero command
    pc.resolve([0.35, 0.35, 0.35, 0.35], [0.55, 0.55, 0.55, 0.55], until=0.40)
    w3, d3 = pc.resolve([-0.35, 0.35, -0.35, 0.35], [0.45, 0.45, 0.45, 0.45], until=0.50)
    assert w3 == [-0.35, 0.35, -0.35, 0.35]
    assert d3 == [0.45, 0.45, 0.45, 0.45]


# --- face_align colour mask tests ---

def test_face_align_box_mask_cyan_red_and_floor():
    fa = _load_align_face_mod()
    # Simulated cyan box ~(68, 209, 226), red box ~(210, 50, 50), floor ~(126, 144, 168)
    r = np.array([68, 210, 126], dtype=int)
    g = np.array([209, 50, 144], dtype=int)
    b = np.array([226, 50, 168], dtype=int)
    assert list(fa.box_mask(r, g, b, 'cyan')) == [True, False, False]
    assert list(fa.box_mask(r, g, b, 'red')) == [False, True, False]


# --- AlignOnlyApproach unit tests ---

def test_align_only_validation_and_input_guard():
    with pytest.raises(ValueError):
        AlignOnlyApproach(c, 'cyan', handover='invalid')
    with pytest.raises(ValueError):
        AlignOnlyApproach(c, 'blue', handover='far')
    with pytest.raises(ValueError):
        AlignOnlyApproach(c, 'red', controller='other')

    # green maps to red
    ao = AlignOnlyApproach(c, 'green', handover='look_down', settle_ticks=2)
    assert ao.kind == 'red'
    assert ao.approach_seconds() == 0.1
    with pytest.raises(ValueError):
        ao.step('not-bytes', 0.1)
    with pytest.raises(ValueError):
        ao.step(b'abc', 'not-a-float')


def test_align_only_stages_and_strict_mode():
    jpeg = _encode_jpeg(_floor_bgr())

    # strict=True + blank frames -> hits limit_ticks -> align_failed
    ao_strict = AlignOnlyApproach(c, 'cyan', handover='far', settle_ticks=2, limit_ticks=3, strict=True)
    assert ao_strict.stage == 'look_down_settle'
    for i in range(2):
        cmd = ao_strict.step(jpeg, round(0.1 * (i + 1), 3))
        assert cmd['pwm']['3'] == LOOK_DOWN_POSTURE[3]
        assert cmd['pwm']['4'] == LOOK_DOWN_POSTURE[4]
    assert ao_strict.stage == 'align'
    for i in range(3):
        ao_strict.step(jpeg, round(0.3 + 0.1 * i, 3))
    assert ao_strict.stage == 'restore'
    assert ao_strict.align_reason == 'alignment_budget'
    for i in range(2):
        cmd = ao_strict.step(jpeg, round(0.6 + 0.1 * i, 3))
        assert cmd['pwm']['3'] == FAR_POSTURE[3]
        assert cmd['pwm']['4'] == FAR_POSTURE[4]
    assert ao_strict.arrived is True
    assert ao_strict.reason == 'align_failed'
    assert ao_strict.step(jpeg, 0.9) is None
    rec = ao_strict.record()
    assert rec['variant'] == 'align_only_v1'
    assert rec['enabled'] is True
    assert rec['handover'] == 'far'
    assert rec['reason'] == 'align_failed'
    assert rec['alignment']['reason'] == 'alignment_budget'

    # strict=False + look_down -> skips restore, arrives as 'arrived'
    ao_ld = AlignOnlyApproach(c, 'red', handover='look_down', settle_ticks=1, limit_ticks=2, strict=False)
    ao_ld.step(jpeg, 0.1)
    ao_ld.step(jpeg, 0.2)
    ao_ld.step(jpeg, 0.3)
    assert ao_ld.arrived is True
    assert ao_ld.reason == 'arrived'
    assert ao_ld.record()['stage_ticks']['restore'] == 0


# --- PickBrain & CLI integration tests ---

def test_pick_brain_default_off_and_validation():
    brain_default = PickBrain(lambda obs, jpegs: [[0.0] * 14] * 8, kind='cyan')
    assert brain_default.approach.__class__.__name__ == 'SurveyApproach'

    with pytest.raises(ValueError):
        PickBrain(lambda obs, jpegs: [[0.0] * 14] * 8, kind='cyan', align_only='far', act_only=True)
    with pytest.raises(ValueError):
        PickBrain(lambda obs, jpegs: [[0.0] * 14] * 8, kind='cyan', align_only='bad')


def test_pick_brain_align_only_smoke_and_abort_on_fail(monkeypatch):
    monkeypatch.setenv('UGRP_ABORT_ON_APPROACH_FAIL', '1')
    predict_calls = []

    def fake_predict(obs, jpegs):
        predict_calls.append(len(jpegs))
        return [[0.0] * 14] * 8

    brain = PickBrain(fake_predict, kind='cyan', align_only='far')
    assert brain.stage == 'approach:look_down_settle'
    assert brain.start() == INITIAL_PWM
    # Shorten settle/limit for fast offline unit test
    brain.approach.settle_ticks = 2
    brain.approach.limit_ticks = 4
    brain.begin(10.0)

    floor_jpg = _encode_jpeg(_floor_bgr())
    sources = []
    t = 10.0
    for _ in range(12):
        t = round(t + 0.1, 4)
        cmd, src = brain.step(floor_jpg, t)
        sources.append(src)
        if brain.finished:
            break

    assert brain.finished is True
    assert sources[-1] == 'abort'
    assert brain.abort_reason == 'approach_failed:align_failed'
    assert cmd['wheels'] == [0.0, 0.0, 0.0, 0.0]
    assert predict_calls == []  # ACT never invoked after failed alignment


def test_pick_brain_align_only_handover_to_act_on_success():
    predict_calls = []

    def fake_predict(obs, jpegs):
        predict_calls.append(obs['skill'])
        return [[0.0] * 14] * 8

    brain = PickBrain(fake_predict, kind='cyan', align_only='far')
    brain.approach.settle_ticks = 1
    brain.begin(10.0)

    img = _floor_bgr()
    cv2.rectangle(img, (250, 300), (330, 380), (226, 209, 68), -1)
    jpg = _encode_jpeg(img)

    # Tick 1: look_down_settle finishes and constructs FaceAligner
    _, src1 = brain.step(jpg, 10.1)
    assert src1 == 'code'
    assert brain.stage == 'approach:align'

    # Simulate aligner declaring aligned_wide_face on next step
    orig_step = brain.approach.aligner.step

    def finish_aligned(jpeg_bytes, now):
        out = orig_step(jpeg_bytes, now)
        brain.approach.aligner.done = True
        brain.approach.aligner.reason = 'aligned_wide_face'
        return out

    brain.approach.aligner.step = finish_aligned
    _, src2 = brain.step(jpg, 10.2)
    assert src2 == 'code'
    assert brain.stage == 'approach:restore'

    # Tick 3: restore finishes -> arrived='arrived'
    _, src3 = brain.step(jpg, 10.3)
    assert src3 == 'code'
    assert brain.approach.arrived is True
    assert brain.approach.reason == 'arrived'

    # Tick 4: hands over to ACT, arms GraspTransitionRule, rebases act_clock
    _, src4 = brain.step(jpg, 10.4)
    assert src4 == 'act'
    assert predict_calls == ['grasp']
    assert brain.rule_state['armed_at_handover'] is True
    assert brain.rule_state['act_clock']['approach_s'] == 0.1


def test_real_skill_test_cli_align_only_flag():
    parser = real_skill_test.build_parser()
    a_default = parser.parse_args(['pick', '--side', 'real', '--kind', 'cyan', '--model', 'm', '--out', 'o'])
    assert a_default.align_only_v1 is None

    a_far = parser.parse_args(['pick', '--side', 'real', '--kind', 'cyan', '--model', 'm', '--out', 'o',
                               '--align-only-v1', 'far'])
    assert a_far.align_only_v1 == 'far'

    a_ld = parser.parse_args(['pick', '--side', 'real', '--kind', 'red', '--model', 'm', '--out', 'o',
                              '--align-only-v1', 'look_down'])
    assert a_ld.align_only_v1 == 'look_down'


def test_runner_align_only_and_exec_gain_arg_validation():
    from scripts import run_grasp_act_student as runner

    # Mutual exclusion with approach_survey_v1 / approach_code_v1 fails fast before GCP/MuJoCo
    gen1 = runner.run_steps({}, {}, Path('m'), Path('o'), actor_python='py',
                            align_only_v1='far', approach_survey_v1=True)
    with pytest.raises(ValueError, match='align_only_v1'):
        next(gen1)

    gen2 = runner.run_steps({}, {}, Path('m'), Path('o'), actor_python='py',
                            align_only_v1='invalid')
    with pytest.raises(ValueError, match='align_only_v1'):
        next(gen2)

    gen3 = runner.run_steps({}, {}, Path('m'), Path('o'), actor_python='py',
                            exec_gain='bad_key=1')
    with pytest.raises(ValueError, match='unknown exec gain key'):
        next(gen3)


# --- FaceAligner D/E high-gain tracking re-acquisition & recover safety tests ---

def _cube_jpeg(cx: int, y0: int = 220, y1: int = 320, w: int = 90,
               color: tuple[int, int, int] = (226, 209, 68)) -> bytes:
    img = _floor_bgr()
    x0, x1 = max(0, int(cx - w // 2)), min(640, int(cx + w // 2))
    cv2.rectangle(img, (x0, max(0, y0)), (x1, min(480, y1)), color, -1)
    return _encode_jpeg(img)


def _make_aligner(fa, kind: str = 'cyan'):
    entry = {'kind': kind, 'x': 0.2, 'y': 0.0, 'bearing_rad': 0.0,
             'distance_m': 0.2, 'observations': 2, 'dispersion': 0.0}
    return fa.FaceAligner(None, c, [entry], 0, dict(LOOK_DOWN_POSTURE))


def test_face_align_reacquires_sole_target_after_95_to_120px_jump_and_preserves_multibox_gate():
    fa = _load_align_face_mod()
    # Initial lock at cx ~ 200
    e0 = fa.estimate(_cube_jpeg(200), 'cyan', LOOK_DOWN_POSTURE)
    assert e0['valid'] is True
    prev = [e0['cx'], e0['cy']]

    # High-gain turn shifts sole central target by +105 px and +120 px (> old 80 px gate)
    for new_cx in (305, 320):
        e = fa.estimate(_cube_jpeg(new_cx), 'cyan', LOOK_DOWN_POSTURE, previous=prev)
        assert e['valid'] is True, f'expected re-acquisition at cx={new_cx}, got {e}'
        assert abs(e['cx'] - new_cx) < 2.0

    # Multi-box ambiguity safety: 2 full-width boxes inside central band (|cx - 286.9| < 120)
    img_two = _floor_bgr()
    cv2.rectangle(img_two, (160, 220), (250, 320), (226, 209, 68), -1)  # cx ~ 205
    cv2.rectangle(img_two, (310, 220), (400, 320), (226, 209, 68), -1)  # cx ~ 355
    jpg_two = _encode_jpeg(img_two)
    # When previous is within 80 px of one box, it still disambiguates cleanly.
    e_track = fa.estimate(jpg_two, 'cyan', LOOK_DOWN_POSTURE, previous=[205.0, 270.0])
    assert e_track['valid'] is True and abs(e_track['cx'] - 205.0) < 5.0
    # When previous is far from BOTH boxes, ambiguity is still rejected (no arbitrary pick).
    e_ambig = fa.estimate(jpg_two, 'cyan', LOOK_DOWN_POSTURE, previous=[280.0, 40.0])
    assert e_ambig['valid'] is False and e_ambig['reject'] == 'missing_or_ambiguous_component'


def test_face_aligner_resets_previous_on_turn_and_converges_without_recover_on_105px_jump():
    fa = _load_align_face_mod()
    aligner = _make_aligner(fa, 'cyan')
    jpg_before = _cube_jpeg(200)  # cx_error ~ -87 px (|cx| > 60 -> triggers 'turn')
    jpg_after = _cube_jpeg(305)   # +105 px jump into centring band (cx_error ~ +18 px)

    turned = False
    t = 0.0
    for _ in range(30):
        t = round(t + 0.1, 3)
        aligner.step(jpg_after if turned else jpg_before, t)
        if not turned and aligner.pulses:
            assert aligner.pulses[-1]['mode'] == 'turn'
            # Turning invalidates old pixel coordinates -> previous cleared immediately.
            assert aligner.previous is None
            turned = True
        if aligner.done:
            break

    assert turned is True
    assert aligner.done is True
    assert aligner.reason.startswith('aligned_')
    assert aligner.recover_used == 0
    assert not any(p.get('recover') for p in aligner.pulses)


def test_face_aligner_caps_consecutive_blind_reverse_recovery_on_missing_cube():
    fa = _load_align_face_mod()
    aligner = _make_aligner(fa, 'cyan')
    blank = _encode_jpeg(_floor_bgr())

    t = 0.0
    for _ in range(120):
        t = round(t + 0.1, 3)
        aligner.step(blank, t)
        if aligner.done:
            break

    assert aligner.done is True
    assert aligner.reason == 'quality_exhausted'
    rev_pulses = [p for p in aligner.pulses if p['mode'] == 'fwd' and p['sign'] < 0]
    assert len(rev_pulses) == aligner.max_consecutive_recover_reverse == 3
    assert aligner.recover_used == 3  # never exhausts all 16 recover steps blindly backing up


def test_face_aligner_steps_forward_on_top_clip_and_caps_forward_recovery():
    fa = _load_align_face_mod()
    aligner = _make_aligner(fa, 'cyan')
    # Cube clipped at top border (y0=0, y1=80 -> too far in look_down view)
    top_clipped = _cube_jpeg(287, y0=0, y1=80, w=80)

    t = 0.0
    for _ in range(120):
        t = round(t + 0.1, 3)
        aligner.step(top_clipped, t)
        if aligner.done:
            break

    assert aligner.done is True
    assert aligner.reason == 'quality_exhausted'
    fwd_pulses = [p for p in aligner.pulses if p['mode'] == 'fwd' and p['sign'] > 0]
    rev_pulses = [p for p in aligner.pulses if p['mode'] == 'fwd' and p['sign'] < 0]
    assert len(fwd_pulses) == aligner.max_consecutive_recover_fwd == 3
    assert len(rev_pulses) == 0  # must NEVER back up when box is already clipped at top edge


def test_face_aligner_bottom_clip_reverses_then_recovers_and_resets_counter():
    fa = _load_align_face_mod()
    aligner = _make_aligner(fa, 'cyan')
    # Cube clipped at bottom border (too close -> backing up brings it into view)
    bottom_clipped = _cube_jpeg(287, y0=390, y1=480, w=110)
    centered_ok = _cube_jpeg(287, y0=220, y1=320, w=90)

    t = 0.0
    for _ in range(40):
        t = round(t + 0.1, 3)
        jpg = centered_ok if aligner.recover_used >= 1 else bottom_clipped
        aligner.step(jpg, t)
        if aligner.done:
            break

    assert aligner.done is True
    assert aligner.reason.startswith('aligned_')
    rev_pulses = [p for p in aligner.pulses if p['mode'] == 'fwd' and p['sign'] < 0]
    assert len(rev_pulses) == 1
    assert aligner.consecutive_recover_reverse == 0


# --- High-gain turn oscillation convergence & nominal non-regression tests ---

def _run_kinematic_align(fa, monkeypatch, *, cx0: float, yaw_deg0: float, dist0: float,
                         rot_gain: float, strafe_gain: float = 1.0, fwd_gain: float = 1.0,
                         lat_leak: float = 0.0, strafe_px_per_01s: float = 34.0,
                         init_turn_dur: float | None = None, turn_yaw_scale: float = 1.0,
                         max_ticks: int = 400):
    """Drive FaceAligner closed-loop against a MuJoCo-calibrated kinematic surrogate."""
    import math

    state = {'cx': float(cx0), 'yaw': math.radians(yaw_deg0), 'dist': float(dist0)}

    def fake_estimate(jpeg, kind, posture, previous=None, yaw_ref=None):
        return {
            'valid': True,
            'yaw_rad': state['yaw'],
            'two_edges': True,
            'lengths_m': [0.042, 0.035],
            'residual_m': 0.001,
            'long_edge_m': 0.042,
            'contact_x_m': state['dist'],
            'contact_y_m': 0.0,
            'cx': 286.9 + state['cx'],
            'cy': 270.0,
            'area': 9000,
            'face_type': 'see FaceAligner.face',
        }

    monkeypatch.setattr(fa, 'estimate', fake_estimate)
    aligner = _make_aligner(fa, 'cyan')
    if init_turn_dur is not None:
        aligner.duration['turn'] = float(init_turn_dur)
    jpg = _encode_jpeg(_floor_bgr())
    t = 0.0
    prev_pulses = 0

    for _ in range(max_ticks):
        t = round(t + 0.1, 3)
        aligner.step(jpg, t)
        if len(aligner.pulses) > prev_pulses:
            p = aligner.pulses[-1]
            prev_pulses = len(aligner.pulses)
            mode, sign, dur = p['mode'], float(p['sign']), float(p['duration_s'])
            if mode == 'turn':
                # MuJoCo calibrated curve (sim_pulse_reference.jsonl): ~74 deg/s after ~26 ms onset;
                # at rot=2.5x: 0.05s -> 7.3 deg (~95 px), 0.035s -> 4.6 deg (~60 px),
                # 0.025s -> 3.4 deg (~44 px), 0.020s -> 2.8 deg (~36 px).
                eff = dur * rot_gain
                dyaw_deg = max(0.0, 74.0 * (eff - 0.026)) if eff > 0.026 else 0.0
                # sign > 0 turns left -> cube shifts right (+cx) and face yaw decreases (-yaw)
                state['cx'] += sign * dyaw_deg * 13.0
                state['yaw'] = fa.wrap90(state['yaw'] - sign * math.radians(dyaw_deg * turn_yaw_scale))
            elif mode == 'lat':
                # Strafe left (sign > 0) shifts cube right (+cx) and increases apparent yaw (+yaw)
                frac = (dur / 0.10) * strafe_gain
                state['cx'] += sign * strafe_px_per_01s * frac
                if not p.get('center_strafe'):
                    state['yaw'] = fa.wrap90(state['yaw'] + sign * math.radians(3.0 * frac))
                else:
                    state['yaw'] = fa.wrap90(state['yaw'] + sign * math.radians(0.8 * frac))
            elif mode == 'fwd':
                # Forward (sign > 0) reduces distance and applies optional lateral leak
                df = 0.0062 * (dur / 0.05) * fwd_gain
                state['dist'] -= sign * df
                state['cx'] += sign * lat_leak * df * 2800.0
        if aligner.done:
            break
    return aligner, state


def test_face_aligner_shortens_turn_below_50ms_on_rot25x_ping_pong(monkeypatch):
    fa = _load_align_face_mod()
    # Mirrors p5e_fix seed 91017: already at old 0.05 s turn floor with rot=2.5x,
    # pure turn ping-pong across +-30 px (-47 px <-> +48 px) that previously timed out at 115 pulses.
    aligner, state = _run_kinematic_align(
        fa, monkeypatch, cx0=-47.0, yaw_deg0=3.5, dist0=0.209,
        rot_gain=2.5, init_turn_dur=0.05,
    )
    assert aligner.done is True
    assert aligner.reason == 'aligned_wide_face'
    assert aligner.duration['turn'] < 0.05
    assert any(p['mode'] == 'turn' and p['duration_s'] < 0.05 for p in aligner.pulses)
    assert len(aligner.pulses) <= 15
    assert abs(state['cx']) <= 30.0


def test_face_aligner_breaks_coupled_turn_lat_limit_cycle_at_rot25x(monkeypatch):
    fa = _load_align_face_mod()
    # Mirrors p5d_fix seed 91015 / p5e_fix 91037: 4-step turn+ -> lat+ -> turn- -> lat- cycle
    for leak in (0.14, -0.14):
        aligner, state = _run_kinematic_align(
            fa, monkeypatch, cx0=15.0, yaw_deg0=-7.1, dist0=0.261,
            rot_gain=2.5, strafe_gain=1.5, fwd_gain=1.5, lat_leak=leak,
        )
        assert aligner.done is True, f'failed to converge for lat_leak={leak}'
        assert aligner.reason == 'aligned_wide_face'
        assert aligner.duration['turn'] < 0.05
        assert len(aligner.pulses) <= 35
        assert abs(state['cx']) <= 30.0
        assert abs(state['yaw']) <= 0.075
        assert 0.196 <= state['dist'] <= 0.210


def test_face_aligner_extreme_rot_uses_strafe_centering_and_half_step_fallback(monkeypatch):
    fa = _load_align_face_mod()
    # Extreme rot=6.2x already at TURN_DURATION_LADDER[0] (0.020 s): each turn jumps ~94 px (> 60 px band).
    # Case A: small strafe centering step brings |cx| <= 30 px cleanly
    aligner_a, state_a = _run_kinematic_align(
        fa, monkeypatch, cx0=-47.0, yaw_deg0=1.0, dist0=0.203,
        rot_gain=6.2, strafe_gain=1.0, strafe_px_per_01s=50.0,
        init_turn_dur=0.020, turn_yaw_scale=0.25,
    )
    assert aligner_a.done is True
    assert aligner_a.reason == 'aligned_wide_face'
    assert aligner_a.duration['turn'] == fa.TURN_DURATION_LADDER[0]
    assert any(p.get('center_strafe') for p in aligner_a.pulses)
    assert abs(state_a['cx']) <= 30.0
    assert len(aligner_a.pulses) <= 20

    # Case B: strafe barely moves cx -> accepts centering once within smallest turn half-step
    aligner_b, state_b = _run_kinematic_align(
        fa, monkeypatch, cx0=-47.0, yaw_deg0=0.5, dist0=0.203,
        rot_gain=6.2, strafe_gain=1.0, strafe_px_per_01s=4.0,
        init_turn_dur=0.020, turn_yaw_scale=0.25,
    )
    assert aligner_b.done is True
    assert aligner_b.reason == 'aligned_wide_face'
    assert aligner_b.duration['turn'] == fa.TURN_DURATION_LADDER[0]
    assert aligner_b.strafe_center_used == 2
    assert abs(state_b['cx']) <= 50.0
    assert len(aligner_b.pulses) <= 20


@pytest.mark.parametrize('rot_gain', [1.0, 0.7])
@pytest.mark.parametrize('cx0,yaw_deg0', [(-85.0, -6.0), (42.0, 2.0), (35.0, 0.0)])
def test_face_aligner_nominal_and_low_gain_never_drop_below_50ms(monkeypatch, rot_gain, cx0, yaw_deg0):
    fa = _load_align_face_mod()
    aligner, state = _run_kinematic_align(
        fa, monkeypatch, cx0=cx0, yaw_deg0=yaw_deg0, dist0=0.220,
        rot_gain=rot_gain, strafe_gain=rot_gain, fwd_gain=rot_gain,
    )
    assert aligner.done is True
    assert aligner.reason == 'aligned_wide_face'
    assert aligner.duration['turn'] >= 0.05
    assert all(p['duration_s'] >= 0.05 for p in aligner.pulses if p['mode'] == 'turn')
    assert not any(p.get('center_strafe') for p in aligner.pulses)
    assert abs(state['cx']) <= 30.0


def test_face_aligner_turn_deadband_steps_up_smoothly_along_ladder(monkeypatch):
    fa = _load_align_face_mod()
    # Start already at minimum turn duration 0.020 s with frozen cx (simulates hitting deadband):
    # should climb smoothly 0.020 -> 0.025 -> 0.035 -> 0.050 rather than jumping +0.025 to 0.045.
    def fake_estimate(jpeg, kind, posture, previous=None, yaw_ref=None):
        return {
            'valid': True, 'yaw_rad': 0.0, 'two_edges': True, 'lengths_m': [0.042, 0.035],
            'residual_m': 0.001, 'long_edge_m': 0.042, 'contact_x_m': 0.203, 'contact_y_m': 0.0,
            'cx': 286.9 + 45.0, 'cy': 270.0, 'area': 9000, 'face_type': 'see FaceAligner.face',
        }

    monkeypatch.setattr(fa, 'estimate', fake_estimate)
    aligner = _make_aligner(fa, 'cyan')
    aligner.duration['turn'] = 0.020
    jpg = _encode_jpeg(_floor_bgr())
    seen = []
    t = 0.0
    for _ in range(45):
        t = round(t + 0.1, 3)
        aligner.step(jpg, t)
        if aligner.pulses and len(aligner.pulses) > len(seen):
            seen.append(aligner.pulses[-1]['duration_s'])
            if len(seen) == 5:
                break
    assert seen == [0.020, 0.025, 0.035, 0.050, 0.075]
