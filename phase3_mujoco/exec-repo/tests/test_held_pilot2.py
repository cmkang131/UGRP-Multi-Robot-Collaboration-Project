"""TASK-FIX2 item 4 (20261121-pilot1): the empty hand that the held check passed after an ALIGNED grasp (P2-PILOT-N03-K01-P-SHR-r3, r1 carry 2, at_zone at 767.3 s with no red box at sign11). No simulator,
no LLM, no network, no code switch: this file records what the records say and what was counted, so that a later change is measured against it.

When and why the hand was empty (tests/data_pilot2/held_carries_pilot2.json, the eval rows of that carry; evaluation time = summary time + 2.3 s):
  547.8 s  the carry starts (skill release), finger force 4.84 N, box 0.21 m ahead on the floor; 548.0-549.5 the box is lifted (clearance 0.087 -> 0.171 m), force 4.8 -> 4.07 N.
  550.0 s  finger force 0.41 / 0.11 N: the grip is gone 2.2 s after the carry started (the robot is backing off for the held check: back 0.40 m, rows 20-49). The box stays 0.165 m ahead of the base at
           clearance 0.171 m, moving with the robot until 552.0 s: it is carried on the open gripper, not clamped (force ~0).
  552.5 s  the robot stops at the end of the back-off and the box falls: clearance 0, 0.256 m ahead of the base centre, 0.37 m from the pick point.
  The held-look frames are rows 59-64 of the carry (5.9-6.4 s after its start, after the fall): 5 frames, frames_with_box 0, frames_box_at_pick_point 0, no blob excluded by the lens-edge rule.
  So: a failed grasp (the grip let go within ~2 s of the lift), not a drop on the way; the box was never seen again by the check. The same posture / approach / alignment record (handover_near_clipped,
  aligned_wide_face, band fill 0.026) belongs to carry 1 of the same robot, which held the box (5.21 N).
Why the check read `held`: in its posture (`far`) the camera stands 0.125 m ahead of the base centre at 0.231 m and its lowest picture row meets the floor 0.379 m ahead of the base centre: a box lying
0.256 m ahead is inside that blind zone (recorded: 0 of 5 frames). The pick-point test (a box within HELD_AT_PICK_M 0.30 m of the pick point) misses it by 0.07 m. The comment at HELD_BACK_M records the same
blind zone for team-v15 D01 r2 ("the box lay 0.26 m ahead after backing off, below the bottom edge of the picture").
Signals: PWM servo 1 (the gripper) has no position / force / current feedback on this MasterPi (scripts/masterpi_control.py, scripts/red_block/physical_state_machine_reference.py), the port gives the
student commanded pulses only (CameraRobotPort._actuator_state), the finger force of the records is evaluation-only. The own front ultrasonic exists on the robot (harness/ultrasonic_model.py) but is not read
by this executor, and its kinematic model puts a held item above the cone in the `far` posture.

Run:  python3 -B -m unittest discover -s tests -p 'test_held_pilot2.py' -v   (in the worktree root)"""
import sys
sys.dont_write_bytecode = True

import inspect
import json
import math
import unittest
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from scripts import run_grasp_act_student as solo  # noqa: E402
from harness import carry_nav_v1 as NM  # noqa: E402

OLD = json.loads((HERE / 'data_pilot1' / 'held_carries.json').read_text())['rows']
NEW = json.loads((HERE / 'data_pilot2' / 'held_carries_pilot2.json').read_text())
ALL = OLD + NEW['rows_pilot2']
TL = {row['t']: row for row in NEW['timeline_P-SHR_r1_carry2']}
BAND = solo.HELD_FILL_MIN


def empty(r):
    return r['f_med'] < 1.0


def blind(r):
    """The runner's grasp_was_blind on the recorded reasons."""
    return r['ap_first'] in ('timeout', 'search_exhausted') or not str(r['align'] or '').startswith('aligned_')


USABLE = [r for r in ALL if r['f_med'] is not None and r['held'] is not None and r['fill'] is not None]

# name -> (flagged = the rule says "not held"); the first term is the check as run
RULES = {
    'R0 check as run': lambda r: not r['held'],
    'R1 check or (blind grasp and band < 0.035) [--blind-grasp-check]': lambda r: (not r['held']) or (blind(r) and r['fill'] < BAND),
    'R2 check or band < 0.035': lambda r: (not r['held']) or r['fill'] < BAND,
    'R3 check or (aligned grasp and band < 0.035)': lambda r: (not r['held']) or (not blind(r) and r['fill'] < BAND),
    'R4 check or (handover_near_clipped and band < 0.035)': lambda r: (not r['held']) or (r['ap_first'] == 'handover_near_clipped' and r['fill'] < BAND),
    'R5 check or (handover_near_clipped, aligned_wide_face, red, band < 0.035)': lambda r: (not r['held']) or (
        r['ap_first'] == 'handover_near_clipped' and r['align'] == 'aligned_wide_face' and r['fill'] < BAND and r['kind'] == 'red'),
}


