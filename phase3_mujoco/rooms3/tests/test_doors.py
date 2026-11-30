"""Door places for rooms in a row: naming, sides and the single-place conversion. Pure logic, no MuJoCo."""
import copy
import json
from pathlib import Path
import unittest

from rooms3 import doors

SCENES = Path(__file__).resolve().parents[1] / "scenes"


def scene(seed=3):
    return json.loads((SCENES / f"seed-{seed}" / "map.json").read_bytes())


class DoorPlaces(unittest.TestCase):
    def test_maps_without_the_key_are_double_and_keep_directed_names(self):
        double = scene()
        self.assertEqual(doors.mode(double), "double")
        self.assertEqual(doors.slot_name(double, "r1", "r2"), "r1_r2")
        self.assertEqual(doors.slot_name(double, "r2", "r1"), "r2_r1")
        self.assertEqual(doors.shared_slots_of(double, "r2"), [])

    def test_single_places_are_shared_by_both_neighbours(self):
        single = doors.to_single(scene())
        self.assertEqual(doors.mode(single), "single")
        self.assertEqual(doors.slot_name(single, "r1", "r2"), "door_r1_r2")
        self.assertEqual(doors.slot_name(single, "r2", "r1"), "door_r1_r2")
        self.assertEqual(doors.slot_name(single, "r3", "r2"), "door_r2_r3")

    def test_rooms_that_are_not_neighbours_have_no_place(self):
        for mode_scene in (scene(), doors.to_single(scene())):
            self.assertIsNone(doors.slot_name(mode_scene, "r1", "r3"))
            self.assertIsNone(doors.slot_name(mode_scene, "r1", "r1"))
            self.assertIsNone(doors.slot_name(mode_scene, "r1", "target"))

    def test_unknown_mode_is_rejected(self):
        bad = scene()
        bad["rules"]["door_slots"] = "triple"
        with self.assertRaisesRegex(ValueError, "unknown door_slots"):
            doors.mode(bad)

    def test_single_conversion_merges_directed_places_at_the_door_centre(self):
        original = scene()
        single = doors.to_single(original)
        self.assertEqual(set(single["pads"]), {"door_r1_r2", "door_r2_r3"})
        for name, pad in single["pads"].items():
            self.assertEqual(pad["xy"][1], 0.0)
            self.assertEqual(pad["capacity"], 1)
            self.assertEqual(pad["radius"], original["pads"]["r1_r2"]["radius"])
            self.assertNotIn("to", pad)
        self.assertEqual(single["pads"]["door_r1_r2"]["xy"][0], original["pads"]["r1_r2"]["xy"][0])
        self.assertEqual(single["pads"]["door_r1_r2"]["sides"], ["r1", "r2"])
        self.assertEqual(single["rules"]["door_slots"], "single")
        self.assertEqual(single["rules"]["pad_capacity"], 1)

    def test_conversion_does_not_touch_the_input_and_is_idempotent(self):
        original = scene()
        before = copy.deepcopy(original)
        single = doors.to_single(original)
        self.assertEqual(original, before)
        self.assertEqual(len(original["pads"]), 4)
        self.assertEqual(doors.to_single(single), single)

    def test_shared_places_touching_a_room_and_their_sides(self):
        single = doors.to_single(scene())
        self.assertEqual(doors.shared_slots_of(single, "r1"), ["door_r1_r2"])
        self.assertEqual(doors.shared_slots_of(single, "r2"), ["door_r1_r2", "door_r2_r3"])
        self.assertEqual(doors.sides(single, "door_r2_r3"), ("r2", "r3"))
        self.assertEqual(doors.sides(scene(), "r1_r2"), ("r1", "r2"))


if __name__ == "__main__":
    unittest.main()
