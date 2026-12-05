"""Fit a fixed-pose camera model to front-axle cube measurements."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np


ORIGIN = 'front_axle_midpoint'
ROBOTS = ('ras1', 'ras2', 'ugrp1')
PIXEL = 'image_centroid_px'
LEGACY = 'prior_xy_cm'


def signed_pose(pose):
    return {key: pose[key] for key in ('3', '4', '5', '6')}


def read_capture(path):
    raw = path.read_bytes()
    report = json.loads(raw)
    hardware = report['hardware']
    host = report['host']
    if (report['status'] != 'capture_complete' or host not in ROBOTS
            or hardware.get('camera_only') is not True or report.get('motion_commands_sent') != 0
            or hardware.get('host', '').lower().split('.')[0] != host):
        raise ValueError(f'Expected a completed, stationary camera run from one of {ROBOTS}: {path}')
    return report, hashlib.sha256(raw).hexdigest()


def observed_pairs(path, report, kind):
    for frame in report['frames']:
        name = frame['jpeg']
        if Path(name).name != name:
            raise ValueError(f'Invalid frame name: {name}')
        if hashlib.sha256((path.parent / name).read_bytes()).hexdigest() != frame['sha256']:
            raise ValueError(f'Frame checksum mismatch: {name}')
        if frame['measured_xy_cm'] is None:
            if frame['whole_candidates'] != 0:
                raise ValueError(f'Unexpected red target in empty frame: {name}')
            continue
        blob = frame['selected']
        value = ([blob['cx'], blob['cy']] if blob is not None else None) if kind == PIXEL else frame['calibrated_xy_cm']
        if frame['whole_candidates'] != 1 or value is None:
            raise ValueError(f'Expected one valid target estimate: {name}')
        yield value, frame['measured_xy_cm']


def regress(source, target):
    coefficients, _, rank, _ = np.linalg.lstsq(source, target, rcond=None)
    if rank != 3 or not np.isfinite(coefficients).all():
        raise ValueError('Calibrating X/Y requires noncollinear placements')
    return coefficients


def fit(paths):
    setup = None
    provenance, pairs = [], []
    for path in paths:
        capture, digest = read_capture(path)
        if digest in {p['sha256'] for p in provenance}:
            raise ValueError('Duplicate capture run')
        provenance.append({'run': path.parent.name, 'sha256': digest})
        if capture.get('mode') == 'locate':
            raise ValueError('Locate sessions have no measured labels')
        kind = PIXEL if capture.get('mode') == 'labels' else LEGACY
        key = 'detector_sha256' if kind == PIXEL else 'camera_fit_sha256'
        source_hash = capture.get(key)
        if not source_hash or (kind == PIXEL and capture.get('measured_origin') != ORIGIN):
            raise ValueError('Missing source hash or front-axle measurement convention')
        trial = (capture['host'], signed_pose(capture['hardware']['pose']), kind, source_hash)
        if setup is None:
            setup = trial
        if trial != setup:
            raise ValueError('All captures must use the same robot, camera pose and estimation method')
        pairs.extend(observed_pairs(path, capture, kind))
    if not pairs:
        raise ValueError('No calibrated target observations')
    predicted, measured = (np.asarray(group, dtype=float) for group in zip(*pairs))
    if predicted.shape[1:] != (2,) or measured.shape != predicted.shape:
        raise ValueError('Expected planar XY pairs')
    if not np.isfinite(predicted).all() or not np.isfinite(measured).all():
        raise ValueError('XY measurements must be finite')
    placements = np.unique(measured, axis=0)
    if len(placements) < 6:
        raise ValueError('At least six distinct labelled locations are needed')
    design = np.column_stack((predicted, np.ones(len(predicted))))
    groups = [np.all(measured == xy, axis=1) for xy in placements]
    group_design = np.array([np.median(design[group], axis=0) for group in groups])
    weights = regress(group_design, placements)
    held_out = np.empty_like(measured)
    for index, mask in enumerate(groups):
        keep = np.arange(len(groups)) != index
        held_out[mask] = design[mask] @ regress(group_design[keep], placements[keep])

    def errors(values):
        e = np.linalg.norm(values - measured, axis=1)
        return {'median': float(np.median(e)), 'max': float(e.max())}

    host, pose, kind, source_hash = setup
    result = {'status': 'fixed_pose_front_axle_fit', 'host': host, 'coordinate_origin': ORIGIN,
              'axes': 'x forward, y left; units cm; target cube center',
              'input_kind': kind, 'pose_pwm': pose, 'captures': provenance,
              'matrix': weights.tolist(), 'training_bounds_cm': [placements.min(0).tolist(), placements.max(0).tolist()],
              'frames': len(measured), 'placements': len(placements),
              'fit_error_cm': errors(design @ weights),
              'held_out_placement_error_cm': errors(held_out)}
    if kind == PIXEL:
        result['detector_sha256'] = source_hash
    else:
        result.update(base_fit_sha256=source_hash, prior_error_cm=errors(predicted))
    return result


def load_profile(raw, host, pose, base_fit_hash, detector_hash=None):
    profile = json.loads(raw)
    kind = profile.get('input_kind', LEGACY)
    matching_input = (bool(detector_hash) and profile.get('detector_sha256') == detector_hash
                      if kind == PIXEL else kind == LEGACY and bool(base_fit_hash)
                      and profile.get('base_fit_sha256') == base_fit_hash)
    if (profile.get('status') != 'fixed_pose_front_axle_fit' or profile.get('coordinate_origin') != ORIGIN
            or profile.get('host') != host or profile.get('pose_pwm') != signed_pose(pose)
            or not matching_input):
        raise ValueError('Front-axle profile does not match this robot, posture or camera estimator')
    weights, limits = (np.asarray(profile[key], dtype=float)
                       for key in ('matrix', 'training_bounds_cm'))
    if (weights.shape != (3, 2) or limits.shape != (2, 2)
            or not np.isfinite(weights).all() or not np.isfinite(limits).all() or np.any(limits[0] >= limits[1])):
        raise ValueError('Invalid front-axle profile')
    return weights, limits


def corrected_xy(xy, calibration):
    weights, limits = calibration
    result = np.array([*xy, 1.]) @ weights
    return result.tolist(), bool(np.all((result >= limits[0]) & (result <= limits[1])))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--labels-origin', required=True, choices=(ORIGIN,))
    parser.add_argument('--runs', required=True, nargs='+', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    result = fit(args.runs)
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write('\n')
    for field in ('prior_error_cm', 'fit_error_cm', 'held_out_placement_error_cm'):
        if field in result:
            print(f"{field}: median={result[field]['median']:.2f} cm, max={result[field]['max']:.2f} cm")
    print(f'Front-axle profile: {args.output}')


if __name__ == '__main__':
    main()
