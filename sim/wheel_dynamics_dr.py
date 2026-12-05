"""Opt-in per-episode wheel-dynamics randomization for the v7 drive (command side).

Why: real ugrp1 wheels differ from the v7 stick/slip relay in gain, dead zone, dead time and
cross-axis leak (internal record FA-7, 0.10/0.15 s pulses only). The teacher demonstrations are
recorded in the unrandomized sim, so the student never sees these differences. This module draws
one parameter set per episode and applies it between the v7 relay and the wheel torque.

Where it acts (all of it after or around ``DriveParameters.command_step``; the relay itself is
untouched, so the default path stays byte-identical when the flag is off):

* gain: multiplies the relay output (torque fraction). A gain applied to the *command* would be
  wrong: the relay starts at ``start_fraction`` (0.325) and the teacher issues 0.35, so a command
  multiplier below 0.93 would silently stop all motion.
* motion-class gain: separate gain for drive / strafe / rotate. The class is latched from the sign
  pattern of the commanded wheels (the same classification as ``real_robot.executor``), so a wheel
  that times out in the middle of a row does not flip the gain.
* leak: per-wheel gain mismatch ``1 + mL*LEFT + mY*YAW + mD*DIAG``. Because wheels stay independent,
  an idle wheel never gets torque. Coupling that follows from the mismatch:
  drive -> lateral mL, drive -> yaw mY; strafe -> forward mL, strafe -> yaw mD;
  rotate -> forward mY, rotate -> lateral mD.
* deadband: the relay start threshold ``start_fraction`` is redrawn per episode (v7: 0.325).
* dead time: after a wheel command turns on (or flips sign) the torque is held at zero for
  ``dead_time_s`` of sim time. This is *added* to the intrinsic response of the sim, which the
  sim reference suggests is already about 30-40 ms.
* pulse stretch (optional): after an active wheel command turns off, the last non-zero torque is
  held for ``pulse_stretch_s`` of sim time. Models earlier real-robot onset relative to the sim
  relay lag (``tau_sim - tau_real`` ~11-19 ms) plus executor pulse-end jitter (~0.4-2 ms). Defaults
  to 0 when omitted from a v1 ranges file so existing configs stay byte-identical.

No MuJoCo import here, so everything is testable offline. Ranges live in a JSON file
(``configs/wheel_dr/ugrp1_fa7_placeholder.json``); until the short-pulse bench is run they are
FA-7 placeholders, not measurements.
"""
from __future__ import annotations

import dataclasses
import json
import math
import os
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import numpy as np

SCHEMA_RANGES = 'ugrp.wheel_dr_ranges.v1'
SCHEMA_PARAMS = 'ugrp.wheel_dr_params.v1'
ENV_CONFIG = 'UGRP_WHEEL_DR_CONFIG'
FORWARD = np.array([1., 1., 1., 1.])
LEFT = np.array([-1., 1., 1., -1.])
YAW_LEFT = np.array([-1., 1., -1., 1.])
DIAG = LEFT * YAW_LEFT  # (1, 1, -1, -1): moves nothing, makes strafe -> yaw coupling
MOTIONS = ('drive', 'strafe', 'rotate')
RANGE_KEYS = ('gain_drive', 'gain_strafe', 'gain_rotate', 'leak_lateral', 'leak_yaw',
              'leak_strafe_yaw', 'deadband_start_fraction', 'dead_time_s')
OPTIONAL_RANGE_KEYS = ('pulse_stretch_s',)
KINETIC_FRACTION = 0.1 / 1.2  # v7: no_load_current_a / stall_current_a
MAX_LEAK_SUM = 0.9  # |mL|+|mY|+|mD| must stay below 1 so no wheel gain turns negative
MAX_PULSE_STRETCH_S = 0.10  # guard against unit mistakes (e.g. ms passed as s)
_SIGN_PATTERNS = {'drive': FORWARD, 'strafe': LEFT, 'rotate': YAW_LEFT}
CONFIG_DIR = Path(__file__).resolve().parents[1] / 'configs' / 'wheel_dr'
PRESETS = {
    'ugrp1_fa7_placeholder': 'ugrp1_fa7_placeholder.json',
    'ras2_forward_run4_20261205': 'ras2_forward_run4_20261205.json',
    'measured_ras2_ugrp1_20261205': 'measured_ras2_ugrp1_20261205.json',
}


