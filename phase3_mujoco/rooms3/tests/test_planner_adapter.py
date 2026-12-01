"""Text planner adapter: board text, action replies, intents and prompts. Pure logic, no MuJoCo."""
import json
from pathlib import Path
import unittest

from rooms3 import doors, planner_adapter as pa, rules

SCENES = Path(__file__).resolve().parents[1] / "scenes"


def scene_map(seed=3, mode="single"):
    raw = json.loads((SCENES / f"seed-{seed}" / "map.json").read_bytes())
    return doors.to_single(raw) if mode == "single" else raw


def board(scene, boxes, remaining=None):
    """A perceived board in the keys the adapter reads. Targets default to the map's signs."""
    if remaining is None:
        remaining = {rid: list(scene["signs"][str(scene["rooms"][rid]["sign"])]["targets"])
                     for rid in scene["rooms"]}
    items = [dict({"on_floor": True, "delivered": False, "room": None, "pad": None}, **b) for b in boxes]
    return {"boxes": items, "remaining_targets": remaining, "delivered": sum(i["delivered"] for i in items)}


def sample_boxes(mode):
    """Red in room 1, blue on the r1-r2 place (single) or in room 2 as the receiver of it (double), blue in room 3,
    one red delivered in room 2."""
    place = {"single": {"id": "b", "colour": "blue", "pad": "door_r1_r2"},
             "double": {"id": "b", "colour": "blue", "room": "r2", "pad": "r1_r2"}}[mode]
    return [{"id": "a", "colour": "red", "room": "r1"}, place,
            {"id": "c", "colour": "blue", "room": "r3"},
            {"id": "d", "colour": "red", "room": "r2", "delivered": True}]


SAMPLE_REMAINING = {"r1": ["red"], "r2": [], "r3": ["blue", "red"]}


class BoardText(unittest.TestCase):
    def test_single_board_text_shows_the_shared_place_colour(self):
        scene = scene_map(mode="single")
        text = pa.board_text(scene, board(scene, sample_boxes("single"), SAMPLE_REMAINING))
        self.assertEqual(text.splitlines(), [
            "BOARD 1x3 (three rooms in a row, room 1 is the west end). Door places: one shared place per door, "
            "capacity 1.",
            "ROOM 1 (robot r1): floor boxes: red | sign wants: red",
            "ROOM 2 (robot r2): floor boxes: none | sign wants: none",
            "ROOM 3 (robot r3): floor boxes: blue | sign wants: blue, red",
            "DOOR door[1,2]: blue",
            "DOOR door[2,3]: empty",
            "DELIVERED: red",
            "END BOARD"])

    def test_double_board_text_shows_occupancy_of_each_directed_place(self):
        scene = scene_map(mode="double")
        text = pa.board_text(scene, board(scene, sample_boxes("double"), SAMPLE_REMAINING))
        self.assertEqual(text.splitlines(), [
            "BOARD 1x3 (three rooms in a row, room 1 is the west end). Door places: two directed places per door, "
            "capacity 1 each.",
            "ROOM 1 (robot r1): floor boxes: red | sign wants: red",
            "ROOM 2 (robot r2): floor boxes: blue | sign wants: none",
            "ROOM 3 (robot r3): floor boxes: blue | sign wants: blue, red",
            "DOOR door[1,2] (room 1 to room 2): occupied",
            "DOOR door[2,1] (room 2 to room 1): empty",
            "DOOR door[2,3] (room 2 to room 3): empty",
            "DOOR door[3,2] (room 3 to room 2): empty",
            "DELIVERED: red",
            "END BOARD"])

    def test_a_sign_that_was_not_seen_is_written_as_not_seen(self):
        scene = scene_map(mode="single")
        remaining = {"r1": ["red"], "r2": None, "r3": []}
        text = pa.board_text(scene, board(scene, sample_boxes("single"), remaining))
        self.assertIn("ROOM 2 (robot r2): floor boxes: none | sign wants: not seen", text)

    def test_round_trip_reads_back_what_was_rendered(self):
        for mode in ("single", "double"):
            scene = scene_map(mode=mode)
            text = pa.board_text(scene, board(scene, sample_boxes(mode), SAMPLE_REMAINING))
            parsed = pa.parse_board_text(text)
            self.assertEqual(parsed["mode"], mode)
            self.assertEqual(parsed["rooms"][1], {"robot": "r1", "floor": ["red"], "wants": ["red"]})
            self.assertEqual(parsed["rooms"][2]["floor"], [] if mode == "single" else ["blue"])
            self.assertEqual(parsed["rooms"][2]["wants"], [])
            self.assertEqual(parsed["rooms"][3], {"robot": "r3", "floor": ["blue"], "wants": ["blue", "red"]})
            self.assertEqual(parsed["delivered"], ["red"])
            if mode == "single":
                self.assertEqual(parsed["doors"], {(1, 2): "blue", (2, 3): "empty"})
            else:
                self.assertEqual(parsed["doors"][(1, 2)], "occupied")
                self.assertEqual(len(parsed["doors"]), 4)


