"""One physical planner episode: planner rounds on the MuJoCo scene, each accepted request run through steps.run_step.

The round loop is episode.py's: the planner is called once per round, steps 1..horizon run the k-th accepted action of
each robot, faults.py decides the injected failures, the round's board diff is taken, and STALL_ROUNDS (2) rounds in
a row that change no box and inject no failure end the episode as stalled. This differs from episode.py, which stops at
the first such round: the physical planner may recover after one quiet round, so one quiet round does not end the run.
The executor is physical, with these differences:

- The planner reads the camera board (snapshot["perceived"]). Completion and the board diff use the referee board
  (snapshot["referee"]). Every step ends with a fresh measurement (run_step's "after"), and that measurement is the board
  the next step or round reads, so the board is re-measured after each step and each round.
- An accepted request runs through steps.run_step: the frozen grasp actor, drive and release stages. An injected failure
  is decided before any motor stage starts, and the box stays where it is. A physical stage that fails (a missed grasp,
  a lost box, an unsettled release) is logged with its reason, and the box stays where the referee measures it.
- The rules are single-slot: the scene given to the stepper is doors.to_single(map.json), so each door has one shared
  place at its centre. The bundle's scene.xml is the double-slot one that check_step uses. Its tape marks are visual only
  (contype 0) and are not regenerated here.

Command line (run from the phase3_mujoco folder, with the hand-over package and exec-repo available):
    python -m rooms3.run_llm_episode --structure mission --seed 3 --planner nim --out <new folder>
    python -m rooms3.run_llm_episode --structure leader --seed 3 --planner fake --approach-only r1 --out <new folder>

--planner nim starts the NIM broker (rooms3.llm_nim) before the audit guard is installed. The key is read only by that
child process, from the file named by NIM_KEY_FILE, and ROOMS3_MODEL names the model. --planner fake (the default) uses
the scripted solver and makes no network call. --approach-only R stops before the first grasp, after the chassis of
robot R has driven to its first pick (a component probe; it needs no grasp actor).

Output folder (created new): episode.json (schema rooms3.physical-episode.v1), initial.json, rounds/round-NN.json,
steps/round-NN-step-K.json, and the MotionWorld logs and camera frames (events.jsonl, controls.jsonl, *.jpg).

Exit codes: 0 completed, 1 incomplete (max rounds, stalled, or no time for another round), 2 error, 3 approach probe.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from contextlib import ExitStack
from pathlib import Path
import sys
import time

from rooms3 import checks, doors, episode, faults, llm_nim, planner_adapter as pa, planners
from rooms3.rules import resolve

SCHEMA = "rooms3.physical-episode.v1"
MODE = "rooms3-llm"
BUDGET_S = checks.LIMITS[MODE]["budget"]
EXIT = {"completed": 0, "incomplete": 1, "error": 2, "partial": 3}
GRASP_REASONS = ("grasp_failed", "grasp_identity")   # a failed donor pick, or a lifted body that is not the expected one
STALL_ROUNDS = 2   # consecutive rounds that change no box and inject no failure before the episode stops as stalled


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--structure", required=True, choices=sorted(planners.STRUCTURES))
    parser.add_argument("--seed", required=True, type=int, choices=checks.SEEDS, help="scene seed (0, 3 or 6)")
    parser.add_argument("--planner", choices=("nim", "fake"), default="fake",
                        help="nim: the NIM model through the broker (needs ROOMS3_MODEL and NIM_KEY_FILE); "
                             "fake: the scripted solver, no network (default)")
    parser.add_argument("--fail-p", type=float, default=faults.DEFAULT_P,
                        help="probability that an accepted action is injected to fail (default %(default)s)")
    parser.add_argument("--horizon", type=int, default=pa.HORIZON, help="steps per round (default %(default)s)")
    parser.add_argument("--max-rounds", type=int, default=episode.DEFAULT_MAX_ROUNDS)
    parser.add_argument("--budget-s", type=int, default=BUDGET_S,
                        help="wall-clock budget for the whole episode in seconds (default %(default)s)")
    parser.add_argument("--approach-only", choices=("r1", "r2", "r3"),
                        help="stop before the first grasp, after the robot's chassis reaches its first pick")
    parser.add_argument("--out", required=True, type=Path, help="a new folder for the outputs")
    args = parser.parse_args(argv)
    try:
        faults.check_p(args.fail_p)
    except ValueError as exc:
        parser.error(str(exc))
    if args.horizon < 1:
        parser.error("--horizon must be at least 1")
    if args.max_rounds < 1:
        parser.error("--max-rounds must be at least 1")
    if args.budget_s < 1:
        parser.error("--budget-s must be a positive number of seconds")
    return args


def bundle_path(seed):
    return (Path(__file__).resolve().parents[1] / checks.scene_path(seed)).resolve()


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


def finished(snapshot):
    """True when the referee sees every sign's targets delivered."""
    return not any(snapshot["referee"]["remaining_targets"].values())


