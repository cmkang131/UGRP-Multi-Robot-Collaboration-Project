"""Offline episodes: invariants, completion, failure injection, call counts and the JSON log. Pure logic, no MuJoCo."""
from collections import Counter
import contextlib
import io
import json
import tempfile
from pathlib import Path
import unittest

from rooms3 import episode, fake_model, faults, planner_adapter as pa

SEEDS = (0, 3, 6)
MODES = ("single", "double")
STRUCTURES = ("leader", "per_robot", "mission")
CALLS_PER_ROUND = {"leader": 1, "per_robot": 3, "mission": 4}
ROUND_FIELDS = {"round", "board_text", "calls", "requested", "executed", "rejections", "failures", "parse_rejections",
                "board_diff"}


def run(seed, mode, structure, p=faults.DEFAULT_P, **kwargs):
    scene = episode.load_scene(seed, mode)
    return episode.simulate(scene, structure, seed=seed, fail_p=p, **kwargs)


def target_count(scene):
    return sum(len(scene["signs"][str(scene["rooms"][rid]["sign"])]["targets"]) for rid in scene["rooms"])


class Completion(unittest.TestCase):
    # Verified by running every case: each episode completes within 3 to 5 rounds, with and without failures.
    def test_every_episode_without_failures_delivers_every_target(self):
        for seed in SEEDS:
            for mode in MODES:
                for structure in STRUCTURES:
                    result, _ = run(seed, mode, structure, p=0.0)
                    case = (seed, mode, structure)
                    self.assertTrue(result["completed"], case)
                    self.assertFalse(result["stalled"], case)
                    self.assertEqual(result["delivered"], target_count(episode.load_scene(seed, mode)), case)

    def test_every_episode_at_the_default_failure_rate_also_completes(self):
        for seed in SEEDS:
            for mode in MODES:
                for structure in STRUCTURES:
                    result, _ = run(seed, mode, structure)
                    self.assertTrue(result["completed"], (seed, mode, structure))


class EarlierRoundsInTheLoop(unittest.TestCase):
    """Round 1 gets no earlier-rounds block; every later round gets one, the same in each call of the round."""

    def test_each_later_round_carries_the_block_for_every_structure(self):
        for structure in STRUCTURES:
            prompts = []

            def llm(prompt):
                prompts.append(prompt)
                return fake_model.reply(prompt)

            result, _ = run(3, "single", structure, llm=llm)
            self.assertGreaterEqual(result["rounds_used"], 2, structure)
            start = 0
            for log in result["rounds"]:
                round_prompts = prompts[start:start + log["calls"]["count"]]
                start += log["calls"]["count"]
                self.assertEqual(len(round_prompts), CALLS_PER_ROUND[structure], (structure, log["round"]))
                texts = {p[p.index(pa.HISTORY_HEADING):p.index("Current board:")] if pa.HISTORY_HEADING in p else None
                         for p in round_prompts}
                if log["round"] == 1:
                    self.assertEqual(texts, {None}, structure)
                else:
                    self.assertEqual(len(texts), 1, (structure, log["round"]))
                    self.assertIsNotNone(next(iter(texts)), (structure, log["round"]))


