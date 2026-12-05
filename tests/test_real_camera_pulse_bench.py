"""Offline checks of scripts/real_camera_pulse_bench.py on the synthetic rig (real_robot/bench_sim.py).

No robot, no camera, no network. The rig renders a 30 mm cube through the same fisheye ground-projection model
the bench inverts, so these tests check the bookkeeping of the measurement chain (JPEG, red mask, lower
envelope, rigid solve, plan, drift/reset guard, resume), not the real camera calibration. Tolerances are set
from the errors observed on the rig and each comment says where the number comes from.
"""
from __future__ import annotations

import csv
import importlib.util
import json
import math
import re
import sys
from pathlib import Path

import numpy as np
import pytest

cv2 = pytest.importorskip('cv2')

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_spec = importlib.util.spec_from_file_location('real_camera_pulse_bench', ROOT / 'scripts' / 'real_camera_pulse_bench.py')
bench_mod = importlib.util.module_from_spec(_spec)
sys.modules['real_camera_pulse_bench'] = bench_mod  # dataclasses look the module up by name
_spec.loader.exec_module(bench_mod)

from real_robot.bench_sim import RigParams, make_rig  # noqa: E402

CALIBRATION = ROOT / 'configs' / 'real_robot' / 'ugrp1.json'
# Observed on the rig (JPEG quality 70 like the real camera source) over 60 pulses (drive, strafe, rotate,
# 0.03-0.10 s, noiseless): max |error| rx 0.48 mm, ry 3.74 mm, yaw 0.0135 rad. ry = 0.26 m (cube range) x yaw error
# plus the along-edge position of the middle of the trimmed envelope, which moves a few mm when the cube turns.
# Bounds are about 2x (rx), 1.6x (ry) and 1.5x (yaw) the observed maxima, so a different OpenCV JPEG decoder
# cannot trip them, while a sign error, a missing trim or a wrong posture is far outside (see the mutation checks in the PR).
TOL_RX_MM, TOL_RY_MM, TOL_YAW_RAD = 1.0, 6.0, 0.02


@pytest.fixture(autouse=True)
def stock_camera_model():
    """main() swaps ground_projection's K and pitch per robot; give every test the ugrp1 model it was written for."""
    bench_mod.set_camera_model(bench_mod.PITCH_OFFSET_DEG, None, None, {})
    yield
    bench_mod.set_camera_model(bench_mod.PITCH_OFFSET_DEG, None, None, {})


@pytest.fixture(scope='module')
def calibrations():
    return bench_mod.make_calibrations(CALIBRATION)


class Env:
    def __init__(self, tmp_path, calibrations, *, params=RigParams(), noise_px=0.0, resume=False, ask=None, say=None, name='out'):
        self.rig = make_rig(calibrations['exec'], bench_mod.gp, params=params, noise_px=noise_px, seed=5)
        self.runner = bench_mod.PulseRunner(self.rig.board, calibrations, self.rig.clock, lambda *_: None)
        self.said = []
        self.asked = []

        def default_ask(prompt):
            self.asked.append(prompt)
            return self.rig.reset_to_home()

        self.bench = bench_mod.Bench(self.runner, self.rig.camera, cv2, tmp_path / name, self.rig.clock, voltage=self.rig.voltage,
                                     ask=ask(self) if ask else default_ask, say=say or self.said.append, resume=resume)

    def rows(self):
        return list(csv.DictReader(self.bench.csv_path.open()))


def plan_of(reps=1, durations=(0.06, 0.10), sets=('exec',), motions=('drive', 'strafe', 'rotate'), nulls=0, anchor=False, seed=1):
    return bench_mod.build_plan(seed, reps, durations=durations, speed_sets=sets, motions=motions, nulls=nulls, anchor=anchor)


# --- plan -----------------------------------------------------------------------------------------

def test_default_plan_is_the_requested_matrix_and_is_deterministic():
    plan = bench_mod.build_plan()
    assert plan == bench_mod.build_plan()
    assert plan != bench_mod.build_plan(seed=1)
    pairs = [c for c in plan if c.kind == 'pair']
    # 2 speed sets x 3 motions x 4 pulse lengths x 5 reps, each pair = one pulse each way
    assert len(pairs) == 2 * 3 * 4 * 5 and {c.pulse_s for c in pairs} == {0.03, 0.04, 0.06, 0.10}
    assert sum(c.kind == 'null' for c in plan) == bench_mod.NULL_TRIALS
    assert [c.kind for c in plan[:6]] == ['anchor'] * 6  # the T03 reproduction check comes first
    est = bench_mod.estimate_time(plan)
    assert est['pulses'] == 2 * (len(pairs) + 6) == 252
    assert 0 < est['total_min'] < 45  # the 45 min robot-time budget of the task


def test_every_rep_round_holds_each_pulse_length_once_and_both_directions_occur():
    plan = bench_mod.build_plan()
    by_block = {}
    for c in plan:
        if c.kind == 'pair':
            by_block.setdefault((c.block, c.rep), []).append(c.pulse_s)
    assert len(by_block) == 2 * 3 * 5
    assert all(sorted(v) == [0.03, 0.04, 0.06, 0.10] for v in by_block.values())
    firsts = [c.first_sign for c in plan if c.kind == 'pair']
    assert 0.3 < np.mean([f > 0 for f in firsts]) < 0.7  # random first direction, not always the same
    # block order is shuffled: not the declaration order exec-drive, exec-strafe, ...
    order = []
    for c in plan:
        if c.kind == 'pair' and (not order or order[-1] != c.block):
            order.append(c.block)
    assert len(order) == len(set(order)) == 6


def test_cell_keys_are_unique_including_nulls():
    plan = bench_mod.build_plan()
    keys = [c.key for c in plan]
    assert len(keys) == len(set(keys))


# --- measurement chain on the rig -----------------------------------------------------------------

def _pose_observation(rig, pose):
    rig.pose[:] = pose
    return bench_mod.observe_cube(rig.camera, cv2, (242.0, 252.0))


