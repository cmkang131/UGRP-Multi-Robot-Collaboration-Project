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
