"""Gate p2f-f067488-1 (35 maps, 105 robot runs): three maps failed in the executor (S18 is a scene start overlapping the default bar, not an executor fault). The fixes are five default-off
switches, one per cause (20261121-gatefail/PROGRESS.md):

  --return-retry-fix     S30 r3: the way back tried again put the box it had set down 0.31 m in front of the robot where it stood now: on the door axis (recorded front_m 0.597 / 0.598)
  --return-fail-retreat  S30 r3: a way back that failed for good ended in the door lane; r1 waited behind it 90 s and its box slipped out (runner: no simulator here, see report)
  --door-align-tries N   S30 r3: the empty robot turns 20 percent more than planned; its way back needed 4 aligns, 3 were allowed
  --arrival-check        S19 r3: `pass` / `zone_final` / `retreat` ended with no look at the measured pose: at_zone 2.9 m from its sign, jammed in the door frame; `retreated` without moving
  --dropped-ledger       S19 r2 dropped a box 0.79 m in front of the door; the corridor in front of the door throws camera points away, r3 drove into the box

Everything below is the real CarryNav / RetreatNav on the recorded numbers (ceiling-camera poses and door-step facts of the gate runs, tests/data_gatefail/recorded.json), no simulator. The kinematic
body moves by the nominal pulse lengths of the rows. Switched off, the scenarios give what tests/golden_gatefail_off.json holds, written with the modules of f067488 (the merge before the switches):
`PYTHONPATH=<checkout of f067488> python3 -B tests/test_gatefail_fix.py write-golden`.
"""
import argparse
import contextlib
import hashlib
import io
import json
import math
import types
import unittest
from pathlib import Path

from harness import carry_nav_v1 as NM
from harness import exec_opt
from harness import place_aside_v1 as PA
from scripts import run_grasp_act_student as solo

HERE = Path(__file__).resolve().parent
GOLDEN = HERE / 'golden_gatefail_off.json'
RECORDED = json.loads((HERE / 'data_gatefail' / 'recorded.json').read_text())
DOOR = (3.05, -1.1)
SIGN12 = (5.67, -2.75)
U = solo.CARRY_UNIT


def arena_walls():
    """P2_N03 arena: outer walls x -1.05..6.0, y -3.6..1.45, divider x 3.05 with the door gap y -1.35..-0.85, a wall point every 0.1 m."""
    pts = []
    for (x0, y0), (x1, y1) in [((-1.05, 1.45), (6.0, 1.45)), ((-1.05, -3.6), (6.0, -3.6)), ((-1.05, -3.6), (-1.05, 1.45)), ((6.0, -3.6), (6.0, 1.45)),
                               ((3.05, -3.6), (3.05, -1.35)), ((3.05, -0.85), (3.05, 1.45))]:
        n = int(round(math.hypot(x1 - x0, y1 - y0) / 0.1))
        pts += [(x0 + (x1 - x0) * k / n, y0 + (y1 - y0) * k / n) for k in range(n + 1)]
    return pts


def east_wall_faces():
    return [((5.975, -3.6), (5.975, 1.45)), ((6.025, -3.6), (6.025, 1.45)), ((5.975, 1.45), (6.025, 1.45)), ((5.975, -3.6), (6.025, -3.6))]


def door_dict():
    return {'x': DOOR[0], 'y': DOOR[1], 'left': [3.05, -0.85], 'right': [3.05, -1.35], 'width_m': 0.5}


class Places:
    known_wall_segments = east_wall_faces()

    def __init__(self):
        self.obstacles, self.walls = {}, {}

    def door(self, phase):
        return None

    def observe(self, *a, **k):
        pass

    def observe_zone(self, *a, **k):
        pass

    def open_distance(self, *a, **k):
        return 5.

    def tall_thing_beyond_door(self):
        return None

    def box_on_floor(self, *a, **k):
        return []

    def zone(self, colour, phase=None):
        return None


class Body:
    """A kinematic body that does what the rows say by the nominal pulse lengths. `scale_turn`: the empty robot of a way back turns this much more than planned (measured 1.19-1.20 in S30 r3).
    `blocked` (x, y) -> True: the body does not translate into that place (a jam)."""

    def __init__(self, x, y, yaw, scale_turn=1.0):
        self.x, self.y, self.yaw, self.scale_turn = x, y, yaw, scale_turn
        self.blocked = None

    def move(self, wheels):
        w = [1 if v > 0 else -1 if v < 0 else 0 for v in wheels]
        if w == [1, 1, 1, 1]:
            self._go(U['fwd'])
        elif w == [-1, -1, -1, -1]:
            self._go(-U['back'])
        elif w == [-1, 1, -1, 1]:
            self.yaw += U['left'] * self.scale_turn
        elif w == [1, -1, 1, -1]:
            self.yaw -= U['right'] * self.scale_turn
        self.yaw = math.atan2(math.sin(self.yaw), math.cos(self.yaw))

    def _go(self, d):
        x, y = self.x + d * math.cos(self.yaw), self.y + d * math.sin(self.yaw)
        if self.blocked is None or not self.blocked(x, y):
            self.x, self.y = x, y

    def pose(self):
        return {'x': self.x, 'y': self.y, 'yaw': self.yaw}


def run_nav(nav, body, limit=6000):
    """Tick a nav to its end with the body -> the rows issued (wheels, seconds, level)."""
    rows = []
    for _ in range(limit):
        row = nav.step(b'', {})
        if row is None:
            return rows
        rows.append((tuple(row[0]), row[1], row[2]))
        body.move(row[0])
    raise AssertionError('nav did not end in %d ticks (phase %s)' % (limit, nav.phase))


