"""CF-P2_N03 (tree 2be8eee): a second box set down at the same wall sign came to rest on the first box (5 of 20 second set-downs: S02 r1, S03 r3, S07 r2, S08 r1, S10 r1) or on the rear cage of a robot that had
finished and stood in the zone (S02 r3, S05 r3). Two default-off switches, --place-aside (team ledger, the box goes beside the one already there) and --end-retreat (a finished robot parks off the zone and the door lanes).
The numbers below are the recorded ones: scene files P2_N03_S02/S03/S10 (zones: sign point +-0.5 m along the wall, 0.655 m deep; set-down point 0.302 m from the wall), the box and robot positions of the CF runs.
"""
import argparse
import contextlib
import io
import math
import unittest

from harness import carry_nav_v1 as NM
from harness import exec_opt
from harness import place_aside_v1 as PA
from scripts import run_grasp_act_student as solo

EAST = ((0., 1.), (-1., 0.))      # tangent, normal (wall -> room) of a sign on the east wall
SOUTH = ((1., 0.), (0., 1.))
# P2_N03_S02: outer walls x -1.05..6.0, y -3.6..1.45, divider x 3.05 with the door gap y -1.35..-0.85
DOOR = (3.05, -1.1)
SIGN11, SIGN12, SIGN13 = ((5.67, -1.05), EAST[0], EAST[1]), ((5.67, -2.75), EAST[0], EAST[1]), ((3.9, 1.12), (1., 0.), (0., -1.))


def wall_points():
    pts = []
    for (x0, y0), (x1, y1) in [((-1.05, 1.45), (6.0, 1.45)), ((-1.05, -3.6), (6.0, -3.6)), ((-1.05, -3.6), (-1.05, 1.45)), ((6.0, -3.6), (6.0, 1.45)),
                               ((3.05, -3.6), (3.05, -1.35)), ((3.05, -0.85), (3.05, 1.45))]:
        n = int(round(math.hypot(x1 - x0, y1 - y0) / 0.1))
        pts += [(x0 + (x1 - x0) * k / n, y0 + (y1 - y0) * k / n) for k in range(n + 1)]
    return pts


def east_wall_faces():
    return [((5.975, -3.6), (5.975, 1.45)), ((6.025, -3.6), (6.025, 1.45)), ((5.975, 1.45), (6.025, 1.45)), ((5.975, -3.6), (6.025, -3.6))]


def inside(xy, area):
    return area[0] <= xy[0] <= area[1] and area[2] <= xy[1] <= area[3]


class Frames(unittest.TestCase):
    def test_to_and_from_frame_are_inverse(self):
        frame = (-0.2, -2.08, 0.1589)
        for xy in [(0., 0.), (1.5, -0.7), (-2., 3.)]:
            arena = PA.from_frame(xy, frame)
            back = PA.to_frame_xy(arena, frame)
            self.assertAlmostEqual(back[0], xy[0], 9)
            self.assertAlmostEqual(back[1], xy[1], 9)
        from harness import overhead_v1 as oh
        self.assertAlmostEqual(oh.to_frame((1., 2., 0.3), frame)[0], PA.to_frame_xy((1., 2.), frame)[0], 9)
        self.assertAlmostEqual(oh.to_frame((1., 2., 0.3), frame)[1], PA.to_frame_xy((1., 2.), frame)[1], 9)

    def test_box_set_down_lies_0_31_m_ahead(self):
        # CF-P2_N03_S02 r2: base (5.349, -2.574) yaw -42 deg, box came to rest at (5.575, -2.778)
        box = PA.box_set_down({'x': 5.349, 'y': -2.574, 'yaw': math.radians(-42.)})
        self.assertLess(math.hypot(box[0] - 5.575, box[1] + 2.778), 0.02)

    def test_wall_axes_of_the_east_wall(self):
        t, n = PA.wall_axes((5.67, -2.75), east_wall_faces())
        self.assertAlmostEqual(abs(t[1]), 1., 6)
        self.assertAlmostEqual(n[0], -1., 6)                         # the normal points from the wall into the room
        self.assertIsNone(PA.wall_axes((2.0, -2.0), east_wall_faces()))   # no wall face within 0.6 m
        self.assertIsNone(PA.wall_axes((5.67, -2.75), []))


