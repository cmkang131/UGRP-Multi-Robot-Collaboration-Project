"""Offline unit tests for Stage 2 SurveyApproach far-handover & upgraded solo_pipeline FaceAligner."""
from __future__ import annotations

from contextlib import contextmanager
import importlib.util
from pathlib import Path
import sys

import cv2
import numpy as np
import pytest

from harness import grasp_act_contract as c

ROOT = Path(__file__).resolve().parents[1]
SURVEY_PATH = ROOT / 'solo_pipeline' / 'harness' / 'approach_survey_v1.py'
PARTS_DIR = ROOT / 'solo_pipeline' / 'harness' / 'approach_survey_v1_parts'


@contextmanager
def _isolated_survey_modules():
    """Load solo_pipeline approach_survey_v1 + parts cleanly without polluting sys.modules."""
    keys = ('approach_survey_v1', 'ground_projection', 'approach_core', 'survey_observe', 'face_align')
    saved = {k: sys.modules.get(k) for k in keys}
    try:
        for k in keys:
            sys.modules.pop(k, None)
        mods = {}
        for name in ('ground_projection', 'approach_core', 'survey_observe', 'face_align'):
            spec = importlib.util.spec_from_file_location(name, str(PARTS_DIR / f'{name}.py'))
            mod = importlib.util.module_from_spec(spec)
            sys.modules[name] = mod
            spec.loader.exec_module(mod)
            mods[name] = mod
        spec = importlib.util.spec_from_file_location('approach_survey_v1', str(SURVEY_PATH))
        surv = importlib.util.module_from_spec(spec)
        sys.modules['approach_survey_v1'] = surv
        spec.loader.exec_module(surv)
        mods['approach_survey_v1'] = surv
        yield mods
    finally:
        for k, prev in saved.items():
            if prev is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = prev