def carry_nav(start, *, goal='zone_sign12', body=None, others=(), switches=(), kit=None, returning=False, return_face=None):
    nav = NM.CarryNav(kit or solo, Places(), {'x': start[0], 'y': start[1], 'yaw': start[2]}, [], goal, held_kind=None if returning else 'red')
    nav.set_arena(door_dict(), arena_walls())
    if goal.startswith('zone_'):
        nav.set_destination(SIGN12)
    body = body or Body(*start)
    nav.pose_source = body.pose
    nav.others_source = lambda: list(others)
    nav.right_of_way_source = lambda: (1, {})
    nav.returning, nav.return_face = returning, return_face
    for name in switches:
        setattr(nav, name, True)
    return nav, body


def digest(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:16]


def summary_of(nav, rows, body):
    return {'outcome': nav.outcome, 'phase': nav.phase, 'rows': len(rows), 'rows_sha': digest(rows), 'decisions': [s.get('decision') for s in nav.steps],
            'final': [round(body.x, 3), round(body.y, 3), round(body.yaw, 3)]}


def kit_with_tries(tries):
    """The runner builds its kit as a namespace (CARRY_PASS_TRIES there is `door_align_tries or 3`); the module `solo` itself is the kit of the other tests."""
    kit = types.SimpleNamespace(**{k: v for k, v in vars(solo).items() if not k.startswith('__')})
    kit.CARRY_PASS_TRIES = tries
    return kit


# -- the scenarios of the golden file: what f067488 can do, no switch ----------------------------------------------------------------------------------------------------------------------

def scenario_carry_clean():
    """A carry from the box room to sign 12 across the door, door and sign known, nobody in the way."""
    nav, body = carry_nav((1.6, -1.0, 0.0))
    return summary_of(nav, run_nav(nav, body), body)


def scenario_carry_robot_beyond_the_door():
    """The same carry, another robot (ceiling-camera position) stands 0.55 m beyond the door line on its axis the whole time: the carry waits and ends something_stands_beyond_the_door."""
    nav, body = carry_nav((1.6, -1.0, 0.0), others=[(3.6, -1.1)])
    return summary_of(nav, run_nav(nav, body), body)


def scenario_return(scale_turn):
    """The empty robot of the way back, from the destination room (4.5, -0.6, facing west) through the door toward the middle of the boxes."""
    body = Body(4.5, -0.6, math.pi, scale_turn=scale_turn)
    nav, body = carry_nav((4.5, -0.6, math.pi), goal='through_door', body=body, returning=True, return_face=[0.8, -0.5])
    nav.door_lane_fix = True
    nav.robot_points_fix = True
    return summary_of(nav, run_nav(nav, body), body)


def scenario_retreat():
    """A finished robot at its sign 12 (5.3, -2.55, facing east, its box 0.31 m ahead) with the sign known to the team: back off, turn, drive to the parking point."""
    body = Body(5.3, -2.55, 0.0)
    signs = [(SIGN12, (0., 1.), (-1., 0.))]
    nav = PA.RetreatNav(solo, body.pose(), signs, DOOR, arena_walls(), pose_source=body.pose, others_source=lambda: [], boxes_source=lambda: [(5.61, -2.55)])
    rows = run_nav(nav, body)
    return dict(summary_of(nav, rows, body), plan=nav.plan)


SCENARIOS = {'carry_clean': scenario_carry_clean, 'carry_robot_beyond_the_door': scenario_carry_robot_beyond_the_door, 'return_clean': lambda: scenario_return(1.0),
             'return_empty_over_turn': lambda: scenario_return(1.2), 'retreat': scenario_retreat}


def golden_results():
    return {name: json.loads(json.dumps(fn())) for name, fn in SCENARIOS.items()}


class OffState(unittest.TestCase):
    """Every switch off: the modules do what f067488 did (rows, decisions, outcome, end pose of five scenarios; the golden file was written with the modules of f067488)."""

    def test_the_scenarios_equal_the_golden_file(self):
        golden = json.loads(GOLDEN.read_text())
        now = golden_results()
        self.assertEqual(sorted(now), sorted(golden))
        for name in golden:
            with self.subTest(scenario=name):
                self.assertEqual(now[name], golden[name])

    def test_the_golden_scenarios_do_what_they_claim(self):
        golden = json.loads(GOLDEN.read_text())
        self.assertEqual(golden['carry_clean']['outcome'], 'at_zone')
        self.assertEqual(golden['carry_robot_beyond_the_door']['outcome'], 'something_stands_beyond_the_door')
        self.assertEqual(golden['return_clean']['outcome'], 'through_door')
        self.assertEqual(golden['return_empty_over_turn']['outcome'], 'through_door')
        self.assertEqual(golden['retreat']['outcome'], 'retreated')
        self.assertNotIn('arrival_check', json.dumps(golden))

    def test_options_off_add_nothing_to_the_recorded_settings(self):
        self.assertEqual(exec_opt.Options().settings(), {})
        self.assertEqual(sorted(exec_opt.Options(place_aside=True, end_retreat=True).settings()), ['end_retreat', 'place_aside'])

    def test_nav_attributes_are_off_by_default_and_the_record_has_no_new_key(self):
        nav, body = carry_nav((1.6, -1.0, 0.0))
        self.assertFalse(nav.arrival_check)
        self.assertIsNone(nav.dropped_source)
        self.assertEqual(nav._dropped_now(), [])
        self.assertFalse(PA.RetreatNav(solo, {'x': 0., 'y': 0., 'yaw': 0.}, [], None, []).arrival_check)
        run_nav(nav, body)
        self.assertEqual(sorted(nav.record()), sorted(['goal', 'told', 'held_kind', 'zone_seen', 'outcome', 'phase', 'tries', 'door_remembered', 'door_last_seen', 'searches', 'search_moves',
                                                       'steps', 'log', 'looks', 'segments', 'rows_issued', 'rows_planned', 'pose_estimate']))      # the keys of f067488

    def test_return_setdown_box_is_the_old_expression_without_the_switch(self):
        own = {'x': 3.954, 'y': -1.1, 'yaw': 3.025}
        old = (own['x'] + solo.CARRY_SETDOWN_M * math.cos(own['yaw']), own['y'] + solo.CARRY_SETDOWN_M * math.sin(own['yaw']))
        self.assertEqual(solo.return_setdown_box(own, (5.5, 0.5), True, False), old)
        self.assertEqual(solo.return_setdown_box(own, (5.5, 0.5), False, True), old)
        self.assertEqual(solo.return_setdown_box(own, None, True, True), old)


