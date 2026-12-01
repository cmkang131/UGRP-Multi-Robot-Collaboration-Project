"""Text planner adapter: the rooms3 board as text, and planner replies as rooms3 requests.

Text board (one block per planner call; the format is rooms3's own and must be aligned with the text experiment's
board_text before any real-model run):

    BOARD 1x3 (three rooms in a row, room 1 is the west end). Door places: <one shared place per door, capacity 1 |
      two directed places per door, capacity 1 each>.
    ROOM 1 (robot r1): floor boxes: red, blue | sign wants: red
    ...
    DOOR door[1,2]: red            (single: the box on the shared place, or "empty")
    DOOR door[1,2] (room 1 to room 2): occupied | empty     (double)
    DELIVERED: none
    END BOARD

Planner actions (one per segment, separated by ";" or line breaks; bullets and "rN:" labels are allowed, either on a
line or on one segment):

    move(red, target)          carry a red box into the robot's room and set it on the sign (deliver)
    move(red, door[1,2])       set a red box on the door between rooms 1 and 2
                               (single: either neighbour may use the place; a box already on a neighbouring place
                               is picked and passed on, which is the forward move)
                               (double: only the sender may use door[sender,receiver])
    wait                       the robot does nothing in this step (also written wait()); the step is still counted

Central intents (the MISSION structure's first call; one line per robot):

    r1: deliver red | r1: pass blue | r2: wait

Rejections carry one of: syntax, unknown_colour, no_such_door, not_your_door, over_horizon, unlabelled,
unknown_robot, not_your_robot.
Room and door numbers come from the map's room order: room n is the n-th room, robot rN is in room n.
The prompt wording (render_prompt) is ported from the 2D BoxNet2 prompts; see PROMPT-ALIGNMENT.md.
"""
from dataclasses import dataclass
import json
import re

from rooms3 import doors
from rooms3.rules import REFEREE_ONLY_REASONS

HORIZON = 5
COLOURS = ("red", "blue")
BOARD_HEADER = "BOARD 1x3"
ROLES = ("leader", "robot", "intent")
# Prompt wording, ported from the 2D BoxNet2 matched prompts (matched_protocol.py, boxnet2.py, prompt_env1.py) that the
# verified text runs sent. Each constant names its source and every change in PROMPT-ALIGNMENT.md beside this file.
GOAL_TEXT = ("Match all boxes to their colour-coded targets: every box must end on the sign of a room whose sign wants "
             "its colour. Boxes reach other rooms only through door places.")
TASK_TEXT = ("Each robot occupies one room: robot rN is in room N, and the rooms are in a row (room 1 is the west end). "
             "It can move one box in its room, or one box on a door place next to its room, to a door place next to "
             "its room, or to its target, which is the sign of its own room. Each room can contain multiple boxes.")
ACTIONS_TEXT = ("Actions are move(<colour>, target) and move(<colour>, door[a,b]), where <colour> is red or blue. "
                "In move(<colour>, target), target is the sign of the robot's own room, and the sign must want that "
                "colour. In move(<colour>, door[a,b]), door[a,b] is the door place between rooms a and b, and a robot "
                "may use only the door places next to its own room. Example actions are move(red, target) and "
                "move(red, door[1,2]).")
DOOR_TEXT = {
    "single": ("Door places: the board says one shared place per door, so either neighbouring room may use it. A box "
               "lying on a door place next to a robot's room can be picked up and carried on in the same action: to "
               "that robot's target, or to another door place next to its room."),
    "double": ("Door places: the board says two directed places per door, so only the room named first may use "
               "door[a,b]. The box then belongs to the room named second, and from then on it can be picked up like "
               "any box in that room."),
}
COLLISION_TEXT = ("[Do remember that each door place can only contain at most one box! Hence, you need to avoid the "
                  "collision of boxes. Actions like move two boxes onto the same door place at the same time or move "
                  "one box onto a door place that already has one box are not allowed!]")
