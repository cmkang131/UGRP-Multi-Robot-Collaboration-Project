"""Planner structures with the scripted fake: call counts, character counts, prompts and parsed plans. Pure logic."""
import json
from pathlib import Path
import unittest

from rooms3 import doors, fake_model, planner_adapter as pa, planners

SCENES = Path(__file__).resolve().parents[1] / "scenes"


def scene_map(seed=3, mode="single"):
    raw = json.loads((SCENES / f"seed-{seed}" / "map.json").read_bytes())
    return doors.to_single(raw) if mode == "single" else raw


def start_block(scene):
    """The text board at the start of the map: every box on its floor, every sign showing its targets."""
    boxes = [{"id": b["id"], "colour": b["colour"], "room": b["room"], "pad": None, "on_floor": True,
              "delivered": False} for b in scene["boxes"]]
    remaining = {rid: list(scene["signs"][str(scene["rooms"][rid]["sign"])]["targets"]) for rid in scene["rooms"]}
    return pa.board_text(scene, {"boxes": boxes, "remaining_targets": remaining})


class Recorder:
    """Wraps a reply function and keeps every prompt and reply, so the counts can be checked against the text."""

    def __init__(self, inner=None):
        self.inner = inner or fake_model.reply
        self.prompts, self.replies = [], []

    def __call__(self, prompt):
        reply = self.inner(prompt)
        self.prompts.append(prompt)
        self.replies.append(reply)
        return reply


def requests(plans, rid):
    return [p.request for p in plans[rid] if p.request is not None]


class CallsPerRound(unittest.TestCase):
    def setUp(self):
        self.scene = scene_map(3, "single")
        self.block = start_block(self.scene)

    def test_leader_makes_one_call(self):
        plans, unowned, calls = planners.make("leader", self.scene).plan(self.block)
        self.assertEqual([c["role"] for c in calls], ["leader"])

    def test_per_robot_makes_one_call_per_robot(self):
        plans, unowned, calls = planners.make("per_robot", self.scene).plan(self.block)
        self.assertEqual([(c["role"], c["robot"]) for c in calls], [("robot", "r1"), ("robot", "r2"), ("robot", "r3")])

    def test_mission_makes_an_intent_call_then_one_call_per_robot(self):
        plans, unowned, calls = planners.make("mission", self.scene).plan(self.block)
        self.assertEqual([(c["role"], c["robot"]) for c in calls],
                         [("intent", None), ("robot", "r1"), ("robot", "r2"), ("robot", "r3")])

    def test_characters_are_counted_for_the_prompt_and_the_reply(self):
        for name in planners.STRUCTURES:
            recorder = Recorder()
            _, _, calls = planners.make(name, self.scene, llm=recorder).plan(self.block)
            self.assertEqual(len(calls), len(recorder.prompts), name)
            self.assertEqual([c["prompt_chars"] for c in calls], [len(p) for p in recorder.prompts], name)
            self.assertEqual([c["response_chars"] for c in calls], [len(r) for r in recorder.replies], name)
            self.assertTrue(all(c["prompt_chars"] > len(self.block) for c in calls), name)


class EarlierRoundsText(unittest.TestCase):
    """Every call of a round gets the same earlier-rounds text, whatever the structure (PROMPT-ALIGNMENT.md)."""

    def setUp(self):
        self.scene = scene_map(3, "single")
        self.block = start_block(self.scene)
        earlier = {"round": 1, "board_text": self.block, "executed": [],
                   "rejections": [{"step": 1, "robot": "r1", "colour": "red", "to": "target",
                                   "reason": "target_not_observed"}]}
        self.feedback = pa.feedback_block(self.scene, [earlier])

    def test_each_structure_sends_the_same_block_in_every_call(self):
        for name in planners.STRUCTURES:
            recorder = Recorder()
            _, _, calls = planners.make(name, self.scene, llm=recorder).plan(self.block, feedback=self.feedback)
            self.assertEqual(len(recorder.prompts), len(calls), name)
            for prompt in recorder.prompts:
                self.assertIn(self.feedback, prompt, name)

    def test_without_feedback_no_call_has_the_block(self):
        for name in planners.STRUCTURES:
            recorder = Recorder()
            planners.make(name, self.scene, llm=recorder).plan(self.block)
            self.assertFalse(any(pa.HISTORY_HEADING in prompt for prompt in recorder.prompts), name)


class Prompts(unittest.TestCase):
    def setUp(self):
        self.scene = scene_map(3, "single")
        self.block = start_block(self.scene)

    def test_every_prompt_carries_the_board_text_and_its_role(self):
        recorder = Recorder()
        planners.make("mission", self.scene, llm=recorder).plan(self.block)
        self.assertIn("ROLE: intent", recorder.prompts[0])
        for prompt in recorder.prompts:
            self.assertIn(self.block, prompt)
        self.assertEqual([pa.parse_prompt(p)["role"] for p in recorder.prompts], ["intent", "robot", "robot", "robot"])

    def test_a_mission_robot_prompt_carries_that_robots_intent(self):
        recorder = Recorder()
        planners.make("mission", self.scene, llm=recorder).plan(self.block)
        intents = [(pa.parse_prompt(p)["robot"], pa.parse_prompt(p)["intent"]) for p in recorder.prompts[1:]]
        self.assertEqual(intents, [("r1", "pass blue"), ("r2", "wait"), ("r3", "deliver red")])


class Plans(unittest.TestCase):
    def setUp(self):
        self.scene = scene_map(3, "single")
        self.block = start_block(self.scene)

    def test_leader_plan_is_split_by_robot_and_idle_robots_have_no_requests(self):
        plans, unowned, _ = planners.make("leader", self.scene).plan(self.block)
        self.assertEqual(requests(plans, "r1"), [{"colour": "blue", "to": "r2"}])
        self.assertEqual(requests(plans, "r2"), [])
        self.assertEqual(requests(plans, "r3"), [{"colour": "red", "to": "target"}])
        self.assertEqual(unowned, [])

    def test_per_robot_plan_for_a_robot_sees_only_its_own_actions(self):
        plans, _, _ = planners.make("per_robot", self.scene).plan(self.block)
        self.assertEqual(requests(plans, "r2"), [{"colour": "red", "to": "r1"}])

    def test_a_robot_never_picks_up_the_box_it_has_just_set_down(self):
        plans, _, _ = planners.make("per_robot", self.scene).plan(self.block)
        self.assertEqual(len(requests(plans, "r2")), 1)

    def test_the_hook_can_be_replaced(self):
        plans, unowned, calls = planners.make("leader", self.scene, llm=lambda prompt: "r1: move(red, target)").plan(
            self.block)
        self.assertEqual(requests(plans, "r1"), [{"colour": "red", "to": "target"}])
        self.assertEqual(requests(plans, "r2"), [])
        self.assertEqual(len(calls), 1)

    def test_an_unlabelled_leader_reply_is_rejected_not_executed(self):
        plans, unowned, _ = planners.make("leader", self.scene, llm=lambda prompt: "move(red, target)").plan(self.block)
        self.assertEqual([p.reason for p in unowned], ["unlabelled"])
        self.assertTrue(all(not requests(plans, rid) for rid in plans))

    def test_the_fake_is_deterministic(self):
        first = planners.make("mission", self.scene).plan(self.block)
        second = planners.make("mission", self.scene).plan(self.block)
        self.assertEqual(first, second)

    def test_unknown_structure_is_refused(self):
        with self.assertRaisesRegex(ValueError, "unknown structure"):
            planners.make("committee", self.scene)


if __name__ == "__main__":
    unittest.main()
