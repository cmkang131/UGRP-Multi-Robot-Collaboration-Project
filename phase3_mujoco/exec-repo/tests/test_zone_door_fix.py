"""FIN-P2_N03_S03 r2 and FIN-P2_N03_S10 r1: two repairs of the multi-carry carry navigation, both default off.

Door give-up (--robot-points-fix). r2's first carry ended at 350 s with no_clear_stopping_point on all seven stopping points ("no clear way to the stopping
point"). The recorded place memory of r2 (out-r2/summary.json, list frame, the frame of r2's first tick: world pose (-0.20, -2.08, 0.159)) holds nine floor
points 0.3 m in front of the door lane, put there by the look at the first far stop (302.9-303.8 s) while r3 drove through the door and on toward the
box room: r3's measured place then (2.3, -1.3), its gripper 0.4 m ahead of it. r3 had gone on when r2 planned (r3 at (1.5, -2.05), r2 at (2.27, -1.84)), but the
memory kept the points and every straight way north to the door passed them.
"""
import math
import unittest

import numpy as np

from harness import carry_nav_v1 as NM
from scripts import run_grasp_act_student as solo

FRAME0 = (-0.2, -2.08, 0.1589)                       # world pose of r2 at its first tick = the list frame (team.json starts)
DOOR_W, DOOR_LEFT_W, DOOR_RIGHT_W = (3.05, -1.1), (3.05, -0.85), (3.05, -1.35)
# out-r2/summary.json approach_survey_v1.places.obstacle_points (x, y, range, standpoint x, y), list frame, before r2's last carry rows
MEMORY = [[0.926, 0.244, 0.958, 0.0, 0.0], [0.881, 0.193, 0.902, 0.0, 0.0], [0.485, -0.808, 0.943, 0.0, 0.0], [0.482, -0.828, 0.958, 0.0, 0.0],
          [0.888, 0.232, 0.918, 0.0, 0.0], [1.466, 1.413, 2.036, 0.0, 0.0], [1.487, 1.411, 2.049, 0.0, 0.0], [1.368, 2.207, 2.597, 0.0, 0.0],
          [1.346, 2.131, 2.521, 0.0, 0.0], [1.425, 2.217, 2.636, 0.0, 0.0], [0.712, 1.49, 1.651, 0.0, 0.0], [1.489, 1.458, 2.084, 0.0, 0.0],
          [0.597, 1.577, 1.686, 0.0, 0.0], [1.555, 1.455, 2.129, 0.0, 0.0], [0.268, 1.055, 1.088, 0.0, 0.0], [0.279, 1.058, 1.094, 0.0, 0.0],
          [0.595, 1.565, 1.674, 0.0, 0.0], [1.383, 2.148, 2.555, 0.0, 0.0], [1.474, 1.442, 2.061, 0.0, 0.0], [0.983, 0.26, 1.016, 0.0, 0.0],
          # the nine points seen from the first far stop (list (1.756, -0.57)): r3 on its way back through the door
          [2.633, 0.13, 1.122, 1.756, -0.57], [2.534, 0.186, 1.083, 1.756, -0.567], [2.632, 0.101, 1.103, 1.756, -0.57], [2.58, 0.077, 1.048, 1.756, -0.57],
          [2.479, 0.134, 1.009, 1.756, -0.57], [2.576, 0.046, 1.026, 1.756, -0.57], [2.559, 0.055, 1.018, 1.756, -0.57], [2.177, -0.043, 0.672, 1.756, -0.567],
          [2.256, -0.001, 0.755, 1.756, -0.567]]
TRAIL = MEMORY[20:]
R3_PASSING = [(2.28, -1.34)]                          # r3's measured place (world) during the look at the first far stop
R3_GONE, R1_WAITING, R2_AT_PLAN = (1.5, -2.05), (0.91, -0.41), (2.27, -1.84, 1.54)
OWN, PICKED = {'x': 0.7142523382078393, 'y': -0.8700136867513854, 'yaw': 2.893302744286725}, [0.5215044568583079, -0.8749082744582306]


def to_list(p):
    dx, dy = p[0] - FRAME0[0], p[1] - FRAME0[1]
    c, s = math.cos(FRAME0[2]), math.sin(FRAME0[2])
    return (dx * c + dy * s, -dx * s + dy * c)


def wall_points():
    """map-cfg walls of P2_N03_S03: the outer rectangle (-1.05..6.0, -3.6..1.45) and the divider at x 3.05 with the door gap -1.35..-0.85, a point every 0.1 m on the centre line."""
    pts = [(x, y) for y in (1.45, -3.6) for x in np.arange(-1.075, 6.025 + 1e-9, .1)]
    pts += [(x, y) for x in (-1.05, 6.0) for y in np.arange(-3.6, 1.45 + 1e-9, .1)]
    pts += [(3.05, y) for y in np.arange(-3.6, -1.35 + 1e-9, .1)] + [(3.05, y) for y in np.arange(-.85, 1.45 + 1e-9, .1)]
    return [to_list(p) for p in pts]


