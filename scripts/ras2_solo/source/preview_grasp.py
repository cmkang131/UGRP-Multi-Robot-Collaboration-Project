"""Replay ACT on saved camera images and record its proposed actions locally."""

import argparse
import hashlib
import json
from pathlib import Path
import time

import torch

from front_axle_fit import LEGACY, ORIGIN, PIXEL, corrected_xy, load_profile, read_capture
from run import GraspActor, OwnHistory, ROOT, contract


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--front-axle-fit', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Output already exists')
    captured, capture_hash = read_capture(args.run)
    pose = captured['hardware']['pose']
    raw = args.front_axle_fit.read_bytes()
    kind = json.loads(raw).get('input_kind', LEGACY)
    correction = load_profile(raw, captured['host'], pose, captured['camera_fit_sha256'],
                              captured.get('detector_sha256'))
    torch.set_num_threads(4)
    actor = GraspActor.load(ROOT / 'runtime' / 'actor', device='cpu')
    if actor.image_frontend != 'seg5_v1':
        raise ValueError('Expected the published seg5_v1 frontend')
    previews = []
    for frame in captured['frames']:
        if frame['placement'] != 'center':
            continue
        blob = frame['selected']
        xy_input = ([blob['cx'], blob['cy']] if blob is not None else None) if kind == PIXEL else frame['calibrated_xy_cm']
        if xy_input is None:
            continue
        name = frame['jpeg']
        if Path(name).name != name:
            raise ValueError(f'Invalid JPEG filename: {name}')
        jpeg = (args.run.parent / name).read_bytes()
        if hashlib.sha256(jpeg).hexdigest() != frame['sha256']:
            raise ValueError(f'JPEG checksum mismatch: {name}')
        xy, in_bounds = corrected_xy(xy_input, correction)
        now = float(frame['received_monotonic_s'])
        initial = {'t': now, 'wheels': [0.] * 4, 'duration_s': [0.] * 4, 'pwm': pose}
        history = OwnHistory('r1', f'{captured["host"]}-preview-{name}', initial)
        observation, pixels, _ = history.observe(now, jpeg, skill='grasp', object_kind='red', role='west')
        started = time.perf_counter()
        proposed = actor.predict(observation, pixels)
        elapsed = time.perf_counter() - started
        decoded = [contract.decode_action(row) for row in proposed]
        previews.append({'frame': name, 'front_axle_xy_cm': xy, 'in_training_bounds': in_bounds,
                         'chunk_shape': [len(proposed), len(proposed[0])], 'inference_s': elapsed,
                         'proposed_steps_with_wheel_motion': sum(any(step['wheels']) for step in decoded),
                         'decoded_actions': decoded})
    if not previews:
        raise ValueError('No centered cube images with a position estimate')
    result = {'status': 'offline_actor_preview', 'coordinate_origin': ORIGIN,
              'camera_capture_sha256': capture_hash, 'front_axle_profile_sha256': hashlib.sha256(raw).hexdigest(),
              'actor': 'solo-act-model-gseg-step4000', 'motion_commands_sent': 0, 'physical_grasp_tested': False,
              'previews': previews}
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write('\n')
    print(f'{len(previews)} ACT previews saved to {args.output}')
    print('Chunk shape:', previews[0]['chunk_shape'])
    print('Steps proposing wheel motion:', [row['proposed_steps_with_wheel_motion'] for row in previews])


if __name__ == '__main__':
    main()