class ArrivalPass(unittest.TestCase):
    """S19 r3: the rows of its `pass` were used up 0.25 m short of the door line (a dropped box in the lane held it, yaw 25 degrees off the axis). Then (known destination) go_to_zone, set_down_in_zone, at_zone."""

    S19_R3_PASS_END = {'x': 2.797, 'y': -1.235, 'yaw': -0.549}      # eval pose when the rows were used up (event door_passed at_s 303.6 + the run's origin 2.3 s; the ceiling cameras read it to 5 mm)

    def at_pass_end(self, pose, on=True, **kw):
        nav, body = carry_nav((2.15, -1.1, 0.0), switches=('arrival_check',) if on else (), **kw)
        body.x, body.y, body.yaw = pose['x'], pose['y'], pose['yaw']
        nav.pose = dict(pose)
        nav.phase, nav.pass_beyond_m = 'pass', 0.6
        nav._next()
        return nav

    def test_s19_r3_pass_end_is_not_through_the_door(self):
        nav = self.at_pass_end(self.S19_R3_PASS_END)
        self.assertEqual((nav.outcome, nav.phase), ('not_at_zone', 'lower'))
        check = [s for s in nav.steps if s['decision'] == 'arrival_check'][0]
        self.assertEqual((check['where'], check['ok'], check['verified']), ('pass', False, True))
        self.assertAlmostEqual(check['beyond_m'], -0.253, places=2)
        self.assertEqual(check['backout'], 'back')

    def test_off_the_same_pose_goes_on_to_the_scan_as_recorded(self):
        nav = self.at_pass_end(self.S19_R3_PASS_END, on=False)
        self.assertEqual((nav.outcome, nav.phase), (None, 'zone_near'))      # the destination is known: the scan is skipped, the drive to the sign is planned
        self.assertFalse([s for s in nav.steps if s['decision'] == 'arrival_check'])

    def test_door_passed_is_not_reached_so_the_planner_is_not_told_it_passed(self):
        # the runner writes events['door_passed'] (-> "I have passed the door with the <box>.") when the phase is scan / zone_* and the outcome is None: neither holds after a failed pass
        nav = self.at_pass_end(self.S19_R3_PASS_END)
        self.assertFalse(nav.phase in ('scan', 'zone_told', 'zone_near', 'zone_final', 'done') and nav.outcome is None)
        off = self.at_pass_end(self.S19_R3_PASS_END, on=False)
        self.assertTrue(off.phase in ('scan', 'zone_told', 'zone_near', 'zone_final', 'done') and off.outcome is None)

    def test_the_161_recorded_passes_only_s19_r3_is_flagged(self):
        flagged, beyond = [], []
        for scene, rid, carry, x, y, yaw in RECORDED['pass_end_poses']:
            nav = self.at_pass_end({'x': x, 'y': y, 'yaw': yaw})
            check = [s for s in nav.steps if s['decision'] == 'arrival_check'][0]
            beyond.append(check['beyond_m'])
            if not check['ok']:
                flagged.append((scene, rid, carry))
        self.assertEqual(len(RECORDED['pass_end_poses']), 161)
        self.assertEqual(flagged, [('S19', 'r3', 1)])
        self.assertGreaterEqual(sorted(beyond)[1], 0.57)         # the other 160 ended 0.576-0.634 m beyond the line (0.6 m planned); the limit is 0.15 m

    def test_no_fresh_ceiling_pose_is_not_judged_and_is_recorded(self):
        nav, body = carry_nav((2.15, -1.1, 0.0), switches=('arrival_check',))
        nav.pose_source = lambda: None
        nav.pose = dict(self.S19_R3_PASS_END)
        nav.phase, nav.pass_beyond_m = 'pass', 0.6
        nav._next()
        self.assertEqual(nav.phase, 'zone_near')                                     # goes on as without the switch
        check = [s for s in nav.steps if s['decision'] == 'arrival_check'][0]
        self.assertEqual((check['verified'], check['why']), (False, 'no fresh ceiling pose'))

    def test_a_shortened_pass_is_judged_against_what_was_planned(self):
        nav, body = carry_nav((2.15, -1.1, 0.0), switches=('arrival_check',))
        pose = {'x': 3.05 + 0.12, 'y': -1.1, 'yaw': 0.0}              # 0.12 m beyond the line after a pass shortened to 0.35 m beyond (needs 0.0875 m)
        body.x, body.y, body.yaw = pose['x'], pose['y'], pose['yaw']
        nav.pose = dict(pose)
        nav.phase, nav.pass_beyond_m = 'pass', 0.35
        nav._next()
        self.assertEqual(nav.phase, 'zone_near')

    def test_in_the_door_frame_nothing_moves(self):
        # 0.305 m passage: a robot whose centre is closer than 0.12 m to the line, in front of it, does not back (nor turn): the box is set down by the release where it stands
        nav = self.at_pass_end({'x': 2.96, 'y': -1.1, 'yaw': 0.0})
        self.assertEqual(nav.outcome, 'not_at_zone')
        check = [s for s in nav.steps if s['decision'] == 'arrival_check'][0]
        self.assertEqual(check['backout'], 'in_door_frame')
        self.assertEqual([seg['kind'] for seg in nav.segments if seg['kind'] in ('fwd', 'back', 'left', 'right')], [])

    def test_a_robot_behind_it_stops_the_back_out_short_or_cancels_it(self):
        nav = self.at_pass_end({'x': 2.80, 'y': -1.1, 'yaw': 0.0}, others=[(2.45, -1.1)])
        check = [s for s in nav.steps if s['decision'] == 'arrival_check'][0]
        self.assertEqual(check['backout'], 'no_room_behind')
        self.assertEqual(nav.outcome, 'not_at_zone')

    def test_s19_r3_kinematic_the_box_is_not_set_down_in_the_opening(self):
        # a jam 0.25 m short of the door line: with the switch the robot backs out to 0.65 m and the box it sets down (0.31 m ahead) lies 0.34 m short of the line, clear of the 0.2 m door frame
        body = Body(1.6, -1.0, 0.0)
        body.blocked = lambda x, y: x > 2.80
        nav, body = carry_nav((1.6, -1.0, 0.0), body=body, switches=('arrival_check',))
        run_nav(nav, body)
        self.assertEqual(nav.outcome, 'not_at_zone')
        self.assertLess(body.x + solo.CARRY_SETDOWN_M, DOOR[0] - 0.25)
        off_body = Body(1.6, -1.0, 0.0)
        off_body.blocked = lambda x, y: x > 2.80
        off, off_body = carry_nav((1.6, -1.0, 0.0), body=off_body)
        run_nav(off, off_body)
        self.assertEqual(off.outcome, 'at_zone')                        # the recorded lie: at_zone with the robot 2.9 m from its sign