class Slots(unittest.TestCase):
    def test_nothing_changes_while_no_box_lies_at_the_sign(self):
        res = PA.choose_slot((5.67, -1.05), EAST[0], EAST[1], [])
        self.assertEqual((res['target'], res['shift_m'], res['free']), ((5.67, -1.05), 0., True))

    def test_s10_r1_box_1_7_cm_from_the_first_goes_beside_it(self):
        # S10 sign 12 on the south wall: set-down point (3.9, -3.27), red_1 lay at (3.861, -3.287); cyan_2 then came to rest at (3.877, -3.290), 1.7 cm from it, and stood on it
        res = PA.choose_slot((3.9, -3.27), SOUTH[0], SOUTH[1], [(3.861, -3.287)])
        self.assertTrue(res['free'])
        self.assertGreaterEqual(math.hypot(res['target'][0] - 3.861, res['target'][1] + 3.287), 0.30 - 1e-9)
        self.assertLessEqual(abs(res['shift_m']), PA.SLOT_CAP_M + 1e-9)
        self.assertTrue(inside(res['target'], (3.4, 4.4, -3.575, -2.92)))

    def test_s03_first_box_off_to_one_side_the_new_one_goes_toward_the_middle_of_the_sign(self):
        # S03 sign 11 on the east wall: green_1 lay (5.644, -2.561) = 0.189 m along the wall from the set-down point; cyan_1 then came to rest 2.2 cm from it (10 degrees tilt)
        res = PA.choose_slot((5.67, -2.75), EAST[0], EAST[1], [(5.644, -2.561)])
        self.assertTrue(res['free'])
        self.assertLess(res['target'][1], -2.75 + 0.01)              # toward the middle of the sign (the first box is on the +y side), not outward
        self.assertGreaterEqual(math.hypot(res['target'][0] - 5.644, res['target'][1] + 2.561), 0.30 - 1e-9)
        self.assertLess(abs(res['shift_m']), 0.13)

    def test_a_box_far_in_front_of_the_point_does_not_move_it(self):
        res = PA.choose_slot((5.67, -1.05), EAST[0], EAST[1], [(5.67 - 0.35, -1.05)])
        self.assertEqual(res['shift_m'], 0.)

    def test_the_shift_never_exceeds_the_cap_and_a_full_zone_takes_the_roomiest_place(self):
        res = PA.choose_slot((5.67, -1.05), EAST[0], EAST[1], [(5.67, -1.05 - 0.15), (5.67, -1.05 + 0.15)])
        self.assertFalse(res['free'])
        self.assertAlmostEqual(res['shift_m'], 0., 6)
        self.assertAlmostEqual(res['clear_m'], 0.15, 3)
        for boxes in ([(5.67, -1.2)], [(5.67, -0.9)], [(5.6, -1.05)], [(5.67, -1.05)]):
            self.assertLessEqual(abs(PA.choose_slot((5.67, -1.05), EAST[0], EAST[1], boxes)['shift_m']), PA.SLOT_CAP_M + 1e-9)

    def test_replay_of_the_recorded_second_set_downs_keeps_every_target_in_the_zone_and_clear_of_the_first_box(self):
        # (zone `drop`, wall, area, first box end position, error the second delivery really had = its end position minus the drop); recorded in CF-P2_N03_S02/S03/S07/S08/S10
        cases = [((5.67, -1.05), EAST, (5.32, 5.975, -1.55, -0.55), (5.703, -1.087), (5.679 - 5.67, -1.113 + 1.05)),       # S02 r1 (stood on red_1)
                 ((5.67, -2.75), EAST, (5.32, 5.975, -3.25, -2.25), (5.644, -2.561), (5.622 - 5.67, -2.562 + 2.75)),       # S03 r3
                 ((3.9, -3.27), SOUTH, (3.4, 4.4, -3.575, -2.92), (3.916, -3.292), (3.905 - 3.9, -3.324 + 3.27)),          # S07 r2
                 ((5.67, -1.05), EAST, (5.32, 5.975, -1.55, -0.55), (5.676, -1.108), (5.664 - 5.67, -1.139 + 1.05)),       # S08 r1
                 ((3.9, -3.27), SOUTH, (3.4, 4.4, -3.575, -2.92), (3.861, -3.287), (3.877 - 3.9, -3.290 + 3.27))]          # S10 r1
        for drop, (tangent, normal), area, first, err in cases:
            res = PA.choose_slot(drop, tangent, normal, [first])
            new = (res['target'][0] + err[0], res['target'][1] + err[1])
            self.assertTrue(res['free'])
            self.assertTrue(inside(new, area), (drop, new))
            self.assertGreater(math.hypot(new[0] - first[0], new[1] - first[1]), 0.07)      # the 13 set-downs 7 cm or more from the first all lay on the floor