def test_rigid_solve_recovers_known_motions_and_legacy_yaw_shows_the_parallax(tmp_path, calibrations):
    env = Env(tmp_path, calibrations)
    rig = env.rig
    o0 = _pose_observation(rig, (0, 0, 0))
    assert env.bench.valid(o0) and env.bench.square_problem(o0) is None
    # forward 20 mm, left 15 mm, pure rotation 0.134 rad (the T03 rotation pulse) and -0.05 rad
    cases = {'forward': ((0.020, 0, 0), (20.0, 0.0, 0.0)), 'left': ((0, 0.015, 0), (0.0, 15.0, 0.0)),
             'rotate': ((0, 0, 0.134), (0.0, 0.0, 0.134)), 'rotate-right': ((0, 0, -0.05), (0.0, 0.0, -0.05))}
    for name, (pose, (rx, ry, yaw)) in cases.items():
        o1 = _pose_observation(rig, pose)
        got = bench_mod.rigid_motion(o0['edge'], o1['edge'])
        assert abs(got[0] * 1000 - rx) < TOL_RX_MM, name
        assert abs(got[1] * 1000 - ry) < TOL_RY_MM, name
        assert abs(got[2] - yaw) < TOL_YAW_RAD, name
        if name == 'rotate':
            # T03 reported 0.242 rad for this same 0.134 rad rotation: the centroid bearing seen from the camera,
            # 0.12 m ahead of the rotation axis, is inflated by parallax. The rig reproduces it with the same projection model.
            _, _, legacy_yaw = bench_mod.legacy_delta(o0, o1)
            assert legacy_yaw > 1.5 * yaw, legacy_yaw
            assert abs(legacy_yaw - 0.242) < 0.03, legacy_yaw  # observed 0.239


def test_squareness_guard_rejects_a_cube_turned_25_degrees(tmp_path, calibrations):
    """The T03 start frame shows the cube turned about 25 deg: a V-shaped envelope, tilt 0.28 rad on the real frame."""
    env = Env(tmp_path, calibrations)
    ok = _pose_observation(env.rig, (0, 0, 0))
    assert env.bench.square_problem(ok) is None
    env.rig.cube_yaw = 0.45
    turned = _pose_observation(env.rig, (0, 0, 0))
    assert 'turn' in env.bench.square_problem(turned)
    env.rig.cube_yaw = 0.10  # about 6 deg: still usable (the side face stays inside the trimmed ends)
    assert env.bench.square_problem(_pose_observation(env.rig, (0, 0, 0))) is None


def test_full_run_matches_the_rig_truth_for_every_pulse(tmp_path, calibrations):
    env = Env(tmp_path, calibrations)
    plan = plan_of(reps=1, durations=(0.03, 0.06, 0.10), nulls=2, anchor=True)
    assert env.bench.run(plan) == 'done'
    rows = env.rows()
    moving = [r for r in rows if r['kind'] != 'null']
    assert len(moving) == len(env.rig.truth) == 2 * (len(plan) - 2)
    worst = {'rx': 0.0, 'ry': 0.0, 'yaw': 0.0}
    for r, t in zip(moving, env.rig.truth):
        assert r['obs_ok'] == 'True', r['reason']
        worst['rx'] = max(worst['rx'], abs(float(r['rx_mm']) - t['rx_mm']))
        worst['ry'] = max(worst['ry'], abs(float(r['ry_mm']) - t['ry_mm']))
        worst['yaw'] = max(worst['yaw'], abs(float(r['ryaw_rad']) - t['ryaw_rad']))
    assert worst['rx'] < TOL_RX_MM and worst['ry'] < TOL_RY_MM and worst['yaw'] < TOL_YAW_RAD, worst
    # a noiseless, static scene must read exactly zero motion (the null floor of the measurement chain itself)
    for r in rows:
        if r['kind'] == 'null':
            assert float(r['rx_mm']) == float(r['ry_mm']) == float(r['ryaw_rad']) == 0.0


def test_null_trials_show_the_camera_noise_floor(tmp_path, calibrations):
    env = Env(tmp_path, calibrations, noise_px=0.4)  # 0.4 px of whole-frame jitter between looks
    plan = plan_of(reps=1, durations=(0.10,), motions=('drive',), nulls=6)
    env.bench.run(plan)
    nulls = [r for r in env.rows() if r['kind'] == 'null']
    assert len(nulls) == 6 and all(r['obs_ok'] == 'True' for r in nulls)
    rx = np.array([float(r['rx_mm']) for r in nulls])
    assert 0.0 < np.abs(rx).max() < 2.0  # 0.4 px is 0.2 mm radially at 0.26 m; the bound is 10x that


def test_anchor_block_reproduces_the_t03_forward_step_on_the_rig(tmp_path, calibrations):
    env = Env(tmp_path, calibrations)
    env.bench.run(plan_of(reps=1, durations=(0.10,), motions=('drive',), anchor=True)[:3])
    rows = [r for r in env.rows() if r['kind'] == 'anchor']
    assert len(rows) == 6
    forward = [r for r in rows if r['direction'] == 'forward']
    assert forward and all(set(map(abs, json.loads(r['board_speeds']))) == {35} for r in forward)
    # the rig's forward gain is set so that speed 35 for 0.10 s gives the T03 15.3 mm; the rigid solve sees 15.3 +- 1
    assert all(abs(float(r['rx_mm']) - 15.3) < TOL_RX_MM for r in forward), [r['rx_mm'] for r in forward]
    summary = bench_mod.summarize(env.bench.csv_path)
    assert {s['speed_set'] for s in summary} == {'uni35'}
    report = bench_mod.anchor_report(env.bench.csv_path)
    assert [r['speed_set'] for r in report] == ['uni35'] and report[0]['n'] == 3 and report[0]['t03_mm'] == 15.3
    assert abs(report[0]['rx_mm_median'] - 15.3) < TOL_RX_MM
    assert report[0]['dx_over_rx'] == pytest.approx(report[0]['dx_mm_median'] / report[0]['rx_mm_median'])
    assert 'dx_mm_median' in summary[0]  # the T03 proxy column is summarised next to the rigid one


def test_pulses_use_the_executor_with_unscaled_per_wheel_times(tmp_path, calibrations):
    env = Env(tmp_path, calibrations)
    plan = plan_of(reps=1, durations=(0.03, 0.10), sets=('exec', 'uni40'), motions=('drive',))
    env.bench.run(plan)
    rows = [r for r in env.rows() if r['kind'] == 'pair']
    assert {r['speed_set'] for r in rows} == {'exec', 'uni40'}
    for r in rows:
        speeds = sorted(abs(s) for s in json.loads(r['board_speeds']))
        assert speeds == ([40] * 4 if r['speed_set'] == 'uni40' else [35, 36, 38, 39])  # ugrp1 wheel map at value 0.35
        on = json.loads(r['eff_on_s'])
        # pulse_scale is 1: the on-time is the commanded time (plus the 5 ms pacing between the four stop writes)
        assert all(0.0 <= t - float(r['pulse_s']) <= 0.02 for t in on), (r['pulse_s'], on)


