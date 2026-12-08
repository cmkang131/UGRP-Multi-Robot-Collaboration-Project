"""Offline unit and dry-run tests for harness/sim2real_stress_v1.py and scripts/run_sim2real_stress_suite.py."""
from __future__ import annotations

import json
from pathlib import Path
import types
import xml.etree.ElementTree as ET

import cv2
import numpy as np
import pytest

from harness import seg_frontend_v1 as seg_mod
from harness import sim2real_stress_v1 as stress
from scripts import run_grasp_act_student as runner
from scripts import run_sim2real_stress_suite as suite


def _encode_jpeg(bgr: np.ndarray) -> bytes:
    ok, buf = cv2.imencode('.jpg', bgr)
    assert ok
    return buf.tobytes()


# --- parse_box_size_mm & scale_target_box_xml ---

def test_parse_box_size_mm_valid_and_invalid():
    assert stress.parse_box_size_mm('30') == pytest.approx((0.015, 0.015, 0.015))
    assert stress.parse_box_size_mm('30,30,30') == pytest.approx((0.015, 0.015, 0.015))
    assert stress.parse_box_size_mm('34,40,32') == pytest.approx((0.017, 0.020, 0.016))
    for bad in ('', '5,30,30', '30,90,30', '30,30', 'nan,30,30'):
        with pytest.raises(ValueError):
            stress.parse_box_size_mm(bad)


def test_scale_target_box_xml_scales_target_only_and_sits_flush():
    xml = (
        '<mujoco><worldbody>'
        '<body name="cargo_red_1" pos="1.0 -2.45 0.016">'
        '<freejoint name="cargo_red_1_free"/>'
        '<geom name="cargo_red_1_geom" type="box" size="0.017 0.02 0.016"/>'
        '</body>'
        '<body name="cargo_cyan_1" pos="1.2 -2.10 0.016">'
        '<freejoint name="cargo_cyan_1_free"/>'
        '<geom name="cargo_cyan_1_geom" type="box" size="0.017 0.02 0.016"/>'
        '</body>'
        '</worldbody></mujoco>'
    )
    out = stress.scale_target_box_xml(xml, 'cargo_red_1', (0.015, 0.015, 0.015))
    root = ET.fromstring(out)
    bodies = {b.get('name'): b for b in root.iter('body')}

    # Target body scaled to 30 mm cube and lowered flush to z=0.015
    assert bodies['cargo_red_1'].get('pos') == '1 -2.45 0.015'
    assert bodies['cargo_red_1'].find('geom').get('size') == '0.015 0.015 0.015'
    # Untargeted body untouched
    assert bodies['cargo_cyan_1'].get('pos') == '1.2 -2.10 0.016'
    assert bodies['cargo_cyan_1'].find('geom').get('size') == '0.017 0.02 0.016'

    with pytest.raises(ValueError, match='not found'):
        stress.scale_target_box_xml(xml, 'cargo_missing', (0.015, 0.015, 0.015))


# --- strip_sim_camera_rim & round-trip with UGRP_SEG5_SIM_RIM=1 ---

def test_strip_sim_camera_rim_and_seg5_restoration(monkeypatch):
    # Start with black-cornered sim-like image + centered red square
    bgr = np.full((480, 640, 3), (160, 140, 120), dtype=np.uint8)
    bgr[stress._sim_rim_mask_640()] = (0, 0, 0)
    bgr[260:380, 230:350] = (20, 20, 220)
    jpg = _encode_jpeg(bgr)

    stripped_jpg = stress.strip_sim_camera_rim(jpg)
    stripped_bgr = cv2.imdecode(np.frombuffer(stripped_jpg, np.uint8), cv2.IMREAD_COLOR)
    # Corners are now mid-gray (~128), not black
    for y, x in ((0, 0), (0, 639), (479, 0), (479, 639)):
        assert min(int(c) for c in stripped_bgr[y, x]) > 100

    rgb320 = cv2.resize(cv2.cvtColor(stripped_bgr, cv2.COLOR_BGR2RGB), (320, 240), interpolation=cv2.INTER_AREA)
    chw = np.ascontiguousarray(rgb320.transpose(2, 0, 1))

    monkeypatch.setenv('UGRP_DARK_V_MAX', '0')
    monkeypatch.setenv('UGRP_SEG5_SIM_RIM', '0')
    seg_off = seg_mod.segment(chw, 'red').transpose(1, 2, 0)
    assert int(((seg_off[:, :, 0] == 0) & (seg_off[:, :, 1] == 0) & (seg_off[:, :, 2] == 0)).sum()) == 0

    monkeypatch.setenv('UGRP_SEG5_SIM_RIM', '1')
    seg_on = seg_mod.segment(chw, 'red').transpose(1, 2, 0)
    assert int(((seg_on[:, :, 0] == 0) & (seg_on[:, :, 1] == 0) & (seg_on[:, :, 2] == 0)).sum()) == 13391
    # Central red cube pixels preserved identically
    red_off = int(((seg_off[:, :, 0] == 255) & (seg_off[:, :, 1] == 0) & (seg_off[:, :, 2] == 0)).sum())
    red_on = int(((seg_on[:, :, 0] == 255) & (seg_on[:, :, 1] == 0) & (seg_on[:, :, 2] == 0)).sum())
    assert red_on == red_off > 3000


