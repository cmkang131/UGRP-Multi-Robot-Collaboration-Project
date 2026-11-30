"""--park-retreat (DEFAULT off, 2026-11-21, 20261121-pilot1 TASK-FIX item 2): a robot parked after a delivery stands off the zone and the door lane. No simulator, no LLM, no network.

Recorded (P2-PILOT-N03-K01-LSTAR-LOC-r2, scene P2R_N03_S02, --end-retreat on, f067488):
  r1 delivered to sign12 at 254.0 s (box at (5.551, -2.733), the sign point it read (5.655, -2.622)), chose finish at 254.1 s (after the reveal at 204.9 s) and was PARKED, not ended: it stood at
  (5.35, -2.50, yaw -0.81) inside the scoring rectangle of sign12 (x 5.32-5.975, y -3.25 to -2.25) until it was released at 816.4 s. r3 delivered its blue box to sign12 at 800.4 s from (5.29, -2.34): on r1.
  The end-retreat ran only at the release (816.4 s) and found `no_room_behind` (r3 stood beside it at (5.39, -2.23)). choose_retreat on the poses at 254.1 s gives a parking point 0.67 m away: the
  retreat at park time works in this geometry; nobody else was near.
The motion code cannot run without the simulator; its new decisions are the pure functions park_choice / end_retreat_wanted and the pinned set-down point of the way back, tested here.

Run:  python3 -B -m unittest discover -s tests -p 'test_park_retreat.py' -v   (in the worktree root)"""
import sys
sys.dont_write_bytecode = True

import argparse
import inspect
import itertools
import math
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_gatefail_fix as G  # noqa: E402
import test_order_reveal as R  # noqa: E402
import scripts.run_team_carry as TEAM  # noqa: E402
from harness import exec_opt  # noqa: E402
from harness import place_aside_v1 as PA  # noqa: E402
from scripts import run_grasp_act_student as solo  # noqa: E402

DOOR = (3.05, -1.1)
SIGN11, SIGN12, SIGN13 = ((5.655, -1.063), (0., 1.), (-1., 0.)), ((5.655, -2.622), (0., 1.), (-1., 0.)), ((3.94, 1.105), (1., 0.), (0., -1.))
ZONE12 = (5.32, 5.975, -3.25, -2.25)                       # the scoring rectangle of sign12 (scene P2R_N03_S02)
R1_AT_PARK = (5.35, -2.50, -0.81)                          # r1 at 254.1 s
BOXES_AT_PARK = [(3.892, 1.104), (5.551, -2.733)]          # the team ledger at 254.1 s: sign13 (r3, 209.2 s), sign12 (r1, 254.0 s)
OTHERS_AT_PARK = [(-0.53, -0.75), (3.98, -1.10)]           # r2 (stopped at 96.3 s) and r3 at the door on its way back


def in_zone(x, y, zone=ZONE12, margin=0.):
    return zone[0] - margin <= x <= zone[1] + margin and zone[2] - margin <= y <= zone[3] + margin


class RecordedGeometry(unittest.TestCase):
    def retreat(self, pose, signs, others, boxes):
        body = G.Body(*pose)
        nav = PA.RetreatNav(solo, body.pose(), signs, DOOR, G.arena_walls(), pose_source=body.pose, others_source=lambda: list(others), boxes_source=lambda: list(boxes))
        rows = G.run_nav(nav, body)
        return nav, body, rows

    def test_the_recorded_pose_at_park_time_stood_on_the_zone(self):
        self.assertTrue(in_zone(R1_AT_PARK[0], R1_AT_PARK[1]))

    def test_at_park_time_the_retreat_finds_a_parking_point_off_the_zone_and_the_lanes(self):
        plan = PA.choose_retreat(dict(zip(('x', 'y', 'yaw'), R1_AT_PARK)), [SIGN12, SIGN13], DOOR, G.arena_walls(), robots=OTHERS_AT_PARK, boxes=BOXES_AT_PARK)
        self.assertTrue(plan['ok'], plan)
        self.assertEqual((plan['back_m'], plan['drive_m'], plan['target']), (0.45, 0.671, (4.74, -2.774)))
        x, y = plan['target']
        self.assertFalse(in_zone(x, y, margin=PA.RETREAT_ZONE_M - 1e-9))                       # RETREAT_ZONE_M outside the scoring rectangle
        self.assertGreaterEqual(math.hypot(x - DOOR[0], y - DOOR[1]), PA.RETREAT_DOOR_M)       # out of the door zone

    def test_the_real_retreat_nav_gets_there_and_ends_retreated(self):
        nav, body, rows = self.retreat(R1_AT_PARK, [SIGN12, SIGN13], OTHERS_AT_PARK, BOXES_AT_PARK)
        self.assertEqual(nav.outcome, 'retreated')
        self.assertFalse(in_zone(body.x, body.y, margin=0.4))
        self.assertLess(math.hypot(body.x - nav.plan['target'][0], body.y - nav.plan['target'][1]), PA.RETREAT_ARRIVE_M)

    def test_at_the_release_time_of_the_record_there_was_no_room(self):
        ledger = [(3.892, 1.104), (5.551, -2.733), (5.664, -1.044), (5.512, -2.545)]       # all four boxes of the team ledger at 816.4 s
        for pose in ((5.56, -2.34, -0.22), (5.39, -2.53, -0.75)):                           # r1 at 816.4 s and at 800 s
            plan = PA.choose_retreat(dict(zip(('x', 'y', 'yaw'), pose)), [SIGN12, SIGN13, SIGN11], DOOR, G.arena_walls(), robots=[(-0.53, -0.75), (5.39, -2.23)], boxes=ledger)
            self.assertEqual(plan, {'ok': False, 'why': 'no_room_behind'})                     # the recorded end_retreat of r1: outcome no_retreat

    def test_the_way_back_after_the_wake_up_uses_the_set_down_point_not_the_parking_pose(self):
        own = {'x': 4.74, 'y': -2.774, 'yaw': -2.3}                                          # the parking pose
        pinned = (5.551, -2.733)                                                             # where r1 set the box down
        phantom = solo.return_setdown_box(own, None, False, False)
        self.assertAlmostEqual(math.hypot(phantom[0] - own['x'], phantom[1] - own['y']), solo.CARRY_SETDOWN_M)
        self.assertEqual(solo.return_setdown_box(own, None, False, False, parked=pinned), pinned)
        # unchanged without the new argument
        self.assertEqual(solo.return_setdown_box(own, pinned, True, True), pinned)
        self.assertEqual(solo.return_setdown_box(own, pinned, True, False), phantom)
        self.assertEqual(solo.return_setdown_box(own, pinned, False, True), phantom)