def test_csv_keeps_the_t03_columns_first(tmp_path, calibrations):
    t03 = ['trial', 'split', 'direction', 'wheel_values', 'pulse_s', 'dx_mm', 'dy_mm', 'dyaw_rad', 'stop_mm', 'voltage_v',
           'floor', 'load_kg', 'reason', 'board_speed', 't_on', 't_off', 'measured_pulse_s', 'mode', 'check']
    assert bench_mod.CSV_FIELDS[:len(t03)] == t03


# --- guards -----------------------------------------------------------------------------------------

def test_drift_guard_stops_and_asks_for_a_reset_instead_of_driving_back(tmp_path, calibrations):
    env = Env(tmp_path, calibrations)
    original = env.rig._apply_pulse

    def drifting(acc):  # every pulse also creeps 4 mm forward, whatever its direction: pairs do not cancel
        original(acc)
        env.rig.pose[0] += 0.004

    env.rig._apply_pulse = drifting
    plan = plan_of(reps=2, durations=(0.03, 0.04), motions=('drive',))
    assert env.bench.run(plan) == 'done'
    assert env.bench.resets >= 1 and len(env.asked) == env.bench.resets
    assert any('RESET NEEDED' in s and 'cube moved' in s for s in env.said)
    rows = env.rows()
    assert max(abs(float(r['drift_x_mm'])) for r in rows if r['obs_ok'] == 'True') < bench_mod.DRIFT_LIMIT_MM + 8.0
    # the reset message is the only recovery: the script never wrote a motor command on its own to recentre
    assert env.runner.seq == 2 * len(plan)


def test_start_asks_to_square_a_turned_cube_before_any_pulse(tmp_path, calibrations):
    def ask_factory(env):
        def ask(_prompt):
            env.asked.append(_prompt)
            env.rig.cube_yaw = 0.0  # the user turns the cube
            return env.rig.reset_to_home()
        return ask

    env = Env(tmp_path, calibrations, ask=ask_factory)
    env.rig.cube_yaw = 0.45
    assert env.bench.run(plan_of(reps=1, durations=(0.10,), motions=('drive',))) == 'done'
    assert env.bench.resets == 1 and any('turn' in s for s in env.said)
    assert env.runner.seq == 2  # the first pulse came after the reset


def test_lost_cube_gives_a_reason_and_recovers_after_a_reset(tmp_path, calibrations):
    def ask_factory(env):
        def ask(_prompt):
            env.asked.append(_prompt)
            env.bench.cam = env.rig  # cube back in view
            return env.rig.reset_to_home()
        return ask

    env = Env(tmp_path, calibrations, ask=ask_factory)

    class Blank:
        def grab(self, timeout_s=2.0):
            return 0.0, cv2.imencode('.jpg', np.full((480, 640, 3), 200, np.uint8))[1].tobytes(), 640, 480

    grabs = {'n': 0}
    real_look = env.bench.look

    def look():
        grabs['n'] += 1
        if grabs['n'] == 4:  # the look after the first pulse of the second cell sees an empty desk
            env.bench.cam = Blank()
        return real_look()

    env.bench.look = look
    env.bench.run(plan_of(reps=1, durations=(0.04, 0.06, 0.10), motions=('drive',)))
    rows = env.rows()
    bad = [r for r in rows if r['obs_ok'] != 'True']
    assert bad and all(r['reason'] and not r['reason'].startswith('ok') for r in bad)
    assert all(r['rx_mm'] == '' for r in bad)
    assert env.bench.resets >= 1  # an unmeasurable cube is a reset, never a guess
    assert rows[-1]['obs_ok'] == 'True'


def test_resume_does_not_repeat_finished_cells_and_nulls_have_their_own_keys(tmp_path, calibrations):
    plan = plan_of(reps=1, durations=(0.06, 0.10), motions=('drive', 'strafe'), nulls=3, anchor=False)
    first = Env(tmp_path, calibrations, name='res')
    first.bench.run(plan[:5])
    done_rows = first.rows()
    second = Env(tmp_path, calibrations, name='res', resume=True)
    second.bench.run(plan)
    rows = second.rows()
    keys = [r['cell_key'] for r in rows]
    assert len(keys) == len(set(keys)), 'a cell was measured twice'
    expected = sum(1 if c.kind == 'null' else 2 for c in plan)
    assert len(rows) == expected
    assert [r['cell_key'] for r in rows[:len(done_rows)]] == [r['cell_key'] for r in done_rows]
    assert [r['trial'] for r in rows] == [str(i) for i in range(1, expected + 1)]


def test_battery_stop_halts_before_the_next_pulse(tmp_path, calibrations):
    env = Env(tmp_path, calibrations)
    env.bench.voltage = lambda: 7200  # below MIN_VOLTAGE_V
    assert env.bench.run(plan_of(reps=1, durations=(0.10,), motions=('drive',))) == 'battery'
    assert env.runner.seq == 0 and any('BATTERY' in s for s in env.said)


def test_estimate_matches_the_simulated_clock_of_a_run(tmp_path, calibrations):
    env = Env(tmp_path, calibrations)
    plan = plan_of(reps=1, durations=(0.03, 0.06, 0.10), nulls=2)
    t0 = env.rig.clock.t
    env.bench.run(plan)
    elapsed = env.rig.clock.t - t0
    est = bench_mod.estimate_time(plan, observe_s=5 / 30 + 0.01, setup_s=0.0, resets=0)
    # the 1.0 s of the 'hands away' wait and the servo init (0.9 s) are not part of the per-cell estimate
    assert est['motion_s'] * 0.85 < elapsed < est['motion_s'] * 1.15 + 3.0, (elapsed, est['motion_s'])


