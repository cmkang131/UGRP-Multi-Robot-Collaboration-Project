"""Offline unit tests for Stage 2 SurveyApproach far-handover & upgraded solo_pipeline FaceAligner."""
from __future__ import annotations

from contextlib import contextmanager
import importlib
import importlib.util
import math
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


# --- 45-deg diamond cube edge hysteresis, opt-in align speed knobs, histmask1 loader (2026-12-09) ---

ALIGN_ONLY_FA = ROOT / 'harness' / 'approach_align_only_parts' / 'face_align.py'
PITCH_TABLE = '[[500,2500,-9.8]]'
_UNSET = ('UGRP_CAMERA_PITCH_TABLE', 'UGRP_FACE_ALIGN_EDGE_HYST', 'UGRP_FACE_ALIGN_SETTLE_TICKS',
          'UGRP_FACE_ALIGN_BATCH_FRAMES', 'UGRP_FACE_ALIGN_PULSE_SCALE', 'UGRP_FACE_ALIGN_YAW_TOL_DEG')


def _both_face_align():
    """Yield (label, face_align module, approach_core module) for the survey and align-only variants."""
    with _isolated_survey_modules() as mods:
        spec = importlib.util.spec_from_file_location('align_only_face_align_45', str(ALIGN_ONLY_FA))
        ao = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ao)
        yield from (('survey', mods['face_align'], mods['approach_core']), ('align_only', ao, mods['approach_core']))


def _clean_env(monkeypatch):
    for k in _UNSET:
        monkeypatch.delenv(k, raising=False)


def _diamond_estimate(fa, yaws_deg=(-42.0, 28.0)):
    """Emulates the real 45-deg cube: two ~40 mm edges whose mod-90 yaws differ by 70 deg (sheared ground projection)
    and whose crisper edge alternates every frame. Uses the module's own edge picker for the yaw_ref path."""
    state = {'n': 0}
    a, b = (math.radians(y) for y in yaws_deg)

    def est(jpeg, kind, posture, previous=None, yaw_ref=None):
        state['n'] += 1
        r_a, r_b = (.0010, .0014) if state['n'] % 2 else (.0014, .0010)
        if yaw_ref is not None and fa._edge_hysteresis_on():
            yaw = fa.pick_corner_edge((a, r_a, .040), (b, r_b, .039), yaw_ref)[0]
        else:
            yaw = a if r_a <= r_b else b
        return {'valid': True, 'yaw_rad': yaw, 'two_edges': True, 'lengths_m': [.040, .039], 'residual_m': .001,
                'long_edge_m': .040, 'contact_x_m': .198, 'contact_y_m': 0., 'cx': 305., 'cy': 320., 'area': 9000,
                'face_type': 'see FaceAligner.face'}
    return est




def test_pick_corner_edge_is_circular_mod90_near_45deg():
    for label, fa, _ in _both_face_align():
        e_cut, e_other = (math.radians(44.9), .0014, .040), (math.radians(28.0), .0010, .039)
        # The same physical edge reads -44.7 then +44.9 deg across the branch cut: still the nearest (0.4 deg).
        assert fa.pick_corner_edge(e_cut, e_other, math.radians(-44.7)) is e_cut, label
        assert fa.pick_corner_edge(e_other, e_cut, math.radians(-44.7)) is e_cut, label
        # No reference: the existing crisper-edge rule.
        assert fa.pick_corner_edge(e_cut, e_other) is e_other, label
        assert abs(math.degrees(fa.wrap90(math.radians(44.9) - math.radians(-44.7)))) == pytest.approx(.4, abs=1e-6)
        assert fa.edge_yaw(np.array([0., 1.])) == pytest.approx(0.)


def test_edge_hysteresis_gate_is_real_robot_only(monkeypatch):
    for label, fa, _ in _both_face_align():
        _clean_env(monkeypatch)
        assert fa._edge_hysteresis_on() is False, label          # sim: no pitch table
        monkeypatch.setenv('UGRP_CAMERA_PITCH_TABLE', PITCH_TABLE)
        assert fa._edge_hysteresis_on() is True, label
        monkeypatch.setenv('UGRP_FACE_ALIGN_EDGE_HYST', '0')
        assert fa._edge_hysteresis_on() is False, label


def _diamond_jpeg():
    """Synthetic red 45-deg cube corner: two ~30/38 mm bottom edges reading -43.2 and +44.9 deg (look-down posture)."""
    img = np.full((480, 640, 3), 120, np.uint8)
    cv2.fillPoly(img, [np.array([[215, 335], [280, 390], [360, 320], [290, 265]], np.int32)], (40, 40, 220))
    return _encode_bgr(img)