# --- wrap_aligner_target_distance ---

def test_wrap_aligner_target_distance_shifts_valid_estimates_without_editing_face_align():
    align_mod = types.SimpleNamespace(
        estimate=lambda jpeg, kind, posture, previous=None: (
            {'valid': True, 'contact_x_m': 0.160} if kind == 'red' else {'valid': False, 'reject': 'clipped'}
        )
    )
    approach = types.SimpleNamespace(align_mod=align_mod, D_STOP_M=0.20)
    delta = stress.wrap_aligner_target_distance(approach, 0.165)
    assert delta == pytest.approx(0.043)
    assert approach.D_STOP_M == pytest.approx(0.165)
    # Valid estimate at true 16.5 cm (raw contact_x_m=0.160) reads 0.203 m (center of FaceAligner's [0.196, 0.210] band)
    assert approach.align_mod.estimate(b'', 'red', {})['contact_x_m'] == pytest.approx(0.203)
    assert approach.align_mod.estimate(b'', 'cyan', {})['valid'] is False

    with pytest.raises(ValueError):
        stress.wrap_aligner_target_distance(approach, 0.08)
    with pytest.raises(ValueError):
        stress.wrap_aligner_target_distance(approach, 0.35)


# --- summarize_episode & aggregate_condition ---

def test_summarize_and_aggregate_episode_safety_and_metrics(tmp_path):
    ep = tmp_path / '91000'
    (ep / 'rgb' / 'r1').mkdir(parents=True)
    (ep / 'summary.json').write_text(json.dumps({
        'seed': 91000, 'object_kind': 'red', 'lift_success': True, 'physical_success': True,
        'failure_reason': None, 'sim_s': 18.5,
        'approach_survey_v1': {'alignment': {'reason': 'aligned_wide_face', 'pulses': [{'mode': 'turn'}]}},
    }))
    (ep / 'plan.json').write_text(json.dumps({'seed': 91000, 'object_kind': 'red', 'robot_id': 'r1'}))
    cmds = [
        {'source': 'code', 'command': {'t': 1.0, 'wheels': [0.35]*4, 'duration_s': [0.05]*4,
                                       'pwm': {'1': 2000, '3': 500, '4': 2500, '5': 1320, '6': 1500}}},
        {'source': 'act', 'command': {'t': 2.0, 'wheels': [0.0]*4, 'duration_s': [0.0]*4,
                                      'pwm': {'1': 2000, '3': 680, '4': 1950, '5': 2100, '6': 1500}}},
        {'source': 'act', 'command': {'t': 2.1, 'wheels': [0.0]*4, 'duration_s': [0.0]*4,
                                      'pwm': {'1': 1500, '3': 700, '4': 1950, '5': 2100, '6': 1500}}},
    ]
    (ep / 'commands.jsonl').write_text('\n'.join(json.dumps(r) for r in cmds) + '\n')
    evals = [
        {'t': 1.0, 'forces': [0.0, 0.0], 'external_contacts': []},
        {'t': 2.0, 'forces': [0.2, 0.1], 'external_contacts': []},
        {'t': 2.1, 'forces': [5.4, 5.2], 'external_contacts': []},
    ]
    (ep / 'eval-only.jsonl').write_text('\n'.join(json.dumps(r) for r in evals) + '\n')
    poses = [
        {'t': 1.0, 'skill': 'grasp', 'source': 'code', 'base': [0.0, 0.0, 0.0],
         'cargo': [0.20, 0.0, 0.015], 'cargo_yaw': 0.0, 'fingers': [[0.10, -0.02], [0.10, 0.02]]},
        {'t': 2.0, 'skill': 'grasp', 'source': 'act', 'base': [0.035, 0.0, 0.0],
         'cargo': [0.20, 0.002, 0.015], 'cargo_yaw': 0.02, 'fingers': [[0.14, -0.02], [0.14, 0.02]]},
        {'t': 2.1, 'skill': 'grasp', 'source': 'act', 'base': [0.035, 0.0, 0.0],
         'cargo': [0.20, 0.001, 0.015], 'cargo_yaw': 0.01, 'fingers': [[0.14, -0.02], [0.14, 0.02]]},
    ]
    (ep / 'pose.jsonl').write_text('\n'.join(json.dumps(r) for r in poses) + '\n')

    # Handover RGB at tick 1 (first_act_idx=1)
    img = np.full((480, 640, 3), (168, 144, 126), dtype=np.uint8)
    cv2.rectangle(img, (230, 260), (350, 380), (20, 20, 220), -1)
    (ep / 'rgb' / 'r1' / '000001.jpg').write_bytes(_encode_jpeg(img))

    row = stress.summarize_episode(ep, seg5_env={'UGRP_DARK_V_MAX': '0', 'UGRP_SEG5_SIM_RIM': '1'})
    assert row['lift_success'] is True
    assert row['full_success'] is True
    assert row['arm_reached'] is True
    assert row['gripper_closed'] is True
    assert row['max_finger_force_N'] == pytest.approx(5.4)
    assert row['handover_fwd_mm'] == pytest.approx(165.0)
    assert row['handover_finger_lat_mm'] == pytest.approx(2.0)
    assert row['approach_bump_mm'] == pytest.approx(0.0)
    assert row['approach_bump_detected'] is False
    assert row['approach_finger_contact_ticks'] == 0
    assert row['handover_seg5_area_640'] > 12000
    assert row['handover_seg5_black_px'] == 13391

    agg = stress.aggregate_condition([row])
    assert agg['n'] == 1
    assert agg['lift_k'] == 1
    assert agg['arm_reached_k'] == 1
    assert agg['approach_bump_k'] == 0
    assert agg['approach_finger_contact_k'] == 0


