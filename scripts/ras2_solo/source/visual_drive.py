"""Identify the actual chassis axes with bounded, reversible camera-checked pulses."""

import base64
import math
import time

import cv2
import numpy as np

from physical_pick import DRIVE_PATTERNS, FAR_POSTURE, POSE, ground_projection


PULSE_S = .10
AXIS_SCALE = np.array([.011, .010, .094])
FLOOR_REGION = (90, 512, 312, 460)
STATIC_TOLERANCE = np.array([.0025, .0025, math.radians(.35)])


class DriveCheckError(ValueError):
    """The camera could not verify the actual wheel directions."""


def gray(jpeg):
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_GRAYSCALE)
    if image is None or image.shape != (480, 640):
        raise ValueError('Visual drive check requires a 640x480 JPEG')
    return image


def rigid_motion(before, after):
    valid = np.isfinite(before).all(axis=1) & np.isfinite(after).all(axis=1)
    before, after = before[valid], after[valid]
    if len(before) < 10:
        raise ValueError('Visual drive check sees too few trackable floor points')
    transform, inliers = cv2.estimateAffinePartial2D(
        after, before, method=cv2.RANSAC, ransacReprojThreshold=.004)
    if transform is None:
        raise ValueError('Visual drive check could not fit floor movement')
    keep = inliers.ravel().astype(bool)
    scale = np.linalg.norm(transform[:, 0])
    if (keep.sum() < max(10, .55 * len(before)) or np.any(np.ptp(before[keep], axis=0) < .025)
            or not .94 <= scale <= 1.06):
        raise ValueError('Visual drive check did not see consistent planar movement')
    return np.array([*transform[:, 2], math.atan2(transform[1, 0], transform[0, 0])])


def observe_motion(before_jpeg, after_jpeg):
    before, after = gray(before_jpeg), gray(after_jpeg)
    mask = np.zeros(before.shape, dtype=np.uint8)
    x0, x1, y0, y1 = FLOOR_REGION
    mask[y0:y1, x0:x1] = 255
    # Remove red components, including the target, from the floor feature search.
    from camera_validate import approach_core
    for box in approach_core.components(before_jpeg, 'red'):
        mask[max(0, box['y0'] - 10):box['y1'] + 11, max(0, box['x0'] - 10):box['x1'] + 11] = 0
    start = cv2.goodFeaturesToTrack(before, maxCorners=160, qualityLevel=.015, minDistance=8, mask=mask)
    if start is None:
        raise ValueError('Visual drive check needs visible floor texture')
    end, forward, _ = cv2.calcOpticalFlowPyrLK(before, after, start, None)
    if end is None:
        raise ValueError('Visual drive check lost floor points')
    back, reverse, _ = cv2.calcOpticalFlowPyrLK(after, before, end, None)
    if back is None:
        raise ValueError('Visual drive check could not verify tracked points')
    keep = forward.ravel().astype(bool) & reverse.ravel().astype(bool)
    keep &= np.linalg.norm((back - start).reshape(-1, 2), axis=1) < 1.
    keep &= (end[:, 0, 0] >= x0) & (end[:, 0, 0] < x1)
    keep &= (end[:, 0, 1] >= y0) & (end[:, 0, 1] < y1)
    a, b = start[keep].reshape(-1, 2), end[keep].reshape(-1, 2)
    return rigid_motion(ground_projection.project_pixels(a, FAR_POSTURE),
                        ground_projection.project_pixels(b, FAR_POSTURE))


