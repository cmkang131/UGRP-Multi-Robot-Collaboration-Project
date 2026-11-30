"""--park-door-clear (DEFAULT off, 2026-11-21, 20261121-pilot1 TASK-FIX2 item 3): a parked robot inside the door band retreats, in either room. No simulator, no LLM, no network.

Recorded (P2-PILOT-N03-K01-LOPEN-SHR-r3, scene P2R_N03_S02, a58dad1, door (3.05, -1.1), the box room west of the divider):
  r3 stood at (2.22, -0.79), 0.886 m from the door centre, from 640 s (the end of a look-explore move) and was parked there at 685.4 s (`empty_asks`, after four decisions 643.1-685.3 s).
  r1 delivered to sign13 at 693.9 s and tried to come back: robot_beyond_door_wait 45 times per try, free_beyond_m 0.23, three ways back each ended `something_stands_beyond_the_door`; r1 waited in front
  of the door ((3.96, -1.10), the last ~400 s) and ended at 1,271.2 s, when the cell ended. 577 s of blocked way back. --park-retreat did nothing for r3: it retreats only after at_zone in the destination room
  (park_choice), and a robot parked at the pick point (state['parked'] point 'pick', its look-around list waiting) never reaches that code; _build_retreat_nav also needs a carry_nav (none at the pick stage).
The motion code cannot run without the simulator; its new decisions are the pure functions (in_door_band, park_choice, choose_retreat / RetreatNav with back_m 0) and the team-side hooks, tested here.

Run:  python3 -B -m unittest discover -s tests -p 'test_park_door_clear.py' -v   (in the worktree root)"""
import sys
sys.dont_write_bytecode = True

import argparse
import importlib.util
import inspect
import itertools
import math
import random
import subprocess
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_empty_park as EP  # noqa: E402
import test_gatefail_fix as G  # noqa: E402
import test_order_reveal as R  # noqa: E402
import scripts.run_team_carry as TEAM  # noqa: E402
from harness import exec_opt  # noqa: E402
from harness import place_aside_v1 as PA  # noqa: E402
from scripts import run_grasp_act_student as solo  # noqa: E402

DOOR = (3.05, -1.1)
R3_PARKED = (2.22, -0.79)                    # L-open shared r3 from 640 s (the box room side of the door)
R1_WAITING = (3.96, -1.10)                   # r1 in front of the door on the destination side, the last ~400 s
FREE_BEYOND_RECORDED = 0.23                  # the recorded `free_beyond_m` of r1's three failed ways back


def r1_beyond_door_with(robot):
    """The real CarryNav of the way back (through_door, the destination side) asked how far beyond the door the straight way is free, with one other robot measured at `robot`."""
    nav, _ = G.carry_nav((R1_WAITING[0], R1_WAITING[1], math.pi), goal='through_door', returning=True, others=[robot])
    return nav._beyond_door()


class RecordedBlock(unittest.TestCase):
    def test_r3_stood_inside_the_door_band_0_886_m_from_the_door(self):
        self.assertAlmostEqual(math.hypot(R3_PARKED[0] - DOOR[0], R3_PARKED[1] - DOOR[1]), 0.886, places=3)
        self.assertTrue(PA.in_door_band(R3_PARKED, DOOR))
        self.assertTrue(PA.in_door_band(R1_WAITING, DOOR))                      # r1 waiting on the other side is in the band too (it is not a parked robot: the rule is for parks)

    def test_the_recorded_free_way_beyond_the_door_was_0_23_m(self):
        self.assertAlmostEqual(r1_beyond_door_with(R3_PARKED), FREE_BEYOND_RECORDED, places=2)       # below BEYOND_MIN_M 0.35: robot_beyond_door_wait, then something_stands_beyond_the_door
        self.assertLess(FREE_BEYOND_RECORDED, 0.35)

    def test_band_edges(self):
        self.assertTrue(PA.in_door_band((DOOR[0] - 1.99, DOOR[1]), DOOR))
        self.assertFalse(PA.in_door_band((DOOR[0] - 2.0, DOOR[1]), DOOR))
        self.assertFalse(PA.in_door_band((DOOR[0] - 2.5, DOOR[1] + 1.0), DOOR))
        self.assertFalse(PA.in_door_band(R3_PARKED, None))
        self.assertLess(PA.PARK_DOOR_BAND_M, PA.RETREAT_DOOR_M)                 # the parking point (2.3 m) is outside the band (2.0 m): no retreat again


