"""Run the PR #733 Solo policy over the existing Windows-to-MasterPi link."""

import argparse
import base64
from collections import deque
from datetime import datetime
from functools import partial
import importlib.util
import json
import math
import os
from pathlib import Path
import sys
import time

from run import (
    MIN_OPERATING_BATTERY_MV, ROOT, GraspActor, HardwareProbeError, Link,
    SshBridgeClosedError, SshStartupError, board_command, contract,
)
from cube_alignment import configure_cube
from physical_pick import PickCamera, RESTORE_TICKS, SEED_FRAMES, integrate_odometry
from prepare_pr733 import REVISION, prepare
from visual_drive import DriveCheckError, reroute, verify_drive


WHEEL_FLOOR = 35
ACT_NO_MOTION_MAX = .32
SETTINGS = {
    'UGRP_ABORT_ON_APPROACH_FAIL': '1',
    'UGRP_SKIP_FACE_ALIGN': '0',
    'UGRP_SURVEY_EARLY_STOP': '0',
    'UGRP_APPROACH_VISUAL_CLOSED_LOOP': '1',
    'UGRP_HANDOVER_PREWARM': '1',
    'UGRP_LOST_STOP_TICKS': '6',
    'UGRP_ACT_MAX_DRIVE_TICKS': '18',
}


