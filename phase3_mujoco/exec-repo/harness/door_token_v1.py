"""door_token_v1: one arbiter for the robots that wait at the same door (--door-token, DEFAULT off; pure: no simulator, no camera, no files, no planner).

Recorded (20261121-pilot1 results3, scene P2R_N03_S02, door (3.05, -1.10), width 0.5 m): L-open shared, the three robots coming back through the door.
r3 stood 0.52 m and r2 0.76 m from the door centre on its axis (centres 0.28 m apart), r1 1.25 m away. Each wanted a stopping point on the axis that is 0.20 m clear of every
other robot (carry_nav_v1.STOP_CLEAR_M, a robot is a ring of nine points 0.10 m round its centre), and each robot was the obstacle that ruled the other out: `no_clear_stopping_point`
+ `door_busy_wait` 45 times (90 s), `no_clear_way_to_door`, three ways back in a row, the three robots ended 669-772 s, r3 0.52 m from the door. P-shared r2 / r1 are the same kind
(r1 waited 0.99 m from the door for a robot that stood 0.32 m beyond it). door_right_of_way (carry_nav_v1) only looks at robots on the OTHER side of the door; robots on the same
side were left to the planner's go/wait question, which the way back does not have.

The rule (a traffic rule of the body, like door_right_of_way: nothing from the planner, nothing sent to it, no new fact or choice for it; the same for every condition):
  * Every robot that waits at the door (the events door_busy_wait, no_clear_stopping_point, robot_beyond_door_wait, yield_to_robot_at_the_door) reports it with the simulated time.
  * When two or more robots inside the door band (TOKEN_BAND_M of the door centre, ceiling-camera positions) have waited without anything else for TOKEN_WAIT_S in a row, and no robot
    has advanced inside the door zone (TOKEN_ZONE_M) in that time, ONE of them is the passer. The order (a fixed function of the ceiling positions and the robot numbers):
      1. a robot already inside the door zone goes before one outside it;
      2. then the lower number (ORDER_LITERAL, the default: the rule as it was decided). ORDER_NEAREST (not used by default) puts the robot nearer to the door first among those inside the zone.
         On the recorded geometry (tests/test_door_traffic.py) both resolve it: r3 and r2 alone (the situation when the token fires, r1 is still 2.65 m away) 133 s (number) / 122 s (nearer first),
         with r1 as the third 181 s / 178 s. With the number the robot in front (r3) has to leave a robot standing 0.28 m behind it: no back-off, a turn on the spot, a leg that keeps TOKEN_LEG_ROBOT_M 0.25 m
         from it (carry_nav_v1); with 0.45 m (place_aside_v1.RETREAT_LEG_ROBOT_M) there is no parking point and both robots gave up.
    The other robots back off to a parking point outside the band (place_aside_v1.choose_retreat, RETREAT_DOOR_M 2.3 m; with the back-off first, else without it, tried again every few seconds while another
    robot that has to back off first stands in the way: the recorded r3 had r2 0.28 m behind it) and wait there (hold). A robot that begins to wait in the band while a token is active joins the order.
  * The passer is not charged for the waiting while the token lasts and does not yield to door_right_of_way (the token's order replaces it). When it is TOKEN_PASSED_M beyond the door line, or its
    carry / way back is over, the next robot of the order is released; when the last one is through, or a stage has lasted TOKEN_STAGE_MAX_S, the token ends and everything goes on as without it.
  * At most TOKEN_CAP retreats per robot and carry (then that robot waits as before and, when its budget is used up, gives up as before).
The arbiter lives in `shared['door_token']` of the one simulated world; the robots are stepped one after the other in a fixed order each tick (the team runner's generators), so what a call sees
does not depend on a thread race.
"""
import math

