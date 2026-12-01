"""Which body a grasp judgement reads, and the rejection of a camera track no body matches. Fakes only, no MuJoCo.

The fixtures follow the 2026-11-30 cloud pilot: three rooms in a row, one box in each, r3 asked to deliver the red box in
room 3, and a witness that reads the grasping robot's finger force on every box.
"""
import importlib.util
import json
from pathlib import Path
import unittest

from rooms3 import doors, judged, planner_adapter as pa, rules

SCENES = Path(__file__).resolve().parents[1] / "scenes"
ROBOTS = ("r1", "r2", "r3")
# The pilot's r3 saw its delivered red box 6.8 cm further out than the referee did, outside the sign area's edge.
DELIVERED_XY, CAMERA_XY = (2.6765, -1.2594), (2.6882, -1.3278)


def scene_map(seed=3, mode="single"):
    raw = json.loads((SCENES / f"seed-{seed}" / "map.json").read_bytes())
    return doors.to_single(raw) if mode == "single" else raw


def measures(scene, forces=None, moved=None):
    """One measurement per box in scene order: where the scene starts it (or `moved`), with the fingers' forces
    {(robot, body): [left, right]} (zero elsewhere)."""
    out = []
    for box in scene["boxes"]:
        x, y = (moved or {}).get(box["id"], box["start"][:2])
        out.append({"body": box["id"], "x": x, "y": y,
                    "finger_n": {r: list((forces or {}).get((r, box["id"]), [0., 0.])) for r in ROBOTS}})
    return out


class JudgedBody(unittest.TestCase):
    def setUp(self):
        self.scene = scene_map(3, "double")
        self.r3_track = [2.69, -0.21]   # the camera track r3 was sent to: its own box in room 3

    def test_the_boxes_are_in_three_different_rooms(self):
        self.assertEqual([(b["id"], b["room"]) for b in self.scene["boxes"]],
                         [("box_01", "r1"), ("box_02", "r2"), ("box_03", "r3")])

    def test_with_no_contact_the_judged_body_is_the_one_at_r3s_selected_track_not_the_first_box(self):
        p = judged.pick(measures(self.scene), "r3", self.r3_track)
        self.assertEqual(p["body"], "box_03")
        self.assertGreater(p["x"], 1.3)   # in room 3

    def test_the_old_tie_break_named_box_01_in_room_1_when_nothing_was_touched(self):
        """Without a focus the rule is the one the cloud pilot ran: every force is 0.0, so the first body wins."""
        p = judged.pick(measures(self.scene), "r3")
        self.assertEqual((p["body"], p["x"] < 0), ("box_01", True))

    def test_the_selected_track_decides_among_untouched_boxes_wherever_the_boxes_are(self):
        # box_01 was carried to the r2-r3 door place and box_02 stands in room 2: the track still names box_03's place.
        moved = {"box_01": self.scene["pads"]["r2_r3"]["xy"], "box_02": [0.4, 0.3]}
        self.assertEqual(judged.pick(measures(self.scene, moved=moved), "r3", self.r3_track)["body"], "box_03")
        place = self.scene["pads"]["r2_r3"]["xy"]
        self.assertEqual(judged.pick(measures(self.scene, moved=moved), "r3", place)["body"], "box_01")

    def test_finger_contact_still_decides_so_a_lift_of_another_box_is_reported_as_that_box(self):
        both = {("r3", "box_02"): [2.1, 2.3]}
        p = judged.pick(measures(self.scene, forces=both), "r3", self.r3_track)
        self.assertEqual(p["body"], "box_02")   # rules.settle then reports grasp_identity: box_02 is not box_03

    def test_a_box_one_finger_touches_beats_untouched_boxes_but_not_a_bilateral_one(self):
        one = {("r3", "box_02"): [1.0, 0.0]}
        self.assertEqual(judged.pick(measures(self.scene, forces=one), "r3", self.r3_track)["body"], "box_02")
        both = {("r3", "box_02"): [1.0, 0.0], ("r3", "box_03"): [0.6, 0.7]}
        self.assertEqual(judged.pick(measures(self.scene, forces=both), "r3", self.r3_track)["body"], "box_03")

    def test_only_the_grasping_robots_fingers_count(self):
        other = {("r2", "box_01"): [3.0, 3.0]}
        self.assertEqual(judged.pick(measures(self.scene, forces=other), "r3", self.r3_track)["body"], "box_03")

    def test_no_measurement_is_an_error(self):
        with self.assertRaises(ValueError):
            judged.pick([], "r3", self.r3_track)