class Decisions(unittest.TestCase):
    def test_park_is_read_as_wait_and_starts_the_retreat_once(self):
        self.assertEqual(solo.park_choice('park', True, False, 'at_zone', True), ('wait', True))
        self.assertEqual(solo.park_choice('park', True, True, 'at_zone', True), ('wait', False))        # one retreat per park
        self.assertEqual(solo.park_choice('park', False, False, 'at_zone', True), ('wait', False))      # switch off: waits where it stands
        self.assertEqual(solo.park_choice('park', True, False, 'at_zone', False), ('wait', False))      # the door was not passed: not in the destination room
        self.assertEqual(solo.park_choice('park', True, False, 'put_down', True), ('wait', False))
        self.assertEqual(solo.park_choice('park', True, False, None, True), ('wait', False))

    def test_the_other_answers_pass_through(self):
        for choice in (None, 'wait', 'back', 'finish'):
            self.assertEqual(solo.park_choice(choice, True, False, 'at_zone', True), (choice, False))

    def test_the_end_retreat_is_not_driven_again_after_a_successful_park_retreat(self):
        self.assertTrue(solo.end_retreat_wanted(True, True, None, 'at_zone', True))
        self.assertTrue(solo.end_retreat_wanted(True, True, 'no_retreat', 'at_zone', True))             # the park retreat found no room: the end-retreat tries again at the release
        self.assertTrue(solo.end_retreat_wanted(True, True, 'not_planned', 'at_zone', True))
        self.assertFalse(solo.end_retreat_wanted(True, True, 'retreated', 'at_zone', True))
        self.assertTrue(solo.end_retreat_wanted(True, False, 'retreated', 'at_zone', True))             # switch off: the outcome is never read

    def test_switched_off_the_end_retreat_condition_is_the_one_of_f067488(self):
        for end_retreat, outcome, passed in itertools.product((False, True), (None, 'at_zone', 'put_down', 'box_not_held'), (False, True)):
            for park_outcome in (None, 'retreated', 'no_retreat'):
                self.assertEqual(solo.end_retreat_wanted(end_retreat, False, park_outcome, outcome, passed), end_retreat and outcome == 'at_zone' and passed)


class AfterTheWakeUp(unittest.TestCase):
    """park -> back -> a later end of the run (the trip cap, a halt): the park of trip 1 must not make the end-retreat skip itself."""

    def test_the_recorded_outcome_and_the_pin_are_cleared_when_the_robot_goes_back(self):
        events = {'park_retreat_outcome': 'retreated', 'door_passed': 1.0}
        pin = [(5.551, -2.733)]
        self.assertFalse(solo.park_state_after_back(events, pin))
        self.assertEqual(pin, [])
        self.assertNotIn('park_retreat_outcome', events)
        self.assertEqual(events['door_passed'], 1.0)                                                  # nothing else is touched

    def test_park_then_back_then_the_cap_finish_drives_the_end_retreat(self):
        events = {}
        # trip 1: parked and retreated
        self.assertEqual(solo.park_choice('park', True, False, 'at_zone', True), ('wait', True))
        events['park_retreat_outcome'] = 'retreated'
        self.assertFalse(solo.end_retreat_wanted(True, True, events.get('park_retreat_outcome'), 'at_zone', True))     # released while still parked: ends where it stands
        # woken and sent back
        park_retreated = solo.park_state_after_back(events, [(0., 0.)])
        self.assertFalse(park_retreated)
        # trip 2 ends at the trip cap (report / continue): no park, the end-retreat must run
        self.assertTrue(solo.end_retreat_wanted(True, True, events.get('park_retreat_outcome'), 'at_zone', True))
        # and a second park of the later trip may retreat again
        self.assertEqual(solo.park_choice('park', True, park_retreated, 'at_zone', True), ('wait', True))

    def test_the_motion_code_uses_the_helper(self):
        self.assertIn("park_retreated = park_state_after_back(events, park_pin)", inspect.getsource(solo))

    def test_without_events_nothing_breaks(self):
        pin = [(1., 2.)]
        self.assertFalse(solo.park_state_after_back(None, pin))
        self.assertEqual(pin, [])