class Actions(unittest.TestCase):
    def setUp(self):
        self.single = scene_map(mode="single")
        self.double = scene_map(mode="double")

    def request(self, scene, robot, text):
        parsed = pa.parse_robot(scene, robot, text)
        self.assertEqual(len(parsed), 1)
        return parsed[0].request, parsed[0].reason

    def test_deliver_and_hand_over_from_the_robots_own_room(self):
        self.assertEqual(self.request(self.single, "r1", "move(red, target)"), ({"colour": "red", "to": "target"}, None))
        self.assertEqual(self.request(self.single, "r1", "move(red, door[1,2])"), ({"colour": "red", "to": "r2"}, None))
        self.assertEqual(self.request(self.double, "r1", "move(red, door[1,2])"), ({"colour": "red", "to": "r2"}, None))

    def test_a_single_door_may_be_named_by_either_neighbour(self):
        self.assertEqual(self.request(self.single, "r2", "move(blue, door[1,2])")[0], {"colour": "blue", "to": "r1"})
        self.assertEqual(self.request(self.single, "r2", "move(blue, door[2,3])")[0], {"colour": "blue", "to": "r3"})
        self.assertEqual(self.request(self.single, "r2", "move(blue, door[3,2])")[0], {"colour": "blue", "to": "r3"})

    def test_a_double_door_belongs_to_its_sender(self):
        self.assertEqual(self.request(self.double, "r2", "move(red, door[1,2])"), (None, "not_your_door"))
        self.assertEqual(self.request(self.double, "r2", "move(red, door[2,1])")[0], {"colour": "red", "to": "r1"})

    def test_rejection_reasons(self):
        cases = {
            "move(red)": "syntax",
            "carry(red, target)": "syntax",
            "move(red, door[1,2]": "syntax",
            "move(green, target)": "unknown_colour",
            "move(red, door[1,3])": "no_such_door",
            "move(red, door[0,1])": "no_such_door",
            "move(red, door[2,2])": "no_such_door",
        }
        for text, reason in cases.items():
            self.assertEqual(self.request(self.single, "r1", text), (None, reason), text)
        self.assertEqual(self.request(self.single, "r3", "move(red, door[1,2])"), (None, "not_your_door"))

    def test_box_prefix_is_accepted(self):
        self.assertEqual(self.request(self.single, "r1", "move(box_red, target)")[0], {"colour": "red", "to": "target"})

    def test_horizon_caps_the_accepted_actions_of_one_robot(self):
        reply = "\n".join(["move(red, target)"] * 6 + ["move(nope)"])
        parsed = pa.parse_robot(self.single, "r1", reply)
        reasons = [p.reason for p in parsed]
        self.assertEqual(reasons, [None] * 5 + ["over_horizon", "syntax"])
        self.assertEqual([p.index for p in parsed], list(range(1, 8)))

    def test_rejected_segments_do_not_use_up_the_horizon(self):
        reply = "move(nope)\n" + "\n".join(["move(red, target)"] * 5)
        self.assertEqual([p.reason for p in pa.parse_robot(self.single, "r1", reply)], ["syntax"] + [None] * 5)

    def test_bullets_backticks_and_separators(self):
        reply = "1. `move(red, target)`\n- r1: move(blue, door[1,2]); move(red, target)"
        parsed = pa.parse_robot(self.single, "r1", reply)
        self.assertEqual([p.request for p in parsed],
                         [{"colour": "red", "to": "target"}, {"colour": "blue", "to": "r2"},
                          {"colour": "red", "to": "target"}])

    def test_a_label_on_one_segment_applies_to_that_segment_only(self):
        plans, rejects = pa.parse_leader(self.single, "r1: move(red, target); r2: move(blue, target)")
        self.assertEqual([p.request for p in plans["r1"]], [{"colour": "red", "to": "target"}])
        self.assertEqual([p.request for p in plans["r2"]], [{"colour": "blue", "to": "target"}])
        self.assertEqual(rejects, [])

    def test_a_robot_reply_rejects_segments_labelled_for_another_robot(self):
        parsed = pa.parse_robot(self.single, "r1", "move(red, target)\nr2: move(blue, target)")
        self.assertEqual([p.reason for p in parsed], [None, "not_your_robot"])
        self.assertEqual(parsed[1].index, 2)

    def test_leader_reply_is_split_by_robot(self):
        reply = "r1: move(red, door[1,2]); move(blue, target)\nr3: move(red, target)"
        plans, rejects = pa.parse_leader(self.single, reply)
        self.assertEqual([p.request for p in plans["r1"]], [{"colour": "red", "to": "r2"}, {"colour": "blue", "to": "target"}])
        self.assertEqual(plans["r2"], [])
        self.assertEqual([p.request for p in plans["r3"]], [{"colour": "red", "to": "target"}])
        self.assertEqual(rejects, [])

    def test_leader_rejects_unlabelled_segments_and_unknown_robots(self):
        plans, rejects = pa.parse_leader(self.single, "move(red, target)\nr9: move(red, target)")
        self.assertEqual([(p.reason, p.index) for p in rejects], [("unlabelled", 1), ("unknown_robot", 2)])
        self.assertTrue(all(not plans[rid] for rid in plans))

    def test_step_requests_takes_the_kth_accepted_action(self):
        plans, _ = pa.parse_leader(self.single, "r1: move(green, target); move(red, door[1,2]); move(blue, target)")
        self.assertEqual(pa.step_requests(plans, 1), {"r1": {"colour": "red", "to": "r2"}})
        self.assertEqual(pa.step_requests(plans, 2), {"r1": {"colour": "blue", "to": "target"}})
        self.assertEqual(pa.step_requests(plans, 3), {})


