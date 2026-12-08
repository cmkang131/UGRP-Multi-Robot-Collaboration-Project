"""Wheel-dynamics randomization: sampler, per-wheel filter, v7 hook, and the offline surrogate check.

No MuJoCo is needed. The v7 hook test imports the real ``sim.masterpi_drive_friction_v7`` with a
stand-in ``mujoco`` module when MuJoCo is absent (and drops every module it imported afterwards).
"""
import importlib.util
import json
import sys
import threading
import types
from pathlib import Path

import numpy as np
import pytest

from sim import wheel_dr_fidelity as fid
from sim import wheel_dynamics_dr as dr

ROOT = Path(__file__).resolve().parents[1]
RANGES_PATH = ROOT / 'configs' / 'wheel_dr' / 'ugrp1_fa7_placeholder.json'
REFERENCE_PATH = ROOT / 'experiments' / '2026-11-19-sim2real-dr' / 'sim_pulse_reference.jsonl'


def _ranges(**override):
    base = json.loads(RANGES_PATH.read_text())
    for key, (lo, hi) in override.items():
        base['ranges'][key]['lo'], base['ranges'][key]['hi'] = lo, hi
    return dr.load_ranges(base)


def _fixed(**kw):
    values = dict(seed=1, robot_id='r1', gain_drive=1.0, gain_strafe=1.0, gain_rotate=1.0, leak_lateral=0.0,
                  leak_yaw=0.0, leak_strafe_yaw=0.0, start_fraction=0.325, dead_time_s=0.0)
    values.update(kw)
    return dr.WheelDRParams(**values)


@pytest.fixture(scope='module')
def v7():
    """The real v7 module; MuJoCo replaced by a stand-in only when it is not installed."""
    before = set(sys.modules)
    stub = None
    if importlib.util.find_spec('mujoco') is None:
        stub = types.ModuleType('mujoco')
        stub.__getattr__ = lambda name: types.SimpleNamespace()
        sys.modules['mujoco'] = stub
    try:
        import sim.masterpi_drive_friction_v7 as module
        yield module
    finally:
        for name in set(sys.modules) - before:
            sys.modules.pop(name, None)


# --- ranges file and sampler -------------------------------------------------------------------

def test_placeholder_file_loads_and_every_range_has_a_basis():
    ranges = dr.load_ranges(RANGES_PATH)
    assert set(ranges.ranges) == set(dr.RANGE_KEYS)
    assert all(ranges.basis[k] for k in dr.RANGE_KEYS)
    assert ranges.status.startswith('PLACEHOLDER')


@pytest.mark.parametrize('mutate, message', [
    (lambda d: d['ranges'].pop('dead_time_s'), 'missing'),
    (lambda d: d['ranges']['gain_drive'].update(lo=2.0, hi=1.0), 'lo <= hi'),
    (lambda d: d['ranges']['gain_rotate'].update(lo=0.0), 'positive'),
    (lambda d: d['ranges']['deadband_start_fraction'].update(lo=0.05), 'kinetic'),
    (lambda d: d['ranges']['leak_lateral'].update(lo=-0.7, hi=0.7), 'negative'),
    (lambda d: d['ranges']['gain_drive'].update(basis=''), 'basis'),
    (lambda d: d.update(schema='other'), 'schema'),
])
def test_bad_ranges_are_rejected(mutate, message):
    data = json.loads(RANGES_PATH.read_text())
    mutate(data)
    with pytest.raises(ValueError, match=message):
        dr.load_ranges(data)


def test_sampler_is_deterministic_per_seed_and_robot_and_stays_in_range():
    ranges = dr.load_ranges(RANGES_PATH)
    a = dr.sample_params(ranges, 87000, 'r1')
    assert a == dr.sample_params(ranges, 87000, 'r1')
    assert a != dr.sample_params(ranges, 87001, 'r1')
    assert a != dr.sample_params(ranges, 87000, 'r2')
    for seed in range(500):
        p = dr.sample_params(ranges, seed)
        for key, field in (('gain_drive', 'gain_drive'), ('gain_strafe', 'gain_strafe'),
                           ('gain_rotate', 'gain_rotate'), ('leak_lateral', 'leak_lateral'),
                           ('leak_yaw', 'leak_yaw'), ('leak_strafe_yaw', 'leak_strafe_yaw'),
                           ('deadband_start_fraction', 'start_fraction'), ('dead_time_s', 'dead_time_s')):
            lo, hi = ranges.ranges[key]
            assert lo <= getattr(p, field) <= hi
        assert (p.mismatch() > 0.1).all()