class TeamSide(unittest.TestCase):
    """run_team (fake bodies): what the motion code's trip_next() answers while the robot is parked at the next point."""

    def run_it(self, **kw):
        seen = []

        def carrier(run_kw):
            for _ in range(5):
                yield
            run_kw['events']['trip'] = 1
            run_kw['events']['carry_finished'] = {'at_s': 0.3, 'outcome': 'at_zone'}
            while True:
                answer = run_kw['trip_next']()
                if not seen or seen[-1] != answer:
                    seen.append(answer)
                if answer in ('back', 'finish'):
                    return
                yield
        brain = R.FinishBrain(answers={('r1', 'next'): lambda t: 'finish' if t < 6.0 else 'back'}, news_at={'r1': 6.0})
        record = R.run_scripted(TEAM, R.p2r_scene(t_reveal=2.05), brain, {'r1': carrier, 'r2': R.idler(120), 'r3': R.idler(120)}, multi_carry=True, overhead=True, **kw)
        return seen, record

    def test_off_the_motion_code_sees_wait_while_parked(self):
        seen, record = self.run_it()
        self.assertNotIn('park', seen)
        self.assertEqual(seen[-1], 'back')
        self.assertEqual([(p['rid'], p['point']) for p in record['reveal']['finish']['parked']], [('r1', 'next')])

    def test_on_it_sees_park_once_parked_and_the_wake_up_ends_it(self):
        seen, record = self.run_it(exec_options=exec_opt.Options(end_retreat=True, park_retreat=True))
        self.assertIn('park', seen)
        self.assertIn(seen[0], (None, 'wait'))                            # before the planner has answered
        self.assertEqual(seen[-1], 'back')                                 # the news wakes it and the planner sends it back
        self.assertEqual([(w['rid'], w['point']) for w in record['reveal']['finish']['woken']], [('r1', 'next')])
        self.assertLess(seen.index('park'), len(seen) - 1)

    def test_the_record_of_the_reveal_is_the_same_with_and_without_the_switch(self):
        _a, off = self.run_it()
        _b, on = self.run_it(exec_options=exec_opt.Options(end_retreat=True, park_retreat=True))
        for key in ('parked', 'woken'):
            self.assertEqual([(e['rid'], e['point']) for e in off['reveal']['finish'][key]], [(e['rid'], e['point']) for e in on['reveal']['finish'][key]])


class Switch(unittest.TestCase):
    def parser(self):
        parser = argparse.ArgumentParser()
        parser.add_argument('--overhead', action='store_true')
        parser.add_argument('--multi-carry', action='store_true')
        exec_opt.add_arguments(parser)
        return parser

    def parsed(self, *argv):
        parser = self.parser()
        return exec_opt.from_args(parser, parser.parse_args(list(argv)))

    def test_default_off_and_absent_from_the_settings(self):
        self.assertIsNone(self.parsed())
        self.assertFalse(exec_opt.Options().park_retreat)
        self.assertNotIn('park_retreat', exec_opt.Options().settings())

    def test_the_flag_needs_the_end_retreat_and_the_ceiling_multi_carry(self):
        self.assertEqual(self.parsed('--park-retreat', '--end-retreat', '--overhead', '--multi-carry').settings(), {'park_retreat': True, 'end_retreat': True})
        for argv in (('--park-retreat',), ('--park-retreat', '--end-retreat'), ('--park-retreat', '--overhead', '--multi-carry')):
            with self.assertRaises(SystemExit), mock.patch('sys.stderr'):
                self.parsed(*argv)

    def test_the_runner_reads_the_switch(self):
        source = inspect.getsource(solo)
        self.assertIn("park_retreat = exec_options is not None and exec_options.park_retreat", source)
        self.assertIn("choice, _park_start = park_choice(choice, park_retreat, park_retreated,", source)
        self.assertIn("if getattr(kw.get('exec_options'), 'park_retreat', False):", inspect.getsource(TEAM._run_team))


if __name__ == '__main__':
    unittest.main()
