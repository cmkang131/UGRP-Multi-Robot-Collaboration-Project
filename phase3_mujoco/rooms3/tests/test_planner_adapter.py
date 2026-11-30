"""Text planner adapter: board text, action replies, intents and prompts. Pure logic, no MuJoCo."""
import json
from pathlib import Path
import unittest

from rooms3 import doors, planner_adapter as pa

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


if __name__ == "__main__":
    unittest.main()