def test_sampled_gain_is_uniform_on_its_range():
    """Kolmogorov distance below 0.05 for n=4000: DKW bound 2*exp(-2*n*0.05^2) = 4e-9 for a false alarm."""
    ranges = dr.load_ranges(RANGES_PATH)
    lo, hi = ranges.ranges['gain_drive']
    x = np.sort([dr.sample_params(ranges, s).gain_drive for s in range(4000)])
    cdf = (x - lo) / (hi - lo)
    ecdf = np.arange(1, len(x) + 1) / len(x)
    assert max(np.abs(ecdf - cdf).max(), np.abs(ecdf - 1 / len(x) - cdf).max()) < 0.05


# --- filter arithmetic against the real relay ---------------------------------------------------

@pytest.fixture
def relay(v7):
    return v7.DriveParameters()


def _run(filt, relay, rows, rid='r1', dt=0.005):
    """rows: list of 4-wheel commands, one per tick. Returns the effective torque per tick."""
    state = np.zeros(4, dtype=int)
    out = []
    for i, command in enumerate(rows):
        effective, state = filt.step(rid, i * dt, np.asarray(command, dtype=float), state, relay)
        out.append(effective)
    return np.array(out)


def _nominal(relay, rows):
    state = np.zeros(4, dtype=int)
    out = []
    for command in rows:
        effective, state = relay.command_step(np.asarray(command, dtype=float), state)
        out.append(effective)
    return np.array(out)


def test_identity_parameters_reproduce_the_original_relay(relay):
    rows = [[0.35] * 4] * 20 + [[0.0] * 4] * 5 + [[-0.35, 0.35, 0.35, -0.35]] * 10 + [[0.33, 0, 0, 0.38]] * 6
    got = _run(dr.WheelDR(_fixed()), relay, rows)
    assert np.array_equal(got, _nominal(relay, rows))


def test_gain_acts_on_torque_not_on_command(relay):
    """Command gain 0.8 would drop 0.35 below the 0.325 start threshold and stop the wheel."""
    rows = [[0.35] * 4] * 10
    got = _run(dr.WheelDR(_fixed(gain_drive=0.8)), relay, rows)
    assert np.allclose(got, 0.8 * _nominal(relay, rows))
    assert (got > 0).all()


def test_motion_class_gain_is_latched_while_a_wheel_times_out(relay):
    rows = [[-0.35, 0.35, -0.35, 0.35]] * 3 + [[0.0, 0.35, -0.35, 0.35]] * 3 + [[0.0, 0.0, 0.0, 0.0]] * 2 + [[0.35] * 4] * 2
    filt = dr.WheelDR(_fixed(gain_drive=1.0, gain_rotate=2.0))
    got = _run(filt, relay, rows)
    nominal = _nominal(relay, rows)
    assert np.allclose(got[:3], 2.0 * nominal[:3])
    assert np.allclose(got[3:6], 2.0 * nominal[3:6])  # three wheels left, class stays 'rotate'
    assert got[3, 0] == 0.0
    assert np.allclose(got[8:], nominal[8:])  # all off in between: class resets to drive


def test_idle_wheel_never_receives_torque_from_the_mismatch(relay):
    rows = [[0.35, 0.0, 0.0, 0.0]] * 10
    got = _run(dr.WheelDR(_fixed(leak_lateral=0.2, leak_yaw=0.1, leak_strafe_yaw=0.2)), relay, rows)
    assert (got[:, 1:] == 0.0).all()
    assert (got[:, 0] > 0).all()


