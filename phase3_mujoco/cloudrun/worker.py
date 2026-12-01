"""Cloud Run entry point for the rooms3 physical pilot (task mode rooms3-llm).

One task runs one physical planner episode: rooms3/run_llm_episode.py with the planner (NIM), the seed, the structure and
the failure probability of its cell, in a child process with its own wall-clock limit. The task then uploads its output
folder (as full.tar.zst) and a meta.json marker to RESULT_BUCKET under rooms3-llm/<execution>/<cell>/.

The pilot has six cells (three structures x fail_p 0 and 0.2). One execution with --tasks 6 gives each task its cell from
CLOUD_RUN_TASK_INDEX. A job with one task takes STRUCTURE and FAIL_P from its environment instead. PILOT_CELLS, when set,
lists the cells instead: one per task, in task order.

Environment (set on the job; the Cloud Run variables are set by the service):
  CLOUD_RUN_JOB, CLOUD_RUN_EXECUTION, CLOUD_RUN_TASK_INDEX, CLOUD_RUN_TASK_COUNT, CLOUD_RUN_TASK_ATTEMPT
  RESULT_BUCKET   the bucket for results (required)
  ROOMS3_IMAGE    the job image, pinned by digest (required; recorded in meta.json)
  MODEL           the NIM model id, passed to the child as ROOMS3_MODEL (required)
  NIM_KEY_FILE    the path of the mounted key file (required). This worker never opens it: the child reads it.
  SEED            the scene seed, 0, 3 or 6 (default 3)
  UGRP_NIM_RPM    optional requests per minute for each task (the child's default is 32)
  STRUCTURE, FAIL_P  one cell, with a single task only
  PILOT_CELLS     optional cell list, structure:fail_p for each task in task order, e.g.
                  leader:0,leader:0,per_robot:0,per_robot:0,mission:0,mission:0. A cell listed more than once gets a letter
                  in its folder name (leader-p00-a, leader-p00-b). It replaces the six cells and cannot be combined with
                  STRUCTURE or FAIL_P.

Nothing here prints, logs or stores the key. The child's output goes to driver.log, which is uploaded with the result.
"""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import string
import subprocess
import sys

JOB = "rooms3-llm-pilot"
SCHEMA = "rooms3.physical-episode.v1"
META_SCHEMA = "rooms3.cloud-task.v1"
BUDGET_S = 5400    # the episode's own alarm (rooms3.checks.LIMITS["rooms3-llm"]["budget"])
DRIVER_S = 5520    # the child's timeout, inside the Cloud Run task limit of 7200 s
SEEDS = (0, 3, 6)
STRUCTURES = ("leader", "per_robot", "mission")
PILOT = (("leader", 0.0), ("leader", 0.2), ("per_robot", 0.0), ("per_robot", 0.2), ("mission", 0.0), ("mission", 0.2))
EXIT = {"completed": 0, "incomplete": 1, "error": 2, "partial": 3}
REGISTRY_DIGEST = re.compile(r"[a-z0-9.-]+(/[A-Za-z0-9._-]+)+@sha256:[0-9a-f]{64}")
EXECUTION = re.compile(JOB + r"-[a-z0-9][a-z0-9-]*")
ROOT = Path(os.environ.get("ROOMS3_ROOT", "/opt/ugrp/phase3_mujoco"))  # the folder that holds rooms3/
SCRATCH = Path("/tmp/rooms3-llm")
PYTHON = os.environ.get("ROOMS3_PYTHON", sys.executable)


def cell_name(structure, fail_p):
    return f"{structure}-p{round(fail_p * 100):02d}"


def checked_cell(structure, fail_p):
    """(structure, fail_p as a float) when the pilot can run that cell, else ValueError."""
    if structure not in STRUCTURES:
        raise ValueError(f"unknown structure {structure!r}")
    try:
        fail_p = float(fail_p)
    except (TypeError, ValueError):
        raise ValueError("FAIL_P must be a number") from None
    if not (math.isfinite(fail_p) and 0.0 <= fail_p <= 1.0):
        raise ValueError("FAIL_P must be in [0, 1]")
    return structure, fail_p