class Places:
    """Only the memory: `trail` is what the camera adds when it looks (the points of the robot that stands in view)."""
    def __init__(self, trail_in_view=()):
        self.obstacles = {i: (q[0], q[1], q[2], q[3], q[4], 'far_stop_1') for i, q in enumerate(MEMORY[:20])}
        self.walls, self.trail_in_view = {}, list(trail_in_view)

    def door(self, phase): return None
    def tall_thing_beyond_door(self): return None
    def open_distance(self, *a, **k): return 5.

    def observe(self, jpeg, posture, pose=None, phase=None, **k):
        for i, q in enumerate(self.trail_in_view):             # the memory is a 5 cm grid: the same point seen again is the same entry
            self.obstacles[100 + i] = (q[0], q[1], q[2], q[3], q[4], phase)


def nav_at(places, robots, pose_world, fix):
    nav = NM.CarryNav(solo, places, dict(OWN), [], 'zone_sign11', held_kind='red', picked=PICKED, zone_confirm_close=True, zone_close_fix=True, zone_close_far=True)
    door = {'x': to_list(DOOR_W)[0], 'y': to_list(DOOR_W)[1], 'left': list(to_list(DOOR_LEFT_W)), 'right': list(to_list(DOOR_RIGHT_W)), 'width_m': .5}
    nav.set_arena(door, wall_points())
    nav.door_lane_fix, nav.robot_points_fix = True, fix
    x, y = to_list(pose_world)
    nav.pose = {'x': x, 'y': y, 'yaw': pose_world[2] - FRAME0[2]}
    nav.pose_source = lambda: dict(nav.pose)
    nav.others_source = lambda: [to_list(r) for r in robots]
    nav.far_stops, nav.seen_close, nav.phase = len(NM.FAR_STOPS_M), True, 'approach'
    return nav


def look(nav, phase, pose, frames):
    """`frames` frames of a look of the door (the camera adds `Places.trail_in_view` to the memory at each)."""
    nav.rows, nav.arm, nav.i = [([0.] * 4, 0.)] * (frames + 3), [1.] * (frames + 3), 0
    nav.looks = [{'rows': [0, frames], 'pose': pose, 'phase': phase, 'near': True, 'what': 'door'}]
    for _ in range(frames):
        nav.step(b'', {})


