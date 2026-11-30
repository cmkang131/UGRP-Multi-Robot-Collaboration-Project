"""A scripted stand-in for the planner model: a greedy solver that reads only the prompt text.

reply(prompt) reads the header and the board block that planner_adapter.render_prompt wrote, and answers in the reply
format of its role:

    leader   one line per robot, "rN: move(...); move(...)", for the whole round
    robot    one action per line, for the robot named in ROBOT
    intent   one line per robot, "rN: deliver red", "rN: pass blue" or "rN: wait"

The solver plans on the text board with the start-of-step checks that rules.plan_round applies, so most of its actions
are accepted by the executor. It has no other knowledge: it does not see the MuJoCo scene, the referee board or the
failure draws. It is a greedy heuristic, not an optimal planner.

Priorities for one robot, in order: deliver a colour its room's sign wants (a box on its floor first, then a box on a
shared place next to it); move a loose box on a shared place one door further on, toward the nearest room that wants
its colour; hand a floor box over the door toward the nearest room that wants its colour.
"""
from collections import namedtuple
import copy

from rooms3 import planner_adapter as pa

Option = namedtuple("Option", "kind colour dest source")   # kind: deliver | pass; source: "floor" or a place key


class Sim:
    """The text board as the solver plans on it: floor colours and sign wants per room, colour per place."""

    def __init__(self, board):
        self.mode = board["mode"]
        self.floor = {n: list(info["floor"]) for n, info in board["rooms"].items()}
        self.wants = {n: list(info["wants"] or []) for n, info in board["rooms"].items()}
        self.robot = {n: info["robot"] for n, info in board["rooms"].items()}
        self.room_of = {rid: n for n, rid in self.robot.items()}
        self.n = len(self.floor)
        self.pads = {}
        for (a, b), value in board["doors"].items():
            self.pads[self.key(a, b)] = None if value == "empty" else value

    def key(self, a, b):
        """The place a box goes through from room a to room b: one shared place (single) or one directed place."""
        return tuple(sorted((a, b))) if self.mode == "single" else (a, b)

    def free(self, a, b):
        return self.pads.get(self.key(a, b), "missing") is None

    def touching(self, room):
        """Shared places next to a room, in name order. Directed places (double mode) are not shared."""
        if self.mode != "single":
            return []
        return sorted(key for key in self.pads if room in key)

    def copy(self):
        return copy.deepcopy(self)


def _nearest(sim, colour, origin, side=0):
    """The nearest room other than origin whose sign wants the colour. side (+1 or -1) limits it to one direction."""
    found = [k for k in sim.floor if k != origin and colour in sim.wants[k]
             and (side == 0 or (k - origin) * side > 0)]
    return min(found, key=lambda k: (abs(k - origin), k), default=None)


def _pick(sim, room, colour, places, claimed):
    """Where the rules take a box of this colour from for a request of this room: its floor first, then a place."""
    if colour in sim.floor[room]:
        return "floor"
    for key in places:
        if sim.pads[key] == colour and key not in claimed:
            return key
    return None


def choose(sim, room, *, claimed=frozenset(), reserved=frozenset(), intent=None):
    """The option this robot takes at the start of a step, or None. An intent ("pass blue") moves its option first."""
    options = []
    places = sim.touching(room)
    for colour in sorted(set(sim.wants[room])):
        source = _pick(sim, room, colour, places, claimed)
        if source is not None:
            options.append(Option("deliver", colour, "target", source))
    for key in places:
        colour = sim.pads[key]
        if colour is None or key in claimed or colour in sim.floor[room]:
            continue
        other = key[0] if key[1] == room else key[1]
        dest = 2 * room - other
        if not 1 <= dest <= sim.n:
            continue
        if _nearest(sim, colour, room, side=dest - room) is not None and _can_place(sim, room, dest, reserved):
            options.append(Option("pass", colour, dest, key))
    for colour in sorted(set(sim.floor[room])):
        target = _nearest(sim, colour, room)
        if target is None:
            continue
        dest = room + (1 if target > room else -1)
        if _can_place(sim, room, dest, reserved):
            options.append(Option("pass", colour, dest, "floor"))
    if intent:
        options.sort(key=lambda option: f"{option.kind} {option.colour}" != intent)
    return options[0] if options else None


def _can_place(sim, room, dest, reserved):
    return 1 <= dest <= sim.n and sim.free(room, dest) and sim.key(room, dest) not in reserved


def apply(sim, room, option):
    if option.source == "floor":
        sim.floor[room].remove(option.colour)
        if sim.mode == "double":
            # A box on an incoming directed place belongs to this room's floor. Approximate: clear one matching place.
            for other in (room - 1, room + 1):
                if sim.pads.get((other, room)) in (option.colour, "occupied"):
                    sim.pads[(other, room)] = None
                    break
    else:
        sim.pads[option.source] = None
    if option.kind == "deliver":
        sim.wants[room].remove(option.colour)
    else:
        sim.pads[sim.key(room, option.dest)] = option.colour
        if sim.mode == "double":
            sim.floor[option.dest].append(option.colour)


def joint(sim, rooms, horizon):
    """One plan for all robots. Each step, every robot chooses against the board at the start of that step.

    A robot's k-th action is its request in step k, so a robot with no option in some step gets no later options this
    round: a later action would be read one step too early.
    """
    state = sim.copy()
    plans = {room: [] for room in rooms}
    idle = set()
    for _ in range(horizon):
        start = state.copy()
        claimed, reserved = set(), set()
        for room in rooms:
            if room in idle:
                continue
            option = choose(start, room, claimed=claimed, reserved=reserved)
            if option is None:
                idle.add(room)
                continue
            if option.source != "floor":
                claimed.add(option.source)
            if option.kind == "pass":
                reserved.add(start.key(room, option.dest))
            plans[room].append(option)
            apply(state, room, option)
    return plans


def alone(sim, room, horizon, intent=None):
    """One robot's own plan, as if no other robot acted. It never picks up a box it has just set down itself."""
    if intent == "wait":
        return []
    state, options, placed = sim.copy(), [], set()
    for _ in range(horizon):
        option = choose(state.copy(), room, claimed=frozenset(placed), intent=intent)
        if option is None:
            break
        options.append(option)
        apply(state, room, option)
        if option.kind == "pass":
            placed.add(state.key(room, option.dest))
        intent = None
    return options


def _text(room, option):
    if option.dest == "target":
        return f"move({option.colour}, target)"
    return f"move({option.colour}, door[{room},{option.dest}])"


def _intent(options):
    if not options:
        return "wait"
    first = options[0]
    return f"{'deliver' if first.kind == 'deliver' else 'pass'} {first.colour}"


def reply(prompt):
    """The model's reply to one planner prompt. The role and the board are read from the prompt text."""
    fields = pa.parse_prompt(prompt)
    sim = Sim(fields["board"])
    horizon = fields["horizon"]
    if fields["role"] == "robot":
        options = alone(sim, sim.room_of[fields["robot"]], horizon, fields["intent"])
        return "\n".join(_text(sim.room_of[fields["robot"]], option) for option in options)
    rooms = sorted(sim.floor)
    plans = joint(sim, rooms, horizon)
    if fields["role"] == "leader":
        return "\n".join(f"{sim.robot[room]}: " + "; ".join(_text(room, o) for o in plans[room])
                         for room in rooms if plans[room])
    if fields["role"] == "intent":
        return "\n".join(f"{sim.robot[room]}: {_intent(plans[room])}" for room in rooms)
    raise ValueError(f"unknown role: {fields['role']!r}")