class Parking(unittest.TestCase):
    def test_finished_robot_of_s02_r2_parks_off_the_zone_and_the_door_lines(self):
        # r2 ended at (5.349, -2.574) yaw -42 deg at sign 12; r3's box came to rest on its rear cage 260 s later
        pose = {'x': 5.349, 'y': -2.574, 'yaw': math.radians(-42.)}
        signs = [SIGN12, SIGN11, SIGN13]
        res = PA.choose_retreat(pose, signs, DOOR, wall_points(), robots=[(0.34, -0.72), (1.31, -0.58)], boxes=[(5.575, -2.778)])
        self.assertTrue(res['ok'], res)
        x, y = res['target']
        self.assertAlmostEqual(res['back_m'], PA.RETREAT_BACK_M, 3)
        for point, t, n in signs:
            self.assertGreaterEqual(PA.zone_distance((x, y), point, t, n), PA.RETREAT_ZONE_M - 1e-6)
            self.assertGreaterEqual(PA._segment_distance((x, y), DOOR, point)[0], PA.RETREAT_LANE_M - 1e-6)
        self.assertGreaterEqual(math.hypot(x - DOOR[0], y - DOOR[1]), PA.RETREAT_DOOR_M)
        # in the real run r3 was told to set its box down at (5.67, -2.75): the parking point is not where it drives
        self.assertGreater(math.hypot(x - 5.36, y + 2.75), 0.5)

    def test_a_robot_standing_behind_leaves_no_room_to_back(self):
        # S06 r1 finished at (4.90, -3.04) yaw -57 deg with the finished r3 0.24 m behind it
        pose = {'x': 4.90, 'y': -3.04, 'yaw': math.radians(-57.)}
        res = PA.choose_retreat(pose, [SIGN12], DOOR, wall_points(), robots=[(5.03, -2.84)])
        self.assertFalse(res['ok'])
        self.assertEqual(res['why'], 'no_room_behind')

    def test_the_parking_point_is_out_of_the_door_band_of_the_right_of_way(self):
        # a finished robot within 2.0 m of the door centre (the lane band of door_right_of_way) would make every lower... higher-numbered robot that wants through wait
        for pose in ({'x': 5.349, 'y': -2.574, 'yaw': math.radians(-42.)}, {'x': 5.37, 'y': -0.98, 'yaw': math.radians(3.)}, {'x': 3.88, 'y': 0.80, 'yaw': math.radians(83.)}):
            res = PA.choose_retreat(pose, [SIGN12, SIGN11, SIGN13], DOOR, wall_points())
            self.assertTrue(res['ok'], pose)
            self.assertGreaterEqual(math.hypot(res['target'][0] - DOOR[0], res['target'][1] - DOOR[1]), 2.3 - 1e-6)
            self.assertGreater(PA.RETREAT_DOOR_M, NM.DOOR_BAND_LANE_M)

    def test_a_box_behind_shortens_the_back_off(self):
        pose = {'x': 5.349, 'y': -2.574, 'yaw': math.radians(-42.)}
        behind = (pose['x'] + 0.30 * math.cos(math.radians(138.)), pose['y'] + 0.30 * math.sin(math.radians(138.)))
        res = PA.choose_retreat(pose, [SIGN12], DOOR, wall_points(), boxes=[behind])
        self.assertTrue(res['ok'] is False or res['back_m'] < PA.RETREAT_BACK_M)

    def test_no_sign_known_no_retreat(self):
        self.assertEqual(PA.choose_retreat({'x': 5., 'y': -1., 'yaw': 0.}, [], DOOR, wall_points())['why'], 'no_sign_known')

    def test_the_way_is_not_through_a_robot(self):
        pose = {'x': 5.349, 'y': -2.574, 'yaw': math.radians(-42.)}
        free = PA.choose_retreat(pose, [SIGN12, SIGN11], DOOR, wall_points())
        blocked = PA.choose_retreat(pose, [SIGN12, SIGN11], DOOR, wall_points(), robots=[tuple(free['target'])])
        self.assertTrue(free['ok'])
        if blocked['ok']:                 # the parking points that clear the door band are few: another one, or none (the robot stays)
            self.assertGreaterEqual(math.hypot(blocked['target'][0] - free['target'][0], blocked['target'][1] - free['target'][1]), PA.RETREAT_ROBOT_M - 1e-6)
        else:
            self.assertEqual(blocked['why'], 'no_parking_point')