def boards(scene, referee_boxes, camera_boxes, remaining):
    def board(boxes):
        items = [dict({"on_floor": True, "delivered": False, "room": None, "pad": None}, **b) for b in boxes]
        pads = {name: sum(i["pad"] == name for i in items) for name in scene["pads"]}
        return {"boxes": items, "remaining_targets": remaining, "pads": pads,
                "delivered": sum(i["delivered"] for i in items)}
    return board(camera_boxes), board(referee_boxes)


class UnmatchedTrack(unittest.TestCase):
    """The pilot's 17 unmatched moves: a camera track on the floor, the referee's body already delivered."""

    def setUp(self):
        self.scene = scene_map(3)
        self.remaining = {"r1": ["red"], "r2": [], "r3": ["blue", "red"]}
        self.request = {"colour": "red", "to": "target"}

    def plan(self, referee_delivered, requests=None, radius=.25):
        track = {"id": "r3-track-0", "colour": "red", "xy": list(CAMERA_XY), "room": "r3"}
        body = {"id": "box_03", "colour": "red", "xy": list(DELIVERED_XY), "room": "r3",
                "delivered": referee_delivered}
        perceived, truth = boards(self.scene, [body], [track], self.remaining)
        return rules.plan_round(self.scene, {"perceived": perceived, "referee": truth},
                                requests or {"r3": self.request},
                                lambda t, referee: rules.referee_match(referee, t, radius), list(self.scene["rooms"]))

    def test_a_track_over_a_delivered_body_is_rejected_before_any_motor_stage(self):
        rows, assignments = self.plan(referee_delivered=True)
        self.assertEqual(assignments, {})
        row = rows["r3"]
        self.assertEqual((row["status"], row["reason"], row["expected_body"]), ("not_doable", "box_unmatched", None))
        self.assertEqual(row["track"]["id"], "r3-track-0")   # kept for the log

    def test_the_same_track_over_a_free_body_is_assigned_with_that_body(self):
        rows, assignments = self.plan(referee_delivered=False)
        self.assertEqual(sorted(assignments), ["r3"])
        self.assertEqual((rows["r3"]["status"], rows["r3"]["expected_body"]), ("not_doable", "box_03"))
        self.assertNotIn("reason", rows["r3"])

    def test_a_track_farther_than_the_identity_radius_from_every_body_is_rejected(self):
        rows, assignments = self.plan(referee_delivered=False, radius=.05)   # the pilot's tracks were 5-12 cm off
        self.assertEqual((assignments, rows["r3"]["reason"]), ({}, "box_unmatched"))

    def test_an_unmatched_track_is_not_claimed_and_other_robots_still_act(self):
        track = {"id": "r3-track-0", "colour": "red", "xy": list(CAMERA_XY), "room": "r3"}
        r2 = {"id": "r2-track-0", "colour": "red", "xy": [0.0, -0.21], "room": "r2"}
        bodies = [{"id": "box_03", "colour": "red", "xy": list(DELIVERED_XY), "room": "r3", "delivered": True},
                  {"id": "box_02", "colour": "red", "xy": [0.0, -0.21], "room": "r2"}]
        perceived, truth = boards(self.scene, bodies, [track, r2], {"r1": [], "r2": ["red"], "r3": ["red"]})
        rows, assignments = rules.plan_round(
            self.scene, {"perceived": perceived, "referee": truth},
            {"r2": self.request, "r3": self.request},
            lambda t, referee: rules.referee_match(referee, t, .25), list(self.scene["rooms"]))
        self.assertEqual(sorted(assignments), ["r2"])
        self.assertEqual((rows["r2"]["expected_body"], rows["r3"]["reason"]), ("box_02", "box_unmatched"))

    def test_a_request_for_a_box_in_another_room_is_still_refused_by_resolve_before_identity_is_asked(self):
        # r3 cannot reach a blue box that waits in room 1: resolve says so, and identify is never called.
        blue = {"id": "box_01", "colour": "blue", "xy": [-2.65, -0.21], "room": "r1"}
        perceived, truth = boards(self.scene, [blue], [dict(blue, id="r1-track-0")], self.remaining)
        asked = []
        rows, assignments = rules.plan_round(self.scene, {"perceived": perceived, "referee": truth},
                                             {"r3": {"colour": "blue", "to": "target"}},
                                             lambda t, referee: asked.append(t) or "x", list(self.scene["rooms"]))
        self.assertEqual((assignments, rows["r3"]["reason"], asked), ({}, "box_not_observed", []))

    def test_the_code_stays_out_of_the_planners_prompt_and_in_the_log(self):
        self.assertIn(rules.UNMATCHED, rules.REFEREE_ONLY_REASONS)
        self.assertNotIn(rules.UNMATCHED, pa.REASON_TEXT)
        board = {"boxes": [], "remaining_targets": self.remaining, "delivered": 0}
        log = {"round": 1, "board_text": pa.board_text(self.scene, board), "executed": [],
               "rejections": [{"step": 1, "robot": "r3", "colour": "red", "to": "target", "reason": rules.UNMATCHED}]}
        text = pa.feedback_block(self.scene, [log])
        self.assertTrue(text.endswith("(rejected in the previous round, not carried out):\nnone."))
        self.assertNotIn(rules.UNMATCHED, text)
        self.assertIn("Action1: []", text)   # unlike an executed failed grasp, the request is not in the history either
        failed = dict(log, rejections=[], executed=[{"step": 1, "robot": "r3", "colour": "red", "to": "target",
                                                     "outcome": "executed_failed", "reason": "grasp_failed",
                                                     "box": "box_03"}])
        self.assertIn('Action1: [{"r3": "move(red, target)"}]', pa.feedback_block(self.scene, [failed]))
        mixed = dict(log, rejections=log["rejections"] + [
            {"step": 1, "robot": "r2", "colour": "red", "to": "r1", "reason": "occupied_pad"}])
        text = pa.feedback_block(self.scene, [mixed])
        self.assertIn("r2 move(red, door[2,1]) (step 1): that door place already has a box.", text)
        self.assertNotIn("r3 move", text)