@dataclass(frozen=True)
class WheelDRRanges:
    """Closed ranges (lo, hi), one per randomized quantity, plus where they came from."""
    ranges: Mapping[str, tuple[float, float]]
    basis: Mapping[str, str]
    targets: tuple = ()
    robot: str = 'unknown'
    status: str = 'unknown'

    def __post_init__(self):
        missing = [k for k in RANGE_KEYS if k not in self.ranges]
        allowed = set(RANGE_KEYS) | set(OPTIONAL_RANGE_KEYS)
        extra = [k for k in self.ranges if k not in allowed]
        if missing or extra:
            raise ValueError(f'wheel DR ranges: missing {missing}, unknown {extra}')
        for key, (lo, hi) in self.ranges.items():
            if not (math.isfinite(lo) and math.isfinite(hi) and lo <= hi):
                raise ValueError(f'wheel DR range {key} must satisfy lo <= hi, got {(lo, hi)}')
        for key in ('gain_drive', 'gain_strafe', 'gain_rotate'):
            if self.ranges[key][0] <= 0.0:
                raise ValueError(f'{key} must stay positive')
        lo, hi = self.ranges['deadband_start_fraction']
        if not KINETIC_FRACTION < lo or hi >= 1.0:
            raise ValueError('deadband_start_fraction must lie in (kinetic fraction, 1)')
        if self.ranges['dead_time_s'][0] < 0.0:
            raise ValueError('dead_time_s must be >= 0')
        if 'pulse_stretch_s' in self.ranges:
            slo, shi = self.ranges['pulse_stretch_s']
            if slo < 0.0 or shi > MAX_PULSE_STRETCH_S:
                raise ValueError(f'pulse_stretch_s must lie in [0, {MAX_PULSE_STRETCH_S}], got {(slo, shi)}')
        worst = sum(max(abs(self.ranges[k][0]), abs(self.ranges[k][1]))
                    for k in ('leak_lateral', 'leak_yaw', 'leak_strafe_yaw'))
        if worst > MAX_LEAK_SUM:
            raise ValueError(f'sum of maximum leaks {worst:.2f} > {MAX_LEAK_SUM}: wheel gains could turn negative')


@dataclass(frozen=True)
class WheelDRParams:
    """One episode's draw. Everything is a plain float so it can be logged and replayed."""
    seed: int
    robot_id: str
    gain_drive: float
    gain_strafe: float
    gain_rotate: float
    leak_lateral: float
    leak_yaw: float
    leak_strafe_yaw: float
    start_fraction: float
    dead_time_s: float
    pulse_stretch_s: float = 0.0

    def class_gain(self, motion: str) -> float:
        return {'drive': self.gain_drive, 'strafe': self.gain_strafe, 'rotate': self.gain_rotate}[motion]

    def mismatch(self) -> np.ndarray:
        return (1.0 + self.leak_lateral * LEFT + self.leak_yaw * YAW_LEFT
                + self.leak_strafe_yaw * DIAG)

    def wheel_gains(self, motion: str) -> np.ndarray:
        return self.class_gain(motion) * self.mismatch()

    def record(self) -> dict:
        d = dataclasses.asdict(self)
        d['schema'] = SCHEMA_PARAMS
        return d


# --- ranges file -------------------------------------------------------------------------------

def list_presets() -> tuple[str, ...]:
    """Return available named Wheel DR presets in deterministic order."""
    return tuple(PRESETS)


def preset_path(name: str) -> Path:
    """Resolve a named Wheel DR preset to its JSON path under configs/wheel_dr/."""
    if name not in PRESETS:
        raise KeyError(f'unknown wheel DR preset {name!r}; available: {sorted(PRESETS)}')
    return CONFIG_DIR / PRESETS[name]


