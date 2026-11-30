"""--zone-route-obstacles (DEFAULT off, 2026-11-21, 20261121-pilot1 TASK-FIX2 item 2): the drives after the door route around dropped boxes and measured robots. No simulator, no LLM, no network.

Where it was missing (harness/carry_nav_v1.py): the two drives after the door, `go_to_zone` (to 0.9 m short of the sign) and `set_down_in_zone` (to the set-down point), were planned with
`carry_to_plan(self.pose, dest, [])`: no obstacle at all, and carry_to_plan never routes (only carry_route does, as in `_go`). `--dropped-ledger` fed only `_door_side` (the approach to the door, on the
robot's own side), so a box dropped beyond the door was never an obstacle of the way to the zone.

Recorded (P2-PILOT-N03-K01-P-SHR-r3, a58dad1; positions are the evaluation base poses, which the ceiling cameras read to 3-7 mm, summary overhead.err_m):
  r2 carry 2  620.3 s  not_at_zone 0.611 m short. Its contacts 616-630 s: r3__base_lower_collision, r3__rear_cage_collision (and its own cargo_green_1): the FINISHED r3 stood at (4.82, -1.107) on the way
              to sign11 (r3 ended `not_at_zone` at 554.5 s and parked where it stood; --end-retreat runs only after at_zone). r2's last leg started near (3.469, -1.43, 0.254) at 605 s.
  r3 carry 1  540.6 s  not_at_zone 0.685 m short. It pushed the box it had dropped at 260.1 s: contacts cargo_cyan_1 538-548 s; cyan_1 came to rest at (4.93, -1.042). The dropped ledger holds
              (3.807, -1.136) from 260.1 s: 1.1 m from where the box was pushed to, so a detour around the LEDGER point does not avoid the box r3 really met. That case is not repaired by this switch
              (what removes it is --skip-delivered: without it r3 would not have been carrying r2's box at all).
The detour keeps 0.26 m (CARRY_ROUTE_CLEAR_M) from every obstacle point; a measured robot is the ring of 9 points of CarryNav._others_now (radius 0.10 m).

Run:  python3 -B -m unittest discover -s tests -p 'test_zone_route.py' -v   (in the worktree root)"""
import sys
sys.dont_write_bytecode = True

import argparse
import itertools
import inspect
import math
import random
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_gatefail_fix as G  # noqa: E402
from harness import carry_nav_v1 as NM  # noqa: E402
from harness import exec_opt  # noqa: E402
from harness import place_aside_v1 as PA  # noqa: E402
from scripts import run_grasp_act_student as solo  # noqa: E402

SIGN11_POINT = (5.655, -0.951)           # r2's ledger record: the sign point it read (arena)
R2_LAST_LEG_START = {'x': 3.469, 'y': -1.43, 'yaw': 0.254}      # eval base pose at 605 s
R3_PARKED = (4.82, -1.107)               # eval base pose of the finished r3 from 560 s on
R3_AT_RELEASE_END = {'x': 4.819, 'y': -1.107, 'yaw': 0.306}     # eval base pose at 552 s, when its release was over
CYAN_2_END = (5.03, -1.042)              # where r3 left r2's blue box (team.json boxes.cyan_2.end_xy)
CYAN_1_END = (4.93, -1.042)
DROPPED_LEDGER = (3.807, -1.136)         # summary dropped_ledger of r3, 260.1 s
ROBOT_HALF_M = 0.25                      # a body centre closer than this to another robot's centre touches it (two bodies of 0.24 x 0.17 m); the detour keeps 0.26 m from the centre (CARRY_ROUTE_CLEAR_M)


def nav_at(pose, *, avoid, robots=(), dropped=(), walls=True):
    nav, body = G.carry_nav((pose['x'], pose['y'], pose['yaw']), switches=('zone_route_avoid',) if avoid else (), others=list(robots))
    nav.pose = dict(pose)
    nav.dropped_source = (lambda: list(dropped)) if dropped else None
    if not walls:
        nav.known_walls = []
    return nav, body