def test_unreadable_voltage_is_announced_once_and_recorded_empty(tmp_path, calibrations):
    env = Env(tmp_path, calibrations)
    env.bench.voltage = lambda: None
    assert env.bench.run(plan_of(reps=1, durations=(0.06, 0.10), motions=('drive',))) == 'done'
    warnings = [s for s in env.said if 'WARNING' in s and 'auto-stop is OFF' in s]
    assert len(warnings) == 1
    assert all(r['voltage_v'] == '' for r in env.rows())


def test_battery_mv_reads_the_stm32_register_like_t03(monkeypatch):
    import types

    class Msg(list):
        pass

    fake = types.ModuleType('smbus2')
    fake.i2c_msg = types.SimpleNamespace(write=lambda addr, data: Msg(data), read=lambda addr, n: Msg([0] * n))

    class Bus:
        def __init__(self, mv):
            self.mv, self.calls = mv, []

        def i2c_rdwr(self, msg):
            self.calls.append(list(msg))
            if len(msg) == 2:
                msg[:] = [self.mv & 0xFF, self.mv >> 8]

    monkeypatch.setitem(sys.modules, 'smbus2', fake)
    board = types.SimpleNamespace(bus=Bus(7480))
    assert bench_mod.battery_mv(board) == 7480
    assert board.bus.calls[0] == [0x00]  # register select first, as in T03 read_mv
    assert bench_mod.battery_mv(types.SimpleNamespace(bus=Bus(3000))) is None  # outside 4.5-9.5 V: not a battery reading
    assert bench_mod.battery_mv(object()) is None  # fake board: no bus


# --- CLI ----------------------------------------------------------------------------------------------

def test_cli_refuses_the_real_robot_without_the_hardware_flag(tmp_path, monkeypatch, capsys):
    import real_robot.boards as boards

    def boom(*a, **k):
        raise AssertionError('the real board must not be opened')

    monkeypatch.setattr(boards, 'I2CBoard', boom)
    with pytest.raises(SystemExit) as stop:
        bench_mod.main(['run', '--out', str(tmp_path / 'x')])
    assert stop.value.code == 2
    assert '--hardware' in capsys.readouterr().err


def test_cli_plan_prints_counts_and_writes_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert bench_mod.main(['plan']) == 0
    out = capsys.readouterr().out
    assert 'pairs 126, pulses 252, nulls 10' in out and 'estimated' in out
    assert list(tmp_path.iterdir()) == []


def test_cli_dry_run_end_to_end(tmp_path, capsys):
    code = bench_mod.main(['dry-run', '--out', str(tmp_path / 'dry'), '--reps', '1', '--sets', 'exec'])
    assert code == 0
    rows = list(csv.DictReader((tmp_path / 'dry' / 'bench_short_pulse.csv').open()))
    assert rows and all(r['obs_ok'] == 'True' for r in rows if r['kind'] != 'null')
    raw = [json.loads(line) for line in (tmp_path / 'dry' / 'raw_observations.jsonl').read_text().splitlines()]
    assert len(raw) == len(rows) and 'contour' in raw[0]['o0']  # contours are kept: a recalibration needs no new run
    assert 'status done' in capsys.readouterr().out


def test_hardware_branch_wiring_with_a_fake_board_and_camera(tmp_path, monkeypatch, capsys, calibrations):
    """`run --hardware` builds I2CBoard and OpenCVSource, reads the battery from board.bus, and closes both."""
    import real_robot.boards as boards
    import real_robot.camera as camera

    rig = make_rig(calibrations['exec'], bench_mod.gp, seed=5)
    closed = []
    rig.board.close = lambda: closed.append('board')
    rig.camera.close = lambda: closed.append('camera')
    monkeypatch.setattr(boards, 'I2CBoard', lambda *a, **k: rig.board)
    monkeypatch.setattr(camera, 'OpenCVSource', lambda *a, **k: rig.camera)
    monkeypatch.setattr(bench_mod, 'Clock', lambda: rig.clock)
    monkeypatch.setattr('builtins.input', lambda _prompt='': rig.reset_to_home())
    small = plan_of(reps=1, durations=(0.06, 0.10), motions=('drive',), anchor=True)[:5]  # built before the patch
    monkeypatch.setattr(bench_mod, 'build_plan', lambda *a, **k: small)
    code = bench_mod.main(['run', '--hardware', '--out', str(tmp_path / 'hw'), '--sets', 'exec'])
    out = capsys.readouterr().out
    assert code == 0 and 'status done' in out
    assert closed == ['board', 'camera']
    assert 'auto-stop is OFF' in out  # a FakeBoard has no .bus: the missing battery reading is not silent
    motor_writes = [w for w in rig.board.writes if w[0] == 'motor']
    assert [w[2] for w in motor_writes[-4:]] == [0, 0, 0, 0]  # every exit leaves all four motors at 0
    assert (tmp_path / 'hw' / 'bench_short_pulse.csv').exists()


# --- ras2 (second robot: per-robot camera model, executor speeds, anchors, look mode) ---------------------------

RAS2_CALIBRATION = ROOT / 'configs' / 'real_robot' / 'ras2.json'
# ras2, far posture: 1 px of edge row is 1.8 mm forward, so the edge tilt is coarse (rig on the parquet colours: yaw error up to 0.035 rad
# even with no noise, 0.012 on the white-desk colours) and ry carries the 385 mm range times that. rx stays within TOL_RX_MM.
TOL_RY_RAS2_MM, TOL_YAW_RAS2_RAD = 16.0, 0.04


def ras2_rig(seed=5, cube_front_m=None):
    cals = bench_mod.make_calibrations(RAS2_CALIBRATION)
    pitch, focal, entry = bench_mod.resolve_camera('ras2')
    bench_mod.set_camera_model(pitch, focal, entry['posture'], entry['mask'])
    rig = make_rig(cals['exec'], bench_mod.gp, params=RigParams(**entry['rig']), pitch_offset_deg=pitch, seed=seed,
                   posture=bench_mod.POSE_BENCH, cube_home=entry['home'])
    if cube_front_m is not None:
        rig.cube_world[:] = (cube_front_m + 0.015, rig.cube_world[1])  # 30 mm cube: centre 15 mm behind its front face
    return cals, rig