def test_leak_coupling_table(relay):
    """drive->lateral mL, drive->yaw mY; strafe->forward mL, strafe->yaw mD; rotate->forward mY, rotate->lateral mD."""
    p = _fixed(leak_lateral=0.10, leak_yaw=0.06, leak_strafe_yaw=0.04)

    def modes(command):
        eff = _run(dr.WheelDR(p), relay, [command] * 6)[-1]
        return [float(np.dot(axis, eff)) / 4.0 for axis in (dr.FORWARD, dr.LEFT, dr.YAW_LEFT)]

    f, l, y = modes([0.35] * 4)
    assert l / f == pytest.approx(0.10) and y / f == pytest.approx(0.06)
    f, l, y = modes(list(0.35 * dr.LEFT))
    assert f / l == pytest.approx(0.10) and y / l == pytest.approx(0.04)
    f, l, y = modes(list(0.35 * dr.YAW_LEFT))
    assert f / y == pytest.approx(0.06) and l / y == pytest.approx(0.04)


def test_deadband_redrawn_per_episode_stops_a_weak_command(relay):
    rows = [[0.335] * 4] * 8
    assert (_run(dr.WheelDR(_fixed(start_fraction=0.325)), relay, rows) > 0).all()
    assert (_run(dr.WheelDR(_fixed(start_fraction=0.34)), relay, rows) == 0).all()
    assert (_run(dr.WheelDR(_fixed(start_fraction=0.34)), relay, [[0.35] * 4] * 8) > 0).all()


def test_dead_time_holds_torque_per_wheel_and_restarts_on_a_new_pulse(relay):
    dt, dead = 0.005, 0.03
    rows = [[0.35, 0.0, 0.0, 0.0]] * 12 + [[0.0] * 4] * 2 + [[0.35, 0.35, 0.0, 0.0]] * 12
    got = _run(dr.WheelDR(_fixed(dead_time_s=dead)), relay, rows, dt=dt)
    on = np.flatnonzero(got[:12, 0] > 0)
    assert on[0] * dt == pytest.approx(dead, abs=dt)  # first torque after the dead time
    assert (got[:6, 0] == 0).all()
    second = got[14:, :]
    assert (second[:6, :2] == 0).all() and (second[7:, :2] > 0).all()  # restarted, both wheels


def test_pulse_shorter_than_dead_time_never_moves(relay):
    rows = [[0.35] * 4] * 4 + [[0.0] * 4] * 6  # 4 ticks of 5 ms = 20 ms
    got = _run(dr.WheelDR(_fixed(dead_time_s=0.03)), relay, rows)
    assert (got == 0).all()


def test_effective_torque_is_clipped_to_one(relay):
    got = _run(dr.WheelDR(_fixed(gain_drive=1.6, leak_lateral=0.0)), relay, [[1.0] * 4] * 3)
    assert (got <= 1.0).all()


def test_make_wheel_dr_flag_semantics(monkeypatch):
    monkeypatch.delenv(dr.ENV_CONFIG, raising=False)
    assert dr.make_wheel_dr(None, seed=1) is None
    monkeypatch.setenv(dr.ENV_CONFIG, str(RANGES_PATH))
    from_env = dr.make_wheel_dr(None, seed=7)
    assert from_env is not None and set(from_env.params) == {'r1', 'r2', 'r3'}
    assert from_env.record()['robots']['r1'] == dr.make_wheel_dr(str(RANGES_PATH), seed=7).record()['robots']['r1']
    fixed = dr.make_wheel_dr(_fixed(gain_drive=1.2), seed=0, robot_ids=('r2',))
    assert fixed.params['r1'].gain_drive == 1.2  # fixed parameters apply to any robot id
    assert fixed._params_for('r9').gain_drive == 1.2


def test_relay_helper_matches_the_cache_wrapper(v7):
    """exact speedups wrap DriveParameters; the filter must unwrap it, not recurse into the cache."""
    from sim.v7_exact_speedups import CachedParameters
    wrapped = CachedParameters(v7.DriveParameters())
    filt = dr.WheelDR(_fixed(start_fraction=0.34))
    effective, _ = filt.step('r1', 0.0, np.array([0.335] * 4), np.zeros(4, dtype=int), wrapped)
    assert (effective == 0).all()


# --- the real v7 world step, fake MuJoCo ---------------------------------------------------------

class _Data:
    def __init__(self):
        self.time = 0.0
        self.ctrl = np.zeros(4)
        self.qfrc_applied = np.zeros(8)


