"""Compare stationary automatic red-cube estimates with measured positions."""

import argparse
import base64
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import time

import cv2
import numpy as np

from fit_camera import intersect_plane
from front_axle_fit import LEGACY, ORIGIN, PIXEL, corrected_xy, load_profile
import run
from harness.approach_survey_v1_parts import approach_core, ground_projection


def load_fit(data, expected_host):
    fit = json.loads(data)
    if fit.get('host') != expected_host or fit.get('status') != 'candidate_fitted_offline':
        raise ValueError('Expected the fitted camera profile for this robot')
    reference_hash = hashlib.sha256(Path(ground_projection.__file__).read_bytes()).hexdigest()
    if fit.get('reference_geometry_sha256') != reference_hash:
        raise ValueError('Camera profile was fitted against different reference geometry')
    rotation = np.asarray(fit['rotation'], dtype=float)
    offset = np.asarray(fit['translation_m'], dtype=float)
    if (rotation.shape != (3, 3) or not np.allclose(rotation @ rotation.T, np.eye(3), atol=1e-6)
            or not np.isclose(np.linalg.det(rotation), 1.0, atol=1e-6)
            or offset.shape != (3,) or not np.isfinite(offset).all()):
        raise ValueError('Invalid fitted camera transform')
    edge = float(fit['target_top_height_m'])
    if not np.isclose(edge, .03):
        raise ValueError('This validation expects the fitted profile for a 3 cm cube')
    return rotation, offset, edge


def locate(jpeg, origin, axes, fit, *, require_unique=False):
    candidates = approach_core.components(jpeg, 'red')
    whole = [blob for blob in candidates if approach_core._is_whole(blob)]
    selected = whole[0] if whole else None
    result = {'red_candidates': len(candidates), 'whole_candidates': len(whole), 'selected': selected,
              'reference_xy_cm': None, 'calibrated_xy_cm': None}
    if selected is None:
        result['status'] = 'no_whole_red_component'
        return result
    if require_unique and len(whole) != 1:
        result.update(status='multiple_red_components', selected=None)
        return result
    if fit is None:
        result['status'] = 'detected'
        return result

    pixel = np.array([[[selected['cx'], selected['cy']]]])
    normalized = cv2.fisheye.undistortPoints(pixel, ground_projection.K, ground_projection.D)
    roundtrip = cv2.fisheye.distortPoints(normalized, ground_projection.K, ground_projection.D)
    if not np.allclose(roundtrip, pixel, rtol=0, atol=1e-5):
        result['status'] = 'invalid_pixel_ray'
        return result
    rotation, offset, edge = fit
    for key, matrix, translation in (('reference_xy_cm', np.eye(3), np.zeros(3)),
                                     ('calibrated_xy_cm', rotation, offset)):
        try:
            # A whole color component centroid is approximated at half the cube height.
            location = intersect_plane(origin[None, :], axes[None, :, :], normalized.reshape(1, 2),
                                       edge / 2, matrix, translation)[0]
        except ValueError:
            continue
        result[key] = (100 * location).tolist()
    result['status'] = 'estimated' if result['calibrated_xy_cm'] is not None else 'invalid_projection'
    return result