def test_ras2_executor_speeds_come_from_its_calibration_file():
    cals = bench_mod.make_calibrations(RAS2_CALIBRATION)
    data = json.loads(RAS2_CALIBRATION.read_text())
    assert data['wheels']['front_left']['points'][3] == [0.35, 37.7]  # ras2 maps 0.35 to 37.7, not ugrp1's 35
    assert [cals['exec'].board_speed(i, bench_mod.SIM_VALUE) for i in range(4)] == [38, 38, 38, 38]
    assert [cals['uni40'].board_speed(i, bench_mod.SIM_VALUE) for i in range(4)] == [40, 40, 40, 40]
    assert cals['exec'].pulse_scale == bench_mod.cal_mod.DEFAULT_PULSE_SCALE  # ras2.json's 0.68 / 0.70 are not applied
    assert data['pulse_scale']['rotate'] == 0.68
    _, rig = ras2_rig()
    runner = bench_mod.PulseRunner(rig.board, cals, rig.clock, lambda *_: None)
    runner.init_servos()
    assert set(map(abs, runner.pulse('exec', 'drive', +1, 0.06)['board_speeds'])) == {38}
    assert set(map(abs, runner.pulse('uni40', 'drive', +1, 0.06)['board_speeds'])) == {40}


def test_camera_model_comes_from_the_robot_row_and_explicit_flags_win():
    assert bench_mod.resolve_camera('ugrp1')[:2] == (8.0, None)
    assert bench_mod.resolve_camera('ras2')[:2] == (14.0, None)  # stock fisheye K: pitch 14 and f 620 fit the cube row and width
    assert bench_mod.resolve_camera('ras2', 16.0, None)[:2] == (16.0, None)  # a pitch flag keeps the row's focal length
    assert bench_mod.resolve_camera('ras2', None, 450.0)[:2] == (14.0, 450.0)
    assert bench_mod.resolve_camera('other', 11.0, None)[:2] == (11.0, None)
    with pytest.raises(ValueError, match='robot_id'):
        bench_mod.resolve_camera('other')
    # the table's ras2 pitch is the one in ras2.json (its f_real 450 is the SimCameraWarp focal length, not used as the model)
    assert json.loads(RAS2_CALIBRATION.read_text())['camera']['pitch_offset_deg'] == bench_mod.ROBOT_BENCH['ras2']['pitch_offset_deg']
    assert json.loads(RAS2_CALIBRATION.read_text())['robot_id'] == 'ras2'


def test_set_camera_model_replaces_the_projection_and_resets_between_calls():
    stock = bench_mod.GP_K_DEFAULT.copy()
    bench_mod.set_camera_model(14.0, 516.0)
    assert bench_mod.gp.K[0, 0] == bench_mod.gp.K[1, 1] == 516.0
    assert (bench_mod.gp.K[0, 2], bench_mod.gp.K[1, 2]) == (stock[0, 2], stock[1, 2])
    assert bench_mod.gp.camera_pitch_offset_deg() == 14.0 and bench_mod.camera_tag() == 'camera_pitch14deg_f516px'
    bench_mod.set_camera_model(14.0, 516.0, bench_mod.ROBOT_BENCH['ras2']['posture'])
    assert bench_mod.POSE_BENCH[3] == 740 and bench_mod.camera_tag() == 'camera_pitch14deg_f516px_servo3_740'
    assert bench_mod.edge_pose.__defaults__[0] is bench_mod.POSE_BENCH  # default arguments follow the in-place posture
    bench_mod.set_camera_model(8.0, None)
    assert np.array_equal(bench_mod.gp.K, stock) and bench_mod.camera_tag() == 'camera_pitch8deg' and bench_mod.POSE_BENCH[3] == 500


def test_ras2_camera_model_run_on_the_rig_recovers_the_truth(tmp_path):
    cals, rig = ras2_rig()
    runner = bench_mod.PulseRunner(rig.board, cals, rig.clock, lambda *_: None)
    said = []
    bench = bench_mod.Bench(runner, rig.camera, cv2, tmp_path / 'r', rig.clock, voltage=rig.voltage,
                            ask=lambda _: rig.reset_to_home(), say=said.append, expect=bench_mod.ROBOT_BENCH['ras2']['expect'])
    assert bench.run(plan_of(reps=1, durations=(0.06, 0.10), motions=('drive', 'strafe', 'rotate'))) == 'done'
    rows = list(csv.DictReader(bench.csv_path.open()))
    assert rows and all(r['obs_ok'] == 'True' for r in rows) and all('camera_pitch14deg_servo3_740' in r['reason'] for r in rows)
    ref = next(m for m in said if m.startswith('reference view'))
    assert 'ras2 far posture: centre pixel about (288, 305), lowest row about 322, front edge about 385 mm ahead' in ref
    assert len(rows) == len(rig.truth)
    for r, t in zip(rows, rig.truth):  # every pulse, three motions: the rigid solve under the ras2 model matches the rig
        assert abs(float(r['rx_mm']) - t['rx_mm']) < TOL_RX_MM and abs(float(r['ry_mm']) - t['ry_mm']) < TOL_RY_RAS2_MM
        assert abs(float(r['ryaw_rad']) - t['ryaw_rad']) < TOL_YAW_RAS2_RAD


def test_ras2_expected_cube_view_matches_the_table_and_stays_clear_of_the_borders():
    """The placement the ras2 doc gives: far posture, front face 385 mm from the origin (about 32 cm from the robot's front),
    straight ahead. The 12/05 frames saw the cube with its lowest row at 320-322 px and 54 px wide (stock K, pitch 14)."""
    _, rig = ras2_rig()
    assert bench_mod.POSE_BENCH[3] == 740 and rig.posture[3] == 740
    o = bench_mod.observe_cube(rig.camera, cv2)
    assert o and not o['clipped'] and o['edge']
    # the rig's pale-topped cube is taller than the real one (centre row 285 here, 305 on the real frames): the lowest row is the check
    assert abs(o['cx'] - 288) < 6 and abs(o['y_bot'] - 322) <= 2 and abs(o['w'] - 54) <= 3, (o['cx'], o['cy'], o['y_bot'], o['w'])
    assert abs(o['edge']['mid'][0] * 1000 - 385) < 3
    lo, hi = bench_mod.ROBOT_BENCH['ras2']['place_mm']
    for front in (lo / 1000, hi / 1000):  # both ends of the accepted range, with the +-20 mm drift zone around them
        for dx, dy in ((0, 0), (0.02, 0), (-0.02, 0), (0, 0.02), (0, -0.02)):
            rig.cube_world[:] = (front + 0.015 + dx, dy)
            seen = bench_mod.observe_cube(rig.camera, cv2)
            assert seen and not seen['clipped'] and seen['edge'], (front, dx, dy)
    # the same pixels read with no pitch correction put the cube at 0.57 m: why 60 cm was the wrong place
    rig.cube_world[:] = (0.385 + 0.015, 0.0)
    contour = bench_mod.observe_cube(rig.camera, cv2)['contour']
    bench_mod.set_camera_model(0.0, None, bench_mod.ROBOT_BENCH['ras2']['posture'], bench_mod.ROBOT_BENCH['ras2']['mask'])
    assert 0.50 < bench_mod.edge_pose(contour)['mid'][0] < 0.62