def test_estimate_corner_edge_hysteresis_branch_real_frames_only(monkeypatch):
    posture = {1: 2000, 3: 500, 4: 2500, 5: 1320, 6: 1500}
    jpeg = _diamond_jpeg()
    for label, fa, _ in _both_face_align():
        _clean_env(monkeypatch)
        sim0, sim_ref = fa.estimate(jpeg, 'red', posture, None), fa.estimate(jpeg, 'red', posture, None, math.radians(40))
        assert sim0 == sim_ref and 'edge_pick' not in sim_ref, label   # sim: yaw_ref ignored, no new keys
        monkeypatch.setenv('UGRP_CAMERA_PITCH_TABLE', '[[500,2500,-9.8],[740,2320,-3.0]]')
        e0 = fa.estimate(jpeg, 'red', posture, None)
        assert e0['valid'] and e0['two_edges'] and 'edge_pick' not in e0, label
        y1, y2 = fa.estimate(jpeg, 'red', posture, None, 0.0)['edge_pick']['yaws_rad']
        assert y1 < 0 < y2, label                                       # the two edges sit on both sides of the cut
        for ref_deg in (-40.0, 40.0):                                   # each reference keeps its own side's edge
            e = fa.estimate(jpeg, 'red', posture, None, math.radians(ref_deg))
            nearest = min((y1, y2), key=lambda y: abs(fa.wrap90(y - math.radians(ref_deg))))
            assert e['yaw_rad'] == pytest.approx(nearest) and math.copysign(1, e['yaw_rad']) == math.copysign(1, ref_deg), label
        monkeypatch.setenv('UGRP_FACE_ALIGN_EDGE_HYST', '0')
        assert fa.estimate(jpeg, 'red', posture, None, y2) == e0, label


def test_next_yaw_ref_ignores_disagreeing_single_edge_fits():
    for label, fa, _ in _both_face_align():
        tol = math.radians(7)
        two = {'valid': True, 'two_edges': True, 'yaw_rad': math.radians(-25)}
        one_far = {'valid': True, 'two_edges': False, 'yaw_rad': math.radians(11)}
        one_near = {'valid': True, 'two_edges': False, 'yaw_rad': math.radians(-22)}
        assert fa.next_yaw_ref(None, two, tol) == two['yaw_rad'], label
        assert fa.next_yaw_ref(None, one_far, tol) is None, label
        assert fa.next_yaw_ref(two['yaw_rad'], one_far, tol) == two['yaw_rad'], label
        assert fa.next_yaw_ref(two['yaw_rad'], one_near, tol) == one_near['yaw_rad'], label
        assert fa.next_yaw_ref(two['yaw_rad'], {'valid': False}, tol) == two['yaw_rad'], label


def _run_diamond(fa, ac, monkeypatch, frames=24, yaws_deg=(-42.0, 28.0)):
    monkeypatch.setattr(fa, 'estimate', _diamond_estimate(fa, yaws_deg))
    entry = {'kind': 'red', 'x': 0.2, 'y': 0.0, 'bearing_rad': 0.0, 'distance_m': 0.2, 'observations': 2, 'dispersion': 0.0}
    al = fa.FaceAligner(ac, c, [entry], 0, {1: 2000, 3: 500, 4: 2500, 5: 1320, 6: 1500})
    al.rest = 0
    for k in range(frames):
        if al.done:
            break
        al.step(b'fake-jpg', .1 * k)
    return al


def test_diamond_cube_quality_exhausted_without_and_stable_with_hysteresis(monkeypatch):
    for label, fa, ac in _both_face_align():
        _clean_env(monkeypatch)
        monkeypatch.setenv('UGRP_FACE_ALIGN_YAW_TOL_DEG', '10.0')
        monkeypatch.setenv('UGRP_CAMERA_PITCH_TABLE', PITCH_TABLE)
        monkeypatch.setenv('UGRP_FACE_ALIGN_EDGE_HYST', '0')     # previous behaviour: the elephant_r01 failure
        old = _run_diamond(fa, ac, monkeypatch, frames=60)
        assert old.reason == 'quality_exhausted', label
        monkeypatch.delenv('UGRP_FACE_ALIGN_EDGE_HYST')
        new = _run_diamond(fa, ac, monkeypatch, frames=60)
        assert new.reason != 'quality_exhausted' and new.bad_batches == 0, label
        lat = [p for p in new.pulses if p['mode'] == 'lat']
        assert lat and all(p['sign'] == lat[0]['sign'] for p in lat), label   # one consistent orbit direction