def pilot_cells(env):
    """The cells in PILOT_CELLS, one per task in task order, or None when it is unset."""
    text = (env.get("PILOT_CELLS") or "").strip()
    if not text:
        return None
    cells = []
    for item in text.split(","):
        structure, colon, fail_p = item.strip().partition(":")
        if not colon:
            raise ValueError("PILOT_CELLS items look like structure:fail_p, for example leader:0.2")
        cells.append(checked_cell(structure.strip(), fail_p.strip()))
    return cells


def cell_for(env, index, count):
    """(structure, fail_p) of this task: its cell in PILOT_CELLS, the pilot matrix for six tasks, or STRUCTURE and FAIL_P
    for one task."""
    cells = pilot_cells(env)
    if cells is not None:
        if "STRUCTURE" in env or "FAIL_P" in env:
            raise ValueError("PILOT_CELLS replaces STRUCTURE and FAIL_P: set one or the other")
        if count != len(cells) or not 0 <= index < count:
            raise ValueError(f"PILOT_CELLS lists {len(cells)} cells: run {len(cells)} tasks (index 0 to {len(cells) - 1})")
        return cells[index]
    if count == len(PILOT) and 0 <= index < count and "STRUCTURE" not in env:
        return PILOT[index]
    if count == 1 and "STRUCTURE" in env and "FAIL_P" in env:
        return checked_cell(env["STRUCTURE"], env["FAIL_P"])
    raise ValueError(f"no cell for task {index} of {count}: use six tasks, or one task with STRUCTURE and FAIL_P")


def cell_label(env, index, count):
    """The folder and bucket name of this task's cell. A cell that PILOT_CELLS lists more than once gets a letter for each
    of its tasks, in task order (leader-p00-a, leader-p00-b), so no two tasks write the same prefix."""
    structure, fail_p = cell_for(env, index, count)
    name = cell_name(structure, fail_p)
    cells = pilot_cells(env)
    if cells is None:
        return name
    same = [i for i, (s, p) in enumerate(cells) if cell_name(s, p) == name]
    if len(same) == 1:
        return name
    if len(same) > len(string.ascii_lowercase):
        raise ValueError(f"{len(same)} tasks share the cell {name}; at most {len(string.ascii_lowercase)} can")
    return f"{name}-{string.ascii_lowercase[same.index(index)]}"


def seed_for(env):
    try:
        seed = int(env.get("SEED", "3"))
    except ValueError:
        raise ValueError("SEED must be an integer") from None
    if seed not in SEEDS:
        raise ValueError(f"SEED must be one of {SEEDS}")
    return seed


def execution_name(name):
    if not EXECUTION.fullmatch(name or ""):
        raise ValueError("expected an execution ID for " + JOB)
    return name


def check_job(env):
    """Refuse a task that the pilot did not deploy, a repeated attempt, an unpinned image, or a missing setting."""
    if env.get("CLOUD_RUN_JOB") != JOB:
        raise ValueError("unexpected job")
    if not env.get("RESULT_BUCKET"):
        raise ValueError("RESULT_BUCKET is not set")
    if env.get("CLOUD_RUN_TASK_ATTEMPT") != "0":
        raise ValueError("refusing a repeated task attempt")
    if not REGISTRY_DIGEST.fullmatch(env.get("ROOMS3_IMAGE") or ""):
        raise ValueError("ROOMS3_IMAGE must be pinned by digest")
    if not (env.get("MODEL") or "").strip():
        raise ValueError("MODEL is not set")
    if not env.get("NIM_KEY_FILE"):
        raise ValueError("NIM_KEY_FILE is not set")


def episode_argv(structure, fail_p, seed, out, python=PYTHON, budget_s=BUDGET_S):
    return [python, "-B", "-m", "rooms3.run_llm_episode", "--structure", structure, "--seed", str(seed),
            "--fail-p", repr(fail_p), "--planner", "nim", "--budget-s", str(budget_s), "--out", str(out)]


