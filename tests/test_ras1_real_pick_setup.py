"""Offline unit tests for ras1 real-robot pick setup:
- configs/real_robot/ras1.json schema, servo offset mapping, and Sim2RealAdapter vision_env
- Wood-floor-safe HSV red mask in harness/approach_align_only_parts/face_align.py (default-off sim parity)
- Configurable tight centering / cx_target / target_m / wide_edge_m in FaceAligner
- scripts/real_reach_check.py dry-run and servo offset application
"""
from __future__ import annotations

from contextlib import contextmanager
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness import grasp_act_contract as c
from real_robot.adapter import Sim2RealAdapter
from real_robot.calibration import load as load_calibration


@contextmanager
def _face_align_isolated():
    """Load harness/approach_align_only_parts/face_align.py without polluting sys.modules permanently."""
    parts = ROOT / 'harness' / 'approach_survey_v1_parts'
    saved = {k: sys.modules.get(k) for k in ('ground_projection', 'approach_core', 'survey_observe')}
    try:
        for dep in ('ground_projection', 'approach_core', 'survey_observe'):
            spec = importlib.util.spec_from_file_location(dep, str(parts / f'{dep}.py'))
            mod = importlib.util.module_from_spec(spec)
            sys.modules[dep] = mod
            spec.loader.exec_module(mod)
        fa_path = ROOT / 'harness' / 'approach_align_only_parts' / 'face_align.py'
        fa_spec = importlib.util.spec_from_file_location('test_ras1_face_align_mod', str(fa_path))
        fa_mod = importlib.util.module_from_spec(fa_spec)
        fa_spec.loader.exec_module(fa_mod)
        yield fa_mod, sys.modules['approach_core']
    finally:
        for k, prev in saved.items():
            if prev is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = prev


def _encode_jpg(bgr: np.ndarray) -> bytes:
    ok, buf = cv2.imencode('.jpg', bgr)
    assert ok
    return buf.tobytes()


# ---- 1. configs/real_robot/ras1.json validation & Sim2RealAdapter plumbing ------------------------------------

def test_ras1_json_loads_validates_and_applies_servo_offset_and_vision_env():
    cal_path = ROOT / 'configs' / 'real_robot' / 'ras1.json'
    assert cal_path.is_file()

    cal = load_calibration(cal_path)
    assert cal.robot_id == 'ras1' and cal.measured is True
    assert cal.servos[4].offset_pwm == -100
    assert cal.servo_pwm(4, 2065) == (1965, False)
    assert cal.servo_pwm(3, 1290) == (1290, False)
    assert cal.board_speed(0, 0.35) == 35
    assert cal.board_speed(0, 0.31) == 0  # below sim_no_motion_max=0.32

    adapter = Sim2RealAdapter.from_file(cal_path)
    assert adapter.camera.enabled is True
    assert adapter.camera.f_real == pytest.approx(620.8)

    env = adapter.vision_env()
    assert adapter.vision.red_sat_min == 150
    assert adapter.vision.red_glare_sat_min == 55
    assert adapter.vision.skip_face_align is False
    assert env['UGRP_RED_HUE_MAX'] == '0'
    assert env['UGRP_RED_HUE_MIN_HIGH'] == '158'
    assert env.get('UGRP_RED_SAT_MIN', '150') == '150'
    assert env['UGRP_RED_V_MIN'] == '150'
    assert env['UGRP_RED_GLARE_SAT_MIN'] == '55'
    assert env.get('UGRP_SKIP_FACE_ALIGN') != '1'
    assert env['UGRP_DARK_V_MAX'] == '0'
    assert env['UGRP_FACE_ALIGN_WIDE_EDGE_M'] == '0.0'
    assert env['UGRP_ACT_MAX_LATERAL_RUN'] == '3'
    assert env['UGRP_ACT_MAX_CUBE_SHIFT_PX'] == '40.0'
    assert env['UGRP_APPROACH_POSTURE_COMMIT'] == '1'
    assert env['UGRP_APPROACH_OSC_WATCHDOG'] == '1'
    table = json.loads(env['UGRP_CAMERA_PITCH_TABLE'])
    assert len(table) == 8 and table[-1] == [500.0, 2500.0, -9.8]


