"""--blind-grasp-check (DEFAULT off, 2026-11-21, 20261121-pilot1 TASK-FIX item 1): an empty hand that the held check read as held. No simulator, no LLM.

P2-PILOT-N03-K01-LOPEN-SHR r1 carried for 135 s (626-761 s) with finger force 0.0 N and the team log closed the carry as at_zone at 772.8 s; no box lay at sign11. The robot stood where it had to
(box point 0.126 m from the sign point, --arrival-check allows 0.60 m), so the position was right and the hand was empty. Its approach had ended `handover_near_clipped` and the face alignment
`quality_exhausted`; the held check backed off, saw no box on the floor ahead and read 'held' (band fill 0.026, the empty gripper's floor). The band fill cannot decide alone: 60 of the 353 recorded carries
that held the box read below 0.035 at the check frame (56 of 343). tests/data_pilot1/held_carries.json has the 358 recorded carries (7 result sets) with the executor's held record, the approach / alignment reasons
and the finger force of the carry: the rule (blind grasp AND band fill under 0.035) flags exactly the two carries with an empty hand that the check had passed and a blind grasp (P2GR S18 r1, the pilot
carry), and none of the 343 that held the box. It does NOT flag the five carries of the physics experiment dt050 (older executor a96e3af, 0.5 ms physics step, the grasp failed in every carry, alignment
`aligned_wide_face`): documented below as the limit of the rule.

Run:  python3 -B -m unittest discover -s tests -p 'test_blind_grasp_check.py' -v   (in the worktree root)"""
import sys
sys.dont_write_bytecode = True

import argparse
import inspect
import json
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_gatefail_fix as G  # noqa: E402  (the kinematic body and the fake place memory of the nav tests)
from harness import carry_nav_v1 as NM  # noqa: E402
from harness import exec_opt  # noqa: E402
from scripts import run_grasp_act_student as solo  # noqa: E402

REC = json.loads((HERE / 'data_pilot1' / 'held_carries.json').read_text())['rows']


def blind(row):
    """The runner's grasp_was_blind on a recorded alignment reason."""
    return solo.grasp_was_blind(types.SimpleNamespace(align_reason=row['align'], approach_reason=row['ap_first']))


def rule(row):
    """The nav's rule on the recorded check fill (one frame)."""
    return NM.blind_grasp_empty(blind(row), [] if row['fill'] is None else [row['fill']])[0]


class RecordedCarries(unittest.TestCase):
    def test_the_data_is_what_the_note_says(self):
        held = [r for r in REC if r['f_med'] >= 1.0]
        empty = [r for r in REC if r['f_med'] < 1.0]
        self.assertEqual((len(REC), len(held), len(empty)), (358, 343, 15))
        self.assertEqual(sum(1 for r in held if r['fill'] < solo.HELD_FILL_MIN), 56)                 # the band fill alone cannot decide
        self.assertEqual(sum(1 for r in empty if r['held']), 7)                                     # empty hands the check passed

    def test_the_rule_flags_the_two_blind_empty_carries_and_nothing_else(self):
        flagged = [(r['fam'], r['run'], r['rid'], r['trip']) for r in REC if rule(r)]
        self.assertEqual(sorted(flagged), [('gate-f067488', 'P2GR-N03-S18', 'r1', 1), ('pilot1', 'P2-PILOT-N03-K01-LOPEN-SHR-r2', 'r1', 2)])
        for r in REC:
            if rule(r):
                self.assertLess(r['f_med'], 1.0, r)                                                  # an empty hand
                self.assertTrue(r['held'], r)                                                        # which the check had read as held
        self.assertEqual(sum(1 for r in REC if rule(r) and r['f_med'] >= 1.0), 0)                  # no carry that held the box

    def test_the_recorded_blind_grasps_are_these_two_carries(self):
        self.assertEqual(sorted((r['run'], r['rid'], r['trip']) for r in REC if blind(r)),
                         [('P2-PILOT-N03-K01-LOPEN-SHR-r2', 'r1', 2), ('P2GR-N03-S18', 'r1', 1)])

    def test_limit_five_empty_hands_of_the_dt050_experiment_stay_read_as_held(self):
        left = [r for r in REC if r['f_med'] < 1.0 and r['held'] and not rule(r)]
        self.assertEqual(len(left), 5)
        self.assertEqual({r['fam'] for r in left}, {'exec-opt-fullruns'})
        self.assertEqual({r['align'] for r in left}, {'aligned_wide_face'})

    def test_the_recorded_pilot_numbers(self):
        r = next(x for x in REC if x['run'] == 'P2-PILOT-N03-K01-LOPEN-SHR-r2' and x['rid'] == 'r1' and x['trip'] == 2)
        self.assertEqual((r['ap_first'], r['align'], r['fill'], r['held'], r['f_med'], r['outcome']), ('handover_near_clipped', 'quality_exhausted', 0.026, True, 0.0, 'at_zone'))


