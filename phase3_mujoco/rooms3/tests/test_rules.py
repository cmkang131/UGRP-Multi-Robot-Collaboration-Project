"""Request rules of one synchronous step: collect, forward, occupancy and settlement. Pure logic, no MuJoCo."""
import json
from pathlib import Path
import unittest

from rooms3 import doors, rules

SCENES = Path(__file__).resolve().parents[1] / "scenes"


def single_map(seed=3):
    return doors.to_single(json.loads((SCENES / f"seed-{seed}" / "map.json").read_bytes()))


def board(scene, boxes, remaining=None):
    """A perceived or referee board in the keys that rules.py reads. Targets default to the map's signs."""
    if remaining is None:
        remaining = {rid: list(scene["signs"][str(scene["rooms"][rid]["sign"])]["targets"])
                     for rid in scene["rooms"]}
    items = [dict({"on_floor": True, "delivered": False, "room": None, "pad": None}, **b) for b in boxes]
    pads = {name: 0 for name in scene["pads"]}
    for item in items:
        if item["pad"]:
            pads[item["pad"]] += 1
    return {"boxes": items, "remaining_targets": remaining, "pads": pads,
            "delivered": sum(item["delivered"] for item in items)}


def identify(track, truth):
    return track["id"]


class Resolve(unittest.TestCase):
    def setUp(self):
        self.scene = single_map()
        # r1 holds a red box; a blue box waits on the r1-r2 place; r1 needs red, r2 needs blue.
        self.start = board(self.scene, [
            {"id": "a", "colour": "red", "room": "r1"},
            {"id": "b", "colour": "blue", "pad": "door_r1_r2"},
        ], remaining={"r1": ["red"], "r2": ["blue"], "r3": []})

    def test_a_robot_takes_its_own_box(self):
        track, reason = rules.resolve(self.scene, self.start, "r1", {"colour": "red", "to": "target"})
        self.assertEqual((track["id"], reason), ("a", None))

    def test_both_neighbours_of_a_shared_place_may_collect_from_it(self):
        track, reason = rules.resolve(self.scene, self.start, "r2", {"colour": "blue", "to": "target"})
        self.assertEqual((track["id"], reason), ("b", None))
        blue_needed_by_r1 = board(self.scene, [{"id": "b", "colour": "blue", "pad": "door_r1_r2"}],
                                  remaining={"r1": ["blue"], "r2": [], "r3": []})
        track, reason = rules.resolve(self.scene, blue_needed_by_r1, "r1", {"colour": "blue", "to": "target"})
        self.assertEqual((track["id"], reason), ("b", None))

    def test_a_forward_picks_from_one_shared_place_and_sets_down_on_the_other(self):
        free_door = board(self.scene, [{"id": "b", "colour": "blue", "pad": "door_r1_r2"}])
        track, reason = rules.resolve(self.scene, free_door, "r2", {"colour": "blue", "to": "r3"})
        self.assertEqual((track["id"], reason), ("b", None))

    def test_a_robot_cannot_reach_a_place_that_is_not_its_own_door(self):
        track, reason = rules.resolve(self.scene, self.start, "r3", {"colour": "blue", "to": "target"})
        self.assertEqual((track, reason), (None, "box_not_observed"))

    def test_a_box_already_on_the_requested_place_is_reported_as_already_there(self):
        track, reason = rules.resolve(self.scene, self.start, "r2", {"colour": "blue", "to": "r1"})
        self.assertEqual((track, reason), (None, "already_at_destination"))

    def test_an_occupied_place_refuses_a_placement_from_the_floor(self):
        free_door = board(self.scene, [{"id": "a", "colour": "red", "room": "r1"}])
        self.assertEqual(rules.resolve(self.scene, free_door, "r1", {"colour": "red", "to": "r2"})[1], None)
        blocked = board(self.scene, [{"id": "a", "colour": "red", "room": "r1"},
                                     {"id": "b", "colour": "blue", "pad": "door_r1_r2"}])
        self.assertEqual(rules.resolve(self.scene, blocked, "r1", {"colour": "red", "to": "r2"}),
                         (None, "occupied_pad"))

    def test_a_robot_prefers_its_own_floor_box_to_a_shared_place_box(self):
        both = board(self.scene, [{"id": "a", "colour": "red", "room": "r1"},
                                  {"id": "x", "colour": "red", "pad": "door_r1_r2"}])
        track, _ = rules.resolve(self.scene, both, "r1", {"colour": "red", "to": "target"})
        self.assertEqual(track["id"], "a")

    def test_non_neighbour_and_missing_targets_are_reported(self):
        self.assertEqual(rules.resolve(self.scene, self.start, "r1", {"colour": "red", "to": "r3"}),
                         (None, "not_a_neighbour"))
        no_red_target = board(self.scene, [{"id": "a", "colour": "red", "room": "r1"}],
                              remaining={"r1": [], "r2": [], "r3": []})
        self.assertEqual(rules.resolve(self.scene, no_red_target, "r1", {"colour": "red", "to": "target"}),
                         (None, "target_not_observed"))


