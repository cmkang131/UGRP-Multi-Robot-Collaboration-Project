"""Offline tests for the rooms3-llm cloud task (worker.py) and the build-context stager (stage.py).

Nothing here starts a container, calls Cloud Run or Cloud Build, or opens a network connection. The child process is a
fake that writes an episode.json, and the upload is a fake parent. Run from this folder:
    python -B -m unittest test_cloudrun -v
"""
import io
import contextlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import stage  # noqa: E402
import worker  # noqa: E402

SECRET = "SENTINEL-KEY-NOT-A-REAL-KEY-0123456789"      # written to a temporary key file only
IMAGE = "registry.test/pilot/rooms3-llm@sha256:" + "a" * 64
EXECUTION = worker.JOB + "-r7x2k"


def base_env(key_file, **changes):
    env = {"CLOUD_RUN_JOB": worker.JOB, "RESULT_BUCKET": "results-bucket", "CLOUD_RUN_EXECUTION": EXECUTION,
           "CLOUD_RUN_TASK_INDEX": "0", "CLOUD_RUN_TASK_COUNT": "6", "CLOUD_RUN_TASK_ATTEMPT": "0",
           "ROOMS3_IMAGE": IMAGE, "MODEL": "model-x", "NIM_KEY_FILE": str(key_file), "SEED": "3"}
    env.update(changes)
    return env


class FakeParent:
    """The two helpers the base image provides: make_tar and gcs_upload. It records what would be uploaded."""

    def __init__(self, ok=True):
        self.ok, self.tars, self.uploads = ok, [], []

    def make_tar(self, archive, work, names):
        self.tars.append(list(names))
        archive.write_bytes(b"tar-bytes")

    def gcs_upload(self, bucket, name, path, content_type=None):
        self.uploads.append((bucket, name, Path(path).read_bytes()))
        return self.ok


class FakeChild:
    """Stands in for `python -m rooms3.run_llm_episode`: it creates --out (as the real script does) and writes a record."""

    def __init__(self, status="completed", *, structure=None, fail_p=None, timeout=False):
        self.status, self.structure, self.fail_p, self.timeout = status, structure, fail_p, timeout
        self.calls = []

    def __call__(self, argv, *, stdout, stderr, timeout, env, cwd):
        self.calls.append({"argv": argv, "env": env, "cwd": cwd, "timeout": timeout})
        if self.timeout:
            raise subprocess.TimeoutExpired(argv, timeout)
        out = Path(argv[argv.index("--out") + 1])
        out.mkdir(parents=True, exist_ok=False)
        rc = {"completed": 0, "incomplete": 1, "error": 2, "partial": 3}[self.status]
        structure = argv[argv.index("--structure") + 1]
        fail_p = float(argv[argv.index("--fail-p") + 1])
        seed = int(argv[argv.index("--seed") + 1])
        record = {"schema": worker.SCHEMA, "status": self.status, "completed": self.status == "completed",
                  "stalled": False, "rounds_used": 2, "structure": self.structure or structure,
                  "fail_p": fail_p if self.fail_p is None else self.fail_p, "seed": seed,
                  "totals": {"sim_s": 812.5}}
        (out / "episode.json").write_text(json.dumps(record))
        return subprocess.CompletedProcess(argv, rc)