def test_anchor_report_uses_the_robots_own_references(tmp_path):
    cals, rig = ras2_rig()
    runner = bench_mod.PulseRunner(rig.board, cals, rig.clock, lambda *_: None)
    bench = bench_mod.Bench(runner, rig.camera, cv2, tmp_path / 'a', rig.clock, voltage=rig.voltage, ask=lambda _: rig.reset_to_home(), say=lambda *_: None)
    bench.run(plan_of(reps=1, durations=(0.10,), motions=('drive',), anchor=True)[:3])
    ras2 = bench_mod.ROBOT_BENCH['ras2']['anchors_mm']
    assert ras2 == {'uni35': 9.265, 'uni40': 13.925}
    report = bench_mod.anchor_report(bench.csv_path, ras2)
    assert [r['speed_set'] for r in report] == ['uni35'] and report[0]['t03_mm'] == 9.265
    assert report[0]['rx_vs_t03'] == pytest.approx(report[0]['rx_mm_median'] / 9.265)
    assert bench_mod.anchor_report(bench.csv_path)[0]['t03_mm'] == 15.3  # default: ugrp1's T03 value
    assert bench_mod.anchor_report(bench.csv_path, {}) == []


def test_cli_dry_run_for_ras2_writes_the_model_and_speeds_next_to_the_data(tmp_path, capsys):
    code = bench_mod.main(['dry-run', '--calibration', str(RAS2_CALIBRATION), '--out', str(tmp_path / 'd'), '--reps', '1',
                           '--sets', 'exec', '--floor', 'white_sheet'])
    out = capsys.readouterr().out
    assert code == 0 and 'robot ras2: camera_pitch14deg_servo3_740, fx 619.5 fy 622.2' in out
    cfg = json.loads((tmp_path / 'd' / 'run_config.json').read_text())
    assert cfg['robot_id'] == 'ras2' and cfg['camera']['pitch_offset_deg'] == 14.0 and cfg['camera']['focal_px'] is None
    assert cfg['camera']['K'][0][0] == pytest.approx(619.5, abs=0.1) and cfg['exec_board_speeds'] == [38, 38, 38, 38]
    assert cfg['anchors_mm'] == {'uni35': 9.265, 'uni40': 13.925} and cfg['posture']['3'] == 740
    rows = list(csv.DictReader((tmp_path / 'd' / 'bench_short_pulse.csv').open()))
    assert rows and {r['floor'] for r in rows} == {'white_sheet'}


def test_cli_flags_override_the_robot_row_and_an_unknown_robot_needs_them(tmp_path, capsys):
    assert bench_mod.main(['dry-run', '--calibration', str(RAS2_CALIBRATION), '--out', str(tmp_path / 'f'), '--reps', '1', '--sets', 'exec',
                           '--pitch-offset-deg', '12', '--focal-px', '500']) == 0
    assert json.loads((tmp_path / 'f' / 'run_config.json').read_text())['camera']['pitch_offset_deg'] == 12.0
    other = json.loads(RAS2_CALIBRATION.read_text())
    other['robot_id'] = 'robot_x'
    path = tmp_path / 'x.json'
    path.write_text(json.dumps(other))
    with pytest.raises(SystemExit) as stop:
        bench_mod.main(['dry-run', '--calibration', str(path), '--out', str(tmp_path / 'u')])
    assert stop.value.code == 2 and 'robot_x' in capsys.readouterr().err


def test_range_from_row_and_from_width_agree_on_the_right_model_and_split_on_a_wrong_one():
    _, rig = ras2_rig()
    o = bench_mod.observe_cube(rig.camera, cv2)
    r_row, r_width = bench_mod.range_from_row(o['y_bot']), bench_mod.range_from_width(o['w'])
    assert abs(r_row - 0.385) < 0.003 and abs(r_width / r_row - 1) < 0.08  # right model: the rig's width is a whole pixel count
    bench_mod.set_camera_model(10.0, None, bench_mod.POSE_BENCH)  # same pixels, pitch 4 deg low: the row range moves, the width range not
    wrong_row, wrong_width = bench_mod.range_from_row(o['y_bot']), bench_mod.range_from_width(o['w'])
    assert abs(wrong_width - r_width) < 0.002 and abs(wrong_row / wrong_width - 1) > bench_mod.RANGE_AGREE
    bench_mod.set_camera_model(14.0, 550.0, bench_mod.POSE_BENCH)  # focal 11% short: the width range moves instead
    assert abs(bench_mod.range_from_width(o['w']) / r_width - 1) > bench_mod.RANGE_AGREE


def _fake_hardware(monkeypatch, rig):
    import real_robot.boards as boards
    import real_robot.camera as camera
    closed = []
    rig.board.close = lambda: closed.append('board')
    rig.camera.close = lambda: closed.append('camera')
    monkeypatch.setattr(boards, 'I2CBoard', lambda *a, **k: rig.board)
    monkeypatch.setattr(camera, 'OpenCVSource', lambda *a, **k: rig.camera)
    monkeypatch.setattr(bench_mod, 'Clock', lambda: rig.clock)
    return closed


