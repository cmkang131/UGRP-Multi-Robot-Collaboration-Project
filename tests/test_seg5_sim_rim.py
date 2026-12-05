"""Offline unit tests for opt-in UGRP_SEG5_SIM_RIM=1 and PickBrain align_only='far' prewarm guard."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import cv2
import numpy as np

from harness import seg_frontend_v1 as seg_mod
from real_robot.pick_brain import ACT_HANDOVER_PWM, INITIAL_PWM, PickBrain
from sim import masterpi_camera_profile as mcp

ROOT = Path(__file__).resolve().parents[1]


def _make_rgb_with_center_red_cube() -> np.ndarray:
    """Return uint8 (3, 240, 320) RGB frame: uniform mid-gray floor with a centered red cube."""
    hwc = np.full((240, 320, 3), (140, 140, 140), dtype=np.uint8)
    # Centered red square (x=110..180, y=100..170 -> 70x70 = 4900 px at 320x240)
    hwc[100:170, 110:180] = (220, 20, 20)
    return np.ascontiguousarray(hwc.transpose(2, 0, 1))


def _encode_jpeg(bgr: np.ndarray) -> bytes:
    ok, buf = cv2.imencode('.jpg', bgr)
    assert ok
    return buf.tobytes()


def test_seg5_sim_rim_default_off_unchanged(monkeypatch):
    monkeypatch.delenv('UGRP_SEG5_SIM_RIM', raising=False)
    monkeypatch.setenv('UGRP_DARK_V_MAX', '0')
    frame = _make_rgb_with_center_red_cube()

    out_unset = seg_mod.segment(frame, 'red')
    monkeypatch.setenv('UGRP_SEG5_SIM_RIM', '0')
    out_zero = seg_mod.segment(frame, 'red')

    assert np.array_equal(out_unset, out_zero)
    hwc = out_unset.transpose(1, 2, 0)
    black_px = int(((hwc[:, :, 0] == 0) & (hwc[:, :, 1] == 0) & (hwc[:, :, 2] == 0)).sum())
    assert black_px == 0
    # Corners remain floor gray (128, 128, 128) when default off
    assert tuple(hwc[0, 0]) == seg_mod.FLOOR
    assert tuple(hwc[239, 319]) == seg_mod.FLOOR


def test_seg5_sim_rim_opt_in_paints_corners_and_preserves_center_cube(monkeypatch):
    monkeypatch.setenv('UGRP_DARK_V_MAX', '0')
    monkeypatch.delenv('UGRP_SEG5_SIM_RIM', raising=False)
    frame = _make_rgb_with_center_red_cube()
    out_off = seg_mod.segment(frame, 'red')

    monkeypatch.setenv('UGRP_SEG5_SIM_RIM', '1')
    out_on = seg_mod.segment(frame, 'red')

    hwc_off = out_off.transpose(1, 2, 0)
    hwc_on = out_on.transpose(1, 2, 0)

    rim = seg_mod.sim_rim_mask()
    assert rim.shape == (240, 320)
    assert rim.dtype == np.bool_
    assert int(rim.sum()) == 13391

    # All four corners are painted BLACK (0, 0, 0)
    for y, x in ((0, 0), (0, 319), (239, 0), (239, 319)):
        assert rim[y, x]
        assert tuple(hwc_on[y, x]) == seg_mod.BLACK

    # Every black pixel in out_on equals the rim mask exactly (since UGRP_DARK_V_MAX=0)
    black_mask = (hwc_on[:, :, 0] == 0) & (hwc_on[:, :, 1] == 0) & (hwc_on[:, :, 2] == 0)
    assert np.array_equal(black_mask, rim)

    # Central cube region (and every non-rim pixel) is bit-identical to default-off
    assert not rim[100:170, 110:180].any()
    assert np.array_equal(hwc_on[~rim], hwc_off[~rim])
    red_on = int(((hwc_on[:, :, 0] == 255) & (hwc_on[:, :, 1] == 0) & (hwc_on[:, :, 2] == 0)).sum())
    red_off = int(((hwc_off[:, :, 0] == 255) & (hwc_off[:, :, 1] == 0) & (hwc_off[:, :, 2] == 0)).sum())
    assert red_on == red_off == 4900


def test_sim_rim_mask_matches_masterpi_camera_profile_exactly():
    map_x, map_y = mcp.raw_fisheye_remap(640, 480)
    white = np.full((480, 640), 255, dtype=np.uint8)
    warped = cv2.remap(white, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    expected = cv2.resize(warped, (320, 240), interpolation=cv2.INTER_AREA) < 45
    assert np.array_equal(seg_mod.sim_rim_mask(), expected)


def test_solo_pipeline_seg_frontend_matches_root_seg_frontend(monkeypatch):
    solo_path = ROOT / 'solo_pipeline' / 'harness' / 'seg_frontend_v1.py'
    spec = importlib.util.spec_from_file_location('solo_seg_frontend_v1_test', str(solo_path))
    solo_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(solo_mod)

    monkeypatch.setenv('UGRP_DARK_V_MAX', '0')
    monkeypatch.setenv('UGRP_SEG5_SIM_RIM', '1')
    frame = _make_rgb_with_center_red_cube()
    assert np.array_equal(seg_mod.segment(frame, 'red'), solo_mod.segment(frame, 'red'))


def test_pick_brain_align_only_far_skips_handover_prewarm(monkeypatch):
    monkeypatch.setenv('UGRP_HANDOVER_PREWARM', '1')
    predict_obs = []

    def fake_predict(obs, jpegs):
        predict_obs.append(obs)
        return [[0.0] * 14] * 8

    brain = PickBrain(fake_predict, kind='red', align_only='far')
    brain.approach.settle_ticks = 1
    brain.begin(10.0)

    img = np.full((480, 640, 3), (168, 144, 126), dtype=np.uint8)
    jpg = _encode_jpeg(img)

    # Tick 1: look_down_settle finishes -> aligner created
    _, s1 = brain.step(jpg, 10.1)
    assert s1 == 'code'
    orig_step = brain.approach.aligner.step

    def finish_aligned(jpeg_bytes, now):
        out = orig_step(jpeg_bytes, now)
        brain.approach.aligner.done = True
        brain.approach.aligner.reason = 'aligned_wide_face'
        return out

    brain.approach.aligner.step = finish_aligned
    # Tick 2: align finishes -> enters restore
    _, s2 = brain.step(jpg, 10.2)
    assert s2 == 'code'
    assert brain.stage == 'approach:restore'
    # Tick 3: restore finishes -> arrives in FAR_POSTURE
    _, s3 = brain.step(jpg, 10.3)
    assert s3 == 'code'
    assert brain.approach.arrived is True
    assert brain.approach.reason == 'arrived'

    # Tick 4: MUST go straight to ACT with FAR_POSTURE + approach_s=0.1 (NOT overwritten by NEAR_POSTURE prewarm)
    _, s4 = brain.step(jpg, 10.4)
    assert s4 == 'act'
    assert len(predict_obs) == 1
    assert brain.rule_state['act_clock']['approach_s'] == 0.1
    assert brain.previous['pwm']['3'] != ACT_HANDOVER_PWM['3'] or brain._handover_hold == 0
    assert brain._handover_hold == 0
    # Last issued history entry before ACT was FAR_POSTURE (INITIAL_PWM)
    assert predict_obs[0]['issued'][-1]['pwm'] == INITIAL_PWM


def test_pick_brain_align_only_look_down_still_honors_handover_prewarm(monkeypatch):
    monkeypatch.setenv('UGRP_HANDOVER_PREWARM', '1')
    predict_calls = []

    def fake_predict(obs, jpegs):
        predict_calls.append(obs)
        return [[0.0] * 14] * 8

    brain = PickBrain(fake_predict, kind='red', align_only='look_down')
    brain.approach.settle_ticks = 1
    brain.begin(10.0)
    jpg = _encode_jpeg(np.full((480, 640, 3), (168, 144, 126), dtype=np.uint8))

    brain.step(jpg, 10.1)
    orig_step = brain.approach.aligner.step

    def finish_aligned(jpeg_bytes, now):
        out = orig_step(jpeg_bytes, now)
        brain.approach.aligner.done = True
        brain.approach.aligner.reason = 'aligned_wide_face'
        return out

    brain.approach.aligner.step = finish_aligned
    brain.step(jpg, 10.2)
    assert brain.approach.arrived is True

    # Next tick should enter handover prewarm hold (code source at ACT_HANDOVER_PWM)
    cmd, src = brain.step(jpg, 10.3)
    assert src == 'code'
    assert brain._handover_hold == 1
    assert cmd['pwm'] == ACT_HANDOVER_PWM
    assert predict_calls == []
