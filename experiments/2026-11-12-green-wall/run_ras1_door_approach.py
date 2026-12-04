"""Find the doorway, square the chassis to its normal, and stop on the near side."""
import argparse
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import signal
import socket
import sys
import time

import cv2
import numpy as np

from ras1_door_observation import CameraProjection, geometry, wall_geometry, wall_lines
from green_wall_mapper import camera_geometry

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'harness'))
from place_memory_v1 import obstacle_points

# The physical ras1 wheel axes were observed from its images. These names are
# the legacy driver's actions, not the chassis translation directions.
AXES = {
    'right': (1., 0., 65, .55),
    'left': (-1., 0., 65, .55),
    'forward': (0., 1., 35, .30),
    'backward': (0., -1., 35, .30),
}
RAS2_AXES = {
    # Verified on ras2 by comparing wall range and tracked floor features.
    'right': (1., 0., 35, .42),
    'left': (-1., 0., 35, .42),
    'forward': (0., 1., 35, .34),
    'backward': (0., -1., 35, .34),
}
UGRP1_AXES = {
    # PR #733 verified the six legacy directions on this chassis.
    'forward': (1., 0., 35, .30),
    'backward': (-1., 0., 35, .30),
    'left': (0., 1., 35, .30),
    'right': (0., -1., 35, .30),
}
UGRP1_WRIST = 536
HEADING_TOLERANCE_DEG = 2.0
LATERAL_TOLERANCE_M = .025
FRONT_M = .095   # axle midpoint to front plate in MasterPi drawing
HALF_WIDTH_M = .081
MARGIN_M = .028
TURN_RATE_BOUND_DEG_S = 108.
SEARCH_PANS = (1170, 1830, 945, 2055)
PITCHES = (740, 650, 500)
MAX_APPROACH_STEPS = 42
MAX_ACQUISITION_TURNS = 4
MAX_WALL_STEPS = 16
WALL_GAP_M = .31


class DoorNotObserved(ValueError):
    """A fresh image group does not support a door estimate."""


class ViewLimited(ValueError):
    """No bounded step fits inside the current camera view."""


def interrupted(*_):
    raise RuntimeError('run interrupted')


def approach_fields(door):
    normal = np.asarray(door['toward'])
    center = np.asarray(door['center'])
    return {
        'heading_deg': math.degrees(math.atan2(normal[1], normal[0])),
        'lateral_m': float(np.array([-normal[1], normal[0]]) @ center),
        'distance_m': door['wall_plane_m'],
    }


def in_view(projection, points):
    pixels = projection.ground_pixels(points)
    if pixels is None:
        return False
    if projection.use_raw:
        rays = (np.column_stack((pixels, np.ones(len(pixels)))) @ np.linalg.inv(projection.K).T)[:, :2]
        pixels = cv2.fisheye.distortPoints(rays[:, None, :], projection.K, projection.D)[:, 0]
    return bool(np.all(pixels[:, 0] > 15) and np.all(pixels[:, 0] < 626) and np.all(pixels[:, 1] > 8) and np.all(pixels[:, 1] < 474))


def visible_ground_samples(projection, points):
    """Find ground samples inside both the rectified and actual sensor image."""
    mask = []
    for point in points:
        projected = projection.ground_pixels(point[None, :])
        if projected is None:
            mask.append(False)
            continue
        x, y = np.rint(projected[0]).astype(int)
        mx, my = projection.maps
        mask.append(bool(15 <= x < 625 and 9 <= y < 472 and
                         9 <= mx[y, x] < 631 and 9 <= my[y, x] < 471))
    return np.array(mask)