def summarize(placements, frames, front_axle):
    summary = {}
    for label, measured in placements.items():
        subset = [frame for frame in frames if frame['placement'] == label]
        clean = [frame for frame in subset if frame['calibrated_xy_cm'] is not None]
        correction = [frame['front_axle_xy_cm'] for frame in subset if frame.get('front_axle_xy_cm') is not None]
        estimate_count = len(correction) if front_axle else len(clean)
        row = {'frames': len(subset), 'frames_with_whole_candidate': sum(f['selected'] is not None for f in subset),
               'frames_with_estimate': estimate_count, 'measured_xy_cm': measured}
        if clean and measured is not None:
            estimates = np.array([frame['calibrated_xy_cm'] for frame in clean])
            errors = np.linalg.norm(estimates - measured, axis=1)
            row.update(estimated_median_xy_cm=np.median(estimates, axis=0).tolist(),
                       median_error_cm=float(np.median(errors)), max_error_cm=float(np.max(errors)))
        if correction:
            corrected = np.array(correction)
            row['front_axle_median_xy_cm'] = np.median(corrected, axis=0).tolist()
            if measured is not None:
                errors = np.linalg.norm(corrected - measured, axis=1)
                row.update(front_axle_median_error_cm=float(np.median(errors)),
                           front_axle_max_error_cm=float(np.max(errors)))
        summary[label] = row
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    parser.add_argument('--user', required=True)
    parser.add_argument('--expected-host', choices=('ras1', 'ras2', 'ugrp1'), required=True)
    parser.add_argument('--fit', type=Path)
    parser.add_argument('--front-axle-fit', type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--locate', action='store_true', help='Measure one cube at an unknown location')
    modes.add_argument('--labels', action='store_true', help='Collect measured front-axle points for a new fit')
    parser.add_argument('--forward-cm', type=int, choices=range(15, 51), default=20)
    parser.add_argument('--repeats', type=int, choices=range(1, 6), default=3)
    parser.add_argument('--seconds', type=int, default=600)
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*', args.host):
        parser.error('Invalid robot address')
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]*', args.user):
        parser.error('Invalid SSH username')
    if not 1 <= args.seconds <= 600:
        parser.error('Seconds must be between 1 and 600')
    if args.locate and not args.front_axle_fit:
        parser.error('Locate mode requires --front-axle-fit')
    if args.labels and (args.fit or args.front_axle_fit):
        parser.error('Labels mode captures pixel coordinates and does not use a fit')
    front_raw = args.front_axle_fit.read_bytes() if args.front_axle_fit else None
    kind = json.loads(front_raw).get('input_kind', LEGACY) if front_raw is not None else LEGACY
    if not args.labels and kind != PIXEL and args.fit is None:
        parser.error('This mode requires --fit or an image_centroid_px front-axle profile')
    profile = args.fit.read_bytes() if args.fit else None
    fit = load_fit(profile, args.expected_host) if profile is not None else None
    base_hash = hashlib.sha256(profile).hexdigest() if profile is not None else None
    detector_hash = hashlib.sha256(Path(approach_core.__file__).read_bytes()).hexdigest()
    x = args.forward_cm
    placements = {'empty': None, 'center': [x, 0], 'left': [x, 3], 'right': [x, -3]}
    if args.locate:
        placements = {'target': None}
    output = run.ROOT / 'camera-validations' / args.expected_host / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    output.mkdir(parents=True)
    frames = []
    report = {'status': 'running', 'host': args.expected_host, 'motion_commands_sent': 0,
              'camera_fit_sha256': base_hash,
              'detector_sha256': detector_hash,
              'source_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              'estimator': ('whole red component centroid in pixels' if fit is None
                            else 'whole red component centroid projected at half cube height'),
              'frames': frames}
    if args.locate:
        report['mode'] = 'locate'
    if args.labels:
        report.update(mode='labels', measured_origin=ORIGIN)

    def save():
        report['summary'] = summarize(placements, frames, front_raw is not None)
        temp = output / 'result.tmp'
        temp.write_text(json.dumps(report, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        temp.replace(output / 'result.json')

    link = None
    try:
        save()
        link = run.Link(args.host, args.user, output, False, args.seconds, args.expected_host, camera_only=True)
        report['hardware'] = link.ready
        if link.ready.get('camera_only') is not True or link.ready.get('execute') is not False:
            raise RuntimeError('Pi did not confirm camera-only mode')
        pose = {int(k): v for k, v in link.ready['pose'].items()}
        if not {3, 4, 5, 6} <= set(pose):
            raise RuntimeError('Missing recorded camera posture. A position estimate requires known servo commands.')
        origin, axes = ground_projection.camera_extrinsics(pose) if fit is not None else (None, None)
        front_fit = None
        if front_raw is not None:
            front_fit = load_profile(front_raw, args.expected_host, link.ready['pose'], base_hash, detector_hash)
            report.update(measured_origin=ORIGIN, front_axle_profile_sha256=hashlib.sha256(front_raw).hexdigest())
        print(f'Camera posture (last commanded PWM): {pose}', flush=True)
        reference = ('midpoint between the two FRONT wheel hubs' if front_fit is not None or args.labels
                     else 'midpoint of the wheel axles')
        print(f'Keep the base and arm fixed. Measure from the {reference}.', flush=True)
        for label, measured in placements.items():
            if args.locate:
                instruction = 'Place the red cube at an unknown location.'
            elif measured is None:
                instruction = 'Remove the red cube from the camera view.'
            else:
                instruction = f'Place cube center: forward {measured[0]} cm, left {measured[1]:+} cm.'
            input(f'{label}: {instruction} Remove your hands and press Enter: ')
            for attempt in range(1, args.repeats + 1):
                if attempt > 1:
                    time.sleep(.25)
                captured = link.request({'op': 'observe'})
                jpeg = base64.b64decode(captured['jpeg'], validate=True)
                name = f'{label}-{attempt:02d}.jpg'
                (output / name).write_bytes(jpeg)
                found = locate(jpeg, origin, axes, fit, require_unique=args.locate or args.labels or kind == PIXEL)
                frame = {'placement': label, 'measured_xy_cm': measured, 'jpeg': name,
                         'sha256': hashlib.sha256(jpeg).hexdigest(), 'received_monotonic_s': captured['t'],
                         'camera_source': captured.get('source'), **found}
                xy = found['calibrated_xy_cm']
                if front_fit is not None:
                    if kind == PIXEL and found['selected'] is not None:
                        xy = [found['selected']['cx'], found['selected']['cy']]
                    front_xy, in_bounds = corrected_xy(xy, front_fit) if xy is not None else (None, False)
                    frame.update(front_axle_xy_cm=front_xy, in_training_bounds=in_bounds,
                                 status='estimated' if front_xy is not None else frame['status'])
                    xy = front_xy
                if measured is not None:
                    for field in ('reference', 'calibrated'):
                        estimated = frame[field + '_xy_cm']
                        frame[field + '_error_cm'] = (None if estimated is None else
                                                      float(np.linalg.norm(np.array(estimated) - measured)))
                frames.append(frame)
                save()
                message = found['status'] if xy is None else f'x={xy[0]:.2f}, y={xy[1]:+.2f} cm'
                if args.locate and xy is not None and not in_bounds:
                    message += ' (outside calibration bounds)'
                print(f'{name}: {message} (whole red candidates: {found["whole_candidates"]})', flush=True)
        if args.locate:
            detected = [frame for frame in frames if frame['front_axle_xy_cm'] is not None]
            if len(detected) != args.repeats:
                report['location_status'] = 'missing_or_ambiguous_target'
                print('No confirmed location: need one visible red target in every frame.', flush=True)
            elif not all(frame['in_training_bounds'] for frame in detected):
                report['location_status'] = 'outside_calibration_bounds'
                print(f'No confirmed location: calibrated XY limits are {front_fit[1].tolist()} cm.', flush=True)
            else:
                xy = np.median([frame['front_axle_xy_cm'] for frame in detected], axis=0).tolist()
                report.update(location_status='located', location_xy_cm=xy)
                print(f'CUBE LOCATION (front axle): x={xy[0]:.2f} cm, y={xy[1]:+.2f} cm', flush=True)
        report['status'] = 'capture_complete'
    except BaseException as error:
        report.update(status='interrupted' if isinstance(error, (KeyboardInterrupt, EOFError)) else 'failed',
                      error=str(error))
        raise
    finally:
        try:
            if link is not None:
                link.close()
        finally:
            save()
            print(f'Camera validation results: {output / "result.json"}', flush=True)


if __name__ == '__main__':
    main()
