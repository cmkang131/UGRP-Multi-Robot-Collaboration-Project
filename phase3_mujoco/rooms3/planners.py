"""Planner structures: how a round's planner calls are made, and what each call sees.

LEADER     one call per round for all robots. The reply labels each robot's actions ("r1: move(...); ...").
PER_ROBOT  one call per robot per round. Each call sees the whole board and answers for its own robot only.
MISSION    one central intent call per round (one line per robot), then one call per robot that carries out its intent.

Every call gets the same board text (planner_adapter.board_text), and the structures never see the MuJoCo scene.
call_llm(prompt) is the hook a real model would replace. Until then it is the scripted fake in fake_model.reply, so no
network or API key is used. A structure's plan() returns the parsed actions per robot, the segments no robot owns, and
one record per call with the characters sent and received.
"""
from rooms3 import fake_model, planner_adapter as pa


def call_llm(prompt):
    """The model hook: prompt text in, reply text out. The default is the scripted fake (no network)."""
    return fake_model.reply(prompt)


class Structure:
    name = None

    def __init__(self, scene, *, llm=None, horizon=pa.HORIZON):
        self.scene = scene
        self.llm = llm or call_llm
        self.horizon = horizon
        self.rooms = pa.room_names(scene)

    def _ask(self, calls, role, board_block, *, robot=None, intent=None, feedback=None):
        prompt = pa.render_prompt(role, board_block, robot=robot, horizon=self.horizon, intent=intent,
                                  feedback=feedback)
        reply = self.llm(prompt)
        record = {"role": role, "robot": robot, "prompt_chars": len(prompt), "response_chars": len(reply)}
        # A hook that keeps the metadata of its last call (llm_nim.Broker) adds latency_s, attempts and usage.
        record.update(getattr(self.llm, "last_call", None) or {})
        calls.append(record)
        return reply

    def plan(self, board_block, feedback=None):
        """(plans, unowned, calls). plans maps each robot to its parsed segments, accepted or rejected. feedback is the
        earlier-rounds text (planner_adapter.feedback_block); every call of the round gets the same text."""
        raise NotImplementedError


class Leader(Structure):
    name = "leader"

    def plan(self, board_block, feedback=None):
        calls = []
        reply = self._ask(calls, "leader", board_block, feedback=feedback)
        plans, unowned = pa.parse_leader(self.scene, reply, horizon=self.horizon)
        return plans, unowned, calls


class PerRobot(Structure):
    name = "per_robot"

    def plan(self, board_block, feedback=None):
        calls, plans = [], {}
        for rid in self.rooms:
            reply = self._ask(calls, "robot", board_block, robot=rid, feedback=feedback)
            plans[rid] = pa.parse_robot(self.scene, rid, reply, horizon=self.horizon)
        return plans, [], calls


class Mission(Structure):
    name = "mission"

    def plan(self, board_block, feedback=None):
        calls, plans = [], {}
        intents, unowned = pa.parse_intents(self._ask(calls, "intent", board_block, feedback=feedback))
        for rid in self.rooms:
            intent = intents.get(rid, "wait")
            reply = self._ask(calls, "robot", board_block, robot=rid, intent=intent, feedback=feedback)
            plans[rid] = pa.parse_robot(self.scene, rid, reply, horizon=self.horizon)
        return plans, unowned, calls


STRUCTURES = {cls.name: cls for cls in (Leader, PerRobot, Mission)}


def make(name, scene, **kwargs):
    if name not in STRUCTURES:
        raise ValueError(f"unknown structure {name!r}; choose from {sorted(STRUCTURES)}")
    return STRUCTURES[name](scene, **kwargs)