class Invariants(unittest.TestCase):
    def test_every_request_is_executed_rejected_or_failed(self):
        for seed in SEEDS:
            for mode in MODES:
                for structure in STRUCTURES:
                    result, _ = run(seed, mode, structure)
                    for log in result["rounds"]:
                        self.assertEqual(len(log["requested"]),
                                         len(log["executed"]) + len(log["rejections"]) + len(log["failures"]),
                                         (seed, mode, structure, log["round"]))

    def test_each_box_is_somewhere_and_each_place_holds_at_most_one_box(self):
        def check(log, world):
            board = world.board()
            for box in board["boxes"]:
                self.assertTrue(box["room"] is not None or box["pad"] is not None, box)
                if box["room"] is not None and box["pad"] is not None:
                    self.assertEqual(world.scene["pads"][box["pad"]].get("to"), box["room"], box)
            held = Counter(box["pad"] for box in board["boxes"] if box["pad"] is not None)
            self.assertTrue(all(n <= world.scene["pads"][name]["capacity"] for name, n in held.items()), held)
            self.assertEqual(len(board["boxes"]), 3)

        for seed in SEEDS:
            for mode in MODES:
                for structure in STRUCTURES:
                    run(seed, mode, structure, on_round=check)

    def test_a_failure_records_the_hash_draw_that_decided_it(self):
        for seed in SEEDS:
            result, _ = run(seed, "single", "leader", p=0.2)
            for log in result["rounds"]:
                for failure in log["failures"]:
                    self.assertLess(failure["draw"], 0.2)
                    self.assertEqual(failure["draw"], faults.draw(seed, log["round"], failure["robot"],
                                                                  failure["step"]))


class Failures(unittest.TestCase):
    def test_no_failure_is_injected_at_p_zero(self):
        for structure in STRUCTURES:
            result, _ = run(3, "single", structure, p=0.0)
            self.assertEqual(result["totals"]["failed"], 0, structure)

    def test_at_p_one_no_action_runs_and_no_box_moves(self):
        result, world = run(3, "single", "leader", p=1.0)
        self.assertEqual(result["totals"]["executed"], 0)
        self.assertGreater(result["totals"]["failed"], 0)
        self.assertEqual(result["delivered"], 0)
        self.assertFalse(result["completed"])
        self.assertEqual(result["rounds_used"], episode.DEFAULT_MAX_ROUNDS)
        self.assertTrue(all(log["board_diff"]["boxes"] == [] for log in result["rounds"]))

    def test_a_planner_that_plans_nothing_stops_the_episode_as_stalled(self):
        result, _ = run(3, "single", "leader", p=0.2, llm=lambda prompt: "")
        self.assertTrue(result["stalled"])
        self.assertEqual(result["rounds_used"], 1)
        self.assertFalse(result["completed"])


class Waits(unittest.TestCase):
    def test_a_step_where_every_robot_waits_runs_nothing_and_the_later_step_still_runs(self):
        scene = episode.load_scene(3, "single")
        plans, _ = pa.parse_leader(scene, "r1: wait; move(red, target)\nr2: wait\nr3: wait")
        ran = []

        def do_step(requests, step):
            ran.append((step, requests))
            return {}

        episode.run_steps(plans, {"requested": []}, 5, do_step)
        self.assertEqual(ran, [(2, {"r1": {"colour": "red", "to": "target"}})])

    def test_the_episode_runs_a_robots_action_in_the_step_after_its_wait(self):
        result, _ = run(3, "single", "leader", p=0.0, llm=lambda prompt: "r1: wait; move(red, target)", max_rounds=1)
        requested = result["rounds"][0]["requested"]
        self.assertEqual([(e["step"], e["robot"]) for e in requested], [(2, "r1")])

    def test_a_wait_is_not_a_parse_rejection_and_a_rejected_segment_still_is(self):
        result, _ = run(3, "single", "leader", p=0.0, llm=lambda prompt: "r1: wait; move(nope)", max_rounds=1)
        rejected = result["rounds"][0]["parse_rejections"]
        self.assertEqual([(e["robot"], e["text"], e["reason"]) for e in rejected], [("r1", "move(nope)", "syntax")])

    def test_a_per_robot_reply_with_a_wait_requests_its_action_in_step_two(self):
        result, _ = run(3, "single", "per_robot", p=0.0, llm=lambda prompt: "wait\nmove(red, target)", max_rounds=1)
        requested = result["rounds"][0]["requested"]
        self.assertTrue(requested)
        self.assertEqual({e["step"] for e in requested}, {2})


