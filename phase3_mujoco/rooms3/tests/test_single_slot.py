"""Single shared door place on the physical path: conversion, scene geometry, perception and the stepper.

These checks import the scene builder, the board and the stepper, which need the hand-over package (`handover`).
The package is not part of this copy, so the tests skip when it is missing. The pure rules are tested in
test_doors.py and test_rules.py.
"""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

from rooms3 import doors

SCENES = Path(__file__).resolve().parents[1] / "scenes"
HAVE_HANDOVER = importlib.util.find_spec("handover") is not None
SOURCE = {"0.5_0.5": ["box_blue", "target_red"], "0.5_1.5": ["box_red"],
          "0.5_2.5": ["target_blue", "box_red", "target_red"]}

if HAVE_HANDOVER:
    from rooms3 import board, maps, steps
    from rooms3.scene import build_rooms


def scene_map(seed=3):
    return json.loads((SCENES / f"seed-{seed}" / "map.json").read_bytes())


def witness(x, y):
    return {"x": x, "y": y, "tilt_deg": 0., "speed_m_s": 0., "clearance_m": 0.,
            "finger_n": {r: [0., 0.] for r in ("r1", "r2", "r3")}}


def track(colour, x, y):
    return {"kind": {"red": "red", "blue": "cyan"}[colour], "x": x, "y": y}


def write_registry(root):
    """A one-map source registry with the same board as seed 3, written under a temporary root."""
    folder = root / "r1" / "1x3"
    folder.mkdir(parents=True)
    data = json.dumps(SOURCE).encode()
    (folder / "env3.json").write_bytes(data)
    (folder / "manifest.json").write_text(json.dumps({"env3.json": hashlib.sha256(data).hexdigest()}))
    return root