def count(rule):
    flagged = [r for r in USABLE if rule(r)]
    return {'flagged': len(flagged), 'empty_flagged': sum(1 for r in flagged if empty(r)), 'held_flagged': sum(1 for r in flagged if not empty(r)),
            'empty_missed': sum(1 for r in USABLE if empty(r) and not rule(r))}


class Records(unittest.TestCase):
    def test_358_plus_29_carries(self):
        self.assertEqual((len(OLD), len(NEW['rows_pilot2']), len(ALL)), (358, 29, 387))
        self.assertEqual(len(USABLE), 386)                                       # one carry has no held record
        self.assertEqual((sum(1 for r in USABLE if empty(r)), sum(1 for r in USABLE if not empty(r))), (16, 370))

    def test_the_check_passed_8_of_the_16_empty_hands(self):
        passed = [r for r in USABLE if empty(r) and r['held']]
        self.assertEqual(len(passed), 8)
        self.assertEqual(sorted((r['run'], r['rid'], r['trip']) for r in passed if r['fam'] in ('gate-f067488', 'pilot1', 'pilot2')),
                         [('P2-PILOT-N03-K01-LOPEN-SHR-r2', 'r1', 2), ('P2-PILOT-N03-K01-P-SHR-r3', 'r1', 2), ('P2GR-N03-S18', 'r1', 1)])
        self.assertEqual(sum(1 for r in passed if r['fam'] == 'exec-opt-fullruns'), 5)           # the dt050 physics experiment (older executor)

    def test_the_new_empty_hand_has_the_record_of_a_hand_that_held(self):
        new = [r for r in NEW['rows_pilot2'] if empty(r)]
        self.assertEqual([(r['rid'], r['trip'], r['ap_first'], r['align'], r['held'], r['fill']) for r in new], [('r1', 2, 'handover_near_clipped', 'aligned_wide_face', True, 0.026)])
        twin = [r for r in NEW['rows_pilot2'] if r['run'] == new[0]['run'] and r['rid'] == 'r1' and r['trip'] == 1][0]
        self.assertEqual((twin['ap_first'], twin['align'], twin['held'], twin['fill']), ('handover_near_clipped', 'aligned_wide_face', True, 0.026))
        self.assertGreater(twin['f_med'], 5.0)                                    # the same record, a real hold

    def test_what_each_rule_flags_on_the_386_carries(self):
        expected = {
            'R0 check as run': (11, 8, 3, 8),
            'R1 check or (blind grasp and band < 0.035) [--blind-grasp-check]': (13, 10, 3, 6),
            'R2 check or band < 0.035': (79, 16, 63, 0),
            'R3 check or (aligned grasp and band < 0.035)': (77, 14, 63, 2),
            'R4 check or (handover_near_clipped and band < 0.035)': (30, 14, 16, 2),
            'R5 check or (handover_near_clipped, aligned_wide_face, red, band < 0.035)': (23, 12, 11, 4),
        }
        for name, rule in RULES.items():
            got = count(rule)
            self.assertEqual((got['flagged'], got['empty_flagged'], got['held_flagged'], got['empty_missed']), expected[name], name)

    def test_no_rule_over_the_recorded_features_catches_the_new_empty_hand_without_flagging_held_carries(self):
        """The band alone flags every empty hand and 63 held carries; the rules that keep the false alarms low (R1) miss the new one (aligned grasp). The cheapest rule that catches it (R4) flags 16 held carries."""
        new = [r for r in NEW['rows_pilot2'] if empty(r)][0]
        self.assertFalse(RULES['R1 check or (blind grasp and band < 0.035) [--blind-grasp-check]'](new))
        self.assertTrue(RULES['R4 check or (handover_near_clipped and band < 0.035)'](new))
        self.assertEqual(count(RULES['R4 check or (handover_near_clipped and band < 0.035)'])['held_flagged'], 16)
        low = [r for r in USABLE if r['fill'] < BAND]
        self.assertEqual((len(low), sum(1 for r in low if empty(r)), sum(1 for r in low if not empty(r))), (79, 16, 63))        # 63 held carries read like an empty hand

    def test_the_old_numbers_of_the_blind_grasp_note_are_the_358_subset(self):
        old_usable = [r for r in OLD if r['held'] is not None and r['fill'] is not None]
        self.assertEqual((sum(1 for r in old_usable if empty(r)), sum(1 for r in old_usable if not empty(r)), sum(1 for r in old_usable if empty(r) and r['held'])), (15, 343, 7))


