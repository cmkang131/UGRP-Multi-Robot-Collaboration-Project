"""The offline world: the rooms3 board state with perfect perception and no motors.

LogicalWorld keeps the board dict that rules.py reads (boxes, remaining_targets, pads, delivered), so rules.plan_round
and rules.settle run on it unchanged. A successful move leaves the box where the physical stepper would have put it:
carried to the robot's sign, it is delivered when the sign still wants its colour; set on a shared place (single), it
belongs to no room; set on a directed place (double), it belongs to the receiver's room.

It does not model the arm, the floor or collisions. Motor failures are injected by faults.py instead.
"""
from rooms3.rules import pad_name


class LogicalWorld:
    def __init__(self, scene):
        self.scene = scene
        self.boxes = {b["id"]: {"id": b["id"], "colour": b["colour"], "room": b["room"], "pad": None,
                                "on_floor": True, "delivered": False} for b in scene["boxes"]}
        self.remaining = {rid: list(scene["signs"][str(scene["rooms"][rid]["sign"])]["targets"])
                          for rid in scene["rooms"]}

    def board(self):
        """A copy of the board in the schema of board.rebuild (perception and referee are the same here)."""
        boxes = [dict(box) for box in self.boxes.values()]
        pads = {name: 0 for name in self.scene["pads"]}
        for box in boxes:
            if box["pad"] is not None:
                pads[box["pad"]] += 1
        return {"boxes": boxes, "remaining_targets": {rid: list(t) for rid, t in self.remaining.items()},
                "pads": pads, "delivered": sum(box["delivered"] for box in boxes)}

    def done(self):
        return not any(self.remaining.values())

    def move(self, rid, body_id, to):
        """Carry the box into the robot's room (to "target") or set it on the place toward a neighbour room."""
        box = self.boxes[body_id]
        if to == "target":
            box.update(room=rid, pad=None, delivered=False)
            if box["colour"] in self.remaining[rid]:
                self.remaining[rid].remove(box["colour"])
                box["delivered"] = True
            return
        name = pad_name(self.scene, rid, to)
        box.update(room=self.scene["pads"][name].get("to"), pad=name, delivered=False)