LEADER_WRITER = "Write one line for every robot, choosing the actions of all robots."
LEADER_FORMAT = ("Specify your action plan in this format: one line per robot, starting with its label rN: and followed "
                 "by that robot's actions separated by ';'. Give every robot one line: a robot with no task next gets its "
                 "label alone, rN:. A robot may write wait for a step in which it does nothing, and its later actions "
                 "keep their steps.")
LEADER_LIMIT = "Plan at most {horizon} steps for each robot, in execution order; an action or a wait takes one step."
LEADER_EXAMPLE = ("r1: move(red, target); move(blue, door[1,2])", "r2:", "r3: wait; move(red, door[3,2])")
ROBOT_WRITER = ("Write an individual line for every step, choosing only the actions of your robot, the one named on the "
                "ROBOT line below. Do not name other robots or write their actions.")
ROBOT_FORMAT = ("Each line is one action of that robot, in execution order, using the move syntax above, or wait for a "
                "step in which the robot does nothing. If the robot has nothing to do, reply with its label alone, rN:.")
ROBOT_LIMIT = "Plan at most {horizon} steps, in execution order; an action or a wait takes one step."
ROBOT_EXAMPLE = ("move(red, target)",)
ASSUME_ALL = "Assume the earlier actions have been executed."
ASSUME_OWN = "Assume your own earlier actions have been executed."
INTENT_WRITER = ("Give every robot one intent for this round: deliver <colour> means it carries a box of that colour to "
                 "its target, move(<colour>, target); pass <colour> means it sets a box of that colour on a door place "
                 "next to its room, move(<colour>, door[a,b]); wait means it does nothing this round.")
INTENT_LIMIT = "Each robot then plans at most {horizon} actions, in execution order."
INTENT_FORMAT = "Reply with one line per robot: rN: deliver red, rN: pass blue, or rN: wait."
INTENT_EXAMPLE = ("r1: deliver red", "r2: pass blue", "r3: wait")
INTENT_NOTE = ("The INTENT line below is the central planner's intent for your robot this round. deliver <colour> means "
               "move(<colour>, target) comes first; pass <colour> means move(<colour>, door[a,b]) comes first, onto a "
               "door place next to your room; wait means reply with your label alone, rN:. Carry out the intent with "
               "your first action when the board allows it, then add more actions up to the limit. If the board does "
               "not allow it, plan your own actions.")
BREVITY = "Respond concisely."
FINAL = "Reply with only these lines."
BOARD_HEADING = "Current board:"
ACTION_RE = re.compile(r"move\(\s*(?:box_)?([a-z]+)\s*,\s*(target|door\[\s*(\d+)\s*,\s*(\d+)\s*\])\s*\)")
WAIT_RE = re.compile(r"wait(?:\(\s*\))?")
LABEL_RE = re.compile(r"^(r\d+)\s*:\s*(.*)$")
BULLET_RE = re.compile(r"^(?:[-*]|\d+[.)])\s+")
INTENT_RE = re.compile(r"^(r\d+)\s*:\s*(?:(deliver|pass)\s+(%s)|(wait))$" % "|".join(COLOURS))
ROOM_RE = re.compile(r"^ROOM (\d+) \(robot (r\d+)\): floor boxes: (.*) \| sign wants: (.*)$")
DOOR_RE = re.compile(r"^DOOR door\[(\d+),(\d+)\][^:]*: (.*)$")
DELIVERED_RE = re.compile(r"^DELIVERED: (.*)$")
# Earlier rounds, ported from the 2D matched prompt of the verified BoxNet2 run (matched_protocol.HISTORY_HEADING,
# prompt_env1.state_action_history, run.json history_window 100000). Sources and changes: PROMPT-ALIGNMENT.md.
HISTORY_HEADING = "Earlier executed state and action pairs:"
HISTORY_WINDOW = 100000   # tokens, counted as prompt_env1.history_tokens counts them
REJECTED_HEADING = "Not doable now (rejected in the previous round, not carried out):"
NO_REJECTIONS = "none."
# Plain-English meaning of each step-level rejection code (rules.resolve, rules.plan_round, steps.run_step).
REASON_TEXT = {
    "target_not_observed": "the sign in that robot's room does not want that colour (or is not seen)",
    "occupied_pad": "that door place already has a box",
    "box_not_observed": "no box of that colour is seen where the robot can reach",
    "already_at_destination": "the box is already there",
    "box_claimed": "the boxes of that colour in reach are already taken by other robots in this step",
    "pad_reserved": "another robot sets a box on that door place in this step",
    "not_a_neighbour": "that door place is not next to this robot's room",
    "unknown": "the reason was not recorded",
}