class Timeline(unittest.TestCase):
    def test_the_grip_was_gone_2_2_s_after_the_carry_started_not_on_the_way(self):
        carry_start = NEW['carry_state_P-SHR_r1_carry2']['started_at_s'] + 2.3            # eval time 547.8
        self.assertAlmostEqual(carry_start, 547.8, places=1)
        self.assertEqual(TL[547.5]['skill'], 'grasp')
        self.assertEqual(TL[548.0]['skill'], 'release')
        self.assertGreater(min(TL[549.5]['finger_force_n']), 4.0)
        self.assertLess(max(TL[550.0]['finger_force_n']), 0.5)
        self.assertAlmostEqual(550.0 - carry_start, 2.2, places=1)
        self.assertLess(550.0 - carry_start, 3.0)                                          # inside the 0.40 m back-off (rows 20-49 = 2.0-4.9 s): before the held check had looked once
        self.assertLess(NEW['carry_state_P-SHR_r1_carry2']['held']['at_s'] + 2.3 - carry_start, 8.0)

    def test_the_box_was_carried_cradled_then_fell_when_the_robot_stopped(self):
        for t in (550.0, 550.5, 551.0, 551.5, 552.0):
            self.assertLess(max(TL[t]['finger_force_n']), 0.5)
            self.assertAlmostEqual(TL[t]['box_clearance_m'], 0.171, places=2)             # still 0.17 m above the floor
            self.assertAlmostEqual(TL[t]['box_ahead_m'], 0.165, places=3)                 # moving with the robot
        self.assertLess(TL[552.5]['box_clearance_m'], 0.001)                              # on the floor
        self.assertAlmostEqual(TL[553.0]['box_ahead_m'], 0.255, places=2)
        self.assertEqual(TL[553.0]['base'][0], TL[556.0]['base'][0])                      # the robot stands still from 553 s

    def test_the_check_frames_came_after_the_fall_and_saw_nothing(self):
        state = NEW['carry_state_P-SHR_r1_carry2']
        rows = state['held_look_rows'][0]
        self.assertEqual(rows, [59, 64])
        frames_eval_t = (547.8 + rows[0] * 0.1, 547.8 + rows[1] * 0.1)
        self.assertGreater(frames_eval_t[0], 552.5)
        step = state['held_check_step']
        self.assertEqual((step['frames'], step['frames_with_box'], step['frames_box_at_pick_point'], step['edge_excluded_frames']), (5, 0, 0, 0))
        self.assertEqual(state['held']['median_fill'], 0.026)

    def test_the_box_rest_lies_outside_the_pick_point_radius(self):
        box_end, pick = (0.88, 0.854), (1.25, 0.86)
        self.assertGreater(math.hypot(box_end[0] - pick[0], box_end[1] - pick[1]), NM.HELD_AT_PICK_M)       # 0.37 m vs 0.30 m
        self.assertAlmostEqual(math.hypot(box_end[0] - pick[0], box_end[1] - pick[1]), 0.37, places=2)


# the held-check camera posture and the floor it sees: the formulas of harness/approach_survey_v1_parts/ground_projection.py (that module imports cv2, absent in some environments; the fisheye
# inverse is done here with the same constants)
K = np.array([[619.5194540517232, 0., 287.68910608896766], [0., 622.1654884818748, 218.69686648455726], [0., 0., 1.]])
D = np.array([-.0199819517209417, -.1707593617153504, -.2568318201202376, .9650933421665181])
TOOL_OFFSET = np.array([(407.5 - 283) * 343 / 806 / 1000, 0., (831.5 - 765) * 185 / 437 / 1000])


def extrinsics(posture):
    p = np.clip(np.array([posture[i] for i in (6, 5, 4, 3)], float), 500, 2500)
    yaw, shoulder, elbow, wrist = np.clip([(p[0] - 1500) * math.pi / 2000, math.pi / 2 - (p[1] - 1589) * math.pi / 2000, -(p[2] - 1553) * math.pi / 2000, (p[3] - 1554) * math.pi / 2000],
                                          [-1.75, -.15, -1.80, -1.80], [1.75, 2.80, 1.80, 1.80])
    c, s = math.cos(yaw), math.sin(yaw)
    beta = shoulder + elbow + wrist
    cb, sb = math.cos(beta), math.sin(beta)
    ex, ey, ez = np.array([c * cb, s * cb, sb]), np.array([-s, c, 0.]), np.array([-c * sb, -s * sb, cb])
    r = .065 * math.cos(shoulder) + .062 * math.cos(shoulder + elbow)
    origin = np.array([.0482 + c * r, s * r, .1277 + .065 * math.sin(shoulder) + .062 * math.sin(shoulder + elbow)]) + TOOL_OFFSET[0] * ex + TOOL_OFFSET[2] * ez
    a = math.radians(10)
    return origin, np.array([-ey, math.sin(a) * ex - math.cos(a) * ez, math.cos(a) * ex + math.sin(a) * ez])


