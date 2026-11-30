"""--regrasp-continue (DEFAULT off, 2026-11-21, 20261121-pilot1 follow-up): a robot whose tries for a box are used up is not ended. No simulator, no LLM, no network.

Recorded (P2-PILOT-N03-K01, scene P2R_N03_S02, `--regrasp-max 1`, f067488): the executor ended three robots at the empty-gripper check because the budget of the trip was used up
  L-open shared  r2  96.3 s   lift failed at 53.6 s and 96.2 s (box:1 both times)        -> 1,403.7 robot-seconds of the run end
  L-open shared  r1  1,082 s  trip 3: grasp failed at 951.0 s and 1,081.9 s (box:0 both)   -> 418.0 s
  L-star local   r2  96.3 s   lift failed at 53.6 s and 96.2 s                             -> 720.1 s
  (2,541.8 robot-seconds). The end is the executor's, not a `finish`: the robot cannot be woken and is not in reveal.finish.
  The false at_zone of L-open shared r1 (trip 2, first failure at 493.6 s, second pick box:0 again, a blind grasp read as held at 659.0 s): with --blind-grasp-check the carry ends box_not_held at 659.0 s, and
  with the budget used up the old rule ends the robot there; this file shows that with --regrasp-continue it goes back to the pick decision instead (the false at_zone does not turn into a lost robot).
The arena positions of the boxes below are illustrative (the summaries keep only list-frame entries); the counts, the budget (1) and the order of events are the recorded ones.

Run:  python3 -B -m unittest discover -s tests -p 'test_regrasp_continue.py' -v   (in the worktree root)"""
import sys
sys.dont_write_bytecode = True

import argparse
import inspect
import itertools
import math
import random
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_blind_grasp_check as B  # noqa: E402
import test_order_reveal as R  # noqa: E402
import scripts.run_team_carry as TEAM  # noqa: E402
from harness import exec_opt  # noqa: E402
from scripts import run_grasp_act_student as solo  # noqa: E402

RED_BOX = ('red', (1.69, 0.11))              # the box r1 went for twice in trip 2 (illustrative position)
BLUE_BOX = ('cyan', (0.05, 0.27))            # r2's blue box of the first carry (cyan_1 start position)