class Calls(unittest.TestCase):
    def test_calls_per_round_follow_the_structure(self):
        for structure in STRUCTURES:
            for seed in SEEDS:
                result, _ = run(seed, "single", structure)
                for log in result["rounds"]:
                    self.assertEqual(log["calls"]["count"], CALLS_PER_ROUND[structure], (structure, seed))

    def test_character_totals_add_up_over_the_calls(self):
        result, _ = run(3, "double", "per_robot")
        for log in result["rounds"]:
            calls = log["calls"]["by_call"]
            self.assertEqual(log["calls"]["prompt_chars"], sum(c["prompt_chars"] for c in calls))
            self.assertEqual(log["calls"]["response_chars"], sum(c["response_chars"] for c in calls))
            self.assertTrue(all(c["prompt_chars"] > 0 for c in calls))
        self.assertEqual(result["totals"]["prompt_chars"], sum(log["calls"]["prompt_chars"] for log in result["rounds"]))
        self.assertEqual(result["totals"]["calls"], sum(log["calls"]["count"] for log in result["rounds"]))

    def test_each_round_logs_the_board_text_the_planner_read(self):
        result, _ = run(0, "single", "mission")
        for log in result["rounds"]:
            self.assertTrue(log["board_text"].startswith("BOARD 1x3"))
            self.assertTrue(log["board_text"].endswith("END BOARD"))


class Log(unittest.TestCase):
    def test_the_log_is_plain_json_with_the_round_fields(self):
        result, _ = run(6, "double", "leader")
        again = json.loads(json.dumps(result))
        self.assertEqual(again["schema"], episode.SCHEMA)
        for log in again["rounds"]:
            self.assertEqual(set(log), ROUND_FIELDS)

    def test_a_single_slot_forward_is_one_executed_action(self):
        result, _ = run(3, "single", "leader", p=0.0)
        round_two = next(log for log in result["rounds"] if log["round"] == 2)
        moved = [b for b in round_two["board_diff"]["boxes"] if b["id"] == "box_01"]
        self.assertEqual([(b["from"]["pad"], b["to"]["pad"]) for b in moved], [("door_r1_r2", "door_r2_r3")])
        executed = [e for e in round_two["executed"] if e["box"] == "box_01"]
        self.assertEqual([(e["robot"], e["to"]) for e in executed], [("r2", "r3")])

    def test_a_double_slot_box_is_passed_on_once_it_is_on_its_receivers_floor(self):
        # The box set on r1-r2 belongs to r2 from then on, so r2 passes it on in its next step, as its own box.
        result, _ = run(3, "double", "leader", p=0.0)
        actions = [(log["round"], e["robot"], e["to"]) for log in result["rounds"] for e in log["executed"]
                   if e["box"] == "box_01"]
        self.assertEqual(actions, [(1, "r1", "r2"), (1, "r2", "r3"), (2, "r3", "target")])

    def test_the_cli_writes_a_json_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "episode.json"
            self.assertEqual(episode.main(["--structure", "leader", "--seed", "3", "--out", str(out)]), 0)
            result = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual((result["structure"], result["seed"], result["door_slots"]), ("leader", 3, "single"))
        self.assertEqual(result["fail_p"], faults.DEFAULT_P)
        self.assertTrue(result["completed"])

    def test_the_cli_prints_to_stdout_in_double_mode(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            episode.main(["--structure", "mission", "--seed", "0", "--door-slots", "double", "--fail-p", "0"])
        result = json.loads(buffer.getvalue())
        self.assertEqual((result["door_slots"], result["structure"], result["completed"]), ("double", "mission", True))

    def test_an_unknown_seed_is_refused(self):
        with self.assertRaisesRegex(ValueError, "no scene for seed 4"):
            episode.main(["--structure", "leader", "--seed", "4"])


class Determinism(unittest.TestCase):
    def test_the_same_inputs_give_the_same_log(self):
        first, _ = run(6, "single", "per_robot")
        second, _ = run(6, "single", "per_robot")
        self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True))


if __name__ == "__main__":
    unittest.main()