class ArrivalZone(unittest.TestCase):
    def test_160_recorded_deliveries_none_flagged_s19_r3_flagged(self):
        flagged, gaps = [], []
        for scene, rid, sign, box, point in RECORDED['zone_set_downs']:
            nav, body = carry_nav((5.3, -2.55, 0.0), switches=('arrival_check',))
            body.x, body.y, body.yaw = box[0] - solo.CARRY_SETDOWN_M, box[1], 0.0     # the box point is the ceiling pose plus 0.31 m ahead (the ledger's own definition)
            nav.pose = body.pose()
            nav.phase, nav.set_down_target = 'zone_final', tuple(point)
            nav._next()
            check = [s for s in nav.steps if s['decision'] == 'arrival_check'][0]
            gaps.append(check['gap_m'])
            if not check['ok']:
                flagged.append((scene, rid, sign))
        self.assertEqual(len(RECORDED['zone_set_downs']), 160)
        self.assertEqual(flagged, [('S19', 'r3', 'sign12')])
        self.assertLessEqual(sorted(gaps)[-2], 0.43)                       # the others: 0.006-0.42 m from the sign point (the place-aside shift, up to 0.30 m, included); the limit is 0.6 m

    def test_jam_after_the_door_s19_r3_is_not_at_zone_with_the_switch(self):
        def carry(on):
            body = Body(1.6, -1.0, 0.0)
            body.blocked = lambda x, y: x > 3.6
            nav, body = carry_nav((1.6, -1.0, 0.0), body=body, switches=('arrival_check',) if on else ())
            run_nav(nav, body)
            return nav
        off, on = carry(False), carry(True)
        self.assertEqual(off.outcome, 'at_zone')
        self.assertEqual(on.outcome, 'not_at_zone')
        checks = [s for s in on.steps if s['decision'] == 'arrival_check']
        self.assertEqual([(c['where'], c['ok']) for c in checks], [('pass', True), ('zone_final', False)])
        self.assertGreater(checks[1]['gap_m'], 2.0)                      # the zone check comes after the pass check: the door was passed (events['door_passed'] is right)

    def test_clean_carry_gives_the_same_rows_and_at_zone_with_the_switch_on(self):
        off, off_body = carry_nav((1.6, -1.0, 0.0))
        on, on_body = carry_nav((1.6, -1.0, 0.0), switches=('arrival_check',))
        off_rows, on_rows = run_nav(off, off_body), run_nav(on, on_body)
        self.assertEqual(on_rows, off_rows)
        self.assertEqual((on.outcome, off.outcome), ('at_zone', 'at_zone'))
        self.assertEqual([(s['where'], s['ok']) for s in on.steps if s['decision'] == 'arrival_check'], [('pass', True), ('zone_final', True)])

    def test_nothing_planned_or_no_pose_is_not_judged(self):
        nav, body = carry_nav((1.6, -1.0, 0.0), switches=('arrival_check',))
        nav.pose_source = lambda: None
        nav.phase = 'zone_final'
        nav._next()
        self.assertEqual(nav.outcome, 'at_zone')
        check = [s for s in nav.steps if s['decision'] == 'arrival_check'][0]
        self.assertEqual((check['verified'], check['why']), (False, 'no fresh ceiling pose'))

    def test_the_place_aside_target_is_the_planned_point(self):
        nav, body = carry_nav((5.3, -2.55, 0.0), switches=('arrival_check',))
        nav.place_aside_source = lambda: [(5.69, -2.74)]                 # a box already lies at the sign: the new one goes 0.3 m along the wall
        nav.phase, nav.zone_swept = 'zone_near', True
        nav.zone_seen = {'from_door': {'kind': 'zone_sign12', 'x': SIGN12[0], 'y': SIGN12[1], 'points': 30}}
        nav._next()
        self.assertNotEqual(nav.set_down_target, SIGN12)
        self.assertGreaterEqual(math.hypot(nav.set_down_target[0] - 5.69, nav.set_down_target[1] + 2.74), 0.30 - 1e-9)