def path_of(spec, pose):
    """The body positions of the rows of a spec (kinematic: nominal pulse lengths)."""
    rows, _segs, _arm = solo.carry_rows(spec)
    body = G.Body(pose['x'], pose['y'], pose['yaw'])
    out = [(body.x, body.y)]
    for wheels, _seconds in rows:
        body.move(wheels)
        out.append((body.x, body.y))
    return out


def closest(path, xy):
    return min(math.hypot(x - xy[0], y - xy[1]) for x, y in path)


class R2DrivesIntoTheFinishedR3(unittest.TestCase):
    def plan(self, avoid, **kw):
        nav, _ = nav_at(R2_LAST_LEG_START, avoid=avoid, robots=[R3_PARKED], **kw)
        return nav, nav._zone_plan(list(SIGN11_POINT))

    def test_off_the_straight_plan_passes_through_the_robot(self):
        nav, plan = self.plan(False)
        path = path_of(plan['spec'], R2_LAST_LEG_START)
        self.assertLess(closest(path, R3_PARKED), 0.05)                           # the recorded contact: the straight line meets r3's centre
        self.assertFalse([s for s in nav.steps if s['decision'].startswith('zone_route')])

    def test_on_the_leg_goes_round_it_and_still_faces_the_set_down_point(self):
        nav, plan = self.plan(True)
        path = path_of(plan['spec'], R2_LAST_LEG_START)
        self.assertGreaterEqual(closest(path, R3_PARKED), ROBOT_HALF_M)
        step = [s for s in nav.steps if s['decision'] == 'zone_route_around'][0]
        self.assertEqual(step['obstacle_points'], 9)
        end_x, end_y = path[-1]
        # the robot ends CARRY_SETDOWN_M short of the point, so the box point it carries 0.31 m ahead is on the sign point
        yaw = math.atan2(SIGN11_POINT[1] - step['waypoint'][1], SIGN11_POINT[0] - step['waypoint'][0])
        box = (end_x + solo.CARRY_SETDOWN_M * math.cos(yaw), end_y + solo.CARRY_SETDOWN_M * math.sin(yaw))
        self.assertLess(math.hypot(box[0] - SIGN11_POINT[0], box[1] - SIGN11_POINT[1]), 0.12)

    def test_the_stray_box_r3_left_is_an_obstacle_too(self):
        """r3's release-end pose plus 0.31 m is what --zone-route-obstacles writes into the ledger (record_stray); it lies within 0.12 m of where cyan_2 really came to rest."""
        entry = PA.record_stray({}, 'r3', R3_AT_RELEASE_END, 546.0, 'not_at_zone/ceiling')
        self.assertLess(math.hypot(entry['xy'][0] - CYAN_2_END[0], entry['xy'][1] - CYAN_2_END[1]), 0.12)
        shared = {}
        PA.record_stray(shared, 'r3', R3_AT_RELEASE_END, 546.0, 'not_at_zone/ceiling')
        self.assertEqual(PA.dropped_in_list_frame(shared, (0., 0., 0.)), [tuple(shared['dropped'][0]['xy'])])
        nav, _ = nav_at(R2_LAST_LEG_START, avoid=True, robots=[R3_PARKED], dropped=[tuple(shared['dropped'][0]['xy'])])
        path = path_of(nav._zone_plan(list(SIGN11_POINT))['spec'], R2_LAST_LEG_START)
        self.assertGreaterEqual(closest(path, R3_PARKED), ROBOT_HALF_M)
        self.assertGreaterEqual(closest(path, shared['dropped'][0]['xy']), 0.26)

    def test_a_stray_entry_goes_when_a_robot_starts_a_carry_of_that_box(self):
        shared = {}
        PA.record_stray(shared, 'r3', R3_AT_RELEASE_END, 546.0, 'not_at_zone/ceiling')
        gone = PA.clear_dropped_near(shared, CYAN_2_END)
        self.assertEqual(len(gone), 1)
        self.assertEqual(shared['dropped'], [])


