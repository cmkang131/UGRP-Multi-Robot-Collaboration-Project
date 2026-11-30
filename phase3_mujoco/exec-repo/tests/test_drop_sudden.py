"""--drop-sudden (DEFAULT off, 2026-11-21): a drop is declared only when the bottom band emptied suddenly. No world, no simulator.

S38 r2 of gate p2f-f067488-1: the held box tilted from 13.7 to 31 degrees during a 24 s scan in the door and left the picture over its bottom edge in about 9 s while it was still in the gripper
(finger force 4.1 N, box 0.154 m high); the robot answered the false drop (10 frames of the bottom band 440:470 under 0.035) by letting go of it (20261121-gatefail/PROGRESS.md, S38 section).
First idea of that note, "the wider band 340:470 must be empty too" (--drop-wide-band in commit 0ce2520, replaced by this switch): the recorded frames of S38 r2 show the wide band empty at the declaration
too (0.004-0.006), so it would not have helped. What separates the cases is the speed: real drops (S19 r2, S30 r1) go from 0.74-0.80 to 0.026 in ONE frame, the S38 box faded over 9 s.

tests/data_gatefail/drop_fills.json holds the bottom-band fill of every tick of the three events, measured on the recorded robot-camera frames (the box colour rule of the runner, columns 160:480; S38 r2 cyan box,
S19 r2 and S30 r1 red boxes). Switched off, drop_step is the rule of f067488 (the reference below is that inline code), checked on random fill sequences.
"""
import argparse
import json
import random
import unittest
from pathlib import Path

import scripts.run_grasp_act_student as SOLO
from harness import exec_opt

MIN, ROWS = SOLO.HELD_FILL_MIN, SOLO.HELD_LOST_ROWS
REC = json.loads((Path(__file__).resolve().parent / 'data_gatefail' / 'drop_fills.json').read_text())


def reference_f067488(fills):
    """The inline code of f067488's _still_held on a sequence of bottom-band fills: the frame number of the first declared drop (or None)."""
    recent = []
    for k, f in enumerate(fills):
        recent.append(f)
        del recent[:-ROWS]
        if len(recent) == ROWS and max(recent) < MIN:
            return k
    return None


def first_drop(fills, sudden=False, held_fill=0.8):
    state = {}
    for k, f in enumerate(fills):
        if SOLO.drop_step(state, f, sudden, held_fill):
            return k
    return None