class Ledger(unittest.TestCase):
    def test_the_recorded_pilot_sequence_with_the_budget_of_one(self):
        f = solo.FailedBoxes(1)
        first = f.fail(RED_BOX)                        # 493.6 s: the box lay on the floor ahead
        self.assertEqual((first['action'], first['count']), ('retry', 1))      # the same try as without the switch
        second = f.fail(RED_BOX)                       # 659.0 s: the blind grasp (--blind-grasp-check) read as not held
        self.assertEqual((second['action'], second['count']), ('leave_out', 2))
        self.assertTrue(f.left_out(*RED_BOX))
        self.assertNotEqual(second['action'], 'end')   # the old rule ends the robot here

    def test_the_old_rule_ended_the_robot_at_that_second_failure(self):
        regrasps, regrasp_base, regrasp_max = [{'at_s': 493.7}], 0, 1                 # the recorded state of r1 in trip 2 at 659.0 s
        self.assertTrue(len(regrasps) - regrasp_base >= regrasp_max)                  # `break`: this robot ends here
        self.assertIn("elif len(regrasps) - regrasp_base >= regrasp_max:\n                        break", inspect.getsource(solo))

    def test_three_failures_of_one_box_are_never_answered_with_a_third_try(self):
        f = solo.FailedBoxes(1)
        self.assertEqual([f.fail(BLUE_BOX)['action'] for _ in range(3)], ['retry', 'leave_out', 'end'])      # a left-out box that is picked again (the exclusion did not work): bounded, ends as before

    def test_another_box_has_its_own_count(self):
        f = solo.FailedBoxes(1)
        self.assertEqual(f.fail(RED_BOX)['action'], 'retry')
        self.assertEqual(f.fail(BLUE_BOX)['action'], 'retry')                         # another box after a failure: a fresh try
        self.assertEqual(f.fail(RED_BOX)['action'], 'leave_out')
        self.assertEqual(f.fail(BLUE_BOX)['action'], 'leave_out')
        self.assertEqual([b['left_out'] for b in f.record()], [True, True])

    def test_alternating_boxes_end_in_an_empty_list_not_in_a_loop(self):
        f = solo.FailedBoxes(1)
        actions = [f.fail(box)['action'] for box in itertools.islice(itertools.cycle([RED_BOX, BLUE_BOX]), 4)]
        self.assertEqual(actions, ['retry', 'retry', 'leave_out', 'leave_out'])
        self.assertEqual(f.keep([{'kind': 'red', 'x': 0., 'y': 0.}], (RED_BOX[1][0], RED_BOX[1][1], 0.)), [])                       # the list the planner gets is empty: its empty-list path (EMPTY_ASKS, --empty-park)

    def test_a_larger_budget(self):
        f = solo.FailedBoxes(2)
        self.assertEqual([f.fail(RED_BOX)['action'] for _ in range(3)], ['retry', 'retry', 'leave_out'])

    def test_a_failure_that_cannot_be_put_on_a_box_keeps_the_old_end(self):
        f = solo.FailedBoxes(1)
        self.assertEqual([f.fail(None)['action'] for _ in range(2)], ['retry', 'end'])            # no list entry, no list frame: the old budget

    def test_a_started_carry_clears_the_count_and_the_unidentified_ones(self):
        f = solo.FailedBoxes(1)
        f.fail(RED_BOX)
        f.fail(None)
        f.held(RED_BOX)
        self.assertEqual((f.boxes, f.unknown), ([], 0))
        self.assertEqual(f.fail(RED_BOX)['action'], 'retry')                          # only consecutive failures count
        f.fail(RED_BOX)
        f.held(RED_BOX)
        self.assertTrue(f.left_out(*RED_BOX))                                         # a box that is left out stays left out

    def test_identity_is_colour_and_a_radius_of_30_cm(self):
        f = solo.FailedBoxes(1)
        f.fail(('red', (2.0, 1.0)))
        self.assertEqual(f.fail(('red', (2.25, 1.0)))['action'], 'leave_out')         # 0.25 m: the same box (its estimate moved)
        g = solo.FailedBoxes(1)
        g.fail(('red', (2.0, 1.0)))
        self.assertEqual(g.fail(('red', (2.4, 1.0)))['action'], 'retry')              # 0.40 m: another box
        self.assertEqual(g.fail(('cyan', (2.0, 1.0)))['action'], 'retry')             # same place, other colour: another box

    def test_the_list_is_cut_in_the_arena_frame(self):
        f = solo.FailedBoxes(1)
        f.fail(('red', (3.0, 1.0)))
        f.fail(('red', (3.0, 1.0)))
        frame0 = (2.0, 0.5, math.pi / 2)                       # list frame: x of the list = +y of the arena, y of the list = -x
        # the left-out box (arena 3.0, 1.0) is the list point (0.5, -1.0); a red box at the list point (0.5, 1.0) is arena (1.0, 1.0)
        entries = [{'kind': 'red', 'x': 0.5, 'y': -1.0}, {'kind': 'red', 'x': 0.5, 'y': 1.0}, {'kind': 'cyan', 'x': 0.5, 'y': -1.0}]
        self.assertEqual(f.keep(entries, frame0), [1, 2])
        self.assertEqual(f.keep(entries, None), [0, 1, 2])                            # nothing can be told apart without a frame: nothing is left out
        x, y = solo.list_to_arena((0.5, -1.0), frame0)
        self.assertAlmostEqual(x, 3.0)
        self.assertAlmostEqual(y, 1.0)

    def test_nothing_is_left_out_before_the_budget_is_used_up(self):
        f = solo.FailedBoxes(1)
        f.fail(RED_BOX)
        self.assertEqual(f.keep([{'kind': 'red', 'x': 0., 'y': 0.}], (RED_BOX[1][0], RED_BOX[1][1], 0.)), [0])

    def test_random_failure_sequences_are_bounded(self):
        rnd = random.Random(7)
        for _ in range(200):
            f = solo.FailedBoxes(rnd.choice([1, 2]))
            boxes = [('red', (rnd.uniform(0, 5), rnd.uniform(0, 3))) for _ in range(4)] + [None]
            ended = False
            for _ in range(60):
                if f.fail(rnd.choice(boxes))['action'] == 'end':
                    ended = True
                    break
            self.assertTrue(ended)          # at most 4 boxes x (retries + 1) + retries failures are absorbed (14 for a budget of 2): the 60th failure is long after the end