class PlanRound(unittest.TestCase):
    def setUp(self):
        self.scene = single_map()
        self.robots = list(self.scene["rooms"])

    def plan(self, boxes, requests, *, remaining=None, referee=None):
        perceived = board(self.scene, boxes, remaining)
        truth = board(self.scene, boxes, remaining) if referee is None else referee
        return rules.plan_round(self.scene, {"perceived": perceived, "referee": truth}, requests,
                                identify, self.robots)

    def test_two_robots_cannot_take_the_same_shared_box_in_one_step(self):
        boxes = [{"id": "b", "colour": "blue", "pad": "door_r1_r2"}]
        rows, assignments = self.plan(boxes, {"r1": {"colour": "blue", "to": "target"},
                                              "r2": {"colour": "blue", "to": "r3"}},
                                      remaining={"r1": ["blue"], "r2": [], "r3": []})
        self.assertEqual(sorted(assignments), ["r1"])
        self.assertEqual(rows["r2"]["reason"], "box_claimed")

    def test_two_robots_cannot_set_down_on_the_same_place_in_one_step(self):
        boxes = [{"id": "a", "colour": "red", "room": "r1"}, {"id": "c", "colour": "blue", "room": "r2"}]
        rows, assignments = self.plan(boxes, {"r1": {"colour": "red", "to": "r2"},
                                              "r2": {"colour": "blue", "to": "r1"}})
        self.assertEqual(sorted(assignments), ["r1"])
        self.assertEqual(rows["r2"]["reason"], "pad_reserved")

    def test_a_place_occupied_at_the_start_of_the_step_refuses_the_placement(self):
        boxes = [{"id": "a", "colour": "red", "room": "r1"}, {"id": "b", "colour": "blue", "pad": "door_r1_r2"}]
        rows, assignments = self.plan(boxes, {"r1": {"colour": "red", "to": "r2"}})
        self.assertEqual(assignments, {})
        self.assertEqual(rows["r1"]["reason"], "occupied_pad")

    def test_the_referee_check_uses_the_referee_board_not_the_perception(self):
        perceived_boxes = [{"id": "a", "colour": "red", "room": "r1"}]
        referee = board(self.scene, [{"id": "a", "colour": "red", "room": "r1"},
                                     {"id": "b", "colour": "blue", "pad": "door_r1_r2"}])
        perceived = board(self.scene, perceived_boxes)
        rows, assignments = rules.plan_round(self.scene, {"perceived": perceived, "referee": referee},
                                             {"r1": {"colour": "red", "to": "r2"}}, identify, self.robots)
        self.assertEqual(assignments, {})
        self.assertEqual(rows["r1"]["reason"], "occupied_pad")

    def test_a_forward_and_a_delivery_in_one_step_are_both_assigned(self):
        boxes = [{"id": "b", "colour": "blue", "pad": "door_r1_r2"}, {"id": "c", "colour": "red", "room": "r3"}]
        rows, assignments = self.plan(boxes, {"r2": {"colour": "blue", "to": "r3"},
                                              "r3": {"colour": "red", "to": "target"}})
        self.assertEqual(sorted(assignments), ["r2", "r3"])
        self.assertEqual((rows["r2"]["track"]["id"], rows["r3"]["track"]["id"]), ("b", "c"))


class Settle(unittest.TestCase):
    def setUp(self):
        self.scene = single_map()
        self.requests = {"r2": {"colour": "blue", "to": "r3"}}

    def settled(self, pad):
        rows = {"r2": {"requested": self.requests["r2"], "status": "executed_failed", "expected_body": "b",
                       "lifted_body": "b"}}
        after = {"referee": board(self.scene, [{"id": "b", "colour": "blue", "pad": pad}])}
        rules.settle(self.scene, rows, self.requests, {"r2": {}}, after)
        return rows["r2"]

    def test_a_box_that_lands_on_the_requested_shared_place_is_moved(self):
        row = self.settled("door_r2_r3")
        self.assertEqual(row["status"], "moved")
        self.assertTrue(row["landed_as_requested"])

    def test_a_box_that_stays_where_it_was_is_a_missed_landing(self):
        row = self.settled("door_r1_r2")
        self.assertEqual((row["status"], row["reason"]), ("executed_failed", "missed_landing"))


if __name__ == "__main__":
    unittest.main()