class TheRetreatInTheBoxRoom(unittest.TestCase):
    """r3's retreat with no back-off and no located sign: the pose, the arena walls and the door are the recorded ones; the other robots are r1 at the door and r2 (illustrative)."""

    def plan(self, yaw, others=(), boxes=()):
        return PA.choose_retreat({'x': R3_PARKED[0], 'y': R3_PARKED[1], 'yaw': yaw}, [], DOOR, G.arena_walls(), robots=list(others), boxes=list(boxes), back_m=0., need_signs=False)

    def test_a_parking_point_outside_the_band_for_any_heading(self):
        for yaw in (0., math.pi / 2, math.pi, -math.pi / 2, 2.3):
            plan = self.plan(yaw, others=[R1_WAITING])
            self.assertTrue(plan['ok'], (yaw, plan))
            self.assertEqual(plan['back_m'], 0.)
            x, y = plan['target']
            self.assertGreaterEqual(math.hypot(x - DOOR[0], y - DOOR[1]), PA.RETREAT_DOOR_M)
            self.assertLess(x, DOOR[0] - 0.4)                                    # still in the box room (west of the divider)

    def test_with_the_defaults_it_is_the_old_function_a_robot_without_a_back_off_room_or_a_sign_is_refused(self):
        self.assertEqual(PA.choose_retreat({'x': 2.22, 'y': -0.79, 'yaw': 0.}, [], DOOR, G.arena_walls()), {'ok': False, 'why': 'no_sign_known'})
        wall_behind = G.arena_walls() + [(2.22 - 0.2, -0.79 + 0.0)]
        plan = PA.choose_retreat({'x': 2.22, 'y': -0.79, 'yaw': 0.}, [((5.655, -1.063), (0., 1.), (-1., 0.))], DOOR, wall_behind, back_m=0.45)
        self.assertEqual(plan, {'ok': False, 'why': 'no_room_behind'})

    def test_the_real_retreat_nav_drives_out_of_the_band_and_ends_retreated(self):
        for yaw in (0., math.pi):
            body = G.Body(R3_PARKED[0], R3_PARKED[1], yaw)
            nav = PA.RetreatNav(solo, body.pose(), [], DOOR, G.arena_walls(), pose_source=body.pose, others_source=lambda: [R1_WAITING], boxes_source=lambda: [], back_m=0., need_signs=False)
            rows = G.run_nav(nav, body)
            self.assertEqual(nav.outcome, 'retreated', yaw)
            self.assertFalse(PA.in_door_band((body.x, body.y), DOOR), (yaw, body.x, body.y))
            self.assertFalse(any(seg['kind'] == 'back' for seg in solo.carry_rows(','.join(['pause:0.8']))[1]))       # (rows below carry no back segment at all)
            wheels = [w for w, _s, _l in rows]
            self.assertNotIn((-0.35,) * 4, [tuple(round(v, 2) for v in w) for w in wheels[:10]])                   # the first rows are not a back-off

    def test_r1s_way_back_is_free_once_r3_stands_at_the_parking_point(self):
        for yaw in (0., math.pi):
            target = self.plan(yaw, others=[R1_WAITING])['target']
            free = r1_beyond_door_with(target)
            self.assertTrue(free is None or free >= 0.35, (yaw, target, free))               # BEYOND_MIN_M: no more robot_beyond_door_wait

    def test_the_boxes_of_the_last_look_around_are_kept_clear(self):
        plan = self.plan(0., others=[R1_WAITING])
        near_target = (plan['target'][0] + 0.1, plan['target'][1])
        moved = self.plan(0., others=[R1_WAITING], boxes=[near_target])
        self.assertTrue(moved['ok'])
        self.assertGreaterEqual(math.hypot(moved['target'][0] - near_target[0], moved['target'][1] - near_target[1]), PA.RETREAT_BOX_M)