class R3TheLedgerPointIsNotWhereTheBoxWas(unittest.TestCase):
    """r3's own case is not repaired by this switch: the numbers show why."""
    PASS_END = {'x': 3.65, 'y': -1.10, 'yaw': 0.0}          # the door line 3.05 + CARRY_PASS_BEYOND_M 0.6 m, on the axis (illustrative: r3's own pass pose is in its list frame)

    def test_the_ledger_point_lies_1_1_m_from_where_cyan_1_came_to_rest(self):
        self.assertGreater(math.hypot(DROPPED_LEDGER[0] - CYAN_1_END[0], DROPPED_LEDGER[1] - CYAN_1_END[1]), 1.0)

    def test_the_ledger_point_was_at_the_nose_of_a_robot_that_has_just_passed_the_door(self):
        """3.807 is 0.757 m beyond the door line: a robot that drives the usual 0.6 m beyond it stands 0.157 m from the entry with the held box 0.2 m ahead. Nothing after the pass can route round that: the pass itself
        (_pass / _beyond_door, which with the arena known looks at measured robots only) would have to. Not changed here; stated as the limit of this switch."""
        self.assertAlmostEqual(DROPPED_LEDGER[0] - (3.05 + solo.CARRY_PASS_BEYOND_M), 0.157, places=3)

    def test_a_dropped_box_further_along_the_lane_is_routed_round(self):
        """The mechanism on a synthetic ledger entry on the lane 1.0 m ahead (not a recorded number)."""
        box = (4.65, -1.12)
        nav, _ = nav_at(self.PASS_END, avoid=True, dropped=[box])
        plan = nav._zone_plan(list(SIGN11_POINT), 0.9)
        self.assertTrue([s for s in nav.steps if s['decision'] == 'zone_route_around'])
        self.assertGreaterEqual(closest(path_of(plan['spec'], self.PASS_END), box), 0.26)
        off, _ = nav_at(self.PASS_END, avoid=False, dropped=[box])
        self.assertLess(closest(path_of(off._zone_plan(list(SIGN11_POINT), 0.9)['spec'], self.PASS_END), box), 0.15)


class DeliveredBoxesAtTheSign(unittest.TestCase):
    """The place-aside slot was chosen for the straight approach: a detour whose legs pass within the clearance of a box already at the sign falls back to the straight plan (recorded)."""

    def plan_with(self, delivered):
        nav, _ = nav_at(R2_LAST_LEG_START, avoid=True, robots=[R3_PARKED])
        nav.place_aside_source = lambda: list(delivered)
        return nav, nav._zone_plan(list(SIGN11_POINT))

    def test_a_far_delivered_box_does_not_change_the_detour(self):
        nav, plan = self.plan_with([(5.6, -2.5)])
        self.assertTrue([s for s in nav.steps if s['decision'] == 'zone_route_around'])
        free, _ = nav_at(R2_LAST_LEG_START, avoid=True, robots=[R3_PARKED])
        self.assertEqual(plan, free._zone_plan(list(SIGN11_POINT)))

    def test_a_delivered_box_beside_the_last_leg_falls_back_to_the_straight_plan(self):
        nav, plan = self.plan_with([])
        step = [s for s in nav.steps if s['decision'] == 'zone_route_around'][0]
        wp, end = step['waypoint'], step['stop_point']
        mid = ((wp[0] + end[0]) / 2, (wp[1] + end[1]) / 2)
        near = (mid[0] + 0.05, mid[1] + 0.05)
        nav2, plan2 = self.plan_with([near])
        self.assertEqual(plan2, solo.carry_to_plan(R2_LAST_LEG_START, list(SIGN11_POINT), [], stop_m=None))
        self.assertEqual(nav2.steps[-1]['decision'], 'zone_route_no_way')