def check_record(record, structure, fail_p, seed, rc):
    if record.get("schema") != SCHEMA:
        raise ValueError("episode.json has another schema")
    if (record.get("structure"), record.get("fail_p"), record.get("seed")) != (structure, fail_p, seed):
        raise ValueError("episode.json identifies a different cell")
    if EXIT.get(record.get("status")) != rc:
        raise ValueError("driver exit and episode.json disagree")


def file_hash(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def parent_worker():
    # The base image installs cr_task beside /opt/ugrp (the kit's helper for the GCS transfers).
    sys.path.insert(0, "/opt")
    import cr_task
    cr_task.log = lambda _message: print("GCS transfer retry", file=sys.stderr, flush=True)
    return cr_task


def run_task(env, parent, *, root=ROOT, scratch=SCRATCH, run=subprocess.run):
    check_job(env)
    execution = execution_name(env.get("CLOUD_RUN_EXECUTION"))
    index, count = int(env["CLOUD_RUN_TASK_INDEX"]), int(env["CLOUD_RUN_TASK_COUNT"])
    structure, fail_p = cell_for(env, index, count)
    seed = seed_for(env)
    cell = cell_label(env, index, count)
    work = scratch / execution / f"task-{index}"
    work.mkdir(parents=True, exist_ok=False)
    out = work / cell  # run_llm_episode creates this folder itself, so it must not exist yet
    prefix = f"rooms3-llm/{execution}/{cell}"
    argv = episode_argv(structure, fail_p, seed, out)
    meta = {"schema": META_SCHEMA, "job": JOB, "execution": execution, "image": env["ROOMS3_IMAGE"],
            "task_index": index, "task_count": count, "structure": structure, "fail_p": fail_p, "seed": seed,
            "cell": cell, "model": env["MODEL"].strip(), "attempt": 0, "driver_argv": argv, "driver_exit": None,
            "task_exit": 2, "uploaded": False}
    print(f"{execution} task {index}/{count} -> {cell}", flush=True)
    child = dict(env)
    child["ROOMS3_MODEL"] = env["MODEL"].strip()
    log = work / "driver.log"
    with log.open("x") as stream:
        try:
            rc = run(argv, stdout=stream, stderr=subprocess.STDOUT, timeout=DRIVER_S, env=child,
                     cwd=str(root)).returncode
            meta["driver_exit"] = rc
            record = json.loads((out / "episode.json").read_bytes())
            check_record(record, structure, fail_p, seed, rc)
            meta.update(driver_status=record["status"], completed=record.get("completed"),
                        rounds_used=record.get("rounds_used"), stalled=record.get("stalled"),
                        sim_s=record.get("totals", {}).get("sim_s"))
            meta["task_exit"] = 0 if rc in (0, 1) else 2
        except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
            meta["worker_error"] = f"{type(exc).__name__}: {exc}"
            print(meta["worker_error"], file=stream)
    out.mkdir(exist_ok=True)  # keep the folder for the archive even if the child never wrote it
    log.rename(out / "driver.log")
    archive = work / "full.tar.zst"
    try:
        parent.make_tar(archive, work, [cell])
        meta["archive_bytes"] = archive.stat().st_size
        meta["archive_sha256"] = file_hash(archive)
        meta["uploaded"] = parent.gcs_upload(env["RESULT_BUCKET"], prefix + "/full.tar.zst", archive)
    except Exception as exc:
        meta["archive_error"] = type(exc).__name__
    if not meta["uploaded"]:
        meta["task_exit"] = 98
    marker = work / "meta.json"
    marker.write_text(json.dumps(meta, indent=2) + "\n")
    try:
        published = parent.gcs_upload(env["RESULT_BUCKET"], prefix + "/meta.json", marker, "application/json")
    except Exception as exc:
        print(f"{prefix} marker upload failed ({type(exc).__name__})", file=sys.stderr)
        return 98
    if not published:
        return 98
    print(f"{prefix} driver={meta['driver_exit']} uploaded={meta['uploaded']} task={meta['task_exit']}", flush=True)
    return meta["task_exit"]


if __name__ == "__main__":
    sys.exit(run_task(os.environ, parent_worker()))