@unittest.skipUnless(HAVE_HANDOVER, "needs the hand-over package")
class Conversion(unittest.TestCase):
    def convert_both(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = write_registry(Path(tmp))
            double = maps.convert(3, registry=registry)
            single = maps.convert(3, maps.Rules(door_slots="single"), registry=registry)
        return double, single

    def test_single_conversion_equals_the_double_map_with_its_two_places_merged(self):
        double, single = self.convert_both()
        self.assertEqual(doors.to_single(double), single)
        self.assertEqual(set(single["pads"]), {"door_r1_r2", "door_r2_r3"})
        self.assertEqual(single["rules"]["pad_capacity"], 1)

    def test_single_places_sit_at_the_door_centre_and_their_tape_stays_inside_the_opening(self):
        _, single = self.convert_both()
        world = ET.Element("worldbody")
        ET.SubElement(world, "geom", name="floor", size="1 1 1")
        build_rooms(world, single)
        half_opening = single["rules"]["door_width"] / 2
        for name, pad in single["pads"].items():
            self.assertEqual(pad["xy"][1], 0.0)
            tape = [g for g in world.findall("geom") if g.get("name", "").startswith(f"pad_{name}_")]
            self.assertEqual(len(tape), 4)
            for geom in tape:
                _, y, _ = (float(v) for v in geom.get("pos").split())
                _, half_y, _ = (float(v) for v in geom.get("size").split())
                self.assertLess(abs(y) + half_y, half_opening)

    def test_rules_reject_a_shared_place_that_holds_more_than_one_box_or_does_not_fit(self):
        with self.assertRaisesRegex(ValueError, "pad capacity must be 1"):
            maps.Rules(door_slots="single", pad_capacity=2)
        with self.assertRaisesRegex(ValueError, "door_slots must be"):
            maps.Rules(door_slots="triple")
        with self.assertRaisesRegex(ValueError, "one centred pad"):
            maps.Rules(door_slots="single", door_width=0.2)
        maps.Rules(door_slots="single", door_width=0.25)  # fits: the place radius is 0.10 m


@unittest.skipUnless(HAVE_HANDOVER, "needs the hand-over package")
class Perception(unittest.TestCase):
    def setUp(self):
        self.scene = doors.to_single(scene_map(3))

    def test_a_shared_place_belongs_to_no_room_and_a_floor_point_belongs_to_its_room(self):
        self.assertEqual(board.location(self.scene, -1.325, 0.0), (None, "door_r1_r2"))
        self.assertEqual(board.location(self.scene, -2.0, 0.3), ("r1", None))

    def test_a_box_on_a_shared_place_is_counted_on_that_place_and_in_no_room(self):
        witnesses = {"box_01": witness(-1.325, 0.0), "box_02": witness(0.0, -0.21),
                     "box_03": witness(2.65, -0.21)}
        referee = board.referee_board(self.scene, witnesses)
        on_place = referee["boxes"][0]
        self.assertEqual((on_place["room"], on_place["pad"], on_place["on_floor"]), (None, "door_r1_r2", True))
        self.assertEqual(referee["pads"]["door_r1_r2"], 1)
        self.assertEqual(referee["cells"]["0.5_0.5"], ["target_red"])  # the sign still wants red; the box is no room's

    def test_two_neighbours_seeing_the_same_shared_box_give_one_perceived_box(self):
        views = {"r1": {"pose": [0, 0, 0], "entries": [track("red", -1.325, 0.0)], "sign_ids": []},
                 "r2": {"pose": [0, 0, 0], "entries": [track("red", -1.325, 0.0)], "sign_ids": []},
                 "r3": {"pose": None, "entries": [], "sign_ids": []}}
        perceived = board.camera_board(self.scene, views)
        self.assertEqual([(b["id"], b["room"], b["pad"]) for b in perceived["boxes"]],
                         [("r1-place-0", None, "door_r1_r2")])


@unittest.skipUnless(HAVE_HANDOVER, "needs the hand-over package")
class Stepper(unittest.TestCase):
    """Scripted motor effects: each request moves its box to the place the test names."""

    class Backend:
        identity_radius = .25

        def __init__(self, scene):
            self.scene = scene
            self.positions = {b["id"]: witness(*b["start"][:2]) for b in scene["boxes"]}
            self.views = {rid: {"pose": [0, 0, 0], "sign_ids": [room["sign"]],
                                "entries": [track(b["colour"], *b["start"][:2]) for b in scene["boxes"]
                                            if b["room"] == rid]}
                          for rid, room in scene["rooms"].items()}
            self.endpoints, self.calls = {}, []

        def observe(self):
            return board.camera_board(self.scene, self.views), copy.deepcopy(self.views)

        def referee(self):
            return board.referee_board(self.scene, self.positions), copy.deepcopy(self.positions)

        def move(self, rid, track_seen, dest):
            self.calls.append((rid, track_seen["id"], dest))
            body, point = self.endpoints[rid]
            self.positions[body] = witness(*point)
            return body

        def recover(self, rid):
            raise AssertionError("no injected failures in these scripts")

    def setUp(self):
        self.scene = doors.to_single(scene_map(3))
        self.door1 = self.scene["pads"]["door_r1_r2"]["xy"]
        self.door2 = self.scene["pads"]["door_r2_r3"]["xy"]
        self.backend = self.Backend(self.scene)

    def test_a_forward_picks_from_one_shared_place_and_sets_down_on_the_other_in_one_action(self):
        self.backend.endpoints["r1"] = ("box_01", self.door1)
        first = steps.run_step(self.scene, {"r1": {"colour": "blue", "to": "r2"}}, self.backend)
        self.assertEqual(first["actions"]["r1"]["status"], "moved")

        self.backend.views["r1"]["entries"] = []
        self.backend.views["r2"]["entries"] = [track("blue", *self.door1)]
        self.backend.endpoints["r2"] = ("box_01", self.door2)
        second = steps.run_step(self.scene, {"r2": {"colour": "blue", "to": "r3"}}, self.backend)
        row = second["actions"]["r2"]
        self.assertEqual((row["status"], row["track"]["pad"]), ("moved", "door_r1_r2"))
        self.assertEqual(second["after"]["referee"]["pads"]["door_r2_r3"], 1)
        self.assertEqual(second["after"]["referee"]["pads"]["door_r1_r2"], 0)
        self.assertEqual([c[0] for c in self.backend.calls], ["r1", "r2"])

    def test_a_neighbour_collects_a_shared_box_into_its_room_and_delivers_it_to_its_sign(self):
        self.backend.positions["box_02"] = witness(*self.door1)
        self.backend.views["r1"]["entries"] = [track("red", *self.door1)]
        area = self.scene["signs"]["11"]["area"]
        self.backend.endpoints["r1"] = ("box_02", ((area[0] + area[1]) / 2, (area[2] + area[3]) / 2))
        result = steps.run_step(self.scene, {"r1": {"colour": "red", "to": "target"}}, self.backend)
        self.assertEqual(result["actions"]["r1"]["status"], "moved")
        self.assertTrue(result["after"]["referee"]["boxes"][1]["delivered"])

    def test_a_placement_onto_an_occupied_shared_place_is_refused_before_any_motor_stage(self):
        self.backend.positions["box_01"] = witness(*self.door1)
        self.backend.views["r1"]["entries"] = [track("red", -2.65, -0.21), track("blue", *self.door1)]
        result = steps.run_step(self.scene, {"r1": {"colour": "red", "to": "r2"}}, self.backend)
        self.assertEqual((result["actions"]["r1"]["status"], result["actions"]["r1"]["reason"]),
                         ("not_doable", "occupied_pad"))
        self.assertEqual(self.backend.calls, [])

    def test_two_neighbours_cannot_both_set_down_on_the_shared_place_in_one_step(self):
        self.backend.endpoints["r1"] = ("box_01", self.door1)
        result = steps.run_step(self.scene, {"r1": {"colour": "blue", "to": "r2"},
                                             "r2": {"colour": "red", "to": "r1"}}, self.backend)
        self.assertEqual(result["actions"]["r1"]["status"], "moved")
        self.assertEqual((result["actions"]["r2"]["status"], result["actions"]["r2"]["reason"]),
                         ("not_doable", "pad_reserved"))
        self.assertEqual([c[0] for c in self.backend.calls], ["r1"])


@unittest.skipUnless(HAVE_HANDOVER, "needs the hand-over package")
class Picture(unittest.TestCase):
    def test_the_floor_plan_draws_a_shared_place_without_direction_fields(self):
        from rooms3.picture import draw
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "map.png"
            draw(doors.to_single(scene_map(3)), out)
            self.assertEqual(out.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")


if __name__ == "__main__":
    unittest.main()
