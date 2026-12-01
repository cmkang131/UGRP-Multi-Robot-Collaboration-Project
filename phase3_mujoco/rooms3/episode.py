"""One offline episode: planner rounds, synchronous steps, injected failures, and a JSON log for every round.

For up to max_rounds planner rounds:
  1. The board is written as text (planner_adapter.board_text). The structure makes its calls and returns the parsed
     actions per robot (LEADER, PER_ROBOT or MISSION; see planners.py).
  2. For each step k = 1..horizon, every robot with a k-th accepted action requests it. rules.plan_round checks the
     requests against the board at the start of the step. Each accepted request is then either injected to fail
     (faults.fails: the box stays where it is) or executed on LogicalWorld. rules.settle classifies the outcome.
  3. The round is logged: the board text, the calls with their character counts, the requests, the executed actions,
     the rejections (planner-level and step-level), the injected failures and the board diff.

The episode ends when every sign's targets are delivered (completed), after max_rounds, or when a round changes nothing
and injects no failure. With the deterministic fake, that round would repeat exactly, so the episode stops as stalled.

Command line (run from the phase3_mujoco folder):
    python -m rooms3.episode --structure leader --seed 3 --door-slots single --out log.json
"""
import argparse
import json
from pathlib import Path
import sys

from rooms3 import doors, faults, planner_adapter as pa, planners
from rooms3.logical import LogicalWorld
from rooms3.rules import pad_free, pad_name, plan_round, settle

SCHEMA = "rooms3.text-episode.v1"
SCENES = Path(__file__).resolve().parent / "scenes"
DEFAULT_MAX_ROUNDS = 10
EXECUTED = ("moved", "executed_failed")   # statuses of an action whose motor stage was started (see summarize)


def load_scene(seed, door_slots="single"):
    """The scene map for a seed (0, 3 or 6). A single-slot run converts the double map with doors.to_single."""
    if door_slots not in doors.MODES:
        raise ValueError(f"door_slots must be one of {doors.MODES}, got {door_slots!r}")
    path = SCENES / f"seed-{seed}" / "map.json"
    if not path.exists():
        raise ValueError(f"no scene for seed {seed}: {path}")
    raw = json.loads(path.read_bytes())
    return doors.to_single(raw) if door_slots == "single" else raw


def _identify(track, truth):
    return track["id"]


def _place(box):
    return {"room": box["room"], "pad": box["pad"], "delivered": box["delivered"]}


def board_diff(before, after):
    """What changed during a round: boxes whose place changed, sign lists that changed, and the delivered count."""
    old = {box["id"]: box for box in before["boxes"]}
    boxes = []
    for box in after["boxes"]:
        was = old[box["id"]]
        if _place(was) != _place(box):
            boxes.append({"id": box["id"], "colour": box["colour"], "from": _place(was), "to": _place(box)})
    remaining = {rid: [before["remaining_targets"][rid], targets]
                 for rid, targets in after["remaining_targets"].items()
                 if before["remaining_targets"][rid] != targets}
    return {"boxes": boxes, "remaining_targets": remaining, "delivered": [before["delivered"], after["delivered"]]}


def summarize(robots, requests, rows, step):
    """The log entries of one step, by status: an injected failure, an executed action, or a rejection.

    Executed means the motor stage was started (status "executed_failed" before the outcome is known, "moved" after).
    Works for the logical executor and the physical one (steps.run_step), which write the same row fields.
    """
    out = {"requested": [], "executed": [], "rejections": [], "failures": []}
    for rid in robots:
        if rid not in requests:
            continue
        request, row = requests[rid], rows[rid]
        entry = {"step": step, "robot": rid, "colour": request["colour"], "to": request["to"]}
        out["requested"].append(entry)
        if row["status"] == "failed_injected":
            out["failures"].append({**entry, "box": row["expected_body"], "draw": row["draw"]})
        elif row["status"] in EXECUTED:
            out["executed"].append({**entry, "box": row.get("lifted_body") or row["expected_body"],
                                    "outcome": row["status"], "reason": row.get("reason")})
        else:
            out["rejections"].append({**entry, "reason": row.get("reason", "unknown")})
    return out


def _step(scene, world, requests, *, seed, round_no, step, fail_p):
    """One synchronous step on the logical world. Returns the entries of summarize()."""
    robots = pa.room_names(scene)
    before = world.board()
    rows, assignments = plan_round(scene, {"perceived": before, "referee": before}, requests, _identify, robots)
    for rid in robots:
        if rid not in assignments:
            continue
        row, request = rows[rid], requests[rid]
        draw = faults.failing_draw(fail_p, seed, round_no, rid, step)
        if draw is not None:
            row.update(status="failed_injected", reason="injected_failure", draw=draw)
            continue
        pad = pad_name(scene, rid, request["to"])
        if pad and not pad_free(scene, world.board()["pads"], pad):
            row["reason"] = "occupied_pad"
            continue
        world.move(rid, row["expected_body"], request["to"])
        row.update(status="executed_failed", lifted_body=row["expected_body"])
    settle(scene, rows, requests, assignments, {"referee": world.board()})
    return summarize(robots, requests, rows, step)