def _encode_bgr(img_bgr: np.ndarray) -> bytes:
    ok, buf = cv2.imencode('.jpg', img_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
    assert ok
    return buf.tobytes()


def _synthetic_glare_red_on_wood_jpeg() -> bytes:
    """Reddish wood floor + bright pink/red glare cube (fails old RGB r-max(g,b)>60, passes HSV)."""
    img = np.empty((480, 640, 3), dtype=np.uint8)
    # Warm reddish-brown wood floor (HSV H~12, S~130, V~175; fails red_hue_max=0 & sat>185)
    img[:, :] = (85, 115, 175)  # BGR
    # Bright red cube with overhead glare: high V=248, high-red hue H=176, S=140 -> BGR (150, 120, 248)
    # Notice r - max(g,b) = 248 - 150 = 98 on body, and glare face (205, 195, 250) has r - max(g,b) = 45 < 60!
    img[290:390, 255:355] = (205, 195, 250)  # Glared pink-red face (H~175, S~56, V=250)
    # Deep red lower band (H~176, S~210, V~210)
    img[370:405, 255:355] = (55, 38, 215)
    return _encode_bgr(img)


class _DummyAligner:
    """Minimal stand-in FaceAligner to test SurveyApproach align -> handover_far transitions."""
    def __init__(self, reason='aligned_wide_face', done_on_tick=2):
        self.done = False
        self.reason = None
        self._target_reason = reason
        self._done_on_tick = done_on_tick
        self._n = 0
        self.pulses = []
        self.trace = []
        self.recover_used = 0
        self.face = 'wide'
        self.quarter_used = False

    def step(self, jpeg, now):
        self._n += 1
        if self._n >= self._done_on_tick:
            self.done = True
            self.reason = self._target_reason
        return c.command({'t': now, 'wheels': [0.0] * 4, 'duration_s': [0.0] * 4,
                          'pwm': {'1': 2000, '3': 500, '4': 2500, '5': 1320, '6': 1500}})


def _setup_survey_in_align(surv_mod, aligner):
    sa = surv_mod.SurveyApproach(c, lambda entries: 0)
    sa.stage = 'align'
    sa.approach_reason = 'arrived'
    sa.reason = 'arrived'
    sa._ticks['approach'] = 42  # 4.2 s of approach
    sa._issued = {1: 2000, 3: 500, 4: 2500, 5: 1320, 6: 1500}
    sa.aligner = aligner
    return sa


def test_survey_far_handover_default_off_unchanged(monkeypatch):
    monkeypatch.delenv('UGRP_SURVEY_FAR_HANDOVER', raising=False)
    jpeg = _encode_bgr(np.full((480, 640, 3), 128, dtype=np.uint8))
    with _isolated_survey_modules() as mods:
        sa = _setup_survey_in_align(mods['approach_survey_v1'], _DummyAligner('aligned_wide_face', done_on_tick=1))
        assert sa.far_handover is False
        assert sa.handover == 'near'
        cmd = sa.step(jpeg, 5.0)
        assert sa.arrived is True
        assert sa.align_reason == 'aligned_wide_face'
        assert cmd['pwm']['3'] == 500 and cmd['pwm']['4'] == 2500
        assert sa.approach_seconds() == pytest.approx(4.2)


def test_survey_far_handover_opt_in_holds_far_posture_and_rebases_clock(monkeypatch):
    monkeypatch.setenv('UGRP_SURVEY_FAR_HANDOVER', '1')
    jpeg = _encode_bgr(np.full((480, 640, 3), 128, dtype=np.uint8))
    with _isolated_survey_modules() as mods:
        surv = mods['approach_survey_v1']
        sa = _setup_survey_in_align(surv, _DummyAligner('aligned_wide_face', done_on_tick=1))
        assert sa.far_handover is True
        assert sa.handover == 'far'

        # Align finishes on tick 0 -> transitions into handover_far (not yet arrived), issuing FAR_POSTURE + 0 wheels.
        cmd0 = sa.step(jpeg, 5.0)
        assert sa.arrived is False
        assert sa.stage == 'handover_far'
        assert cmd0['wheels'] == [0.0] * 4
        assert cmd0['pwm'] == {str(k): v for k, v in surv.FAR_POSTURE.items()}

        # Hold FAR_POSTURE for HANDOVER_FAR_TICKS with zero wheel motion.
        for i in range(surv.HANDOVER_FAR_TICKS):
            cmd = sa.step(jpeg, round(5.1 + 0.1 * i, 3))
            assert cmd['wheels'] == [0.0] * 4
            assert cmd['pwm'] == {str(k): v for k, v in surv.FAR_POSTURE.items()}
            if i < surv.HANDOVER_FAR_TICKS - 1:
                assert sa.arrived is False
        assert sa.arrived is True
        assert sa.reason == 'arrived'
        assert sa.approach_seconds() == pytest.approx(0.1)
        assert any(row.get('stage') == 'handover_far' and row.get('ticks') == surv.HANDOVER_FAR_TICKS
                   for row in sa.stage_log)


def test_survey_far_handover_does_not_run_on_failed_align(monkeypatch):
    monkeypatch.setenv('UGRP_SURVEY_FAR_HANDOVER', '1')
    jpeg = _encode_bgr(np.full((480, 640, 3), 128, dtype=np.uint8))
    with _isolated_survey_modules() as mods:
        sa = _setup_survey_in_align(mods['approach_survey_v1'], _DummyAligner('lost_target_abort', done_on_tick=1))
        sa.step(jpeg, 5.0)
        assert sa.arrived is True
        assert sa.stage == 'align'
        assert sa.align_reason == 'lost_target_abort'
        assert sa.approach_seconds() == pytest.approx(4.2)


def test_pick_brain_skips_near_prewarm_when_survey_far_handover_enabled(monkeypatch):
    monkeypatch.setenv('UGRP_SURVEY_FAR_HANDOVER', '1')
    monkeypatch.setenv('UGRP_HANDOVER_PREWARM', '1')
    monkeypatch.delenv('UGRP_ABORT_ON_APPROACH_FAIL', raising=False)
    monkeypatch.delenv('UGRP_LOST_STOP_TICKS', raising=False)
    jpeg = _encode_bgr(np.full((480, 640, 3), 128, dtype=np.uint8))
    from real_robot.pick_brain import PickBrain

    with _isolated_survey_modules():
        act_calls = []

        def fake_predict(obs, jpegs):
            act_calls.append(obs)
            return [[0.0] * 8 + [2000.0, 740.0, 2320.0, 1320.0, 1500.0, 0.0]] * 8

        brain = PickBrain(fake_predict, kind='red')
        brain.begin(0.0)
        # Put SurveyApproach right at the last align tick so it transitions through handover_far -> ACT.
        brain.approach.stage = 'align'
        brain.approach.approach_reason = 'arrived'
        brain.approach.reason = 'arrived'
        brain.approach._ticks['approach'] = 30
        brain.approach.aligner = _DummyAligner('aligned_wide_face', done_on_tick=1)

        sources = []
        for k in range(13):
            _, src = brain.step(jpeg, round(0.1 * (k + 1), 4))
            sources.append(src)
        assert 'act' in sources
        assert brain._handover_hold == 0
        assert brain.rule_state['act_clock']['approach_s'] == pytest.approx(0.1)


def test_solo_pipeline_face_align_pure_hsv_glare_wood_and_env_knobs(monkeypatch):
    monkeypatch.setenv('UGRP_RED_HUE_MAX', '0')
    monkeypatch.setenv('UGRP_RED_HUE_MIN_HIGH', '158')
    monkeypatch.setenv('UGRP_RED_SAT_MIN', '185')
    monkeypatch.setenv('UGRP_RED_V_MIN', '150')
    monkeypatch.setenv('UGRP_RED_GLARE_V_MIN', '240')
    monkeypatch.setenv('UGRP_RED_GLARE_SAT_MIN', '24')
    monkeypatch.setenv('UGRP_FACE_ALIGN_CX_TARGET', '305.0')
    monkeypatch.setenv('UGRP_FACE_ALIGN_CX_TOL_PX', '14.0')
    monkeypatch.setenv('UGRP_FACE_ALIGN_WIDE_EDGE_M', '0.0')

    jpeg = _synthetic_glare_red_on_wood_jpeg()
    near = {1: 2000, 3: 500, 4: 2500, 5: 1320, 6: 1500}
    with _isolated_survey_modules() as mods:
        fa = mods['face_align']
        assert fa._cx_target_px() == pytest.approx(305.0)
        assert fa._cx_tol_px() == pytest.approx(14.0)
        assert fa._wide_edge_m() == pytest.approx(0.0)
        # Pure HSV mask catches full cube (~11.5k px) with 0 wood-floor FPs.
        img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        mask = fa._red_hsv_mask(img)
        assert int(mask.sum()) > 10000
        # Top-left wood floor corner must have 0 detections.
        assert int(mask[:200, :200].sum()) == 0
        res = fa.estimate(jpeg, 'red', near)
        assert res['valid'] is True
        assert res['area'] > 10000
        assert abs(res['cx'] - 304.5) < 3.0
        # Verify TURN_DURATION_LADDER sub-50ms support is ported.
        assert fa._turn_step_down(0.050) == pytest.approx(0.035)
        assert fa._turn_step_down(0.035) == pytest.approx(0.025)
        assert fa._turn_step_down(0.025) == pytest.approx(0.020)


def test_align_only_face_align_honors_yaw_tol_deg_env(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        'align_only_face_align_check',
        str(ROOT / 'harness' / 'approach_align_only_parts' / 'face_align.py'),
    )
    mod = importlib.util.module_from_spec(spec)
    with _isolated_survey_modules():
        spec.loader.exec_module(mod)
        monkeypatch.delenv('UGRP_FACE_ALIGN_YAW_TOL_DEG', raising=False)
        assert mod._yaw_tol_deg() == pytest.approx(4.0)
        monkeypatch.setenv('UGRP_FACE_ALIGN_YAW_TOL_DEG', '10.0')
        assert mod._yaw_tol_deg() == pytest.approx(10.0)


def test_blob_tracker_reset_for_approach_recenters_expected_cx_for_offaxis_hint():
    import math
    with _isolated_survey_modules() as mods:
        ac = mods['approach_core']
        # Off-axis +52 deg survey hint puts initial expected cx far off-screen (< 0 px).
        hint = {'bearing_rad': math.radians(52.0), 'distance_m': 0.48}
        tracker = ac.BlobTracker(hint)
        orig_area = tracker.expected['A']
        assert tracker.expected['cx'] < 0.0
        centered_blob = {'cx': 295.0, 'cy': 320.0, 'A': orig_area, 'x0': 270, 'y0': 295, 'x1': 320, 'y1': 345}
        # Before reset_for_approach(), off-screen expected cx rejects the centered cube.
        assert tracker._initial([centered_blob], tick=0) is None
        # After nav turns to face the cube, reset_for_approach() recenters expected cx -> acquires cleanly.
        tracker.reset_for_approach()
        assert tracker.expected['cx'] == pytest.approx(ac.CX_REF_PX)
        assert tracker.expected['A'] == pytest.approx(orig_area)
        acquired = tracker._initial([centered_blob], tick=1)
        assert acquired == ('acquired', centered_blob)


def test_survey_approach_seconds_never_zero_on_early_abort_in_pick_brain(monkeypatch):
    monkeypatch.setenv('UGRP_ABORT_ON_APPROACH_FAIL', '1')
    monkeypatch.delenv('UGRP_SURVEY_FAR_HANDOVER', raising=False)
    jpeg = _encode_bgr(np.full((480, 640, 3), 128, dtype=np.uint8))
    from real_robot.pick_brain import PickBrain

    with _isolated_survey_modules():
        brain = PickBrain(lambda obs, jpegs: [[0.0] * 14] * 8, kind='red')
        brain.begin(0.0)
        # Simulate early recheck failure before approach ever ran (_ticks['approach'] == 0).
        brain.approach._ticks['approach'] = 0
        brain.approach.arrived = True
        brain.approach.reason = 'near_target_not_reconfirmed'
        brain.approach.stage = 'recheck'
        assert brain.approach.approach_seconds() == pytest.approx(0.1)

        # Must cleanly abort without raising ValueError: nonnegative issued-command clock required.
        cmd, src = brain.step(jpeg, 0.1)
        assert src == 'abort'
        assert brain.abort_reason == 'approach_failed:near_target_not_reconfirmed'
        assert cmd['wheels'] == [0.0] * 4


def test_face_align_ortho_max_and_no_blind_reverse_on_unclipped_edge_quality(monkeypatch):
    with _isolated_survey_modules() as mods:
        fa = mods['face_align']
        ac = mods['approach_core']
        monkeypatch.delenv('UGRP_FACE_ALIGN_ORTHO_MAX', raising=False)
        monkeypatch.delenv('UGRP_CAMERA_PITCH_TABLE', raising=False)
        assert fa._ortho_max() == pytest.approx(0.35)
        monkeypatch.setenv('UGRP_CAMERA_PITCH_TABLE', '[[500,2500,-9.8]]')
        assert fa._ortho_max() == pytest.approx(0.75)

        entry = {'kind': 'red', 'x': 0.25, 'y': 0.0, 'bearing_rad': 0.0, 'distance_m': 0.25, 'observations': 2, 'dispersion': 0.0}
        posture = {1: 2000, 3: 500, 4: 2500, 5: 1320, 6: 1500}
        # Unclipped centered cube rejected for edge_quality must NOT trigger blind reverse recovery.
        est_edge = {
            'valid': False, 'reject': 'edge_quality',
            'hint': {'cx': 290.0, 'x0': 240, 'y0': 240, 'x1': 340, 'y1': 370},
        }
        monkeypatch.setattr(fa, 'estimate', lambda *a, **kw: dict(est_edge))
        aligner = fa.FaceAligner(ac, c, [entry], 0, posture)
        aligner.rest = 0
        for k in range(3):
            aligner.step(b'fake-jpg', 0.1 * k)
        assert aligner.recover_used == 0
        assert not any(p.get('recover') and p.get('mode') == 'fwd' for p in aligner.pulses)


def test_pick_brain_aborts_on_quality_exhausted_when_survey_far_handover_enabled(monkeypatch):
    monkeypatch.setenv('UGRP_SURVEY_FAR_HANDOVER', '1')
    monkeypatch.setenv('UGRP_ABORT_ON_APPROACH_FAIL', '1')
    jpeg = _encode_bgr(np.full((480, 640, 3), 128, dtype=np.uint8))
    from real_robot.pick_brain import PickBrain

    with _isolated_survey_modules():
        brain = PickBrain(lambda obs, jpegs: [[0.0] * 14] * 8, kind='red')
        brain.begin(0.0)
        brain.approach.stage = 'align'
        brain.approach.approach_reason = 'arrived'
        brain.approach.reason = 'arrived'
        brain.approach._ticks['approach'] = 25
        brain.approach.aligner = _DummyAligner('quality_exhausted', done_on_tick=1)
        brain.step(jpeg, 0.1)  # align ends -> quality_exhausted (no handover_far)
        cmd, src = brain.step(jpeg, 0.2)  # must abort, NOT run ACT in NEAR_POSTURE!
        assert src == 'abort'
        assert brain.abort_reason == 'approach_failed:quality_exhausted'
        assert cmd['wheels'] == [0.0] * 4


def test_face_align_batch_spread_scales_with_yaw_tol_and_stays_3deg_by_default(monkeypatch):
    import math
    with _isolated_survey_modules() as mods:
        fa = mods['face_align']
        ac = mods['approach_core']
        entry = {'kind': 'red', 'x': 0.20, 'y': 0.0, 'bearing_rad': 0.0, 'distance_m': 0.20, 'observations': 2, 'dispersion': 0.0}
        posture = {1: 2000, 3: 500, 4: 2500, 5: 1320, 6: 1500}
        # Three stationary flat-face samples with +-4.5 deg jitter around +1 deg (spread ~4.5 deg):
        # Rejected under default 4.0 deg yaw_tol (spread tol = 3.0 deg), accepted under 10.0 deg (spread tol = 7.0 deg).
        yaws_deg = [5.5, -3.5, 1.0]

        def _run(yaw_tol_env):
            if yaw_tol_env is None:
                monkeypatch.delenv('UGRP_FACE_ALIGN_YAW_TOL_DEG', raising=False)
            else:
                monkeypatch.setenv('UGRP_FACE_ALIGN_YAW_TOL_DEG', yaw_tol_env)
            idx = {'i': 0}
            def fake_est(*a, **kw):
                y = yaws_deg[idx['i'] % len(yaws_deg)]
                idx['i'] += 1
                return {
                    'valid': True, 'yaw_rad': math.radians(y), 'two_edges': False,
                    'lengths_m': [0.031, 0.010], 'residual_m': 0.002, 'long_edge_m': None,
                    'contact_x_m': 0.203, 'contact_y_m': 0.0, 'cx': 287.0, 'cy': 320.0,
                    'area': 9000, 'face_type': 'see FaceAligner.face',
                }
            monkeypatch.setattr(fa, 'estimate', fake_est)
            aligner = fa.FaceAligner(ac, c, [entry], 0, posture)
            aligner.rest = 0
            for k in range(3):
                aligner.step(b'fake-jpg', 0.1 * k)
            return aligner

        a_default = _run(None)
        assert a_default.bad_batches == 1 and not a_default.done
        a_real = _run('10.0')
        assert a_real.bad_batches == 0 and a_real.done is True and a_real.reason == 'aligned_unverified_face'