class Waits(unittest.TestCase):
    """A wait takes one step and sends nothing; the robot's later actions keep their step numbers."""

    def setUp(self):
        self.single = scene_map(mode="single")

    def test_a_leader_wait_takes_step_one_and_the_action_after_it_is_step_two(self):
        plans, rejects = pa.parse_leader(self.single, "r1: wait; move(red, target)")
        self.assertEqual(rejects, [])
        self.assertEqual([(p.wait, p.request, p.reason) for p in plans["r1"]],
                         [(True, None, None), (False, {"colour": "red", "to": "target"}, None)])
        self.assertEqual(pa.step_requests(plans, 1), {})
        self.assertEqual(pa.step_requests(plans, 2), {"r1": {"colour": "red", "to": "target"}})
        self.assertEqual(pa.step_count(plans), 2)

    def test_a_per_robot_reply_takes_bare_and_labelled_waits(self):
        reply = "wait\nmove(red, target)\nr1: wait()\nmove(blue, target)"
        parsed = pa.parse_robot(self.single, "r1", reply)
        self.assertEqual([(p.text, p.wait, p.reason) for p in parsed],
                         [("wait", True, None), ("move(red, target)", False, None), ("wait()", True, None),
                          ("move(blue, target)", False, None)])
        self.assertEqual(pa.step_requests({"r1": parsed}, 1), {})
        self.assertEqual(pa.step_requests({"r1": parsed}, 2), {"r1": {"colour": "red", "to": "target"}})
        self.assertEqual(pa.step_requests({"r1": parsed}, 3), {})
        self.assertEqual(pa.step_requests({"r1": parsed}, 4), {"r1": {"colour": "blue", "to": "target"}})

    def test_a_wait_for_another_robot_is_rejected_in_a_per_robot_reply(self):
        parsed = pa.parse_robot(self.single, "r1", "move(red, target)\nr2: wait")
        self.assertEqual([(p.wait, p.reason) for p in parsed], [(False, None), (False, "not_your_robot")])

    def test_wait_needs_the_exact_form(self):
        for segment in ("waiting", "wait now", "wait(red)", "Wait"):
            with self.subTest(segment=segment):
                parsed = pa.parse_robot(self.single, "r1", segment)
                self.assertEqual((parsed[0].wait, parsed[0].reason), (False, "syntax"))

    def test_a_rejected_segment_takes_no_step_so_the_steps_after_it_keep_their_numbers(self):
        plans, _ = pa.parse_leader(self.single, "r1: move(nope); wait; move(red, target)")
        self.assertEqual([p.reason for p in plans["r1"]], ["syntax", None, None])
        self.assertEqual(pa.step_requests(plans, 1), {})
        self.assertEqual(pa.step_requests(plans, 2), {"r1": {"colour": "red", "to": "target"}})

    def test_waits_count_toward_the_horizon_and_a_step_past_it_is_over_horizon(self):
        reply = "\n".join(["wait"] + ["move(red, target)"] * 5)
        parsed = pa.parse_robot(self.single, "r1", reply)
        self.assertEqual([p.reason for p in parsed], [None] * 5 + ["over_horizon"])
        self.assertEqual([p.wait for p in parsed], [True] + [False] * 5)
        reply = "\n".join(["move(red, target)"] * 5 + ["wait"])
        self.assertEqual(pa.parse_robot(self.single, "r1", reply)[-1].reason, "over_horizon")

    def test_a_step_in_which_every_robot_waits_has_no_requests_but_the_later_steps_do(self):
        plans, _ = pa.parse_leader(self.single, "r1: wait; move(red, target)\nr2: wait\nr3: wait")
        self.assertEqual(pa.step_requests(plans, 1), {})
        self.assertEqual(pa.step_requests(plans, 2), {"r1": {"colour": "red", "to": "target"}})
        self.assertEqual(pa.step_count(plans), 2)
        self.assertEqual(pa.step_count({}), 0)