class WithTheBlindGraspCheck(unittest.TestCase):
    """The false at_zone of the pilot, with both switches: the carry ends box_not_held, the budget is used up, and the robot is NOT ended."""

    def test_the_pilot_carry_with_both_switches(self):
        nav, step = B.HeldCheckOfTheNav().check(0.026, blind_grasp=True)             # approach handover_near_clipped, alignment quality_exhausted, band fill 0.026
        self.assertEqual((nav.held_result, nav.outcome), ('not_held', 'box_not_held'))   # never at_zone: no delivered report, no zone fact, no ledger entry (tests/test_blind_grasp_check.py)
        ledger = solo.FailedBoxes(1)                                                    # --regrasp-max 1: the first failure of this box was at 493.6 s
        self.assertEqual(ledger.fail(RED_BOX)['action'], 'retry')
        decision = ledger.fail(RED_BOX)                                                 # the held check of 659.0 s
        self.assertEqual(decision['action'], 'leave_out')                               # not 'end': the robot goes back to the pick decision
        regrasps, regrasp_base, regrasp_max = [{'at_s': 493.7}], 0, 1
        old_rule_ends = len(regrasps) - regrasp_base >= regrasp_max
        self.assertTrue(old_rule_ends)                                                  # the same state ends the robot without the switch
        self.assertFalse(decision['action'] == 'end')

    def test_the_left_out_box_is_not_offered_again_and_a_clean_list_is_untouched(self):
        ledger = solo.FailedBoxes(1)
        ledger.fail(RED_BOX)
        ledger.fail(RED_BOX)
        near = {'kind': 'red', 'x': 0., 'y': 0.}
        other = {'kind': 'red', 'x': 3.0, 'y': 0.}
        frame0 = (RED_BOX[1][0], RED_BOX[1][1], 0.)
        self.assertEqual(ledger.keep([near, other], frame0), [1])


class TeamRunner(unittest.TestCase):
    """The team runner hands the switch to the motion code only for a planner that can decide again; a reference plan keeps the old end."""

    def passed(self, brain, **kw):
        seen = {}

        def probe(run_kw):
            seen.update(present='regrasp_continue' in run_kw, value=run_kw.get('regrasp_continue'))
            for _ in range(3):
                yield
        R.run_scripted(TEAM, R.p2r_scene(t_reveal=2.05), brain, {r: probe for r in ('r1', 'r2', 'r3')}, multi_carry=True, overhead=True, **kw)
        return seen

    def test_a_planner_that_can_decide_gets_it(self):
        seen = self.passed(R.FinishBrain(), exec_options=exec_opt.Options(regrasp_continue=True))
        self.assertEqual((seen['present'], seen['value']), (True, True))

    def test_without_the_switch_nothing_is_passed(self):
        self.assertFalse(self.passed(R.FinishBrain())['present'])
        self.assertFalse(self.passed(R.FinishBrain(), exec_options=exec_opt.Options(end_retreat=True))['present'])

    def test_a_reference_plan_keeps_the_old_end(self):
        plan = TEAM.MultiFixedPlan({'r1': [('red', 'sign11')], 'r2': [('blue', 'sign12')], 'r3': [('red', 'sign13')]}, ['r1', 'r2', 'r3'])
        self.assertFalse(getattr(plan, 'sends_messages', True))
        self.assertFalse(self.passed(plan, exec_options=exec_opt.Options(regrasp_continue=True))['present'])


class Switch(unittest.TestCase):
    def parser(self, regrasp_max=None):
        parser = argparse.ArgumentParser()
        parser.add_argument('--overhead', action='store_true')
        parser.add_argument('--multi-carry', action='store_true')
        if regrasp_max is not None:
            parser.add_argument('--regrasp-max', type=int, default=regrasp_max)
        exec_opt.add_arguments(parser)
        return parser

    def parsed(self, *argv, regrasp_max=None):
        parser = self.parser(regrasp_max)
        return exec_opt.from_args(parser, parser.parse_args(list(argv)))

    def test_default_off_and_absent_from_the_settings(self):
        self.assertIsNone(self.parsed())
        self.assertFalse(exec_opt.Options().regrasp_continue)
        self.assertNotIn('regrasp_continue', exec_opt.Options().settings())

    def test_the_flag_needs_the_ceiling_multi_carry_and_a_regrasp_budget(self):
        self.assertEqual(self.parsed('--regrasp-continue', '--overhead', '--multi-carry', regrasp_max=1).settings(), {'regrasp_continue': True})
        for argv, rm in ((('--regrasp-continue',), 1), (('--regrasp-continue', '--overhead'), 1), (('--regrasp-continue', '--overhead', '--multi-carry'), 0)):
            with self.assertRaises(SystemExit), mock.patch('sys.stderr'):
                self.parsed(*argv, regrasp_max=rm)

    def test_the_runner_uses_it(self):
        source = inspect.getsource(solo)
        self.assertIn("failed_boxes = FailedBoxes(regrasp_max) if (regrasp_continue and multi_carry and regrasp_max) else None", source)
        self.assertIn("_step = failed_boxes.fail(_picked_box_arena())", source)
        self.assertIn("_stay = set(failed_boxes.keep(entries, oh.get('frame0')))", source)
        self.assertIn("extra['regrasp_continue'] = True", inspect.getsource(TEAM._run_team))


if __name__ == '__main__':
    unittest.main()