TOKEN_WAIT_S = 20.0
TOKEN_GAP_S = 4.5            # a wait run goes on while its events come at most this far apart (one wait cycle is 2.5 s)
TOKEN_BAND_M = 2.6           # carry_nav_v1.DOOR_BAND_M
TOKEN_ZONE_M = 1.5           # carry_nav_v1.DOOR_ZONE_M
TOKEN_PASSED_M = 1.5         # the passer is this far beyond the door line: through
TOKEN_CAP = 3                # retreats per robot and carry
TOKEN_STAGE_MAX_S = 90.0
TOKEN_MOVE_M = 0.05          # a robot inside the zone that has moved this far between two samples advanced
TOKEN_POSE_STALE_S = 5.0     # a robot the ceiling cameras missed keeps its last place this long (carry_nav_v1.OTHERS_STALE_S)
WAIT_EVENTS = ('door_busy_wait', 'no_clear_stopping_point', 'robot_beyond_door_wait', 'yield_to_robot_at_the_door')
ORDER_NEAREST, ORDER_LITERAL = 'zone-nearest-number', 'zone-number'      # the default is ORDER_LITERAL


def rank(rid):
    """The number of a robot id ('r2' -> 2; 2 -> 2)."""
    digits = ''.join(ch for ch in str(rid) if ch.isdigit())
    return int(digits) if digits else 0


def order_waiting(items, mode=ORDER_LITERAL):
    """items: [(rid, distance to the door centre)] of the waiting robots inside the band -> the order of passing, the first goes."""
    def key(item):
        rid, dist = item
        inside = dist < TOKEN_ZONE_M
        if mode == ORDER_LITERAL:
            return (0 if inside else 1, rank(rid), 0.)
        return (0 if inside else 1, round(dist, 2) if inside else 0., rank(rid))
    return [rid for rid, _ in sorted(items, key=key)]