def _fake_world(v7, monkeypatch, wheel_dr=None):
    class Controller:
        wheel_act = np.arange(4)
        base_dadr = 0
        motor_command = np.zeros(4)
        motor_state = np.zeros(4)

    steps = []
    monkeypatch.setattr(v7, 'mujoco', types.SimpleNamespace(
        mj_step=lambda model, data: steps.append(float(data.ctrl.sum()))))
    world = v7.HysteresisWorld.__new__(v7.HysteresisWorld)
    world.physics_lock = threading.RLock()
    world.drive_parameters = v7.DriveParameters()
    world.controllers = {'r1': Controller()}
    world.data, world.model = _Data(), object()
    world.wheel_dr = wheel_dr
    return world, steps


def _drive(world, rows, dt=0.005):
    ctrl = []
    for i, command in enumerate(rows):
        world.data.time = i * dt
        world.controllers['r1'].motor_command = np.asarray(command, dtype=float)
        world._physics_step_for(None)
        ctrl.append(world.data.ctrl.copy())
    return np.array(ctrl)


def test_v7_world_default_path_is_unchanged_and_dr_path_scales_torque(v7, monkeypatch):
    rows = [[0.35] * 4] * 10
    plain, steps = _fake_world(v7, monkeypatch)
    cap = plain.drive_parameters.torque_cap_nm
    base = _drive(plain, rows)
    expected = cap * _nominal(plain.drive_parameters, rows)
    assert np.array_equal(base, expected) and len(steps) == 10
    randomized, _ = _fake_world(v7, monkeypatch, dr.WheelDR(_fixed(gain_drive=1.3)))
    assert np.allclose(_drive(randomized, rows), 1.3 * expected)


def test_v7_world_dead_time_follows_the_world_clock(v7, monkeypatch):
    world, _ = _fake_world(v7, monkeypatch, dr.WheelDR(_fixed(dead_time_s=0.02)))
    ctrl = _drive(world, [[0.35] * 4] * 10)
    assert (ctrl[:4] == 0).all() and (ctrl[4:] > 0).all()  # 4 ticks x 5 ms = 20 ms


def test_build_world_signature_exposes_the_flag(v7):
    import inspect
    assert inspect.signature(v7.build_world).parameters['wheel_dr'].default is None
    assert v7.HysteresisWorld.wheel_dr is None


# --- offline surrogate check ---------------------------------------------------------------------

@pytest.fixture(scope='module')
def cal():
    return fid.calibrate(fid.load_reference(REFERENCE_PATH))


def test_surrogate_nominal_reproduces_the_sim_table(cal):
    rows = fid.load_reference(REFERENCE_PATH)
    for motion, direction, field in (('drive', 'forward', 'forward_mm'), ('strafe', 'left', 'lateral_mm'),
                                     ('rotate', 'yaw_left', 'dyaw_rad')):
        for t in (0.10, 0.15):
            table = np.mean([r[field] for r in rows if r['direction'] == direction and r['value'] == 0.35
                             and abs(r['pulse_s'] - t) < 1e-9])
            got = fid.surrogate_pulse(None, motion, t, cal)
            key = {'drive': 'forward_mm', 'strafe': 'lateral_mm', 'rotate': 'dyaw_rad'}[motion]
            assert got[key] == pytest.approx(table, rel=1e-9)


def test_surrogate_recovers_a_target_exactly_when_parameters_equal_the_target(cal):
    nominal = fid.surrogate_pulse(None, 'drive', 0.10, cal)['forward_mm']
    got = fid.surrogate_pulse(_fixed(gain_drive=15.3 / nominal), 'drive', 0.10, cal)
    assert got['forward_mm'] == pytest.approx(15.3, abs=1e-9)
    leaky = fid.surrogate_pulse(_fixed(leak_lateral=0.1), 'drive', 0.10, cal)
    # the lateral mode has its own fitted S and tau, so the displacement ratio is mL times that factor
    factor = (cal['strafe']['S'] / cal['drive']['S']) * (0.10 - cal['strafe']['tau_s']) / (0.10 - cal['drive']['tau_s'])
    assert leaky['lateral_mm'] / leaky['forward_mm'] == pytest.approx(0.1 * factor)
    assert leaky['forward_mm'] == pytest.approx(nominal)