# ---- 2. Wood-floor-safe HSV red mask in face_align.py (with sim parity default-off) ---------------------------

def test_face_align_wood_floor_hsv_rejects_reddish_wood_and_keeps_red_cube(monkeypatch):
    with _face_align_isolated() as (fa, _):
        posture = {1: 2000, 3: 500, 4: 2500, 5: 1320, 6: 1500}

        # Reddish-brown wood floor RGB (160, 88, 60) -> BGR (60, 88, 160):
        # Stock RGB rule (r - max(g,b) = 72 > 60, r=160 > 90) FALSE-POSITIVES on every pixel!
        wood_bgr = np.full((480, 640, 3), (60, 88, 160), dtype=np.uint8)
        b, g, r = (wood_bgr[:, :, i].astype(int) for i in range(3))
        assert int(fa.box_mask(r, g, b, 'red').sum()) == 480 * 640

        # With ras1.json HSV env active, reddish wood floor yields 0 false positives.
        adapter = Sim2RealAdapter.from_file(ROOT / 'configs' / 'real_robot' / 'ras1.json')
        with adapter.vision_context():
            wood_only_mask = fa._red_hsv_mask(wood_bgr)
            assert int(wood_only_mask.sum()) == 0
            est_wood = fa.estimate(_encode_jpg(wood_bgr), 'red', posture)
            assert est_wood['valid'] is False and est_wood['hint'] is None

            # Place a bright red cube RGB (230, 22, 42) -> BGR (42, 22, 230) (OpenCV Hue ~177) on the wood floor.
            scene = wood_bgr.copy()
            scene[240:340, 240:340] = (42, 22, 230)
            cube_mask = fa._red_hsv_mask(scene)
            # Only the 100x100 cube region is matched, zero wood floor pixels.
            assert 9500 <= int(cube_mask.sum()) <= 10500
            est_cube = fa.estimate(_encode_jpg(scene), 'red', posture)
            assert est_cube['valid'] is True
            assert est_cube['cx'] == pytest.approx(290.0, abs=3.0)


def test_face_align_default_off_preserves_sim_red_and_cyan(monkeypatch):
    with _face_align_isolated() as (fa, _):
        for key in (
            'UGRP_RED_HUE_MAX', 'UGRP_RED_HUE_MIN_HIGH', 'UGRP_RED_SAT_MIN', 'UGRP_RED_V_MIN',
            'UGRP_RED_GLARE_V_MIN', 'UGRP_RED_GLARE_SAT_MIN',
            'UGRP_FACE_ALIGN_CX_TARGET', 'UGRP_FACE_ALIGN_CX_TOL_PX',
            'UGRP_FACE_ALIGN_TARGET_M', 'UGRP_FACE_ALIGN_WIDE_EDGE_M',
        ):
            monkeypatch.delenv(key, raising=False)

        # Sim cyan RGB (68, 209, 226), sim red RGB (210, 50, 50), sim floor RGB (126, 144, 168)
        r = np.array([68, 210, 126], dtype=int)
        g = np.array([209, 50, 144], dtype=int)
        b = np.array([226, 50, 168], dtype=int)
        assert fa.box_mask(r, g, b, 'cyan').tolist() == [True, False, False]
        assert fa.box_mask(r, g, b, 'red').tolist() == [False, True, False]

        # Sim red cube at Hue=0..5 (low red) on sim floor still works cleanly when UGRP_RED_HUE_MAX is unset.
        posture = {1: 2000, 3: 500, 4: 2500, 5: 1320, 6: 1500}
        floor = np.full((480, 640, 3), (168, 144, 126), dtype=np.uint8)
        floor[240:340, 240:340] = (50, 50, 210)
        est = fa.estimate(_encode_jpg(floor), 'red', posture)
        assert est['valid'] is True


# ---- 3. Configurable tight centering & wide-edge toggle in FaceAligner ----------------------------------------