def load_ranges(source) -> WheelDRRanges:
    """Read a ranges JSON (preset name, path, or already parsed mapping)."""
    if isinstance(source, WheelDRRanges):
        return source
    if isinstance(source, Mapping):
        data = source
    else:
        path = preset_path(source) if isinstance(source, str) and source in PRESETS else Path(source)
        data = json.loads(path.read_text())
    if data.get('schema') != SCHEMA_RANGES:
        raise ValueError(f"wheel DR ranges: schema must be {SCHEMA_RANGES!r}")
    ranges, basis = {}, {}
    for key, row in data['ranges'].items():
        ranges[key] = (float(row['lo']), float(row['hi']))
        basis[key] = str(row.get('basis', ''))
        if not basis[key]:
            raise ValueError(f'wheel DR range {key} needs a non-empty basis (source of the number)')
    return WheelDRRanges(ranges=ranges, basis=basis, targets=tuple(data.get('targets', ())),
                         robot=str(data.get('robot', 'unknown')), status=str(data.get('status', 'unknown')))


def sample_params(ranges: WheelDRRanges, seed: int, robot_id: str = 'r1') -> WheelDRParams:
    """Deterministic per-episode draw: same (seed, robot_id) -> same parameters on any machine."""
    seq = np.random.SeedSequence([int(seed) & 0xFFFFFFFF, zlib.crc32(robot_id.encode()) & 0xFFFFFFFF])
    rng = np.random.Generator(np.random.PCG64(seq))
    # Draw core RANGE_KEYS in canonical order first so configs without optional keys stay bit-identical.
    draw = {key: float(rng.uniform(*ranges.ranges[key])) for key in RANGE_KEYS}
    pulse_stretch_s = (float(rng.uniform(*ranges.ranges['pulse_stretch_s']))
                       if 'pulse_stretch_s' in ranges.ranges else 0.0)
    return WheelDRParams(
        seed=int(seed), robot_id=str(robot_id),
        gain_drive=draw['gain_drive'], gain_strafe=draw['gain_strafe'], gain_rotate=draw['gain_rotate'],
        leak_lateral=draw['leak_lateral'], leak_yaw=draw['leak_yaw'],
        leak_strafe_yaw=draw['leak_strafe_yaw'],
        start_fraction=draw['deadband_start_fraction'], dead_time_s=draw['dead_time_s'],
        pulse_stretch_s=pulse_stretch_s)


# --- runtime filter ----------------------------------------------------------------------------

def classify_signs(command) -> str | None:
    """'drive'/'strafe'/'rotate' when all four wheels run in a pure pattern, else None."""
    s = np.sign(np.asarray(command, dtype=float))
    if not np.all(s != 0.0):
        return None
    for motion, pattern in _SIGN_PATTERNS.items():
        if np.array_equal(s, pattern) or np.array_equal(s, -pattern):
            return motion
    return None