class RetreatDrive(unittest.TestCase):
    def kit(self):
        from types import SimpleNamespace
        return SimpleNamespace(carry_rows=solo.carry_rows, carry_to_plan=solo.carry_to_plan)

    def simulate(self, nav, pose, turn_scale=1.0, fwd_scale=1.0):
        """Drive the rows of the navigation through a pulse model: fwd 0.01394 m, back 0.01379 m, turns 0.0885 rad per pulse (x turn_scale: the empty robot turns more than the loaded one the unit was measured with)."""
        state = dict(pose)
        nav.pose_source = lambda: dict(state)
        rows = []
        while True:
            row = nav.step(b'', {})
            if row is None:
                return state, rows
            rows.append(row)
            w = row[0]
            if w == [.35] * 4:
                state['x'] += fwd_scale * 0.01394 * math.cos(state['yaw']); state['y'] += fwd_scale * 0.01394 * math.sin(state['yaw'])
            elif w == [-.35] * 4:
                state['x'] -= 0.01379 * math.cos(state['yaw']); state['y'] -= 0.01379 * math.sin(state['yaw'])
            elif w == [-.35, .35, -.35, .35]:
                state['yaw'] += turn_scale * 0.0885
            elif w == [.35, -.35, .35, -.35]:
                state['yaw'] -= turn_scale * 0.0885

    def test_rows_back_then_turn_then_drive_then_end(self):
        pose = {'x': 5.349, 'y': -2.574, 'yaw': math.radians(-42.)}
        nav = PA.RetreatNav(self.kit(), pose, [SIGN12, SIGN11], DOOR, wall_points(), others_source=lambda: [])
        end, rows = self.simulate(nav, pose)
        self.assertEqual(nav.outcome, 'retreated')
        backs = [r for r in rows if r[0] == [-.35] * 4]
        self.assertEqual(len(backs), round(PA.RETREAT_BACK_M / solo.CARRY_UNIT['back']))
        self.assertTrue(any(r[0] == [.35] * 4 for r in rows))                    # the drive to the parking point
        self.assertTrue(all(level == 0. for _, _, level in rows))                # the posture is held
        self.assertEqual([s['decision'] for s in nav.steps][:3], ['retreat_plan', 'retreat_turn', 'retreat_drive'])
        self.assertLess(math.hypot(end['x'] - nav.plan['target'][0], end['y'] - nav.plan['target'][1]), 0.2)
        self.assertEqual(nav.record()['outcome'], 'retreated')

    def test_the_empty_robot_turns_more_than_the_unit_and_still_parks_on_the_point(self):
        # PL-F-P2_N03_S07 r2: a 177 degree turn came out as 213 degrees; the 1.4 m drive after it ended 0.8 m off the point, 1.5 m from the door (inside the 2.0 m band)
        pose = {'x': 4.043, 'y': -2.833, 'yaw': math.radians(-132.)}
        for scale in (1.0, 1.2, 0.85):
            nav = PA.RetreatNav(self.kit(), pose, [SIGN12, SIGN11, SIGN13], DOOR, wall_points(), others_source=lambda: [])
            end, _ = self.simulate(nav, pose, turn_scale=scale)
            target = nav.plan['target']
            self.assertEqual(nav.outcome, 'retreated')
            self.assertLess(math.hypot(end['x'] - target[0], end['y'] - target[1]), 0.25, (scale, end, target))
            self.assertGreater(math.hypot(end['x'] - DOOR[0], end['y'] - DOOR[1]), 2.0 + 0.15)         # out of the door band 2.0 m

    def test_the_parking_point_is_found_up_to_2_5_m_away(self):
        # PL-F-P2_N03_S07 r1: signs as the robots read them, the only point was 1.80 m away: no_parking_point with a 1.8 m reach
        signs = [((3.805, 1.105), (1., 0.), (0., -1.)), ((5.655, -2.562), EAST[0], EAST[1]), ((3.988, -3.255), SOUTH[0], SOUTH[1])]
        res = PA.choose_retreat({'x': 3.878, 'y': -2.9795, 'yaw': -1.45196}, signs, DOOR, wall_points(), robots=[(0.963, -2.487), (1.377, 0.423)],
                                boxes=[(3.829, 1.107), (5.546, -2.72), (3.928, -3.282)])
        self.assertTrue(res['ok'], res)
        self.assertGreater(res['drive_m'], 1.8 - 1e-9)

    def test_a_robot_that_stands_at_the_parking_point_when_the_drive_starts_ends_the_retreat_there(self):
        pose = {'x': 5.349, 'y': -2.574, 'yaw': math.radians(-42.)}
        robots = []
        nav = PA.RetreatNav(self.kit(), pose, [SIGN12], DOOR, wall_points(), pose_source=lambda: None, others_source=lambda: list(robots))
        n = 0
        while nav.step(b'', {}) is not None and nav.phase == 'back':
            n += 1
        # the plan is made at the first row; nothing stood on it. A robot arrives at the parking point during the back-off:
        nav = PA.RetreatNav(self.kit(), pose, [SIGN12], DOOR, wall_points(), pose_source=lambda: None, others_source=lambda: list(robots))
        nav.step(b'', {})
        robots.append(nav.plan['target'])
        while nav.step(b'', {}) is not None:
            pass
        self.assertEqual(nav.outcome, 'retreat_blocked')

    def test_no_parking_point_no_motion(self):
        nav = PA.RetreatNav(self.kit(), {'x': 5.34, 'y': -2.57, 'yaw': 0.}, [], DOOR, wall_points())
        self.assertIsNone(nav.step(b'', {}))
        self.assertEqual(nav.outcome, 'no_retreat')


