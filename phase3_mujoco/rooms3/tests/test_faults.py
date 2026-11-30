"""Action-failure injection: determinism, the p = 0 and p = 1 limits, and the empirical rate. Pure logic."""
import unittest

from rooms3 import faults


def grid(seeds=range(20), rounds=range(1, 51), robots=("r1", "r2", "r3"), actions=range(1, 6)):
    for seed in seeds:
        for round_no in rounds:
            for robot in robots:
                for index in actions:
                    yield seed, round_no, robot, index


class Draw(unittest.TestCase):
    def test_draw_is_fixed_by_the_hash_of_its_text(self):
        # The value is pinned: changing the text or the digest would change which actions fail in every run.
        self.assertAlmostEqual(faults.draw(3, 1, "r1", 1), 0.2893401424958485, places=15)

    def test_draw_is_in_the_unit_interval_and_repeatable(self):
        values = [faults.draw(*args) for args in grid(seeds=range(3), rounds=range(1, 4))]
        self.assertTrue(all(0.0 <= v < 1.0 for v in values))
        self.assertEqual(values, [faults.draw(*args) for args in grid(seeds=range(3), rounds=range(1, 4))])

    def test_every_field_of_the_text_changes_the_draw(self):
        base = faults.draw(3, 2, "r2", 4)
        for other in ((4, 2, "r2", 4), (3, 3, "r2", 4), (3, 2, "r3", 4), (3, 2, "r2", 5)):
            self.assertNotEqual(faults.draw(*other), base, other)


class Fails(unittest.TestCase):
    def test_default_probability_is_point_two(self):
        self.assertEqual(faults.DEFAULT_P, 0.2)

    def test_p_zero_never_fails(self):
        self.assertFalse(any(faults.fails(0.0, *args) for args in grid()))

    def test_p_one_always_fails(self):
        self.assertTrue(all(faults.fails(1.0, *args) for args in grid()))

    def test_fails_is_the_draw_below_p(self):
        for args in grid(seeds=range(5), rounds=range(1, 11)):
            self.assertEqual(faults.fails(0.2, *args), faults.draw(*args) < 0.2)

    def test_the_failure_rate_is_close_to_p(self):
        outcomes = [faults.fails(0.2, *args) for args in grid()]
        rate = sum(outcomes) / len(outcomes)
        self.assertEqual(len(outcomes), 15000)
        self.assertLess(abs(rate - 0.2), 0.02)

    def test_invalid_probabilities_are_refused(self):
        for bad in (-0.1, 1.5, float("nan")):
            with self.assertRaisesRegex(ValueError, "failure probability"):
                faults.fails(bad, 0, 1, "r1", 1)


if __name__ == "__main__":
    unittest.main()