def test_look_mode_reports_the_placement_and_never_commands_a_wheel(tmp_path, monkeypatch, capsys):
    # 400 mm, not the 385 mm home: there the rig's edge lands exactly on a pixel boundary (no soft transition, which the sub-pixel
    # gate cannot tell from a glossy floor); the real frames of 12/05 gave 0.89-0.97
    _, rig = ras2_rig(cube_front_m=0.40)
    closed = _fake_hardware(monkeypatch, rig)
    code = bench_mod.main(['look', '--hardware', '--calibration', str(RAS2_CALIBRATION), '--out', str(tmp_path / 'l')])
    out = capsys.readouterr().out
    assert code == 0 and 'look done: no wheel was commanded. ready to `run`.' in out and closed == ['board', 'camera'], out
    assert [w for w in rig.board.writes if w[0] == 'motor'] == []  # not even a zero
    assert [w for w in rig.board.writes if w[0] == 'servo']  # the arm goes to POSE_BENCH
    report = json.loads((tmp_path / 'l' / 'look.json').read_text())
    assert abs(report['range_from_row_mm'] - 400) < 3 and abs(report['range_from_width_mm'] / report['range_from_row_mm'] - 1) < 0.10
    assert abs(report['implied_cube_mm'] - 30.0) < 2.5 and report['tilt_std_rad'] < 0.005 and len(report['tilt_rad']) == bench_mod.LOOK_FRAMES
    assert abs(report['cube']['edge']['mid'][0] * 1000 - 400) < 3 and report['problems'] == []
    assert (tmp_path / 'l' / 'look.jpg').stat().st_size > 1000
    assert re.search(r"range from the cube's lowest row (39\d|40\d) mm, from its width \d+ mm", out) and 'cube size implied by the row range' in out
    assert f'edge over {bench_mod.LOOK_FRAMES} frames: tilt mean' in out and 'ras2 far posture: centre pixel about (288, 305)' in out


def test_look_mode_takes_the_turn_of_the_cube_out_of_its_width(tmp_path, monkeypatch, capsys):
    """Real ras2 frame of 12/05: face turned 0.12 rad, width 58 px, the width range read 15% short until the turn was removed."""
    _, rig = ras2_rig(cube_front_m=0.40)
    rig.cube_yaw = 0.12
    _fake_hardware(monkeypatch, rig)
    code = bench_mod.main(['look', '--hardware', '--calibration', str(RAS2_CALIBRATION), '--out', str(tmp_path / 't')])
    out = capsys.readouterr().out
    report = json.loads((tmp_path / 't' / 'look.json').read_text())
    assert report['implied_cube_mm_raw'] > 1.08 * 30.0 and abs(report['implied_cube_mm'] - 30.0) < 2.5, report
    assert 'the two ranges differ' not in out, out
    assert abs(bench_mod.turned_width_factor(0.12) - 1.1118) < 0.001 and bench_mod.turned_width_factor(0.0) == 1.0


def test_look_mode_flags_an_unstable_edge_and_a_model_that_disagrees_with_the_cube_width(tmp_path, monkeypatch, capsys):
    _, rig = ras2_rig(cube_front_m=0.40)
    _fake_hardware(monkeypatch, rig)
    real = bench_mod.edge_pose
    seen = {'n': 0}

    def jittery(contour, *a, **k):  # tilt noise like the glossy floor: +-0.05 rad frame to frame
        pose = real(contour, *a, **k)
        seen['n'] += 1
        if pose:
            pose['tilt'] += 0.05 * (-1) ** seen['n']
        return pose

    monkeypatch.setattr(bench_mod, 'edge_pose', jittery)
    code = bench_mod.main(['look', '--hardware', '--calibration', str(RAS2_CALIBRATION), '--out', str(tmp_path / 'j')])
    out = capsys.readouterr().out
    assert code == 3 and 'PROBLEM: edge tilt not stable (std 0.05' in out
    monkeypatch.undo()
    _, rig = ras2_rig(cube_front_m=0.40)
    _fake_hardware(monkeypatch, rig)
    monkeypatch.setattr(bench_mod, 'range_from_row', lambda row, y=0.0: 0.47)  # a pitch that puts the row 17% too far
    code = bench_mod.main(['look', '--hardware', '--calibration', str(RAS2_CALIBRATION), '--out', str(tmp_path / 'w')])
    out = capsys.readouterr().out
    assert code == 3 and 'PROBLEM: the two ranges differ by' in out


def _ras2_bench(tmp_path, name, rehome, asked, cube_front_m=0.40):
    cals, rig = ras2_rig(cube_front_m=cube_front_m)
    runner = bench_mod.PulseRunner(rig.board, cals, rig.clock, lambda *_: None)

    def ask(prompt):
        asked.append(prompt)
        rig.pose[:] = 0.0  # the user put the robot back
        return ''

    said = []
    bench = bench_mod.Bench(runner, rig.camera, cv2, tmp_path / name, rig.clock, voltage=rig.voltage, ask=ask, say=said.append,
                            window_mm=bench_mod.ROBOT_BENCH['ras2']['place_mm'], rehome=rehome)
    return rig, bench, said


def test_a_drifted_cube_inside_the_window_is_rehomed_instead_of_asking_for_a_reset(tmp_path):
    plan = plan_of(reps=2, durations=(0.06, 0.10), motions=('drive',))[:3]
    for rehome in (False, True):
        asked = []
        rig, bench, said = _ras2_bench(tmp_path, f'r{rehome}', rehome, asked)
        original = bench.run

        def run_with_drift(plan, rig=rig, bench=bench, original=original):
            first = bench.run_cell

            def run_cell(cell, o0, first=first, state={'n': 0}):
                state['n'] += 1
                if state['n'] == 2:
                    rig.pose[1] -= 0.035  # the robot ended 35 mm to the right of its first mark: the cube is now 35 mm to the left
                    o0 = bench.look()
                return first(cell, o0)

            bench.run_cell = run_cell
            return original(plan)

        assert run_with_drift(plan) == 'done'
        if rehome:
            assert asked == [] and any(m.strip().startswith('rehome 1:') for m in said), (asked, said)
            lines = [json.loads(x) for x in (tmp_path / f'r{rehome}' / 'reference_views.jsonl').read_text().splitlines()]
            assert lines[0]['face_tilt_rad'] is not None and abs(lines[1]['from_first_mark']['y_mm'] - 35) < 4
        else:
            assert len(asked) == 1 and any('RESET NEEDED: cube moved' in m for m in said)


