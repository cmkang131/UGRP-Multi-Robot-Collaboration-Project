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


if __name__ == "__main__":
    unittest.main()
