"""--skip-delivered (DEFAULT off, 2026-11-21, 20261121-pilot1 TASK-FIX2 item 1): a box the team ledger says was set down at a sign is not in the robot's own list. No simulator, no LLM, no network.

Recorded (P2-PILOT-N03-K01-P-SHR-r3, scene P2R_N03_S02, a58dad1):
  r2 delivered the blue box (cyan_2) to sign11 at 162.6 s: summary place_ledger sign11, box_arena (5.633, -1.108), source ceiling.
  r3 dropped its blue box (cyan_1) in the destination room at 260.1 s (summary dropped_ledger (3.807, -1.136)), looked around there, and its list held "one blue box, in the box room, 2.1 m away, 11 degrees
  left" (272.2 s prompt): the delivered cyan_2. regrasp_continue.boxes records the list entry r3 went for in the arena frame: cyan (5.734, -1.072), 0.107 m from the ledger entry. It grasped it at 409 s
  (finger force 5.3 N), carried it out of the zone and set it down at (5.03, -1.04) (not_at_zone, 540.6 s): r2's delivery was gone.
Where the list is made: scripts/run_team_carry.py hooks.choose_box writes `'room': 'box room'` for every entry (and box_where "in the box room, ..."), whichever room the robot stands in; the executor's _own_view
only drops entries on the far side of the door wall of the look-around origin, so a look-around started in the destination room leaves the zones' boxes in. Chosen: leave the entry out (no planner wording
changes, PICK_OPTION_RE still matches), not "already delivered at sign11" (a label can be ignored, and it would change the text the planner reads).

Run:  python3 -B -m unittest discover -s tests -p 'test_skip_delivered.py' -v   (in the worktree root)"""
import sys
sys.dont_write_bytecode = True

import argparse
import inspect
import math
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from harness import exec_opt  # noqa: E402
from harness import place_aside_v1 as PA  # noqa: E402
from scripts import run_grasp_act_student as solo  # noqa: E402
import scripts.run_team_carry as TEAM  # noqa: E402

R2_LEDGER = (5.633, -1.108)                  # summary place_ledger of r2: sign11, 162.6 s
SIGN11 = ((5.655, -0.951), (0., 1.), (-1., 0.))      # the sign point r2 read (arena), tangent, wall normal of the east wall
R3_LISTED_CYAN = (5.734, -1.072)             # regrasp_continue.boxes of r3: the list entry it went for, arena frame
NOT_AT_ZONE_BOXES = [(5.03, -1.04), (5.06, -1.14)]       # where the boxes of r3 (540.6 s) and r2 (620.3 s) came to rest short of the zone (evaluation positions: x 5.32 is the zone edge)
FRAME0 = (3.674, -1.472, 0.3)                # the list frame of r3's look-around in the destination room (rotated, so that the frame conversion matters)


def ledger_with(*entries):
    shared = {}
    for sign, rid, xy, t in entries:
        PA.record_set_down(shared, sign, rid, xy, t, 'ceiling', point=SIGN11[0], normal=SIGN11[2])
    return shared


def listed(arena_xy, frame0=FRAME0, kind='cyan'):
    x, y = PA.to_frame_xy(arena_xy, frame0)
    return {'kind': kind, 'x': x, 'y': y, 'distance_m': math.hypot(x, y), 'bearing_rad': math.atan2(y, x)}


class RecordedNumbers(unittest.TestCase):
    def test_the_listed_box_is_0_107_m_from_the_ledger_entry(self):
        self.assertAlmostEqual(math.hypot(R3_LISTED_CYAN[0] - R2_LEDGER[0], R3_LISTED_CYAN[1] - R2_LEDGER[1]), 0.107, places=3)

    def test_the_delivered_box_is_left_out_in_the_robots_own_list_frame(self):
        shared = ledger_with(('sign11', 'r2', R2_LEDGER, 162.6))
        entries = [listed(R3_LISTED_CYAN)]
        boxes = PA.ledger_in_list_frame(PA.ledger(shared), FRAME0)[0]
        keep, gone = solo.skip_delivered_keep(PA, entries, [0], boxes)
        self.assertEqual(keep, [])
        self.assertEqual(gone[0]['sign'], 'sign11')
        self.assertEqual(gone[0]['gap_m'], 0.107)
        self.assertEqual(gone[0]['xy'], [round(v, 3) for v in PA.to_frame_xy(R2_LEDGER, FRAME0)])

    def test_the_same_list_without_a_ledger_entry_keeps_the_box(self):
        keep, gone = solo.skip_delivered_keep(PA, [listed(R3_LISTED_CYAN)], [0], {})
        self.assertEqual((keep, gone), ([0], {}))

    def test_boxes_set_down_short_of_the_zone_stay_listed(self):
        """r3 (540.6 s) and r2 (620.3 s) set their boxes down 0.57-0.61 m from the ledger entry: they are not delivered and the planner may still use them."""
        shared = ledger_with(('sign11', 'r2', R2_LEDGER, 162.6))
        boxes = PA.ledger_in_list_frame(PA.ledger(shared), FRAME0)[0]
        for xy in NOT_AT_ZONE_BOXES:
            self.assertGreater(math.hypot(xy[0] - R2_LEDGER[0], xy[1] - R2_LEDGER[1]), 0.55)
            keep, gone = solo.skip_delivered_keep(PA, [listed(xy)], [0], boxes)
            self.assertEqual((keep, gone), ([0], {}))

    def test_the_radius_has_room_on_both_sides(self):
        """The own camera reads a box 2-3 m away up to 0.3-0.5 m off. A delivered box read 0.15 m farther from its ledger entry is still left out; a short-of-zone box read 0.15 m nearer stays."""
        shared = ledger_with(('sign11', 'r2', R2_LEDGER, 162.6))
        boxes = PA.ledger_in_list_frame(PA.ledger(shared), FRAME0)[0]
        far_delivered = (R3_LISTED_CYAN[0] + 0.15, R3_LISTED_CYAN[1])
        near_short = (NOT_AT_ZONE_BOXES[0][0] + 0.15, NOT_AT_ZONE_BOXES[0][1])
        self.assertEqual(solo.skip_delivered_keep(PA, [listed(far_delivered)], [0], boxes)[0], [])
        self.assertEqual(solo.skip_delivered_keep(PA, [listed(near_short)], [0], boxes)[0], [0])
        self.assertEqual(PA.DELIVERED_NEAR_M, 0.40)

    def test_a_phantom_ledger_entry_hides_a_real_box_inside_the_radius_the_known_risk(self):
        """r1's false at_zone (767.3 s, empty hand) wrote (5.715, -1.237) into the ledger. A real box within 0.40 m of that point would be left out of the lists. Stated, not fixed: the entry
        and a real delivery cannot be told apart by the ledger."""
        shared = ledger_with(('sign11', 'r1', (5.715, -1.237), 767.3))
        boxes = PA.ledger_in_list_frame(PA.ledger(shared), FRAME0)[0]
        self.assertEqual(solo.skip_delivered_keep(PA, [listed((5.60, -1.20))], [0], boxes)[0], [])