def test_surrogate_dead_time_and_deadband(cal):
    t = 0.10
    base = fid.surrogate_pulse(None, 'drive', t, cal)['forward_mm']
    late = fid.surrogate_pulse(_fixed(dead_time_s=0.01), 'drive', t, cal)['forward_mm']
    assert late == pytest.approx(base * (t - cal['drive']['tau_s'] - 0.01) / (t - cal['drive']['tau_s']))
    assert fid.surrogate_pulse(_fixed(start_fraction=0.34), 'drive', t, cal, value=0.335)['forward_mm'] == 0.0


def test_randomized_forward_displacement_follows_the_configured_distribution(cal):
    """Only the gain is random here: displacement must be Uniform(lo, hi) * nominal."""
    pinned = dict(gain_strafe=(1, 1), gain_rotate=(1, 1), leak_lateral=(0, 0), leak_yaw=(0, 0),
                  leak_strafe_yaw=(0, 0), deadband_start_fraction=(0.325, 0.325), dead_time_s=(0, 0))
    ranges = _ranges(gain_drive=(0.9, 1.6), **pinned)
    nominal = fid.surrogate_pulse(None, 'drive', 0.10, cal)['forward_mm']
    x = np.sort([fid.surrogate_pulse(dr.sample_params(ranges, s), 'drive', 0.10, cal)['forward_mm']
                 for s in range(4000)])
    cdf = (x / nominal - 0.9) / 0.7
    ecdf = np.arange(1, len(x) + 1) / len(x)
    assert np.abs(ecdf - cdf).max() < 0.05  # DKW 4e-9
    assert x.min() >= 0.9 * nominal - 1e-9 and x.max() <= 1.6 * nominal + 1e-9


def test_placeholder_targets_coverage_and_known_gaps(cal):
    rows = fid.check_targets(dr.load_ranges(RANGES_PATH), cal, n=3000)
    by = {r['id']: r for r in rows}
    trusted = [r for r in rows if not r['suspect']]
    assert trusted and all(r['covered'] for r in trusted)
    assert by['forward_min_step_0.10s']['dr_p2.5'] < 15.3 < by['forward_min_step_0.10s']['dr_p97.5']
    # documented gaps: the bearing-based FA-7 numbers are outside what per-wheel mismatch can produce
    assert not by['yaw_leak_forward_0.10s']['covered']
    assert not by['rotate_yaw_bearing_0.10s']['covered']


RAS2_RANGES_PATH = ROOT / 'configs' / 'wheel_dr' / 'ras2_forward_run4_20261205.json'


def test_ras2_forward_ranges_keep_the_unmeasured_widths_and_reproduce_the_table_from_0_06_s(cal):
    ranges, placeholder = dr.load_ranges(RAS2_RANGES_PATH), dr.load_ranges(RANGES_PATH)
    assert ranges.robot == 'ras2' and 'FORWARD ONLY' in ranges.status
    for key in dr.RANGE_KEYS:
        if key not in ('gain_drive', 'dead_time_s'):  # not measured by the forward table: the placeholder widths stay, labelled
            assert ranges.ranges[key] == placeholder.ranges[key] and ranges.basis[key].startswith('UNMEASURED on ras2'), key
    assert ranges.ranges['gain_drive'] == (1.08, 1.62) and ranges.ranges['dead_time_s'] == (0.0, 0.0)  # x1.345 +-20%; no added delay
    with pytest.raises(ValueError, match='only valid'):
        fid.check_targets(ranges, cal, n=10)  # the short pulses need the explicit extrapolation switch
    rows = {r['id']: r for r in fid.check_targets(ranges, cal, n=2000, allow_short=True)}
    for pulse in ('0.06', '0.10'):
        assert rows[f'forward_exec_{pulse}s']['covered'] and rows[f'forward_exec_{pulse}s']['median_within_band'], pulse
    # known gap: the sim's own lag (31 ms) is longer than the real onset (19 ms) and dead_time_s cannot be negative,
    # so the 0.03 s pulse gives nothing and the 0.04 s pulse half of the measured step
    assert not rows['forward_exec_0.03s']['covered'] and not rows['forward_exec_0.04s']['median_within_band']
    assert rows['forward_exec_0.04s']['extrapolated'] and not rows['forward_exec_0.10s']['extrapolated']