def test_near_45deg_cut_holds_last_strafe_direction_only_on_real_robot(monkeypatch):
    for label, fa, ac in _both_face_align():
        for pitch, expect in ((None, -1.0), (PITCH_TABLE, 1.0)):
            _clean_env(monkeypatch)
            monkeypatch.setenv('UGRP_FACE_ALIGN_YAW_TOL_DEG', '10.0')
            if pitch:
                monkeypatch.setenv('UGRP_CAMERA_PITCH_TABLE', pitch)
            est = _diamond_estimate(fa, yaws_deg=(44.5, 44.5))       # batch mean +44.5 deg, i.e. just past the cut
            monkeypatch.setattr(fa, 'estimate', est)
            entry = {'kind': 'red', 'x': 0.2, 'y': 0.0, 'bearing_rad': 0.0, 'distance_m': 0.2, 'observations': 2, 'dispersion': 0.0}
            al = fa.FaceAligner(ac, c, [entry], 0, {1: 2000, 3: 500, 4: 2500, 5: 1320, 6: 1500})
            al.rest, al.last_lat = 0, 1.0                              # was strafing +1 while reading -44 deg
            for k in range(3):
                al.step(b'fake-jpg', .1 * k)
            assert al.pulses[-1]['mode'] == 'lat' and al.pulses[-1]['sign'] == expect, (label, pitch)


def test_align_speed_knobs_default_to_exact_previous_constants(monkeypatch):
    for label, fa, ac in _both_face_align():
        _clean_env(monkeypatch)
        assert (fa._settle_ticks(), fa._batch_frames(), fa._pulse_scale()) == (3, 3, 1.0), label
        assert fa._initial_durations(1.0) == {'turn': .075, 'fwd': .05, 'lat': .10}, label
        al = _run_diamond(fa, ac, monkeypatch, frames=3, yaws_deg=(-42.0, -42.0))
        assert (al.settle_ticks, al.batch_frames) == (3, 3) and al.yaw_ref is None, label
        assert al.rest == 3 and len(al.pulses) == 1, label            # one pulse after the 3-frame batch, rest 3
        assert al.pulses[0]['mode'] == 'lat' and al.pulses[0]['duration_s'] == .10, label


def test_align_speed_knobs_opt_in_behaviour_and_validation(monkeypatch):
    for label, fa, ac in _both_face_align():
        _clean_env(monkeypatch)
        monkeypatch.setenv('UGRP_FACE_ALIGN_SETTLE_TICKS', '2')
        monkeypatch.setenv('UGRP_FACE_ALIGN_BATCH_FRAMES', '2')
        monkeypatch.setenv('UGRP_FACE_ALIGN_PULSE_SCALE', '1.5')
        al = _run_diamond(fa, ac, monkeypatch, frames=2, yaws_deg=(-42.0, -42.0))
        assert len(al.pulses) == 1 and al.rest == 2, label             # batch of 2, then 2 settle ticks
        assert al.pulses[0]['duration_s'] <= fa.MAX_PULSE_S, label
        assert all(v <= fa.MAX_PULSE_S for v in fa._initial_durations(2.0).values()), label
        assert fa._initial_durations(1.5)['turn'] in fa.TURN_DURATION_LADDER, label
        for name, bad in (('UGRP_FACE_ALIGN_SETTLE_TICKS', '0'), ('UGRP_FACE_ALIGN_BATCH_FRAMES', '1'),
                          ('UGRP_FACE_ALIGN_PULSE_SCALE', '3')):
            monkeypatch.setenv(name, bad)
            with pytest.raises(ValueError):
                fa.FaceAligner(ac, c, [{'kind': 'red', 'x': 0.2, 'y': 0.0, 'bearing_rad': 0.0, 'distance_m': 0.2,
                                        'observations': 2, 'dispersion': 0.0}], 0,
                               {1: 2000, 3: 500, 4: 2500, 5: 1320, 6: 1500})
            monkeypatch.delenv(name)


def _fake_histmask_actor(tmp_path, mod, *, transform=None):
    import hashlib
    import json as _json
    from harness import beamact_input as b
    from harness.grasp_act_data import IMAGE_HW, MODEL_IMAGE_HW, IMAGE_KEYS
    root = tmp_path / 'actor'
    root.mkdir(parents=True)
    meta = {'schema': mod.HISTMASK_SCHEMA, 'history_causal_split_v1': 'wheel_pulse_train_mean',
            'input_transform': transform if transform is not None else mod.histmask_transform('wheel_pulse_train_mean'),
            'done_mode': 'balanced_bce_v1', 'contract_sha256': mod.sha256(Path(c.__file__)),
            'upstream_sha': mod.UPSTREAM_SHA, 'image_hw': list(IMAGE_HW), 'model_image_hw': list(MODEL_IMAGE_HW),
            'history_layout': '2x2_row_major_oldest_to_newest', 'image_keys': list(IMAGE_KEYS), 'blank_images': False,
            'stats': {}, 'image_frontend': mod.SEG_FRONTEND}
    (root / 'adapter.json').write_text(_json.dumps(meta))
    (root / 'config.json').write_text('{}')
    (root / 'model.safetensors').write_bytes(b'not-a-model')
    (root / 'SHA256.json').write_text(_json.dumps({n: hashlib.sha256((root / n).read_bytes()).hexdigest()
                                                   for n in ('model.safetensors', 'config.json', 'adapter.json')}))
    assert len(b.MASK_COLUMNS) == 128
    return root