# --- Runner CLI validation & stress suite dry-run ---

def test_runner_stress_flag_validation_default_off():
    # handover_distance_m without align_only_v1 raises fast before MuJoCo/GCP
    gen = runner.run_steps({}, {}, Path('m'), Path('o'), actor_python='py', handover_distance_m=0.16)
    with pytest.raises(ValueError, match='handover_distance_m requires align_only_v1'):
        next(gen)

    gen2 = runner.run_steps({}, {}, Path('m'), Path('o'), actor_python='py', box_size_mm='bad')
    with pytest.raises(ValueError):
        next(gen2)


def test_stress_suite_cli_dry_run_suite2_and_suite3(tmp_path):
    out_dir = tmp_path / 'out'
    rc = suite.main([
        '--suite', 'all',
        '--plans-dir', str(tmp_path / 'plans'),
        '--protocol', str(tmp_path / 'protocol.json'),
        '--histmask-model', str(tmp_path / 'histmask/actor'),
        '--step4000-model', str(tmp_path / 'step4000/actor'),
        '--actor-python', 'python3',
        '--out', str(out_dir),
        '--suite3-seeds', '91000,91001,91002,91003',
        '--dry-run',
    ])
    assert rc == 0
    manifest = json.loads((out_dir / 'jobs_manifest.json').read_text())
    s2 = [j for j in manifest if j['suite'] == 'suite2']
    s3 = [j for j in manifest if j['suite'] == 'suite3']
    # Suite 2: 40 wide-eval plans with measured WheelDR config
    assert len(s2) == 40
    assert all(j['env']['UGRP_WHEEL_DR_CONFIG'].endswith('configs/wheel_dr/measured_ras2_ugrp1_20261205.json') for j in s2)
    assert all('--align-only-v1' in j['cmd'] and 'far' in j['cmd'] for j in s2)
    # Suite 3: 3 arms x 4 distances (16/17/18/20 cm) x 4 seeds = 48 jobs
    assert len(s3) == 48
    arms = {j['arm'] for j in s3}
    assert arms == {'histmask_gray_norim', 'histmask_gray_simrim', 'step4000_gray_norim'}
    for j in s3:
        assert '--box-size-mm' in j['cmd'] and '30,30,30' in j['cmd']
        assert '--sim-gray-corners' in j['cmd']
        assert '--handover-distance-m' in j['cmd']
        expected_rim = '1' if j['arm'] == 'histmask_gray_simrim' else '0'
        assert j['env']['UGRP_SEG5_SIM_RIM'] == expected_rim
        assert j['env']['UGRP_DARK_V_MAX'] == '0'