def test_surrogate_refuses_targets_below_its_valid_pulse_length(cal):
    data = json.loads(RANGES_PATH.read_text())
    data['targets'].append({'id': 'short', 'motion': 'drive', 'pulse_s': 0.04, 'quantity': 'forward_mm',
                            'value': 3.0, 'suspect': False})
    with pytest.raises(ValueError, match='only valid'):
        fid.check_targets(dr.load_ranges(data), cal, n=10)


def test_compare_rows_judges_measured_rows_with_the_same_criterion():
    ranges = dr.load_ranges(RANGES_PATH)
    rng = np.random.default_rng(0)
    good = [{'direction': 'forward', 'pulse_s': 0.10, 'forward_mm': float(rng.uniform(9, 17)),
             'lateral_mm': float(rng.normal(0, 0.8)), 'dyaw_rad': float(rng.normal(0, 0.004))} for _ in range(200)]
    bad = [dict(r, forward_mm=r['forward_mm'] * 0.4) for r in good]
    pick = lambda out: next(r for r in out if r['id'] == 'forward_min_step_0.10s')  # noqa: E731
    assert pick(fid.compare_rows(good, ranges))['covered'] is True
    assert pick(fid.compare_rows(bad, ranges))['covered'] is False
    assert pick(fid.compare_rows([], ranges))['covered'] is None


def test_cli_exit_code_and_report_file(tmp_path):
    out = tmp_path / 'report.json'
    code = fid.main(['--ranges', str(RANGES_PATH), '--reference', str(REFERENCE_PATH), '-n', '500',
                     '--out', str(out)])
    report = json.loads(out.read_text())
    assert code == 0 and report['scope'].endswith('not MuJoCo') and len(report['targets']) == 5