def test_histmask1_schema_load_validation(tmp_path, monkeypatch):
    import types
    for name in ('draccus', 'safetensors', 'safetensors.torch'):   # only stubbed where the ACT venv is absent
        try:
            importlib.import_module(name)
        except ImportError:
            stub = types.ModuleType(name)
            stub.load_file = lambda *a, **k: {}
            monkeypatch.setitem(sys.modules, name, stub)
    from harness import beamact_input as b
    from harness import grasp_act_policy as root_policy
    from solo_pipeline.harness import grasp_act_policy as solo_policy
    for i, mod in enumerate((root_policy, solo_policy)):
        assert mod.HISTMASK_SCHEMA == 'ugrp.grasp_act.adapter.v2.histmask1'
        t = mod.histmask_transform('wheel_pulse_train_mean')
        assert t['columns'] == list(b.MASK_COLUMNS) and (t['history'], t['stride']) == (b.HISTORY, b.STRIDE)
        assert mod.histmask_transform('off')['columns'] == []
        # Tampered provenance is rejected before any model is built.
        bad = dict(t, columns=t['columns'][:-1])
        with pytest.raises(ValueError, match='history mask provenance mismatch'):
            mod.GraspActor.load(_fake_histmask_actor(tmp_path / f'bad{i}', mod, transform=bad))
        # A valid histmask1 adapter passes every adapter gate; this test venv has no pinned LeRobot/torch, so the
        # next step (building the ACT policy) is where it stops — not at 'checkpoint adapter mismatch'.
        try:
            mod.GraspActor.load(_fake_histmask_actor(tmp_path / f'ok{i}', mod))
        except ValueError as err:
            assert 'adapter mismatch' not in str(err) and 'provenance' not in str(err), err
        except Exception:
            pass


class _StubRecheck:
    """Recheck Survey stand-in: the target track was seen in `observations` of the recheck frames."""
    def __init__(self, target, observations):
        self._target = dict(target, observations=observations)
        self.evidence = {'frames': 0, 'accepted': observations}
        self.observed = 0

    def observe(self, jpeg, posture):
        self.observed += 1
        self.evidence['frames'] += 1

    def entries(self, *, recent_frames=None):
        return [dict(self._target)] if self._target['observations'] >= 2 else []


@pytest.mark.parametrize('observations, confirmed', [(2, False), (3, True)])
def test_recheck_requires_target_in_every_recheck_frame(monkeypatch, observations, confirmed):
    """ras1 closed_loop_v2 round_04: a 0.307 m 'target' from floor glare (blob 52-206 px, size ratio 0.14-0.23)
    was seen in only 2 of 3 recheck frames and correctly aborted. Pin that: 2/3 must NOT confirm."""
    monkeypatch.delenv('UGRP_SURVEY_FAR_HANDOVER', raising=False)
    jpeg = _encode_bgr(np.full((480, 640, 3), 128, dtype=np.uint8))
    target = {'kind': 'red', 'x': 0.3068, 'y': -0.0021, 'bearing_rad': -0.0068,
              'distance_m': 0.3068, 'observations': 3, 'dispersion': 0.0028}
    with _isolated_survey_modules() as mods:
        surv = mods['approach_survey_v1']
        sa = surv.SurveyApproach(c, lambda entries: 0)
        sa.entries, sa.index = [target], 0
        sa.stage, sa._count = 'recheck', 0
        sa._ticks['recheck'] = 0
        sa._issued = {1: 2000, 3: 640, 4: 2440, 5: 1320, 6: 1500}
        sa._recheck = _StubRecheck(target, observations)
        for k in range(surv.RESTORE_TICKS + surv.POSE_FRAMES):
            sa.step(jpeg, 12.1 + 0.1 * k)
        assert sa._recheck.observed == surv.POSE_FRAMES
        log = [e for e in sa.stage_log if e['stage'] == 'recheck']
        assert len(log) == 1 and log[0]['confirmed'] is confirmed
        if confirmed:
            assert sa.arrived is False and sa.stage == 'approach'
        else:
            assert sa.arrived is True and sa.reason == 'near_target_not_reconfirmed'