def stalled(log):
    """True when a round changed no box's place and injected no failure. rounds_loop stops only after STALL_ROUNDS such
    rounds in a row (see the module docstring for why this differs from episode.py)."""
    diff = log["board_diff"]
    return not diff["boxes"] and not diff["remaining_targets"] and not log["failures"]


def can_start_round(elapsed_s, last_round_s, budget_s):
    """A round starts only when the previous round's duration still fits in the budget. The alarm is the hard stop."""
    return elapsed_s + last_round_s <= budget_s


def round_outcomes(log, sim_start, sim_end, files):
    """The physical outcomes of one round: moved and failed executions, grasp failures, reasons and sim time."""
    outcomes = Counter(e["outcome"] for e in log["executed"])
    reasons = Counter(e["reason"] for e in log["executed"] if e["outcome"] == "executed_failed" and e.get("reason"))
    return {"sim_s": [sim_start, sim_end], "moved": outcomes.get("moved", 0),
            "executed_failed": outcomes.get("executed_failed", 0), "injected": len(log["failures"]),
            "grasp_failures": sum(reasons[r] for r in GRASP_REASONS),
            "failure_reasons": dict(sorted(reasons.items())),
            "rejection_reasons": dict(sorted(Counter(r["reason"] for r in log["rejections"]).items())),
            "steps": list(files)}


class Physical:
    """The MuJoCo world and the latest measured board. One synchronous step at a time, each ending in a measurement."""

    def __init__(self, scene, world, backend, snapshot, out, *, seed, fail_p, run_step=None):
        self.scene, self.w, self.backend, self.snap = scene, world, backend, snapshot
        self.out, self.seed, self.fail_p = out, seed, fail_p
        self._run_step = run_step   # None: rooms3.steps.run_step (imported on first use: it needs the hand-over package)
        self.round_no, self.files = 0, []
        (out / "steps").mkdir()

    def sim_s(self):
        return float(self.w.record.now)

    def step(self, requests, step):
        """Run one synchronous step. Returns the entries of episode.summarize, as episode.run_steps expects."""
        run_step = self._run_step
        if run_step is None:
            from rooms3.steps import run_step
        round_no = self.round_no
        result = run_step(self.scene, requests, self.backend, before=self.snap,
                          inject=lambda rid: faults.failing_draw(self.fail_p, self.seed, round_no, rid, step))
        self.snap = result["after"]
        name = f"steps/round-{round_no:02d}-step-{step}.json"
        write_json(self.out / name, result)
        self.files.append(name)
        return episode.summarize(pa.room_names(self.scene), requests, result["actions"], step)


def play_round(scene, planner, physical, round_no, *, horizon, history=()):
    """One round: the planner reads the camera board (and the earlier rounds in history), the steps run physically, and
    the referee board gives the diff."""
    physical.round_no, physical.files = round_no, []
    before = physical.snap["referee"]
    sim_start = physical.sim_s()
    plans, log = episode.start_round(scene, planner, physical.snap["perceived"], round_no, history)
    episode.run_steps(plans, log, horizon, physical.step)
    log["board_diff"] = episode.board_diff(before, physical.snap["referee"])
    log["physical"] = round_outcomes(log, sim_start, physical.sim_s(), physical.files)
    return log


def approach_probe(args, scene, planner, physical, result):
    """Plan round 1, then drive robot R's chassis to its first pick. Returns the exit code of a completed probe."""
    plans, log = episode.start_round(scene, planner, physical.snap["perceived"], 1)
    rid = args.approach_only
    request = pa.step_requests(plans, 1).get(rid)
    if request is None:
        raise ValueError(f"approach selection: {rid} has no first accepted request")
    track, reason = resolve(scene, physical.snap["perceived"], rid, request)
    if reason:
        raise ValueError(f"approach selection: {reason}")
    start = physical.w.actual_pose(rid)
    policy = physical.backend.prepare(rid, track)
    policy.approach(rid, "donor", 1)
    result.update(status="partial", stage="before_grasp", robot=rid, request=request, selected_track=track,
                  chassis_start=start, chassis_end=physical.w.actual_pose(rid), calls=log["calls"])
    return EXIT["partial"]