class Ledger(unittest.TestCase):
    FRAME0 = (-0.2, -2.08, 0.1589)

    def test_entry_from_the_ceiling_pose(self):
        # the robot stands at (5.349, -2.574) yaw -42 deg (arena); its list frame is FRAME0, the sign point it read lies 0.302 m from the east wall
        P = PA.to_frame_xy((5.67, -2.75), self.FRAME0)
        faces = [(PA.to_frame_xy(a, self.FRAME0), PA.to_frame_xy(b, self.FRAME0)) for a, b in east_wall_faces()]
        e = PA.set_down_entry(self.FRAME0, (5.349, -2.574, math.radians(-42.)), True, None, {'x': P[0], 'y': P[1]}, faces)
        self.assertEqual(e['source'], 'ceiling')
        self.assertLess(math.hypot(e['box'][0] - 5.575, e['box'][1] + 2.778), 0.02)
        self.assertLess(math.hypot(e['point'][0] - 5.67, e['point'][1] + 2.75), 1e-6)
        self.assertAlmostEqual(e['normal'][0], -1., 6)                              # the wall normal in the arena frame (pointing west, into the room)

    def test_entry_from_the_carry_estimate_when_the_ceiling_cameras_lost_the_robot(self):
        carry = dict(zip(('x', 'y'), PA.to_frame_xy((5.349, -2.574), self.FRAME0)), yaw=math.radians(-42.) - self.FRAME0[2])
        e = PA.set_down_entry(self.FRAME0, (0., 0., 0.), False, carry, None, [])
        self.assertEqual(e['source'], 'dead_reckoned')
        self.assertLess(math.hypot(e['box'][0] - 5.575, e['box'][1] + 2.778), 0.02)
        self.assertIsNone(e['point'])

    def test_ledger_read_back_in_another_robots_list_frame(self):
        shared = {}
        PA.record_set_down(shared, 'sign12', 'r2', (5.575, -2.778), 500., 'ceiling', point=(5.67, -2.75), normal=(-1., 0.))
        frame = (0.6, -0.63, 3.1)                        # another robot's list frame (this one in a later trip)
        boxes, signs = PA.ledger_in_list_frame(PA.ledger(shared), frame)
        back = PA.from_frame(boxes['sign12'][0], frame)
        self.assertLess(math.hypot(back[0] - 5.575, back[1] + 2.778), 1e-9)
        point, tangent, normal = signs[0]
        self.assertLess(math.hypot(PA.from_frame(point, frame)[0] - 5.67, PA.from_frame(point, frame)[1] + 2.75), 1e-9)
        self.assertAlmostEqual(tangent[0] * normal[0] + tangent[1] * normal[1], 0., 9)
        rotated = PA.rotate(normal, frame[2])
        self.assertAlmostEqual(rotated[0], -1., 9)