def old_place_aside():
    """The place_aside_v1 module of a58dad1, to compare the unchanged calls. None when git or the object is not available (a shallow clone, an exported tree): the comparison test then skips."""
    try:
        source = subprocess.run(['git', 'show', 'a58dad1:harness/place_aside_v1.py'], cwd=HERE.parent, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    spec = importlib.util.spec_from_loader('place_aside_a58dad1', loader=None)
    module = importlib.util.module_from_spec(spec)
    exec(compile(source, 'place_aside_v1.py@a58dad1', 'exec'), module.__dict__)
    return module


class SwitchedOff(unittest.TestCase):
    def test_choose_retreat_and_retreat_nav_are_those_of_a58dad1_for_random_calls(self):
        old = old_place_aside()
        if old is None:
            self.skipTest('git object a58dad1 not available')
        rnd = random.Random(5)
        walls = G.arena_walls()
        signs = [((5.655, -1.063), (0., 1.), (-1., 0.)), ((5.655, -2.622), (0., 1.), (-1., 0.))]
        n_ok = 0
        for _ in range(20):
            pose = {'x': rnd.uniform(3.3, 5.6), 'y': rnd.uniform(-3.2, 1.0), 'yaw': rnd.uniform(-3.1, 3.1)}
            robots = [(rnd.uniform(-1, 5.8), rnd.uniform(-3.4, 1.3)) for _ in range(rnd.randint(0, 2))]
            boxes = [(rnd.uniform(3.3, 5.8), rnd.uniform(-3.4, 1.3)) for _ in range(rnd.randint(0, 3))]
            new_plan = PA.choose_retreat(pose, signs, DOOR, walls, robots, boxes)
            self.assertEqual(new_plan, old.choose_retreat(pose, signs, DOOR, walls, robots, boxes))
            n_ok += bool(new_plan['ok'])
            if new_plan['ok']:
                a_body, b_body = G.Body(pose['x'], pose['y'], pose['yaw']), G.Body(pose['x'], pose['y'], pose['yaw'])
                a = PA.RetreatNav(solo, a_body.pose(), signs, DOOR, walls, pose_source=a_body.pose, others_source=lambda r=robots: list(r), boxes_source=lambda b=boxes: list(b))
                b = old.RetreatNav(solo, b_body.pose(), signs, DOOR, walls, pose_source=b_body.pose, others_source=lambda r=robots: list(r), boxes_source=lambda b=boxes: list(b))
                self.assertEqual(G.run_nav(a, a_body), G.run_nav(b, b_body))
                self.assertEqual(a.record(), b.record())
        self.assertGreater(n_ok, 4)                       # the comparison is not vacuous

    def test_park_choice_is_the_old_condition_without_in_band(self):
        for choice, enabled, done, outcome, passed, miss in itertools.product(('park', 'back', 'wait', None), (False, True), (False, True),
                                                                           (None, 'at_zone', 'put_down', 'not_at_zone', 'box_not_held'), (False, True), (False, True)):
            expected = ('wait', bool(enabled and not done and solo.finished_in_zone_room(outcome, passed, miss))) if choice == 'park' else (choice, False)
            self.assertEqual(solo.park_choice(choice, enabled, done, outcome, passed, miss), expected)
            self.assertEqual(solo.park_choice(choice, enabled, done, outcome, passed, miss, False), expected)

    def test_in_band_starts_the_retreat_whatever_the_outcome_and_room(self):
        for outcome, passed in itertools.product((None, 'at_zone', 'put_down', 'not_at_zone', 'box_not_held'), (False, True)):
            self.assertEqual(solo.park_choice('park', True, False, outcome, passed, False, True), ('wait', True))
            self.assertEqual(solo.park_choice('park', True, True, outcome, passed, False, True), ('wait', False))      # once per park
            self.assertEqual(solo.park_choice('park', False, False, outcome, passed, False, True), ('wait', False))    # --park-retreat off: nothing
            self.assertEqual(solo.park_choice('wait', True, False, outcome, passed, False, True), ('wait', False))     # only a park starts it


class TeamSide(unittest.TestCase):
    def build(self, **kw):
        choose_box, state, reveal, brain, clock = EP.build(empty_park=True)
        return choose_box, state, reveal, brain, clock

    def hooks(self, park_door_clear):
        clock = [0.]
        brain = EP.Brain()
        scene = R.p2r_scene(t_reveal=204.8, recipient='r3', leader='r2')
        reveal = TEAM.OrderReveal(scene, 'recipient')
        reveal.fire(brain, EP.T_REVEAL)
        choose_box, _d, _g, state = TEAM.hooks('r3', brain, lambda: clock[0], [], multi_carry=True, llm_moves=True, reveal=reveal, empty_park=True, **({'park_door_clear': True} if park_door_clear else {}))
        return choose_box, state, reveal, brain, clock

    def test_off_there_is_no_hook_for_the_motion_code(self):
        _, state, *_ = self.hooks(False)
        self.assertNotIn('park_pick_fn', state)
        self.assertFalse(inspect.signature(TEAM.hooks).parameters['park_door_clear'].default)

    def test_a_pick_park_is_offered_to_the_motion_code_once_until_it_is_woken(self):
        choose_box, state, reveal, brain, clock = self.hooks(True)
        pick, done = state['park_pick_fn'], state['park_pick_done_fn']
        self.assertIsNone(pick())                                                # not parked
        EP.exhaust(choose_box, clock, state)
        clock[0] = 576.0
        self.assertEqual(choose_box([]), 'wait')
        self.assertEqual(pick(), {'t': 576.0, 'point': 'pick', 'because': 'empty_asks'})      # parked at the pick point: the motion code is asked to retreat
        self.assertIsNotNone(pick())                                              # until it says it has handled it
        done('retreated')
        self.assertIsNone(pick())
        self.assertEqual(state['parked']['retreat'], 'retreated')
        clock[0] = EP.LEADER_LINE_READABLE + 1.0                                  # news: woken (parked cleared) ...
        choose_box([])
        self.assertIsNone(state['parked'])
        self.assertIsNone(pick())
        done('retreated')                                                        # (a late call after the wake-up changes nothing)

    def test_after_a_retreat_that_moved_the_robot_the_planner_is_told_the_new_list(self):
        """The motion code looks around again from the parking point: the entries (distance, bearing) are new, so the list the planner holds is stale and must be told again once it is woken."""
        entries = [R.V39.entry('red', 1., 0.)]
        for outcome, relisted in (('retreated', True), ('not_retreated', True), ('no_retreat', False), ('retreat_blocked', False), ('stays', False)):
            choose_box, state, reveal, brain, clock = self.hooks(True)
            clock[0] = 300.0
            self.assertEqual(choose_box(entries), 'wait')                       # the pick question: the list is told once
            told_lists = lambda: [f for _r, f in brain.told if 'seen_boxes' in f]
            self.assertEqual(len(told_lists()), 1)
            state['parked'] = {'t': 300.0, 'point': 'pick'}                     # the planner chose finish after the reveal
            state['park_pick_done_fn'](outcome)
            self.assertEqual(state['listed'], not relisted, outcome)
            state['parked'] = None                                              # woken
            clock[0] = 400.0
            choose_box(entries)
            self.assertEqual(len(told_lists()), 2 if relisted else 1, outcome)
        self.assertFalse(any('looking around again' in f.get('progress', '') for _r, f in brain.told))      # 'stays' (the last case) tells nothing new

    def test_the_record_of_the_reveal_is_the_same_with_and_without_the_switch(self):
        runs = []
        for on in (False, True):
            choose_box, state, reveal, brain, clock = self.hooks(on)
            EP.exhaust(choose_box, clock, state)
            clock[0] = 576.0
            choose_box([])
            runs.append((reveal.finish_record(), [d[:2] + (d[2],) for d in brain.decisions], dict(state['parked'])))
        self.assertEqual(runs[0][0], runs[1][0])
        self.assertEqual(runs[0][1], runs[1][1])
        self.assertEqual(runs[0][2], runs[1][2])

    def test_the_team_runner_hands_the_hook_to_the_motion_code_only_with_the_switch(self):
        source = inspect.getsource(TEAM._run_team)
        self.assertIn("if 'park_pick_fn' in states[rid]:\n            extra.update(park_pick=states[rid]['park_pick_fn'], park_pick_done=states[rid]['park_pick_done_fn'])", source)
        self.assertIn("**({'park_door_clear': True} if getattr(kw.get('exec_options'), 'park_door_clear', False) else {})", source)


class RunnerSide(unittest.TestCase):
    def test_the_motion_code_starts_the_pick_park_retreat_only_with_the_switch_and_the_hook(self):
        source = inspect.getsource(solo)
        self.assertIn("if (park_door_clear and park_pick is not None and not (speaking or awaiting_next) and return_nav is None", source)
        self.assertIn("and sequence.skill == 'grasp' and park_pick() is not None):", source)
        self.assertIn("if ret_value is None and retreating and parking_retreat and pick_park:", source)
        self.assertIn("look_now = return_nav.outcome in ('retreated', 'not_retreated')", source)
        self.assertIn("if park_door_clear and choice == 'park' and not park_retreated and not park_band_checked:", source)
        self.assertIn("park_band_checked = _in_band is not None", source)                         # once per park; a pose that is not known now asks again
        self.assertIn("_pk_status, _pk = ('wait', None) if tick % 10 else _build_pick_park_nav()", source)     # the pick park: a stale pose is asked again, not marked `stays` for good
        self.assertIn("if park_door_clear:\n                        park_retreated = False", source)
        self.assertIn("_pr = _build_retreat_nav(door_clear=park_door_clear)", source)
        self.assertFalse(inspect.signature(solo.run_steps).parameters['park_pick'].default)

    def test_a_pick_park_that_does_not_move_does_not_restart_the_look_around(self):
        source = inspect.getsource(solo)
        self.assertIn("look_now = return_nav.outcome in ('retreated', 'not_retreated')", source)      # 'no_retreat' / 'retreat_blocked': it stays and keeps its list
        self.assertNotIn("elif ret_value is None and retreating and parking_retreat and pick_park", source)


class Switch(unittest.TestCase):
    def parsed(self, *argv):
        parser = argparse.ArgumentParser()
        parser.add_argument('--overhead', action='store_true')
        parser.add_argument('--multi-carry', action='store_true')
        parser.add_argument('--order-reveal')
        exec_opt.add_arguments(parser)
        return exec_opt.from_args(parser, parser.parse_args(list(argv)))

    def test_default_off_and_absent_from_the_settings(self):
        self.assertIsNone(self.parsed())
        self.assertFalse(exec_opt.Options().park_door_clear)
        self.assertNotIn('park_door_clear', exec_opt.Options().settings())

    def test_the_flag_needs_park_retreat_and_an_order_reveal(self):
        base = ('--park-retreat', '--end-retreat', '--overhead', '--multi-carry', '--order-reveal', 'all')
        self.assertEqual(self.parsed('--park-door-clear', *base).settings(), {'park_door_clear': True, 'park_retreat': True, 'end_retreat': True})
        for argv in (('--park-door-clear',), ('--park-door-clear', '--end-retreat', '--overhead', '--multi-carry', '--order-reveal', 'all'),
                     ('--park-door-clear', '--park-retreat', '--end-retreat', '--overhead', '--multi-carry')):
            with self.assertRaises(SystemExit), mock.patch('sys.stderr'):
                self.parsed(*argv)


if __name__ == '__main__':
    unittest.main()
