"""Donor grasp retries: GRASP_ATTEMPTS attempts with the inherited back-off between them. A fake policy, no MuJoCo."""
import unittest
from unittest import mock

from rooms3 import grasp_retry

START = (0.5, 1.25, 0.75)
INHERITED_PWM = {"1": 2000, "3": 740, "4": 2320, "5": 1320, "6": 1500}   # Policy.pick's literal in handover_policy.py


class FakePolicy:
    """Records every call in order. outcomes[k] is what grasp attempt k+1 returns."""

    def __init__(self, outcomes):
        self.outcomes, self.calls = list(outcomes), []

    def grasp(self, role, attempt):
        self.calls.append(("grasp", role, attempt))
        return self.outcomes[attempt - 1]

    def idle(self, rid, times=1, pwm=None):
        self.calls.append(("idle", rid, times, pwm))

    def drive(self, rid, target, face=None, reverse=False):
        self.calls.append(("drive", rid, tuple(target), face, reverse))


def grasps(policy):
    return [call for call in policy.calls if call[0] == "grasp"]


class PickDonor(unittest.TestCase):
    def pick(self, outcomes):
        policy = FakePolicy(outcomes)
        return grasp_retry.pick_donor(policy, "r1", START), policy

    def test_four_attempts_is_the_constant(self):
        self.assertEqual(grasp_retry.GRASP_ATTEMPTS, 4)

    def test_the_back_off_posture_is_the_inherited_one(self):
        self.assertEqual(grasp_retry.OPEN_PWM, INHERITED_PWM)

    def test_a_lift_on_the_first_attempt_ends_the_pick_with_no_back_off(self):
        ok, policy = self.pick([True])
        self.assertTrue(ok)
        self.assertEqual(policy.calls, [("grasp", "donor", 1)])

    def test_a_fake_policy_that_misses_n_times_is_honoured(self):
        for misses in range(grasp_retry.GRASP_ATTEMPTS + 1):
            with self.subTest(misses=misses):
                ok, policy = self.pick([False] * misses + [True])
                if misses < grasp_retry.GRASP_ATTEMPTS:
                    self.assertTrue(ok)
                    self.assertEqual(len(grasps(policy)), misses + 1)
                else:
                    self.assertFalse(ok)
                    self.assertEqual(len(grasps(policy)), grasp_retry.GRASP_ATTEMPTS)

    def test_every_attempt_that_misses_but_the_last_is_followed_by_the_inherited_back_off(self):
        ok, policy = self.pick([False] * 4)
        self.assertFalse(ok)
        expected = []
        for attempt in (1, 2, 3):
            expected += [("grasp", "donor", attempt), ("idle", "r1", 12, INHERITED_PWM),
                         ("drive", "r1", START[:2], START[2], True)]
        expected.append(("grasp", "donor", 4))
        self.assertEqual(policy.calls, expected)

    def test_a_lift_after_three_misses_takes_the_fourth_attempt_with_three_back_offs(self):
        ok, policy = self.pick([False, False, False, True])
        self.assertTrue(ok)
        self.assertEqual([call[2] for call in grasps(policy)], [1, 2, 3, 4])
        self.assertEqual(sum(call[0] == "idle" for call in policy.calls), 3)
        self.assertEqual(sum(call[0] == "drive" for call in policy.calls), 3)

    def test_the_attempt_count_is_read_from_the_module_constant(self):
        with mock.patch.object(grasp_retry, "GRASP_ATTEMPTS", 2):
            ok, policy = self.pick([False, False])
        self.assertFalse(ok)
        self.assertEqual(grasps(policy), [("grasp", "donor", 1), ("grasp", "donor", 2)])
        self.assertEqual(sum(call[0] == "idle" for call in policy.calls), 1)   # two attempts: the old single retry