class Intents(unittest.TestCase):
    def test_intent_lines_are_normalised(self):
        intents, rejects = pa.parse_intents("r1: deliver red\nr2: pass blue\n- r3: wait")
        self.assertEqual(intents, {"r1": "deliver red", "r2": "pass blue", "r3": "wait"})
        self.assertEqual(rejects, [])

    def test_bad_intent_lines_are_rejected(self):
        intents, rejects = pa.parse_intents("r1: carry red\nr2: deliver green")
        self.assertEqual(intents, {})
        self.assertEqual([(p.text, p.reason) for p in rejects],
                         [("r1: carry red", "syntax"), ("r2: deliver green", "syntax")])


class Prompts(unittest.TestCase):
    def test_prompt_header_and_board_round_trip(self):
        scene = scene_map(mode="single")
        block = pa.board_text(scene, board(scene, sample_boxes("single"), SAMPLE_REMAINING))
        prompt = pa.render_prompt("robot", block, robot="r2", horizon=4, intent="pass blue")
        fields = pa.parse_prompt(prompt)
        self.assertEqual((fields["role"], fields["robot"], fields["horizon"], fields["intent"]),
                         ("robot", "r2", 4, "pass blue"))
        self.assertEqual(fields["board"]["mode"], "single")
        self.assertEqual(fields["board"]["doors"][(1, 2)], "blue")

    def test_leader_prompt_has_no_robot_or_intent_line(self):
        scene = scene_map(mode="double")
        prompt = pa.render_prompt("leader", pa.board_text(scene, board(scene, sample_boxes("double"), SAMPLE_REMAINING)))
        fields = pa.parse_prompt(prompt)
        self.assertEqual((fields["role"], fields["robot"], fields["intent"]), ("leader", None, None))
        self.assertEqual(fields["horizon"], pa.HORIZON)

    def test_unknown_role_is_refused(self):
        with self.assertRaisesRegex(ValueError, "unknown role"):
            pa.render_prompt("boss", "BOARD 1x3")


