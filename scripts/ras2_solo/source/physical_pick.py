"""Connect the fixed-pose physical camera to the published Solo approach."""

from collections import deque
import hashlib
import json
import math
from pathlib import Path

import numpy as np

from camera_validate import approach_core, ground_projection, load_fit, locate
from front_axle_fit import LEGACY, PIXEL, corrected_xy, load_profile, signed_pose
from harness.approach_survey_v1 import FAR_POSTURE, RESTORE_TICKS, SurveyApproach


DRIVE_PATTERNS = {'forward': (1, 1, 1, 1), 'strafe_left': (-1, 1, 1, -1),
                  'turn_left': (-1, 1, -1, 1)}
POSE = {str(key): value for key, value in FAR_POSTURE.items()}
SEED_FRAMES = 3


def wheel_motion(path, host, board_command):
    raw = path.read_bytes()
    data = json.loads(raw)
    if data.get('host') != host or data.get('speed_driver_units') != 35 or data.get('pulse_s') != .10:
        raise ValueError('Wheel evidence must be for this robot at speed 35 and a 0.10 s pulse')
    motion, issues = {}, []
    for axis, (mode, pattern) in enumerate(DRIVE_PATTERNS.items()):
        pulse, _ = board_command({'t': 0., 'wheels': [sign * .35 for sign in pattern],
                                  'duration_s': [.10] * 4, 'pwm': POSE}, 35)
        rows = []
        for trial in data['trials']:
            if trial['mode'] != mode or not trial.get('measurement') or trial.get('stop_confirmed') is not True:
                continue
            if trial.get('hardware', {}).get('host', '').lower().split('.')[0] != host:
                continue
            if any(trial.get(part, {}).get(key) != pulse[key]
                   for part in ('request', 'accepted') for key in ('motors', 'duration_s')):
                continue
            rows.append([trial['measurement'][key] for key in ('dx_forward_m', 'dy_left_m', 'dyaw_rad')])
        if len(rows) < 2 or not np.isfinite(rows).all():
            issues.append(f'{mode}: at least 2 matching measured pulses are needed')
            continue
        estimate = np.median(rows, axis=0)
        if estimate[axis] <= 0 or (axis < 2 and estimate[axis] <= abs(estimate[1 - axis])):
            issues.append(f'{mode}: wrong measured direction ({estimate.tolist()} m, m, rad)')
            continue
        motion[mode] = estimate.tolist()
    if issues:
        raise ValueError('Wheel check failed: ' + '; '.join(issues))
    return motion, hashlib.sha256(raw).hexdigest()


class PickCamera:
    def __init__(self, host, front_fit, camera_fit, wheelbase_cm):
        raw = front_fit.read_bytes()
        doc = json.loads(raw)
        self.kind = doc.get('input_kind', LEGACY)
        base = camera_fit.read_bytes() if camera_fit is not None else None
        if self.kind == LEGACY and base is None:
            raise ValueError('This front-axle profile also requires its original camera fit')
        base_hash = hashlib.sha256(base).hexdigest() if base is not None else None
        detector_hash = hashlib.sha256(Path(approach_core.__file__).read_bytes()).hexdigest()
        self.calibration = load_profile(raw, host, POSE, base_hash, detector_hash)
        self.fit = load_fit(base, host) if base is not None else None
        self.origin, self.axes = ground_projection.camera_extrinsics(FAR_POSTURE)
        self.wheelbase_cm = wheelbase_cm
        self.sha256 = hashlib.sha256(raw).hexdigest()

    def check_pose(self, pose):
        if signed_pose(pose) != signed_pose(POSE):
            raise ValueError('Robot must start in the recorded fixed forward camera posture')

    def inspect_target(self, jpeg):
        item = locate(jpeg, self.origin, self.axes, self.fit, require_unique=True)
        details = {'status': item['status'], 'red_candidates': item['red_candidates'],
                   'whole_candidates': item['whole_candidates'], 'front_axle_xy_cm': None}
        pixel = item['selected']
        xy = ([pixel['cx'], pixel['cy']] if pixel is not None else None) if self.kind == PIXEL else item['calibrated_xy_cm']
        if xy is None:
            return details
        center, within = corrected_xy(xy, self.calibration)
        details.update(status='in_range' if within else 'outside_calibration_bounds', front_axle_xy_cm=center)
        return details

    def seed(self, samples):
        if len(samples) != SEED_FRAMES or any(point is None for point in samples):
            return None
        front_xy = np.median(samples, axis=0)
        x, y = ((front_xy + [self.wheelbase_cm / 2., 0.]) / 100.).tolist()
        if x <= 0:
            return None
        dispersion = float(np.median(np.linalg.norm(np.asarray(samples) - front_xy, axis=1)) / 100.)
        return {'front_axle_xy_cm': front_xy.tolist(),
                'entry': {'kind': 'red', 'x': x, 'y': y, 'bearing_rad': math.atan2(y, x),
                          'distance_m': math.hypot(x, y), 'observations': len(samples),
                          'dispersion': dispersion}}


def integrate_odometry(servo, motion, kind, sign, seconds):
    mode = {'fwd': 'forward', 'lat': 'strafe_left', 'turn': 'turn_left'}[kind]
    scale = sign * seconds / .10
    dx, dy, yaw = (scale * value for value in motion[mode])
    heading = servo.yaw
    servo.pos[0] += dx * math.cos(heading) - dy * math.sin(heading)
    servo.pos[1] += dx * math.sin(heading) + dy * math.cos(heading)
    servo.yaw = math.atan2(math.sin(heading + yaw), math.cos(heading + yaw))


class PickApproach(SurveyApproach):
    """Use fresh calibrated observations at the restored forward posture."""

    def __init__(self, contract, camera, motion):
        super().__init__(contract, lambda entries: 0 if len(entries) == 1 else -1)
        self.camera = camera
        self.motion = motion
        self.samples = deque(maxlen=SEED_FRAMES)
        self.seed = None
        self.survey_entries = self.survey.entries
        self.survey.entries = self.restored_entries

    def restored_entries(self):
        points = [sample['front_axle_xy_cm'] if sample['status'] == 'in_range' else None for sample in self.samples]
        self.seed = self.camera.seed(points)
        return [self.seed['entry']] if self.seed is not None else []

    def step(self, jpeg, now):
        phase = self.stage
        if phase == 'restore' and self._count >= RESTORE_TICKS - SEED_FRAMES:
            self.samples.append(self.camera.inspect_target(jpeg))
        value = super().step(jpeg, now)
        if phase == 'restore' and self.stage == 'approach':
            self.servo._odo = self.measured_odometry
        return value

    def measured_odometry(self, kind, sign, seconds):
        integrate_odometry(self.servo, self.motion, kind, sign, seconds)

    def record(self):
        return dict(super().record(), calibrated_target=self.seed, target_frames=list(self.samples),
                    raw_pan_entries=self.survey_entries())
