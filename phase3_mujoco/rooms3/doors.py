"""Door places for rooms in a row: which named place a hand-over uses, and which rooms may use it.

A map's rules.door_slots sets how many places a door has.
- "double" (the original rule): one place per direction. Its pad is named "<sender>_<receiver>" and has from/to.
  A box placed there belongs to the receiver's room from then on.
- "single" (the text experiment's rule): one shared place per door, named "door_<west>_<east>", at the door centre,
  capacity 1, usable from either side. It has "sides" instead of from/to. A box on it belongs to no room until a
  neighbour takes it away.

Maps written before the rule existed have no door_slots key and are double. This module imports nothing from the
package, so it can be used without MuJoCo or the hand-over package.
"""
import copy

MODES = ("double", "single")


def mode(scene):
    value = scene.get("rules", {}).get("door_slots", "double")
    if value not in MODES:
        raise ValueError(f"unknown door_slots mode: {value!r}")
    return value


def room_order(scene):
    """Room ids from west to east, as the map lists them."""
    return list(scene["rooms"])


def neighbours(scene, a, b):
    order = room_order(scene)
    return a in order and b in order and abs(order.index(a) - order.index(b)) == 1


def shared_name(west, east):
    return f"door_{west}_{east}"


def slot_name(scene, sender, receiver):
    """The place a box is handed through from sender to receiver, or None if the two rooms are not neighbours."""
    if not neighbours(scene, sender, receiver):
        return None
    if mode(scene) == "double":
        return f"{sender}_{receiver}"
    west, east = sorted((sender, receiver), key=room_order(scene).index)
    return shared_name(west, east)


def is_shared(pad):
    return "sides" in pad


def sides(scene, name):
    """Rooms that may use a place. A shared place has two sides; a double place has a sender and a receiver."""
    pad = scene["pads"][name]
    return tuple(pad["sides"]) if is_shared(pad) else (pad["from"], pad["to"])


def shared_slots_of(scene, rid):
    """Names of the shared places a robot's room touches, sorted. Empty for double maps."""
    return sorted(name for name, pad in scene["pads"].items() if is_shared(pad) and rid in pad["sides"])


def to_single(scene):
    """The same board with one shared place per door, as maps.convert writes it for door_slots="single".

    Used for offline runs on maps that were already converted in double mode. The physical scene is not changed.
    """
    if mode(scene) == "single":
        return copy.deepcopy(scene)
    out = copy.deepcopy(scene)
    order = room_order(scene)
    pads = {}
    for west, east in zip(order, order[1:]):
        pad = scene["pads"][f"{west}_{east}"]
        pads[shared_name(west, east)] = {"sides": [west, east], "xy": [pad["xy"][0], 0.0],
                                         "radius": pad["radius"], "capacity": 1}
    out["pads"] = pads
    out["rules"] = dict(out["rules"], door_slots="single", pad_capacity=1)
    return out