class OffAndNothingInTheWay(unittest.TestCase):
    def test_switched_off_the_plan_is_carry_to_plan_whatever_stands_there(self):
        rnd = random.Random(7)
        for _ in range(200):
            pose = {'x': rnd.uniform(3.2, 4.5), 'y': rnd.uniform(-2.5, 0.5), 'yaw': rnd.uniform(-3.1, 3.1)}
            dest = [rnd.uniform(5.0, 5.7), rnd.uniform(-2.8, 1.0)]
            stop = rnd.choice([None, 0.9])
            nav, _ = nav_at(pose, avoid=False, robots=[(4.5, -1.0)], dropped=[(4.0, -1.1)])
            self.assertEqual(nav._zone_plan(dest, stop), solo.carry_to_plan(pose, dest, [], stop_m=stop))
            self.assertEqual(nav.steps, [])

    def test_on_with_nothing_within_the_clearance_it_is_the_same_plan(self):
        rnd = random.Random(11)
        for _ in range(200):
            pose = {'x': rnd.uniform(3.2, 4.0), 'y': rnd.uniform(-0.5, 0.5), 'yaw': rnd.uniform(-0.5, 0.5)}
            dest = [5.6, rnd.uniform(0.0, 1.0)]
            nav, _ = nav_at(pose, avoid=True, robots=[(4.5, -2.8)], dropped=[(3.5, -3.0)])
            self.assertEqual(nav._zone_plan(dest, 0.9), solo.carry_to_plan(pose, dest, [], stop_m=0.9))

    def test_on_without_any_obstacle_source_it_is_the_same_plan(self):
        nav, _ = nav_at(R2_LAST_LEG_START, avoid=True)
        self.assertEqual(nav._zone_plan(list(SIGN11_POINT)), solo.carry_to_plan(R2_LAST_LEG_START, list(SIGN11_POINT), [], stop_m=None))

    def test_no_way_round_gives_the_straight_plan_and_records_it(self):
        # a wall of robots across the whole width: carry_route finds no single waypoint
        wall = [(4.5, y / 10.) for y in range(-34, 14, 2)]
        nav, _ = nav_at(R2_LAST_LEG_START, avoid=True, robots=wall)
        plan = nav._zone_plan(list(SIGN11_POINT))
        self.assertEqual(plan, solo.carry_to_plan(R2_LAST_LEG_START, list(SIGN11_POINT), [], stop_m=None))
        self.assertEqual([s['decision'] for s in nav.steps], ['zone_route_no_way'])

    def test_a_detour_that_would_come_near_a_wall_is_not_taken(self):
        pose = {'x': 3.6, 'y': 1.0, 'yaw': 0.0}                     # the north wall (y 1.45) is 0.45 m away: the detour waypoints on that side are within 0.30 m of it
        nav, _ = nav_at(pose, avoid=True, robots=[(4.5, 1.0)])
        nav.known_walls = [(x / 10., 1.45, 0.) for x in range(0, 60)] + [(x / 10., 0.55, 0.) for x in range(0, 60)]     # a corridor 0.9 m wide
        plan = nav._zone_plan([5.6, 1.0], 0.9)
        self.assertEqual(plan, solo.carry_to_plan(pose, [5.6, 1.0], [], stop_m=0.9))
        self.assertEqual(nav.steps[-1]['decision'], 'zone_route_no_way')


class ThroughTheNav(unittest.TestCase):
    def test_the_recorded_robot_in_the_way_is_driven_round_by_the_whole_carry(self):
        """The real CarryNav from the way back through the door with a finished robot standing on the way to sign12 (4.9, -2.7): off, the body ends touching it; on, it passes it at 0.25+ m."""
        def carry(avoid):
            nav, body = G.carry_nav((1.6, -1.0, 0.0), switches=('zone_route_avoid',) if avoid else (), others=[(4.45, -1.95)])
            closest_m = 9.
            for _ in range(20000):
                row = nav.step(b'', {})
                if row is None:
                    break
                body.move(row[0])
                closest_m = min(closest_m, math.hypot(body.x - 4.45, body.y + 1.95))
            return nav, closest_m
        off, off_m = carry(False)
        on, on_m = carry(True)
        self.assertEqual((off.outcome, on.outcome), ('at_zone', 'at_zone'))
        self.assertLess(off_m, 0.25)
        self.assertGreaterEqual(on_m, 0.25)
        self.assertTrue([s for s in on.steps if s['decision'] == 'zone_route_around'])