@dataclass(frozen=True)
class Parsed:
    """One planner segment: the request it asks for, or the reason it was not accepted.

    `index` is the 1-based position of the segment in the whole reply. A wait is `wait` True: it takes a step and asks
    for nothing, so its request and reason are both None.
    """
    index: int
    text: str
    request: dict = None
    reason: str = None
    wait: bool = False


def room_names(scene):
    return list(scene["rooms"])


def _listed(items):
    return ", ".join(sorted(items)) if items else "none"


def board_text(scene, board):
    """Render a board (the schema of logical.py / board.rebuild) as the text block the planner reads."""
    names = room_names(scene)
    shared = doors.mode(scene) == "single"
    places = "one shared place per door, capacity 1" if shared else "two directed places per door, capacity 1 each"
    lines = [f"{BOARD_HEADER} (three rooms in a row, room 1 is the west end). Door places: {places}."]
    for number, rid in enumerate(names, 1):
        floor = [b["colour"] for b in board["boxes"] if b["room"] == rid and b["on_floor"] and not b["delivered"]]
        wants = board["remaining_targets"][rid]
        lines.append(f"ROOM {number} (robot {rid}): floor boxes: {_listed(floor)} | "
                     f"sign wants: {'not seen' if wants is None else _listed(wants)}")
    for a in range(1, len(names)):
        west, east = names[a - 1], names[a]
        pairs = [(a, a + 1, west, east)] + ([] if shared else [(a + 1, a, east, west)])
        for number_from, number_to, sender, receiver in pairs:
            name = doors.slot_name(scene, sender, receiver)
            on_place = [b["colour"] for b in board["boxes"] if b["pad"] == name]
            if shared:
                lines.append(f"DOOR door[{number_from},{number_to}]: {on_place[0] if on_place else 'empty'}")
            else:
                state = "occupied" if on_place else "empty"
                lines.append(f"DOOR door[{number_from},{number_to}] (room {number_from} to room {number_to}): {state}")
    delivered = [b["colour"] for b in board["boxes"] if b["delivered"]]
    lines.append(f"DELIVERED: {_listed(delivered)}")
    lines.append("END BOARD")
    return "\n".join(lines)


def _items(value):
    value = value.strip()
    if value == "none":
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def parse_board_text(text):
    """Read a board block back. Returns mode, rooms (by number), doors (by (a, b)) and delivered colours."""
    result = {"mode": "single", "rooms": {}, "doors": {}, "delivered": []}
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith(BOARD_HEADER):
            result["mode"] = "double" if "two directed places" in line else "single"
            continue
        match = ROOM_RE.match(line)
        if match:
            number, robot, floor, wants = match.groups()
            result["rooms"][int(number)] = {"robot": robot, "floor": _items(floor),
                                            "wants": None if wants.strip() == "not seen" else _items(wants)}
            continue
        match = DOOR_RE.match(line)
        if match:
            a, b, value = match.groups()
            result["doors"][(int(a), int(b))] = value.strip()
            continue
        match = DELIVERED_RE.match(line)
        if match:
            result["delivered"] = _items(match.group(1))
    return result


