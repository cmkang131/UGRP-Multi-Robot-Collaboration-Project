"""run_llm_episode: the physical round driver with a stubbed stepper, the command line, and (opt-in) the MuJoCo smoke.

The argument, stop-rule, outcome and round tests run without the hand-over package: the physical stepper is replaced by a
stub, and the planner is a scripted hook. The command-line tests need the hand-over package (check_step imports it). The
MuJoCo smoke also needs mujoco and a GL display, and runs only when ROOMS3_PHYSICAL_SMOKE=1 is set, for example:
    ROOMS3_PHYSICAL_SMOKE=1 PYTHONPATH=<phase3_mujoco>:<hand-over package> xvfb-run -a env MUJOCO_GL=glfw \
        PYOPENGL_PLATFORM=glx python -m unittest test_run_llm_episode
"""
import argparse
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

from rooms3 import doors, episode, faults, planner_adapter as pa, planners, run_llm_episode
from rooms3.logical import LogicalWorld

PHASE3 = Path(__file__).resolve().parents[2]
SCENES = Path(__file__).resolve().parents[1] / "scenes"
HAVE_HANDOVER = importlib.util.find_spec("handover") is not None
SMOKE = os.environ.get("ROOMS3_PHYSICAL_SMOKE") == "1"


def scene_for(seed=3):
    return doors.to_single(json.loads((SCENES / f"seed-{seed}" / "map.json").read_bytes()))


def snapshot(scene, perceived=None, referee=None):
    base = LogicalWorld(scene).board()
    return {"perceived": perceived or base, "referee": referee or base, "differences": {}}


def rows_for(requests, status, **extra):
    """The rows run_step leaves for requested robots: the request, the status, and the body the referee expects."""
    return {rid: {"requested": request, "status": status, "expected_body": "box_01", **extra}
            for rid, request in requests.items()}


def canned_round(*, box=False, failures=0):
    """Round log with the keys rounds_loop and _totals read: quiet unless a box moves or a failure is injected."""
    return {"board_diff": {"boxes": [{"id": "box_01"}] if box else [], "remaining_targets": {}},
            "failures": [{"draw": 0.1}] * failures, "executed": [], "rejections": [], "parse_rejections": [],
            "calls": {"count": 0, "prompt_chars": 0, "response_chars": 0}, "requested": {},
            "physical": {"grasp_failures": 0}}


class Stub:
    """A physical stepper that keeps the same attributes as run_llm_episode.Physical, without MuJoCo."""

    def __init__(self, scene, snap, out, *, on_step=None):
        self.scene, self.snap, self.out = scene, snap, out
        self.round_no, self.files, self.on_step = 0, [], on_step

    def sim_s(self):
        return 0.0

    def step(self, requests, step):
        if self.on_step is None:
            raise AssertionError("no step expected")
        rows = self.on_step(requests, step)
        return episode.summarize(pa.room_names(self.scene), requests, rows, step)


class Arguments(unittest.TestCase):
    base = ["--structure", "leader", "--seed", "3", "--out", "unused-folder"]

    def parse(self, extra=()):
        with contextlib.redirect_stderr(io.StringIO()):
            return run_llm_episode.parse_args(self.base + list(extra))

    def test_defaults_are_the_offline_fake_planner_and_the_cloud_budget(self):
        args = self.parse()
        self.assertEqual((args.planner, args.fail_p, args.horizon, args.max_rounds, args.budget_s, args.approach_only),
                         ("fake", faults.DEFAULT_P, pa.HORIZON, episode.DEFAULT_MAX_ROUNDS, 5400, None))

    def test_bad_values_are_refused(self):
        for extra in (["--fail-p", "1.5"], ["--fail-p", "nan"], ["--seed", "4"], ["--horizon", "0"],
                      ["--max-rounds", "0"], ["--budget-s", "0"], ["--planner", "gpt"], ["--approach-only", "r4"]):
            with self.subTest(extra=extra), self.assertRaises(SystemExit):
                self.parse(extra)