class CarryNavSetDown(unittest.TestCase):
    """CarryNav.zone_near: the box goes to the sign's set-down point as before when the ledger lists no box there, beside the listed one otherwise; switched off nothing is recorded or changed."""

    class Places:
        known_wall_segments = east_wall_faces()

        def __init__(self, point):
            self.point = point
            self.obstacles, self.walls = {}, {}

        def zone(self, colour, phase=None):
            return {'kind': 'zone_' + colour, 'x': self.point[0], 'y': self.point[1], 'points': 30}

        def door(self, phase):
            return None

        def observe_zone(self, *a, **k):
            pass

    def nav(self, boxes=None, point=(5.67, -2.75), start=(3.4, -1.8, -0.4)):
        nav = NM.CarryNav(solo, self.Places(point), {'x': start[0], 'y': start[1], 'yaw': start[2]}, [], 'zone_sign12', held_kind='red')
        if boxes is not None:
            nav.place_aside_source = lambda: list(boxes)
        nav.pose = {'x': start[0], 'y': start[1], 'yaw': start[2]}
        nav.phase, nav.zone_swept = 'zone_near', True
        nav.zone_seen = {'from_door': {'kind': 'zone_sign12', 'x': point[0], 'y': point[1], 'points': 30}}
        return nav

    def final_step(self, nav):
        nav._next()
        return [s for s in nav.steps if s['decision'] == 'set_down_in_zone'][0]

    def test_off_and_empty_ledger_plan_the_same_rows(self):
        off, on = self.nav(), self.nav(boxes=[])
        step_off, step_on = self.final_step(off), self.final_step(on)
        self.assertEqual(step_off['spec'], step_on['spec'])
        self.assertEqual(off.rows, on.rows)
        self.assertNotIn('place_aside', step_off)
        self.assertEqual(step_on['place_aside']['shift_m'], 0.)

    def test_a_listed_box_at_the_point_moves_the_set_down_beside_it(self):
        off, on = self.nav(), self.nav(boxes=[(5.69, -2.74)])
        step_off, step_on = self.final_step(off), self.final_step(on)
        self.assertNotEqual(step_off['spec'], step_on['spec'])
        info = step_on['place_aside']
        self.assertTrue(info['free'])
        self.assertGreaterEqual(math.hypot(info['target'][0] - 5.69, info['target'][1] + 2.74), 0.30 - 1e-9)
        self.assertTrue(inside(info['target'], (5.32, 5.975, -3.25, -2.25)))

    def test_works_when_the_name_harness_is_another_package(self):
        # in the simulator process `harness` is the frozen scene package: PL-P2_N03_S10 r1 got ImportError for `from harness import place_aside_v1` and set its box down on the first one as before
        import sys
        import types
        from unittest import mock
        with mock.patch.dict(sys.modules, {'harness': types.ModuleType('harness')}):
            for name in [n for n in sys.modules if n.startswith('harness.')]:
                sys.modules.pop(name)
            step = self.final_step(self.nav(boxes=[(5.69, -2.74)]))
        self.assertNotIn('error', step['place_aside'])
        self.assertTrue(step['place_aside']['free'])
        self.assertNotEqual(step['spec'], self.final_step(self.nav())['spec'])

    def test_without_wall_faces_the_point_stays(self):
        nav = self.nav(boxes=[(5.69, -2.74)])
        nav.places.known_wall_segments = None
        step = self.final_step(nav)
        self.assertEqual(step['place_aside']['skipped'], 'no_wall_face_near_the_point')
        self.assertEqual(step['spec'], self.final_step(self.nav())['spec'])


