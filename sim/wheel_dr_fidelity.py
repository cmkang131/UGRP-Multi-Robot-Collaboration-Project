"""Offline check: do randomized pulses cover the target (real) displacements? No MuJoCo.

What is checked and what is not
-------------------------------
The v7 world needs MuJoCo, which is not installed on the Oracle host. This module therefore uses a
*surrogate* pulse model, calibrated on the sim reference table
(``experiments/2026-11-19-sim2real-dr/sim_pulse_reference.jsonl``), and runs the real sampler and
the real per-wheel gain/leak/deadband/dead-time arithmetic of ``sim.wheel_dynamics_dr`` through it:

    displacement_k = S_k * mode_k * max(0, T + pulse_stretch - tau_k - dead_time)  (k = forward, lateral, yaw)

where ``mode_k`` is the mixed wheel torque (after relay, gains, leak) projected on the body mode
and ``S_k, tau_k`` are fitted per motion on the 0.10 s and 0.15 s rows at wheel value 0.35.

This validates the sampler and the DR arithmetic. It does NOT validate MuJoCo behaviour:
the sim table is not monotonic at 0.05 s (value 0.35 gives 0.16 mm, 0.33 gives 5.5 mm, sd 4 mm),
so pulses shorter than 0.10 s are an extrapolation here. Targets are therefore only defined at 0.10 s.
``scripts/wheel_dr_pulse_check.py`` repeats the measurement in the real sim on a machine with MuJoCo
and ``compare_rows`` judges those rows with the same criterion.
"""
from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path

import numpy as np

from sim.wheel_dynamics_dr import (DIAG, FORWARD, KINETIC_FRACTION, LEFT, YAW_LEFT, WheelDRParams,
                                   WheelDRRanges, load_ranges, sample_params)

REFERENCE_VALUE = 0.35  # wheel value the teacher issues
START_NOMINAL = 0.325  # v7 DriveParameters.start_fraction
_REF_DIRECTION = {'drive': 'forward', 'strafe': 'left', 'rotate': 'yaw_left'}
_MOTION_PATTERN = {'drive': FORWARD, 'strafe': LEFT, 'rotate': YAW_LEFT}
_MODE_AXES = (FORWARD, LEFT, YAW_LEFT)
_AXIS_FIELD = {'drive': 'forward_mm', 'strafe': 'lateral_mm', 'rotate': 'dyaw_rad'}
CENTRAL = (2.5, 97.5)  # target must not be a tail event of the DR distribution
MIN_VALID_PULSE_S = 0.10  # shortest pulse with a stable sim reference (0.05 s rows are stick-slip noise)


def load_reference(path) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


def calibrate(rows, value: float = REFERENCE_VALUE) -> dict:
    """Per motion: S (units per unit mode torque per s) and tau (s), from the 0.10 / 0.15 s means."""
    nominal_mode = value - KINETIC_FRACTION
    cal = {}
    for motion, direction in _REF_DIRECTION.items():
        field = _AXIS_FIELD[motion]
        mean = {}
        for t in (0.10, 0.15):
            vals = [r[field] for r in rows if r['direction'] == direction and abs(r['value'] - value) < 1e-9
                    and abs(r['pulse_s'] - t) < 1e-9]
            if not vals:
                raise ValueError(f'reference has no rows for {direction} value {value} pulse {t}')
            mean[t] = float(np.mean(vals))
        slope = (mean[0.15] - mean[0.10]) / 0.05
        tau = 0.10 - mean[0.10] / slope
        cal[motion] = {'S': slope / nominal_mode, 'tau_s': tau, 'mean_0.10': mean[0.10], 'mean_0.15': mean[0.15]}
    return cal


def surrogate_pulse(params: WheelDRParams | None, motion: str, duration_s: float, cal: dict,
                    value: float = REFERENCE_VALUE, direction: float = 1.0) -> dict:
    """Body displacement (forward mm, lateral mm, yaw rad) of one pulse from rest."""
    start = START_NOMINAL if params is None else params.start_fraction
    gains = np.ones(4) if params is None else params.wheel_gains(motion)
    dead = 0.0 if params is None else params.dead_time_s
    stretch = 0.0 if params is None else params.pulse_stretch_s
    level = (value - KINETIC_FRACTION) if value > start else 0.0
    wheel = direction * _MOTION_PATTERN[motion] * level * gains
    out = []
    for axis, key in zip(_MODE_AXES, ('drive', 'strafe', 'rotate')):
        mode = float(np.dot(axis, wheel)) / 4.0
        c = cal[key]
        out.append(c['S'] * mode * max(0.0, duration_s + stretch - c['tau_s'] - dead))
    return {'forward_mm': out[0], 'lateral_mm': out[1], 'dyaw_rad': out[2]}


def episode_table(ranges: WheelDRRanges, cal: dict, motions=('drive', 'strafe', 'rotate'),
                  durations=(0.10, 0.15), n: int = 4000, seed: int = 20261205) -> dict:
    """Percentiles of the surrogate displacement over n randomized episodes."""
    params = [sample_params(ranges, seed + i, 'r1') for i in range(n)]
    table = {}
    for motion in motions:
        for t in durations:
            rows = [surrogate_pulse(p, motion, t, cal) for p in params]
            table[(motion, t)] = {k: np.array([r[k] for r in rows]) for k in rows[0]}
    return table


def _quantity(table, motion, t, name):
    d = table[(motion, t)]
    if name == 'forward_mm':
        return d['forward_mm']
    if name == 'lateral_mm':
        return d['lateral_mm']
    if name == 'dyaw_rad':
        return d['dyaw_rad']
    if name == 'lateral_ratio':  # lateral displacement per mm of forward displacement
        return d['lateral_mm'] / np.where(np.abs(d['forward_mm']) < 1e-9, np.nan, d['forward_mm'])
    raise ValueError(f'unknown target quantity {name!r}')