def _clean(text):
    text = text.strip().strip("`").strip()
    return BULLET_RE.sub("", text).strip().strip("`").strip()


def _segments(text):
    """(index, label, segment) triples in reply order. A label is an "rN:" that starts a line or one segment."""
    out = []
    for line in text.splitlines():
        line = _clean(line)
        line_label = None
        match = LABEL_RE.match(line)
        if match:
            line_label, line = match.group(1), match.group(2)
        for segment in line.split(";"):
            label, segment = line_label, _clean(segment)
            match = LABEL_RE.match(segment)
            if match:
                label, segment = match.group(1), match.group(2).strip()
            if segment:
                out.append((len(out) + 1, label, segment))
    return out


def _request(scene, robot, segment, colours):
    match = ACTION_RE.fullmatch(segment)
    if not match:
        return None, "syntax"
    colour = match.group(1)
    if colour not in colours:
        return None, "unknown_colour"
    if match.group(2) == "target":
        return {"colour": colour, "to": "target"}, None
    a, b = int(match.group(3)), int(match.group(4))
    names = room_names(scene)
    if not (1 <= a <= len(names) and 1 <= b <= len(names)) or abs(a - b) != 1:
        return None, "no_such_door"
    if doors.mode(scene) == "single":
        if robot not in (names[a - 1], names[b - 1]):
            return None, "not_your_door"
        dest = names[b - 1] if robot == names[a - 1] else names[a - 1]
    else:
        if robot != names[a - 1]:
            return None, "not_your_door"
        dest = names[b - 1]
    return {"colour": colour, "to": dest}, None


def _judge(scene, robot, segments, horizon, colours):
    """Parsed entries for one robot's segments. Each accepted action or wait takes the robot's next step, and a step past
    the horizon is rejected as over_horizon. A rejected segment takes no step, so the steps after it keep their numbers."""
    parsed, steps = [], 0
    for index, _, segment in segments:
        if WAIT_RE.fullmatch(segment):
            steps += 1
            reason = "over_horizon" if steps > horizon else None
            parsed.append(Parsed(index, segment, None, reason, wait=reason is None))
            continue
        request, reason = _request(scene, robot, segment, colours)
        if request is not None:
            steps += 1
            if steps > horizon:
                request, reason = None, "over_horizon"
        parsed.append(Parsed(index, segment, request, reason))
    return parsed


def parse_robot(scene, robot, text, *, horizon=HORIZON, colours=COLOURS):
    """The actions one robot asked for in a per-robot reply. Segments labelled for another robot are rejected."""
    mine, others = [], []
    for index, label, segment in _segments(text):
        if label in (None, robot):
            mine.append((index, label, segment))
        else:
            others.append(Parsed(index, segment, None, "not_your_robot"))
    return sorted(_judge(scene, robot, mine, horizon, colours) + others, key=lambda p: p.index)


def parse_leader(scene, text, *, horizon=HORIZON, colours=COLOURS):
    """A leader reply: labelled segments, one or more per robot. Returns ({robot: [Parsed]}, rejects).

    The rejects are the segments that name no robot ("unlabelled") or name an unknown one ("unknown_robot").
    """
    plans = {rid: [] for rid in room_names(scene)}
    rejects = []
    for index, label, segment in _segments(text):
        if label is None:
            rejects.append(Parsed(index, segment, None, "unlabelled"))
        elif label in plans:
            plans[label].append((index, label, segment))
        else:
            rejects.append(Parsed(index, segment, None, "unknown_robot"))
    return {rid: _judge(scene, rid, segs, horizon, colours) for rid, segs in plans.items()}, rejects


def _steps(parsed):
    """A robot's steps in order: each accepted action and each wait. Rejected segments are not steps."""
    return [p for p in parsed if p.request is not None or p.wait]