class WheelDR:
    """Stateful filter for one world. ``step`` replaces ``drive_parameters.command_step``."""

    def __init__(self, params_by_robot: Mapping[str, WheelDRParams] | WheelDRParams, *,
                 default_robot: str | None = None):
        if isinstance(params_by_robot, WheelDRParams):
            default_robot = default_robot or params_by_robot.robot_id
            params_by_robot = {params_by_robot.robot_id: params_by_robot}
        self.params = dict(params_by_robot)
        if not self.params:
            raise ValueError('WheelDR needs at least one parameter set')
        self.default_robot = default_robot
        self._relay_cache: dict = {}
        self.reset()

    def reset(self) -> None:
        self._onset = {}
        self._sign = {}
        self._motion = {}
        self._off_time = {}
        self._held_eff = {}
        self._last_eff = {}

    def _params_for(self, rid: str) -> WheelDRParams:
        if rid in self.params:
            return self.params[rid]
        if self.default_robot is not None:
            return self.params[self.default_robot]
        raise KeyError(f'no wheel DR parameters for robot {rid!r}')

    def _relay(self, base, start_fraction: float):
        inner = getattr(base, 'original', base)  # unwrap the exact-speedup cache wrapper
        key = (id(inner), start_fraction)
        relay = self._relay_cache.get(key)
        if relay is None:
            if not dataclasses.is_dataclass(inner):
                raise TypeError('wheel DR needs the dataclass DriveParameters (or its cache wrapper)')
            relay = dataclasses.replace(inner, start_fraction=start_fraction)
            self._relay_cache[key] = relay
        return relay

    def step(self, rid: str, t: float, command, previous_state, base_params):
        """Return (effective torque fraction per wheel, new relay state) for one physics tick."""
        p = self._params_for(rid)
        command = np.asarray(command, dtype=float)
        relay = self._relay(base_params, p.start_fraction)
        effective, state = relay.command_step(command, previous_state)
        # motion class, latched until every wheel is off
        sign = np.sign(command)
        if not np.any(sign):
            self._motion[rid] = None
        else:
            cls = classify_signs(command)
            if cls is not None:
                self._motion[rid] = cls
            elif self._motion.get(rid) is None:
                self._motion[rid] = 'drive'  # partial pattern from rest: mixed, treated as drive
        motion = self._motion.get(rid) or 'drive'
        effective = np.clip(np.asarray(effective, dtype=float) * p.wheel_gains(motion), -1.0, 1.0)
        # dead time per wheel: counted from the tick the wheel's command turned on or flipped sign
        onset = self._onset.setdefault(rid, np.full(4, np.nan))
        last = self._sign.setdefault(rid, np.zeros(4))
        turned_on = (sign != 0.0) & (sign != last)
        onset[turned_on] = t
        onset[sign == 0.0] = np.nan
        self._sign[rid] = sign
        if p.dead_time_s > 0.0:
            waiting = np.isfinite(onset) & ((t - onset) < p.dead_time_s - 1e-9)
            effective = np.where(waiting, 0.0, effective)
        if p.pulse_stretch_s > 0.0:
            off_time = self._off_time.setdefault(rid, np.full(4, np.nan))
            held_eff = self._held_eff.setdefault(rid, np.zeros(4))
            last_eff = self._last_eff.setdefault(rid, np.zeros(4))
            active = sign != 0.0
            off_time[active] = np.nan
            held_eff[active] = 0.0
            last_eff[active] = effective[active]
            just_off = (~active) & (last != 0.0)
            start_stretch = just_off & (last_eff != 0.0)
            off_time[start_stretch] = t
            held_eff[start_stretch] = last_eff[start_stretch]
            last_eff[just_off] = 0.0
            stretching = (~active) & np.isfinite(off_time) & ((t - off_time) < p.pulse_stretch_s - 1e-9)
            effective = np.where(stretching, held_eff, effective)
            expired = (~active) & np.isfinite(off_time) & (~stretching)
            off_time[expired] = np.nan
            held_eff[expired] = 0.0
        return effective, state

    def record(self) -> dict:
        return {'schema': SCHEMA_PARAMS, 'robots': {rid: p.record() for rid, p in sorted(self.params.items())}}


def make_wheel_dr(spec: Any, *, seed: int, robot_ids=('r1', 'r2', 'r3')) -> WheelDR | None:
    """Build the filter for one episode, or None when the flag is off.

    ``spec`` may be None (then ``UGRP_WHEEL_DR_CONFIG`` is read; unset means off), a ranges file
    path or mapping or ``WheelDRRanges`` (drawn per episode from ``seed``), or ``WheelDRParams``
    (fixed, for tests and for re-running a recorded episode).
    """
    if spec is None:
        env = os.environ.get(ENV_CONFIG, '').strip()
        if not env:
            return None
        spec = env
    if isinstance(spec, WheelDRParams):
        return WheelDR({spec.robot_id: spec}, default_robot=spec.robot_id)
    if isinstance(spec, WheelDR):
        return spec
    ranges = load_ranges(spec)
    return WheelDR({rid: sample_params(ranges, seed, rid) for rid in robot_ids}, default_robot=robot_ids[0])