def choose_step(door, projection, standoff, axes=AXES):
    state = approach_fields(door)
    yaw, distance, lateral = state['heading_deg'], state['distance_m'], state['lateral_m']
    normal = np.asarray(door['toward'])
    center = np.asarray(door['center'])
    jambs = np.asarray(door['jambs'])
    footprint = normal[0] * FRONT_M + abs(normal[1]) * HALF_WIDTH_M
    if normal[0] < .45 or distance < footprint + MARGIN_M or distance > .85:
        raise ValueError('door outside the pre-threshold approach envelope')
    if abs(yaw) <= HEADING_TOLERANCE_DEG and abs(lateral) <= LATERAL_TOLERANCE_M and distance <= standoff + .010:
        return None

    if abs(yaw) > HEADING_TOLERANCE_DEG and distance > .17:
        turn = 'rotate-left' if yaw > 0 else 'rotate-right'
        duration = min(.25, max(.038, (abs(yaw) - .45) / TURN_RATE_BOUND_DEG_S))
        while duration >= .034:
            angle = math.copysign(math.radians(TURN_RATE_BOUND_DEG_S * duration), yaw)
            c, s = math.cos(angle), math.sin(angle)
            if in_view(projection, jambs @ np.array([[c, -s], [s, c]])):
                return turn, 35, duration, np.zeros(2)
            duration -= .006 if duration < .085 else .018

    target = center - max(standoff, footprint + MARGIN_M) * normal
    order = ('forward', 'backward', 'right', 'left')
    moves = []
    for action in order:
        x, y, speed, upper_speed = axes[action]
        unit = np.array([x, y])
        remaining = float(target @ unit)
        if remaining <= .012:
            continue
        if x > 0 and abs(yaw) <= HEADING_TOLERANCE_DEG and abs(lateral) > LATERAL_TOLERANCE_M:
            continue
        if x and distance <= standoff + .010:
            continue
        cap = .21 if x else .32
        duration = min(cap, max(.045 if x else .085, (remaining - .004) / upper_speed))
        while duration >= (.042 if x else .07):
            bound = upper_speed * duration * unit
            if distance - (normal @ bound) >= footprint + MARGIN_M and in_view(projection, jambs - bound):
                moves.append((np.linalg.norm(target - bound), action, speed, duration, bound))
                break
            duration -= .012
    if not moves:
        raise ViewLimited('no visible bounded step toward the pre-door target')
    _, action, speed, duration, bound = min(moves, key=lambda row: row[0])
    return action, speed, duration, bound


def blocked(door, obstacles, action, bound):
    normal = np.asarray(door['toward'])
    for point in map(np.asarray, obstacles):
        if point @ normal >= door['wall_plane_m'] - .035:
            continue
        if action.startswith('rotate'):
            if np.linalg.norm(point) < .17:
                return True
            continue
        if bound @ bound > 0.:
            u = np.clip(float((point @ bound) / (bound @ bound)), 0., 1.)
            if np.linalg.norm(point - u * bound) < .125:
                return True
    return False


def choose_wall_step(walls, obstacles, direction=None, previous=None, axes=AXES):
    """Choose a bounded step on the same side of a wall, with floor-line support."""
    choices = []
    barriers = list(obstacles)
    for wall in walls:
        normal = np.asarray(wall['toward'])
        tangent = np.array([-normal[1], normal[0]])
        lo, hi = wall['span_m']
        count = max(2, math.ceil((hi - lo) / .035) + 1)
        barriers.extend(wall['wall_plane_m'] * normal + along * tangent
                        for along in np.linspace(lo, hi, count))
    for wall in walls:
        normal = np.asarray(wall['toward'])
        distance = wall['wall_plane_m']
        if not .18 <= distance <= .65:
            continue
        if previous is not None and (normal @ previous['toward'] < .90
                                     or abs(distance - previous['wall_plane_m']) > .12):
            continue
        tangent = np.array([-normal[1], normal[0]])
        for sign in ((direction,) if direction is not None else (-1, 1)):
            ahead = tangent * sign
            lo, hi = sorted(sign * edge for edge in wall['span_m'])
            if lo > .08 or hi < .14:
                continue
            correction = float(np.clip(distance - WALL_GAP_M, -.055, .055))
            target = ahead * .085 + normal * correction
            footprint = abs(normal[0]) * FRONT_M + abs(normal[1]) * HALF_WIDTH_M
            for action, (x, y, speed, speed_bound) in axes.items():
                unit = np.array([x, y])
                remaining = float(target @ unit)
                if remaining < .018 or unit @ ahead < -.15:
                    continue
                advance_rate = speed_bound * float(unit @ ahead)
                duration = min(.37, remaining / speed_bound)
                if advance_rate > 0:
                    duration = min(duration, (hi - .08) / advance_rate)
                if duration < (.065 if speed == 65 else .08):
                    continue
                bound = duration * speed_bound * unit
                progress = float(bound @ ahead)
                if distance - normal @ bound < footprint + MARGIN_M + .035:
                    continue
                if blocked(wall, barriers, action, bound):
                    continue
                # Prefer advancing beside the wall to repeatedly correcting its offset.
                cost = float(np.linalg.norm(target - bound) - .3 * progress)
                choices.append((cost, action, speed, duration, sign, wall))
    if not choices:
        raise ViewLimited('no supported clear step along the wall')
    _, action, speed, duration, sign, wall = min(choices, key=lambda item: item[0])
    return action, speed, duration, sign, wall