class Pure(unittest.TestCase):
    def test_median_and_floor(self):
        self.assertEqual(NM.blind_grasp_empty(True, [0.026, 0.0, 0.8]), (True, 0.026))             # the median, not the best frame
        self.assertEqual(NM.blind_grasp_empty(True, [0.8, 0.9, 0.0]), (False, 0.8))
        self.assertEqual(NM.blind_grasp_empty(True, [0.0, 0.8])[1], 0.4)                            # even count: mean of the middle two
        self.assertEqual(NM.blind_grasp_empty(True, [0.035]), (False, 0.035))                       # the floor itself is not empty (HELD_FILL_MIN reads as held)

    def test_no_frames_or_an_aligned_grasp_never_say_empty(self):
        self.assertEqual(NM.blind_grasp_empty(True, []), (False, None))
        self.assertEqual(NM.blind_grasp_empty(False, [0.0] * 5), (False, 0.0))

    def test_the_floor_is_the_runners_held_fill_min(self):
        self.assertEqual(NM.HELD_BAND_MIN, solo.HELD_FILL_MIN)

    def test_grasp_was_blind(self):
        mk = lambda align, first: types.SimpleNamespace(align_reason=align, approach_reason=first)
        self.assertFalse(solo.grasp_was_blind(mk('aligned_wide_face', 'arrived')))
        self.assertFalse(solo.grasp_was_blind(mk('aligned_unverified_face', 'handover_near_clipped')))    # recovered and squared up
        self.assertTrue(solo.grasp_was_blind(mk('quality_exhausted', 'handover_near_clipped')))
        self.assertTrue(solo.grasp_was_blind(mk('alignment_budget', 'handover_near_no_blob')))
        self.assertTrue(solo.grasp_was_blind(mk(None, 'timeout')))
        self.assertTrue(solo.grasp_was_blind(mk(None, 'search_exhausted')))
        self.assertFalse(solo.grasp_was_blind(None))
        self.assertFalse(solo.grasp_was_blind(types.SimpleNamespace(reason='arrived')))              # no alignment stage at all (not approach_survey_v1)
        self.assertFalse(solo.grasp_was_blind(types.SimpleNamespace(align_reason=None, approach_reason=None)))   # the approach has not ended


def held_nav(fill, *, blind_grasp, switch=True, floor_box=False):
    """The real CarryNav in its held check: it backs off, looks (5 frames), reads the picture fill of every frame through held_fill_source. floor_box: the place memory sees a box on the floor ahead."""
    class Places(G.Places):
        def box_on_floor(self, *a, **k):
            return [(0.5, 0.0)] if floor_box else []
    nav = NM.CarryNav(solo, Places(), {'x': 1.6, 'y': -1.0, 'yaw': 0.0}, [], 'zone_sign12', held_kind='red')
    nav.set_arena(G.door_dict(), G.arena_walls())
    nav.set_destination(G.SIGN12)
    body = G.Body(1.6, -1.0, 0.0)
    nav.pose_source = body.pose
    nav.others_source = lambda: []
    nav.right_of_way_source = lambda: (1, {})
    nav.check_held = True
    nav.blind_grasp_check, nav.blind_grasp = switch, blind_grasp
    nav.held_fill_source = lambda jpeg: fill
    return nav, body


def run_until_decided(nav, body, limit=400):
    for _ in range(limit):
        row = nav.step(b'', {})
        if row is None or nav.held_result in ('held', 'not_held'):
            return
        body.move(row[0])
    raise AssertionError('no held answer (phase %s)' % nav.phase)


