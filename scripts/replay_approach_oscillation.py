#!/usr/bin/env python3
"""Offline replay of a recorded real-robot approach (approach-trace.json + rgb frames) through the approach logic.

Open loop: the recorded frames do not depend on what the new logic would have commanded, so this cannot show that a
closed loop converges. It answers two narrower questions about a recorded hunting run (ras2-pick-06, 2026-12-05):

 1. watchdog: fed the pulses and arm postures the old logic actually executed, when does the oscillation watchdog fire?
 2. decisions: with the odometry and the arm posture at capture time restored from the record for every frame, what does
    the current logic decide (arm posture, wheel pulse)? Counts tilt reversals and forward/back reversals of those
    decisions in every 3 s window and in total, next to the same counts of the recorded (old) decisions.

Usage: replay_approach_oscillation.py RUN_DIR [--calibration configs/real_robot/ras2.json] [--lag 4]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'solo_pipeline'))


def _load_core():
    path = ROOT / 'solo_pipeline' / 'harness' / 'approach_survey_v1_parts' / 'approach_core.py'
    spec = importlib.util.spec_from_file_location('approach_core_replay', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _reversals(seq):
    seq = [s for s in seq if s]
    return sum(1 for a, b in zip(seq, seq[1:]) if a != b)


def _windowed_max(events, ticks, window):
    """Largest number of sign reversals inside any `window` consecutive ticks. events: {tick: sign}."""
    best = 0
    for lo in range(0, ticks):
        seq = [events[t] for t in range(lo, lo + window) if t in events]
        best = max(best, _reversals(seq))
    return best


def _recorded_events(trace):
    tilt, pulse = {}, {}
    prev = None
    for r in trace:
        p3 = r['posture']['3']
        if prev is not None and abs(p3 - prev) >= 40:
            tilt[r['tick']] = 1 if p3 > prev else -1
        prev = p3
        pl = r.get('pulse')
        if pl and pl[0] == 'fwd':
            pulse[r['tick']] = 1 if pl[1] > 0 else -1
    return tilt, pulse


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('run')
    ap.add_argument('--calibration', default=str(ROOT / 'configs' / 'real_robot' / 'ras2.json'))
    ap.add_argument('--lag', type=int, default=4, help='camera frames trail the arm commands by this many ticks')
    ap.add_argument('--frame-offset', type=int, default=18, help='rgb index = trace tick + this')
    ap.add_argument('--out', default=None)
    args = ap.parse_args()

    from real_robot.adapter import Sim2RealAdapter
    from harness import grasp_act_contract as contract

    run = Path(args.run)
    trace = json.loads((run / 'approach-trace.json').read_text())
    summary = json.loads((run / 'summary.json').read_text())
    hint = summary['approach']['handoff_hint']
    adapter = Sim2RealAdapter.from_file(args.calibration)
    core = _load_core()
    window = core.OSC_WINDOW_TICKS
    out = {'run': str(run), 'calibration': args.calibration, 'ticks': len(trace),
           'vision_env': adapter.vision_env()}

    with adapter.vision_context():
        # 1. watchdog on the recorded executed behaviour
        wd = core.ApproachServo('red', contract, hint)
        fired = None
        prev_p3 = None
        for r in trace:
            pulse = r.get('pulse')
            pulse = tuple(pulse) if pulse and pulse[0] == 'fwd' else None
            wd.posture = {**wd.posture, 3: r['posture']['3']}
            why = wd._osc_check(r['tick'], pulse, prev_p3)
            prev_p3 = r['posture']['3']
            if why:
                fired = {'tick': r['tick'], 't_s': round(r['tick'] * core.PERIOD_S, 1), 'why': why}
                break
        first_rev = next((r['tick'] for r in trace if r['tick'] > 40 and r['state'] == 'held'), None)
        out['watchdog_on_recorded_commands'] = {
            'fired': fired, 'first_held_tick_after_arrival_at_near_range': first_rev,
            'seconds_from_first_held_tick': (None if not fired or first_rev is None
                                             else round((fired['tick'] - first_rev) * core.PERIOD_S, 1))}

        # 2. decisions of the current logic on the recorded frames, state restored from the record
        servo = core.ApproachServo('red', contract, hint)
        tilt_new, pulse_new = {}, {}
        rows = []
        prev_new_p3 = None
        watchdog = None
        for k, r in enumerate(trace):
            jpg = (run / 'rgb' / f'{k + args.frame_offset:05d}.jpg').read_bytes()
            servo.pos = [r['odo'][0], r['odo'][1]]
            servo.yaw = r['odo'][2]
            cap = trace[max(0, k - args.lag)]['posture']
            servo.posture = {**servo.posture, 3: cap['3'], 4: cap['4']}
            servo.step(jpg, r['t'])
            new_post = dict(servo.posture)
            last = servo.trace[-1] if servo.trace else {}
            if prev_new_p3 is not None and abs(new_post[3] - prev_new_p3) >= 40:
                tilt_new[k] = 1 if new_post[3] > prev_new_p3 else -1
            prev_new_p3 = new_post[3]
            pl = last.get('pulse')
            if pl and pl[0] == 'fwd':
                pulse_new[k] = 1 if pl[1] > 0 else -1
            rows.append({'tick': k, 'old_posture3': r['posture']['3'], 'new_posture3': new_post[3],
                         'old_state': r['state'], 'new_state': last.get('state'),
                         'old_d_hat': r.get('d_hat_m'), 'new_d_hat': last.get('d_hat_m'),
                         'old_pulse': r.get('pulse'), 'new_pulse': last.get('pulse')})
            if servo.arrived and servo.reason == 'approach_oscillation':
                watchdog = {'tick': k, 'why': servo.oscillation['why']}
                break
            if servo.arrived:
                out['arrived_reason'] = servo.reason
                break
        n = len(rows)
        tilt_old, pulse_old = _recorded_events(trace[:n])      # the same ticks as the new decisions
        out['decision_replay'] = {
            'ticks_replayed': n,
            'old': {'tilt_steps': len(tilt_old), 'tilt_reversals_total': _reversals([tilt_old[t] for t in sorted(tilt_old)]),
                    'tilt_reversals_worst_3s': _windowed_max(tilt_old, n, window),
                    'fwd_pulses': len(pulse_old), 'fwd_pulse_reversals_total': _reversals([pulse_old[t] for t in sorted(pulse_old)])},
            'new': {'tilt_steps': len(tilt_new), 'tilt_reversals_total': _reversals([tilt_new[t] for t in sorted(tilt_new)]),
                    'tilt_reversals_worst_3s': _windowed_max(tilt_new, n, window),
                    'fwd_pulses': len(pulse_new), 'fwd_pulse_reversals_total': _reversals([pulse_new[t] for t in sorted(pulse_new)])},
            'watchdog': watchdog,
            'arrival': servo.arrival,
            'old_run_ticks_total': len(trace),
            'commit_events': servo.commit_events[:20],
        }
        out['rows_sample'] = rows[-12:]
    text = json.dumps(out, indent=1)
    if args.out:
        Path(args.out).write_text(text)
    print(text)


if __name__ == '__main__':
    main()