def test_vm_pulse_check_script_formats_rows_without_mujoco():
    spec = importlib.util.spec_from_file_location('wheel_dr_pulse_check', ROOT / 'scripts' / 'wheel_dr_pulse_check.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # module level imports only numpy: MuJoCo is imported inside main()
    rows = [{'episode': e, 'direction': 'forward', 'pulse_s': 0.04, 'forward_mm': 1.0 + e, 'lateral_mm': 0.1,
             'dyaw_rad': 0.001} for e in range(-1, 5)]
    table = module.percentile_table(rows)
    assert '| forward | 0.04 | 5 |' in table  # the baseline episode -1 is not part of the DR percentiles


# --- pulse stretch, named presets, and measured ras2+ugrp1 preset --------------------------------

MEASURED_RANGES_PATH = ROOT / 'configs' / 'wheel_dr' / 'measured_ras2_ugrp1_20261205.json'


def test_pulse_stretch_validation_and_optional_backward_compat():
    base_data = json.loads(RANGES_PATH.read_text())
    base_ranges = dr.load_ranges(base_data)
    p_base = dr.sample_params(base_ranges, 42, 'r1')
    assert p_base.pulse_stretch_s == 0.0

    with_stretch = json.loads(RANGES_PATH.read_text())
    with_stretch['ranges']['pulse_stretch_s'] = {'lo': 0.006, 'hi': 0.022, 'basis': 'unit test'}
    stretch_ranges = dr.load_ranges(with_stretch)
    p_stretch = dr.sample_params(stretch_ranges, 42, 'r1')
    # Core 8 parameters stay bit-identical because core keys are drawn first in canonical order.
    for field in ('gain_drive', 'gain_strafe', 'gain_rotate', 'leak_lateral',
                  'leak_yaw', 'leak_strafe_yaw', 'start_fraction', 'dead_time_s'):
        assert getattr(p_stretch, field) == getattr(p_base, field)
    assert 0.006 <= p_stretch.pulse_stretch_s <= 0.022

    for bad in ({'lo': -0.001, 'hi': 0.01, 'basis': 'neg'},
                {'lo': 0.0, 'hi': dr.MAX_PULSE_STRETCH_S + 0.01, 'basis': 'too big'},
                {'lo': 0.02, 'hi': 0.01, 'basis': 'inverted'}):
        d = json.loads(RANGES_PATH.read_text())
        d['ranges']['pulse_stretch_s'] = bad
        with pytest.raises(ValueError):
            dr.load_ranges(d)


def test_pulse_stretch_holds_torque_and_respects_boundaries(relay):
    dt = 0.005
    # 8 ticks on (40 ms) + 6 ticks off (30 ms), pulse_stretch_s = 15 ms (3 ticks)
    rows = [[0.35] * 4] * 8 + [[0.0] * 4] * 6
    filt = dr.WheelDR(_fixed(pulse_stretch_s=0.015))
    got = _run(filt, relay, rows, dt=dt)
    nom_on = _nominal(relay, [[0.35] * 4])[0]
    assert np.allclose(got[:8], nom_on)
    assert np.allclose(got[8:11], nom_on)  # held for 3 ticks (0.015 s)
    assert (got[11:] == 0.0).all()

    # Opposite-sign command arriving during stretch cancels stretch immediately.
    rows_rev = [[0.35] * 4] * 4 + [[0.0] * 4] * 1 + [[-0.35] * 4] * 3
    got_rev = _run(dr.WheelDR(_fixed(pulse_stretch_s=0.015)), relay, rows_rev, dt=dt)
    assert np.allclose(got_rev[4], nom_on)
    assert (got_rev[5:] < 0.0).all()

    # Dead-time-blocked or deadband-blocked pulse must NEVER fire during stretch.
    rows_short = [[0.35] * 4] * 3 + [[0.0] * 4] * 6  # 15 ms < 30 ms dead_time
    assert (_run(dr.WheelDR(_fixed(dead_time_s=0.03, pulse_stretch_s=0.015)), relay, rows_short, dt=dt) == 0.0).all()
    rows_sub = [[0.335] * 4] * 4 + [[0.0] * 4] * 5  # below start_fraction=0.34
    assert (_run(dr.WheelDR(_fixed(start_fraction=0.34, pulse_stretch_s=0.015)), relay, rows_sub, dt=dt) == 0.0).all()

    # Additive interaction with dead_time_s: 8 on - 1 dead + 3 stretch = 10 active ticks.
    got_both = _run(dr.WheelDR(_fixed(dead_time_s=0.005, pulse_stretch_s=0.015)), relay, rows, dt=dt)
    assert (got_both[0] == 0.0).all()
    assert np.allclose(got_both[1:11], nom_on)
    assert (got_both[11:] == 0.0).all()

    # reset() clears any in-flight stretch state.
    filt2 = dr.WheelDR(_fixed(pulse_stretch_s=0.02))
    _run(filt2, relay, [[0.35] * 4] * 3, dt=dt)
    filt2.reset()
    assert (_run(filt2, relay, [[0.0] * 4] * 4, dt=dt) == 0.0).all()


def test_v7_world_pulse_stretch_follows_world_clock(v7, monkeypatch):
    world, _ = _fake_world(v7, monkeypatch, dr.WheelDR(_fixed(pulse_stretch_s=0.015)))
    rows = [[0.35] * 4] * 4 + [[0.0] * 4] * 6  # dt = 5 ms -> 4 on + 3 stretched + 3 zero
    ctrl = _drive(world, rows, dt=0.005)
    assert (ctrl[:7] > 0.0).all() and (ctrl[7:] == 0.0).all()


def test_named_presets_resolve_and_default_remains_off(monkeypatch):
    presets = dr.list_presets()
    assert 'measured_ras2_ugrp1_20261205' in presets
    assert 'ras2_forward_run4_20261205' in presets
    assert 'ugrp1_fa7_placeholder' in presets
    for name in presets:
        assert dr.preset_path(name).is_file()
    with pytest.raises(KeyError):
        dr.preset_path('no_such_preset')

    by_name = dr.load_ranges('measured_ras2_ugrp1_20261205')
    by_path = dr.load_ranges(MEASURED_RANGES_PATH)
    assert by_name == by_path

    monkeypatch.delenv(dr.ENV_CONFIG, raising=False)
    assert dr.make_wheel_dr(None, seed=7) is None
    monkeypatch.setenv(dr.ENV_CONFIG, 'measured_ras2_ugrp1_20261205')
    from_env = dr.make_wheel_dr(None, seed=7)
    from_arg = dr.make_wheel_dr('measured_ras2_ugrp1_20261205', seed=7)
    assert from_env is not None and from_env.record() == from_arg.record()


def test_surrogate_pulse_stretch_matches_formula(cal):
    t = 0.03  # below sim drive tau_s (31.1 ms), so nominal surrogate gives 0.0 mm
    assert fid.surrogate_pulse(None, 'drive', t, cal)['forward_mm'] == 0.0
    stretch = 0.015
    got = fid.surrogate_pulse(_fixed(pulse_stretch_s=stretch), 'drive', t, cal)['forward_mm']
    expected = cal['drive']['S'] * (fid.REFERENCE_VALUE - dr.KINETIC_FRACTION) * (t + stretch - cal['drive']['tau_s'])
    assert got == pytest.approx(expected, rel=1e-9) and got > 0.0


def test_measured_ras2_ugrp1_preset_covers_all_targets_and_cli_exits_zero(cal, tmp_path):
    ranges = dr.load_ranges(MEASURED_RANGES_PATH)
    assert ranges.robot == 'ras2+ugrp1' and ranges.status.startswith('MEASURED')
    assert set(ranges.ranges) == set(dr.RANGE_KEYS) | {'pulse_stretch_s'}
    assert all(ranges.basis[k] for k in ranges.ranges)
    # Worst-case sum of leak magnitudes stays safely below MAX_LEAK_SUM.
    worst_leak = sum(max(abs(ranges.ranges[k][0]), abs(ranges.ranges[k][1]))
                     for k in ('leak_lateral', 'leak_yaw', 'leak_strafe_yaw'))
    assert worst_leak <= dr.MAX_LEAK_SUM

    with pytest.raises(ValueError, match='only valid'):
        fid.check_targets(ranges, cal, n=10)

    rows = fid.check_targets(ranges, cal, n=4000, allow_short=True)
    assert len(rows) == 15
    trusted = [r for r in rows if not r['suspect']]
    assert len(trusted) == 15
    assert all(r['covered'] for r in trusted), [r['id'] for r in trusted if not r['covered']]
    primary = [r for r in trusted if r['quantity'] in ('forward_mm', 'lateral_mm', 'dyaw_rad')
               and 'leak' not in r['id']]
    assert len(primary) == 12
    assert all(r['median_within_band'] for r in primary), [r['id'] for r in primary if not r['median_within_band']]

    out = tmp_path / 'measured_fidelity.json'
    code = fid.main(['--ranges', str(MEASURED_RANGES_PATH), '--reference', str(REFERENCE_PATH),
                     '--allow-short-pulses', '-n', '2000', '--out', str(out)])
    assert code == 0 and len(json.loads(out.read_text())['targets']) == 15


def test_wheel_dr_single_params_covers_three_robot_world_and_pulse_check_wiring(relay):
    # Regression for 3-robot MuJoCo worlds (r1, r2, r3): HysteresisWorld._physics_step_for steps
    # every controller, so passing a single-robot dict WheelDR({rid: params}) with default_robot=None
    # raises KeyError on 'r2'. Passing WheelDR(params) sets default_robot and steps all 3 robots cleanly.
    params = _fixed(robot_id='r1', pulse_stretch_s=0.01)
    with pytest.raises(KeyError, match='r2'):
        bad = dr.WheelDR({'r1': params})
        bad.step('r2', 0.0, np.zeros(4), np.zeros(4), relay)

    good = dr.WheelDR(params)
    for rid in ('r1', 'r2', 'r3'):
        eff, state = good.step(rid, 0.0, np.array([0.35] * 4), np.zeros(4), relay)
        assert eff.shape == (4,) and state.shape == (4,)
        assert np.all(eff > 0.0)

    src = (ROOT / 'scripts' / 'wheel_dr_pulse_check.py').read_text()
    assert 'WheelDR(params)' in src
    assert 'WheelDR({rid: params})' not in src
