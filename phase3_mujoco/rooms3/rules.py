"""Pure rules of one synchronous BoxNet step: what a request names, and whether its place is free.

The physical stepper (steps.py) and the logical offline executor (logical.py) both call these functions, so the
two paths apply the same checks. This module imports neither MuJoCo nor the hand-over package.

A request is {"colour": "red" | "blue", "to": "target" | <neighbour room id>}. The neighbour form names the door
place between the requesting room and that neighbour (see doors.py). A box waiting on a shared door place can be
picked by either neighbour: to "target" it is carried into the picker's room, to a neighbour it is passed on
(a forward move: pick from one place, set down on another, as one action).
"""
import math

from rooms3 import doors

# plan_round's rejection for a camera track that no referee body matches. The reason comes from the referee, so it stays
# in the logs and out of the planner's prompt (planner_adapter._rejection_lines skips these codes).
UNMATCHED = "box_unmatched"
REFEREE_ONLY_REASONS = frozenset({UNMATCHED})


def pad_name(scene, rid, dest):
    """Place a request sets a box down on, or None for a delivery or a non-neighbour destination."""
    if dest == "target":
        return None
    return doors.slot_name(scene, rid, dest)


def pad_free(scene, pads_occupied, name):
    """True when a placement onto this place is allowed by its capacity, given the boxes already on it."""
    return pads_occupied.get(name, 0) < scene["pads"][name]["capacity"]


def resolve(scene, perceived, rid, action, claimed=frozenset()):
    """Pick the perceived box a request names, or return the reason it cannot be started.

    Boxes in the requesting room come first, then boxes on the shared places it touches (in place-name order).
    `claimed` holds the track ids already taken by earlier robots in the same step.
    """
    colour, dest = action["colour"], action["to"]
    own = [b for b in perceived["boxes"] if b["room"] == rid and b["colour"] == colour
           and b["on_floor"] and not b["delivered"]]
    places = set(doors.shared_slots_of(scene, rid))
    loose = sorted((b for b in perceived["boxes"] if b["room"] is None and b["pad"] in places
                    and b["colour"] == colour and b["on_floor"] and not b["delivered"]),
                   key=lambda b: (b["pad"], b["id"]))
    candidates = own + loose
    if not candidates:
        return None, "box_not_observed"
    free = [b for b in candidates if b["id"] not in claimed]
    if not free:
        return None, "box_claimed"
    if dest == "target":
        targets = perceived["remaining_targets"][rid]
        if targets is None or colour not in targets:
            return None, "target_not_observed"
        return free[0], None
    name = pad_name(scene, rid, dest)
    if name is None:
        return None, "not_a_neighbour"
    movable = [b for b in free if b["pad"] != name]
    if not movable:
        return None, "already_at_destination"   # The only box free to move already sits on this place.
    if not pad_free(scene, perceived["pads"], name):
        return None, "occupied_pad"
    return movable[0], None


def referee_match(truth, track, radius):
    candidates = [(math.dist(b["xy"], track["xy"]), b["id"]) for b in truth["boxes"]
                  if b["room"] == track["room"] and b["colour"] == track["colour"] and b["on_floor"]
                  and not b["delivered"] and math.dist(b["xy"], track["xy"]) <= radius]
    return min(candidates)[1] if candidates else None


def plan_round(scene, before, requests, identify, robots):
    """Validate every request against the measured start of the step, before any motor stage runs.

    Returns (rows, assignments). A row holds the request and its status. `assignments` maps each robot that may
    start its motor stage to the perceived track it selected. `identify(track, truth)` names the body the referee
    associates with that track. Two robots never select the same track in one step, and two never set down on the
    same place in one step (the second is `pad_reserved`; the motor stage re-checks the place as well).

    A track that identify() cannot tie to any body is rejected as `box_unmatched` before any motor stage runs. In the
    2026-11-30 cloud pilot every such track (17 moves, none moved) lay 5-12 cm from a box the referee had already
    delivered (16 times r3's red box, 5 cm from the wall) that the camera board still showed undelivered on the floor:
    the robot drove to that box and made up to four grasp attempts on it.
    """
    rows, assignments, claimed, reserved = {}, {}, set(), set()
    for rid in robots:
        action = requests.get(rid)
        row = rows[rid] = {"requested": action, "status": "idle" if action is None else "not_doable"}
        if action is None:
            continue
        track, reason = resolve(scene, before["perceived"], rid, action, frozenset(claimed))
        if reason:
            row["reason"] = reason
            continue
        name = pad_name(scene, rid, action["to"])
        if name and not pad_free(scene, before["referee"]["pads"], name):
            row["reason"] = "occupied_pad"
            continue
        if name and name in reserved:
            row["reason"] = "pad_reserved"
            continue
        # The referee associates body identity only after the own camera has selected a track.
        # The motor backend receives just the observed track. Finger contact identifies the lifted body.
        expected = identify(track, before["referee"])
        row.update(track=track, expected_body=expected)
        if expected is None:
            row["reason"] = UNMATCHED   # nothing the referee counts as a free box stands where the camera saw one
            continue
        assignments[rid] = track
        claimed.add(track["id"])
        if name:
            reserved.add(name)
    return rows, assignments


def settle(scene, rows, requests, assignments, after):
    """Classify each started motor stage from the referee's measurement after the stage."""
    bodies = {b["id"]: b for b in after["referee"]["boxes"]}
    for rid in assignments:
        row = rows[rid]
        expected = row["expected_body"]
        b, dest = bodies.get(expected), requests[rid]["to"]
        if b is not None:
            row["measured_landing"] = b
            if dest == "target":
                at_goal = b["delivered"] and b["room"] == rid
            else:
                at_goal = b["pad"] == pad_name(scene, rid, dest)
            row["landed_as_requested"] = b["on_floor"] and at_goal
        if "reason" in row:
            continue
        if b is None or row["lifted_body"] != expected:
            row["reason"] = "grasp_identity"
        elif row["landed_as_requested"]:
            row["status"] = "moved"
        else:
            row["reason"] = "missed_landing"