def floor_point(posture, u, v):
    x, y = (u - K[0, 2]) / K[0, 0], (v - K[1, 2]) / K[1, 1]
    rd = math.hypot(x, y)
    th = rd
    for _ in range(60):
        th -= (th * (1 + D[0] * th ** 2 + D[1] * th ** 4 + D[2] * th ** 6 + D[3] * th ** 8) - rd) / (1 + 3 * D[0] * th ** 2 + 5 * D[1] * th ** 4 + 7 * D[2] * th ** 6 + 9 * D[3] * th ** 8)
    scale = math.tan(th) / rd
    origin, axes = extrinsics(posture)
    ray = np.array([x * scale, y * scale, 1.]) @ axes
    ray /= np.linalg.norm(ray)
    return None if ray[2] >= -1e-6 else origin[:2] - origin[2] * ray[:2] / ray[2]


class BlindZone(unittest.TestCase):
    FAR = {int(k): v for k, v in solo.CARRY_FAR_POSTURE.items()}

    def test_the_check_posture_sees_no_floor_nearer_than_0_38_m(self):
        origin, _ = extrinsics(self.FAR)
        self.assertEqual([round(float(v), 3) for v in origin], [0.125, 0.0, 0.231])
        nearest = floor_point(self.FAR, 320, 479)
        self.assertAlmostEqual(float(nearest[0]), 0.379, places=2)
        for u in (10, 630):
            self.assertGreater(float(floor_point(self.FAR, u, 479)[0]), 0.35)

    def test_the_box_that_fell_lay_inside_it(self):
        self.assertLess(0.256, float(floor_point(self.FAR, 320, 479)[0]) - 0.1)           # 0.12 m short of the nearest visible floor point (the box top may still show: 0 of 5 frames did)

    def test_the_posture_constant_is_the_one_the_check_uses(self):
        self.assertEqual(solo.CARRY_FAR_POSTURE, {'3': 740, '4': 2320, '5': 1320, '6': 1500})
        self.assertEqual(solo.HELD_FILL_MIN, 0.035)


class NoFeedbackSignal(unittest.TestCase):
    def test_the_repository_says_the_gripper_servo_has_no_feedback(self):
        self.assertIn('PWM servos provide no position feedback', (ROOT / 'scripts' / 'masterpi_control.py').read_text())
        self.assertIn('PWM servo 1 exposes no force/current feedback on this MasterPi', (ROOT / 'scripts' / 'red_block' / 'physical_state_machine_reference.py').read_text())

    def test_the_student_port_gives_commanded_pulses_only(self):
        from sim import camera_robot_port as port
        source = inspect.getsource(port.CameraRobotPort._actuator_state)
        self.assertIn('self._motor_commands', source)
        self.assertIn('self._servo_pulses', source)
        self.assertIn('reads no measured joint state', inspect.getsource(port.CameraRobotPort.hold))

    def test_no_executor_module_reads_the_sonar(self):
        for name in ('scripts/run_grasp_act_student.py', 'harness/carry_nav_v1.py', 'harness/approach_servo_v1.py'):
            self.assertNotIn('ultrasonic', (ROOT / name).read_text().lower(), name)

    def test_the_kinematic_sonar_model_puts_a_held_item_above_the_cone_in_the_check_posture(self):
        """harness.ultrasonic_carry (simulator-free): the item in the gripper of the `far` posture is above the cone (margin +0.077 m), so a held box gives no echo while a box on the floor ahead (54 mm sensor
        height, 15 degree half angle) would. Model result for the 34x40x32 mm 'box' item; the size of the phase-2 cargo and the real echo are not checked here (confirmation: not done)."""
        from harness import ultrasonic_carry as uc
        margins = uc.solo_posture_margins(uc.SOLO_ITEMS['box'], {1: 1500, **self.far()}, 0.0)
        self.assertTrue(margins['clear'])
        self.assertGreater(margins['cases']['level']['margin_m'], 0.05)

    @staticmethod
    def far():
        return {int(k): v for k, v in solo.CARRY_FAR_POSTURE.items()}


if __name__ == '__main__':
    unittest.main()