def rounds_loop(args, scene, planner, physical, result, started):
    """Planner rounds until the referee sees every target delivered, or a stop rule applies. Returns the exit code."""
    write_dir = physical.out / "rounds"
    write_dir.mkdir()
    rounds, last_round_s, stop, stalled_flag, quiet = [], 0.0, None, False, 0
    for round_no in range(1, args.max_rounds + 1):
        if finished(physical.snap):
            break
        if not can_start_round(time.monotonic() - started, last_round_s, args.budget_s):
            stop = "budget: the next round may not finish inside the budget"
            break
        began = time.monotonic()
        log = play_round(scene, planner, physical, round_no, horizon=args.horizon, history=rounds)
        last_round_s = time.monotonic() - began
        rounds.append(log)
        write_json(write_dir / f"round-{round_no:02d}.json", log)
        quiet = quiet + 1 if stalled(log) else 0
        if quiet >= STALL_ROUNDS:
            stop, stalled_flag = "stalled: two rounds in a row changed no box and injected no failure", True
            break
    completed = finished(physical.snap)
    if not completed and stop is None:
        stop = "max rounds reached"
    ref = physical.snap["referee"]
    totals = episode._totals(rounds)
    totals.update(sim_s=physical.sim_s(), grasp_failures=sum(r["physical"]["grasp_failures"] for r in rounds))
    status = "completed" if completed else "incomplete"
    result.update(status=status, stage="complete" if completed else "stopped", completed=completed,
                  stalled=stalled_flag, rounds_used=len(rounds), delivered=ref["delivered"],
                  targets_left={rid: list(t) for rid, t in ref["remaining_targets"].items()}, totals=totals,
                  final_differences=physical.snap["differences"], rounds=rounds)
    if not completed:
        result["reason"] = stop
    return EXIT[status]


def run(args, bundle, out, scene_map, result, broker, started):
    import cv2
    import mujoco
    from rooms3.check_step import actor_files, close_native, load_actor, measure_initial, open_native

    scene = doors.to_single(scene_map)   # the single-slot rules for this run; the bundle and its XML are unchanged
    checkpoint, missing = actor_files()
    result.update(mujoco=mujoco.__version__, opencv=cv2.__version__, stage="compile_and_bind",
                  missing_actor_files=missing, station_tilt="ignore")
    planner = planners.make(args.structure, scene, llm=broker, horizon=args.horizon)
    with ExitStack() as stack:
        w, backend = open_native(bundle, scene, out, stack, result)
        try:
            if args.approach_only is None:
                result["stage"] = "load_local_grasp_actor"
                backend.actor = load_actor(checkpoint, missing, args.seed, result)
            snap = measure_initial(w, scene, backend, out, result)
            physical = Physical(scene, w, backend, snap, out, seed=args.seed, fail_p=args.fail_p)
            if args.approach_only is not None:
                result["stage"] = "approach"
                return approach_probe(args, scene, planner, physical, result)
            result["stage"] = "execute_rounds"
            return rounds_loop(args, scene, planner, physical, result, started)
        finally:
            close_native(w, result)


def execute(args, bundle, out, result, broker, started):
    from rooms3.runtime import configure

    scene_map = json.loads((bundle / "map.json").read_bytes())
    result.update(stage="configure", seed=scene_map["source"]["seed"],
                  xml_sha256=hashlib.sha256((bundle / "scene.xml").read_bytes()).hexdigest())
    configure(bundle, out)
    cwd = Path.cwd()
    os.chdir(out)
    try:
        return run(args, bundle, out, scene_map, result, broker, started)
    finally:
        os.chdir(cwd)


def main(argv=None):
    args = parse_args(argv)
    from rooms3.check_step import wall_budget   # lazy: the hand-over package is needed from here on

    bundle, out = bundle_path(args.seed), args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    result = {"schema": SCHEMA, "scene": bundle.name, "seed": args.seed, "structure": args.structure,
              "planner": args.planner, "fail_p": args.fail_p, "horizon": args.horizon,
              "max_rounds": args.max_rounds, "budget_s": args.budget_s, "door_slots": "single",
              "status": "error", "stage": "inputs"}
    cwd, broker, rc = Path.cwd(), None, EXIT["error"]
    try:
        if args.planner == "nim":
            # Before configure(): the broker child is the only process that opens sockets to the model service.
            llm_nim.check_config()
            result["model"] = os.environ["ROOMS3_MODEL"].strip()
            broker = llm_nim.Broker.start()
        started = time.monotonic()
        with wall_budget(args.budget_s, "llm-episode"):
            rc = execute(args, bundle, out, result, broker, started)
    except Exception as exc:  # the record says what failed; the message never carries the key
        result.update(status="error", reason=f"{type(exc).__name__}: {exc}")
        rc = EXIT["error"]
    finally:
        os.chdir(cwd)
        if broker is not None:
            broker.close()
        write_json(out / "episode.json", result)
    print(result["status"], result.get("reason", result["stage"]))
    return rc


if __name__ == "__main__":
    sys.exit(main())
