"""One synchronous BoxNet step. Resolve all requests before running any motor stages."""
from handover.records import StopTrial
from handover import criteria
from rooms3.board import differences, landed
from rooms3.maps import ROBOTS
from rooms3.rules import pad_free, pad_name, plan_round, referee_match, resolve, settle


def snapshot(scene, sensors):
    perceived, views = sensors.observe()
    truth, witnesses = sensors.referee()
    return {"perceived": perceived, "referee": truth, "views": views, "witnesses": witnesses,
            "differences": differences(scene, truth, perceived)}


def release_held(policy, rid):
    from harness import grasp_act_contract as contract
    from harness.release_code_v1 import ReleaseCodeV1

    policy.stage = "release"
    world = policy.w
    p = world.witness()
    policy.rec.event("station_hold", robot=rid, rule="ignore", pose=p)
    if not criteria.held(p, rid, ignore_tilt=True):
        raise StopTrial("station_hold", "no bilateral hold and clearance at the station")
    world.carrying = None
    replay = ReleaseCodeV1(contract, world.pwm[rid])
    detached = False
    for _ in range(len(replay.rows)):
        row, _ = replay.step(policy.rec.now)
        world.control(rid, row)
        p = world.witness()
        if not detached and criteria.free(p):
            policy.rec.event("detached", robot=rid, pose=p, grip_pwm=row["pwm"]["1"])
            if row["pwm"]["1"] <= 1550:
                raise StopTrial("early_detach", "lost both contacts before gripper opening")
            detached = True
    rest = []
    for _ in range(10):
        policy.idle(rid)
        rest.append(world.witness())
    policy.rec.event("placement", robot=rid, rest=rest, frame=policy.photo("landed"))
    if not detached or not all(landed(p) for p in rest):
        raise StopTrial("unsettled_release", "box did not detach and rest on the floor")


def run_step(scene, requests, backend, *, before=None, inject=None):
    """One synchronous step. inject(rid) returns the failure draw when that accepted action is injected to fail
    (faults.failing_draw); its motor stage then does not run and its box stays where it was."""
    if set(requests) - set(ROBOTS):
        raise ValueError("step contains an unknown robot")
    before = snapshot(scene, backend) if before is None else before
    rows, assignments = plan_round(scene, before, requests,
                                   lambda track, truth: referee_match(truth, track, backend.identity_radius),
                                   ROBOTS)
    for rid, track in assignments.items():
        row, action = rows[rid], requests[rid]
        draw = None if inject is None else inject(rid)
        if draw is not None:
            row.update(status="failed_injected", reason="injected_failure", draw=draw)
            continue
        pad = pad_name(scene, rid, action["to"])
        if pad and not pad_free(scene, backend.referee()[0]["pads"], pad):
            row["reason"] = "occupied_pad"   # An earlier physical move may have dropped a box here.
            continue
        row["status"] = "executed_failed"
        try:
            row["lifted_body"] = backend.move(rid, track, action["to"])
        except StopTrial as exc:
            if exc.stage == "room_limit":
                raise  # Stop integration immediately if a chassis centre ever crosses its room.
            row.update(reason=exc.stage, detail=str(exc))
            backend.recover(rid)

    after = snapshot(scene, backend)
    settle(scene, rows, requests, assignments, after)
    return {"before": before, "actions": rows, "after": after}
