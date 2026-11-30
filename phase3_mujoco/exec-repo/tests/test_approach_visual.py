"""--approach-visual (DEFAULT off): the picture re-anchors the drive record while the robot drives to the box (20261119-approach/PROGRESS.md).
The numbers are those of P2_N03_S09 r3, second carry (FIN-P2_N03_S09 on fce9523), recovered by replaying the recorded pictures through the unchanged code (838 of 838
commands identical): the survey entry of the blue box, the drive record at ticks 240/255/300/450/468 of the approach and the blobs of those pictures. The code under
test needs OpenCV (approach_core imports it); without it the pixel-free tests still run and the others skip."""
import argparse
import importlib.util
import math
import sys
import unittest
from pathlib import Path
from unittest import mock

try:
    import cv2  # noqa: F401
except ImportError:
    cv2 = None

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from harness import exec_opt  # noqa: E402

PARTS = ROOT / 'harness' / 'approach_survey_v1_parts'


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


SURVEY = load(ROOT / 'harness' / 'approach_survey_v1.py', 'approach_survey_v1_visual_test')
CORE = load(PARTS / 'approach_core.py', 'approach_core_visual_test') if cv2 is not None else None


def parsed(*argv):
    parser = argparse.ArgumentParser()
    parser.add_argument('--overhead', action='store_true')
    exec_opt.add_arguments(parser)
    return exec_opt.from_args(parser, parser.parse_args(list(argv)))


class Contract:
    SERVOS = (1, 3, 4, 5, 6)

    @staticmethod
    def command(row):
        return row


# survey entry of the blue box (look-around at the start of the second carry) and the drive record at the recorded ticks (odometry start frame)
HINT = {'bearing_rad': 0.35847782943087214, 'distance_m': 2.152823597386994, 'facing_rad': 0.35847782943087214}
STATE = {   # tick: ((x, y), yaw) of the drive record; every tick is inside stage A (turn done at tick 21, then 138 + 20 forward pulses planned)
    240: ((0.7224, 0.367), 0.47), 255: ((0.7719, 0.3921), 0.47), 300: ((0.9204, 0.4675), 0.47), 450: ((1.4152, 0.7189), 0.47), 468: ((1.4746, 0.749), 0.47)}


def blob(A, cx, cy, x0, x1, y0, y1, clipped=False):
    return {'A': A, 'cx': cx, 'cy': cy, 'w': x1 - x0 + 1, 'x0': x0, 'y0': y0, 'x1': x1, 'y1': y1, 'clipped': clipped}


# true range / bearing of the box at these ticks: 1.19 m / +3 deg (255), 1.01 m / +3 (300), 0.44 m / +7 (450), 0.38 m / +9 (468)
TARGET = {240: blob(443, 258., 138., 247, 270, 128, 148), 255: blob(504, 257., 141., 245, 269, 131, 152), 300: blob(729, 249., 168., 235, 264, 155, 181),
          450: blob(4752, 196., 390., 162, 232, 352, 428), 468: blob(5166, 178., 429., 137, 219, 393, 462, clipped=True)}
# the other blue thing in the picture: the blue cube another robot holds up (r2), 0.7-1.2 m off the booked position, nearer to the booked bearing than the box
HELD_240 = blob(142, 357., 71., 348, 364, 65, 76)
HELD_300 = blob(257, 485., 52., 472, 496, 40, 60)


def servo_at(tick, visual, blobs):
    """An ApproachServo standing at the drive record of `tick`, stage A, with a picture that holds `blobs`; returns (servo, command row)."""
    servo = CORE.ApproachServo('cyan', Contract, dict(HINT), visual=visual)
    (servo.pos[0], servo.pos[1]), servo.yaw, servo.ticks = STATE[tick][0], STATE[tick][1], tick
    servo.nav_steps = [('fwd', 1.0, 0.1)] * 40
    servo.nav_rest = 0
    servo.stage = 'nav'
    with mock.patch.object(CORE, 'components', return_value=[dict(b) for b in blobs]):
        row = servo.step(b'jpeg', tick / 10.)
    return servo, row


class Switch(unittest.TestCase):
    def test_default_off_and_only_the_field_is_set(self):
        self.assertIsNone(parsed())
        self.assertFalse(exec_opt.Options().approach_visual)
        self.assertNotIn('approach_visual', exec_opt.Options().settings())
        self.assertEqual(parsed('--approach-visual'), exec_opt.Options(approach_visual=True))
        self.assertEqual(parsed('--approach-visual').settings(), {'approach_visual': True})

    def test_the_runner_passes_it_to_the_survey_approach_only_when_set(self):
        src = (ROOT / 'scripts' / 'run_grasp_act_student.py').read_text()
        self.assertIn("('survey_fast', 'align_fast', 'approach_visual')", src)
        self.assertFalse(SURVEY.SurveyApproach.approach_visual)

    def test_survey_approach_hands_the_flag_to_the_approach_stage(self):
        for flag in (False, True):
            with mock.patch.object(SURVEY, '_load', return_value=mock.MagicMock()):
                a = SURVEY.SurveyApproach(Contract, lambda entries: 0, approach_visual=flag)
            a.student = mock.MagicMock()
            a.survey = mock.Mock(entries=lambda: [{'kind': 'cyan', 'x': 2., 'y': .7, 'bearing_rad': .36, 'distance_m': 2.15, 'observations': 9, 'dispersion': .01}])
            a.stage, a._count = 'restore', a.restore_ticks - 1
            a.step(b'jpeg', 0.)
            self.assertEqual(a.stage, 'approach')
            kwargs = a.student.Approach.call_args.kwargs
            self.assertEqual(kwargs, {'visual': True} if flag else {})