class Cells(unittest.TestCase):
    def test_the_pilot_is_three_structures_at_two_failure_rates(self):
        self.assertEqual(len(worker.PILOT), 6)
        self.assertEqual(set(worker.PILOT), {(s, p) for s in worker.STRUCTURES for p in (0.0, 0.2)})

    def test_the_task_index_selects_its_cell(self):
        for index, cell in enumerate(worker.PILOT):
            self.assertEqual(worker.cell_for({}, index, len(worker.PILOT)), cell)

    def test_one_task_takes_its_structure_and_failure_rate_from_the_environment(self):
        self.assertEqual(worker.cell_for({"STRUCTURE": "mission", "FAIL_P": "0.2"}, 0, 1), ("mission", 0.2))

    def test_an_inconsistent_cell_is_refused(self):
        cases = [({}, 0, 1), ({"STRUCTURE": "x", "FAIL_P": "0"}, 0, 1), ({"STRUCTURE": "leader", "FAIL_P": "1.5"}, 0, 1),
                 ({"STRUCTURE": "leader", "FAIL_P": "nan"}, 0, 1), ({}, 6, 6), ({"STRUCTURE": "leader", "FAIL_P": "0"}, 0, 6)]
        for env, index, count in cases:
            with self.subTest(env=env, index=index, count=count), self.assertRaises(ValueError):
                worker.cell_for(env, index, count)

    def test_cell_names_are_stable_and_safe_for_object_names(self):
        self.assertEqual(worker.cell_name("leader", 0.2), "leader-p20")
        self.assertEqual(worker.cell_name("per_robot", 0.0), "per_robot-p00")

    def test_without_pilot_cells_the_folder_names_are_the_pilot_names(self):
        self.assertEqual([worker.cell_label({}, i, 6) for i in range(6)],
                         ["leader-p00", "leader-p20", "per_robot-p00", "per_robot-p20", "mission-p00", "mission-p20"])

    def test_pilot_cells_give_each_task_its_listed_cell_in_order(self):
        env = {"PILOT_CELLS": "leader:0,leader:0,per_robot:0,per_robot:0,mission:0,mission:0"}
        self.assertEqual([worker.cell_for(env, i, 6) for i in range(6)],
                         [("leader", 0.0), ("leader", 0.0), ("per_robot", 0.0), ("per_robot", 0.0),
                          ("mission", 0.0), ("mission", 0.0)])

    def test_a_repeated_pilot_cell_gets_a_letter_so_every_folder_name_is_unique(self):
        env = {"PILOT_CELLS": "leader:0,leader:0,per_robot:0,per_robot:0,mission:0,mission:0"}
        names = [worker.cell_label(env, i, 6) for i in range(6)]
        self.assertEqual(names, ["leader-p00-a", "leader-p00-b", "per_robot-p00-a", "per_robot-p00-b",
                                 "mission-p00-a", "mission-p00-b"])
        self.assertEqual(len(set(names)), 6)

    def test_a_cell_listed_once_keeps_the_plain_name_and_spellings_of_one_fail_p_are_one_cell(self):
        env = {"PILOT_CELLS": "leader:0.20,leader:0.2,mission:0"}
        self.assertEqual([worker.cell_label(env, i, 3) for i in range(3)], ["leader-p20-a", "leader-p20-b", "mission-p00"])

    def test_two_fail_p_values_that_round_to_one_percent_still_get_different_names(self):
        env = {"PILOT_CELLS": "leader:0.2,leader:0.204"}
        self.assertEqual([worker.cell_label(env, i, 2) for i in range(2)], ["leader-p20-a", "leader-p20-b"])

    def test_pilot_cells_refuse_a_bad_list_and_a_clash_with_one_task_settings(self):
        cases = [({"PILOT_CELLS": "leader:0,leader:0"}, 0, 6),         # two cells for six tasks
                 ({"PILOT_CELLS": "leader"}, 0, 1),                    # no colon
                 ({"PILOT_CELLS": "leader:0,,per_robot:0"}, 0, 3),     # an empty item
                 ({"PILOT_CELLS": "x:0"}, 0, 1),                       # unknown structure
                 ({"PILOT_CELLS": "leader:2"}, 0, 1),                  # fail_p out of range
                 ({"PILOT_CELLS": "leader:0", "STRUCTURE": "leader", "FAIL_P": "0"}, 0, 1)]
        for env, index, count in cases:
            with self.subTest(env=env, index=index, count=count), self.assertRaises(ValueError):
                worker.cell_for(env, index, count)


class Environment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.key_file = Path(tmp.name) / "key"
        self.key_file.write_text(SECRET + "\n")

    def test_the_seed_must_be_one_of_the_staged_seeds(self):
        self.assertEqual(worker.seed_for({}), 3)
        with self.assertRaises(ValueError):
            worker.seed_for({"SEED": "4"})

    def test_a_good_environment_passes_and_each_broken_setting_is_refused(self):
        worker.check_job(base_env(self.key_file))
        broken = {"CLOUD_RUN_JOB": "other-job", "RESULT_BUCKET": "", "CLOUD_RUN_TASK_ATTEMPT": "1",
                  "ROOMS3_IMAGE": "registry.test/pilot/rooms3-llm:latest", "MODEL": " ", "NIM_KEY_FILE": ""}
        for key, value in broken.items():
            with self.subTest(key=key), self.assertRaises(ValueError):
                worker.check_job(base_env(self.key_file, **{key: value}))

    def test_execution_names_must_belong_to_the_pilot_job(self):
        self.assertEqual(worker.execution_name(EXECUTION), EXECUTION)
        with self.assertRaises(ValueError):
            worker.execution_name("rooms3-llm-other-r7x2k")