class RetreatArrival(unittest.TestCase):
    def finished_retreat(self, gap, on=True):
        body = Body(3.0, -2.0, 0.0)
        nav = PA.RetreatNav(solo, body.pose(), [(SIGN12, (0., 1.), (-1., 0.))], DOOR, arena_walls(), pose_source=lambda: {'x': 4.9 + gap, 'y': -2.85, 'yaw': 0.0},
                            others_source=lambda: [], boxes_source=lambda: [], arrival_check=on)
        nav.plan, nav.phase = {'ok': True, 'target': (4.9, -2.85)}, 'trim'
        nav._next()
        return nav

    def test_74_recorded_retreats_only_s19_r3_is_not_retreated(self):
        out = {}
        for scene, rid, gap in RECORDED['retreat_gaps']:
            out[(scene, rid)] = self.finished_retreat(gap).outcome
        self.assertEqual(len(out), 74)
        self.assertEqual([k for k, v in out.items() if v != 'retreated'], [('S19', 'r3')])
        self.assertEqual(out[('S19', 'r3')], 'not_retreated')

    def test_off_a_robot_that_did_not_move_is_still_reported_retreated_as_recorded(self):
        self.assertEqual(self.finished_retreat(2.47, on=False).outcome, 'retreated')

    def test_no_fresh_pose_is_recorded_not_judged(self):
        body = Body(3.0, -2.0, 0.0)
        nav = PA.RetreatNav(solo, body.pose(), [(SIGN12, (0., 1.), (-1., 0.))], DOOR, arena_walls(), pose_source=lambda: None, others_source=lambda: [], arrival_check=True)
        nav.plan, nav.phase = {'ok': True, 'target': (4.9, -2.85)}, 'trim'
        nav._next()
        self.assertEqual(nav.outcome, 'retreated')
        self.assertFalse(nav.steps[-1]['verified'])

    def test_a_robot_that_cannot_move_is_not_retreated_kinematic(self):
        # S19 r3 (jammed in the door frame): the turn happens, the drive does not
        body = Body(3.954, -1.100, math.radians(173.3), scale_turn=1.2)
        body.blocked = lambda x, y: True
        signs = [((5.67, 0.60), (0., 1.), (-1., 0.))]
        nav = PA.RetreatNav(solo, body.pose(), signs, DOOR, arena_walls(), pose_source=body.pose, others_source=lambda: [(2.11, -1.12)], boxes_source=lambda: [(5.56, 0.50)], arrival_check=True)
        run_nav(nav, body)
        self.assertEqual(nav.outcome, 'not_retreated')
        self.assertGreater([s for s in nav.steps if s['decision'] == 'retreat_arrival'][0]['gap_m'], 1.0)


class ReturnRetry(unittest.TestCase):
    """S30 r3: on the door axis 0.9 m from the door (3.954, -1.100, facing west) the way back was tried again twice (313.8 s and 330.5 s): `points_in_way 1, first front_m 0.597`, no_clear_way_to_door."""

    POSE = {'x': 3.954, 'y': -1.100, 'yaw': 3.025}

    def retry(self, box):
        nav, body = carry_nav((self.POSE['x'], self.POSE['y'], self.POSE['yaw']), goal='through_door', returning=True, return_face=[-1.0, -0.5])
        nav.others = [box]
        nav.door_lane_fix = nav.robot_points_fix = True
        nav.pose = dict(self.POSE)
        nav._approach()
        return nav

    def test_the_invented_box_is_the_recorded_obstacle_and_the_retry_fails_as_recorded(self):
        box = solo.return_setdown_box(self.POSE, None, True, False)       # the box "just set down", 0.31 m in front of the robot where it stands now
        self.assertAlmostEqual(box[0] - DOOR[0], 0.597, places=2)
        nav = self.retry(box)
        self.assertEqual(nav.outcome, 'no_clear_way_to_door')
        first = [s for s in nav.steps if s['decision'] == 'no_clear_stopping_point'][0]['tried'][0]
        self.assertEqual((first['standoff_m'], first['points_in_way']), (0.9, 1))
        self.assertAlmostEqual(first['first']['front_m'], 0.597, places=2)
        self.assertEqual([s['decision'] for s in nav.steps], ['no_clear_stopping_point', 'retry_without_camera_points', 'no_clear_stopping_point'])

    def test_with_the_switch_the_box_stays_where_the_first_attempt_put_it_and_the_retry_goes(self):
        first_attempt = {'x': 5.313, 'y': 0.288, 'yaw': math.radians(40.3)}      # where S30 r3 stood when it had set its box down at sign 11 (its box d came to rest at (5.56, 0.50))
        pinned = solo.return_setdown_box(first_attempt, None, False, True)
        self.assertAlmostEqual(pinned[0], 5.56, delta=0.03)
        self.assertAlmostEqual(pinned[1], 0.49, delta=0.03)
        box = solo.return_setdown_box(self.POSE, pinned, True, True)
        self.assertEqual(box, pinned)
        nav = self.retry(box)
        self.assertEqual([s['decision'] for s in nav.steps], ['approach'])
        self.assertIsNone(nav.outcome)
        self.assertEqual(nav.steps[0]['standoff_m'], 0.9)

    def test_the_first_attempt_is_the_same_with_and_without_the_switch(self):
        first = {'x': 5.313, 'y': 0.288, 'yaw': math.radians(40.3)}
        self.assertEqual(solo.return_setdown_box(first, None, False, True), solo.return_setdown_box(first, None, False, False))


