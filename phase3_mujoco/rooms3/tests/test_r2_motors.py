"""Test the native stage bindings with scripted motor effects and no actor inference."""
import importlib.util
import json
import math
import sys
import unittest
from unittest.mock import Mock, patch

from handover import layout
from handover.records import StopTrial
from rooms3.maps import ROOT


@unittest.skipUnless(importlib.util.find_spec("mujoco"), "native controller imports require MuJoCo")
class StageBindings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "exec"))
        import sim
        sim.__path__.insert(0, str(ROOT / "exec-repo/sim"))
        from rooms3 import motors
        cls.motors = motors

    def setUp(self):
        self.scene = json.loads((ROOT / "rooms3/scenes/seed-3/map.json").read_bytes())
        self.w = Mock(scene=self.scene, tracked="box_seen_at_lift")
        self.backend = self.motors.NativeBackend.__new__(self.motors.NativeBackend)
        self.backend.w, self.backend.scene, self.backend.actor = self.w, self.scene, object()
        self.policy = Mock()
        self.backend.prepare = Mock(return_value=self.policy)

    def test_all_door_release_stands_are_in_the_senders_room_facing_the_directed_pad(self):
        for name, pad in self.scene["pads"].items():
            rid, dest = pad["from"], pad["to"]
            self.w.tracked = "box_seen_at_lift"
            self.policy.reset_mock()
            with patch.object(self.motors, "release_held") as release:
                self.assertEqual(self.backend.move(rid, {"id": "view-track"}, dest), "box_seen_at_lift")
            self.policy.pick.assert_called_once_with("donor")
            release.assert_called_once_with(self.policy, rid)
            _, stand, face = self.policy.drive.call_args_list[1].args
            self.assertGreater(layout.margin(self.scene["rooms"][rid]["bounds"], *stand), .1)
            self.assertEqual(stand[1], pad["xy"][1])
            self.assertAlmostEqual(stand[0] + layout.RELEASE_STAND * math.cos(face), pad["xy"][0], msg=name)
            self.policy.find_sign.assert_not_called()

    def test_sign_placement_calls_the_stock_wrist_localization_stage_before_release(self):
        def release(policy, rid):
            policy.pick.assert_called_once_with("donor")
            policy.find_sign.assert_called_once_with(rid)
        with patch.object(self.motors, "release_held", side_effect=release):
            self.backend.move("r3", {"id": "own-track"}, "target")
        self.assertIs(self.motors.MovePolicy.find_sign, self.motors.Policy.find_sign)
        self.assertIs(self.motors.MovePolicy.pick, self.motors.Policy.pick)

    def test_receiver_uses_own_scan_stand_and_selects_only_the_observed_pad_track(self):
        pad = self.scene["pads"]["r2_r1"]
        track = {"colour": "red", "pad": "r2_r1", "xy": pad["xy"]}
        self.w.record.seq = 0
        policy = self.motors.MovePolicy(self.w, None, "r1", track)
        policy.drive = Mock()
        origin = [pad["xy"][0] - layout.SCAN_STAND, pad["xy"][1], 0.]
        policy.pose = Mock(return_value=origin)
        policy.prepare_pick("r1")
        policy.drive.assert_called_once_with("r1", origin[:2], 0.)
        survey = policy.box_survey(origin, "donor")
        entries = [{"kind": "red", "x": .4, "y": .4}, {"kind": "cyan", "x": layout.SCAN_STAND, "y": 0.},
                   {"kind": "red", "x": layout.SCAN_STAND, "y": 0.}]
        self.assertEqual(survey._select(entries), 2)
        self.assertIsNone(survey._select(entries[:2]))

    def overhead(self, poses):
        """The overhead read as the world returns it: a robot missing from poses is not seen."""
        self.w.positions.side_effect = lambda: {rid: list(pose) for rid, pose in poses.items()}

    def test_drive_sends_no_motion_inside_the_arrival_tolerance_and_moves_outside_it(self):
        home = self.scene["rooms"]["r1"]["start"]
        self.w.pwm = {"r1": {"1": 2000}}
        policy = self.motors.MovePolicy(self.w, None, "r1")
        policy.pose = Mock(return_value=[home[0] + .02, home[1], home[2] + .05])
        policy.drive("r1", home[:2], home[2])
        self.w.control.assert_not_called()
        policy.pose = Mock(return_value=[home[0] + .03, home[1], home[2]])
        with self.assertRaises(StopTrial):   # the pose never changes, so the navigation budget runs out
            policy.drive("r1", home[:2], home[2])
        self.assertTrue(self.w.control.called)

    def test_arrival_tolerance_is_the_drive_tolerance_and_wraps_the_heading(self):
        home = self.scene["rooms"]["r1"]["start"]
        self.assertTrue(self.motors.at_home([home[0] + .02, home[1], home[2] + .05], home))
        self.assertTrue(self.motors.at_home([home[0], home[1], home[2] + 2 * math.pi - .01], home))
        self.assertFalse(self.motors.at_home([home[0] + .03, home[1], home[2]], home))
        self.assertFalse(self.motors.at_home([home[0], home[1], home[2] + .1], home))

    def test_board_home_drives_only_the_robots_away_from_their_start_pose(self):
        home = {rid: self.scene["rooms"][rid]["start"] for rid in ("r1", "r2")}
        away = [home["r2"][0] + .3, home["r2"][1], home["r2"][2] + 1.]
        poses = {"r1": list(home["r1"]), "r2": list(away)}   # r3 is not seen by the overhead read
        self.overhead(poses)
        driven = []

        def drive(policy, rid, target, face=None, reverse=False):
            driven.append((rid, list(target), face, reverse))
            poses[rid] = [target[0], target[1], face]

        with patch.object(self.motors.MovePolicy, "drive", autospec=True, side_effect=drive):
            self.backend.home_for_board()
        self.assertEqual(driven, [("r2", home["r2"][:2], home["r2"][2], True)])
        events = {c.kwargs["robot"]: c.kwargs for c in self.w.record.event.call_args_list}
        self.assertEqual(set(events), {"r1", "r2", "r3"})
        self.assertEqual((events["r1"]["skipped"], events["r1"]["before"], events["r1"]["after"]),
                         ("at_home", home["r1"], home["r1"]))
        self.assertEqual((events["r2"]["skipped"], events["r2"]["before"], events["r2"]["after"],
                          events["r2"]["stopped"]), (None, away, home["r2"], None))
        self.assertEqual((events["r3"]["skipped"], events["r3"]["before"], events["r3"]["after"]),
                         ("pose_not_seen", None, None))

    def test_board_home_records_a_stop_and_lets_the_survey_run_but_room_limit_propagates(self):
        home = self.scene["rooms"]["r2"]["start"]
        self.overhead({"r2": [home[0] + .3, home[1], home[2]]})
        stop = StopTrial("board_home", "station not reached within the navigation budget")
        with patch.object(self.motors.MovePolicy, "drive", autospec=True, side_effect=stop):
            self.backend.home_for_board()
        self.w.stop.assert_called_once_with()
        events = {c.kwargs["robot"]: c.kwargs for c in self.w.record.event.call_args_list}
        self.assertTrue(events["r2"]["stopped"].startswith("board_home"), events["r2"])
        boundary = StopTrial("room_limit", "chassis centre reached its room boundary")
        with patch.object(self.motors.MovePolicy, "drive", autospec=True, side_effect=boundary):
            with self.assertRaises(StopTrial):
                self.backend.home_for_board()

    def test_observe_homes_the_robots_before_it_reads_their_poses(self):
        order = []

        class Read(Exception):
            pass

        def read():
            order.append("read")
            raise Read()

        self.backend.home_for_board = Mock(side_effect=lambda: order.append("home"))
        self.w.positions.side_effect = read
        with self.assertRaises(Read):
            self.backend.observe()
        self.assertEqual(order, ["home", "read"])