EVIDENCE_REMAINING = {"r1": ["red"], "r2": [], "r3": ["blue", "red"]}
EVIDENCE_TEXT = [
    "BOARD 1x3 (three rooms in a row, room 1 is the west end). Door places: one shared place per door, capacity 1.",
    "ROOM 1 (robot r1): floor boxes: blue | sign wants: red",
    "ROOM 2 (robot r2): floor boxes: red | sign wants: none",
    "ROOM 3 (robot r3): floor boxes: red | sign wants: blue, red",
    "DOOR door[1,2]: empty",
    "DOOR door[2,3]: empty",
    "DELIVERED: none",
    "END BOARD",
]
EVIDENCE_REPLY = "r1: move(blue, door[1,2])\nr2: move(red, door[2,3])\nr3: move(red, target)"
# Required wording, written out here (not read from the module) so that a changed constant fails the tests.
GOAL_LINE = ("Match all boxes to their colour-coded targets: every box must end on the sign of a room whose sign wants "
             "its colour. Boxes reach other rooms only through door places.")
SINGLE_DOOR_LINE = "the board says one shared place per door, so either neighbouring room may use it."
DOUBLE_DOOR_LINE = "the board says two directed places per door, so only the room named first may use door[a,b]."
LABEL_FORMAT_LINE = ("Specify your action plan in this format: one line per robot, starting with its label rN: and "
                     "followed by that robot's actions separated by ';'.")
INTENT_LINE = "The INTENT line below is the central planner's intent for your robot this round."
FINAL_LINE = "Reply with only these lines."


def evidence_board(scene):
    """The sample board of the real cloud run: r1 floor blue, r2 floor red, r3 floor red, both doors empty."""
    boxes = [{"id": "a", "colour": "blue", "room": "r1"}, {"id": "b", "colour": "red", "room": "r2"},
             {"id": "c", "colour": "red", "room": "r3"}]
    return board(scene, boxes, EVIDENCE_REMAINING)