class DoorToken:
    """The arbiter of one world. door: (x, y) of the door centre and normal: unit normal of the door line (arena frame); positions: callable -> {rid: (x, y)} measured now (arena frame)."""

    def __init__(self, door, normal, positions, mode=ORDER_LITERAL):
        self.door, self.normal, self.positions, self.mode = tuple(door[:2]), tuple(normal), positions, mode
        self.run = {}                # rid -> {'since', 'last', 'kind', 'holding', 'carry'}
        self.last_pos = {}           # rid -> (t, (x, y)) as last sampled
        self.progress_t = None       # the last time a robot inside the zone advanced
        self.token = None
        self.retreats = {}           # (rid, carry) -> retreats started
        self.log = []

    # -- geometry ----------------------------------------------------------------------------------------------------------------------
    def _dist(self, xy):
        return math.hypot(xy[0] - self.door[0], xy[1] - self.door[1])

    def _side(self, xy):
        return (xy[0] - self.door[0]) * self.normal[0] + (xy[1] - self.door[1]) * self.normal[1]

    def _pos(self, rid, t):
        now = (self.positions() or {}).get(rid)
        if now is not None:
            return tuple(now[:2])
        seen = self.last_pos.get(rid)
        return seen[1] if seen is not None and t - seen[0] <= TOKEN_POSE_STALE_S else None

    def _sample(self, t):
        """Remember where the robots are; a robot inside the zone that moved TOKEN_MOVE_M since its last sample advanced."""
        for rid, xy in sorted((self.positions() or {}).items()):
            xy = tuple(xy[:2])
            prev = self.last_pos.get(rid)
            if prev is not None and t > prev[0] and self._dist(xy) < TOKEN_ZONE_M and math.hypot(xy[0] - prev[1][0], xy[1] - prev[1][1]) >= TOKEN_MOVE_M:
                self.progress_t = t
            if prev is None or t - prev[0] >= 1.0:
                self.last_pos[rid] = (t, xy)

    # -- the calls of the robots -------------------------------------------------------------------------------------------------------
    def wait(self, rid, t, kind, holding=False, carry=0):
        """A robot reports one wait event. -> None (go on as before), 'retreat' (this robot is sent to a parking point) or 'budget' (the passer: this wait is not charged)."""
        run = self.run.get(rid)
        if run is not None and t - run['last'] <= TOKEN_GAP_S:
            run.update(last=t, kind=kind, holding=bool(holding), carry=carry)
        else:
            self.run[rid] = {'since': t, 'last': t, 'kind': kind, 'holding': bool(holding), 'carry': carry}
        self._sample(t)
        if self.token is not None:
            self._advance(t)
        if self.token is None:
            self._trigger(t)
        elif rid not in self.token['status']:
            self._join(rid, t)
        return self._action(rid)

    def _join(self, rid, t):
        """A robot that begins to wait inside the band while a token is active (it was not waiting long enough to be in it when it fired: the recorded r2 was 1.9 s short) takes its place in the order of those still to pass,
        by the same rule, and backs off like the others."""
        tok = self.token
        xy = self._pos(rid, t)
        carry = self.run[rid]['carry']
        if xy is None or self._dist(xy) >= TOKEN_BAND_M or self.retreats.get((rid, carry), 0) >= TOKEN_CAP:
            return
        tail = tok['order'][tok['stage'] + 1:]
        items = [(r, self._dist(self._pos(r, t))) for r in tail if self._pos(r, t) is not None] + [(rid, self._dist(xy))]
        tok['order'][tok['stage'] + 1:] = order_waiting(items, self.mode) + [r for r in tail if self._pos(r, t) is None]
        tok['status'][rid] = 'pending'
        self.retreats[(rid, carry)] = self.retreats.get((rid, carry), 0) + 1
        self.log.append({'event': 'join', 't_s': round(t, 1), 'rid': rid, 'dist_m': round(self._dist(xy), 2), 'holding': self.run[rid]['holding'], 'carry': carry, 'order': list(tok['order'])})

    def _action(self, rid):
        tok = self.token
        if tok is None or rid not in tok['status']:
            return None
        status = tok['status'][rid]
        if status == 'passer':
            return 'budget'
        if status == 'pending':
            return 'retreat'
        return None

    def _trigger(self, t):
        waiting = []
        for rid in sorted(self.run):
            run = self.run[rid]
            if t - run['last'] > TOKEN_GAP_S or t - run['since'] < TOKEN_WAIT_S:
                continue
            xy = self._pos(rid, t)
            if xy is None or self._dist(xy) >= TOKEN_BAND_M:
                continue
            waiting.append((rid, self._dist(xy)))
        if len(waiting) < 2:
            return
        if self.progress_t is not None and t - self.progress_t < TOKEN_WAIT_S:
            return
        order = order_waiting(waiting, self.mode)
        dist = dict(waiting)
        status = {order[0]: 'passer'}
        for rid in order[1:]:
            carry = self.run[rid]['carry']
            status[rid] = 'pending' if self.retreats.get((rid, carry), 0) < TOKEN_CAP else 'capped'
        if not any(s == 'pending' for s in status.values()):
            return
        for rid, s in status.items():
            if s == 'pending':
                key = (rid, self.run[rid]['carry'])
                self.retreats[key] = self.retreats.get(key, 0) + 1
        self.token = {'t_s': round(t, 1), 'order': order, 'stage': 0, 'stage_t': t, 'status': status, 'side0': {order[0]: self._side(self._pos(order[0], t))}}
        self.log.append({'event': 'trigger', 't_s': round(t, 1), 'mode': self.mode, 'passer': order[0], 'retreat': [r for r in order[1:] if status[r] == 'pending'],
                         'capped': [r for r in order[1:] if status[r] == 'capped'],
                         'waiting': [{'rid': r, 'dist_m': round(dist[r], 2), 'in_zone': dist[r] < TOKEN_ZONE_M, 'waited_s': round(t - self.run[r]['since'], 1), 'kind': self.run[r]['kind'],
                                      'holding': self.run[r]['holding'], 'carry': self.run[r]['carry']} for r in order]})

    def _advance(self, t):
        """The token's stage: the passer through (or over) -> the next robot of the order is released; the last one through, or a stage that has lasted too long -> the token ends."""
        tok = self.token
        while tok is not None:
            passer = tok['order'][tok['stage']]
            xy = self._pos(passer, t)
            through = tok['status'].get(passer) == 'done' or (
                xy is not None and passer in tok['side0'] and self._side(xy) * tok['side0'][passer] < 0 and abs(self._side(xy)) >= TOKEN_PASSED_M)
            if through:
                tok['status'][passer] = 'done'
                tok['stage'] += 1
                tok['stage_t'] = t
                if tok['stage'] >= len(tok['order']):
                    self._end(t, 'all_through')
                    return
                nxt = tok['order'][tok['stage']]
                tok['status'][nxt] = 'passer'
                at = self._pos(nxt, t)
                if at is not None:
                    tok['side0'][nxt] = self._side(at)
                self.log.append({'event': 'next', 't_s': round(t, 1), 'passer': nxt, 'after': passer})
                continue
            if t - tok['stage_t'] > TOKEN_STAGE_MAX_S:
                self._end(t, 'stage_timeout')
            return

    def _end(self, t, reason):
        self.log.append({'event': 'end', 't_s': round(t, 1), 'reason': reason, 'passer': self.token['order'][min(self.token['stage'], len(self.token['order']) - 1)]})
        self.token = None
        self.run = {}
        self.progress_t = t

    def retreat_started(self, rid, t, plan):
        tok = self.token
        if tok is not None and tok['status'].get(rid) == 'pending':
            tok['status'][rid] = 'retreating'
        self.log.append({'event': 'retreat_start', 't_s': round(t, 1), 'rid': rid, 'plan': plan})

    def retreat_failed(self, rid, t, why, attempts):
        """The robot found no way back (no parking point / no room) after `attempts` tries: it waits as before."""
        tok = self.token
        if tok is not None and tok['status'].get(rid) in ('pending', 'retreating'):
            tok['status'][rid] = 'failed'
        self.log.append({'event': 'retreat_failed', 't_s': round(t, 1), 'rid': rid, 'why': why, 'attempts': attempts})

    def retreat_ended(self, rid, t, outcome):
        tok = self.token
        if tok is not None and tok['status'].get(rid) in ('pending', 'retreating'):
            tok['status'][rid] = 'held'
        self.log.append({'event': 'retreat_end', 't_s': round(t, 1), 'rid': rid, 'outcome': outcome})

    def is_passer(self, rid):
        """True while the arbiter has this robot as the passer of the active token (it does not yield to door_right_of_way then: the token's order replaces it)."""
        return self.token is not None and self.token['status'].get(rid) == 'passer'

    def holds(self, rid, t):
        """True while the robot has to stay at its parking point: it is waiting in the order of the active token."""
        self.sample(t)
        if self.token is not None:
            self._advance(t)
        tok = self.token
        return tok is not None and tok['status'].get(rid) == 'held'

    def sample(self, t):
        self._sample(t)

    def done(self, rid, t, reason):
        """The robot's carry / way back is over (any outcome): it is through for the token."""
        self.run.pop(rid, None)
        tok = self.token
        if tok is not None and rid in tok['status']:
            if tok['status'][rid] in ('passer', 'done'):
                tok['status'][rid] = 'done'
            self._advance(t)

    def port(self, rid, carry, clock):
        return TokenPort(self, rid, carry, clock)

    def record(self):
        return {'events': list(self.log), 'retreats': {'%s/%s' % k: v for k, v in sorted(self.retreats.items())}, 'order_mode': self.mode}


class TokenPort:
    """What one robot's motion code sees of the arbiter: its own id, its carry, the simulated clock."""

    def __init__(self, arbiter, rid, carry, clock):
        self.arbiter, self.rid, self.carry, self.clock = arbiter, rid, carry, clock

    def wait(self, kind, holding=False):
        return self.arbiter.wait(self.rid, self.clock(), kind, holding, self.carry)

    def retreat_started(self, plan):
        self.arbiter.retreat_started(self.rid, self.clock(), plan)

    def retreat_failed(self, why, attempts):
        self.arbiter.retreat_failed(self.rid, self.clock(), why, attempts)

    def retreat_ended(self, outcome):
        self.arbiter.retreat_ended(self.rid, self.clock(), outcome)

    def holds(self):
        return self.arbiter.holds(self.rid, self.clock())

    def is_passer(self):
        return self.arbiter.is_passer(self.rid)

    def done(self, reason):
        self.arbiter.done(self.rid, self.clock(), reason)