class StandoffTarget(unittest.TestCase):
    """The per-attempt target of the range nudge. Pure arithmetic over the aligner's band."""

    def targets(self, measured):
        return [grasp_retry.standoff_target(a, measured) for a in (1, 2, 3, 4)]

    def test_attempt_one_is_never_touched(self):
        for x in (0.196, 0.2047, 0.2093, 0.210):
            self.assertIsNone(self.targets(x)[0])

    def test_the_documented_examples(self):
        self.assertEqual([round(t, 3) for t in self.targets(0.2093)[1:]], [0.200, 0.203, 0.206])
        self.assertEqual([round(t, 3) for t in self.targets(0.2047)[1:]], [0.200, 0.197, 0.209])
        self.assertEqual([round(t, 3) for t in self.targets(0.1992)[1:]], [0.203, 0.206, 0.209])

    def test_for_every_stand_the_aligner_can_leave_the_three_retries_differ_and_stay_inside_the_band(self):
        low, high = grasp_retry.BAND_M
        for micro in range(1960, 2101):   # 0.1960 .. 0.2100 m in 0.1 mm steps
            x = micro / 10000
            targets = self.targets(x)[1:]
            self.assertNotIn(None, targets, x)
            for t in targets:
                self.assertLessEqual(low + 0.001 - 1e-9, t, x)
                self.assertLessEqual(t, high - 0.001 + 1e-9, x)
                self.assertGreaterEqual(abs(t - x), grasp_retry.MIN_CHANGE_M - 1e-9, x)   # differs from attempt 1
                self.assertLessEqual(abs(t - x), 0.013 + 1e-9, x)   # a few mm, not a repositioning
            far = [t for t in targets if abs(t - x) > grasp_retry.MAX_CHANGE_M + 1e-9]
            self.assertLessEqual(len(far), 1, x)   # at most one retry reaches beyond 10 mm, and it is the last
            self.assertTrue(not far or far == [targets[-1]], x)
            for a in range(3):
                for b in range(a + 1, 3):
                    self.assertGreaterEqual(abs(targets[a] - targets[b]), 0.003 - 1e-9, (x, a, b))

    def test_retries_close_toward_0_200_first_for_a_stand_on_the_far_side(self):
        for x in (0.206, 0.2075, 0.2093, 0.210):   # the far half of the band, where the data's misses are
            targets = self.targets(x)[1:]
            self.assertAlmostEqual(targets[0], 0.200)
            self.assertTrue(all(t < x for t in targets), (x, targets))   # every retry moves nearer the box

    def test_an_attempt_beyond_the_fourth_still_gets_a_target_while_one_is_left(self):
        self.assertEqual(sum(grasp_retry.standoff_target(a, 0.2047) is not None for a in range(1, 8)), 3)


class FakeContract:
    """grasp_act_contract.command's whitelist, as far as the nudge's rows need it."""

    @staticmethod
    def command(row):
        assert set(row) == {"t", "wheels", "duration_s", "pwm"}
        for w, d in zip(row["wheels"], row["duration_s"]):
            assert (w == 0.) == (d == 0.) and (w == 0. or .31 <= abs(w) <= .40) and 0. <= d <= .15, row
        assert set(row["pwm"]) == {"1", "3", "4", "5", "6"}
        return {"t": row["t"], "wheels": list(row["wheels"]), "duration_s": list(row["duration_s"]),
                "pwm": dict(row["pwm"])}


POSTURE = {"1": 2000, "3": 740, "4": 2320, "5": 1320, "6": 1500}


class FakeApproach:
    """A SurveyApproach that has done its survey and approach: it holds still for `ticks` ticks, then reports an
    aligned arrival (or the given align_reason)."""

    def __init__(self, ticks=3, align_reason="aligned_wide_face", index=0, box_not_seen=False):
        self.c, self.ticks, self.n = FakeContract, ticks, 0
        self.arrived, self.reason, self.index, self.box_not_seen = False, None, index, box_not_seen
        self.align_reason, self.final_reason = None, align_reason
        self.entries = [{"kind": "red"}]

    def step(self, jpeg, now):
        self.n += 1
        if self.n >= self.ticks:
            self.arrived, self.align_reason, self.reason = True, self.final_reason, "arrived"
        return FakeContract.command({"t": now, "wheels": [0.] * 4, "duration_s": [0.] * 4, "pwm": dict(POSTURE)})

    def approach_seconds(self):
        return .1 * self.n

    def alignment_trace(self):
        return ["trace"]


class FakeBase:
    """The range the own camera reads, and a base that a forward pulse moves nearer the box. gain scales the speed
    (1.0 is Policy.drive's 14 mm per 0.1 s) and a pulse shorter than deadband_s moves nothing."""

    def __init__(self, x, gain=1.0, deadband_s=0.):
        self.x, self.gain, self.deadband_s = x, gain, deadband_s

    def apply(self, row):
        if any(row["wheels"]) and row["duration_s"][0] >= self.deadband_s:
            self.x -= (1 if row["wheels"][0] > 0 else -1) * self.gain * grasp_retry.MOVE_M_S * row["duration_s"][0]

    def estimate(self, jpeg, kind, posture, previous=None):
        assert kind == "red" and set(posture) == {1, 3, 4, 5, 6}
        return {"valid": True, "cx": 290.0, "cy": 300.0, "contact_x_m": self.x, "yaw_rad": 0.01}


class FakeRecord:
    def __init__(self):
        self.rows = []

    def event(self, name, **fields):
        self.rows.append(dict(event=name, **fields))
        return self.rows[-1]