class StopRules(unittest.TestCase):
    def test_finished_means_the_referee_sees_no_targets_left(self):
        snap = snapshot(scene_for())
        self.assertFalse(run_llm_episode.finished(snap))
        done = copy.deepcopy(snap)
        done["referee"]["remaining_targets"] = {"r1": [], "r2": [], "r3": []}
        self.assertTrue(run_llm_episode.finished(done))

    def test_a_round_that_changes_no_place_and_injects_nothing_is_stalled(self):
        quiet = {"board_diff": {"boxes": [], "remaining_targets": {}}, "failures": []}
        self.assertTrue(run_llm_episode.stalled(quiet))
        self.assertFalse(run_llm_episode.stalled({"board_diff": {"boxes": [{"id": "box_01"}],
                                                                 "remaining_targets": {}}, "failures": []}))
        self.assertFalse(run_llm_episode.stalled({"board_diff": {"boxes": [], "remaining_targets": {}},
                                                  "failures": [{"draw": 0.1}]}))

    def test_a_round_starts_only_when_the_last_round_still_fits_in_the_budget(self):
        self.assertTrue(run_llm_episode.can_start_round(80.0, 10.0, 100.0))
        self.assertFalse(run_llm_episode.can_start_round(95.0, 10.0, 100.0))
        self.assertTrue(run_llm_episode.can_start_round(0.0, 0.0, 100.0))


class RoundOutcomes(unittest.TestCase):
    def test_counts_moves_failures_grasp_failures_reasons_and_sim_time(self):
        log = {"executed": [{"outcome": "moved", "reason": None},
                            {"outcome": "executed_failed", "reason": "grasp_failed"},
                            {"outcome": "executed_failed", "reason": "grasp_identity"},
                            {"outcome": "executed_failed", "reason": "missed_landing"}],
               "failures": [{"draw": 0.1}],
               "rejections": [{"reason": "box_not_observed"}, {"reason": "box_not_observed"}]}
        self.assertEqual(run_llm_episode.round_outcomes(log, 1.0, 9.5, ["steps/x.json"]), {
            "sim_s": [1.0, 9.5], "moved": 1, "executed_failed": 3, "injected": 1, "grasp_failures": 2,
            "failure_reasons": {"grasp_failed": 1, "grasp_identity": 1, "missed_landing": 1},
            "rejection_reasons": {"box_not_observed": 2}, "steps": ["steps/x.json"]})