def load_brain():
    path = prepare() / 'real_robot' / 'pick_brain.py'
    spec = importlib.util.spec_from_file_location('pr733_pick_brain', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.PickBrain


def load_ugrp1_profile():
    root = prepare(ugrp1_profile=True)
    sys.path.insert(0, str(root))
    from real_robot.adapter import Sim2RealAdapter
    from harness import grasp_act_policy

    name = 'harness.seg_frontend_v1'
    spec = importlib.util.spec_from_file_location(name, root / 'solo_pipeline/harness/seg_frontend_v1.py')
    segment = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(segment)
    sys.modules[name] = segment
    grasp_act_policy.apply_frontend = segment.apply_frontend

    adapter = Sim2RealAdapter.from_file(root / 'configs/real_robot/ugrp1.json')
    if adapter.calibration.robot_id != 'ugrp1' or not adapter.calibration.measured:
        raise ValueError('Expected the measured ugrp1 profile')
    os.environ.update(adapter.vision_env())
    os.environ.update({
        'UGRP_SURVEY_LOOK_DOWN': '1',
        'UGRP_APPROACH_STABLE_CORRECTIONS': '1',
        'UGRP_GRASP_STOP_AFTER_LIFT': '1',
    })
    return adapter


def profiled_command(row, adapter):
    from real_robot.calibration import SIM_WHEELS
    from real_robot.executor import classify_pulse_motion

    value = contract.command(row)
    cal = adapter.calibration
    scale = cal.pulse_scale_for(classify_pulse_motion(value['wheels']))
    motors, durations = [0] * 4, [0.] * 4
    for index, wheel in enumerate(SIM_WHEELS):
        motor = cal.wheels[wheel].motor - 1
        motors[motor] = cal.board_speed(index, value['wheels'][index])
        if motors[motor]:
            durations[motor] = min(.15, scale * value['duration_s'][index])
    pwm = {key: cal.servo_pwm(int(key), val)[0] for key, val in value['pwm'].items()}
    return {'op': 'command', 'motors': motors, 'duration_s': durations, 'pwm': pwm}


class PhysicalSurvey:
    """Use actual range at the calibrated pose and PR #733 bearings at other poses."""

    def __init__(self, brain, camera, motion, report):
        self.approach = brain.approach
        self.camera = camera
        self.motion = motion
        self.report = report
        self.frames = deque(maxlen=SEED_FRAMES)
        self.entries = self.approach.survey.entries
        self.approach.survey.entries = self.restored_entries
        configure_cube(self.approach)

    def restored_entries(self):
        surveyed = self.entries()
        self.report['pan_survey_entries'] = surveyed
        self.report['restored_camera_samples'] = list(self.frames)
        points = [f['front_axle_xy_cm'] if f['status'] == 'in_range' else None for f in self.frames]
        seed = self.camera.seed(points)
        if seed and all(math.dist(point, seed['front_axle_xy_cm']) <= 2. for point in points):
            self.report.update(target_source='calibrated_forward_camera',
                               target_front_axle_xy_cm=seed['front_axle_xy_cm'])
            return [seed['entry']]
        red = [entry for entry in surveyed if entry['kind'] == 'red']
        if len(red) == 1 and all(f['whole_candidates'] <= 1 for f in self.frames):
            self.report['target_source'] = 'pr733_pan_survey'
            return red
        self.report['target_source'] = 'ambiguous_or_missing'
        return []

    def step(self, brain, jpeg, now):
        previous_stage = self.approach.stage
        self.observe_restore(jpeg)
        result = brain.step(jpeg, now)
        if previous_stage == 'restore' and self.approach.stage == 'approach':
            servo = self.approach.servo
            servo._odo = partial(integrate_odometry, servo, self.motion)
        if self.approach.arrived and (self.approach.reason not in ('arrived', 'settled')
                or not (self.approach.align_reason or '').startswith('aligned_')):
            raise RuntimeError(f'No verified grasp handover: {self.approach.reason}; '
                               f'alignment: {self.approach.align_reason}')
        return result

    def observe_restore(self, jpeg):
        if self.approach.stage == 'restore' and self.approach._count >= RESTORE_TICKS - SEED_FRAMES:
            self.frames.append(self.camera.inspect_target(jpeg))


def issue(link, row, source, route=None, adapter=None):
    if adapter is not None:
        request = profiled_command(row, adapter)
    elif source == 'act':
        active = [abs(wheel) > ACT_NO_MOTION_MAX for wheel in row['wheels']]
        row = dict(row, wheels=[wheel if enabled else 0. for wheel, enabled in zip(row['wheels'], active)],
                   duration_s=[duration if enabled else 0. for duration, enabled in zip(row['duration_s'], active)])
    if adapter is None:
        request, _ = board_command(row, WHEEL_FLOOR)
    if route is not None:
        request = reroute(request, route)
    accepted = link.request(request)
    if any(accepted.get(key) != request[key] for key in ('motors', 'duration_s', 'pwm')):
        raise RuntimeError('Pi did not acknowledge the requested motion')
    return request


def capture(link):
    frame = link.request({'op': 'observe'})
    return base64.b64decode(frame['jpeg'], validate=True), contract.finite(frame['t'])


def initialize_pose(link, brain, camera, adapter=None):
    pose = brain.start()
    if camera is not None:
        camera.check_pose(pose)
    issue(link, {'t': 0., 'wheels': [0.] * 4, 'duration_s': [0.] * 4, 'pwm': pose}, 'code',
          adapter=adapter)
    time.sleep(1.)


def scan_in_place(link, brain, camera, output, report, deadline, adapter=None):
    initialize_pose(link, brain, camera, adapter)
    survey = PhysicalSurvey(brain, camera, None, report) if camera is not None else None
    controller = brain.approach
    tick, previous_frame, phase = 0, None, None
    while controller.stage in ('init', 'survey', 'restore') and not controller.arrived:
        if time.monotonic() >= deadline:
            raise TimeoutError('Time limit reached during the stationary survey')
        current = f'approach:{controller.stage}'
        if controller.survey_level is not None:
            current += f':{controller.survey_level}'
        if phase != current:
            phase = current
            print(f'STAGE {current}', flush=True)
        jpeg, received = capture(link)
        if previous_frame is not None and received <= previous_frame:
            raise RuntimeError('Camera timestamp did not advance')
        previous_frame = received
        if survey is not None:
            survey.observe_restore(jpeg)
        frame = adapter.transform_frame(jpeg) if adapter is not None else jpeg
        row = controller.step(frame, round(tick * contract.PERIOD_S, 4))
        if any(row['wheels']) or any(row['duration_s']):
            raise RuntimeError('Stationary survey refused a nonzero wheel command')
        issue(link, row, 'code', adapter=adapter)
        tick += 1
        time.sleep(contract.PERIOD_S)
    (output / 'survey-forward.jpg').write_bytes(jpeg)
    target = controller.entries[controller.index] if controller.index is not None else None
    report.update(target_found=target is not None, selected_target=target)
    if target is not None:
        print(f"RED BLOCK FOUND ({report.get('target_source', 'ugrp1_profile_survey')}).", flush=True)
        if 'target_front_axle_xy_cm' in report:
            x_cm, y_cm = report['target_front_axle_xy_cm']
            print(f'Front-axle position: x={x_cm:.1f} cm, y={y_cm:.1f} cm', flush=True)
        else:
            print(f"Estimated base-center range: {100 * target['distance_m']:.1f} cm; "
                  f"bearing: {math.degrees(target['bearing_rad']):.1f} deg", flush=True)
    else:
        print('SURVEY COMPLETE. No reliable red block candidate.', flush=True)


def rollout(link, brain, camera, output, report, deadline, adapter=None):
    route = None
    if adapter is None:
        print('STAGE wheel direction check', flush=True)
        route, motion = verify_drive(link, camera, board_command, output, report,
                                     require_target=False, deadline=deadline)
        report.update(wheel_route=route, measured_motion_m_m_rad=motion)
        print('Wheel direction check passed. Reacquiring the red block before driving.', flush=True)
        survey = PhysicalSurvey(brain, camera, motion, report)
        step = partial(survey.step, brain)
    else:
        initialize_pose(link, brain, camera, adapter)
        step = brain.step
    brain.begin(0.)
    tick, previous_frame, phase = 0, None, None
    with (output / 'events.jsonl').open('w', encoding='utf-8') as events:
        while not brain.finished and time.monotonic() < deadline:
            jpeg, received = capture(link)
            if previous_frame is not None and received <= previous_frame:
                raise RuntimeError('Camera timestamp did not advance')
            previous_frame = received
            now = round(tick * contract.PERIOD_S, 4)
            frame = adapter.transform_frame(jpeg) if adapter is not None else jpeg
            row, source = step(frame, now)
            if brain.approach.reason == 'not_found':
                report.update(status='no_target', stage='camera_survey', reason='not_found')
                print('SURVEY COMPLETE. No reliable red block candidate.', flush=True)
                return
            if brain.approach.arrived and brain.approach.reason in (
                    'near_target_not_reconfirmed', 'handover_near_no_blob', 'handover_near_clipped'):
                report.update(status='target_lost', stage='approach', reason=brain.approach.reason)
                (output / 'target-lost.jpg').write_bytes(jpeg)
                print(f'APPROACH STOPPED. Red block visibility lost ({brain.approach.reason}).', flush=True)
                return
            if brain.abort_reason:
                raise RuntimeError(brain.abort_reason)
            if adapter is not None and 'survey_stop' not in report and brain.approach.stage_log:
                selection = brain.approach.stage_log[-1]
                if selection.get('result') == 'selected_early':
                    report['survey_stop'] = selection
                    print(f"RED BLOCK CONFIRMED. Survey stopped at {selection['level']} "
                          f"(pan PWM {selection['pan_pwm']}).", flush=True)
            current = brain.stage
            if brain.approach.survey_level is not None:
                current += f':{brain.approach.survey_level}'
            if current != phase:
                print(f'STAGE {current}', flush=True)
                if current == 'approach:approach':
                    if adapter is not None:
                        print('RED BLOCK FOUND (ugrp1_profile_survey). Approaching.', flush=True)
                    else:
                        print(f"Target source: {report.get('target_source')}; "
                              f"front axle x/y (cm): {report.get('target_front_axle_xy_cm')}", flush=True)
                    (output / 'selected-target.jpg').write_bytes(jpeg)
                phase = current
            if time.monotonic() >= deadline:
                raise TimeoutError('Time limit reached before the next command')
            request = issue(link, row, source, route, adapter)
            events.write(json.dumps({'tick': tick, 'received_s': received, 'stage': current,
                                     'source': source, 'model_row': row, 'board': request}) + '\n')
            events.flush()
            tick += 1
            time.sleep(max(contract.PERIOD_S, *request['duration_s']))
    if not brain.finished:
        raise TimeoutError('Time limit reached before ACT completed')
    if not brain.sequence.rule or not brain.sequence.rule.fired:
        raise RuntimeError('ACT ended before the grasp-and-lift transition rule fired')
    try:
        time.sleep(.35)
        jpeg, _ = capture(link)
        (output / 'lift-review.jpg').write_bytes(jpeg)
        report['lift_review_image'] = 'lift-review.jpg'
    except Exception as error:
        report['lift_review_error'] = str(error)
    if link.request({'op': 'stop'}).get('stopped') is not True:
        raise RuntimeError('Pi did not confirm the final stop')
    report['status'] = 'grasp_command_sequence_complete'
    print('ACT grasp/lift commands completed. Check the physical block lift.', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    parser.add_argument('--user', required=True)
    parser.add_argument('--expected-host', required=True, choices=('ras1', 'ras2', 'ugrp1'))
    parser.add_argument('--front-axle-fit', type=Path)
    parser.add_argument('--camera-fit', type=Path)
    parser.add_argument('--wheelbase-cm', type=float)
    parser.add_argument('--survey-only', action='store_true', help='Scan in place with zero wheel commands')
    parser.add_argument('--seconds', default=240, type=int)
    args = parser.parse_args()
    use_ugrp1_profile = args.expected_host == 'ugrp1' and args.front_axle_fit is None and args.camera_fit is None
    if not 1 <= args.seconds <= 600:
        parser.error('Use a 1 to 600 second run limit')
    if not use_ugrp1_profile and (args.front_axle_fit is None or args.wheelbase_cm is None
                                  or not 0 < args.wheelbase_cm < math.inf):
        parser.error('Use a measured wheelbase and a front-axle fit')

    output = ROOT / 'runs' / datetime.now().strftime('pr733-%Y%m%d-%H%M%S-%f')
    output.mkdir(parents=True)
    report = {'status': 'starting', 'host': args.expected_host, 'controller_revision': REVISION,
              'mode': 'stationary_survey' if args.survey_only else 'pick',
              'model': None if args.survey_only else 'solo-act-model-gseg-step4000',
              'physical_grasp_success': None}
    link = brain = None
    try:
        os.environ.update(SETTINGS)
        adapter = load_ugrp1_profile() if use_ugrp1_profile else None
        camera = None
        if adapter is not None:
            report['profile'] = adapter.summary()
            print('Using the measured PR #733 ugrp1 profile.', flush=True)
        else:
            camera = PickCamera(args.expected_host, args.front_axle_fit, args.camera_fit, args.wheelbase_cm)
            report.update(front_axle_fit_sha256=camera.sha256, wheelbase_cm=args.wheelbase_cm)
        brain_class = load_brain()
        if args.survey_only:
            brain = brain_class(None, kind='red')
        else:
            import torch
            torch.set_num_threads(4)
            actor = GraspActor.load(ROOT / 'runtime' / 'actor', device='cpu')
            if actor.image_frontend != 'seg5_v1':
                raise ValueError('Expected published seg5_v1 ACT model')
            brain = brain_class(actor.predict, kind='red')
        link = Link(args.host, args.user, output, True, args.seconds, args.expected_host)
        report['hardware'] = link.ready
        voltage = link.ready['probe']['voltage_samples_mv']
        if args.expected_host == 'ugrp1' and min(voltage) < MIN_OPERATING_BATTERY_MV:
            report.update(status='charge_recommended', stage='hardware_probe',
                          minimum_operating_battery_mv=MIN_OPERATING_BATTERY_MV)
            print(f'BATTERY LOW ({voltage[0]}, {voltage[1]} mV). Charge ugrp1 before pickup.',
                  file=sys.stderr, flush=True)
            return 2
        print(f'STAGE hardware ready ({voltage[0]}, {voltage[1]} mV)', flush=True)
        deadline = time.monotonic() + args.seconds
        # Select a real red candidate before sending the first nonzero wheel command.
        if args.survey_only or adapter is None:
            scan_brain = brain if args.survey_only else brain_class(None, kind='red')
            pre_scan = report if args.survey_only else report.setdefault('initial_survey', {})
            scan_in_place(link, scan_brain, camera, output, pre_scan, deadline, adapter)
            pre_scan['scan_evidence'] = scan_brain.approach.record()['survey']['evidence']
            if args.survey_only or not pre_scan['target_found']:
                if link.request({'op': 'stop'}).get('stopped') is not True:
                    raise RuntimeError('Pi did not confirm the final stop')
                report['status'] = 'survey_complete' if args.survey_only else 'no_target'
                return 0
        rollout(link, brain, camera, output, report, deadline, adapter)
    except SshBridgeClosedError as error:
        report.update(status='failed', stage='ssh_bridge', error=str(error))
        print(f'SSH bridge stopped for {args.user}@{args.host}: {error}', file=sys.stderr, flush=True)
        return 2
    except SshStartupError as error:
        report.update(status='failed', stage='ssh_startup', error=str(error))
        print(f'SSH startup failed for {args.user}@{args.host}: {error}', file=sys.stderr, flush=True)
        return 2
    except HardwareProbeError as error:
        report.update(status='failed', stage='hardware_probe', error=str(error))
        print(f'Hardware check stopped: {error}', file=sys.stderr, flush=True)
        return 2
    except DriveCheckError as error:
        report.update(status='failed', stage='wheel_direction_check', error=str(error))
        print(f'Wheel direction check stopped: {error}', file=sys.stderr, flush=True)
        return 2
    except BaseException as error:
        report.update(status='interrupted' if isinstance(error, KeyboardInterrupt) else 'failed',
                      error=str(error))
        raise
    finally:
        try:
            if link is not None:
                link.close()
        finally:
            if brain is not None:
                report['controller'] = brain.record()
            (output / 'result.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
            print(f'Log directory: {output}', flush=True)


if __name__ == '__main__':
    raise SystemExit(main())