class ReturnFailRetreat(unittest.TestCase):
    """S30 r3 ended where it stood: (3.954, -1.100) on the door axis, 0.9 m from the door, from 312.7 s to the end; r1 waited 90 s behind it and its box slipped out. The runner starts the end-retreat there
    when the way back has failed for good (--return-fail-retreat; the runner wiring is not run here: no simulator)."""

    def test_the_retreat_from_the_s30_r3_stand_backs_away_from_the_door_and_parks_out_of_its_lane(self):
        body = Body(3.954, -1.100, math.radians(173.3), scale_turn=1.2)
        signs = [((5.67, 0.60), (0., 1.), (-1., 0.))]
        nav = PA.RetreatNav(solo, body.pose(), signs, DOOR, arena_walls(), pose_source=body.pose, others_source=lambda: [(2.11, -1.12)], boxes_source=lambda: [(5.56, 0.50)], arrival_check=True)
        rows = run_nav(nav, body)
        self.assertEqual(nav.outcome, 'retreated')
        plan = nav.plan
        self.assertTrue(plan['ok'])
        self.assertAlmostEqual(plan['back_m'], 0.45)                                  # straight back, away from the door (the robot faces it): no move toward or along the 0.305 m passage
        first_moves = [(w, s) for w, s, _ in rows if any(w)]
        self.assertEqual([1 if v > 0 else -1 for v in first_moves[0][0]], [-1, -1, -1, -1])
        self.assertGreaterEqual(math.hypot(plan['target'][0] - DOOR[0], plan['target'][1] - DOOR[1]), PA.RETREAT_DOOR_M)
        self.assertLess(math.hypot(body.x - plan['target'][0], body.y - plan['target'][1]), PA.RETREAT_ARRIVE_M)
        self.assertGreater(math.hypot(body.x - DOOR[0], body.y - DOOR[1]), 2.0)       # out of the lane r1 needs (DOOR_BAND_LANE_M 2.0)

    def test_no_parking_point_or_no_room_behind_the_robot_stays(self):
        body = Body(3.954, -1.100, math.radians(173.3))
        nav = PA.RetreatNav(solo, body.pose(), [], DOOR, arena_walls(), pose_source=body.pose, others_source=lambda: [], arrival_check=True)
        rows = run_nav(nav, body)
        self.assertEqual((nav.outcome, len(rows)), ('no_retreat', 0))