class PhysicalStep(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "run"
        self.out.mkdir()
        self.scene = scene_for()
        self.snap = snapshot(self.scene)

    def physical(self, run_step, fail_p=1.0):
        world = types.SimpleNamespace(record=types.SimpleNamespace(now=0.0))
        return run_llm_episode.Physical(self.scene, world, None, self.snap, self.out, seed=3, fail_p=fail_p,
                                        run_step=run_step)

    def test_an_injected_failure_uses_the_hash_draw_and_writes_its_step_record(self):
        seen, after = {}, snapshot(self.scene)

        def fake_run_step(scene, requests, backend, *, before=None, inject=None):
            seen["before"], seen["draw"] = before, inject("r1")
            return {"before": before, "after": after,
                    "actions": rows_for(requests, "failed_injected", reason="injected_failure", draw=seen["draw"])}

        physical = self.physical(fake_run_step)
        physical.round_no = 2
        entries = physical.step({"r1": {"colour": "blue", "to": "target"}}, 1)
        self.assertEqual(seen["draw"], faults.failing_draw(1.0, 3, 2, "r1", 1))
        self.assertIs(seen["before"], self.snap)
        self.assertIs(physical.snap, after)
        self.assertEqual(physical.files, ["steps/round-02-step-1.json"])
        self.assertTrue((self.out / "steps" / "round-02-step-1.json").is_file())
        self.assertEqual([f["box"] for f in entries["failures"]], ["box_01"])
        self.assertEqual(entries["executed"], [])

    def test_with_no_failure_probability_no_draw_is_taken(self):
        seen = {}

        def fake_run_step(scene, requests, backend, *, before=None, inject=None):
            seen["draw"] = inject("r1")
            return {"before": before, "after": before, "actions": rows_for(requests, "moved", lifted_body="box_01")}

        entries = self.physical(fake_run_step, fail_p=0.0).step({"r1": {"colour": "blue", "to": "target"}}, 1)
        self.assertIsNone(seen["draw"])
        self.assertEqual([e["outcome"] for e in entries["executed"]], ["moved"])


class PlayRound(unittest.TestCase):
    def test_the_planner_reads_the_camera_board_and_the_diff_is_taken_from_the_referee(self):
        scene = scene_for()
        perceived = LogicalWorld(scene).board()          # the camera: box_01 (blue) on room 1's floor, sign 11 wants red
        referee_after = copy.deepcopy(perceived)         # the referee: box_01 delivered, room 1's sign satisfied
        for box in referee_after["boxes"]:
            if box["id"] == "box_01":
                box.update(delivered=True)
        referee_after["remaining_targets"]["r1"] = []
        referee_after["delivered"] = 1
        prompts = []

        def llm(prompt):
            prompts.append(prompt)
            return "r1: move(red, target)"

        def on_step(requests, step):
            stub.snap = {"perceived": referee_after, "referee": referee_after, "differences": {}}
            return rows_for(requests, "moved", lifted_body="box_01")

        stub = Stub(scene, snapshot(scene, perceived=perceived, referee=perceived), Path("."), on_step=on_step)
        log = run_llm_episode.play_round(scene, planners.make("leader", scene, llm=llm), stub, 1, horizon=5)
        self.assertIn("ROOM 1 (robot r1): floor boxes: blue | sign wants: red", prompts[0])
        self.assertEqual([e["robot"] for e in log["executed"]], ["r1"])
        self.assertEqual([b["id"] for b in log["board_diff"]["boxes"]], ["box_01"])
        self.assertEqual(log["board_diff"]["remaining_targets"], {"r1": [["red"], []]})
        self.assertEqual((log["physical"]["moved"], log["physical"]["executed_failed"]), (1, 0))

    def test_play_round_gives_the_planner_the_earlier_rounds(self):
        scene = scene_for()
        perceived = LogicalWorld(scene).board()
        prompts = []

        def llm(prompt):
            prompts.append(prompt)
            return "nothing to do"

        stub = Stub(scene, snapshot(scene, perceived=perceived, referee=perceived), Path("."))
        earlier = {"round": 1, "board_text": pa.board_text(scene, perceived), "executed": [],
                   "rejections": [{"step": 1, "robot": "r2", "colour": "red", "to": "r1", "reason": "occupied_pad"}]}
        run_llm_episode.play_round(scene, planners.make("leader", scene, llm=llm), stub, 2, horizon=5,
                                   history=[earlier])
        self.assertIn(pa.HISTORY_HEADING, prompts[0])
        self.assertIn("r2 move(red, door[2,1]) (step 1): that door place already has a box.", prompts[0])
        self.assertEqual(pa.parse_prompt(prompts[0])["board"], pa.parse_board_text(pa.board_text(scene, perceived)))


class RoundsLoop(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "run"
        self.out.mkdir()
        self.scene = scene_for()

    def args(self, **changes):
        values = dict(approach_only=None, horizon=5, max_rounds=4, budget_s=100)
        values.update(changes)
        return argparse.Namespace(**values)

    def test_two_rounds_that_ask_for_nothing_stall_the_episode_and_it_is_incomplete(self):
        planner = planners.make("leader", self.scene, llm=lambda prompt: "nothing to do")
        stub = Stub(self.scene, snapshot(self.scene), self.out)
        result = {"status": "error", "stage": "execute_rounds"}
        rc = run_llm_episode.rounds_loop(self.args(), self.scene, planner, stub, result, time.monotonic())
        self.assertEqual(rc, 1)
        self.assertEqual((result["status"], result["stalled"], result["rounds_used"]), ("incomplete", True, 2))
        self.assertEqual(result["reason"], "stalled: two rounds in a row changed no box and injected no failure")
        self.assertTrue((self.out / "rounds" / "round-02.json").is_file())

    def script_rounds(self, *logs, max_rounds):
        """rounds_loop with play_round replaced by canned round logs, used in order."""
        planned = iter(logs)
        stub = Stub(self.scene, snapshot(self.scene), self.out)
        result = {"status": "error", "stage": "execute_rounds"}
        with patch.object(run_llm_episode, "play_round", side_effect=lambda *a, **k: next(planned)):
            rc = run_llm_episode.rounds_loop(self.args(max_rounds=max_rounds), self.scene, None, stub, result,
                                             time.monotonic())
        return rc, result

    def test_the_stall_threshold_is_two_rounds(self):
        self.assertEqual(run_llm_episode.STALL_ROUNDS, 2)

    def test_one_quiet_round_does_not_stop_the_episode(self):
        rc, result = self.script_rounds(canned_round(), canned_round(box=True), max_rounds=2)
        self.assertEqual((rc, result["stalled"], result["rounds_used"], result["reason"]),
                         (1, False, 2, "max rounds reached"))

    def test_two_quiet_rounds_in_a_row_stop_the_episode(self):
        rc, result = self.script_rounds(*[canned_round()] * 3, max_rounds=4)
        self.assertEqual((rc, result["stalled"], result["rounds_used"]), (1, True, 2))
        self.assertEqual(result["reason"], "stalled: two rounds in a row changed no box and injected no failure")

    def test_a_progress_round_resets_the_quiet_count(self):
        # quiet, progress, quiet, quiet: the progress round resets the count, so the stop comes at round 4 (not round 3)
        rc, result = self.script_rounds(canned_round(), canned_round(box=True), *[canned_round()] * 3, max_rounds=6)
        self.assertEqual((rc, result["stalled"], result["rounds_used"]), (1, True, 4))

    def test_an_injected_failure_counts_as_progress(self):
        rc, result = self.script_rounds(canned_round(failures=1), canned_round(), max_rounds=2)
        self.assertEqual((rc, result["stalled"], result["rounds_used"]), (1, False, 2))

    def test_no_round_starts_when_the_budget_has_already_run_out(self):
        planner = planners.make("leader", self.scene, llm=lambda prompt: "nothing to do")
        stub = Stub(self.scene, snapshot(self.scene), self.out)
        result = {"status": "error", "stage": "execute_rounds"}
        rc = run_llm_episode.rounds_loop(self.args(budget_s=100), self.scene, planner, stub, result,
                                         time.monotonic() - 1000.0)
        self.assertEqual((rc, result["status"], result["rounds_used"]), (1, "incomplete", 0))
        self.assertTrue(result["reason"].startswith("budget"))

    def test_each_round_is_given_the_rounds_before_it(self):
        seen = []
        planned = iter([canned_round(), canned_round(box=True), canned_round(box=True)])

        def fake_play_round(*args, **kwargs):
            seen.append(list(kwargs["history"]))   # a copy: rounds_loop keeps appending to the same list
            return next(planned)

        stub = Stub(self.scene, snapshot(self.scene), self.out)
        result = {"status": "error", "stage": "execute_rounds"}
        with patch.object(run_llm_episode, "play_round", side_effect=fake_play_round):
            run_llm_episode.rounds_loop(self.args(max_rounds=3), self.scene, None, stub, result, time.monotonic())
        self.assertEqual([len(history) for history in seen], [0, 1, 2])


@unittest.skipUnless(HAVE_HANDOVER, "the command line imports check_step, which needs the hand-over package")
class CommandLine(unittest.TestCase):
    def test_nim_without_its_configuration_writes_an_error_record_and_makes_no_call(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / "run"
        env = {k: v for k, v in os.environ.items() if k not in ("ROOMS3_MODEL", "NIM_KEY_FILE")}
        with patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()):
            rc = run_llm_episode.main(["--structure", "leader", "--seed", "3", "--planner", "nim", "--out", str(out)])
        record = json.loads((out / "episode.json").read_text())
        self.assertEqual((rc, record["status"], record["planner"]), (2, "error", "nim"))
        self.assertIn("ROOMS3_MODEL is not set", record["reason"])
        self.assertNotIn("model", record)


@unittest.skipUnless(HAVE_HANDOVER and SMOKE, "set ROOMS3_PHYSICAL_SMOKE=1 with the hand-over package and a GL display")
class PhysicalSmoke(unittest.TestCase):
    def run_cli(self, *extra):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / "run"
        cmd = [sys.executable, "-B", "-m", "rooms3.run_llm_episode", "--structure", "leader", "--seed", "3",
               "--planner", "fake", "--out", str(out), *extra]
        proc = subprocess.run(cmd, cwd=PHASE3, capture_output=True, text=True, timeout=3000)
        return proc, json.loads((out / "episode.json").read_text())

    def test_the_approach_probe_drives_r1_to_its_first_pick(self):
        proc, record = self.run_cli("--approach-only", "r1")
        self.assertEqual((proc.returncode, record["status"], record["stage"], record["robot"]),
                         (3, "partial", "before_grasp", "r1"), proc.stderr[-2000:])

    def test_without_the_grasp_actor_the_episode_stops_at_its_load(self):
        from rooms3.check_step import actor_files
        if not actor_files()[1]:
            self.skipTest("the grasp actor files are present here; the full episode is not run by the smoke test")
        proc, record = self.run_cli()
        self.assertEqual((proc.returncode, record["status"], record["stage"]),
                         (2, "error", "load_local_grasp_actor"), proc.stderr[-2000:])
        self.assertIn("missing local hand-over actor files", record["reason"])


if __name__ == "__main__":
    unittest.main()