class RetreatConditions(unittest.TestCase):
    OUTCOMES = (None, 'at_zone', 'put_down', 'not_at_zone', 'box_not_held', 'zone_unconfirmed')

    def test_switched_off_both_conditions_are_those_of_a58dad1(self):
        for end_retreat, outcome, passed, park_enabled, park_outcome in itertools.product((False, True), self.OUTCOMES, (False, True), (False, True), (None, 'retreated', 'no_retreat')):
            old = bool(end_retreat and outcome == 'at_zone' and passed and not (park_enabled and park_outcome == 'retreated'))
            self.assertEqual(solo.end_retreat_wanted(end_retreat, park_enabled, park_outcome, outcome, passed), old)
            self.assertEqual(solo.end_retreat_wanted(end_retreat, park_enabled, park_outcome, outcome, passed, False), old)
        for choice, enabled, done, outcome, passed in itertools.product(('park', 'back', 'wait', None), (False, True), (False, True), self.OUTCOMES, (False, True)):
            old = ('wait', bool(enabled and not done and outcome == 'at_zone' and passed)) if choice == 'park' else (choice, False)
            self.assertEqual(solo.park_choice(choice, enabled, done, outcome, passed), old)

    def test_with_zone_miss_decide_a_robot_that_stands_short_of_its_sign_retreats_like_a_delivered_one(self):
        """r3 ended `not_at_zone` at (4.82, -1.107) and parked there: r2 drove into it. After a miss the robot is in the destination room in front of the sign, so the end-retreat / park retreat apply."""
        for outcome in ('not_at_zone', 'put_down'):
            self.assertTrue(solo.end_retreat_wanted(True, False, None, outcome, True, True))
            self.assertEqual(solo.park_choice('park', True, False, outcome, True, True), ('wait', True))
            self.assertFalse(solo.end_retreat_wanted(True, False, None, outcome, False, True))          # a put-down before the door (box room) is not moved
            self.assertEqual(solo.park_choice('park', True, False, outcome, False, True), ('wait', False))
        self.assertFalse(solo.end_retreat_wanted(True, False, None, 'box_not_held', True, True))

    def test_the_runner_passes_the_switch_to_both_conditions(self):
        source = inspect.getsource(solo)
        self.assertIn("events is not None and 'door_passed' in events,\n                                                       zone_miss is not None,", source)
        self.assertIn("events is not None and 'door_passed' in events, zone_miss is not None):", source)


class Switch(unittest.TestCase):
    def parsed(self, *argv):
        parser = argparse.ArgumentParser()
        parser.add_argument('--overhead', action='store_true')
        parser.add_argument('--multi-carry', action='store_true')
        exec_opt.add_arguments(parser)
        return exec_opt.from_args(parser, parser.parse_args(list(argv)))

    def test_default_off_and_absent_from_the_settings(self):
        self.assertIsNone(self.parsed())
        self.assertFalse(exec_opt.Options().zone_route_obstacles)
        self.assertNotIn('zone_route_obstacles', exec_opt.Options().settings())
        self.assertFalse(NM.CarryNav(solo, G.Places(), {'x': 0., 'y': 0., 'yaw': 0.}, [], 'zone_sign12').zone_route_avoid)

    def test_the_flag_needs_the_dropped_ledger_the_ceiling_and_multi_carry(self):
        self.assertEqual(self.parsed('--zone-route-obstacles', '--dropped-ledger', '--overhead', '--multi-carry').settings(), {'zone_route_obstacles': True, 'dropped_ledger': True})
        for argv in (('--zone-route-obstacles',), ('--zone-route-obstacles', '--overhead', '--multi-carry'), ('--zone-route-obstacles', '--dropped-ledger', '--overhead')):
            with self.assertRaises(SystemExit), mock.patch('sys.stderr'):
                self.parsed(*argv)

    def test_the_runner_reads_the_switch_and_writes_the_stray_box(self):
        source = inspect.getsource(solo)
        self.assertIn("zone_route_obstacles = exec_options is not None and exec_options.zone_route_obstacles", source)
        self.assertIn("carry_nav.zone_route_avoid = bool(zone_route_obstacles)", source)
        self.assertIn("if zone_route_obstacles and (outcome == 'not_at_zone' or (outcome == PUT_DOWN and events is not None and 'door_passed' in events)):\n                        _ledger_stray()", source)


if __name__ == '__main__':
    unittest.main()