class PromptAlignment(unittest.TestCase):
    """The prompt wording ported from the 2D BoxNet2 prompts (PROMPT-ALIGNMENT.md), checked on the sample board."""

    def setUp(self):
        self.scene = scene_map(mode="single")
        self.block = pa.board_text(self.scene, evidence_board(self.scene))

    def prompts(self):
        return {"leader": pa.render_prompt("leader", self.block),
                "robot": pa.render_prompt("robot", self.block, robot="r1"),
                "intent": pa.render_prompt("intent", self.block),
                "mission robot": pa.render_prompt("robot", self.block, robot="r1", intent="pass blue")}

    def test_the_sample_board_is_the_evidence_text(self):
        self.assertEqual(self.block.splitlines(), EVIDENCE_TEXT)

    def test_every_prompt_states_the_goal_the_actions_the_own_room_target_and_the_reply_rule(self):
        for name, prompt in self.prompts().items():
            self.assertIn(GOAL_LINE, prompt, name)
            self.assertIn("move(<colour>, target) and move(<colour>, door[a,b])", prompt, name)
            self.assertIn("target is the sign of the robot's own room", prompt, name)
            self.assertIn(FINAL_LINE, prompt, name)

    def test_the_board_is_the_last_block_and_the_only_board(self):
        for name, prompt in self.prompts().items():
            self.assertTrue(prompt.endswith(self.block), name)
            self.assertEqual(prompt.count("BOARD 1x3"), 1, name)

    def test_leader_prompt_has_the_label_format_and_the_horizon_limit(self):
        prompt = pa.render_prompt("leader", self.block)
        self.assertIn(LABEL_FORMAT_LINE, prompt)
        self.assertIn("one line per robot, starting with its label rN:", prompt)
        self.assertIn("Plan at most 5 steps for each robot, in execution order; an action or a wait takes one step.", prompt)
        self.assertIn("The job may need more than 5 steps", prompt)
        self.assertIn("A robot may write wait for a step in which it does nothing, and its later actions keep their steps.",
                      prompt)
        self.assertNotIn("with no gaps", prompt)
        self.assertIn("Give every robot one line: a robot with no task next gets its label alone, rN:.", prompt)

    def test_robot_prompt_gives_the_idle_form_the_wait_and_the_horizon_limit(self):
        prompt = self.prompts()["robot"]
        self.assertIn("If the robot has nothing to do, reply with its label alone, rN:.", prompt)
        self.assertIn("or wait for a step in which the robot does nothing.", prompt)
        self.assertIn("Plan at most 5 steps, in execution order; an action or a wait takes one step.", prompt)

    def test_intent_prompt_has_the_intent_forms_and_the_horizon_limit(self):
        prompt = pa.render_prompt("intent", self.block)
        self.assertIn("Give every robot one intent for this round", prompt)
        self.assertIn("Each robot then plans at most 5 actions, in execution order.", prompt)
        self.assertIn("rN: deliver red, rN: pass blue, or rN: wait.", prompt)

    def test_only_the_mission_robot_prompt_explains_the_intent_line(self):
        prompts = self.prompts()
        self.assertIn(INTENT_LINE, prompts["mission robot"])
        self.assertIn("wait means reply with your label alone, rN:.", prompts["mission robot"])
        self.assertNotIn(INTENT_LINE, prompts["robot"])
        self.assertNotIn(INTENT_LINE, prompts["leader"])

    def test_header_keys_appear_once_and_only_where_the_role_needs_them(self):
        for name, prompt in self.prompts().items():
            lines = prompt.splitlines()

            def count(key):
                return sum(line.startswith(key + ": ") for line in lines)

            self.assertEqual((count("ROLE"), count("HORIZON")), (1, 1), name)
            self.assertEqual(count("ROBOT"), 0 if name in ("leader", "intent") else 1, name)
            self.assertEqual(count("INTENT"), 1 if name == "mission robot" else 0, name)

    def test_the_door_rule_follows_the_board_mode(self):
        double = scene_map(mode="double")
        double_prompt = pa.render_prompt("leader", pa.board_text(double, evidence_board(double)))
        self.assertIn(DOUBLE_DOOR_LINE, double_prompt)
        self.assertNotIn(SINGLE_DOOR_LINE, double_prompt)
        single_prompt = self.prompts()["leader"]
        self.assertIn(SINGLE_DOOR_LINE, single_prompt)
        self.assertNotIn(DOUBLE_DOOR_LINE, single_prompt)

    def test_a_robot_prompt_needs_its_robot(self):
        with self.assertRaisesRegex(ValueError, "needs the robot"):
            pa.render_prompt("robot", self.block)

    def test_the_example_lines_in_the_prompts_parse_without_rejections(self):
        prompt = self.prompts()
        for line in pa.LEADER_EXAMPLE:
            self.assertIn(line, prompt["leader"])
        plans, rejects = pa.parse_leader(self.scene, "\n".join(pa.LEADER_EXAMPLE))
        self.assertEqual(rejects, [])
        self.assertTrue(all(p.reason is None for rid in plans for p in plans[rid]))
        self.assertEqual(sum(p.wait for rid in plans for p in plans[rid]), 1)   # the leader example shows one wait
        for line in pa.ROBOT_EXAMPLE:
            self.assertIn(line, prompt["robot"])
        robot = pa.parse_robot(self.scene, "r1", "\n".join(pa.ROBOT_EXAMPLE))
        self.assertEqual([p.reason for p in robot], [None] * len(pa.ROBOT_EXAMPLE))
        for line in pa.INTENT_EXAMPLE:
            self.assertIn(line, prompt["intent"])
        intents, rejects = pa.parse_intents("\n".join(pa.INTENT_EXAMPLE))
        self.assertEqual(rejects, [])
        self.assertEqual(intents, {"r1": "deliver red", "r2": "pass blue", "r3": "wait"})

    def test_the_documented_leader_reply_parses_with_zero_rejections_on_the_sample_board(self):
        plans, rejects = pa.parse_leader(self.scene, EVIDENCE_REPLY)
        self.assertEqual(rejects, [])
        self.assertTrue(all(p.reason is None for rid in plans for p in plans[rid]))
        self.assertEqual({rid: len(plans[rid]) for rid in plans}, {"r1": 1, "r2": 1, "r3": 1})

    def test_the_documented_leader_reply_is_doable_on_the_sample_board(self):
        plans, _ = pa.parse_leader(self.scene, EVIDENCE_REPLY)
        perceived = dict(evidence_board(self.scene), pads={})
        requests, claimed = pa.step_requests(plans, 1), set()
        self.assertEqual(sorted(requests), ["r1", "r2", "r3"])
        for rid in sorted(requests):
            track, reason = rules.resolve(self.scene, perceived, rid, requests[rid], frozenset(claimed))
            self.assertIsNone(reason, rid)
            claimed.add(track["id"])

    def test_the_robot_and_intent_replies_parse_with_zero_rejections(self):
        parsed = pa.parse_robot(self.scene, "r1", "move(blue, door[1,2])")
        self.assertEqual([(p.reason, p.request) for p in parsed], [(None, {"colour": "blue", "to": "r2"})])
        intents, rejects = pa.parse_intents("r1: pass blue\nr2: wait\nr3: deliver red")
        self.assertEqual(rejects, [])
        self.assertEqual(intents, {"r1": "pass blue", "r2": "wait", "r3": "deliver red"})

    def test_the_idle_form_is_the_label_alone_and_adds_no_rejection(self):
        """A robot with nothing to do replies with its label alone (rN:). The label alone yields no segment, so the
        reply is never rejected, and it is never empty, which a model endpoint may refuse to return as content."""
        self.assertEqual(pa.parse_robot(self.scene, "r1", "r1:"), [])
        plans, rejects = pa.parse_leader(self.scene, "r1: move(red, target)\nr2:\nr3:")
        self.assertEqual(rejects, [])
        self.assertEqual([p.request for p in plans["r1"]], [{"colour": "red", "to": "target"}])
        self.assertEqual(plans["r2"], [])
        self.assertEqual(plans["r3"], [])