def step_count(plans):
    """How many steps the plans use: the largest number of steps (actions and waits) that one robot takes."""
    return max((len(_steps(parsed)) for parsed in plans.values()), default=0)


def step_requests(plans, step):
    """The request each robot makes in step `step` (1-based): the step-th step of that robot, if that step is an accepted
    action. A wait is a step that sends nothing, so the robot's later actions keep their own step numbers."""
    out = {}
    for rid, parsed in plans.items():
        steps = _steps(parsed)
        if len(steps) >= step and steps[step - 1].request is not None:
            out[rid] = steps[step - 1].request
    return out


def parse_intents(text):
    """A central intent reply, one line per robot. Returns ({robot: "deliver red" | "pass blue" | "wait"}, rejects)."""
    intents, rejects = {}, []
    lines = [line for line in (_clean(raw) for raw in text.splitlines()) if line]
    for index, line in enumerate(lines, 1):
        match = INTENT_RE.match(line)
        if not match:
            rejects.append(Parsed(index, line, None, "syntax"))
            continue
        rid, kind, colour, wait = match.groups()
        intents[rid] = "wait" if wait else f"{kind} {colour}"
    return intents, rejects


def plan_note(horizon):
    """The 2D continue sentence (matched_protocol.py:163-164, plan_note="continue" in the verified runs)."""
    if horizon == 1:
        return ("The job may need more than 1 step: plan only the next 1 step; after it is executed, another planning "
                "round continues from the new state.")
    return (f"The job may need more than {horizon} steps: plan only the next {horizon} steps; after they are executed, "
            "another planning round continues from the new state.")


def history_tokens(text):
    """prompt_env1.history_tokens: about one token per four bytes."""
    return (len(text.encode("utf-8")) + 3) // 4


def _state_line(board_block):
    """A round's board on one line. The BOARD header is left out so that parse_prompt still finds the real board."""
    parts = (line.strip() for line in board_block.splitlines())
    return "; ".join(p for p in parts if p and not p.startswith(BOARD_HEADER) and p != "END BOARD")


def _action_text(scene, robot, entry):
    """A logged request in the planner's own syntax: move(colour, target), or move(colour, door[a,b]) with the robot's
    room number first (valid in both door modes). Room numbers follow board_text: the n-th room is number n."""
    colour, dest = entry["colour"], entry["to"]
    if dest == "target":
        return f"move({colour}, target)"
    names = room_names(scene)
    return f"move({colour}, door[{names.index(robot) + 1},{names.index(dest) + 1}])"


def _executed_steps(scene, log):
    """The round's executed actions as 2D joint objects: one dict per step that ran an action, in step order. Outcomes
    are left out: moved or failed comes from the referee's measurement (AGENTS.md), and the next board shows the result."""
    steps = {}
    for entry in log["executed"]:
        steps.setdefault(entry["step"], {})[entry["robot"]] = _action_text(scene, entry["robot"], entry)
    return [steps[step] for step in sorted(steps)]


def _history_pairs(scene, rounds):
    """prompt_env1.state_action_history over the rounds: the newest contiguous suffix of StateN/ActionN pairs, in order,
    keeping whole pairs inside HISTORY_WINDOW tokens."""
    past = ""
    for log in reversed(rounds):
        n = log["round"]
        candidate = (f"State{n}: {_state_line(log['board_text'])}\n"
                     f"Action{n}: {json.dumps(_executed_steps(scene, log))}\n\n") + past
        if history_tokens(candidate) >= HISTORY_WINDOW:
            break
        past = candidate
    return past


def _rejection_lines(scene, log):
    """The round's rejections with their reasons in plain words. An unknown code is printed, not refused. A code that
    comes from the referee (rules.REFEREE_ONLY_REASONS) is left out: the planner gets no measured truth. Such a request then shows
    in neither the rejection lines nor the executed history (an executed failed grasp does show in the history)."""
    lines = []
    for entry in log["rejections"]:
        robot, reason = entry["robot"], entry["reason"]
        if reason in REFEREE_ONLY_REASONS:
            continue
        meaning = REASON_TEXT.get(reason, f"not carried out (reason code {reason})")
        lines.append(f"{robot} {_action_text(scene, robot, entry)} (step {entry['step']}): {meaning}.")
    return lines or [NO_REJECTIONS]