def play(attempt, x0, *, gain=1.0, deadband_s=0., approach=None, estimate=None, limit=400):
    """The loop of Policy.approach around a StandoffNudge on a fake base. Returns (nudge, base, rows, record)."""
    base, record = FakeBase(x0, gain, deadband_s), FakeRecord()
    annotated = grasp_retry.AnnotatedRecord(record)
    nudge = grasp_retry.StandoffNudge(approach or FakeApproach(), attempt, "red", annotated,
                                      estimate or base.estimate)
    rows = []
    for tick in range(limit):
        row = nudge.step(b"jpeg", tick * .1)
        if row is not None:
            base.apply(row)
            rows.append(row)
        if nudge.arrived:
            break
    annotated.event("attempt_start", robot="r3", attempt=attempt)   # what the frozen Policy.grasp does next
    return nudge, base, rows, record


def pulses(rows):
    return [r for r in rows if any(r["wheels"])]


class StandoffNudgeLoop(unittest.TestCase):
    def test_attempt_one_issues_only_the_wrapped_approachs_rows_and_notes_that_it_was_left_alone(self):
        nudge, base, rows, record = play(1, 0.2093)
        self.assertEqual((pulses(rows), base.x), ([], 0.2093))
        self.assertEqual(len(rows), 3)   # the FakeApproach's own three ticks, nothing more
        note = record.rows[-1]
        self.assertEqual((note["event"], note["robot"], note["attempt"]), ("attempt_start", "r3", 1))
        self.assertEqual(note["retry_standoff"], {"attempt": 1, "applied": False, "stop": "first_attempt"})

    def test_each_retry_moves_the_stand_to_its_own_target_and_records_it_in_attempt_start(self):
        stands = []
        for attempt, target in ((2, 0.200), (3, 0.203), (4, 0.206)):
            nudge, base, rows, record = play(attempt, 0.2093)
            note = record.rows[-1]["retry_standoff"]
            self.assertTrue(note["applied"], attempt)
            self.assertIn(note["stop"], ("reached", "crossed"), attempt)
            self.assertAlmostEqual(note["target_m"], target)
            self.assertAlmostEqual(note["before_m"], 0.2093)
            self.assertAlmostEqual(note["offset_mm"], (target - 0.2093) * 1000)
            self.assertAlmostEqual(note["after_m"], base.x, places=9)
            self.assertLessEqual(abs(base.x - target), 0.004, attempt)
            self.assertGreaterEqual(note["pulses"], 1)
            self.assertEqual(note["cx_error_px"], 290.0 - 286.9)
            self.assertTrue(note["in_band"])
            stands.append(base.x)
        stands.sort()
        self.assertTrue(all(b - a >= 0.002 for a, b in zip(stands, stands[1:])), stands)   # three different stands

    def test_the_pulses_are_forward_or_back_straight_and_inside_the_contracts_limits(self):
        for attempt in (2, 3, 4):
            _, _, rows, _ = play(attempt, 0.2047)
            for row in pulses(rows):
                self.assertEqual(len(set(row["wheels"])), 1)
                self.assertEqual(abs(row["wheels"][0]), grasp_retry.WHEEL)
                self.assertTrue(0.03 <= row["duration_s"][0] <= 0.15)
                self.assertEqual(row["pwm"], POSTURE)   # the arm and camera posture of the aligner's last row

    def test_the_same_attempt_on_the_same_stand_repeats_exactly(self):
        first, second = play(3, 0.2063), play(3, 0.2063)
        self.assertEqual(first[2], second[2])
        self.assertEqual(first[3].rows, second[3].rows)

    def test_a_base_that_is_faster_or_slower_than_the_calibration_still_ends_inside_the_band(self):
        low, high = grasp_retry.BAND_M
        for gain in (0.5, 1.0, 1.2, 1.6):   # half to 1.6 times the calibrated speed
            for deadband in (0., 0.05):   # 0.05 s is the shortest pulse the aligner itself sends
                for attempt in (2, 3, 4):
                    for micro in range(1960, 2101, 3):
                        nudge, base, rows, record = play(attempt, micro / 10000, gain=gain, deadband_s=deadband)
                        note = record.rows[-1]["retry_standoff"]
                        where = (gain, deadband, attempt, micro, base.x, note)
                        self.assertTrue(low - 1e-9 <= base.x <= high + 1e-9 and note["in_band"], where)
                        self.assertIn(note["stop"], ("reached", "crossed"), where)
                        self.assertLessEqual(len(pulses(rows)), grasp_retry.MAX_PULSES)

    def test_a_pulse_inside_the_wheel_deadband_is_lengthened_until_the_base_moves(self):
        nudge, base, rows, record = play(2, 0.2093, deadband_s=0.09)
        note = record.rows[-1]["retry_standoff"]
        self.assertLessEqual(abs(base.x - 0.200), 0.004)
        self.assertTrue(note["pulses"] >= 2)
        durations = [r["duration_s"][0] for r in pulses(rows)]
        self.assertEqual(durations, sorted(durations))
        self.assertAlmostEqual(durations[1], durations[0] + 0.025)

    def test_a_base_that_never_moves_gives_up_after_the_pulse_budget_and_the_stand_is_unchanged(self):
        nudge, base, rows, record = play(2, 0.2093, deadband_s=9.)
        self.assertEqual(record.rows[-1]["retry_standoff"]["stop"], "pulse_budget")
        self.assertEqual((len(pulses(rows)), base.x), (grasp_retry.MAX_PULSES, 0.2093))

    def test_an_approach_that_did_not_end_aligned_or_never_saw_the_box_is_left_alone(self):
        for approach, stop in ((FakeApproach(align_reason="quality_exhausted"), "not_aligned"),
                               (FakeApproach(box_not_seen=True), "not_aligned"),
                               (FakeApproach(index=None), "not_aligned")):
            nudge, base, rows, record = play(2, 0.2093, approach=approach)
            self.assertEqual((pulses(rows), base.x, record.rows[-1]["retry_standoff"]["stop"]), ([], 0.2093, stop))

    def test_estimates_that_never_come_leave_the_stand_where_the_aligner_put_it(self):
        def invalid(jpeg, kind, posture, previous=None):
            return {"valid": False}
        nudge, base, rows, record = play(2, 0.2093, estimate=invalid)
        self.assertEqual((pulses(rows), record.rows[-1]["retry_standoff"]["stop"]), ([], "no_estimate"))

    def test_an_estimator_that_raises_ends_the_nudge_without_raising(self):
        def broken(jpeg, kind, posture, previous=None):
            raise ValueError("expected own 640x480 JPEG")
        nudge, base, rows, record = play(3, 0.2093, estimate=broken)
        note = record.rows[-1]["retry_standoff"]
        self.assertEqual((pulses(rows), note["stop"]), ([], "estimate_error"))
        self.assertIn("ValueError", note["error"])

    def test_every_other_attribute_is_the_wrapped_approachs_own(self):
        nudge, _, _, _ = play(2, 0.2093)
        self.assertEqual((nudge.index, nudge.align_reason, nudge.reason), (0, "aligned_wide_face", "arrived"))
        self.assertEqual(nudge.alignment_trace(), ["trace"])
        self.assertAlmostEqual(nudge.approach_seconds(), .3)
        self.assertEqual(nudge.entries, [{"kind": "red"}])

    def test_names_with_a_leading_underscore_reach_the_wrapped_approach_too(self):
        """test_r2_motors calls box_survey(...)._select(entries); the wrapper must hand that to SurveyApproach."""
        approach = FakeApproach()
        approach._select = lambda entries: len(entries)
        nudge = grasp_retry.StandoffNudge(approach, 2, "red")
        self.assertEqual(nudge._select([1, 2, 3]), 3)
        with self.assertRaises(AttributeError):
            nudge._missing
        with self.assertRaises(AttributeError):
            nudge.__wrapped__   # a dunder probe (copy, pickle, inspect) is not forwarded

    def test_after_the_nudge_ends_step_returns_nothing_as_the_wrapped_approach_does(self):
        nudge, _, _, _ = play(2, 0.2093)
        self.assertTrue(nudge.arrived)
        self.assertIsNone(nudge.step(b"jpeg", 99.))


class AnnotatedRecordTest(unittest.TestCase):
    def test_a_note_is_added_to_the_next_event_of_that_name_once(self):
        record = FakeRecord()
        annotated = grasp_retry.AnnotatedRecord(record)
        annotated.annotate("attempt_start", retry_standoff={"attempt": 2})
        annotated.event("grasp_attempt", robot="r1")
        annotated.event("attempt_start", robot="r1", attempt=2)
        annotated.event("attempt_start", robot="r1", attempt=3)
        self.assertEqual(record.rows, [{"event": "grasp_attempt", "robot": "r1"},
                                       {"event": "attempt_start", "retry_standoff": {"attempt": 2},
                                        "robot": "r1", "attempt": 2},
                                       {"event": "attempt_start", "robot": "r1", "attempt": 3}])

    def test_other_attributes_are_the_real_records(self):
        record = FakeRecord()
        record.now, record.seq = 12.5, 7
        annotated = grasp_retry.AnnotatedRecord(record)
        self.assertEqual((annotated.now, annotated.seq), (12.5, 7))
        with self.assertRaises(AttributeError):
            annotated.missing


if __name__ == "__main__":
    unittest.main()
