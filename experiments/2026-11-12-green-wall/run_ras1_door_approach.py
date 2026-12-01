"""Find the doorway, square ras1 to its normal, and stop on the near side."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import signal
import socket
import sys
import time

import cv2
import numpy as np

from ras1_door_observation import CameraProjection, geometry, wall_geometry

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


def choose_step(door, projection, standoff):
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
        x, y, speed, upper_speed = AXES[action]
        unit = np.array([x, y])
        remaining = float(target @ unit)
        if remaining <= .012:
            continue
        if action == 'right' and abs(yaw) <= HEADING_TOLERANCE_DEG and abs(lateral) > LATERAL_TOLERANCE_M:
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


def choose_wall_step(walls, obstacles, direction=None, previous=None):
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
            for action, (x, y, speed, speed_bound) in AXES.items():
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


def run(args):
    if socket.gethostname() != 'ras1':
        raise ValueError('ras1 only')
    if not .125 <= args.stop_distance_cm / 100 <= .65:
        raise ValueError('expected a pre-threshold stop distance between 12.5 and 65 cm')
    sys.path.insert(0, str(args.runtime))
    import masterpi_control as control

    profile = json.loads(args.lens.read_text())
    path = args.output
    path.mkdir(parents=True, exist_ok=False)
    result = dict(status='hold', stopped=False, commands=[], observations=[], walls=[],
                  metric_accuracy_verified=False)
    started = time.monotonic()
    cap = None
    standoff = args.stop_distance_cm / 100
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGALRM):
        signal.signal(sig, interrupted)
    signal.alarm(165)

    def capture(label, frames, *, scanning=False):
        pose = control.load_pose_state()
        if (pose.get(4) != 2320 or pose.get(5) != 1320 or pose.get(3) not in PITCHES
                or (not scanning and pose.get(6) != 1500)):
            raise ValueError('unexpected fixed-camera posture')
        if scanning and (pose[3] != 740 or not 945 <= pose.get(6, 0) <= 2055):
            raise ValueError('unexpected survey posture')
        projection = CameraProjection(profile, pose)
        blobs, files = [], []
        for idx in range(frames):
            ok, image = cap.read()
            if not ok or image.shape != (480,640,3):
                raise RuntimeError('camera read failed')
            if idx < frames - 5:
                continue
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
        command = dict(action=action,speed=speed,duration_s=duration,phase=phase,
                       t=time.monotonic()-started)
        result['commands'].append(command)
        control._run_motion(motors,control.drive_speeds(action,speed),duration)
        command['t_stopped']=time.monotonic()-started
        time.sleep(.27)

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
            set_camera(servo,wrist=740)
            candidates, walls, nearby = [], [], []
            if previous is None:
                pans = (1500, *SEARCH_PANS)
            else:
                nx, ny = previous['toward']
                side = (945, 1170) if direction * nx < 0 else (2055, 1830)
                pans = tuple(dict.fromkeys((1500, previous['pose'][6], *side)))
            for pan in pans:
                set_camera(servo,pan=pan)
                label = f'survey-{attempt}-{pan}'
                scan = capture(label,13,scanning=True)
                try:
                    door, door_projection, obstacles = read_door(label,scan)
                except DoorNotObserved:
                    pose, wall_projection, blobs, files = scan
                    nearby.extend(obstacle_points(blobs[-1],pose,wall_projection))
                    try:
                        wall = wall_geometry(blobs,wall_projection)
                    except ValueError:
                        continue
                    wall.update(label=label,pose=pose,frames=files)
                    walls.append(wall)
                    result['walls'].append(wall)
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
            action,speed,duration,direction,previous = choose_wall_step(walls,nearby,direction,previous)
            drive(motors,action,speed,duration,'follow_green_wall')
            wall_steps += 1
        raise DoorNotObserved('wall and door search budget reached')

    def tilt_for_view(servo, previous, label, max_range_change=.045):
        if previous['distance_m'] > .50:
            raise ViewLimited('door is too far to reframe using the near wrist poses')
        original = PITCHES.index(previous['pose'][3])
        for pitch in PITCHES[original+1:]:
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
                cap = cv2.VideoCapture(0,cv2.CAP_V4L2)
                cap.set(3,640)
                cap.set(4,480)
                pose = control.load_pose_state()
                if pose.get(4)!=2320 or pose.get(5)!=1320 or pose.get(3) not in PITCHES:
                    raise ValueError('set the known ras1 search arm posture before running')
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
                    current, projection, obstacles = acquire(servo,motors)
                else:
                    current, projection, obstacles = settle('initial',42)
                if not args.move:
                    result['status']='observed'
                else:
                    for step in range(MAX_APPROACH_STEPS):
                        try:
                            move = choose_step(current,projection,standoff)
                        except ViewLimited:
                            current,projection,obstacles=tilt_for_view(servo,current,f'reframe-{step:02d}')
                            continue
                        if move is None:
                            # Finish on two independent settled frame groups.
                            following, following_projection, following_obstacles = settle(f'finish-{step:02d}',18)
                            try:
                                confirmed = choose_step(following,following_projection,standoff) is None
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
            cap.release()
        signal.alarm(0)
        (path/'result.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps({key:value for key,value in result.items() if key not in ('commands','observations','walls')}),flush=True)
    return result['status']=='hold'


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output',type=Path)
    parser.add_argument('--lens',type=Path,required=True)
    parser.add_argument('--runtime',type=Path,required=True)
    parser.add_argument('--stop-distance-cm',type=float,default=22.)
    parser.add_argument('--move',action='store_true',help='search, align and approach the door in one run')
    return run(parser.parse_args())


if __name__=='__main__':
    raise SystemExit(main())
