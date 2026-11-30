"""Pure rules of one synchronous BoxNet step: what a request names, and whether its place is free.

The physical stepper (steps.py) and the logical offline executor (logical.py) both call these functions, so the
two paths apply the same checks. This module imports neither MuJoCo nor the hand-over package.
"""
import math


def pad_name(rid, dest):
    return f"{rid}_{dest}"


def pad_free(scene, pads_occupied, name):
    """True when a placement onto this place is allowed by its capacity, given the boxes already on it."""
    return pads_occupied.get(name, 0) < scene["pads"][name]["capacity"]


def resolve(scene, perceived, rid, action):
    """Pick the perceived box a request names, or return the reason it cannot be started."""
    colour, dest = action["colour"], action["to"]
    candidates = [b for b in perceived["boxes"] if b["room"] == rid and b["colour"] == colour
                  and b["on_floor"] and not b["delivered"]]
    if not candidates:
        return None, "box_not_observed"
    if dest == "target":
        targets = perceived["remaining_targets"][rid]
        if targets is None or colour not in targets:
            return None, "target_not_observed"
    else:
        name = pad_name(rid, dest)
        if name not in scene["pads"]:
            return None, "not_a_neighbour"
        if not pad_free(scene, perceived["pads"], name):
            return None, "occupied_pad"
    return candidates[0], None


def referee_match(truth, track, radius):
    candidates = [(math.dist(b["xy"], track["xy"]), b["id"]) for b in truth["boxes"]
                  if b["room"] == track["room"] and b["colour"] == track["colour"] and b["on_floor"]
                  and not b["delivered"] and math.dist(b["xy"], track["xy"]) <= radius]
    return min(candidates)[1] if candidates else None


def plan_round(scene, before, requests, identify, robots):
    """Validate every request against the measured start of the step, before any motor stage runs.

    Returns (rows, assignments). A row holds the request and its status; `assignments` maps each robot that may
    start its motor stage to the perceived track it selected. `identify(track, truth)` names the body the
    referee associates with that track.
    """
    rows, assignments = {}, {}
    for rid in robots:
        action = requests.get(rid)
        row = rows[rid] = {"requested": action, "status": "idle" if action is None else "not_doable"}
        if action is None:
            continue
        track, reason = resolve(scene, before["perceived"], rid, action)
        if reason:
            row["reason"] = reason
            continue
        name = pad_name(rid, action["to"])
        if name in scene["pads"] and not pad_free(scene, before["referee"]["pads"], name):
            row["reason"] = "occupied_pad"
            continue
        # The referee associates body identity only after the own camera has selected a track.
        # The motor backend receives just the observed track. Finger contact identifies the lifted body.
        row.update(track=track, expected_body=identify(track, before["referee"]))
        assignments[rid] = track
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
                at_goal = b["pad"] == pad_name(rid, dest)
            row["landed_as_requested"] = b["on_floor"] and at_goal
        if "reason" in row:
            continue
        if b is None or row["lifted_body"] != expected:
            row["reason"] = "grasp_identity"
        elif row["landed_as_requested"]:
            row["status"] = "moved"
        else:
            row["reason"] = "missed_landing"