def check_targets(ranges: WheelDRRanges, cal: dict, n: int = 4000, seed: int = 20261205, allow_short: bool = False) -> list[dict]:
    """One row per target: where it falls in the DR distribution and whether it is covered.

    ``allow_short``: also judge targets below 0.10 s. The surrogate is then an extrapolation of the sim's 0.10/0.15 s response (rows say
    ``extrapolated``): it checks the DR arithmetic against the measured table, not the behaviour of MuJoCo at short pulses.
    """
    short = [t['id'] for t in ranges.targets if t['pulse_s'] < MIN_VALID_PULSE_S - 1e-9]
    if short and not allow_short:
        raise ValueError(f'surrogate is only valid from {MIN_VALID_PULSE_S} s (sim stick-slip below): {short}')
    table = episode_table(ranges, cal, durations=sorted({t['pulse_s'] for t in ranges.targets}), n=n, seed=seed)
    out = []
    for t in ranges.targets:
        values = _quantity(table, t['motion'], t['pulse_s'], t['quantity'])
        values = values[np.isfinite(values)]
        lo, hi = np.percentile(values, CENTRAL)
        pct = float((values <= t['value']).mean() * 100.0)
        covered = bool(lo <= t['value'] <= hi)
        band = t.get('band')
        in_band = None if band is None else float(((values >= t['value'] - band) & (values <= t['value'] + band)).mean())
        median = float(np.median(values))
        out.append({'id': t['id'], 'motion': t['motion'], 'pulse_s': t['pulse_s'], 'quantity': t['quantity'],
                    'target': t['value'], 'dr_p2.5': float(lo), 'dr_median': median,
                    'dr_p97.5': float(hi), 'target_percentile': pct, 'covered': covered,
                    'median_within_band': None if band is None else bool(abs(median - t['value']) <= band),
                    'extrapolated': bool(t['pulse_s'] < MIN_VALID_PULSE_S - 1e-9),
                    'fraction_in_target_band': in_band, 'suspect': bool(t.get('suspect', False)),
                    'source': t.get('source', '')})
    return out


def compare_rows(rows, ranges: WheelDRRanges) -> list[dict]:
    """Judge rows measured in the real sim (``scripts/wheel_dr_pulse_check.py``) with the same criterion.

    ``rows``: dicts with direction (forward|left|yaw_left), pulse_s, forward_mm, lateral_mm, dyaw_rad.
    """
    by = defaultdict(list)
    for r in rows:
        by[(r['direction'], round(r['pulse_s'], 4))].append(r)
    out = []
    for t in ranges.targets:
        group = by.get((_REF_DIRECTION[t['motion']], round(t['pulse_s'], 4)), [])
        if not group:
            out.append({'id': t['id'], 'covered': None, 'suspect': bool(t.get('suspect', False)),
                        'why': 'no rows for this pulse'})
            continue
        f = np.array([g['forward_mm'] for g in group])
        lat = np.array([g['lateral_mm'] for g in group])
        yaw = np.array([g['dyaw_rad'] for g in group])
        vals = {'forward_mm': f, 'lateral_mm': lat, 'dyaw_rad': yaw,
                'lateral_ratio': lat / np.where(np.abs(f) < 1e-9, np.nan, f)}[t['quantity']]
        vals = vals[np.isfinite(vals)]
        lo, hi = np.percentile(vals, CENTRAL)
        out.append({'id': t['id'], 'n': int(len(vals)), 'p2.5': float(lo), 'median': float(np.median(vals)),
                    'p97.5': float(hi), 'target': t['value'], 'covered': bool(lo <= t['value'] <= hi),
                    'suspect': bool(t.get('suspect', False))})
    return out


def format_report(rows: list[dict]) -> str:
    head = ('| target | motion | pulse s | target | DR P2.5 | DR median | DR P97.5 | covered | median in band | suspect |\n'
            '|---|---|---|---|---|---|---|---|---|---|\n')
    mark = {True: 'yes', False: 'NO', None: ''}
    body = ''.join(
        f"| {r['id']} | {r['motion']} | {r['pulse_s']:.2f} | {r['target']:.4g} | {r['dr_p2.5']:.4g} | "
        f"{r['dr_median']:.4g} | {r['dr_p97.5']:.4g} | {'yes' if r['covered'] else 'NO'} | {mark[r['median_within_band']]} | "
        f"{'yes' if r['suspect'] else ''} |\n" for r in rows)
    return head + body


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--ranges', default='configs/wheel_dr/ugrp1_fa7_placeholder.json')
    ap.add_argument('--reference', default='experiments/2026-11-19-sim2real-dr/sim_pulse_reference.jsonl')
    ap.add_argument('-n', type=int, default=4000)
    ap.add_argument('--out', default='')
    ap.add_argument('--allow-short-pulses', action='store_true',
                    help='also judge targets below 0.10 s (surrogate extrapolation, rows are marked extrapolated)')
    a = ap.parse_args(argv)
    ranges = load_ranges(a.ranges)
    cal = calibrate(load_reference(a.reference))
    rows = check_targets(ranges, cal, n=a.n, allow_short=a.allow_short_pulses)
    report = {'ranges_status': ranges.status, 'surrogate': cal, 'n_episodes': a.n, 'targets': rows,
              'scope': 'surrogate pulse model on the sim reference table; not MuJoCo'}
    print(format_report(rows))
    if a.out:
        Path(a.out).write_text(json.dumps(report, indent=2, default=float))
    bad = [r['id'] for r in rows if not r['covered'] and not r['suspect']]
    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(main())