class OwnCamera(unittest.TestCase):
    """The own camera: a box on the floor at the sign that the ledger does not list (CF-P2_N03_S08 r1, recorded frames: the first box, 2.0 m ahead, was found in the body frame within 0.16 m from 2.3 m on)."""

    def test_clusters_need_three_frames_and_a_ledger_box_is_not_listed_twice(self):
        seen = [(5.66, -1.10), (5.70, -1.12), (5.65, -1.07), (5.68, -1.11), (4.0, 0.2)]
        clusters = PA.cluster_boxes(seen)
        self.assertEqual(len(clusters), 1)
        self.assertEqual(clusters[0][2], 4)
        self.assertEqual(PA.camera_extra_boxes(seen, (5.67, -1.05), []), [(clusters[0][0], clusters[0][1])])
        self.assertEqual(PA.camera_extra_boxes(seen, (5.67, -1.05), [(5.676, -1.108)]), [])          # the ledger lists it (the camera is 0.16 m off at 2 m)
        self.assertEqual(PA.camera_extra_boxes(seen, (5.67, -2.75), []), [])                          # not at this sign
        self.assertEqual(PA.camera_extra_boxes(seen[:2], (5.67, -1.05), []), [])                      # two frames are not enough

    def test_close_look_frames_collect_boxes_only_with_the_switch(self):
        class Places(CarryNavSetDown.Places):
            calls = 0

            def box_on_floor(self, jpeg, posture, kind):
                Places.calls += 1
                return [(2.4, 0.0)] if kind == 'red' else []
        for on, expected in ((False, 0), (True, 4)):
            Places.calls = 0
            nav = NM.CarryNav(solo, Places((5.67, -2.75)), {'x': 3.4, 'y': -2.75, 'yaw': 0.}, [], 'zone_sign12', held_kind='red', zone_confirm_close=True)
            if on:
                nav.place_aside_source = lambda: []
            nav.rows, nav.arm, nav.i = [([0.] * 4, 0.)] * 8, [1.] * 8, 0
            nav.looks = [{'rows': [0, 4], 'pose': {'x': 3.4, 'y': -2.75, 'yaw': 0.}, 'phase': 'zone_close', 'near': True, 'what': 'zone'}]
            for _ in range(4):
                nav.step(b'', {})
            self.assertEqual(len(nav.seen_boxes), expected)
            self.assertEqual(Places.calls, 2 * expected)
            if on:
                self.assertAlmostEqual(nav.seen_boxes[0][0], 5.8, 6)                                  # 3.4 + 2.4 ahead
        step = CarryNavSetDown().nav(boxes=[])
        step.seen_boxes = [(5.66, -2.74)] * 4
        info = step._aside_target({'x': 5.67, 'y': -2.75})['info']
        self.assertEqual(len(info['camera_extra']), 1)
        self.assertNotEqual(info['shift_m'], 0.)                                                      # the box the ledger does not know moves the set-down aside all the same


class Switches(unittest.TestCase):
    def parse(self, *argv):
        p = argparse.ArgumentParser()
        p.add_argument('--overhead', action='store_true')
        p.add_argument('--multi-carry', action='store_true')
        exec_opt.add_arguments(p)
        a = p.parse_args(list(argv))
        return p, a

    def test_default_off_and_not_in_the_recorded_settings(self):
        p, a = self.parse('--overhead', '--multi-carry', '--approach-visual')
        opts = exec_opt.from_args(p, a)
        self.assertFalse(opts.place_aside)
        self.assertFalse(opts.end_retreat)
        self.assertNotIn('place_aside', opts.settings())
        self.assertNotIn('end_retreat', opts.settings())
        self.assertIsNone(exec_opt.from_args(*self.parse('--overhead', '--multi-carry')))     # no switch at all: no options object, as before

    def test_on(self):
        p, a = self.parse('--overhead', '--multi-carry', '--place-aside', '--end-retreat')
        opts = exec_opt.from_args(p, a)
        self.assertEqual({k: v for k, v in opts.settings().items() if k in ('place_aside', 'end_retreat')}, {'place_aside': True, 'end_retreat': True})

    def test_both_need_the_ceiling_cameras_and_multi_carry(self):
        for argv in (('--place-aside',), ('--end-retreat', '--overhead'), ('--place-aside', '--multi-carry')):
            p, a = self.parse(*argv)
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                exec_opt.from_args(p, a)


if __name__ == '__main__':
    unittest.main()