@unittest.skipUnless(importlib.util.find_spec("handover"), "steps.run_step imports the hand-over package")
class RunStepDoesNotDrive(unittest.TestCase):
    """steps.run_step with test_r2's fixture backend: an unmatched request never reaches backend.move."""

    def test_the_pilots_delivered_box_seen_outside_the_sign_edge_starts_no_motor_stage(self):
        from rooms3 import steps
        from rooms3.tests import test_r2
        f = test_r2.Fixture(3)   # box_03 is red, in room 3, as in the pilot
        f.positions["box_03"] = test_r2.witness(*DELIVERED_XY)   # inside r3's sign area for the referee
        f.views["r3"]["entries"] = [f.track("red", *CAMERA_XY)]   # 5 mm outside it for the camera
        self.assertTrue(next(b for b in f.referee()[0]["boxes"] if b["id"] == "box_03")["delivered"])
        result = steps.run_step(f.scene, {"r3": {"colour": "red", "to": "target"}}, f)
        row = result["actions"]["r3"]
        self.assertEqual((row["status"], row["reason"]), ("not_doable", "box_unmatched"))
        self.assertEqual((f.calls, f.recovered), ([], []))
        self.assertEqual(result["after"]["referee"]["delivered"], 1)

    def test_the_same_request_on_an_undelivered_box_still_runs_its_motor_stage(self):
        from rooms3 import steps
        from rooms3.tests import test_r2
        f = test_r2.Fixture(3)
        f.endpoints["r3"] = ("box_03", [2.65, -1.0], None)
        steps.run_step(f.scene, {"r3": {"colour": "red", "to": "target"}}, f)
        self.assertEqual([c[0] for c in f.calls], ["r3"])


if __name__ == "__main__":
    unittest.main()
