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
