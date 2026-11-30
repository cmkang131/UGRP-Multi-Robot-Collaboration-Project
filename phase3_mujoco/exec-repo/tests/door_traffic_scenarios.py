"""Scenarios of tests/test_door_traffic.py that use only what exists without the switches (the real CarryNav of the way back / of a carry on the recorded poses, kinematic bodies that refuse to overlap).
tests/golden_door_off.json holds what these scenarios give with every switch off, written with the modules of 51757c8 (`cd <checkout of 51757c8> && python3 -B tests/door_traffic_scenarios.py write-golden`)."""
import hashlib
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
import test_gatefail_fix as G  # noqa: E402
from harness import carry_nav_v1 as NM  # noqa: E402

DOOR = G.DOOR
SWITCHES = ('door_lane_fix', 'robot_points_fix', 'arrival_check', 'dropped_ledger')       # the switches of the pilot runs that matter here
BODY_GAP_M = 0.20
TICK_S = 0.1
STANDOFFS = (0.90, 0.80, 0.75, 1.05, 1.20, 0.60, 0.50)
WHY = {'stopping point taken': 'T', 'straight way through the door not clear': 'S', 'door not seen from close by': 'N', 'no clear way to the stopping point': 'W'}

A_R3 = (3.57, -1.05, 2.68)           # 330 s, yaw 153 deg (facing the door, 24 deg off its axis)
A_R2 = (3.81, -1.19, -2.60)          # yaw -149 deg
A_R1 = (4.08, -1.80, 2.44)           # 380 s, yaw 140 deg
B_R2 = (3.37, -1.15, 0.0)            # P shared 640 s on, yaw -1 deg (facing east, the sign across the room)
B_R1 = (4.04, -1.11, math.pi)        # waiting 0.99 m from the door, facing west


def signature(step):
    return ' '.join(WHY[t['why']] for t in step['tried'])


def last_ncsp(nav):
    steps = [s for s in nav.steps if s['decision'] == 'no_clear_stopping_point']
    return steps[-1] if steps else None


def decide_at(me, others, switches=SWITCHES, **attrs):
    """The real CarryNav of the way back standing at `me` (arena frame) with the robots `others` measured: what `_approach` decides now."""
    nav, _ = G.carry_nav(me, goal='through_door', returning=True, return_face=[0.8, -0.5], others=list(others), switches=switches)
    nav.start = (me[0], me[1])
    nav.far_stops = len(NM.FAR_STOPS_M)
    nav.seen_close = True
    nav.phase = 'approach'
    nav.looks = [{'phase': 'at_door_1', 'pose': dict(nav.pose)}]
    for k, v in attrs.items():
        setattr(nav, k, v)
    nav._approach(look='at_door_2')
    return nav


class Bot:
    def __init__(self, rid, pose, world, *, returning=True, held=None, token=None, lane=False, others_filter=None):
        self.rid, self.world = rid, world
        start = (pose[0], pose[1], pose[2])
        self.body = G.Body(*start)
        self.nav, _ = G.carry_nav(start, goal='through_door' if returning else 'zone_sign12', body=self.body, returning=returning, return_face=[0.8, -0.5] if returning else None,
                                  switches=SWITCHES)
        if held:
            self.nav.held_kind = held
        self.nav.others_source = lambda: [(b.x, b.y) for b in world if b is not self]
        self.nav.right_of_way_source = lambda: (rid, {b.rid: (b.x, b.y) for b in world if b is not self})
        self.nav.pass_lane_clear = lane
        self.body.blocked = lambda x, y: any(math.hypot(x - b.x, y - b.y) < BODY_GAP_M for b in world if b is not self)
        self.nav.pose_source = self.body.pose
        self.done, self.token, self.moved = False, token, 0
        self.first_move_t, self.through_t = None, None
        if token is not None:
            self.nav.door_token = token.port(rid, 1, lambda: self.world_t[0])
        self.world_t = [0.]

    x = property(lambda s: s.body.x)
    y = property(lambda s: s.body.y)

    def tick(self, t):
        self.world_t[0] = t
        if self.done:
            return
        row = self.nav.step(b'', {})
        if row is None:
            self.done = True
            return
        before = (self.body.x, self.body.y)
        self.body.move(row[0])
        if (self.body.x, self.body.y) != before:
            self.moved += 1


def run_world(bots, limit_s=900.):
    mind, t = 9., 0.
    for k in range(int(limit_s / TICK_S)):
        t = k * TICK_S
        for b in bots:
            b.world_t[0] = t
            b.tick(t)
        for i, a in enumerate(bots):
            for b in bots[i + 1:]:
                mind = min(mind, math.hypot(a.x - b.x, a.y - b.y))
        if all(b.done for b in bots):
            break
    return mind, t


def a_world(arb=None, lane=False):
    """The three robots of A at their recorded poses; arb: the arbiter (--door-token) or None (off)."""
    world = []
    bots = [Bot('r3', A_R3, world, token=arb, lane=lane), Bot('r2', A_R2, world, token=arb, lane=lane), Bot('r1', A_R1, world, token=arb, lane=lane)]
    world += bots
    return bots




def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:16]


def summary(bots, mind, t):
    return {'t_end': round(t, 1), 'min_gap_m': round(mind, 3),
            'robots': {b.rid: {'outcome': b.nav.outcome, 'final': [round(b.x, 3), round(b.y, 3), round(b.body.yaw, 3)], 'moved_rows': b.moved, 'decisions_sha': digest([s['decision'] for s in b.nav.steps]),
                               'steps': len(b.nav.steps), 'rows': b.nav.i} for b in bots}}


def golden_results():
    out = {}
    bots = a_world()
    mind, t = run_world(bots, 400.)
    out['a_three_robots_off'] = summary(bots, mind, t)
    out['a_signatures'] = {'r3': signature(last_ncsp(decide_at(A_R3, [A_R2[:2], (5.24, -2.58)]))), 'r2': signature(last_ncsp(decide_at(A_R2, [A_R3[:2], (5.24, -2.58)])))}
    out['b_r1'] = signature(last_ncsp(decide_at(B_R1, [B_R2[:2]])))
    nav, _ = G.carry_nav((2.36, -1.10, 0.05), goal='zone_sign12', others=[(2.55, -1.11)], switches=SWITCHES)
    nav.held_kind = 'red'
    nav._pass(0.69)
    out['c_pass_with_a_robot_in_front'] = {'phase': nav.phase, 'steps': [s['decision'] for s in nav.steps], 'rows': len(nav.rows)}
    world = []
    carriers = [Bot('r1', (2.15, -1.10, 0.0), world, returning=False, held='red'), Bot('r2', (1.75, -1.12, 0.0), world, returning=False, held='red')]
    world += carriers
    mind, t = run_world(carriers, 300.)
    out['two_carriers_off'] = summary(carriers, mind, t)
    return out


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'write-golden':
        (HERE / 'golden_door_off.json').write_text(json.dumps(golden_results(), indent=1, sort_keys=True) + '\n')
        print('written', HERE / 'golden_door_off.json')