def route_from_pairs(pulses, measurements):
    signed_modes = {}
    names = tuple(DRIVE_PATTERNS)
    for name, (positive, negative) in measurements.items():
        plus, minus = positive / AXIS_SCALE, negative / AXIS_SCALE
        axis = int(np.argmax(abs(plus - minus)))
        primary = abs(plus[axis])
        opposite = abs(minus[axis])
        cross = max(np.max(np.delete(abs(plus), axis)), np.max(np.delete(abs(minus), axis)))
        if (min(primary, opposite) < max(.18, 1.35 * cross) or plus[axis] * minus[axis] >= 0
                or max(primary, opposite) > 3 * min(primary, opposite) or axis in signed_modes):
            raise ValueError(f'Unclear {name} direction. '
                             f'Normalized positive: {plus.round(2).tolist()}, '
                             f'negative: {minus.round(2).tolist()}')
        sign = 1 if plus[axis] > 0 else -1
        signed_modes[axis] = (sign * np.asarray(pulses[name]), sign * (positive - negative) / 2.)
    expected = np.array([pulses[name] for name in names])
    actual = np.array([signed_modes[axis][0] for axis in range(len(names))])
    route = []
    for column in actual.T:
        matches = [(source, sign) for source, candidate in enumerate(expected.T)
                   for sign in (-1, 1) if np.array_equal(sign * candidate, column)]
        if len(matches) != 1:
            raise ValueError('The measured wheel directions do not match a signed channel permutation')
        route.append(matches[0])
    if len({source for source, _ in route}) != 4:
        raise ValueError('The measured wheel channel mapping is not one-to-one')
    motion = {name: signed_modes[axis][1].tolist() for axis, name in enumerate(names)}
    return route, motion


def reroute(request, route):
    return dict(request, motors=[sign * request['motors'][source] for source, sign in route],
                duration_s=[request['duration_s'][source] for source, _ in route])


def verify_drive(link, camera, board_command, output, report, *, require_target=True, deadline=None):
    def check_time():
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError('Time limit reached during the wheel direction check')

    def capture(name):
        check_time()
        frame = link.request({'op': 'observe'})
        jpeg = base64.b64decode(frame['jpeg'], validate=True)
        (output / f'drive-{name}.jpg').write_bytes(jpeg)
        return jpeg, frame['t']

    def measure(before, after):
        try:
            return observe_motion(before, after)
        except ValueError as error:
            raise DriveCheckError(str(error) + '. Use a clear, textured floor and keep the view still.') from error

    start, start_t = capture('start')
    time.sleep(.25)
    before, now = capture('stationary')
    static = measure(start, before)
    report['visual_drive_stationary_delta_m_m_rad'] = static.tolist()
    if now <= start_t or np.any(np.abs(static) > STATIC_TOLERANCE):
        raise DriveCheckError('Floor points moved while the wheels were stopped. '
                              'Use a clear, textured floor and keep the view still.')
    if require_target and camera.inspect_target(before)['status'] != 'in_range':
        raise DriveCheckError('Place one fully visible red cube inside the calibrated area before AutoPick')

    report.update(visual_drive_trials=[], visual_drive_route_errors=[])
    for count in (1, 2):
        pulses, measurements = {}, {}
        for mode, pattern in DRIVE_PATTERNS.items():
            trials = []
            for sign in (1, -1):
                cmd, _ = board_command({'t': now, 'wheels': [sign * step * .35 for step in pattern],
                                        'duration_s': [PULSE_S] * 4, 'pwm': POSE}, 35)
                if sign == 1:
                    pulses[mode] = cmd['motors']
                row = {'mode': mode, 'sign': sign, 'motors': cmd['motors'], 'pulses_acknowledged': 0}
                report['visual_drive_trials'].append(row)
                for _ in range(count):
                    check_time()
                    accepted = link.request(cmd)
                    if any(accepted[key] != cmd[key] for key in ('motors', 'duration_s', 'pwm')):
                        raise RuntimeError('Pi did not acknowledge the bounded drive-check pulse')
                    row['pulses_acknowledged'] += 1
                    time.sleep(.25)
                after, received = capture(f'{mode}-{sign:+d}-n{count}')
                if received <= now:
                    raise DriveCheckError('Camera timestamp did not advance during the drive check')
                delta = measure(before, after)
                row['body_delta_m_m_rad'] = delta.tolist()
                trials.append(delta / count)
                before, now = after, received
            measurements[mode] = trials
        if require_target and camera.inspect_target(before)['status'] != 'in_range':
            raise DriveCheckError('Cube left the calibrated area during the drive check')
        try:
            return route_from_pairs(pulses, measurements)
        except ValueError as error:
            report['visual_drive_route_errors'].append(str(error))
            if count == 1:
                print(f'{error}. Rechecking wheel directions with paired pulses.', flush=True)
    raise DriveCheckError(report['visual_drive_route_errors'][-1] + '. Use a clear, textured floor '
                          'with no table edges, cables or movement in the camera view.')