class StaleRobotPoints(unittest.TestCase):
    def test_recorded_memory_rules_out_every_stopping_point(self):
        nav = nav_at(Places(), [R1_WAITING, R3_GONE], R2_AT_PLAN, False)
        nav.places.obstacles = {i: (q[0], q[1], q[2], q[3], q[4], 'far_stop_1') for i, q in enumerate(MEMORY)}
        nav._approach()
        self.assertEqual(nav.outcome, 'no_clear_way_to_door')
        step = nav.steps[-1]
        self.assertEqual(step['decision'], 'no_clear_stopping_point')
        self.assertEqual([t['standoff_m'] for t in step['tried']], [.9, .8, .75, 1.05, 1.2, .6, .5])
        self.assertTrue(all(t['why'] == 'no clear way to the stopping point' for t in step['tried']))

    def test_without_the_trail_the_same_memory_gives_a_way(self):
        nav = nav_at(Places(), [R1_WAITING, R3_GONE], R2_AT_PLAN, False)
        nav._approach()
        self.assertIsNone(nav.outcome)
        self.assertEqual(nav.phase, 'approach')

    def drive(self, fix):
        """r3 drives through the door and on toward the box room. The look at the first far stop (10 frames in the record, 3 here, r3 measured at (2.28, -1.34)) puts
        its points into the memory; one frame of the look beside the door at 306.2 s sees r3 at (2.06, -1.75); then r3 has gone on and r2 plans the stopping point."""
        places = Places(trail_in_view=TRAIL)
        nav = nav_at(places, [R1_WAITING] + R3_PASSING, R2_AT_PLAN, fix)
        look(nav, 'far_stop_1', {'x': 1.756, 'y': -0.57, 'yaw': 0.59}, 3)
        places.trail_in_view = []
        nav.others_source = lambda: [to_list(r) for r in (R1_WAITING, (2.06, -1.75))]
        look(nav, 'area_left', {'x': 1.756, 'y': -0.57, 'yaw': 1.39}, 1)
        nav.others_source = lambda: [to_list(r) for r in (R1_WAITING, R3_GONE)]
        nav.far_stops, nav.rows, nav.arm, nav.looks, nav.i = len(NM.FAR_STOPS_M), [], [], [], 0
        nav.phase = 'approach'
        nav._approach()
        return nav

    def test_the_switch_drops_the_points_of_a_robot_that_is_measured_where_they_were_put(self):
        nav = self.drive(True)
        self.assertIsNone(nav.outcome)
        self.assertEqual(nav.phase, 'approach')
        # what is left is farther than the radius from the robots measured at the looks (r3 passing, r1 waiting with the box it has just picked in the gripper:
        # the five points where that box lay, 0.2 m from r1, go too), and no point of the trail is left
        robots = [to_list(r) for r in (R1_WAITING, (2.06, -1.75), R3_GONE)]
        self.assertTrue(all(math.hypot(q[0] - r[0], q[1] - r[1]) >= NM.ROBOT_POINT_M for q in nav.places.obstacles.values() for r in robots))
        self.assertFalse([k for k in nav.places.obstacles if k >= 100])
        self.assertEqual(len(nav.places.obstacles), 15)
        self.assertEqual(nav.record()['robot_points_forgotten'], nav.robot_points_forgotten)
        self.assertGreaterEqual(nav.robot_points_forgotten, len(TRAIL))

    def test_the_default_keeps_the_trail_and_gives_up_as_recorded(self):
        nav = self.drive(False)
        self.assertEqual(nav.outcome, 'no_clear_way_to_door')
        self.assertEqual(len(nav.places.obstacles), 29)
        self.assertNotIn('robot_points_forgotten', nav.record())

    def test_a_stale_memory_of_another_origin_is_planned_around_once_without_the_camera_points(self):
        for fix, outcome, phase in ((False, 'no_clear_way_to_door', 'lower'), (True, None, 'approach')):
            with self.subTest(fix=fix):
                nav = nav_at(Places(), [R1_WAITING, R3_GONE], R2_AT_PLAN, fix)
                nav.places.obstacles = {i: (q[0], q[1], q[2], q[3], q[4], 'far_stop_1') for i, q in enumerate(MEMORY)}
                nav._approach()
                self.assertEqual(nav.outcome, outcome)
                self.assertEqual(nav.phase, phase)
                decisions = [s['decision'] for s in nav.steps]
                self.assertEqual('retry_without_camera_points' in decisions, fix)
                self.assertEqual(nav.camera_points_ignored, fix)
                if fix:
                    self.assertEqual(decisions[-3:], ['no_clear_stopping_point', 'retry_without_camera_points', 'approach'])
                    self.assertEqual(nav.record()['camera_points_ignored'], True)

    def test_the_retry_is_made_once_and_only_when_no_robot_is_at_the_door(self):
        nav = nav_at(Places(), [R1_WAITING, R3_GONE], R2_AT_PLAN, True)
        nav.places.obstacles = {i: (q[0], q[1], q[2], q[3], q[4], 'far_stop_1') for i, q in enumerate(MEMORY)}
        nav.others_source = lambda: [to_list(r) for r in (R1_WAITING, R3_GONE, (2.4, -1.1))]       # a robot on the door's axis 0.65 m from its centre
        nav._approach()
        self.assertEqual(nav.steps[-1]['decision'], 'door_busy_wait')
        self.assertFalse(nav.camera_points_ignored)
        # a wall of listed boxes across the whole way: nothing is left to plan with, and the second try gives up as before
        nav = nav_at(Places(), [R1_WAITING, R3_GONE], R2_AT_PLAN, True)
        nav.others = [to_list((.1 * i, -1.5)) + (0.,) for i in range(30)]
        nav._approach()
        self.assertEqual([s['decision'] for s in nav.steps if s['decision'].startswith(('retry', 'no_clear'))],
                         ['no_clear_stopping_point', 'retry_without_camera_points', 'no_clear_stopping_point'])
        self.assertEqual(nav.outcome, 'no_clear_way_to_door')

    def test_a_point_farther_than_the_radius_from_every_robot_stays(self):
        places = Places()
        nav = nav_at(places, [R1_WAITING, R3_GONE], R2_AT_PLAN, True)
        far = (R3_GONE[0] + NM.ROBOT_POINT_M + .05, R3_GONE[1])
        near = (R3_GONE[0] + NM.ROBOT_POINT_M - .05, R3_GONE[1])
        places.obstacles = {1: (*to_list(far), 1., 0., 0., 'x'), 2: (*to_list(near), 1., 0., 0., 'x')}
        nav._forget_robot_points()
        self.assertEqual(list(places.obstacles), [1])

    def test_no_measured_robot_changes_nothing(self):
        places = Places()
        nav = nav_at(places, [], R2_AT_PLAN, True)
        before = dict(places.obstacles)
        nav._forget_robot_points()
        self.assertEqual(places.obstacles, before)
        nav.others_source = None
        nav._forget_robot_points()
        self.assertEqual(places.obstacles, before)