class DropRule(unittest.TestCase):
    def test_constants(self):
        self.assertEqual((MIN, ROWS, SOLO.DROP_SUDDEN_FRACTION), (0.035, 10, 0.5))

    def test_without_the_switch_it_is_the_rule_of_f067488_on_random_sequences(self):
        rng = random.Random(20261121)
        for _ in range(400):
            n = rng.randint(1, 60)
            fills = [rng.choice([0.0, 0.01, 0.026, 0.034, 0.035, 0.04, 0.2, 0.8]) if rng.random() < 0.9 else rng.random() for _ in range(n)]
            if rng.random() < 0.5:                  # a run of empties somewhere, so that drops happen in about half of the cases
                k = rng.randint(0, n - 1)
                fills[k:k + ROWS + rng.randint(0, 3)] = [rng.choice([0.0, 0.026, 0.032])] * (ROWS + 3)
            self.assertEqual(first_drop(fills), reference_f067488(fills), fills)
            self.assertEqual(first_drop(fills, held_fill=None), reference_f067488(fills))      # the held level is not used without the switch

    def test_the_recorded_series_are_what_the_notes_say(self):
        s38, s19, s30 = (REC[k]['fills'] for k in ('S38_r2_false_drop', 'S19_r2_real_drop', 'S30_r1_real_drop'))
        self.assertEqual((len(s38), len(s19), len(s30)), (261, 211, 141))
        self.assertGreaterEqual(min(s38[:100]), 0.79)        # held, then it fades
        self.assertLess(s38[-1], 0.01)
        self.assertEqual(s19[-1], 0.026)
        self.assertEqual(s30[-1], 0.026)

    def test_f067488_declares_all_three_recorded_events(self):
        for key in ('S38_r2_false_drop', 'S19_r2_real_drop', 'S30_r1_real_drop'):
            fills = REC[key]['fills']
            k = first_drop(fills)
            self.assertIsNotNone(k, key)
            # the declaration tick of the run is within a few frames of the first window of ten empty frames (the run's own watch starts a little earlier or later)
            self.assertLessEqual(abs((REC[key]['first_tick'] + k) - REC[key]['declared_tick']), 12, key)

    def test_with_the_switch_the_real_drops_are_still_declared_at_the_same_frame(self):
        for key in ('S19_r2_real_drop', 'S30_r1_real_drop'):
            fills = REC[key]['fills']
            self.assertEqual(first_drop(fills, sudden=True), first_drop(fills), key)

    def test_with_the_switch_the_fading_box_of_s38_r2_is_not_declared_dropped(self):
        fills = REC['S38_r2_false_drop']['fills']
        self.assertIsNotNone(first_drop(fills))                # f067488: the false drop
        self.assertIsNone(first_drop(fills, sudden=True))      # with the switch: no declaration, in the whole recorded window (to 8160, 1.3 s after the false declaration)

    def test_a_drop_right_after_the_carry_starts_uses_the_held_level(self):
        # fewer than 20 frames of watch: the frames "before" the empty run are the held check's level
        self.assertEqual(first_drop([0.026] * 12, sudden=True, held_fill=0.8), 9)
        state = {}
        self.assertFalse(any(SOLO.drop_step(state, 0.026, True, None) is False for _ in range(0)))      # no frames: nothing declared
        self.assertEqual(first_drop([0.026] * 12, sudden=True, held_fill=None), 9)                      # unknown level: the rule of f067488

    def test_a_low_sitting_box_that_drops_suddenly_is_declared(self):
        # the held check's median was 0.10 (a box that sits low in the picture); it was 0.10 until it fell to 0.02
        fills = [0.10] * 30 + [0.02] * 12
        self.assertEqual(first_drop(fills, sudden=True, held_fill=0.10), 39)

    def test_the_level_before_the_run_is_the_best_of_the_ten_frames_before_it(self):
        # a dip to 0.03 for 3 frames inside a held stretch (0.8) is not a run; a run after a fade that still touched 0.45 (>= half of 0.8) one frame before the run's window is a drop
        fills = [0.8] * 15 + [0.03] * 3 + [0.8] * 5 + [0.45] + [0.02] * 10
        self.assertEqual(first_drop(fills, sudden=True), len(fills) - 1)
        fills = [0.8] * 15 + [0.3] * 15 + [0.02] * 10                                      # faded to 0.3 (< 0.4) and stayed there for the ten frames before the run
        self.assertIsNone(first_drop(fills, sudden=True))
        self.assertIsNotNone(first_drop(fills))                                            # f067488 declares it

    def test_the_list_keeps_20_frames_with_the_switch_and_10_without(self):
        state = {}
        for _ in range(40):
            SOLO.drop_step(state, 0.8, True, 0.8)
        self.assertEqual(len(state['carry_fills']), 2 * ROWS)
        state = {}
        for _ in range(40):
            SOLO.drop_step(state, 0.8)
        self.assertEqual(len(state['carry_fills']), ROWS)                                   # as in f067488


class Switch(unittest.TestCase):
    def parsed(self, *argv):
        parser = argparse.ArgumentParser()
        parser.add_argument('--overhead', action='store_true')
        exec_opt.add_arguments(parser)
        return exec_opt.from_args(parser, parser.parse_args(list(argv)))

    def test_default_off_and_absent_from_the_settings(self):
        self.assertIsNone(self.parsed())
        self.assertFalse(exec_opt.Options().drop_sudden)
        self.assertNotIn('drop_sudden', exec_opt.Options().settings())
        self.assertFalse(hasattr(exec_opt.Options(), 'drop_wide_band'))

    def test_the_flag_sets_only_its_field(self):
        self.assertEqual(self.parsed('--drop-sudden').settings(), {'drop_sudden': True})

    def test_the_runner_reads_the_switch(self):
        import inspect
        source = inspect.getsource(SOLO)
        self.assertIn("drop_sudden = exec_options is not None and exec_options.drop_sudden", source)
        self.assertIn("drop_step(carry_state, _box_fill(jpeg), drop_sudden, held['median_fill'])", source)


if __name__ == '__main__':
    unittest.main()