class Selection(unittest.TestCase):
    def setUp(self):
        shared = ledger_with(('sign11', 'r2', R2_LEDGER, 162.6), ('sign12', 'r1', (5.638, -2.744), 326.7))
        self.boxes = PA.ledger_in_list_frame(PA.ledger(shared), FRAME0)[0]

    def test_only_the_matching_entries_go_and_the_order_of_keep_is_kept(self):
        entries = [listed((1.25, 0.86), kind='red'), listed(R3_LISTED_CYAN), listed((5.60, -2.70), kind='red'), listed((0.05, 0.27))]
        keep, gone = solo.skip_delivered_keep(PA, entries, [3, 0, 1, 2], self.boxes)
        self.assertEqual(keep, [3, 0])
        self.assertEqual({i: g['sign'] for i, g in gone.items()}, {1: 'sign11', 2: 'sign12'})

    def test_an_entry_the_other_rules_already_dropped_is_not_brought_back(self):
        keep, _ = solo.skip_delivered_keep(PA, [listed((1.25, 0.86)), listed((0.05, 0.27))], [1], self.boxes)
        self.assertEqual(keep, [1])

    def test_the_nearest_ledger_box_names_the_sign(self):
        shared = ledger_with(('sign11', 'r2', (5.60, -1.10), 1.), ('sign12', 'r1', (5.80, -1.10), 2.))
        boxes = PA.ledger_in_list_frame(PA.ledger(shared), FRAME0)[0]
        self.assertEqual(PA.delivered_matches([listed((5.76, -1.10))], boxes)[0]['sign'], 'sign12')

    def test_empty_inputs(self):
        self.assertEqual(PA.delivered_matches([], self.boxes), {})
        self.assertEqual(PA.delivered_matches([listed((5.7, -1.1))], {}), {})
        self.assertEqual(PA.delivered_matches([listed((5.7, -1.1))], None), {})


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
        self.assertFalse(exec_opt.Options().skip_delivered)
        self.assertNotIn('skip_delivered', exec_opt.Options().settings())

    def test_the_flag_needs_a_ledger_writer_the_ceiling_and_multi_carry(self):
        self.assertEqual(self.parsed('--skip-delivered', '--place-aside', '--overhead', '--multi-carry').settings(), {'skip_delivered': True, 'place_aside': True})
        self.assertEqual(self.parsed('--skip-delivered', '--end-retreat', '--overhead', '--multi-carry').settings(), {'skip_delivered': True, 'end_retreat': True})
        for argv in (('--skip-delivered',), ('--skip-delivered', '--overhead', '--multi-carry'), ('--skip-delivered', '--place-aside', '--overhead')):
            with self.assertRaises(SystemExit), mock.patch('sys.stderr'):
                self.parsed(*argv)

    def test_the_runner_reads_the_switch_and_filters_only_with_it(self):
        source = inspect.getsource(solo)
        self.assertIn("skip_delivered = exec_options is not None and exec_options.skip_delivered", source)
        self.assertIn("if skip_delivered and shared is not None and oh.get('frame0') is not None:\n                keep = _skip_delivered(entries, keep)", source)
        self.assertIn("if place_aside or end_retreat or dropped_ledger or skip_delivered:", source)

    def test_nothing_in_the_planner_wording_changed(self):
        """The label stays as it was: PICK_OPTION_RE (the parse of a pick option) still reads 'in the box room', and no new text exists in the team runner for a delivered box."""
        self.assertIn('in the box room', TEAM.PICK_OPTION_RE.pattern)
        self.assertNotIn('already delivered', inspect.getsource(TEAM))


if __name__ == '__main__':
    unittest.main()
