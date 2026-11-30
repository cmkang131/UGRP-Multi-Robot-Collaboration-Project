"""Action-failure injection: each accepted action fails with probability p, decided by a hash.

The draw for one action is int(sha256(text), 16) / 2**256, where the text names the seed, the round, the robot and the
action index. The index is the action's position among the robot's accepted actions in the round, which is also the
step it is planned for. The action fails when the draw is below p. The same inputs always give the same draw, so a run
can be repeated exactly, and every action is an independent draw, as in the text experiment (ACTION-FAIL-REPORT,
"Execution and records"; default p = 0.2).

A failed action is not executed: its box stays where it was. The failure is logged by the caller.
"""
import hashlib

DEFAULT_P = 0.2


def check_p(p):
    if not 0.0 <= p <= 1.0:
        raise ValueError(f"failure probability must be in [0, 1], got {p!r}")
    return float(p)


def draw(seed, round_no, robot, action_index):
    """The hash draw for one action: a number in [0, 1)."""
    text = f"rooms3-action-fault|seed={seed}|round={round_no}|robot={robot}|action={action_index}"
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest(), 16) / 2 ** 256


def fails(p, seed, round_no, robot, action_index):
    """True when this action is injected to fail at failure probability p."""
    return draw(seed, round_no, robot, action_index) < check_p(p)


def failing_draw(p, seed, round_no, robot, action_index):
    """The draw that makes this action fail (below p), or None when it runs. Used by both executors."""
    value = draw(seed, round_no, robot, action_index)
    return value if value < check_p(p) else None