class EarlierRounds(unittest.TestCase):
    """The earlier-rounds block: 2D's executed history ported to rooms3 (PROMPT-ALIGNMENT.md, executed-history section)."""

    def setUp(self):
        self.scene = scene_map(mode="single")
        first = board(self.scene, sample_boxes("single"), SAMPLE_REMAINING)
        second = board(self.scene, [{"id": "b", "colour": "blue", "pad": "door_r1_r2"}], SAMPLE_REMAINING)
        # Round 1 moved a blue box onto door[1,2] (the outcome must not be printed) and r1's blue was refused.
        self.first = {"round": 1, "board_text": pa.board_text(self.scene, first),
                      "executed": [{"step": 1, "robot": "r1", "colour": "blue", "to": "r2", "outcome": "moved",
                                    "reason": None, "box": "b"}],
                      "rejections": [{"step": 1, "robot": "r1", "colour": "blue", "to": "target",
                                      "reason": "target_not_observed"}]}
        # Round 2 executed nothing; r2's red toward door[2,1] was refused because that place is full.
        self.second = {"round": 2, "board_text": pa.board_text(self.scene, second), "executed": [],
                       "rejections": [{"step": 1, "robot": "r2", "colour": "red", "to": "r1",
                                       "reason": "occupied_pad"}]}

    def test_round_one_has_no_block_and_its_prompt_is_unchanged(self):
        block = pa.board_text(self.scene, board(self.scene, sample_boxes("single"), SAMPLE_REMAINING))
        self.assertIsNone(pa.feedback_block(self.scene, []))
        for role, kwargs in (("leader", {}), ("intent", {}), ("robot", {"robot": "r1"})):
            prompt = pa.render_prompt(role, block, **kwargs)
            self.assertNotIn(pa.HISTORY_HEADING, prompt, role)
            self.assertEqual(prompt, pa.render_prompt(role, block, feedback=None, **kwargs), role)

    def test_the_block_gives_each_earlier_round_and_only_the_previous_rounds_rejections(self):
        self.assertEqual(pa.feedback_block(self.scene, [self.first]), "\n".join([
            "Earlier executed state and action pairs:",
            "State1: ROOM 1 (robot r1): floor boxes: red | sign wants: red; ROOM 2 (robot r2): floor boxes: none | "
            "sign wants: none; ROOM 3 (robot r3): floor boxes: blue | sign wants: blue, red; DOOR door[1,2]: blue; "
            "DOOR door[2,3]: empty; DELIVERED: red",
            'Action1: [{"r1": "move(blue, door[1,2])"}]',
            "",
            "Not doable now (rejected in the previous round, not carried out):",
            "r1 move(blue, target) (step 1): the sign in that robot's room does not want that colour (or is not seen).",
        ]))
        self.assertEqual(pa.feedback_block(self.scene, [self.first, self.second]), "\n".join([
            "Earlier executed state and action pairs:",
            "State1: ROOM 1 (robot r1): floor boxes: red | sign wants: red; ROOM 2 (robot r2): floor boxes: none | "
            "sign wants: none; ROOM 3 (robot r3): floor boxes: blue | sign wants: blue, red; DOOR door[1,2]: blue; "
            "DOOR door[2,3]: empty; DELIVERED: red",
            'Action1: [{"r1": "move(blue, door[1,2])"}]',
            "",
            "State2: ROOM 1 (robot r1): floor boxes: none | sign wants: red; ROOM 2 (robot r2): floor boxes: none | "
            "sign wants: none; ROOM 3 (robot r3): floor boxes: none | sign wants: blue, red; DOOR door[1,2]: blue; "
            "DOOR door[2,3]: empty; DELIVERED: none",
            "Action2: []",
            "",
            "Not doable now (rejected in the previous round, not carried out):",
            "r2 move(red, door[2,1]) (step 1): that door place already has a box.",
        ]))

    def test_a_round_with_nothing_to_report_still_gets_its_block(self):
        quiet = dict(self.second, rejections=[])
        text = pa.feedback_block(self.scene, [quiet])
        self.assertTrue(text.startswith(pa.HISTORY_HEADING + "\n"))
        self.assertTrue(text.endswith("Not doable now (rejected in the previous round, not carried out):\nnone."))

    def test_every_rejection_code_of_the_rules_has_its_plain_meaning(self):
        self.assertEqual(pa.REASON_TEXT["target_not_observed"],
                         "the sign in that robot's room does not want that colour (or is not seen)")
        self.assertEqual(pa.REASON_TEXT["occupied_pad"], "that door place already has a box")
        self.assertEqual(pa.REASON_TEXT["box_not_observed"], "no box of that colour is seen where the robot can reach")
        self.assertEqual(pa.REASON_TEXT["already_at_destination"], "the box is already there")
        rules_codes = {"box_not_observed", "box_claimed", "target_not_observed", "not_a_neighbour",
                       "already_at_destination", "occupied_pad", "pad_reserved"}
        self.assertLessEqual(rules_codes, set(pa.REASON_TEXT))
        for code, text in pa.REASON_TEXT.items():
            log = dict(self.first, rejections=[{"step": 1, "robot": "r1", "colour": "red", "to": "target",
                                                "reason": code}])
            self.assertIn(text + ".", pa.feedback_block(self.scene, [log]), code)

    def test_an_unknown_code_is_printed_not_refused(self):
        log = dict(self.first, rejections=[{"step": 1, "robot": "r1", "colour": "red", "to": "target",
                                            "reason": "novel_code"}])
        self.assertIn("r1 move(red, target) (step 1): not carried out (reason code novel_code).",
                      pa.feedback_block(self.scene, [log]))

    def test_every_prompt_kind_carries_the_block_before_the_board_and_the_real_board_still_parses(self):
        block = pa.board_text(self.scene, board(self.scene, [], SAMPLE_REMAINING))
        feedback = pa.feedback_block(self.scene, [self.first, self.second])
        for line in feedback.splitlines():
            self.assertFalse(line.startswith(("ROLE: ", "ROBOT: ", "HORIZON: ", "INTENT: ")), line)
            self.assertNotIn("BOARD 1x3", line)
        cases = (("leader", {}), ("intent", {}), ("robot", {"robot": "r1"}),
                 ("robot", {"robot": "r2", "intent": "pass blue"}))
        for role, kwargs in cases:
            prompt = pa.render_prompt(role, block, feedback=feedback, **kwargs)
            self.assertIn(feedback, prompt, role)
            self.assertLess(prompt.index(feedback), prompt.index("Current board:"), role)
            self.assertTrue(prompt.endswith(block), role)
            self.assertEqual(prompt.count("BOARD 1x3"), 1, role)
            parsed = pa.parse_prompt(prompt)
            self.assertEqual((parsed["role"], parsed["board"]), (role, pa.parse_board_text(block)), role)


if __name__ == "__main__":
    unittest.main()