class HeldCheckOfTheNav(unittest.TestCase):
    def check(self, fill, **kw):
        nav, body = held_nav(fill, **kw)
        run_until_decided(nav, body)
        step = next(s for s in nav.steps if s['decision'] == 'held_check')
        return nav, step

    def test_the_pilot_carry_ends_box_not_held(self):
        nav, step = self.check(0.026, blind_grasp=True)
        self.assertEqual(nav.held_result, 'not_held')
        self.assertEqual(nav.outcome, 'box_not_held')
        self.assertTrue(nav.finished or nav.phase in ('lower', 'done'))
        self.assertEqual((step['box_left_on_floor'], step['blind_grasp'], step['blind_grasp_empty'], step['band_fill'], step['band_frames']), (False, True, True, 0.026, step['frames']))

    def test_a_blind_grasp_with_the_box_in_the_band_goes_on(self):
        nav, step = self.check(0.8, blind_grasp=True)
        self.assertEqual(nav.held_result, 'held')
        self.assertIsNone(nav.outcome)
        self.assertFalse(step['blind_grasp_empty'])

    def test_an_aligned_grasp_with_an_empty_band_goes_on(self):
        nav, step = self.check(0.0, blind_grasp=False)                 # 56 of 343 carries that held the box read like this
        self.assertEqual(nav.held_result, 'held')
        self.assertNotIn('blind_grasp', step)

    def test_a_box_on_the_floor_still_ends_not_held_without_the_new_fact(self):
        nav, step = self.check(0.8, blind_grasp=True, floor_box=True)
        self.assertEqual((nav.held_result, nav.outcome, step['box_left_on_floor'], step['blind_grasp_empty']), ('not_held', 'box_not_held', True, False))

    def test_switched_off_nothing_is_read_or_recorded(self):
        nav, step = self.check(0.026, blind_grasp=True, switch=False)
        self.assertEqual(nav.held_result, 'held')
        self.assertEqual(nav.held_fills, [])
        self.assertEqual(sorted(step), ['box_left_on_floor', 'decision', 'frames', 'frames_box_at_pick_point', 'frames_with_box'])      # the record of f067488, key for key
        self.assertNotIn('blind_grasp', step)
        self.assertNotIn('band_fill', step)


class WhatTheRestOfTheRunSees(unittest.TestCase):
    """box_not_held is the outcome the check already produced in 4 of the 6 recorded empty hands: the planner is not told `delivered`, no zone fact and no ledger entry follow."""

    def test_the_planner_report_does_not_say_the_box_was_set_down(self):
        import scripts.run_team_carry as TEAM
        for multi in (False, True):
            text = TEAM.carry_end_report('box_not_held', 'zone_sign11', multi_carry=multi)
            self.assertEqual(text, 'My carry has ended (box_not_held).')
            self.assertNotIn('set the box down', text)
        self.assertEqual(TEAM.carry_end_option_text('box_not_held'), 'continue my task')                 # the robot looks around and picks again
        self.assertIn('box_not_held', TEAM.CARRY_NOT_STOPPED_OUTCOMES)

    def test_the_zone_fact_and_the_ledger_entry_belong_to_at_zone_only(self):
        import scripts.run_team_carry as TEAM
        self.assertIn("if outcome == 'at_zone' and st['dest'] and st['dest'].startswith('zone_'):", inspect.getsource(TEAM._run_team))
        self.assertIn("if (place_aside or end_retreat) and outcome == 'at_zone':", inspect.getsource(solo))


class Switch(unittest.TestCase):
    def parsed(self, *argv):
        parser = argparse.ArgumentParser()
        parser.add_argument('--overhead', action='store_true')
        exec_opt.add_arguments(parser)
        return exec_opt.from_args(parser, parser.parse_args(list(argv)))

    def test_default_off_and_absent_from_the_settings(self):
        self.assertIsNone(self.parsed())
        self.assertFalse(exec_opt.Options().blind_grasp_check)
        self.assertNotIn('blind_grasp_check', exec_opt.Options().settings())

    def test_the_flag_sets_only_its_field(self):
        self.assertEqual(self.parsed('--blind-grasp-check').settings(), {'blind_grasp_check': True})

    def test_the_runner_reads_the_switch_and_hands_it_to_the_nav(self):
        source = inspect.getsource(solo)
        self.assertIn("blind_grasp_check = exec_options is not None and exec_options.blind_grasp_check", source)
        self.assertIn("carry_nav.blind_grasp_check, carry_nav.blind_grasp, carry_nav.held_fill_source = True, grasp_was_blind(approach), _box_fill", source)


if __name__ == '__main__':
    unittest.main()