@unittest.skipUnless(cv2 is not None, 'approach_core needs OpenCV')
class StageAPlan(unittest.TestCase):
    def test_off_the_drive_ends_0_40_m_from_the_box_on_is_0_70_m(self):
        off = CORE.ApproachServo('cyan', Contract, dict(HINT))
        on = CORE.ApproachServo('cyan', Contract, dict(HINT), visual=True)
        self.assertAlmostEqual(off.nav_geo['forward_m'], 2.1528 - 0.40, places=3)
        self.assertAlmostEqual(on.nav_geo['forward_m'], 2.1528 - 0.70, places=3)
        self.assertEqual(off.nav_geo['turn1_rad'], on.nav_geo['turn1_rad'])           # same first turn: the plans agree until the drive is cut
        self.assertLess(on.nav_geo['steps'], off.nav_geo['steps'])
        self.assertNotIn('visual', off.record())
        self.assertTrue(on.record()['visual']['enabled'])

    def test_a_near_box_is_not_driven_away_from(self):
        near = dict(HINT, distance_m=0.8)
        on = CORE.ApproachServo('cyan', Contract, near, visual=True)
        self.assertAlmostEqual(on.pre_offset, 0.5, places=6)                           # never a drive shorter than 0.30 m
        self.assertAlmostEqual(on.nav_geo['forward_m'], 0.3, places=3)
        tiny = CORE.ApproachServo('cyan', Contract, dict(HINT, distance_m=0.5), visual=True)
        self.assertAlmostEqual(tiny.pre_offset, 0.4, places=6)                         # the default pre-station at the least