class DoorAlignTries(unittest.TestCase):
    """S30 r3's four looks at the door (door seen from the measured pose of the empty robot; recorded `door_in_body`, `turn_to_face_deg`, `straight_crossing_offset_m`, in_front_m): align x4, then
    not_lined_up_after_3_tries. The door is rebuilt from the recorded facts; the aligns of the recorded spec strings come out the same."""

    LOOKS = [(0.6333194362050669, 0.134690035311938, 9.462322208025643, -0.13654791666666677, 'left:2.99,back:0.255,left:6.48,pause:1.5'),
             (0.41815456587896244, 0.7414112750064907, 70.01689347810004, -2.16949912109375, 'right:43.35,fwd:0.152,left:113.37,pause:1.5'),
             (0.8842375228537961, -0.25785132332766936, -15.255118703057793, 0.2672688565340916, 'right:52.84,fwd:0.026,left:37.59,pause:1.5'),
             (0.8895622296293211, 0.15326570807364623, 9.462322208025643, -0.15537981770833345, 'left:71.19,fwd:0.006,right:61.73,pause:1.5')]
    # carries (161) and returns (66) of the gate: aligns before the pass (summary.json of every robot: trips[*].carry_to.nav, carry_to.nav, returns[*])
    CARRY_ALIGNS = {0: 136, 1: 22, 2: 3}
    RETURN_ALIGNS = {0: 15, 1: 38, 2: 9, 3: 3, 4: 1}

    @staticmethod
    def door_from_facts(cx, cy, heading_deg, width=0.5):
        a = math.radians(heading_deg)
        n = (-math.cos(a), -math.sin(a))
        t = (-n[1], n[0])
        return {'x': cx, 'y': cy, 'left': [cx + width / 2 * t[0], cy + width / 2 * t[1]], 'right': [cx - width / 2 * t[0], cy - width / 2 * t[1]], 'width_m': width}

    def test_the_rebuilt_geometry_reproduces_the_recorded_facts(self):
        for cx, cy, heading, cross, spec in self.LOOKS:
            kind, got, facts = solo.carry_door_step(self.door_from_facts(cx, cy, heading), {'x': 0., 'y': 0., 'yaw': 0.})
            self.assertEqual((kind, got), ('align', spec))
            self.assertAlmostEqual(facts['straight_crossing_offset_m'], cross, places=6)
            self.assertAlmostEqual(facts['turn_to_face_deg'], heading, places=6)

    def fourth_look(self, kit):
        cx, cy, heading, cross, spec = self.LOOKS[3]
        door = self.door_from_facts(cx, cy, heading)
        nav = NM.CarryNav(kit, Places(), {'x': 0., 'y': 0., 'yaw': 0.}, [], 'through_door')
        nav.set_arena(door, [])
        nav.returning = True
        nav.pose_source = lambda: {'x': 0., 'y': 0., 'yaw': 0.}
        nav.others_source = lambda: []
        nav.pose = {'x': 0., 'y': 0., 'yaw': 0.}
        nav.phase, nav.tries, nav.seen_close = 'approach', 3, True
        nav.looks = [{'phase': 'at_door_4', 'rows': [0, 1], 'pose': dict(nav.pose), 'near': True, 'what': 'door'}]
        nav._next()
        return nav

    def test_three_tries_end_the_way_back_with_not_lined_up_as_recorded(self):
        nav = self.fourth_look(solo)
        self.assertEqual(nav.outcome, 'not_lined_up_after_3_tries')

    def test_five_tries_line_up_once_more(self):
        nav = self.fourth_look(kit_with_tries(5))
        self.assertIsNone(nav.outcome)
        self.assertEqual(nav.tries, 4)
        self.assertEqual(nav.steps[-1]['decision'], 'approach')
        # ... and the fifth fails only after the fifth
        again = self.fourth_look(kit_with_tries(4))
        self.assertIsNone(again.outcome)

    def test_the_crossing_tolerance_is_not_changed(self):
        # 0.10 m leaves (0.5 - 0.17) / 2 - 0.10 = 0.065 m beside the 0.17 m wide base at the door line; the gate's ceiling-camera heading error is 3.84 degrees at 90 percent, 5.41 at 99, 7.56 at most
        # (0.06-0.12 m at the 0.9 m standoff): a wider tolerance would pass poses that wedge. The tries are what changes.
        self.assertEqual((solo.CARRY_PASS_CROSS_M, solo.CARRY_PASS_HEADING_DEG, solo.CARRY_PASS_TRIES), (.10, 12., 3))

    def test_recorded_align_counts_say_where_the_tries_matter(self):
        self.assertEqual((sum(self.CARRY_ALIGNS.values()), sum(self.RETURN_ALIGNS.values())), (161, 66))
        self.assertLessEqual(max(self.CARRY_ALIGNS), 2)                    # no carry needed the third try: 3 -> 5 changes nothing for them
        self.assertEqual(max(self.RETURN_ALIGNS), 4)                       # the one return that needed a fourth failed with 3 allowed
        self.assertLessEqual(max(self.RETURN_ALIGNS), 5)

    def test_the_empty_robot_turns_20_percent_more_than_planned_in_the_scenario_body(self):
        # S30 r3 (commands.jsonl + eval-only.jsonl): 35 right pulses planned as 177.01 degrees turned 214; the unit is 5.07 degrees a pulse planned, 6.05 measured
        self.assertAlmostEqual(math.degrees(U['right']), 5.07, places=2)
        self.assertAlmostEqual(214. / 35, 6.1, delta=0.1)
        self.assertGreater(214. / 177.01, 1.19)