def test_face_align_configurable_tight_centering_and_wide_edge_disable(monkeypatch):
    with _face_align_isolated() as (fa, ac):
        posture = {1: 2000, 3: 500, 4: 2500, 5: 1320, 6: 1500}
        entry = {'kind': 'red', 'x': 0.2, 'y': 0.0, 'bearing_rad': 0.0, 'distance_m': 0.2, 'observations': 2, 'dispersion': 0.0}

        # Cube centered at cx=285 -> within default +-30 px of 286.9, but -15 px from cx_target=300.0 (> tol=10 px).
        # Also long_edge_m=0.030 (< 0.039) would trigger quarter-orbit by default, but NOT when wide_edge_m=0.0.
        monkeypatch.setenv('UGRP_FACE_ALIGN_CX_TARGET', '300.0')
        monkeypatch.setenv('UGRP_FACE_ALIGN_CX_TOL_PX', '10.0')
        monkeypatch.setenv('UGRP_FACE_ALIGN_TARGET_M', '0.203')
        monkeypatch.setenv('UGRP_FACE_ALIGN_WIDE_EDGE_M', '0.0')

        est_offcenter = {
            'valid': True, 'yaw_rad': 0.0, 'two_edges': True, 'lengths_m': [0.030, 0.010],
            'residual_m': 0.001, 'long_edge_m': 0.030, 'contact_x_m': 0.203, 'contact_y_m': 0.0,
            'cx': 285.0, 'cy': 290.0, 'area': 10000, 'face_type': 'see FaceAligner.face',
        }
        monkeypatch.setattr(fa, 'estimate', lambda *a, **kw: dict(est_offcenter))
        aligner = fa.FaceAligner(ac, c, [entry], 0, posture)
        aligner.rest = 0
        for k in range(3):
            aligner.step(b'fake-jpg', 0.1 * k)
        # Tight centering issued a fine lateral strafe (sign=+1.0 left because cx=-15 < 0).
        assert not aligner.done
        assert len(aligner.pulses) == 1
        assert aligner.pulses[0]['mode'] == 'lat' and aligner.pulses[0]['center_strafe'] is True
        assert aligner.pulses[0]['duration_s'] == pytest.approx(0.06)

        # Once centered within +-10 px of 300.0, wide_edge_m=0.0 accepts 30 mm cube without quarter-orbit.
        est_centered = dict(est_offcenter, cx=297.0)
        monkeypatch.setattr(fa, 'estimate', lambda *a, **kw: dict(est_centered))
        aligner.rest = 0
        for k in range(3, 6):
            aligner.step(b'fake-jpg', 0.1 * k)
        assert aligner.done is True
        assert aligner.reason == 'aligned_wide_face'
        assert aligner.quarter_used is False


# ---- 4. scripts/real_reach_check.py offline dry-run -----------------------------------------------------------

def test_real_reach_check_dry_run_applies_ras1_servo_offsets():
    cal_path = ROOT / 'configs' / 'real_robot' / 'ras1.json'
    for mode in ('pinch', 'sweep'):
        proc = subprocess.run(
            [sys.executable, str(ROOT / 'scripts' / 'real_reach_check.py'),
             '--calibration', str(cal_path), '--mode', mode, '--dry-run'],
            cwd=ROOT, capture_output=True, text=True, check=True,
        )
        out = json.loads(proc.stdout)
        assert out['dry_run'] is True and out['robot_id'] == 'ras1' and out['mode'] == mode
        by_label = {p['label']: p['pwm'] for p in out['poses']}
        if mode == 'pinch':
            # ACT nominal grasp (3:1290, 4:2065, 5:2495) mapped with servos.4.offset_pwm=-100 -> s4=1965.
            assert by_label['before_close']['4'] == 1965
            assert by_label['closed']['1'] == 1500 and by_label['closed']['4'] == 1965
            assert by_label['before_close']['3'] == 1290 and by_label['before_close']['5'] == 2495
        else:
            assert by_label['off_0_0']['4'] == 1965
            assert by_label['off_0_m100']['4'] == 1865