@unittest.skipUnless(cv2 is not None, 'approach_core needs OpenCV')
class S09SecondCarry(unittest.TestCase):
    def test_without_the_switch_the_box_in_the_picture_is_rejected_by_the_gate(self):
        servo, _row = servo_at(255, False, [TARGET[255]])
        self.assertEqual(servo.stage, 'nav')                                           # the drive goes on blind
        self.assertEqual(servo.trace[-1]['state'], 'search')
        self.assertEqual((servo.trace[-1]['n_blobs'], servo.trace[-1]['n_gated'], servo.gate_rejected), (1, 0, 1))
        self.assertNotIn('anchors', servo.trace[-1])
        self.assertNotIn('visual', servo.record())
        dev = CORE._identity_dev(TARGET[255], servo._est()[0], servo._est()[1])
        self.assertGreater(dev, CORE.POS_GATE_M)
        self.assertAlmostEqual(dev, 0.30, delta=0.02)                                  # recorded 0.30-0.33 m from tick 240 to 456

    def test_with_the_switch_the_first_whole_sighting_re_anchors_and_ends_stage_a(self):
        servo, row = servo_at(255, True, [TARGET[255]])
        self.assertEqual((servo.anchors, servo.stage, servo.nav_cut_tick), (1, 'approach', 255))
        self.assertEqual(servo.nav_steps, [])
        first = servo.first_anchor
        self.assertAlmostEqual(first['dev_before_m'], 0.30, delta=0.02)
        self.assertLessEqual(first['d_hat_m'], CORE.VISUAL_ANCHOR_MAX_D_M)
        # the booked range and bearing are now the picture's (the strafe pulse of this tick moves the record by 0.0102 m)
        d_est, b_est, _ = servo._est()
        self.assertAlmostEqual(d_est, first['d_hat_m'], delta=0.015)
        self.assertAlmostEqual(math.degrees(b_est), first['bearing_deg'], delta=0.6)
        self.assertEqual(servo.trace[-1]['state'], 'acquired')
        self.assertEqual(servo.trace[-1]['n_gated'], 1)
        self.assertTrue(row['wheels'] != [0.] * 4)                                      # the approach stage steers at once: a strafe toward the bearing

    def test_the_booked_bearing_was_44_deg_off_at_the_end_of_stage_a_and_the_picture_corrects_it(self):
        # recorded at the end of the drive: booked bearing -32 deg and range 0.45 m; true +12 deg and 0.27 m (the search then swept to the right)
        servo, _row = servo_at(468, False, [])
        d_off, b_off, _ = servo._est()
        self.assertLess(math.degrees(b_off), -25.)
        servo, _row = servo_at(450, True, [TARGET[450]])                                # box whole, 0.44 m: re-anchored from the picture
        d_on, b_on, _ = servo._est()
        self.assertAlmostEqual(d_on, CORE.D_STOP_M * math.sqrt(CORE.A_REF_PX / 4752.), delta=0.015)    # one pulse of this tick moves the record
        self.assertGreater(math.degrees(b_on), 5.)                                      # true +7 deg

    def test_a_robots_carried_box_of_the_same_colour_is_never_taken_for_the_box(self):
        # tick 300: the held cube is nearer to the booked bearing than the box (4.5 deg against 15 deg) but 0.70 m off by position
        d_est, b_est, _ = servo_at(300, False, [])[0]._est()
        held_dev = CORE._identity_dev(HELD_300, d_est, b_est)
        self.assertGreater(held_dev, 0.65)
        self.assertLess(abs(CORE._bearing_of_col(HELD_300['cx']) - b_est), abs(CORE._bearing_of_col(TARGET[300]['cx']) - b_est))
        servo, _row = servo_at(300, True, [HELD_300, TARGET[300]])
        self.assertEqual(servo.anchors, 1)
        self.assertLess(servo.first_anchor['dev_before_m'], 0.35)
        self.assertAlmostEqual(servo.trace[-1]['cx'], TARGET[300]['cx'], places=1)      # the tracked blob is the box
        only_held, _row = servo_at(300, True, [HELD_300])
        self.assertEqual((only_held.anchors, only_held.stage), (0, 'nav'))
        self.assertEqual(servo_at(240, True, [HELD_240])[0].anchors, 0)                 # 2.45 m by area, 1.1 m by position

    def test_a_blob_cut_by_the_picture_edge_or_the_rim_is_not_an_anchor(self):
        servo, _row = servo_at(468, True, [TARGET[468]])                                # clipped at 0.38 m: its area under-states the box
        self.assertEqual((servo.anchors, servo.stage), (0, 'nav'))

    def test_a_small_far_blob_is_not_an_anchor(self):
        far = blob(120, 258., 90., 250, 266, 84, 97)                                     # about 2.7 m by area
        servo, _row = servo_at(240, True, [far])
        self.assertEqual(servo.anchors, 0)

    def test_after_the_first_anchor_the_gate_is_the_tight_one(self):
        servo, _row = servo_at(255, True, [TARGET[255]])
        self.assertEqual(servo.anchors, 1)
        with mock.patch.object(CORE, 'components', return_value=[dict(HELD_300)]):
            servo.step(b'jpeg', 25.6)
        self.assertEqual(servo.anchors, 1)
        self.assertEqual(servo.trace[-1]['n_gated'], 0)
        self.assertEqual(servo.trace[-1]['state'], 'held')                              # the box is held for HOLD_TICKS, not swapped for the other blob
        with mock.patch.object(CORE, 'components', return_value=[dict(TARGET[255])]):
            servo.step(b'jpeg', 25.7)
        self.assertEqual(servo.trace[-1]['state'], 'tracked')
        self.assertEqual(servo.anchors, 2)

    def test_the_blob_the_tracker_follows_keeps_its_identity_when_its_range_reading_jumps(self):
        servo, _row = servo_at(255, True, [TARGET[255]])
        self.assertEqual(servo.anchors, 1)
        bigger = blob(800, 257., 150., 245, 269, 140, 160)                               # the same place in the picture, 1.03 m by area instead of 1.30 m (a robot that hid its top moved on)
        d_est, b_est, _ = servo._est()
        self.assertGreater(CORE._identity_dev(bigger, d_est, b_est), CORE.POS_GATE_M)    # the tight gate alone would reject it
        with mock.patch.object(CORE, 'components', return_value=[dict(bigger)]):
            servo.step(b'jpeg', 25.6)
        self.assertEqual(servo.anchors, 2)
        self.assertEqual(servo.trace[-1]['state'], 'tracked')

    def test_stage_a_is_not_cut_while_the_first_turn_is_still_being_made(self):
        servo = CORE.ApproachServo('cyan', Contract, dict(HINT), visual=True)
        servo.ticks = 5
        servo.nav_steps = [('turn', 1.0, 0.1)] * 2 + [('fwd', 1.0, 0.1)] * 40
        (servo.pos[0], servo.pos[1]), servo.yaw = STATE[255][0], STATE[255][1]
        with mock.patch.object(CORE, 'components', return_value=[dict(TARGET[255])]):
            servo.step(b'jpeg', 0.5)
        self.assertEqual((servo.anchors, servo.stage), (1, 'nav'))                       # booked position re-anchored, the turn goes on
        servo.nav_steps = [('fwd', 1.0, 0.1)] * 40
        servo.nav_rest = 0
        with mock.patch.object(CORE, 'components', return_value=[dict(TARGET[255])]):
            servo.step(b'jpeg', 0.6)
        self.assertEqual((servo.anchors, servo.stage, servo.nav_cut_tick), (2, 'approach', 6))

    def test_stage_a_goes_on_when_nothing_is_sighted_and_posture_follows_the_booked_range(self):
        servo, row = servo_at(240, True, [])
        self.assertEqual((servo.anchors, servo.stage), (0, 'nav'))
        self.assertEqual(row['wheels'], [0.35] * 4)                                      # the planned forward pulse
        self.assertEqual(servo.trace[-1]['stage'], 'nav')


if __name__ == '__main__':
    unittest.main()