class DroppedLedger(unittest.TestCase):
    """S19 r2 dropped its box at 190.1 s on the stopping point 0.96 m in front of the door; it lay at (2.266, -1.127): 0.784 m in front of the door, 0.027 m off the axis, inside the corridor in front of the
    door whose camera points are thrown away. r3 chose the stopping point 0.9 m in front of the door (2.15, -1.10) 0.12 m from it and drove into it."""

    BOX = (2.266, -1.127)

    def approach(self, ledger=None, camera=False):
        nav, body = carry_nav((1.8, -1.1, 0.0))
        nav.seen_close, nav.swept = True, True
        nav.far_stops = len(NM.FAR_STOPS_M)
        if camera:
            nav.places.obstacles = {0: (2.258, -1.125, 0.)}
        if ledger is not None:
            nav.dropped_source = lambda: list(ledger)
        nav._approach()
        return nav

    def test_without_the_ledger_the_box_is_invisible_to_the_approach_as_recorded(self):
        for camera in (False, True):                          # the camera point of the box (if the camera saw it) is thrown away by in_corridor
            nav = self.approach(camera=camera)
            self.assertEqual((nav.phase, nav.steps[0]['standoff_m'], nav.steps[0]['stop_point']), ('approach', 0.9, [2.15, -1.1]))

    def test_with_the_ledger_the_stopping_point_beside_the_box_is_not_taken(self):
        nav = self.approach(ledger=[self.BOX])
        step = nav.steps[0]
        self.assertNotEqual(step['standoff_m'], 0.9)
        self.assertEqual(step['decision'], 'approach_blind')                # the 0.5 m stop behind the box, reached around it (0.6 m beyond its side)
        self.assertGreaterEqual(math.hypot(step['stop_point'][0] - self.BOX[0], step['stop_point'][1] - self.BOX[1]), 0.2)
        self.assertTrue(step['waypoints'])

    def test_a_box_on_the_far_side_of_the_door_is_not_an_obstacle_of_this_side(self):
        nav = self.approach(ledger=[(3.7, -1.1)])
        self.assertEqual((nav.phase, nav.steps[0]['standoff_m']), ('approach', 0.9))

    def test_the_ledger_helpers(self):
        shared = {}
        frame0 = (-0.2, -2.08, 0.1589)
        pose = {'x': 2.153, 'y': -1.115, 'yaw': -0.070}                # S19 r2 at the detection (192.4 s; summary at_s 190.1 + the run's origin 2.3 s)
        entry = PA.record_dropped(shared, 'r2', pose, 190.1, 'ceiling')
        self.assertAlmostEqual(entry['xy'][0], 2.266, delta=0.03)     # the box rested at (2.266, -1.127)
        self.assertAlmostEqual(entry['xy'][1], -1.127, delta=0.03)
        self.assertEqual(shared['dropped'], [entry])
        self.assertNotIn('placed', shared)                             # the place-aside ledger is untouched
        back = PA.dropped_in_list_frame(shared, frame0)
        arena = PA.from_frame(back[0], frame0)
        self.assertAlmostEqual(arena[0], entry['xy'][0], places=6)
        self.assertAlmostEqual(arena[1], entry['xy'][1], places=6)

    def test_clear_dropped_near_removes_only_the_box_that_was_picked(self):
        shared = {}
        a = PA.record_dropped(shared, 'r2', {'x': 2.14, 'y': -1.111, 'yaw': 0.0}, 190.1, 'ceiling')
        b = PA.record_dropped(shared, 'r1', {'x': 4.0, 'y': 0.5, 'yaw': 0.0}, 300.0, 'ceiling')
        self.assertEqual(PA.clear_dropped_near(shared, (3.5, -1.1)), [])          # 1.25 m from the first entry: not it
        gone = PA.clear_dropped_near(shared, (2.0, -1.0))
        self.assertEqual(gone, [a])
        self.assertEqual(shared['dropped'], [b])

    def test_after_the_dropper_picks_the_box_up_again_the_approach_is_free(self):
        shared = {}
        PA.record_dropped(shared, 'r2', {'x': 2.14, 'y': -1.111, 'yaw': 0.0}, 190.1, 'ceiling')
        blocked = self.approach(ledger=PA.dropped_in_list_frame(shared, (0., 0., 0.)))
        self.assertNotEqual(blocked.steps[0]['standoff_m'], 0.9)
        PA.clear_dropped_near(shared, (2.2, -1.12))
        free = self.approach(ledger=PA.dropped_in_list_frame(shared, (0., 0., 0.)))
        self.assertEqual((free.phase, free.steps[0]['standoff_m']), ('approach', 0.9))

    def test_the_picked_box_is_never_its_own_obstacle(self):
        nav, body = carry_nav((1.8, -1.1, 0.0))
        nav.picked = [2.2, -1.1]                                    # the carrier's own box (a recovered drop that this robot has lifted)
        nav.dropped_source = lambda: [self.BOX]
        nx, ny, obstacles = nav._door_side()
        self.assertFalse([q for q in obstacles if math.hypot(q[0] - self.BOX[0], q[1] - self.BOX[1]) < 1e-6])


class Switches(unittest.TestCase):
    def parse(self, *argv):
        p = argparse.ArgumentParser()
        p.add_argument('--overhead', action='store_true')
        p.add_argument('--multi-carry', action='store_true')
        exec_opt.add_arguments(p)
        return p, p.parse_args(list(argv))

    def test_default_off_and_not_in_the_recorded_settings(self):
        opts = exec_opt.from_args(*self.parse('--overhead', '--multi-carry', '--approach-visual'))
        for name in ('return_retry_fix', 'return_fail_retreat', 'arrival_check', 'dropped_ledger'):
            self.assertFalse(getattr(opts, name))
            self.assertNotIn(name, opts.settings())
        self.assertIsNone(opts.door_align_tries)
        self.assertNotIn('door_align_tries', opts.settings())
        self.assertIsNone(exec_opt.from_args(*self.parse('--overhead', '--multi-carry')))     # no switch at all: no options object, as before

    def test_on(self):
        opts = exec_opt.from_args(*self.parse('--overhead', '--multi-carry', '--end-retreat', '--door-lane-fix', '--return-retry-fix', '--return-fail-retreat', '--door-align-tries', '5',
                                              '--arrival-check', '--dropped-ledger'))
        self.assertEqual({k: v for k, v in opts.settings().items() if k in ('return_retry_fix', 'return_fail_retreat', 'door_align_tries', 'arrival_check', 'dropped_ledger')},
                         {'return_retry_fix': True, 'return_fail_retreat': True, 'door_align_tries': 5, 'arrival_check': True, 'dropped_ledger': True})

    def test_requirements(self):
        for argv in (('--overhead', '--multi-carry', '--return-fail-retreat'),                      # needs --end-retreat
                     ('--multi-carry', '--end-retreat', '--return-fail-retreat'),                   # needs --overhead
                     ('--dropped-ledger',), ('--overhead', '--dropped-ledger'),
                     ('--door-align-tries', '0')):
            p, a = self.parse(*argv)
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                exec_opt.from_args(p, a)


if __name__ == '__main__':
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == 'write-golden':
        GOLDEN.write_text(json.dumps(golden_results(), indent=1, sort_keys=True) + '\n')
        print('wrote', GOLDEN)
    else:
        unittest.main()