def start_round(scene, planner, board, round_no, history=()):
    """Ask the planner for one round's actions. history holds the logs of the earlier rounds, oldest first; their text
    (planner_adapter.feedback_block) goes to every call of this round. Returns (plans, log): the log holds the board
    text and the calls."""
    block = pa.board_text(scene, board)
    plans, unowned, calls = planner.plan(block, feedback=pa.feedback_block(scene, history))
    log = {"round": round_no, "board_text": block, "requested": [], "executed": [], "rejections": [],
           "failures": [], "parse_rejections": []}
    rejected_by_planner = [(None, p) for p in unowned] + [(rid, p) for rid, ps in plans.items()
                                                          for p in ps if p.request is None and not p.wait]
    for robot, parsed in rejected_by_planner:
        log["parse_rejections"].append({"robot": robot, "index": parsed.index, "text": parsed.text,
                                        "reason": parsed.reason})
    log["calls"] = {"count": len(calls), "prompt_chars": sum(c["prompt_chars"] for c in calls),
                    "response_chars": sum(c["response_chars"] for c in calls), "by_call": calls}
    return plans, log


def run_steps(plans, log, horizon, do_step):
    """Run the steps of one round into log. do_step(requests, step) executes one synchronous step. A step in which no
    robot requests anything (every robot waits, or has no step left) is not run, and the steps after it still are."""
    for step in range(1, min(horizon, pa.step_count(plans)) + 1):
        requests = pa.step_requests(plans, step)
        if not requests:
            continue
        out = do_step(requests, step)
        for key, values in out.items():
            log[key].extend(values)
    return log


def _round(scene, world, planner, *, seed, round_no, fail_p, horizon, history=()):
    before = world.board()
    plans, log = start_round(scene, planner, before, round_no, history)
    run_steps(plans, log, horizon, lambda requests, step: _step(scene, world, requests, seed=seed,
                                                                round_no=round_no, step=step, fail_p=fail_p))
    log["board_diff"] = board_diff(before, world.board())
    return log


def _totals(rounds):
    executed = [e for r in rounds for e in r["executed"]]
    return {
        "calls": sum(r["calls"]["count"] for r in rounds),
        "prompt_chars": sum(r["calls"]["prompt_chars"] for r in rounds),
        "response_chars": sum(r["calls"]["response_chars"] for r in rounds),
        "requested": sum(len(r["requested"]) for r in rounds),
        "moved": sum(e["outcome"] == "moved" for e in executed),
        "executed": len(executed),
        "rejected": sum(len(r["rejections"]) for r in rounds),
        "parse_rejected": sum(len(r["parse_rejections"]) for r in rounds),
        "failed": sum(len(r["failures"]) for r in rounds),
    }


def simulate(scene, structure, *, seed, fail_p=faults.DEFAULT_P, horizon=pa.HORIZON, max_rounds=DEFAULT_MAX_ROUNDS,
             llm=None, on_round=None):
    """Run one episode. Returns (log, world): the JSON-ready log and the final LogicalWorld.

    on_round(log, world), if given, is called after each round (for checks; it must not change the world).
    """
    faults.check_p(fail_p)
    world = LogicalWorld(scene)
    planner = planners.make(structure, scene, llm=llm, horizon=horizon)
    rounds, stalled = [], False
    for round_no in range(1, max_rounds + 1):
        if world.done():
            break
        log = _round(scene, world, planner, seed=seed, round_no=round_no, fail_p=fail_p, horizon=horizon,
                     history=rounds)
        rounds.append(log)
        if on_round is not None:
            on_round(log, world)
        diff = log["board_diff"]
        if not diff["boxes"] and not diff["remaining_targets"] and not log["failures"]:
            stalled = True
            break
    result = {
        "schema": SCHEMA, "seed": seed, "structure": structure, "door_slots": doors.mode(scene),
        "fail_p": fail_p, "horizon": horizon, "max_rounds": max_rounds,
        "completed": world.done(), "stalled": stalled, "rounds_used": len(rounds),
        "delivered": sum(box["delivered"] for box in world.boxes.values()),
        "targets_left": {rid: list(targets) for rid, targets in world.remaining.items()},
        "totals": _totals(rounds), "rounds": rounds,
    }
    return result, world


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run one offline text-planner episode and write its JSON log.")
    parser.add_argument("--structure", required=True, choices=sorted(planners.STRUCTURES))
    parser.add_argument("--seed", required=True, type=int,
                        help="scene map seed (0, 3 or 6); the failure draws use the same seed")
    parser.add_argument("--door-slots", choices=doors.MODES, default="single")
    parser.add_argument("--fail-p", type=float, default=faults.DEFAULT_P)
    parser.add_argument("--horizon", type=int, default=pa.HORIZON)
    parser.add_argument("--max-rounds", type=int, default=DEFAULT_MAX_ROUNDS)
    parser.add_argument("--out", help="write the JSON log to this file instead of stdout")
    args = parser.parse_args(argv)
    scene = load_scene(args.seed, args.door_slots)
    result, _ = simulate(scene, args.structure, seed=args.seed, fail_p=args.fail_p, horizon=args.horizon,
                         max_rounds=args.max_rounds)
    text = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
