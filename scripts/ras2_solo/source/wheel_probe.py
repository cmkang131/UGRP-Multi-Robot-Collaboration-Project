"""Measure chassis displacement from individual, supervised wheel pulses."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
from statistics import median
import time

from calibrate import motion_measurement
from pi_bridge import validate
import run


PATTERNS = {
    'forward': (1, 1, 1, 1),
    'turn_left': (-1, 1, -1, 1),
    'strafe_left': (-1, 1, 1, -1),
}
SPEED = 35
PULSE_S = .10


def pulse(args, folder, pattern, trial, save):
    folder.mkdir()
    link = run.Link(args.host, args.user, folder, True, 10, args.expected_host)
    try:
        trial['hardware'] = link.ready
        if not link.ready.get('probe', {}).get('ok'):
            raise RuntimeError('Board probe failed')
        # Use the bridge's own servo targets so this command leaves the arm stationary.
        request, _ = run.board_command({
            't': 0., 'wheels': [sign * SPEED / 100 for sign in pattern],
            'duration_s': [PULSE_S] * 4, 'pwm': link.ready.get('pose', {}),
        }, SPEED)
        validate(request)
        trial['request'] = request
        trial['status'] = 'sending'
        save()
        accepted = link.request(request)
        trial['accepted'] = accepted
        time.sleep(.25)
        stopped = link.request({'op': 'stop'})
        if stopped.get('stopped') is not True:
            raise RuntimeError('Wheel stop was not confirmed')
        trial['stop_confirmed'] = True
        save()
        if any(accepted.get(key) != request[key] for key in ('motors', 'duration_s', 'pwm')):
            raise RuntimeError('Pi acknowledgement differs from the wheel pulse request')
    finally:
        link.close()


def summarize(trials):
    results = {}
    for mode in PATTERNS:
        values = [t['measurement'] for t in trials if t['mode'] == mode and t.get('measurement')]
        stats = {'count': len(values)}
        for field, key, factor in (('x_cm', 'dx_forward_m', 100), ('y_cm', 'dy_left_m', 100),
                                   ('yaw_degrees', 'dyaw_rad', 180 / math.pi)):
            samples = [factor * value[key] for value in values]
            if samples:
                stats[field] = dict(median=median(samples), min=min(samples), max=max(samples))
        results[mode] = stats
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    parser.add_argument('--user', required=True)
    parser.add_argument('--expected-host', choices=('ras1', 'ras2', 'ugrp1'), required=True)
    parser.add_argument('--repeats', type=int, choices=range(1, 6), default=3)
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*', args.host):
        parser.error('Invalid robot address')
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]*', args.user):
        parser.error('Invalid SSH username')
    output = run.ROOT / 'wheel-calibrations' / args.expected_host / time.strftime('%Y%m%d-%H%M%S')
    output.mkdir(parents=True, exist_ok=False)
    trials = []
    report = {'status': 'running', 'host': args.expected_host, 'address': args.host,
              'speed_driver_units': SPEED, 'pulse_s': PULSE_S, 'repeats_per_mode': args.repeats,
              'source_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              'calibration_applied': False, 'trials': trials}

    def save():
        pending = output / 'result.tmp'
        pending.write_text(json.dumps(report, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        pending.replace(output / 'result.json')

    def measure():
        while True:
            try:
                return motion_measurement(input('Measured x_cm,y_cm,yaw_degrees (or SKIP): '))
            except ValueError:
                print('Enter three measured numbers separated by commas, or SKIP.', flush=True)

    try:
        save()
        print('Mark the chassis midpoint and its heading before EACH pulse. Use a clear, level floor.', flush=True)
        print('Positive: forward x, left y, counterclockwise yaw. Units: cm, cm, degrees.', flush=True)
        for mode, pattern in PATTERNS.items():
            for attempt in range(1, args.repeats + 1):
                label = f'{mode}-{attempt:02d}'
                answer = ''
                while answer not in ('pulse', 'skip'):
                    answer = input(f'{label}: mark, step back, then type PULSE or SKIP: ').strip().lower()
                while answer not in ('pulse', 'skip'):
                    answer = input('Type PULSE or SKIP: ').strip().lower()
                trial = {'mode': mode, 'attempt': attempt, 'measurement': None, 'status': 'skipped'}
                trials.append(trial)
                if answer == 'pulse':
                    trial['status'] = 'connecting'
                    save()
                    pulse(args, output / label, pattern, trial, save)
                    print('Pulse complete. Measure from the marked starting pose.', flush=True)
                    trial['measurement'] = measure()
                    trial['status'] = 'measured' if trial['measurement'] is not None else 'unmeasured'
                save()
        report['status'] = ('measurements_recorded' if any(t['measurement'] is not None for t in trials)
                            else 'no_measurements')
    except BaseException as error:
        report.update(status='interrupted' if isinstance(error, (KeyboardInterrupt, EOFError)) else 'failed',
                      error=str(error))
        raise
    finally:
        report['summary'] = summarize(trials)
        save()
        print(f'Wheel results: {output / "result.json"}', flush=True)


if __name__ == '__main__':
    main()