class Task(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.scratch = Path(tmp.name) / "scratch"
        self.key_file = Path(tmp.name) / "key"
        self.key_file.write_text(SECRET + "\n")

    def run_one(self, env, child, parent=None, index="0"):
        parent = parent or FakeParent()
        rc = worker.run_task(env, parent, root=Path(self.scratch.parent), scratch=self.scratch, run=child)
        return rc, parent

    def test_a_completed_task_uploads_its_archive_and_marker_and_exits_zero(self):
        child = FakeChild("completed")
        rc, parent = self.run_one(base_env(self.key_file), child)
        prefix = f"rooms3-llm/{EXECUTION}/leader-p00"
        self.assertEqual(rc, 0)
        self.assertEqual([name for _, name, _ in parent.uploads], [prefix + "/full.tar.zst", prefix + "/meta.json"])
        meta = json.loads(parent.uploads[1][2])
        self.assertEqual((meta["driver_status"], meta["uploaded"], meta["task_exit"]), ("completed", True, 0))
        self.assertEqual((meta["structure"], meta["fail_p"], meta["seed"], meta["model"]), ("leader", 0.0, 3, "model-x"))
        self.assertEqual(meta["sim_s"], 812.5)
        self.assertEqual(parent.tars, [["leader-p00"]])

    def test_the_child_gets_the_planner_flags_the_cloud_budget_and_the_model(self):
        child = FakeChild("completed")
        self.run_one(base_env(self.key_file), child)
        argv, env = child.calls[0]["argv"], child.calls[0]["env"]
        for flag, value in (("--planner", "nim"), ("--structure", "leader"), ("--fail-p", "0.0"), ("--seed", "3"),
                            ("--budget-s", "5400")):
            self.assertEqual(argv[argv.index(flag) + 1], value, flag)
        self.assertEqual(env["ROOMS3_MODEL"], "model-x")
        self.assertEqual(env["NIM_KEY_FILE"], str(self.key_file))
        self.assertEqual(child.calls[0]["timeout"], 5520)

    def test_the_key_is_never_written_to_the_result(self):
        child = FakeChild("completed")
        rc, parent = self.run_one(base_env(self.key_file), child)
        self.assertNotIn(SECRET.encode(), b"".join(data for _, _, data in parent.uploads))
        for path in self.scratch.rglob("*"):
            if path.is_file():
                self.assertNotIn(SECRET.encode(), path.read_bytes(), path.name)

    def test_the_worker_itself_never_opens_the_key_file(self):
        from unittest import mock
        key = self.key_file
        real_read_bytes, real_read_text = Path.read_bytes, Path.read_text

        def guard(method):
            def checked(path, *args, **kwargs):
                if Path(path) == key:
                    raise AssertionError("the worker opened the key file")
                return method(path, *args, **kwargs)
            return checked

        with mock.patch.object(Path, "read_bytes", guard(real_read_bytes)), \
                mock.patch.object(Path, "read_text", guard(real_read_text)):
            rc, _ = self.run_one(base_env(self.key_file), FakeChild("completed"))
        self.assertEqual(rc, 0)

    def test_an_incomplete_episode_is_a_successful_task(self):
        rc, _ = self.run_one(base_env(self.key_file), FakeChild("incomplete"))
        self.assertEqual(rc, 0)

    def test_an_error_episode_fails_the_task_and_still_uploads_its_record(self):
        rc, parent = self.run_one(base_env(self.key_file), FakeChild("error"))
        meta = json.loads(parent.uploads[-1][2])
        self.assertEqual((rc, meta["task_exit"], meta["uploaded"]), (2, 2, True))

    def test_a_record_for_another_cell_is_refused(self):
        rc, parent = self.run_one(base_env(self.key_file), FakeChild("completed", structure="per_robot"))
        meta = json.loads(parent.uploads[-1][2])
        self.assertEqual(rc, 2)
        self.assertIn("different cell", meta["worker_error"])

    def test_a_failed_upload_is_task_98(self):
        rc, _ = self.run_one(base_env(self.key_file), FakeChild("completed"), parent=FakeParent(ok=False))
        self.assertEqual(rc, 98)

    def test_a_child_timeout_is_recorded_and_the_task_still_uploads(self):
        rc, parent = self.run_one(base_env(self.key_file), FakeChild(timeout=True))
        meta = json.loads(parent.uploads[-1][2])
        self.assertEqual((rc, meta["task_exit"], meta["uploaded"]), (2, 2, True))
        self.assertIn("TimeoutExpired", meta["worker_error"])

    def test_six_tasks_write_six_different_cells(self):
        prefixes = set()
        for index in range(6):
            env = base_env(self.key_file, CLOUD_RUN_TASK_INDEX=str(index))
            _, parent = self.run_one(env, FakeChild("completed"))
            prefixes.add(parent.uploads[0][1].rsplit("/", 1)[0])
        self.assertEqual(len(prefixes), 6)

    def test_repeated_pilot_cells_still_write_six_different_prefixes(self):
        cells = "leader:0,leader:0,per_robot:0,per_robot:0,mission:0,mission:0"
        prefixes = set()
        for index in range(6):
            env = base_env(self.key_file, CLOUD_RUN_TASK_INDEX=str(index), PILOT_CELLS=cells)
            _, parent = self.run_one(env, FakeChild("completed"))
            prefixes.add(parent.uploads[0][1].rsplit("/", 1)[0])
        self.assertEqual(prefixes, {f"rooms3-llm/{EXECUTION}/{name}" for name in
                                    ("leader-p00-a", "leader-p00-b", "per_robot-p00-a", "per_robot-p00-b",
                                     "mission-p00-a", "mission-p00-b")})


class Stage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.handover = root / "handover-root"
        (self.handover / "handover" / "tests").mkdir(parents=True)
        (self.handover / "handover" / "layout.py").write_text("LAYOUT = 1\n")
        (self.handover / "handover" / "tests" / "test_x.py").write_text("")
        (self.handover / "handover" / "cloud.key").write_text(SECRET)
        (self.handover / "exec" / "harness").mkdir(parents=True)
        (self.handover / "exec" / "harness" / "x.py").write_text("")
        self.phase3 = root / "phase3"
        (self.phase3 / "rooms3" / "tests").mkdir(parents=True)
        (self.phase3 / "rooms3" / "a.py").write_text("A = 1\n")
        (self.phase3 / "rooms3" / "tests" / "t.py").write_text("")
        (self.phase3 / "rooms3" / ".env").write_text(SECRET)
        (self.phase3 / "exec-repo" / "sim").mkdir(parents=True)
        (self.phase3 / "exec-repo" / "sim" / "x.py").write_text("X = 1\n")
        (self.phase3 / "exec-repo" / "tests").mkdir(parents=True)
        (self.phase3 / "exec-repo" / "tests" / "t.py").write_text("")
        self.root = root

    def test_the_context_holds_the_package_the_code_and_the_worker_and_no_tests_or_keys(self):
        out = self.root / "context"
        layer = stage.stage(self.handover, out, phase3=self.phase3, cloudrun=HERE)
        files = set(layer["files"])
        self.assertTrue({"handover/handover/layout.py", "phase3_mujoco/rooms3/a.py", "phase3_mujoco/exec-repo/sim/x.py",
                         "worker.py", "Dockerfile", "cloudbuild.yaml"} <= files, sorted(files))
        self.assertFalse([f for f in files if "tests" in f or "exec/" in f or f.endswith((".key", ".env"))], files)
        self.assertEqual(layer["counts"]["secret_like_names_left_out"], 2)
        self.assertEqual(layer["files"]["worker.py"], stage.sha256(out / "worker.py"))
        self.assertNotIn(SECRET, (out / "layer.json").read_text())
        self.assertFalse((out / "handover" / "handover" / "cloud.key").exists())

    def test_an_existing_folder_or_a_non_package_is_refused(self):
        (self.root / "taken").mkdir()
        with self.assertRaises(FileExistsError):
            stage.stage(self.handover, self.root / "taken", phase3=self.phase3, cloudrun=HERE)
        with self.assertRaises(ValueError):
            stage.stage(self.root, self.root / "new", phase3=self.phase3, cloudrun=HERE)


class Limits(unittest.TestCase):
    def test_the_child_stops_inside_the_driver_timeout_and_that_inside_the_task_limit(self):
        self.assertLess(worker.BUDGET_S, worker.DRIVER_S)
        self.assertLess(worker.DRIVER_S, 7200)

    def test_the_limits_match_the_rooms3_limits_when_rooms3_is_importable(self):
        try:
            sys.path.insert(0, str(HERE.parent))
            from rooms3 import checks
        except ImportError:
            self.skipTest("rooms3 is not on the path")
        finally:
            sys.path.remove(str(HERE.parent))
        self.assertEqual(worker.BUDGET_S, checks.LIMITS["rooms3-llm"]["budget"])
        self.assertEqual(worker.DRIVER_S, checks.LIMITS["rooms3-llm"]["driver"])
        self.assertLess(checks.LIMITS["rooms3-llm"]["driver"], checks.LIMITS["rooms3-llm"]["task"])


if __name__ == "__main__":
    unittest.main()