def feedback_block(scene, rounds):
    """The earlier rounds as text for one planner call, or None before the first round (so round 1's prompt is the same
    as before). Every call of a round gets this same text: the executed history of all earlier rounds (the 2D depth),
    then the rejections of the previous round only (2D shows no rejections; see PROMPT-ALIGNMENT.md)."""
    if not rounds:
        return None
    body = [HISTORY_HEADING, *_history_pairs(scene, rounds).rstrip("\n").splitlines(), "", REJECTED_HEADING,
            *_rejection_lines(scene, rounds[-1])]
    return "\n".join(body)


def render_prompt(role, board, *, robot=None, horizon=HORIZON, intent=None, feedback=None):
    """The text of one planner call, in this order: the ROLE and HORIZON lines, the rules (the same text for every call
    of a role and horizon), the call's own lines (the ROBOT line, and for a mission robot the INTENT note and line), the
    earlier rounds (feedback, from feedback_block, when given), and the board last. The rules come before the per-call
    values so the prompt prefix can be cached (AGENTS.md).
    parse_prompt relies on the ROLE, ROBOT, HORIZON and INTENT keys starting their lines exactly, and on the BOARD
    header appearing once; no rule line or feedback line may start with those keys or contain the BOARD header.
    """
    if role not in ROLES:
        raise ValueError(f"unknown role: {role!r}")
    if role == "robot" and robot is None:
        raise ValueError("a robot prompt needs the robot it is for")
    mode = parse_board_text(board)["mode"]
    lines = [f"ROLE: {role}", f"HORIZON: {horizon}", GOAL_TEXT, TASK_TEXT, ACTIONS_TEXT, DOOR_TEXT[mode],
             COLLISION_TEXT]
    if role == "leader":
        lines += [LEADER_WRITER, LEADER_FORMAT, LEADER_LIMIT.format(horizon=horizon), "Example reply:",
                  *LEADER_EXAMPLE, plan_note(horizon), ASSUME_ALL]
    elif role == "robot":
        lines += [ROBOT_WRITER, ROBOT_FORMAT, ROBOT_LIMIT.format(horizon=horizon), "Example reply:", *ROBOT_EXAMPLE,
                  plan_note(horizon), ASSUME_OWN]
        if intent is not None:
            lines.append(INTENT_NOTE)
    else:
        lines += [INTENT_WRITER, INTENT_LIMIT.format(horizon=horizon), INTENT_FORMAT, "Example reply:", *INTENT_EXAMPLE]
    if robot is not None:
        lines.append(f"ROBOT: {robot}")
    if intent is not None:
        lines.append(f"INTENT: {intent}")
    lines += [BREVITY, FINAL]
    if feedback:
        lines.append(feedback)
    lines += [BOARD_HEADING, board]
    return "\n".join(lines)


def parse_prompt(prompt):
    """The header fields of a prompt from render_prompt, read from the lines that start with the keys, and its board
    block (from the BOARD header to the end of the prompt) read back with parse_board_text."""
    fields = {"role": None, "robot": None, "horizon": HORIZON, "intent": None}
    for line in prompt.splitlines():
        for key, name in (("ROLE", "role"), ("ROBOT", "robot"), ("HORIZON", "horizon"), ("INTENT", "intent")):
            if line.startswith(key + ": "):
                value = line[len(key) + 2:].strip()
                fields[name] = int(value) if name == "horizon" else value
    start = prompt.find(BOARD_HEADER)
    fields["board"] = parse_board_text(prompt[start:]) if start >= 0 else None
    return fields