def test_a_bent_edge_frame_is_looked_at_again_before_it_counts(tmp_path, monkeypatch):
    asked = []
    rig, bench, _ = _ras2_bench(tmp_path, 'bent', False, asked)
    real = bench_mod.observe_cube
    calls = []

    def observe(cam, cv2_, ref_xy, *a, **k):
        o = real(cam, cv2_, ref_xy, *a, **k)
        calls.append(1)
        if len(calls) == 1:  # the glossy-floor frame of the first ras2 run: edge rms 1.5 mm, tilt -0.54 rad
            o['edge'] = {**o['edge'], 'tilt': -0.537, 'rms_mm': 1.5}
        return o

    monkeypatch.setattr(bench_mod, 'observe_cube', observe)
    o = bench.look()
    assert len(calls) == 2 and o['edge']['rms_mm'] < 0.5 and abs(o['edge']['tilt']) < 0.05


def test_a_persistently_bent_edge_frame_costs_one_row_not_a_reset(tmp_path, monkeypatch):
    asked = []
    rig, bench, said = _ras2_bench(tmp_path, 'bent_run', False, asked)
    real = bench_mod.observe_cube
    calls = {'n': 0}

    def observe(cam, cv2_, ref_xy, *a, **k):
        o = real(cam, cv2_, ref_xy, *a, **k)
        calls['n'] += 1
        if 9 <= calls['n'] <= 11:  # three bent looks in a row, the glossy-floor frame of the second ras2 run: rms 1.2 mm, tilt -0.35 rad
            o['edge'] = {**o['edge'], 'tilt': -0.348, 'rms_mm': 1.23}
        return o

    monkeypatch.setattr(bench_mod, 'observe_cube', observe)
    plan = plan_of(reps=2, durations=(0.06, 0.10), motions=('drive',))[:4]
    assert bench.run(plan) == 'done'
    assert asked == [], said
    rows = list(csv.DictReader(bench.csv_path.open()))
    assert len(rows) == 8 and all(r['reason'].split(';')[0] == 'ok' for r in rows if r['obs_ok'] == 'True')
    assert sum(r['obs_ok'] != 'True' for r in rows) <= 2 and all(r['reason'].startswith('bent_edge') for r in rows if r['obs_ok'] != 'True')


def test_look_mode_says_what_is_wrong_and_the_cli_refuses_without_hardware(tmp_path, monkeypatch, capsys):
    _, rig = ras2_rig(cube_front_m=0.90)  # beyond the field of view
    _fake_hardware(monkeypatch, rig)
    code = bench_mod.main(['look', '--hardware', '--calibration', str(RAS2_CALIBRATION), '--out', str(tmp_path / 'l')])
    out = capsys.readouterr().out
    assert code == 3 and 'no red cube found' in out and 'fix the problems above' in out
    with pytest.raises(SystemExit) as stop:
        bench_mod.main(['look', '--out', str(tmp_path / 'n')])
    assert stop.value.code == 2 and '--hardware' in capsys.readouterr().err


def test_a_dropped_ssh_link_stops_the_motors_and_closes_the_board(tmp_path, monkeypatch):
    """SIGHUP (ssh gone) and SIGTERM during a pulse unwind through the finally that writes four zeros."""
    import signal
    for sig in (signal.SIGHUP, signal.SIGTERM):
        cals, rig = ras2_rig()
        closed = _fake_hardware(monkeypatch, rig)
        sleeps = {'n': 0}
        real_sleep = rig.clock.sleep

        def sleep(s, real_sleep=real_sleep, sig=sig):
            sleeps['n'] += 1
            if sleeps['n'] == 40:  # inside the first pairs, after motors were written
                signal.raise_signal(sig)
            real_sleep(s)

        rig.clock.sleep = sleep
        monkeypatch.setattr('builtins.input', lambda _prompt='': rig.reset_to_home())
        old = {s: signal.getsignal(s) for s in (signal.SIGHUP, signal.SIGTERM)}
        try:
            with pytest.raises(KeyboardInterrupt, match=f'signal {int(sig)}'):
                bench_mod.main(['run', '--hardware', '--calibration', str(RAS2_CALIBRATION), '--out', str(tmp_path / f'h{int(sig)}'), '--sets', 'exec'])
        finally:
            for s_, h in old.items():
                signal.signal(s_, h)
        motor_writes = [w for w in rig.board.writes if w[0] == 'motor']
        assert motor_writes and [w[2] for w in motor_writes[-4:]] == [0, 0, 0, 0]
        assert closed == ['board', 'camera']


def test_look_mode_tells_the_user_which_way_to_move_a_misplaced_cube(tmp_path, monkeypatch, capsys):
    for front, hint in ((0.48, 'closer'), (0.30, 'farther away')):
        _, rig = ras2_rig(cube_front_m=front)
        _fake_hardware(monkeypatch, rig)
        code = bench_mod.main(['look', '--hardware', '--calibration', str(RAS2_CALIBRATION), '--out', str(tmp_path / f'm{int(front * 100)}')])
        out = capsys.readouterr().out
        assert code == 3 and f'between 320 and 440 mm ({hint})' in out, out
    _, rig = ras2_rig()
    rig.cube_world[1] = 0.12  # 12 cm to the left
    _fake_hardware(monkeypatch, rig)
    assert bench_mod.main(['look', '--hardware', '--calibration', str(RAS2_CALIBRATION), '--out', str(tmp_path / 'side')]) == 3
    assert 'to the left; put it within 80 mm of straight ahead' in capsys.readouterr().out


def test_edge_without_a_soft_transition_is_called_out_by_look_and_at_the_start_of_a_run(tmp_path, monkeypatch, capsys):
    """The glossy wood table of ras2: whole-pixel edge rows (sub-pixel interpolation never applies) make the tilt jump."""
    _, rig = ras2_rig()
    assert bench_mod.edge_subpixel_fraction([[x, 320.0] for x in range(54)]) == 0.0
    assert bench_mod.edge_subpixel_fraction([[x, 320.4] for x in range(54)]) == 1.0
    _fake_hardware(monkeypatch, rig)
    monkeypatch.setattr(bench_mod, 'edge_subpixel_fraction', lambda contour: 0.1)
    code = bench_mod.main(['look', '--hardware', '--calibration', str(RAS2_CALIBRATION), '--out', str(tmp_path / 'g')])
    out = capsys.readouterr().out
    assert code == 3 and 'low-confidence' in out and 'soft sub-pixel transition 10%' in out
    env = Env(tmp_path, bench_mod.make_calibrations(RAS2_CALIBRATION))
    env.bench.run(plan_of(reps=1, durations=(0.06,), motions=('drive',))[:1])
    assert any(m.startswith('WARNING: only 10% of the edge columns') for m in env.said)