def load_ras2_optics(folder):
    # Reuse the optics installed for ras2's existing close-range pickup.
    spec = importlib.util.spec_from_file_location('_ras2_pick_geometry', folder / 'geometry.py')
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    lens = dict(model='opencv_fisheye',
                K=[[module.CAMERA_FX_PX, 0., module.CAMERA_CX_PX],
                   [0., module.CAMERA_FY_PX, module.CAMERA_CY_PX], [0., 0., 1.]],
                D=list(module.CAMERA_FISHEYE_D))

    def mounting(pose):
        origin, _, _ = module._camera_geometry(pose)
        return np.asarray(origin) / 100., np.asarray(module._camera_rotation(pose)).T

    return lens, mounting


def run(args):
    rig = getattr(args, 'rig', 'ras1')
    perimeter = getattr(args, 'perimeter', False)
    if socket.gethostname() != rig:
        raise ValueError(f'expected {rig} to match the device hostname')
    if perimeter and rig == 'ras1':
        raise ValueError('perimeter mode requires ras2 or ugrp1 drive calibration')
    if not .125 <= args.stop_distance_cm / 100 <= .65:
        raise ValueError('expected a pre-threshold stop distance between 12.5 and 65 cm')
    sys.path.insert(0, str(args.runtime))
    import masterpi_control as control

    jpeg_camera = rig in ('ras2', 'ugrp1')
    if jpeg_camera:
        from camera_source import CameraSource
    allowed_wrists = PITCHES
    if rig == 'ras2':
        if args.ras2_optics is None:
            raise ValueError('ras2 requires its installed pickup optics')
        sys.path.insert(0, str(args.ras2_optics))
        profile, mounting = load_ras2_optics(args.ras2_optics)
        from poses import servo_steps
        axes = RAS2_AXES
        scan_pans = (1300, 1700, 1100, 1900)
        scan_wrist = 650
    elif rig == 'ugrp1':
        if args.lens is None:
            raise ValueError('ugrp1 requires its installed camera lens profile')
        profile = json.loads(args.lens.read_text())
        if profile.get('model') != 'opencv_pinhole':
            raise ValueError('expected the installed ugrp1 pinhole lens profile')
        mounting = camera_geometry
        axes, scan_pans = UGRP1_AXES, (1256, 1744, 1100, 1900)
        scan_wrist = UGRP1_WRIST
        allowed_wrists = (UGRP1_WRIST,)
        if args.prepare_camera:
            pickup = Path.home() / 'MasterPi/tools/red_block'
            sys.path.insert(0, str(pickup))
            from poses import POSE_SEARCH, servo_steps
    else:
        if args.lens is None:
            raise ValueError('ras1 requires its floor profile')
        profile = json.loads(args.lens.read_text())
        mounting = None
        axes, scan_pans = AXES, SEARCH_PANS
        scan_wrist = 740
    path = args.output
    path.mkdir(parents=True, exist_ok=False)
    result = dict(robot=rig, status='hold', stopped=False, commands=[], observations=[], walls=[],
                  metric_accuracy_verified=False)
    started = time.monotonic()
    cap = None
    standoff = args.stop_distance_cm / 100
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGALRM):
        signal.signal(sig, interrupted)
    signal.alarm(720 if perimeter else 165)

    def capture(label, frames, *, scanning=False):
        pose = control.load_pose_state()
        if (pose.get(4) != 2320 or pose.get(5) != 1320 or pose.get(3) not in allowed_wrists
                or (not scanning and pose.get(6) != 1500)):
            raise ValueError('unexpected fixed-camera posture')
        low, high = (950, 2050) if perimeter else (min(scan_pans), max(scan_pans))
        survey_wrists = (scan_wrist, 500) if perimeter and rig == 'ras2' else (scan_wrist,)
        if scanning and (pose[3] not in survey_wrists or not low <= pose.get(6, 0) <= high):
            raise ValueError('unexpected survey posture')
        if mounting is None:
            projection = CameraProjection(profile, pose)
        else:
            scale = {'ras2': .55, 'ugrp1': .9}[rig] if perimeter else 1.
            projection = CameraProjection(profile, pose, mounting, rectified_scale=scale)
        blobs, files = [], []
        if jpeg_camera:
            frames = min(frames, 11)
        for idx in range(frames):
            if jpeg_camera:
                data, _ = cap.read()
                time.sleep(.115)
                if idx >= frames - 5 and any(hashlib.sha256(data).hexdigest() == old['sha256'] for old in files):
                    continue
            else:
                ok, image = cap.read()
                if not ok or image.shape != (480,640,3):
                    raise RuntimeError('camera read failed')
            if idx < frames - 5:
                continue
            if not jpeg_camera:
                ok,jpg = cv2.imencode('.jpg',image)
                if not ok:
                    raise RuntimeError('cannot encode camera JPEG')
                data = jpg.tobytes()
            filename = f'{label}-{len(blobs)}.jpg'
            (path / filename).write_bytes(data)
            blobs.append(data)
            files.append(dict(file=filename,sha256=hashlib.sha256(data).hexdigest()))
        if control.load_pose_state() != pose:
            raise RuntimeError('camera posture changed')
        if len(blobs) < 3:
            raise RuntimeError('could not read three fresh camera frames')
        return pose, projection, blobs, files

    def read_door(label, scan):
        pose, projection, blobs, files = scan
        try:
            door = geometry(blobs, projection)
        except ValueError as error:
            raise DoorNotObserved(str(error)) from error
        entry = dict(label=label,pose=pose,frames=files,t=time.monotonic()-started,**approach_fields(door),**door)
        result['observations'].append(entry)
        print(f'{label}: heading={entry["heading_deg"]:+.1f} lateral={entry["lateral_m"]:+.3f} distance={entry["distance_m"]:.3f}',flush=True)
        return entry, projection, obstacle_points(blobs[-1],pose,projection)

    def observe(label, frames, *, scanning=False):
        return read_door(label, capture(label, frames, scanning=scanning))

    def read_wall(label, scan):
        pose, projection, blobs, files = scan
        wall = wall_geometry(blobs, projection)
        wall.update(label=label, pose=pose, frames=files)
        result['walls'].append(wall)
        return wall

    def settle(label, frames=13):
        try:
            return observe(label,frames)
        except DoorNotObserved:
            time.sleep(.38)
            return observe(label+'-retry',19)

    def set_camera(servo, *, pan=None, wrist=None):
        for joint, pwm in ((3,wrist),(6,pan)):
            if pwm is not None and control.load_pose_state().get(joint) != pwm:
                servo.write_servo(joint,pwm,.5)
                time.sleep(.61)

    def drive(motors, action, speed, duration, phase):
        if rig == 'ugrp1' or (rig == 'ras2' and not perimeter):
            duration = min(duration, .10)
        command = dict(action=action,speed=speed,duration_s=duration,phase=phase,
                       t=time.monotonic()-started)
        result['commands'].append(command)
        control._run_motion(motors,control.drive_speeds(action,speed),duration)
        command['t_stopped']=time.monotonic()-started
        time.sleep(.27)

    def follow_perimeter(servo, motors):
        from ras2_wall_perimeter import Perimeter, bearing_turn, ground_pose, tracking_support, wall_turn

        forward_action = next(action for action, (x, _, _, _) in axes.items() if x == 1.)
        tracker = Perimeter(forward_action=forward_action)
        if rig == 'ugrp1':
            right_views = ((1256, scan_wrist), (1100, scan_wrist))
            front_views = ((1500, scan_wrist), (1350, scan_wrist), (1650, scan_wrist))
            corridor = np.array([(x, y) for x in (.30, .37) for y in (-.08, 0., .08)])
        else:
            right_views = ((1100, 650), (950, 650), (950, 500), (1100, 500))
            front_views = ((1500, 500), (1500, 650), (1900, 650))
            corridor = np.array([[.23, -.08], [.23, .08], [.29, 0.]])
        result.update(mode='perimeter', route=[], corners=0, lap_completed=False)
        set_camera(servo, pan=1500, wrist=scan_wrist)

        def survey(label, scan):
            pose, projection, blobs, files = scan
            try:
                walls = wall_lines(blobs, projection, limit=2)
            except ValueError:
                walls = []
            result['walls'].extend(dict(wall, label=label, pose=pose, frames=files) for wall in walls)
            try:
                doorway = geometry(blobs, projection)
            except ValueError:
                pass
            else:
                result['observations'].append(dict(label=label, pose=pose, frames=files, **doorway))
            obstacles = obstacle_points(blobs[-1], pose, projection)
            if rig == 'ugrp1':
                visible = visible_ground_samples(projection, corridor)
            else:
                visible = np.array([in_view(projection, corridor)])
            return walls, obstacles, visible

        if motors is None:
            covered = np.zeros(len(corridor) if rig == 'ugrp1' else 1, dtype=bool)
            for pan, wrist in (*right_views, *front_views):
                set_camera(servo, pan=pan, wrist=wrist)
                label = f'perimeter-inspect-{pan}-{wrist}'
                walls, obstacles, visible = survey(label, capture(label, 6, scanning=True))
                covered |= visible
                print(json.dumps(dict(pan=pan, walls=len(walls), obstacles=len(obstacles),
                                      forward_visible=bool(covered.all()))),
                      flush=True)
            set_camera(servo, pan=1500, wrist=scan_wrist)
            result['forward_corridor_visible'] = bool(covered.all())
            return

        previous = None
        started_forward = False
        for step in range(420):
            label = f'perimeter-{step:03d}'
            if previous is None:
                previous = capture(label, 6, scanning=True)
            walls, obstacles, visible = survey(label, previous)
            local_walls = walls.copy()
            scans = [previous]
            if step == 0:
                initial_views = (front_views[-1], right_views[1], right_views[0])
                for pan, wrist in initial_views:
                    set_camera(servo, pan=pan, wrist=wrist)
                    previous = capture(f'{label}-pan-{pan}-{wrist}', 6, scanning=True)
                    scans.append(previous)
                    local_walls, more_obstacles, more_visible = survey(f'{label}-pan-{pan}-{wrist}', previous)
                    walls.extend(local_walls)
                    obstacles.extend(more_obstacles)
                    visible |= more_visible
            try:
                plan = tracker.plan(walls, obstacles, visible.all())
            except ValueError:
                # The front and wall-side views overlap. Revisit both only
                # when the fixed travel view lacks geometry for the next move.
                for pan, wrist in (*right_views, *front_views):
                    if any((scan[0][6], scan[0][3]) == (pan, wrist) for scan in scans):
                        continue
                    set_camera(servo, pan=pan, wrist=wrist)
                    previous = capture(f'{label}-pan-{pan}-{wrist}', 6, scanning=True)
                    scans.append(previous)
                    more_walls, more_obstacles, more_visible = survey(f'{label}-pan-{pan}-{wrist}', previous)
                    local_walls = more_walls
                    walls.extend(more_walls)
                    obstacles.extend(more_obstacles)
                    visible |= more_visible
                    try:
                        plan = tracker.plan(walls, obstacles, visible.all())
                    except ValueError:
                        continue
                    break
                else:
                    tracker.plan(walls, obstacles, visible.all())
                    raise RuntimeError('perimeter survey did not produce a motion plan')

            result['corners'] = tracker.corners
            if plan is None:
                result.update(status='perimeter_complete', lap_completed=True)
                return
            action, duration, phase = plan
            if phase != 'perimeter_forward' and len(scans) > 1:
                best = max(scans, key=lambda scan: tracking_support(scan[2][-1], scan[1]))
                if best[0] != previous[0]:
                    set_camera(servo, pan=best[0][6], wrist=best[0][3])
                    previous = capture(f'{label}-tracking-pose', 6, scanning=True)
                    local_walls, _, _ = survey(f'{label}-tracking-pose', previous)
            if phase == 'perimeter_forward' and not started_forward:
                # Establish physical forward progress before longer segments.
                duration = min(duration, .10)
            if phase == 'perimeter_forward':
                def facing_tracked_wall():
                    tracked = tracker.side_wall
                    return ((previous[0][6], previous[0][3]) in right_views and
                            any(np.dot(wall['toward'], tracked['toward']) > .93
                                and abs(wall['wall_plane_m'] - tracked['wall_plane_m']) < .09
                                for wall in local_walls))

                if not facing_tracked_wall():
                    for pan, wrist in right_views:
                        set_camera(servo, pan=pan, wrist=wrist)
                        name = f'{label}-track-right-{pan}-{wrist}'
                        previous = capture(name, 6, scanning=True)
                        local_walls, side_obstacles, seen_front = survey(name, previous)
                        if facing_tracked_wall():
                            checked = tracker.plan(local_walls + walls, side_obstacles + obstacles,
                                                   (visible | seen_front).all())
                            if checked is None or checked[2] != 'perimeter_forward':
                                raise ViewLimited('the right-looking view did not confirm the forward segment')
                            duration = min(duration, checked[1])
                            break
                    else:
                        raise ViewLimited('the right-facing camera cannot see the tracked wall')
            if control.load_pose_state() != previous[0]:
                raise RuntimeError('camera posture changed before perimeter movement')
            drive(motors, action, 35, duration, phase)
            result['commands'][-1]['camera_pan'] = previous[0][6]
            result['commands'][-1]['camera_wrist'] = previous[0][3]
            current = capture(f'{label}-after', 6, scanning=True)
            def consistent(motion):
                if motion is None:
                    return False
                delta, yaw = motion
                if phase == 'perimeter_forward':
                    return delta[0] >= .003 and abs(delta[1]) <= max(.013, delta[0] * .55)
                sign = 1 if action == 'rotate-left' else -1
                return yaw * sign >= .5 and np.linalg.norm(delta) <= .025

            motion, evidence = ground_pose(previous[2][-1], current[2][-1], current[1])
            for scale in (.75, .90, 1.):
                if consistent(motion):
                    break
                view = CameraProjection(profile, current[0], mounting, rectified_scale=scale)
                motion, evidence = ground_pose(previous[2][-1], current[2][-1], view)
            if not consistent(motion):
                if motion is not None:
                    evidence = dict(reason='estimated_motion_disagrees_with_the_command')
                motion = None
            if motion is None and phase != 'perimeter_forward':
                new_walls, _, _ = survey(f'{label}-turn-check', current)
                motion, turn_evidence = wall_turn(local_walls, new_walls, 1 if action == 'rotate-left' else -1,
                                                  allow_single=phase == 'perimeter_align')
                if motion is not None:
                    evidence = turn_evidence
                else:
                    bearing = bearing_turn(previous[2][-1], current[2][-1], current[1],
                                           1 if action == 'rotate-left' else -1)
                    if bearing is not None:
                        motion, evidence = bearing
                        tracker.bearing_only_turns += int(tracker.anchor is not None)
            if motion is None:
                raise ViewLimited(f'floor features could not verify {phase}: {evidence["reason"]}')
            delta, yaw = motion
            if phase == 'perimeter_forward':
                if delta[0] < .003 or abs(delta[1]) > max(.013, delta[0] * .55):
                    raise ViewLimited('front drive did not produce verified forward progress')
                started_forward = True
            elif yaw * (1 if action == 'rotate-left' else -1) < .5:
                raise ViewLimited('turn did not produce verified yaw in the commanded direction')
            tracker.update(delta, yaw)
            entry = dict(step=step + 1, phase=phase, x_m=float(tracker.xy[0]), y_m=float(tracker.xy[1]),
                         yaw_deg=tracker.yaw, corners=tracker.corners, travel_m=tracker.travel, floor=evidence)
            if phase == 'perimeter_forward':
                entry['side_wall'] = tracker.side_wall
            result['route'].append(entry)
            result['bearing_only_turns'] = tracker.bearing_only_turns
            print(f'{label}: {phase} x={entry["x_m"]:.3f} y={entry["y_m"]:.3f} '
                  f'yaw={tracker.yaw:+.1f} corners={tracker.corners}', flush=True)
            previous = current
        raise ViewLimited('perimeter movement limit reached before returning to the start')

    def acquire(servo, motors):
        direction, previous = None, None
        wall_steps, turns = 0, 0
        for attempt in range(MAX_WALL_STEPS + MAX_ACQUISITION_TURNS + 1):
            set_camera(servo, pan=1500)
            try:
                if attempt == 0:
                    return settle('front-0',42)
                front = capture(f'front-{attempt}',13)
                return read_door(f'front-{attempt}',front)
            except DoorNotObserved:
                pass
            set_camera(servo,wrist=scan_wrist)
            candidates, walls, nearby = [], [], []
            if previous is None:
                pans = (1500, *scan_pans)
            else:
                nx, ny = previous['toward']
                side = scan_pans[2::-2] if direction * nx < 0 else scan_pans[3:0:-2]
                pans = tuple(dict.fromkeys((1500, previous['pose'][6], *side)))
            for pan in pans:
                set_camera(servo,pan=pan)
                label = f'survey-{attempt}-{pan}'
                scan = capture(label,13,scanning=True)
                try:
                    door, door_projection, obstacles = read_door(label,scan)
                except DoorNotObserved:
                    pose, wall_projection, blobs, _ = scan
                    nearby.extend(obstacle_points(blobs[-1],pose,wall_projection))
                    try:
                        walls.append(read_wall(label,scan))
                    except ValueError:
                        continue
                    continue
                if pan == 1500:
                    return door, door_projection, obstacles
                nearby.extend(obstacles)
                bearing=math.degrees(math.atan2(door['center'][1],door['center'][0]))
                if door['distance_m'] >= .21 and abs(bearing) >= 8:
                    candidates.append((abs(bearing),bearing,door))
            set_camera(servo,pan=1500)
            if candidates:
                if turns >= MAX_ACQUISITION_TURNS:
                    raise DoorNotObserved('door still outside the front view after bounded acquisition')
                _, bearing, door = min(candidates, key=lambda item: item[0])
                action = 'rotate-left' if bearing > 0 else 'rotate-right'
                if blocked(door,nearby,action,np.zeros(2)):
                    raise ViewLimited('obstacle beside the doorway acquisition turn')
                duration = min(.37,max(.09,(abs(bearing)-5.)/TURN_RATE_BOUND_DEG_S))
                drive(motors,action,35,duration,'bring_door_into_front_view')
                turns += 1
                direction, previous = None, None
                continue
            if wall_steps >= MAX_WALL_STEPS:
                raise DoorNotObserved('no doorway within the bounded wall search')
            action,speed,duration,direction,previous = choose_wall_step(walls,nearby,direction,previous,axes)
            print(f'wall step {wall_steps+1}: {action} at estimated gap {previous["wall_plane_m"]:.3f} m', flush=True)
            drive(motors,action,speed,duration,'follow_green_wall')
            wall_steps += 1
        raise DoorNotObserved('wall and door search budget reached')

    def tilt_for_view(servo, previous, label, max_range_change=.045):
        if previous['distance_m'] > .50:
            raise ViewLimited('door is too far to reframe using the near wrist poses')
        original = allowed_wrists.index(previous['pose'][3])
        for pitch in allowed_wrists[original+1:]:
            set_camera(servo, wrist=pitch)
            try:
                observed, projection, obstacles = settle(f'{label}-tilt-{pitch}')
            except DoorNotObserved:
                continue
            if (abs(observed['distance_m'] - previous['distance_m']) > max_range_change
                    or abs(observed['width_m'] - previous['width_m']) > .08):
                raise ValueError('door geometry changed unexpectedly after reframing')
            return observed, projection, obstacles
        raise ViewLimited('door ends could not be recovered with the front camera')

    def observe_after_step(servo, previous, label, bound):
        try:
            return settle(label)
        except DoorNotObserved:
            # Reframing here follows a chassis movement. Include that
            # segment's range-change bound in the consistency check.
            max_range_change = .045 + abs(np.asarray(previous['toward']) @ bound)
            return tilt_for_view(servo, previous, label, max_range_change)

    try:
        with control.acquire_actuator_lease(owner='ras1-front-camera-door-approach'):
            motors = control.MotorTransport()
            servo = control.ServoTransport()
            try:
                control.stop_all(motors,context='door-approach-start')
                if jpeg_camera:
                    cap = CameraSource()
                else:
                    cap = cv2.VideoCapture(0,cv2.CAP_V4L2)
                    cap.set(3,640)
                    cap.set(4,480)
                pose = control.load_pose_state()
                if rig == 'ras2' and args.prepare_camera:
                    target = {3: 740, 4: 2320, 5: 1320, 6: 1500}
                    for joint, pwm, duration in servo_steps(pose or None, target, lowering=True):
                        servo.write_servo(joint,pwm,duration)
                        time.sleep(duration+.12)
                    pose = control.load_pose_state()
                if rig == 'ugrp1' and args.prepare_camera:
                    if pose.get(4) != 2320 or pose.get(5) != 1320:
                        target = dict(POSE_SEARCH)
                        target[6] = 1500
                        for joint, pwm, duration in servo_steps(pose or None, target, lowering=True):
                            servo.write_servo(joint, pwm, duration)
                            time.sleep(duration + .12)
                    set_camera(servo, wrist=scan_wrist, pan=1500)
                    pose = control.load_pose_state()
                if pose.get(4)!=2320 or pose.get(5)!=1320 or pose.get(3) not in allowed_wrists:
                    raise ValueError('set the known search arm posture before running')
                if rig == 'ugrp1' and not perimeter and pose.get(6) != 1500:
                    set_camera(servo, pan=1500)
                if args.move:
                    readings = []
                    for _ in range(10):
                        try:
                            voltage = control.probe_hardware()['battery_mv']
                        except control.ControlError:
                            continue
                        if any(abs(voltage - other) <= 500 for other in readings):
                            result['battery_mv'] = voltage
                            break
                        readings.append(voltage)
                    if 'battery_mv' not in result:
                        raise ValueError('controller battery check did not stabilize')
                    if perimeter:
                        follow_perimeter(servo,motors)
                    else:
                        current, projection, obstacles = acquire(servo,motors)
                else:
                    if perimeter:
                        follow_perimeter(servo, None)
                    else:
                        scan = capture('initial',42)
                        try:
                            read_door('initial',scan)
                        except DoorNotObserved:
                            read_wall('initial',scan)
                if not args.move:
                    result['status']='observed'
                elif not perimeter:
                    for step in range(MAX_APPROACH_STEPS):
                        try:
                            move = choose_step(current,projection,standoff,axes)
                        except ViewLimited:
                            current,projection,obstacles=tilt_for_view(servo,current,f'reframe-{step:02d}')
                            continue
                        if move is None:
                            # Finish on two independent settled frame groups.
                            following, following_projection, following_obstacles = settle(f'finish-{step:02d}',18)
                            try:
                                confirmed = choose_step(following,following_projection,standoff,axes) is None
                            except ViewLimited:
                                confirmed = False
                            if confirmed:
                                result['status']='in_front_of_door'
                                break
                            current,projection,obstacles=following,following_projection,following_obstacles
                            continue
                        action,speed,duration,bound=move
                        if blocked(current,obstacles,action,bound):
                            raise ValueError('observed obstruction along next movement')
                        if control.load_pose_state()!=current['pose']:
                            raise RuntimeError('camera posture changed before movement')
                        drive(motors,action,speed,duration,'fixed_front_approach')
                        following,projection,obstacles=observe_after_step(servo,current,f'step-{step+1:02d}',bound)
                        if (abs(following['width_m']-current['width_m'])>.08
                                or abs(following['distance_m']-current['distance_m'])>.14):
                            raise ValueError('door geometry changed across movement')
                        current=following
                    if result['status']=='hold':
                        result['reason']='bounded approach limit reached'
            finally:
                control.stop_all(motors,context='door-approach-final')
                result['stopped']=True
    except Exception as error:
        result['reason']=str(error)
    finally:
        if cap:
            if jpeg_camera:
                cap.close()
            else:
                cap.release()
        signal.alarm(0)
        (path/'result.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps({key:value for key,value in result.items() if key not in ('commands','observations','walls','route')}),flush=True)
    return result['status']=='hold'


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output',type=Path)
    parser.add_argument('--rig',choices=('ras1','ras2','ugrp1'),default='ras1')
    parser.add_argument('--lens',type=Path,help='ras1 floor profile or ugrp1 installed lens profile')
    parser.add_argument('--ras2-optics',type=Path,help='ras2 installed red-block tools directory')
    parser.add_argument('--prepare-camera',action='store_true',help='set the established search camera posture')
    parser.add_argument('--runtime',type=Path,required=True)
    parser.add_argument('--stop-distance-cm',type=float,default=22.)
    parser.add_argument('--move',action='store_true',help='search, align and approach the door in one run')
    parser.add_argument('--perimeter', action='store_true', help='drive one wall-parallel lap on ras2 or ugrp1 with --move')
    return run(parser.parse_args())


if __name__=='__main__':
    raise SystemExit(main())
