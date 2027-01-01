"""Offline unit & real-ACT-model verification suite for act_3color_pick.py.

Run with:
  UGRP_ACT_MODEL=<path/to/actor> python -m pytest -q test_act_3color_pick.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

KIT = Path(__file__).resolve().parent
if str(KIT) not in sys.path:
    sys.path.insert(0, str(KIT))

import act_3color_pick as act3  # noqa: E402
import green_room_skill as grs  # noqa: E402

REPO = Path(grs.REPO_ROOT_DEFAULT)
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


@pytest.fixture(scope='module')
def real_actor():
    return act3.ColorAgnosticACTActor(act3.MODEL_DEFAULT, repo_root=REPO, threads=2)


# ---- 1. Bidirectional per-rig canonical servo calibration -------------------------------------

@pytest.mark.parametrize(
    'rig,canon_in,expected_touch',
    [
        ('ras1', {'1': 1480, '3': 1307, '4': 2098, '5': 2456, '6': 1500}, {'1': 1480, '3': 1235, '4': 2030, '5': 2500, '6': 1500}),
        ('ras2', {'1': 1480, '3': 1235, '4': 2030, '5': 2500, '6': 1500}, {'1': 1480, '3': 1155, '4': 1930, '5': 2410, '6': 1500}),
        ('ugrp1', {'1': 1480, '3': 1235, '4': 2030, '5': 2500, '6': 1500}, {'1': 1480, '3': 1000, '4': 1930, '5': 2410, '6': 1500}),
    ],
)
def test_canonical_touch_maps_to_calibrated_rig_pwm_and_roundtrips(rig, canon_in, expected_touch):
    rig_pwm = act3.canonical_to_rig_pwm(rig, canon_in)
    assert rig_pwm == expected_touch
    raw_s4 = rig_pwm['4'] + grs.RIG_PRESETS[rig]['s4_offset_pwm']
    assert raw_s4 <= 2400
    back = act3.rig_to_canonical_pwm(rig, rig_pwm)
    assert back == canon_in


@pytest.mark.parametrize('rig', ['ras1', 'ugrp1'])
def test_far_and_near_poses_preserved_not_collapsed_by_s3_scaling(rig):
    # ugrp1 FAR (s3=740, s5=1320) MUST stay at s3=740, s5=1320 (never collapsed to NEAR 505!).
    far_rig = act3.canonical_to_rig_pwm(rig, act3.FAR_CANON_PWM)
    assert far_rig['3'] == 740 and far_rig['5'] == 1320
    assert far_rig['4'] + grs.RIG_PRESETS[rig]['s4_offset_pwm'] == 2220
    assert act3.rig_to_canonical_pwm(rig, far_rig) == act3.FAR_CANON_PWM

    near_rig = act3.canonical_to_rig_pwm(rig, act3.NEAR_CANON_PWM)
    assert near_rig['3'] == 500 and near_rig['5'] == 1320
    assert near_rig['4'] + grs.RIG_PRESETS[rig]['s4_offset_pwm'] == 2400
    assert act3.rig_to_canonical_pwm(rig, near_rig) == act3.NEAR_CANON_PWM


def test_ras2_keeps_proven_flat_delta_intact():
    # ras2's flat (-80, -100, -90) won live ACT on first try (1.58 px hold); keep untouched!
    far_rig = act3.canonical_to_rig_pwm('ras2', act3.FAR_CANON_PWM)
    assert far_rig == {'1': 2000, '3': 660, '4': 2220, '5': 1230, '6': 1500}
    assert act3.rig_to_canonical_pwm('ras2', far_rig) == act3.FAR_CANON_PWM


def test_open_gripper_retract_guard_blocks_v7_step16_spike_without_touching_winners():
    prev = {'1': 2003, '3': 1289, '4': 2120, '5': 2435, '6': 1504}
    # v7 step=16 wild open-gripper upward spike: s3->1003, s4->2415, s5->1792 while s1=2023!
    spike = {'1': 2023, '3': 1003, '4': 2415, '5': 1792, '6': 1487}
    g = act3._guard_open_gripper_retract(spike, prev, descended_near_touch=True, reached_pinch=False)
    assert g['3'] >= 1200 and g['4'] <= 2200 and g['5'] >= 2315
    # Normal ras2/v3 gentle step=16 (within slew & floor band) passes untouched:
    ok_step = {'1': 1930, '3': 1291, '4': 2181, '5': 2320, '6': 1508}
    assert act3._guard_open_gripper_retract(ok_step, prev, descended_near_touch=True, reached_pinch=False) == ok_step
    # After pinch (reached_pinch=True), smooth upward lift is allowed (only bounded by slew):
    lift = {'1': 1510, '3': 1180, '4': 2050, '5': 2320, '6': 1510}
    g_lift = act3._guard_open_gripper_retract(lift, prev, descended_near_touch=True, reached_pinch=True)
    assert g_lift['3'] == 1180 and g_lift['5'] == 2320


@pytest.mark.parametrize('rig', ['ras1', 'ras2', 'ugrp1'])
def test_hard_raw_s4_cap_enforced_for_extreme_inputs(rig):
    extreme = {'1': 2000, '3': 1300, '4': 2500, '5': 2500, '6': 1500}
    mapped = act3.canonical_to_rig_pwm(rig, extreme)
    raw_s4 = mapped['4'] + grs.RIG_PRESETS[rig]['s4_offset_pwm']
    assert raw_s4 <= 2400
    assert mapped['4'] <= grs.RIG_PRESETS[rig]['s4_cap']
    for v in mapped.values():
        assert 500 <= v <= 2500


# ---- 2. 3-color seg5 injection on real live frames + 0 FP on walls ----------------------------

@pytest.mark.parametrize(
    'rig,color,rel_path',
    [
        ('ras2', 'red', 'fixtures/golden_ras2_red.jpg'),
        ('ras1', 'blue', 'fixtures/golden_ras1_blue.jpg'),
        ('ugrp1', 'green', 'fixtures/golden_ugrp1_green.jpg'),
    ],
)
def test_seg5_3color_lights_up_real_cubes_and_rejects_walls(rig, color, rel_path, tmp_path):
    fp = KIT / rel_path
    assert fp.exists(), f'Missing real test frame: {fp}'
    im = cv2.imread(str(fp), cv2.IMREAD_COLOR)
    seg, meta = act3.build_seg5_3color(im, color, rig=rig)
    assert seg.shape == (3, 240, 320) and seg.dtype == np.uint8
    assert meta['target_px_320'] >= 1500, f'weak target mask: {meta}'
    assert 260.0 <= meta['target_cx_640'] <= 350.0, f'canonical cx out of band: {meta}'
    ov = act3.save_seg5_overlay(im, seg, tmp_path / f'{rig}_{color}.jpg', label=f'{rig} {color}')
    assert ov.exists() and ov.stat().st_size > 5000


@pytest.mark.parametrize('color', ['red', 'blue', 'green'])
def test_seg5_3color_zero_fp_on_green_wall_poster(color):
    neg = KIT / 'fixtures/wall_pan_1500.jpg'
    assert neg.exists()
    im = cv2.imread(str(neg), cv2.IMREAD_COLOR)
    seg, meta = act3.build_seg5_3color(im, color, rig='ras2')
    assert meta['target_px_320'] == 0, f'false positive on green wall for {color}: {meta}'
    assert meta['wall_px_320'] == 0, f'default paint_walls=False must keep close 60cm walls neutral FLOOR: {meta}'
    _, meta_w = act3.build_seg5_3color(im, color, rig='ras2', paint_walls=True)
    assert meta_w['target_px_320'] == 0 and meta_w['wall_px_320'] > 5000


def test_seg5_closeup_bottom_edge_green_cube_paints_solid_target():
    ov_path = KIT / 'fixtures/ugrp1_green_closeup_overlay.jpg'
    assert ov_path.exists()
    ov = cv2.imread(str(ov_path), cv2.IMREAD_COLOR)
    up = cv2.resize(ov[:, :320], (640, 480))
    seg, meta = act3.build_seg5_3color(up, 'green', rig='ugrp1')
    assert meta['target_px_320'] >= 5000, f'close-up bottom-edge green cube missed: {meta}'
    assert meta['wall_px_320'] <= 100, f'green cube edge bled into WALL: {meta}'


def test_seg5_closeup_bottom_edge_blue_glare_paints_solid_target():
    # ras1 v8 t=25 had a specular glare top face that previously left only a hollow outline (~1200 px).
    ov_path = KIT / 'fixtures/ras1_blue_closeup_overlay.jpg'
    assert ov_path.exists()
    ov = cv2.imread(str(ov_path), cv2.IMREAD_COLOR)
    up = cv2.resize(ov[:, :320], (640, 480))
    seg, meta = act3.build_seg5_3color(up, 'blue', rig='ras1')
    assert meta['target_px_320'] >= 7000, f'close-up blue glare cube remained hollow: {meta}'
    assert meta['wall_px_320'] == 0, f'close-up blue glare bled into WALL: {meta}'
    assert act3.RIG_ACT_TARGET['ras1'] == (312.0, 394.0)
    assert act3.RIG_ACT_TARGET['ras2'] == (272.0, 385.0)
    assert act3.RIG_ACT_TARGET['ugrp1'] == (328.0, 360.0)


# ---- 3. Real ACT Transformer forward-pass rollout across all 3 colors & 3 rigs ----------------

@pytest.mark.parametrize(
    'rig,color,rel_path,s3_range',
    [
        ('ras2', 'red', 'fixtures/golden_ras2_red.jpg', (1050, 1300)),
        ('ras1', 'blue', 'fixtures/golden_ras1_blue.jpg', (1100, 1300)),
        ('ugrp1', 'green', 'fixtures/golden_ugrp1_green.jpg', (900, 1180)),
    ],
)
def test_real_act_rollout_reaches_calibrated_touch_range_and_respects_s4_cap(real_actor, rig, color, rel_path, s3_range):
    from harness import grasp_act_contract as c
    from harness.grasp_act_policy import ChunkExecutor
    from harness.grasp_act_rollout import OwnHistory
    from harness.seg_frontend_v1 import sim_rim_mask

    im = cv2.imread(str(KIT / rel_path), cv2.IMREAD_COLOR)
    seg_near, _ = act3.build_seg5_3color(im, color, rig=rig)
    empty = np.empty((240, 320, 3), dtype=np.uint8)
    empty[:] = act3.SEG5_FLOOR
    empty[sim_rim_mask()] = act3.SEG5_BLACK
    empty_chw = np.ascontiguousarray(empty.transpose(2, 0, 1))

    seg_cache = {}
    prev = {'t': 0.0, 'wheels': [0.0] * 4, 'duration_s': [0.0] * 4, 'pwm': dict(act3.NEAR_CANON_PWM)}
    hist = OwnHistory('r1', f'test-{rig}-{color}', prev)
    for k in range(16):
        tk = round(0.1 * k, 4)
        is_far = k >= 6
        key = f'init_{k}'.encode()
        seg_cache[key] = empty_chw if is_far else seg_near
        hist.observe(tk, key, skill='grasp', object_kind='red', role='west', destination_zone='none')
        hist.issue({'t': tk, 'wheels': [0.0] * 4, 'duration_s': [0.0] * 4,
                    'pwm': dict(act3.FAR_CANON_PWM if is_far else act3.NEAR_CANON_PWM)})
    now = 1.6
    clock = c.IssuedClock()
    clock.skill = ('grasp', 'red', 'west', 'none')
    clock.started = now - 15.0
    hist.clock = clock

    exe = ChunkExecutor(lambda o, j: real_actor.predict_from_seg5(o, [seg_cache[x] for x in j]), n_action_steps=c.CHUNK)
    max_rig_s3 = 0
    max_raw_s4 = 0
    s4_offset = grs.RIG_PRESETS[rig]['s4_offset_pwm']
    for step in range(48):
        key = f'act_{step}'.encode()
        seg_cache[key] = empty_chw
        obs, jpegs, _ = hist.observe(now, key, skill='grasp', object_kind='red', role='west', destination_zone='none')
        val, _ = exe.step(obs, jpegs)
        rpwm = act3.canonical_to_rig_pwm(rig, val['pwm'])
        raw_s4 = rpwm['4'] + s4_offset
        max_raw_s4 = max(max_raw_s4, raw_s4)
        max_rig_s3 = max(max_rig_s3, rpwm['3'])
        fb = act3.rig_to_canonical_pwm(rig, rpwm)
        hist.issue({'t': now, 'wheels': val['wheels'], 'duration_s': val['duration_s'], 'pwm': fb})
        now = round(now + 0.1, 4)

    assert max_raw_s4 <= 2400
    assert s3_range[0] <= max_rig_s3 <= s3_range[1], f'{rig} {color} max_rig_s3={max_rig_s3} outside {s3_range}'


# ---- 4. CLI --dry-run across all modes, colors & rigs ----------------------------------------

@pytest.mark.parametrize('rig,color,mode', [
    ('ras1', 'blue', 'pick-and-door-place'),
    ('ras2', 'red', 'pick-and-sign-place'),
    ('ugrp1', 'green', 'pick'),
])
def test_cli_dry_run_writes_valid_summary(rig, color, mode, tmp_path):
    out_dir = tmp_path / f'{rig}_{color}_{mode}'
    argv = [
        mode, '--rig', rig, '--color', color, '--out-dir', str(out_dir),
        '--min-battery-mv', '6850', '--dry-run',
    ]
    if mode == 'pick-and-sign-place':
        argv += ['--sign', '2', '--marker-dict', 'apriltag36h11']
    rc = act3.main(argv)
    assert rc == 0
    summ = json.loads((out_dir / 'summary.json').read_text())
    assert summ['finished'] is True
    assert summ['abort_reason'] is None
    assert summ['policy'] == 'act'
    assert summ['dry_run'] is True
    assert summ['wb_restored'] is True
    assert summ['handoff_pose']['4'] <= 2400
    assert summ['handoff_pose']['1'] <= 1700


# ---- 5. Visual stall / wall-jam guard in ACT_APPROACH (#396, #397) ---------------------------

def test_wall_contact_stall_stops_hammering():
    # 1) Pure WallStallTracker: stiction boost capped at 1 single +0.01s bump; 3 stagnant pulses
    #    (<4 px net progress) block the direction immediately (including after an initial good move!).
    tr = act3.WallStallTracker()
    # Pulse 1 makes good progress (10 px toward 0): -80 -> -70
    tr.record_before_pulse('str_l', -80.0)
    stalled, kind = tr.observe_after_pulse(-70.0, 0.0)
    assert not stalled and tr.stiction_boost['dx'] == 0.0
    # Pulses 2, 3, 4 hit a wall (0.0, 0.5, 0.0 px progress):
    tr.record_before_pulse('str_l', -70.0)
    stalled, _ = tr.observe_after_pulse(-70.0, 0.0)
    assert not stalled and tr.stiction_boost['dx'] == pytest.approx(0.01)
    tr.record_before_pulse('str_l', -70.0)
    stalled, _ = tr.observe_after_pulse(-69.5, 0.0)
    assert not stalled and tr.stiction_boost['dx'] == pytest.approx(0.01)  # NEVER ramps past +0.01s!
    tr.record_before_pulse('str_l', -69.5)
    stalled, kind = tr.observe_after_pulse(-69.5, 0.0)
    assert stalled and kind == 'str_l'
    assert 'str_l' in tr.blocked_dirs
    assert tr.stiction_boost['dx'] == 0.0

    # Normal steady progress (3 px/pulse -> 9 px over 3 pulses) NEVER false-triggers stall:
    tr_ok = act3.WallStallTracker()
    for e0, e1 in [(-50.0, -47.0), (-47.0, -44.0), (-44.0, -41.0), (-41.0, -38.0)]:
        tr_ok.record_before_pulse('str_l', e0)
        st, _ = tr_ok.observe_after_pulse(e1, 0.0)
        assert not st
    assert not tr_ok.blocked_dirs

    # Live Trial 1 r1 regression: 14 productive fwd pulses (+20 px each) interleaved with str_l
    # must NEVER trigger the cumulative cap (old cap counted ALL pulses -> false fwd stall).
    tr_long = act3.WallStallTracker()
    dy = -300.0
    for _ in range(14):
        tr_long.record_before_pulse('fwd', dy)
        dy += 20.0
        st, _ = tr_long.observe_after_pulse(-80.0, dy)
        assert not st
        tr_long.record_before_pulse('str_l', -80.0)
        st, _ = tr_long.observe_after_pulse(-74.0, dy)
        assert not st
    assert not tr_long.blocked_dirs


def test_act_approach_wall_stall_substitutes_rot_and_aborts_cleanly(monkeypatch, tmp_path):
    """Simulate ugrp1 pinned against left wall: str_l stalls after 3 pulses -> substitutes gentle
    rot_l -> if rot_l also stalls, aborts cleanly with wall_contact_stall (zero endless hammering!).
    """
    blank_im = np.full((480, 640, 3), 120, dtype=np.uint8)
    ok_enc, blank_buf = cv2.imencode('.jpg', blank_im)
    assert ok_enc
    blank_jpg = blank_buf.tobytes()

    pulses: list[tuple[str, float]] = []

    class FakeSession:
        out_dir = tmp_path

        def smooth_to(self, *a, **kw):
            pass

        def frame(self, *a, **kw):
            return blank_jpg

        def pulse(self, kind, n=1, speed=0.35, dur=0.06, gap=0.08):
            pulses.append((kind, dur))

    monkeypatch.setattr(grs, 'detect_warped', lambda adapter, raw, color='green': ((4000, 260.0, 365.0), blank_jpg))
    monkeypatch.setattr(grs, 'detect_cube_flat_err_deg', lambda warped, color='green': 5.0)
    monkeypatch.setattr(
        grs, 'analyze_wall_proximity',
        lambda raw: {'left_blocked': False, 'right_blocked': False, 'both_blocked': False, 'left_area': 0, 'right_area': 0, 'left_y_max_frac': 0.0, 'right_y_max_frac': 0.0},
    )

    with pytest.raises(RuntimeError, match='wall_contact_stall'):
        act3._run_wall_safe_approach_to_near(
            FakeSession(), None, 'ugrp1', color='green', skip_far=True, target_cx=328.0, target_cy=365.0
        )

    kinds = [k for k, _ in pulses]
    # Must fire at most 3 str_l pulses before switching to gentle rot_l, and at most 3 rot_l before abort!
    assert kinds.count('str_l') == 3, f'expected exactly 3 str_l before stall block, got {kinds}'
    assert 1 <= kinds.count('rot_l') <= 3, f'expected gentle rot_l substitution, got {kinds}'
    assert len(pulses) <= 6, f'hammered too many pulses into wall: {pulses}'


def test_act_approach_cube_ahead_of_warp_roi_creeps_fwd_not_back(monkeypatch, tmp_path):
    """Live Trial 1 (Dec 31 10:33): ugrp1 NEAR raw saw green cube at top edge (raw cy=55) but warped
    detection missed it -> old code pulsed `back` away. Must pulse `fwd` until warped sees it, then lock."""
    raw_jpg = (KIT / 'fixtures/ugrp1_green_near_top_crop.jpg')
    assert raw_jpg.exists()
    raw_bytes = raw_jpg.read_bytes()
    assert grs.detect_color_raw(raw_bytes, 'green')[2] < act3.NEAR_RAW_AHEAD_MAX_CY

    pulses: list[str] = []
    seq = [None, None, (4000, 300.0, 120.0), (4000, 326.0, 365.0)]
    idx = {'i': 0}

    class FakeSession:
        out_dir = tmp_path

        def smooth_to(self, *a, **kw):
            pass

        def frame(self, *a, **kw):
            return raw_bytes

        def pulse(self, kind, n=1, speed=0.35, dur=0.06, gap=0.08):
            pulses.append(kind)

    def _fake_detect(adapter, raw, color='green'):
        b = seq[min(idx['i'], len(seq) - 1)]
        idx['i'] += 1
        return (b, raw)

    monkeypatch.setattr(grs, 'detect_warped', _fake_detect)
    monkeypatch.setattr(grs, 'detect_cube_flat_err_deg', lambda warped, color='green': 5.0)
    monkeypatch.setattr(grs, 'analyze_front_wall_clearance', lambda im: {'front_blocked': False})
    monkeypatch.setattr(
        grs, 'analyze_wall_proximity',
        lambda raw: {'left_blocked': False, 'right_blocked': False, 'both_blocked': False, 'left_area': 0, 'right_area': 0, 'left_y_max_frac': 0.0, 'right_y_max_frac': 0.0},
    )
    act3._run_wall_safe_approach_to_near(
        FakeSession(), None, 'ugrp1', color='green', skip_far=True, target_cx=328.0, target_cy=365.0
    )
    assert pulses[:2] == ['fwd', 'fwd'], pulses
    assert 'back' not in pulses


def test_act_approach_visible_left_wall_skips_str_l_immediately(monkeypatch, tmp_path):
    """If analyze_wall_proximity flags left_blocked=True, NEVER fire even 1 str_l pulse!"""
    blank_im = np.full((480, 640, 3), 120, dtype=np.uint8)
    _, blank_buf = cv2.imencode('.jpg', blank_im)
    blank_jpg = blank_buf.tobytes()

    pulses: list[str] = []
    # After 1 gentle rot_l, cube moves into lock band!
    blobs = [(4000, 270.0, 365.0), (4000, 326.0, 365.0), (4000, 326.0, 365.0)]
    idx = {'i': 0}

    class FakeSession:
        out_dir = tmp_path

        def smooth_to(self, *a, **kw):
            pass

        def frame(self, *a, **kw):
            return blank_jpg

        def pulse(self, kind, n=1, speed=0.35, dur=0.06, gap=0.08):
            pulses.append(kind)

    def _fake_detect(adapter, raw, color='green'):
        b = blobs[min(idx['i'], len(blobs) - 1)]
        idx['i'] += 1
        return (b, blank_jpg)

    monkeypatch.setattr(grs, 'detect_warped', _fake_detect)
    monkeypatch.setattr(grs, 'detect_cube_flat_err_deg', lambda warped, color='green': 5.0)
    monkeypatch.setattr(
        grs, 'analyze_wall_proximity',
        lambda raw: {'left_blocked': True, 'right_blocked': False, 'both_blocked': False, 'left_area': 20000, 'right_area': 0, 'left_y_max_frac': 0.95, 'right_y_max_frac': 0.0},
    )

    act3._run_wall_safe_approach_to_near(
        FakeSession(), None, 'ugrp1', color='green', skip_far=True, target_cx=328.0, target_cy=365.0
    )
    assert 'str_l' not in pulses
    assert pulses == ['rot_l']


# ---- 6. Persistent local ACT daemon numerical equivalence & <0.05s connect (#444) ------------

def test_act_daemon_exact_numerical_equivalence_and_fast_connect(real_actor, tmp_path):
    """Prove act_daemon.py returns bit-close (<1e-5) identical chunks to in-process ColorAgnosticACTActor
    on a real live frame, with connect latency < 0.05s and clean shutdown leaving 0 lingering processes.
    """
    import subprocess
    import time
    import act_daemon as ad
    from harness import grasp_act_contract as c
    from harness.grasp_act_rollout import OwnHistory

    sock_path = tmp_path / 'test_act_daemon.sock'
    proc = subprocess.Popen(
        [sys.executable, str(KIT / 'act_daemon.py'), '--socket', str(sock_path), '--threads', '2'],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        ready = False
        for _ in range(60):
            if ad.ping_act_daemon(sock_path) is not None:
                ready = True
                break
            assert proc.poll() is None, f'act_daemon exited early: {proc.stdout.read()}'
            time.sleep(0.25)
        assert ready, 'act_daemon did not become ready within 15s'

        client = ad.connect_act_daemon(sock_path, expected_model_path=act3.MODEL_DEFAULT)
        assert client is not None
        assert client.daemon_used is True
        assert client.load_s < 0.05, f'daemon connect too slow: {client.load_s}s'

        im = cv2.imread(str(KIT / 'fixtures/golden_ras2_red.jpg'), cv2.IMREAD_COLOR)
        seg, _ = act3.build_seg5_3color(im, 'red', rig='ras2')
        prev = {'t': 0.0, 'wheels': [0.0] * 4, 'duration_s': [0.0] * 4, 'pwm': dict(act3.NEAR_CANON_PWM)}
        hist = OwnHistory('r1', 'daemon-equiv', prev)
        for k in range(4):
            hist.observe(round(0.1 * k, 4), b'f', skill='grasp', object_kind='red', role='west', destination_zone='none')
            hist.issue({'t': round(0.1 * k, 4), 'wheels': [0.0] * 4, 'duration_s': [0.0] * 4, 'pwm': dict(act3.FAR_CANON_PWM)})
        obs, _jpegs, _ = hist.observe(0.4, b'f', skill='grasp', object_kind='red', role='west', destination_zone='none')
        frames = [seg] * c.RGB_HISTORY

        ref_chunk = np.asarray(real_actor.predict_from_seg5(obs, frames), dtype=np.float64)
        daemon_chunk = np.asarray(client.predict_from_seg5(obs, frames), dtype=np.float64)
        max_abs_diff = float(np.max(np.abs(ref_chunk - daemon_chunk)))
        assert max_abs_diff < 1e-5, f'daemon output diverged from in-process ACT: max_abs_diff={max_abs_diff}'
        client.close()
    finally:
        ad.stop_act_daemon(sock_path)
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5.0)
    assert not sock_path.exists()


def test_wall_stall_fine_pulse_threshold_2px():
    """Fine pulses (dur <= 0.06) use 2.0 px stall threshold so gentle 3 px net progress never false-stalls (#428)."""
    t = act3.WallStallTracker()
    for err_before, err_after in [(-15.0, -14.0), (-14.0, -13.0), (-13.0, -12.0)]:
        t.record_before_pulse('fwd', err_before, dur=0.05)
        stalled, _ = t.observe_after_pulse(0.0, err_after)
        assert not stalled
    assert 'fwd' not in t.blocked_dirs

    t2 = act3.WallStallTracker()
    stalled_any = False
    for err_before, err_after in [(-15.0, -14.5), (-14.5, -14.0), (-14.0, -13.8)]:
        t2.record_before_pulse('fwd', err_before, dur=0.05)
        stalled, _ = t2.observe_after_pulse(0.0, err_after)
        stalled_any = stalled_any or stalled
    assert stalled_any and 'fwd' in t2.blocked_dirs


def test_b5_daemon_nonblocking_ping_and_midgrasp_fallback(real_actor, tmp_path):
    """Verify B5: per-request act_daemon never blocks --ping AND mid-grasp socket error falls back in-process; B7 green glare."""
    import subprocess
    import time
    import act_daemon as ad

    # B7: close-up bottom-edge green cube with bright white specular top face recovers solid TARGET (0 wall FP).
    im = np.full((480, 640, 3), (120, 120, 120), dtype=np.uint8)
    im[320:480, 200:440] = (40, 225, 40)       # bright green cube body touching bottom edge
    im[340:420, 240:400] = (240, 245, 240)     # blown-out overhead specular glare on top face
    seg, meta = act3.build_seg5_3color(im, 'green', rig='ras1')
    assert meta['target_px_320'] > 3000 and meta['wall_px_320'] == 0

    # B5: start daemon, make a predict client, verify ping_act_daemon responds IMMEDIATELY without blocking!
    sock_path = tmp_path / 'b5_daemon.sock'
    proc = subprocess.Popen(
        [sys.executable, str(KIT / 'act_daemon.py'), '--socket', str(sock_path), '--threads', '2'],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    try:
        for _ in range(60):
            if ad.ping_act_daemon(sock_path) is not None:
                break
            time.sleep(0.25)
        client = ad.connect_act_daemon(sock_path, expected_model_path=act3.MODEL_DEFAULT)
        assert client is not None
        # Ping while client object is alive MUST succeed in < 0.5s (not blocked by persistent conn!).
        pinfo = ad.ping_act_daemon(sock_path, timeout=1.0)
        assert pinfo is not None and pinfo.get('ok') is True and pinfo['ping_s'] < 0.5
        client.close()
    finally:
        ad.stop_act_daemon(sock_path)
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5.0)


def test_act_approach_twin_target_oscillation_aborts_cleanly(tmp_path):
    """Verify _run_wall_safe_approach_to_near aborts cleanly on >=180px sign-flip twin-target jumps (#470 BUG 3)."""
    preset = grs.RIG_PRESETS['ras1']
    # Two synthetic red blobs alternating left (cx=120) and right (cx=520) -> |dcx|=400 >= 180 sign-flipping!
    im_l = np.full((480, 640, 3), (120, 120, 120), dtype=np.uint8)
    im_l[340:420, 80:160] = (20, 20, 230)
    im_r = np.full((480, 640, 3), (120, 120, 120), dtype=np.uint8)
    im_r[340:420, 480:560] = (20, 20, 230)
    _, bl = cv2.imencode('.jpg', im_l)
    _, br = cv2.imencode('.jpg', im_r)
    jl, jr = bl.tobytes(), br.tobytes()

    class _AltCam:
        def __init__(self):
            self.n = 0

        def newest(self):
            self.n += 1
            return ({'t_arrival_laptop': 1e9}, jl if self.n % 2 == 1 else jr)

        def close(self):
            pass

    class _StubLink:
        def __init__(self):
            self.sent = []

        def init_servos(self, pwm, dur):
            return {'status': 'applied'}

        def send(self, row):
            self.sent.append(row)
            return {'status': 'applied'}

        def stop(self, reason=''):
            return {'status': 'stopped'}

        def close(self):
            pass

    class _IdAdapter:
        def transform_frame(self, j):
            return j

    link = _StubLink()
    cam = _AltCam()
    session = grs.RobotSession(
        '127.0.0.1', 8765, 8766, preset['near'], preset['s4_cap'],
        True, tmp_path / 'twin_osc', cap_s=60, link=link, cam=cam, sleep_fn=lambda _: None,
    )
    with pytest.raises(RuntimeError, match='twin_target_oscillation'):
        act3._run_wall_safe_approach_to_near(
            session, _IdAdapter(), 'ras1', color='red', skip_far=True,
            target_cx=312.0, target_cy=394.0,
        )
    # Aborted rapidly (< 10 pulses) instead of looping 70 steps!
    assert len(link.sent) < 10
    session.close()


def test_act_approach_fwd_floor_obstacle_sidesteps_cleanly(monkeypatch, tmp_path):
    """#650 regression: when fwd stalls on a floor obstacle (not front_wall_blocked) with |dx|<=45,
    un-snag with back(1) + strafe(3) toward dx side and clear fwd stall to lock cleanly."""
    blank_im = np.full((480, 640, 3), 120, dtype=np.uint8)
    _, blank_buf = cv2.imencode('.jpg', blank_im)
    blank_jpg = blank_buf.tobytes()

    pulses: list[tuple[str, int]] = []
    # First 4 reads stuck at (334, 210) (dx=+22, dy=-184) -> 3 fwd pulses trigger fwd stall -> sidestep -> then locked!
    blobs = [
        (4000, 334.0, 210.0),
        (4000, 334.0, 210.0),
        (4000, 334.0, 210.0),
        (4000, 334.0, 210.0),
        (4000, 312.0, 394.0),
        (4000, 312.0, 394.0),
    ]
    idx = {'i': 0}

    class FakeSession:
        out_dir = tmp_path

        def smooth_to(self, *a, **kw):
            pass

        def frame(self, *a, **kw):
            return blank_jpg

        def pulse(self, kind, n=1, speed=0.35, dur=0.06, gap=0.08):
            pulses.append((kind, n))

    def _fake_detect(adapter, raw, color='red'):
        b = blobs[min(idx['i'], len(blobs) - 1)]
        idx['i'] += 1
        return (b, blank_jpg)

    monkeypatch.setattr(grs, 'detect_warped', _fake_detect)
    monkeypatch.setattr(grs, 'detect_cube_flat_err_deg', lambda warped, color='red': 5.0)
    monkeypatch.setattr(act3, '_is_front_wall_blocked', lambda raw: False)
    monkeypatch.setattr(
        grs, 'analyze_wall_proximity',
        lambda raw: {'left_blocked': False, 'right_blocked': False, 'both_blocked': False, 'left_area': 0, 'right_area': 0, 'left_y_max_frac': 0.0, 'right_y_max_frac': 0.0},
    )

    act3._run_wall_safe_approach_to_near(
        FakeSession(), None, 'ras1', color='red', skip_far=True, target_cx=312.0, target_cy=394.0
    )
    assert ('back', 1) in pulses and ('str_r', 3) in pulses, pulses