if __name__ == '__main__':
    unittest.main()


# ---- --sign-raw-read: FIN-P2_N03_S10 r1, the door scan in front of sign 12 -------------------------------------------------------------------------------------------------
# tests/data_zone_door/00NNNN.jpg are frames of out-r1/rgb (file N = command row N; the robot (3.66, -1.22) in the destination room, camera posture of a carrying robot, base yaw
# at the frame in the comment). The sign stands at (3.9, -3.572) on the south wall; its floor point 0.32 m in front is (3.9, -3.252).
#   4402 yaw -0.58: no sign in view   4421 yaw -1.12 and 4440 yaw -1.65: look frames of the scan, the card whole and clear (upper right / upper left)
#   4425 yaw -1.17: the rectified picture finds the code
try:
    import cv2
except ImportError:
    cv2 = None

DATA = __import__('pathlib').Path(__file__).resolve().parent / 'data_zone_door'
POSTURE = {1: 1487, 3: 740, 4: 2320, 5: 1320, 6: 1500}
SCAN_POSES = {4421: (3.658, -1.215, -1.1165), 4440: (3.657, -1.214, -1.6526), 4425: (3.659, -1.215, -1.1729), 4402: (3.659, -1.216, -0.5815)}


def load_module(name, path):
    import importlib.util
    import sys
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    keep, sys.dont_write_bytecode = sys.dont_write_bytecode, True       # no .pyc next to the modules of the tree
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = keep
    return module


@unittest.skipIf(cv2 is None, 'the sign reader needs OpenCV')
class SignRawRead(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = __import__('pathlib').Path(__file__).resolve().parents[1] / 'harness'
        cls.gp = load_module('ground_projection', root / 'approach_survey_v1_parts' / 'ground_projection.py')
        cls.tags = load_module('robot_tags_v1', root / 'robot_tags_v1.py')
        cls.pm = load_module('place_memory_v1', root / 'place_memory_v1.py')

    def frame(self, n):
        return (DATA / ('%06d.jpg' % n)).read_bytes()

    def reader(self):
        return self.tags.TagReader(self.gp.K, self.gp.D)

    def test_the_rectified_picture_misses_a_whole_clear_card_that_the_raw_picture_reads(self):
        reader = self.reader()
        for n in (4421, 4440):
            with self.subTest(frame=n):
                self.assertEqual([r for r in reader.read(self.frame(n)) if 'sign' in r], [])
                raw = reader.read_signs_raw(self.frame(n))
                self.assertEqual([r['sign'] for r in raw], [12])
                self.assertTrue(45. < raw[0]['side_px'] < 65.)
                q = np.array(raw[0]['corners_px'])
                self.assertTrue(np.all((q > 0) & (q < (639, 479))))

    def test_where_both_read_the_code_the_mapped_corners_agree_within_two_pixels(self):
        reader = self.reader()
        rect = [r for r in reader.read(self.frame(4425)) if 'sign' in r]
        raw = reader.read_signs_raw(self.frame(4425))
        self.assertEqual(([r['sign'] for r in rect], [r['sign'] for r in raw]), ([12], [12]))
        self.assertLess(np.abs(np.array(rect[0]['corners_px']) - np.array(raw[0]['corners_px'])).max(), 2.5)
        self.assertEqual(reader.read_signs_raw(self.frame(4402)), [])

    def points(self, n, raw):
        places = self.pm.PlaceMemory(self.gp)
        places.sign_raw_read = raw
        places.observe_zone(self.frame(n), POSTURE, 'sign12', pose=(0., 0., 0.), phase='zone_scan')
        return places.zone_points

    def test_the_switch_puts_the_sign_into_the_place_memory_where_the_sign_is(self):
        for n in (4421, 4440):
            with self.subTest(frame=n):
                self.assertEqual(self.points(n, False), [])
                pts = self.points(n, True)
                self.assertEqual(len(pts), 30)
                x, y = pts[0][2:]
                # the body frame floor point in front of the sign, from the simulator pose of the frame: (1.94, -0.68) at 4421, (2.01, 0.41) at 4440; the range estimate is good to about 0.6 m
                want = {4421: (1.937, -0.676), 4440: (2.012, 0.409)}[n]
                self.assertLess(math.hypot(x - want[0], y - want[1]), 0.8)

    def test_a_frame_the_rectified_picture_reads_gives_the_same_points_with_or_without_the_switch(self):
        self.assertEqual(self.points(4425, False), self.points(4425, True))
        self.assertEqual(self.points(4402, True), [])
