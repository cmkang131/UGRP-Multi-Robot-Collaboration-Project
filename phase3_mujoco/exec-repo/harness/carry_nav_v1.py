"""carry_nav_v1: carry the held box toward the door from memory, look again, line up and drive through.

Tick-driven, DEFAULT OFF (the runner creates it only for --carry-to door / through_door). Inputs: the robot's
own camera frames, its own commanded posture, its own pose estimate at the lift and the place memory built
while it looked around. Nothing from the simulator is read.

Phases
  verify   : when the door is in memory. Arm up, turn to where it should be and look with the far-door rule.
             Seen -> approach what was just seen. Not seen -> search.
  search   : arm up, turn on the spot in 30 degree steps (one full turn), look at each stop with the far-door
             rule and note how far the floor runs ahead. Not found -> go by memory if there is one; otherwise
             move toward the most open direction (at most SEARCH_MOVES times) and search again.
  approach : in two stages, around the things remembered on the floor (one waypoint at most): first to 1.9 m
             from the door, where the close-range rule and a close look at what stands in front of the door are
             possible; then to a stopping point on the door axis (0.90 m preferred) that is clear, with a clear
             straight way through the door. No clear way -> stop there, do not drive blind.
  align    : from what was just seen, move to CARRY_PASS_STANDOFF_M in front of the door centre on the
             door axis, face the door, look again (at most CARRY_PASS_TRIES times).
  pass     : when the straight line ahead crosses the door line close enough to the centre, drive on to
             CARRY_PASS_BEYOND_M past the door line.
  scan     : in the next room, turn in 30 degree steps and note where the paint of the wanted zone colour is.
  zone     : (goal zone_<colour>) go to 0.9 m short of that paint, look again, then stop so that the release
             sets the box down on the paint. Not seen from the door -> side-step look (below), then stop there.
             With zone_confirm_close, a missed close sweep leads to a bounded search from farther back.
             Exhausting it ends the run with the box still gripped at the observation posture.
  side-step: only when both scans of the room found no destination (and the ceiling cameras measure the robots, the walls
             are known): another robot standing in front of the sign hides it (zone_not_seen_from_door, 4 of 135 carries, all
             hidden by a robot parked 0.5-0.6 m in front of the same sign). The wall that stood in the shadow of the robots in
             every look so far is worked out from the known walls and the measured robots; the robot moves 0.8-1.2 m sideways to
             where most of it can be seen and turns once round there. At most SIDESTEP_TRIES times. See plan_sidestep().
  The other outcomes lower the arm back to the hold posture.
  put_down : (planner option 'put the box I am holding down here and finish', asked again before the door is passed) the
             rows still ahead are dropped, the arm is lowered and the carry ends where the robot stands, like every other
             early outcome; the runner's release then sets the box down. The leg through the door is not cut (see put_down()).

  returning: (--multi-carry, goal through_door, nothing held) the way back from the destination room to the box room. The same phases
             as a carry to the door (the arena is known, so the door is the known one), no held check; after the pass the robot
             drives RETURN_EXIT_M further, turning toward return_face (where it remembers boxes) so that it leaves the door lane
             and the zone of the door, and stops ('through_door') instead of looking around for a zone.
  door_yield : (--multi-carry) a robot that is about to move into the zone of the door waits, at the look stop outside it, while another robot
             has the right of way there (door_right_of_way: a robot on the other side that is already in the zone, or a lower-numbered
             robot on the other side that is close to the zone).

The motion rows, the planning arithmetic and the constants are the runner's (passed in as `kit`), so that a
carry by segments and a carry by memory use the same pulses.
"""
import math

import numpy as np

EXTRA_GOALS = frozenset()     # generated map scenes (DEFAULT empty): the runner puts the 'zone_sign<n>' of the scene's own signs here
SEARCH_STEPS = 12
FAR_STOPS_M = (1.9, 1.25)     # look stops on the way: this far from the door centre, wherever the floor is free
# Stopping points on the door axis in order of preference, and whether the door is looked at again from there.
# Closer than 0.75 m both jambs do not fit in the picture, so from 0.60 and 0.50 m the robot drives through on
# the door it saw from the last look stop. Those two exist for rooms where something lies across the axis about
# 0.9 m in front of the door (a bar did in three development scenes) and the free floor is between it and the door.
STANDOFFS_M = ((.90, True), (.80, True), (.75, True), (1.05, True), (1.20, True), (.60, False), (.50, False))
TALL_HALF_M = .30             # a tall thing this close to the door axis is in the way (own half width, its half width, margin)
BEYOND_HALF_M, BEYOND_KEEP_M, BEYOND_MIN_M = .20, .45, .35   # far side of the door: corridor half width, distance kept, least pass
CORRIDOR_CLEAR_M = .18        # half the robot's width (0.12 m) plus a margin, for the straight way through the door
WALL_OPENING_M = .32           # door wall points nearer than this to the door centre are the jambs: the opening
DOOR_CLEAR_DEPTH_M = 1.30
DOOR_BUSY_M, DOOR_WAIT_S, DOOR_WAIT_TRIES = 1.5, 2.0, 20   # another robot this close to the door centre: wait and retry      # with the arena known: camera points this deep in front of the opening are not used
FRAME_DEPTH_M, FRAME_HALF_M = .20, .25   # the door frame: this deep around the door line, this far from its centre
SWEEP_DEG = 40                # at the first look stop: look this far to each side of the door
ZONE_CLOSE_SWEEP = 'left:25,pause:0.8,left:25,pause:0.8,right:75,pause:0.8,right:25,pause:0.8,left:50'
ZONE_RELOOK_TRIES, ZONE_RELOOK_BACK_M = 2, .35
# --door-lane-fix: a robot that stands in the lane beyond the door and has the lower priority (the higher number, as in door_right_of_way) backs away until it is
# this far from the door centre (BEYOND_MIN reaches 1.6 m past the line), at most LANE_BACK_TRIES times per carry
# --zone-close-fix: the first close look of a destination sign is taken this far from the floor point in front of the sign (0.9 m otherwise). Carrying, the camera is
# 0.23 m high and 18 degrees down, so the 0.25 m sign sits at the top edge of the picture and its code is cut off when the robot is nearer than about 1.25 m
# from the sign (SPD-P2_N03_S01 r2: sign 11 seen at 1.3 m, not at 1.19 m); at 1.5 m + 0.32 m + the camera offset the code lies 25 px inside the picture
ZONE_CLOSE_STOP_FIX_M = 1.5
# --zone-close-far: the code is only found reliably while the card's top border (0.255 m high) is inside the picture, i.e. from about 2.1 m on (frames of MC6-P2_N03_S02 r3: found at 2.14 m, lost at 1.7 m with the same view)
ZONE_CLOSE_STOP_FAR_M = 2.3
# ... and a robot of a lower number only has the right of way at the door when it stands within DOOR_BAND_LANE_M (2.6 m without the switch) of the door centre: the robot
# that has set its box down at sign 12 stands 2.3 m from the door on its axis, and every later robot yielded to it for the full 45 x 2 s (SPD-P2_N03_S01 NZC-S: 90 s each)
DOOR_BAND_LANE_M = 2.0
# --door-token (DEFAULT off; harness/door_token_v1.py): a robot that the arbiter sends back to a parking point outside the door band tries to plan it at most TOKEN_RETREAT_TRIES times, TOKEN_RETRY_S apart
# (another robot that has to back off first may stand in the way: the recorded L-open r3 had r2 0.28 m behind it), then waits as without the switch; while it holds it looks every YIELD_WAIT_S whether it may go on
TOKEN_RETREAT_TRIES, TOKEN_RETRY_S = 10, 3.0
TOKEN_LEG_ROBOT_M = 0.25         # the last variant of the retreat: no back-off and a leg that keeps this far from the robots (the bodies are 0.24 x 0.17 m; the recorded r3 stood 0.28 m in front of r2)
# --robot-points-fix: a camera floor point this close to a robot that the ceiling cameras measure now is that robot (body 0.24 x 0.17 m, gripper and the box in it up to 0.4 m ahead of
# its centre, the measurement up to 1 s old at 0.12 m/s). FIN-P2_N03_S03 r2: the nine points of r3 passing the door lay 0.07-0.42 m from r3's measured place (the farthest two are
# its gripper, ahead of the base along its heading)
ROBOT_POINT_M = 0.50
LANE_CLEAR_M, LANE_BACK_TRIES, LANE_WAIT_TRIES = 1.95, 2, 45   # ... and waits up to LANE_WAIT_TRIES x 2 s (90 s; 40 s without the switch) for a robot at / beyond the door
STOP_CLEAR_M = .20            # a stopping point must be this far from everything remembered on the floor
SEARCH_MOVES = 2
PUT_DOWN_AFTER_ROWS = ('pass', 'pass_wait')   # put_down() asked in these phases waits for the rows of the phase (the leg through the door)
HELD_TURN_MIN_DEG, HELD_AT_PICK_M, HELD_AT_PICK_FRAMES = 20., 0.30, 2   # held check, second look: turn toward the pick point
HELD_BACK_M, HELD_NEAR_X, HELD_NEAR_Y = 0.40, (0.05, 0.95), 0.45   # held check: back off, then a box of the held colour this close ahead = not held
# --blind-grasp-check (DEFAULT off; 20261121-pilot1 TASK-FIX item 1): the held check above can only say 'a box lies on the floor ahead' (not held) or 'nothing there' (held), so a grasp that closed on air
# while the box lay somewhere else reads 'held'. P2-PILOT LOPEN-SHR r1 carried nothing for 135 s (finger force 0 N) and reported at_zone: its approach ended `handover_near_clipped` and the face alignment
# `quality_exhausted`, the picture band fill was 0.026 (the empty gripper's floor), the check read 'held'. The band fill alone cannot decide (the box in the gripper read below HELD_BAND_MIN in 56 of 343
# recorded carries that held it, 0.0-0.026 as often as an empty hand), so the rule needs both: a BLIND grasp (the approach did not end in an aligned face: run_grasp_act_student.grasp_was_blind) and a band fill below
# HELD_BAND_MIN (= run_grasp_act_student.HELD_FILL_MIN) in the median of the held-check frames. Recorded: 2 of 2 such carries had an empty hand (P2GR S18 r1, P2-PILOT LOPEN-SHR r1), 0 of 356 others.
HELD_BAND_MIN = 0.035


def blind_grasp_empty(blind, fills, floor=HELD_BAND_MIN):
    """(empty, band) for --blind-grasp-check: `blind` the grasp was blind, `fills` the bottom-band box-colour fill of every frame of the held check. empty is True only for a blind grasp whose median fill
    is under `floor`; no frames, or a grasp that ended aligned, never says empty. band is the median (None without frames)."""
    ordered = sorted(fills)
    band = None if not ordered else (ordered[len(ordered) // 2] if len(ordered) % 2 else (ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2]) / 2.)
    return bool(blind and band is not None and band < floor), band
# The back-off stops short of a known wall behind the robot (arena known): the rear edge of the base is 0.092 m behind its centre
# (base stopped at x -0.933 against the wall face at -1.025, baseline L2-07 r1), the wall boxes are 0.025 m half thick (wall points lie on
# the centre line), plus a margin. Backing the full 0.40 m into the wall pushed the base against it with the wheels still driving, and the
# held box fell out of the gripper (L2-07 r1: base 0.26 m from contact, box in the picture at tick 1030, gone at 1068).
HELD_REAR_M, HELD_WALL_HALF_M, HELD_WALL_MARGIN_M, HELD_BACK_HALF_M, HELD_BACK_SKIP_M = 0.092, 0.025, 0.03, 0.15, 0.05
# (0.20 m was too little: team-v15 D01 r2 missed the grasp and the box lay 0.26 m ahead after backing off, below the
# bottom edge of the picture with the arm at 'far', so the check read 'held' and the robot carried nothing)
NARROW_GAIN_M = 0.8          # an opening this much longer than both neighbours is treated as a likely doorway
DOOR_AGREE_M = 0.40          # with a measured pose, a new door sighting must lie this close to the known door
SEARCH_MOVE_M = (.3, 1.0)     # move 40 % of the open distance, within these limits
# --multi-carry (DEFAULT off: every attribute below is None / False and no rule changes)
RETURN_EXIT_M = 1.3           # after the pass of the way back: drive this far on, toward return_face (leaves the door lane and its zone)
RETURN_STAND_CLEAR_M = 0.5    # ... and stop at least this far from every box it remembers
DOOR_ZONE_M, DOOR_BAND_M = 1.5, 2.6   # door_right_of_way: a robot this close to the door centre is using the door; this close, a lower number goes first
YIELD_WAIT_S, YIELD_TRIES = 2.0, 45   # a yielding robot looks again every 2 s, at most 45 times (90 s), then goes on as before
# --arrival-check (DEFAULT off; 20261121-gatefail). Without it a carry whose rows are used up reports the next phase / at_zone whatever the measured pose says: S19 r3 stood 0.25 m short of the door line after
# its `pass` (a dropped box in the lane held it, yaw 25 degrees off the axis), turned its scan there, drove along the divider and reported at_zone 2.9 m from its sign, jammed in the door frame.
PASS_ARRIVE_FRAC = .25        # after the drive through the door the robot centre is past the door line by at least this share of the planned distance beyond it (0.6 m planned: 0.15 m). Gate p2f-f067488-1: 160 of 161
                              # passes ended 0.576-0.634 m beyond the line (0.6 m planned, measured when the rows are used up), the 161st (S19 r3) 0.253 m short of it
ZONE_ARRIVE_M = .60           # after the drive to the set-down point the box point (SETDOWN_AHEAD_M in front of the robot centre) is within this of the planned point (the sign's point or the place-aside shift of it). Gate: 159 of the 160
                              # boxes with a recorded sign point lay 0.006-0.42 m from it (the place-aside shift, up to 0.30 m, included); S19 r3's, the 160th, 2.59 m away
SETDOWN_AHEAD_M = .31         # the box set down lies this far in front of the robot centre (the runner's CARRY_SETDOWN_M)
# --zone-miss-decide (DEFAULT off; 20261121-pilot1 TASK-FIX2 item 2). P2-PILOT-2 P-SHR r3 (540.6 s) and r2 (620.3 s) ended `not_at_zone` 0.685 / 0.611 m from the planned set-down point (limit 0.60 m): the arrival check was right,
# but the carry ended and with it the robot's run. With the switch the box stays in the gripper and the planner decides (retry the same zone, wait, put the box down here); after ZONE_MISS_MAX decisions the carry ends
# as without the switch (the runner then goes on to the 'next' point, not to the end of the run)
# --zone-route-obstacles (DEFAULT off; 20261121-pilot1 TASK-FIX2 item 2). The drives after the door were planned with no obstacles at all (carry_to_plan(..., [])). P2-PILOT-2 P-SHR: r2 (620.3 s) drove into the
# finished r3, which stood at (4.82, -1.107) on the way to sign11 (contacts r3__base_lower_collision / r3__rear_cage_collision 616-630 s), and r3 (540.6 s) pushed the box it had dropped in the lane (contacts cargo_cyan_1).
# The legs keep ZONE_ROUTE_CLEAR_M (= the runner's CARRY_ROUTE_CLEAR_M, which the kit does not carry) from the points; a detour waypoint must stay ZONE_ROUTE_WALL_M from every known wall point; no way around -> the straight plan as before
ZONE_ROUTE_CLEAR_M, ZONE_ROUTE_WALL_M = .26, .30
ZONE_MISS_MAX = 2             # decisions per carry
ZONE_MISS_WAIT_S = 2.0        # the robot stands this long (one pause of the rows) before the runner polls the planner side again
BACKOUT_FRONT_M, BACKOUT_MIN_FRONT_M, BACKOUT_MAX_M = .65, .12, .45   # a failed pass: back out to this far from the door line (the box set down 0.31 m ahead then lies clear of the door frame); not at all when the centre is
                              # closer than the second value to the line (in the door frame: no move in the 0.305 m passage), at most the third


def door_right_of_way(my_id, my_xy, door_xy, normal, others, zone_m=DOOR_ZONE_M, band_m=DOOR_BAND_M):
    """True when robot `my_id` at `my_xy` should wait before moving into the zone of the door because another robot has the right of way.

    Meetings at the door from opposite sides (one robot carries out while the other comes back) ended with both robots at their 0.9 m
    stopping points, each one the obstacle beyond the door of the other (_beyond_door), and both gave up after DOOR_WAIT_TRIES. The rule
    is the same for every structure (motion code, ceiling-camera positions of the robots and the door, nothing from the planner):
      * a robot that is already using the door keeps it: another robot on the OTHER side that is within `zone_m` of the door centre (or in
        the doorway itself) has the right of way, whatever its number;
      * otherwise the lower number goes first: a robot of a lower number on the OTHER side within `band_m` of the door centre has it
        (both robots stand at their look stops, neither is in the zone yet; the higher number waits).
    Robots on my own side never count (their order is the planner's door question, as before). others: {robot id: (x, y)}, positions
    measured now, in the same frame as door_xy; normal: unit vector of the door line's normal, any of the two directions."""
    nx, ny = normal
    mine = (my_xy[0] - door_xy[0]) * nx + (my_xy[1] - door_xy[1]) * ny
    for other, xy in others.items():
        if other == my_id:
            continue
        d = math.hypot(xy[0] - door_xy[0], xy[1] - door_xy[1])
        front = (xy[0] - door_xy[0]) * nx + (xy[1] - door_xy[1]) * ny
        opposite = front * mine < 0 or abs(front) < .15
        if not opposite:
            continue
        if d < zone_m or (d < band_m and other < my_id):
            return True
    return False

# Side-step look after a destination not seen from the door (see plan_sidestep). Only what the motion code may use: the own pose,
# the robots measured by the ceiling cameras and the known walls; the place of the sign is not an input.
SIDESTEP_M = (.8, 1.0, 1.2)       # distances tried, shortest first
SIDESTEP_TRIES = 3                # side-steps per carry
SIDESTEP_VIEW_M = 5.             # farthest a sign is read (the memory refuses a reading beyond 6 m; one metre of margin)
SIDESTEP_ROBOT_R_M = .15          # another robot hides what lies behind a disc of this radius (body 0.24 x 0.17 m)
SIDESTEP_WALL_BLOCK_M, SIDESTEP_WALL_SKIP_M = .07, .12   # a wall point this near the line of sight, this much in front of the target, hides it
SIDESTEP_WALL_CLEAR_M = .35       # the spot: from wall points (the turn on the spot swings the held box through 0.23 m, wall half thickness 0.025)
SIDESTEP_PATH_WALL_M = .26        # the way there: from wall points (carry_route's clearance)
SIDESTEP_ROBOT_CLEAR_M, SIDESTEP_PATH_ROBOT_M = .50, .40  # the spot / the way: from the centres of other robots
SIDESTEP_DOOR_M = 1.0             # the spot: from the door centre (the next robot passes there)
SIDESTEP_START_SKIP_M = .15       # obstacles this close to the start of the way do not count (as in carry_route)
SIDESTEP_LINK_M, SIDESTEP_MIN_CLUSTER = .35, 2   # hidden wall points closer than this belong together; fewer than this is noise (0.1 m apart)
SIDESTEP_MIN_REVEAL, SIDESTEP_NEAR_BEST = 2, .9   # a spot must show this many hidden points; shortest spot within this share of the best one


# -- side-step geometry (pure functions: plain numbers in, plain numbers out) ---------------------------------------------

def _xy(points):
    return np.array([[q[0], q[1]] for q in points], float).reshape(-1, 2)


def sight_masks(eye, points, walls, robots, view_m=SIDESTEP_VIEW_M, robot_r=SIDESTEP_ROBOT_R_M):
    """What a camera at `eye` (x, y) can see among `points` (wall points): (geometric, clear) boolean arrays.
    geometric: within view_m and no wall point in between (also a wall seen at a grazing angle is not seen: its own nearer points
    lie on the line of sight). clear: geometric and no other robot (a disc of robot_r around each (x, y) of `robots`) in between.
    Walls and robots are lists of points; a robot standing on the eye itself is the camera's own body and does not count."""
    P, W, e = _xy(points), _xy(walls), np.asarray(eye[:2], float)
    d = P - e
    dist = np.hypot(d[:, 0], d[:, 1])
    u = d / np.maximum(dist, 1e-9)[:, None]
    geometric = (dist <= view_m) & (dist > .05)
    if len(W) and len(P):
        w = W - e
        t = u[:, 0:1] * w[None, :, 0] + u[:, 1:2] * w[None, :, 1]
        perp = np.abs(u[:, 0:1] * w[None, :, 1] - u[:, 1:2] * w[None, :, 0])
        geometric &= ~((t > 0.) & (t < dist[:, None] - SIDESTEP_WALL_SKIP_M) & (perp < SIDESTEP_WALL_BLOCK_M)).any(axis=1)
    clear = geometric.copy()
    for rx, ry in robots:
        rel = np.array([rx, ry], float) - e
        if np.hypot(rel[0], rel[1]) <= robot_r + .05:
            continue
        t = u[:, 0] * rel[0] + u[:, 1] * rel[1]
        perp = np.abs(u[:, 0] * rel[1] - u[:, 1] * rel[0])
        clear &= ~((t > 0.) & (t < dist) & (perp < robot_r))
    return geometric, clear


def shadowed_wall_points(eyes, walls, robots):
    """Wall points that could be seen from at least one of the places the robot has looked from (the eyes) but, because of
    another robot in between, were seen from none of them. (n, 2) array. These are the places a sign can still be."""
    W = _xy(walls)
    geometric_any, seen_any = np.zeros(len(W), bool), np.zeros(len(W), bool)
    for eye in eyes:
        geometric, clear = sight_masks(eye, W, W, robots)
        geometric_any |= geometric
        seen_any |= clear
    return W[geometric_any & ~seen_any]


def cluster_points(points, link_m=SIDESTEP_LINK_M):
    """Single-linkage groups of points closer than link_m: a list of index lists."""
    P, left, groups = _xy(points), set(range(len(points))), []
    while left:
        todo, group = [left.pop()], []
        while todo:
            i = todo.pop()
            group.append(i)
            near = [j for j in left if np.hypot(*(P[i] - P[j])) < link_m]
            left -= set(near)
            todo += near
        groups.append(sorted(group))
    return sorted(groups, key=lambda g: g[0])


def path_gap(a, b, points, start_skip=SIDESTEP_START_SKIP_M):
    """Least distance from the segment a-b to the points whose nearest place on the segment is farther than start_skip from a."""
    P = _xy(points)
    if not len(P):
        return 9.
    a, b = np.asarray(a[:2], float), np.asarray(b[:2], float)
    ab = b - a
    length = float(np.hypot(*ab))
    u = ab / max(length, 1e-9)
    rel = P - a
    along = np.clip(rel @ u, 0., length)
    gap = np.hypot(rel[:, 0] - along * u[0], rel[:, 1] - along * u[1])
    gap = gap[along > start_skip]
    return float(gap.min()) if len(gap) else 9.


def plan_sidestep(pose, eyes, walls, robots, door=None):
    """Where to look from after the destination was not seen from the door: (choice, facts); choice None when nothing helps.

    pose: own {'x','y'}; eyes: [(x, y)] the places looked from so far; walls: known wall points; robots: [(x, y)] of the other
    robots now; door: (x, y) of the door centre. The wall in the shadow of the robots in every look so far (shadowed_wall_points)
    is where a sign can still be. Across the line from the robot to each group of such points the robot steps SIDESTEP_M metres
    to either side; a spot counts when the way and the spot are clear of walls, robots and the doorway, and it shows
    SIDESTEP_MIN_REVEAL hidden points or more. The shortest spot that shows at least SIDESTEP_NEAR_BEST of the most any spot shows
    is chosen; of equal ones the one farther from the other robots. The sign's own place is never an input."""
    p = np.array([pose['x'], pose['y']], float)
    W, R = _xy(walls), _xy(robots)
    hidden = shadowed_wall_points(eyes, walls, robots)
    groups = [g for g in cluster_points(hidden) if len(g) >= SIDESTEP_MIN_CLUSTER] if len(hidden) else []
    facts = {'hidden_points': int(len(hidden)), 'groups': [], 'candidates': []}
    angles = []
    for g in groups:
        centre = hidden[g].mean(axis=0)
        bearing = math.atan2(centre[1] - p[1], centre[0] - p[0])
        facts['groups'].append({'points': len(g), 'centre': [round(float(centre[0]), 2), round(float(centre[1]), 2)]})
        for side in (-1, 1):
            a = math.atan2(math.sin(bearing + side * math.pi / 2), math.cos(bearing + side * math.pi / 2))
            if all(abs(math.atan2(math.sin(a - b), math.cos(a - b))) > math.radians(10) for b in angles):
                angles.append(a)
    options = []
    for a in angles:
        for dist in SIDESTEP_M:
            target = p + dist * np.array([math.cos(a), math.sin(a)])
            why, robot_gap = None, float(np.hypot(*(R - target).T).min()) if len(R) else 9.
            if door is not None and math.hypot(target[0] - door[0], target[1] - door[1]) < SIDESTEP_DOOR_M:
                why = 'door'
            elif len(W) and float(np.hypot(*(W - target).T).min()) < SIDESTEP_WALL_CLEAR_M:
                why = 'wall'
            elif robot_gap < SIDESTEP_ROBOT_CLEAR_M:
                why = 'robot'
            elif path_gap(p, target, W) < SIDESTEP_PATH_WALL_M:
                why = 'wall_in_the_way'
            elif path_gap(p, target, R) < SIDESTEP_PATH_ROBOT_M:
                why = 'robot_in_the_way'
            revealed = 0 if why else int(sight_masks(target, hidden, W, [tuple(r) for r in R])[1].sum())
            option = {'dir_deg': round(math.degrees(a), 1), 'dist_m': dist, 'target': [round(float(target[0]), 3), round(float(target[1]), 3)],
                      'revealed': revealed, 'rejected': why, 'robot_gap_m': round(robot_gap, 2)}
            options.append(option)
            facts['candidates'].append(option)
    usable = [o for o in options if o['rejected'] is None and o['revealed'] >= SIDESTEP_MIN_REVEAL]
    if not usable:
        return None, facts
    best = max(o['revealed'] for o in usable)
    near_best = [o for o in usable if o['revealed'] >= SIDESTEP_NEAR_BEST * best]
    choice = min(near_best, key=lambda o: (o['dist_m'], -o['robot_gap_m'], options.index(o)))
    return choice, facts


# -- checkpoint zone-retry helpers (--zone-approach-fix, --zone-search-fix, --zone-fail-decide; all DEFAULT off) ---------
ZONE_FAIL_DECIDE_MAX = 2             # --zone-fail-decide: planner-decided retries per carry for zone_unconfirmed / zone_not_seen_from_door before putting the box down
ZONE_SEARCH_TRIES = 4                # --zone-search-fix: max sidestep / room-viewpoint moves before giving up on a scan
ZONE_VIEW_EYE_GAP_M = 0.65           # --zone-search-fix: min distance of a new scan viewpoint from every earlier scan pose
ZONE_VIEW_CLOSE_M = 3.2              # --zone-search-fix: range within which a wall sign is read reliably
ZONE_ALT_ROBOT_LOS_M = 0.25          # --zone-approach-fix: min perpendicular distance of another robot from candidate->sign LOS
ZONE_ALT_WALL_LOS_M = 0.12           # --zone-approach-fix: wall-point blocking radius on candidate->sign LOS
ZONE_ALT_ANGLES_DEG = (0., 20., -20., 35., -35., 50., -50., 65., -65.)
ZONE_RETRY_ANGLES_DEG = (25., -25., 45., -45., 65., -65., 0., 15., -15.)


def _point_in_poly(pt, poly):
    """True when 2D point `pt` lies inside (or on the boundary of) polygon `poly` [(x, y), ...]."""
    if not poly or len(poly) < 3:
        return True
    x, y = float(pt[0]), float(pt[1])
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        seg2 = dx * dx + dy * dy
        if seg2 > 1e-12:
            t = max(0., min(1., ((x - x1) * dx + (y - y1) * dy) / seg2))
            if math.hypot(x - (x1 + t * dx), y - (y1 + t * dy)) <= 1e-6:
                return True
        if (y1 > y) != (y2 > y):
            x_int = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x <= x_int:
                inside = not inside
    return inside


def _segment_clear(a, b, points, radius, start_skip=0.05, end_skip=0.15):
    """True when no point in `points` lies within `radius` of segment a->b between start_skip and length-end_skip."""
    if not points:
        return True
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length <= start_skip + end_skip + 1e-6:
        return True
    ux, uy = dx / length, dy / length
    for q in points:
        rx, ry = q[0] - a[0], q[1] - a[1]
        along = rx * ux + ry * uy
        if start_skip < along < length - end_skip:
            perp = abs(-rx * uy + ry * ux)
            if perp < radius:
                return False
    return True


def plan_zone_standoffs(start, dest, stop_m, obstacles, walls, robots_xy, delivered, kit, *, avoid_poses=(), is_setdown=False, room_poly=None):
    """--zone-approach-fix: find a clear approach direction / stand-off point toward `dest` that NEVER backs away from `dest`
    (dist(cand, dest) <= dist(start, dest)). Pure geometry (no sign-position ground truth; `dest` is what the robot already saw).
    Returns {'target', 'waypoints', 'standoff_m', 'angle_deg', 'los_clear', 'travel_m'} or None."""
    clearance = getattr(kit, 'CARRY_ROUTE_CLEAR_M', ZONE_ROUTE_CLEAR_M)
    d_start = math.hypot(start[0] - dest[0], start[1] - dest[1])
    if d_start < 1e-4:
        return None
    base_ang = math.atan2(start[1] - dest[1], start[0] - dest[0])
    all_obs = list(obstacles) + list(walls) + list(delivered)
    best = None
    if not is_setdown:
        if d_start >= 1.35:
            cap = min(stop_m, d_start) if stop_m is not None else d_start
            raw_r = (cap, min(cap, 1.9), min(cap, 1.55), min(cap, 1.35))
        else:
            raw_r = (max(0.55, d_start),)
        radii = []
        for r in raw_r:
            if r <= d_start + 1e-6 and all(abs(r - prev) > 0.08 for prev in radii):
                radii.append(r)
        angles = ZONE_RETRY_ANGLES_DEG if avoid_poses else ZONE_ALT_ANGLES_DEG
        for r_cand in radii:
            for deg in angles:
                ang = base_ang + math.radians(deg)
                cand = [dest[0] + r_cand * math.cos(ang), dest[1] + r_cand * math.sin(ang)]
                if math.hypot(cand[0] - dest[0], cand[1] - dest[1]) > d_start + 1e-6:
                    continue
                if avoid_poses and any(math.hypot(cand[0] - ap[0], cand[1] - ap[1]) < 0.30 for ap in avoid_poses):
                    continue
                if room_poly and not _point_in_poly(cand, room_poly):
                    continue
                if walls and kit.carry_point_clearance(cand, walls) < ZONE_ROUTE_WALL_M:
                    continue
                if obstacles and kit.carry_point_clearance(cand, obstacles) < clearance:
                    continue
                if delivered and kit.carry_point_clearance(cand, delivered) < clearance:
                    continue
                if robots_xy and kit.carry_point_clearance(cand, robots_xy) < 0.45:
                    continue
                if walls and not _segment_clear(cand, dest, walls, ZONE_ALT_WALL_LOS_M, start_skip=0.05, end_skip=0.20):
                    continue
                los_clear = _segment_clear(cand, dest, robots_xy, ZONE_ALT_ROBOT_LOS_M, start_skip=0.10, end_skip=0.10)
                way, clear = kit.carry_route(start, cand, all_obs, clearance)
                if not clear:
                    continue
                if way:
                    wp = way[0]
                    if walls and kit.carry_point_clearance(wp, walls) < ZONE_ROUTE_WALL_M:
                        continue
                    if delivered and (path_gap(start, wp, delivered, start_skip=0.) < clearance or path_gap(wp, cand, delivered, start_skip=0.) < clearance):
                        continue
                elif delivered and path_gap(start, cand, delivered, start_skip=0.) < clearance:
                    continue
                pts = [start] + way + [cand]
                travel = sum(math.hypot(b[0] - a_[0], b[1] - a_[1]) for a_, b in zip(pts[:-1], pts[1:]))
                key = (0 if los_clear else 1, travel + 0.005 * abs(deg), abs(deg))
                if best is None or key < best[0]:
                    best = (key, {'target': [round(cand[0], 3), round(cand[1], 3)], 'waypoints': [[round(w[0], 3), round(w[1], 3)] for w in way],
                                  'standoff_m': round(r_cand, 3), 'angle_deg': deg, 'los_clear': bool(los_clear), 'travel_m': round(travel, 3)})
        return None if best is None else best[1]
    stop = getattr(kit, 'CARRY_SETDOWN_M', SETDOWN_AHEAD_M)
    for deg in (20., -20., 35., -35., 50., -50., 65., -65.):
        ang = base_ang + math.radians(deg)
        pre = [dest[0] + 0.75 * math.cos(ang), dest[1] + 0.75 * math.sin(ang)]
        end = [dest[0] + stop * math.cos(ang), dest[1] + stop * math.sin(ang)]
        if room_poly and not (_point_in_poly(pre, room_poly) and _point_in_poly(end, room_poly)):
            continue
        if walls and (kit.carry_point_clearance(pre, walls) < ZONE_ROUTE_WALL_M or kit.carry_point_clearance(end, walls) < 0.20):
            continue
        if walls and not _segment_clear(pre, dest, walls, ZONE_ALT_WALL_LOS_M, start_skip=0.05, end_skip=0.20):
            continue
        if obstacles and (kit.carry_point_clearance(pre, obstacles) < clearance or kit.carry_point_clearance(end, obstacles) < clearance):
            continue
        if delivered and (kit.carry_point_clearance(pre, delivered) < clearance or kit.carry_point_clearance(end, delivered) < clearance):
            continue
        if path_gap(pre, end, obstacles, start_skip=0.) < clearance or path_gap(pre, end, delivered, start_skip=0.) < clearance:
            continue
        way, clear = kit.carry_route(start, pre, all_obs, clearance)
        if not clear:
            continue
        if way:
            wp = way[0]
            if walls and kit.carry_point_clearance(wp, walls) < ZONE_ROUTE_WALL_M:
                continue
            if delivered and (path_gap(start, wp, delivered, start_skip=0.) < clearance or path_gap(wp, pre, delivered, start_skip=0.) < clearance):
                continue
        elif delivered and path_gap(start, pre, delivered, start_skip=0.) < clearance:
            continue
        pts = [start] + way + [pre, end]
        travel = sum(math.hypot(b[0] - a_[0], b[1] - a_[1]) for a_, b in zip(pts[:-1], pts[1:]))
        key = (travel + 0.005 * abs(deg), abs(deg))
        if best is None or key < best[0]:
            best = (key, {'target': [round(end[0], 3), round(end[1], 3)], 'waypoints': [[round(w[0], 3), round(w[1], 3)] for w in way + [pre]],
                          'standoff_m': round(stop, 3), 'angle_deg': deg, 'los_clear': True, 'travel_m': round(travel, 3)})
    return None if best is None else best[1]


def plan_zone_viewpoint(pose, eyes, walls, robots, door=None, room_poly=None, delivered=(), dropped=(), kit=None):
    """--zone-search-fix: exhaustive viewpoint search across every available clear spot in the room when plan_sidestep
    found no spot. Uses only known walls, door, room bounds, measured robots and ledger boxes (never sign positions).
    Returns (choice, facts) or (None, facts)."""
    p = np.array([pose['x'], pose['y']], float)
    W, R = _xy(walls), _xy(robots)
    D = _xy(delivered)
    raw = []
    if room_poly and len(room_poly) >= 3:
        P_poly = _xy(room_poly)
        x0, y0 = float(P_poly[:, 0].min()), float(P_poly[:, 1].min())
        x1, y1 = float(P_poly[:, 0].max()), float(P_poly[:, 1].max())
        xs = np.arange(x0 + SIDESTEP_WALL_CLEAR_M, x1 - SIDESTEP_WALL_CLEAR_M + 1e-6, 0.50)
        ys = np.arange(y0 + SIDESTEP_WALL_CLEAR_M, y1 - SIDESTEP_WALL_CLEAR_M + 1e-6, 0.50)
        for gx in xs:
            for gy in ys:
                if _point_in_poly((gx, gy), room_poly):
                    raw.append((float(gx), float(gy)))
    for dist in (0.7, 1.1, 1.5, 2.0, 2.5):
        for k_ang in range(12):
            a = k_ang * math.pi / 6.
            cand = (float(p[0] + dist * math.cos(a)), float(p[1] + dist * math.sin(a)))
            if not room_poly or _point_in_poly(cand, room_poly):
                raw.append(cand)
    dedup = []
    for cand in raw:
        if all(math.hypot(cand[0] - q[0], cand[1] - q[1]) >= 0.25 for q in dedup):
            dedup.append(cand)
    room_walls = W
    if room_poly and len(W):
        P_poly = _xy(room_poly)
        x0, y0 = float(P_poly[:, 0].min()) - 0.20, float(P_poly[:, 1].min()) - 0.20
        x1, y1 = float(P_poly[:, 0].max()) + 0.20, float(P_poly[:, 1].max()) + 0.20
        mask = (W[:, 0] >= x0) & (W[:, 0] <= x1) & (W[:, 1] >= y0) & (W[:, 1] <= y1)
        if mask.any():
            room_walls = W[mask]
    hidden = shadowed_wall_points(eyes, walls, robots) if len(W) else np.zeros((0, 2))
    seen_close = np.zeros(len(room_walls), bool)
    for eye in eyes:
        if len(room_walls):
            _, clr = sight_masks(eye, room_walls, walls, robots, view_m=ZONE_VIEW_CLOSE_M)
            seen_close |= clr
    unseen_close = room_walls[~seen_close] if len(room_walls) else np.zeros((0, 2))
    robot_rings = []
    for rx, ry in robots:
        robot_rings += [(rx + .10 * math.cos(a), ry + .10 * math.sin(a)) for a in [k * math.pi / 4 for k in range(8)]] + [(rx, ry)]
    wall_pts = [(float(w[0]), float(w[1])) for w in W]
    deliv_pts = [(float(d[0]), float(d[1])) for d in D]
    drop_pts = [(float(q[0]), float(q[1])) for q in dropped]

    def evaluate(use_dropped, min_door_m):
        obs_route = wall_pts + robot_rings + deliv_pts + (drop_pts if use_dropped else [])
        usable = []
        for cand in dedup:
            min_eye = min((math.hypot(cand[0] - e[0], cand[1] - e[1]) for e in eyes), default=9.)
            if min_eye < ZONE_VIEW_EYE_GAP_M:
                continue
            if door is not None and math.hypot(cand[0] - door[0], cand[1] - door[1]) < min_door_m:
                continue
            if len(W) and float(np.hypot(*(W - np.array(cand)).T).min()) < SIDESTEP_WALL_CLEAR_M:
                continue
            robot_gap = float(np.hypot(*(R - np.array(cand)).T).min()) if len(R) else 9.
            if robot_gap < SIDESTEP_ROBOT_CLEAR_M:
                continue
            if len(D) and float(np.hypot(*(D - np.array(cand)).T).min()) < 0.35:
                continue
            way = []
            if kit is not None:
                way, clear = kit.carry_route([float(p[0]), float(p[1])], list(cand), obs_route, SIDESTEP_PATH_WALL_M)
                if not clear:
                    continue
                if way and len(W) and float(np.hypot(*(W - np.array(way[0])).T).min()) < ZONE_ROUTE_WALL_M:
                    continue
            else:
                if len(W) and path_gap(p, cand, W) < SIDESTEP_PATH_WALL_M:
                    continue
                if len(R) and path_gap(p, cand, R) < SIDESTEP_PATH_ROBOT_M:
                    continue
                if len(D) and path_gap(p, cand, D) < 0.30:
                    continue
            shadow_rev = int(sight_masks(cand, hidden, walls, robots)[1].sum()) if len(hidden) else 0
            close_rev = int(sight_masks(cand, unseen_close, walls, robots, view_m=ZONE_VIEW_CLOSE_M)[1].sum()) if len(unseen_close) else 0
            pts = [tuple(p)] + [tuple(w) for w in way] + [cand]
            travel = sum(math.hypot(b[0] - a_[0], b[1] - a_[1]) for a_, b in zip(pts[:-1], pts[1:]))
            usable.append({'target': [round(cand[0], 3), round(cand[1], 3)], 'waypoints': [[round(w[0], 3), round(w[1], 3)] for w in way],
                           'shadow_revealed': shadow_rev, 'close_revealed': close_rev, 'min_eye_m': round(min_eye, 2),
                           'travel_m': round(travel, 2), 'robot_gap_m': round(robot_gap, 2)})
        return usable

    usable = evaluate(True, SIDESTEP_DOOR_M)
    dropped_ignored = False
    if not usable and drop_pts:
        usable = evaluate(False, SIDESTEP_DOOR_M)
        dropped_ignored = bool(usable)
    if not usable:
        usable = evaluate(False, 0.65)
    facts = {'candidates_tested': len(dedup), 'usable': len(usable), 'unseen_close_wall_points': int(len(unseen_close)),
             'hidden_points': int(len(hidden)), 'dropped_ignored': dropped_ignored}
    if not usable:
        return None, facts
    best_cov = max(o['shadow_revealed'] * 3 + o['close_revealed'] for o in usable)
    if best_cov > 0:
        near = [o for o in usable if o['shadow_revealed'] * 3 + o['close_revealed'] >= 0.85 * best_cov]
        choice = min(near, key=lambda o: (o['travel_m'], -o['min_eye_m'], -o['robot_gap_m']))
    else:
        choice = max(usable, key=lambda o: (o['min_eye_m'], -o['travel_m'], o['robot_gap_m']))
    return choice, facts


_PLACE_MODULE = None


def _place_module():
    """harness/place_aside_v1.py loaded by its path (--place-aside). In the simulator process the name `harness` is the frozen scene package, not this repository's (PL-P2_N03_S10 r1: ImportError
    'cannot import name place_aside_v1 from harness (.../graw/scene/frozen_slim/harness/__init__.py)'), so `from harness import place_aside_v1` cannot be used here."""
    global _PLACE_MODULE
    if _PLACE_MODULE is None:
        import importlib.util
        from pathlib import Path
        spec = importlib.util.spec_from_file_location('place_aside_v1', str(Path(__file__).resolve().parent / 'place_aside_v1.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _PLACE_MODULE = module
    return _PLACE_MODULE


class CarryNav:
    def __init__(self, kit, places, own, others, goal, held_kind=None, picked=None, told=None, *, zone_confirm_close=False, zone_close_fix=False, zone_close_far=False, sign_raw_read=False):
        if goal not in ('door', 'through_door', 'zone_orange', 'zone_blue', 'zone_purple', 'zone_sign11', 'zone_sign12', 'zone_sign13') \
                and goal not in EXTRA_GOALS:
            raise ValueError('goal must be door, through_door or zone_<orange|blue|purple>')
        self.kit, self.places, self.goal, self.held_kind = kit, places, goal, held_kind
        self.colour = goal[5:] if goal.startswith('zone_') else None
        self.zone_seen = {}
        self.zone_confirm_close, self.zone_close_fix, self.zone_close_far = zone_confirm_close, bool(zone_close_fix), bool(zone_close_far)
        self.close_look = 'zone_close' if zone_confirm_close else 'zone_look'
        if zone_confirm_close:
            # every close reading of the destination sign with its rejection reason goes to the record; --zone-close-fix accepts a card whose top border is cut off
            places.close_reads, places.close_fix, places.close_far = [], bool(zone_close_fix), bool(zone_close_far)
        if sign_raw_read:
            places.sign_raw_read = True        # --sign-raw-read (DEFAULT off): see place_memory_v1.PlaceMemory._sign_readings
        self.sign_raw_read = bool(sign_raw_read)
        self.zone_retries = 0
        self.picked = picked
        self.told = told          # {'forward_m', 'left_m'} of the wanted zone from the door, as told by another robot
        self.start = [own['x'], own['y']]
        self.open, self.moves, self.searches, self.far_stops = [], 0, 0, 0
        self.seen_close, self.blind_m, self.tall_seen, self.swept = False, None, None, False
        self.far_searched = False
        # measured own pose and other robots (ceiling cameras), DEFAULT None: callables returning the own pose
        # {'x','y','yaw'} and a list of (x, y) of the other robots, both in the list frame, or None when not measured
        self.pose_source, self.others_source = None, None
        # held check (DEFAULT off): back off a little before carrying and look whether the box still lies on the floor
        # just ahead. A box left there means the grasp failed (the colour along the picture's bottom edge could not
        # tell: a held blue box sat out of view as often as an empty gripper showed nothing)
        self.check_held, self.held_frames, self.held_result = False, [], None
        # held check, lens-edge fix (DEFAULT off; place_memory_v1.HELD_EDGE_PX): blobs that lie along the lens border are the box in the gripper
        self.held_edge_fix, self.held_edge_excluded = False, []
        # --blind-grasp-check (DEFAULT off): blind_grasp is set by the runner (the approach did not end in an aligned face); held_fill_source: callable jpeg -> bottom-band box-colour fill
        self.blind_grasp_check, self.blind_grasp, self.held_fill_source, self.held_fills = False, False, None, []
        # --sign-scan-early-stop (DEFAULT off): the sweep for a destination sign ends at the first look window after which the sign is in the
        # place memory (place_memory_v1.zone: 30 points = one sighting), instead of always turning the full 12 x 30 degrees
        self.sign_scan_early_stop = False
        # --door-lane-fix (DEFAULT off): see _yield_door_lane
        self.door_lane_fix, self.lane_backs = False, 0
        # --door-token (DEFAULT None = off): a harness/door_token_v1.TokenPort; see _token_wait. token_nav: the retreat (place_aside_v1.RetreatNav) in progress, token_look: where the approach goes on after it
        self.door_token, self.token_nav, self.token_look, self.token_attempts = None, None, 'at_door_1', 0
        # --pass-lane-clear (DEFAULT off): the drive through the door waits while another robot stands in the lane in front of this one (see _beyond_door)
        self.pass_lane_clear = False
        # --retreat-zone-clear (DEFAULT off): door-token retreat keeps parking points outside every sign zone rectangle and away from ledger delivered boxes, and leaving a parking point adds ledger delivered boxes as route obstacles
        self.retreat_zone_clear = False
        self.retreat_signs_source, self.retreat_zones_source, self.delivered_source = None, None, None
        # --robot-points-fix (DEFAULT off): see _forget_robot_points
        self.robot_points_fix, self.robot_points_forgotten, self.camera_points_ignored = False, 0, False
        # --arrival-check (DEFAULT off): see _pass_failed / _zone_missed; set_down_target: the planned set-down point (list frame), pass_beyond_m: the planned distance beyond the door line
        self.arrival_check, self.set_down_target, self.pass_beyond_m = False, None, None
        # --zone-miss-decide (DEFAULT off): a drive to the set-down point that ends short of it (the arrival check) does not end the carry: the box is still held, the phase 'zone_miss' waits for the runner's answer
        # from the planner side (miss_answer 'retry', or put_down() from outside); zone_misses counts the decisions asked (at most ZONE_MISS_MAX per carry, then the carry ends not_at_zone as without the switch)
        self.zone_miss_decide, self.zone_misses, self.miss_answer = False, 0, None
        # --zone-route-obstacles (DEFAULT off): the drives after the door (to the zone, to the set-down point) route around the dropped-box ledger and the robots the ceiling cameras measure; see _zone_plan
        self.zone_route_avoid = False
        # --dropped-ledger (DEFAULT None = off): callable -> [(x, y)] boxes robots dropped while carrying (list frame); see _door_side
        self.dropped_source = None
        # --dropped-ledger-fix (DEFAULT off): never give up at the door solely on a ledger point; also hook door-look frames to refresh/expire ledger entries from own-camera floor blobs
        self.dropped_ledger_fix, self.dropped_points_ignored, self.dropped_camera_hook = False, False, None
        # --zone-approach-fix / --zone-search-fix / --zone-fail-decide (DEFAULT off; 20261121-door task 7)
        self.zone_approach_fix, self.zone_camera_ignored, self.zone_ledger_ignored, self.zone_close_poses = False, False, False, []
        self.zone_search_fix, self.already_in_dest_room, self.dest_room_corners, self.reentered_dest_room = False, False, None, False
        self.zone_scan_look_start = 0
        self.zone_fail_decide, self.zone_fail_retries, self.zone_fail_reason = False, 0, None
        # --place-aside (DEFAULT None = off): callable -> [(x, y)] boxes the team ledger says already lie at this sign (list frame); see _aside_target
        self.place_aside_source, self.seen_boxes = None, []     # ... and the floor places of boxes the own camera saw in the close look of the sign (list frame, one per box per frame)
        # arena shape given to the motion code (user decision 2026-11-15): the door and wall points in the list frame
        self.known_door, self.known_walls, self.known_zone = None, [], None
        self.pose = dict(own)                # own estimate in the list frame, updated with nominal pulse lengths
        self.others = list(others)
        self.rows, self.arm, self.segments, self.looks = [], [], [], []
        self.i = 0
        self.phase, self.outcome, self.finished = 'start', None, False
        self.put_down_requested = False
        # --multi-carry (DEFAULT off): the way back (returning), where it looks next (return_face, list frame), the door right of way
        # (right_of_way_source() -> (own id, {other id: (x, y)}) measured now, list frame) and how often the robot has waited for it
        self.returning, self.return_face, self.right_of_way_source, self.yield_tries = False, None, None, 0
        self.tries, self.reseeks, self.steps, self.log = 0, 0, [], []
        self.door = places.door('look_around')
        self.door_remembered = self.door

    # -- helpers ---------------------------------------------------------------------------------------

    def _zone(self, phase):
        """The destination: known (a wall sign given to the motion code) or as seen with the own camera."""
        if self.zone_confirm_close and phase == self.close_look:
            point = self.places.zone(self.colour, phase)
            if point and point['kind'] == self.goal and all(math.isfinite(point[k]) for k in ('x', 'y')):
                return point
            return None
        if self.known_zone is not None:
            return dict(self.known_zone)
        return self.places.zone(self.colour, phase)

    def _zone_stop_m(self):
        """How far in front of the remembered floor point the robot stops to look at the destination again."""
        if self.zone_confirm_close and self.zone_close_fix:
            return ZONE_CLOSE_STOP_FAR_M if self.zone_close_far else ZONE_CLOSE_STOP_FIX_M
        return .9

    def set_arena(self, door, walls):
        """door: {'x','y','left','right','width_m'}; walls: [(x, y)] points along the walls, both in the list frame."""
        self.known_door = dict(door, kind='door', observations=0)
        self.known_walls = [(x, y, 0.) for x, y in walls]
        self.door = self.door_remembered = dict(self.known_door)

    def set_destination(self, point):
        """The floor point in front of the chosen wall sign, list frame (a fixed fact of the arena, motion code only)."""
        self.known_zone = {'kind': 'zone_' + (self.colour or ''), 'x': point[0], 'y': point[1], 'points': 0, 'source': 'arena'}
    def _extend(self, spec, looks=()):
        """Append the rows of a segment spec. looks: (pause ordinal within the spec, phase name, near)."""
        level = self.arm[-1] if self.arm else 0.
        rows, segs, arm = self.kit.carry_rows(spec, level=level)
        base = len(self.rows)
        pauses = [n for n, g in enumerate(segs) if g['kind'] == 'pause']
        for ordinal, name, near in looks:
            n = pauses[ordinal]
            g = segs[n]
            self.looks.append({'rows': [base + g['first_row'] + 5, base + g['first_row'] + g['rows']],
                               'pose': self.kit.carry_nominal_pose(self.pose, segs[:n]), 'phase': name, 'near': near,
                               'what': 'held' if name == 'held_look' else 'zone' if name.startswith('zone') else 'door'})
        for g in segs:
            g['first_row'] += base
        self.rows += rows
        self.arm += arm
        self.segments += segs
        self.pose = self.kit.carry_nominal_pose(self.pose, segs)
        self.log.append({'phase': self.phase, 'spec': spec, 'rows': len(rows), 'pose_after': dict(self.pose)})

    def _search(self):
        self.searches += 1
        self.open = []
        self.phase = 'search'
        _, n_back = self._back_out(self._around())
        prefix = ('' if self.arm and self.arm[-1] == 1. else 'arm:far,') + ('back:%dp,' % n_back if n_back else '')
        self._extend(prefix + ','.join(['left:30,pause:0.8'] * SEARCH_STEPS),
                     looks=[(n, 'search_%d' % self.searches, False) for n in range(SEARCH_STEPS)])

    def _stop(self, outcome):
        if self.door_token is not None:
            self.token_nav = None
            try:
                self.door_token.done(outcome)          # --door-token: the carry / way back is over, whatever the outcome: it is through for the arbiter
            except Exception as exc:
                self._token_failed(exc)
        self.phase, self.outcome = 'lower', outcome
        self._extend('arm:hold')

    def put_down(self):
        """The planner chose to set the held box down where the robot stands (re-decision before the door is passed).
        The rows still ahead are dropped (and the look windows that lay in them), then the carry stops like any other
        early outcome (_stop: arm to the hold posture, finished); the runner's release replay sets the box down. The leg
        through the door ('pass', 'pass_wait') is not cut half-way (the robot would stand in the doorway): the stop comes
        when its rows are used up. False when the carry is already ending or put_down was asked before."""
        if self.finished or self.phase in ('lower', 'done') or self.put_down_requested:
            return False
        self.put_down_requested = True
        self.steps.append({'decision': 'put_down_requested', 'phase': self.phase, 'row': self.i, 'rows_planned': len(self.rows)})
        if self.phase in PUT_DOWN_AFTER_ROWS:
            return True
        del self.rows[self.i:], self.arm[self.i:]
        self.looks = [look for look in self.looks if look['rows'][1] <= self.i]
        self._stop('put_down')
        return True

    def retry_zone(self):
        """--zone-miss-decide: the planner chose the same zone again while the robot stands in 'zone_miss' (box held). The rows of the wait still ahead are dropped (and the look windows that lay in them) and the next tick plans
        the drive to the set-down point again from the measured pose (_next). False when the carry is not waiting for that decision."""
        if self.finished or self.phase != 'zone_miss':
            return False
        self.miss_answer = 'retry'
        del self.rows[self.i:], self.arm[self.i:]
        self.looks = [look for look in self.looks if look['rows'][1] <= self.i]
        return True

    def _reanchor(self, seen, turn_only=False, phase=None, look_yaw=None):
        """Put the own pose back in step with the memory, from a door just seen from where the robot stands.

        The things remembered on the floor are in the frame of the look-around; the own pose in that frame comes
        from the drive record and can be off by tens of degrees (one development run kept touching a bar because
        the door, seen afresh, and the bar, remembered, were 0.3-0.4 m apart in the robot's own picture). The
        remembered door is the anchor: from the pickup spot only the heading is corrected (the bearing of the
        door), closer to the door the position is shifted so that the seen door centre lies on the remembered one.
        The orientation of the door stays the one just seen. Returns the door to use, in the corrected frame.
        """
        mem = self.door_remembered
        if mem is None:
            return seen                     # found by searching: nothing to anchor to
        if self.pose_source is not None and self.pose_source() is not None:
            # the own pose is measured: the door as seen from the measured pose stands where it is
            self.steps.append({'decision': 'reanchor_not_needed', 'pose': 'measured'})
            return seen
        p = self.pose
        # look_yaw: the heading the door was seen from, when that was a sideways look and not the present heading
        seen_yaw = p['yaw'] if look_yaw is None else look_yaw
        c, s = math.cos(seen_yaw), math.sin(seen_yaw)

        def body(pt):
            dx, dy = pt[0] - p['x'], pt[1] - p['y']
            return dx * c + dy * s, -dx * s + dy * c
        left, right = body(seen['left']), body(seen['right'])
        cx, cy = .5 * (left[0] + right[0]), .5 * (left[1] + right[1])
        before = dict(p)
        if turn_only:
            turn = math.atan2(mem['y'] - p['y'], mem['x'] - p['x']) - math.atan2(cy, cx) - seen_yaw
            p['yaw'] = math.atan2(math.sin(p['yaw'] + turn), math.cos(p['yaw'] + turn))
            seen_yaw += turn
        c, s = math.cos(seen_yaw), math.sin(seen_yaw)
        if not turn_only:
            p['x'], p['y'] = mem['x'] - (c * cx - s * cy), mem['y'] - (s * cx + c * cy)

        def lst(pt):
            return [p['x'] + c * pt[0] - s * pt[1], p['y'] + s * pt[0] + c * pt[1]]
        door = dict(seen, left=lst(left), right=lst(right))
        door['x'], door['y'] = .5 * (door['left'][0] + door['right'][0]), .5 * (door['left'][1] + door['right'][1])
        if phase is not None and hasattr(self.places, 'rebase'):
            self.places.rebase(phase, before, p)    # what this look put into the memory moves with the correction
        shift = math.hypot(p['x'] - before['x'], p['y'] - before['y'])
        turn = abs(math.atan2(math.sin(p['yaw'] - before['yaw']), math.cos(p['yaw'] - before['yaw'])))
        if (shift > .30 or turn > math.radians(20)) and hasattr(self.places, 'forget_looks'):
            # The pose was far off, so everything the earlier carry looks remembered stands in the wrong place (one
            # run kept three such points 0.6 m in front of the door and found no place to stand). Keep the first
            # look-around and this look; look beside the door again.
            gone = self.places.forget_looks(('look_around', phase))
            self.swept = False
            self.steps.append({'decision': 'forgot_looks_taken_with_a_wrong_pose', 'points': gone})
        self.steps.append({'decision': 'reanchor', 'turn_only': turn_only,
                           'shift_m': math.hypot(p['x'] - before['x'], p['y'] - before['y']),
                           'turn_deg': math.degrees(math.atan2(math.sin(p['yaw'] - before['yaw']), math.cos(p['yaw'] - before['yaw'])))})
        return door

    def _consistent(self, seen):
        """With a measured own pose, a door seen far from the door already known is a false one (one run took a wall
        corner 1.2 m off for the door and drove to it). Keep the known door; return None for such a sighting."""
        if self.known_door is not None:
            return dict(self.known_door)    # the door is known: every look at it "sees" the known door
        if seen is None or self.door is None or self.pose_source is None or self.pose_source() is None:
            return seen
        gap = math.hypot(seen['x'] - self.door['x'], seen['y'] - self.door['y'])
        if gap > DOOR_AGREE_M:
            self.steps.append({'decision': 'door_sighting_rejected', 'gap_m': round(gap, 2)})
            return None
        return seen

    def _others_now(self):
        """Other robots measured now, as a ring of points around each (their body is about 0.24 x 0.17 m)."""
        if self.others_source is None:
            return []
        pts = []
        for x, y in (self.others_source() or []):
            pts += [(x + .10 * math.cos(a), y + .10 * math.sin(a), 0.) for a in [k * math.pi / 4 for k in range(8)]] + [(x, y, 0.)]
        return pts

    def _dropped_now(self):
        """--dropped-ledger: the boxes robots dropped while carrying, as points. They are not camera points: the corridor in front of the door throws those away (in_corridor in _door_side), and
        S19 r2's box lay 0.79 m in front of the door, 0.025 m off its axis, where r3 drove into it."""
        return [(x, y, 0.) for x, y in (self.dropped_source() or ())] if self.dropped_source is not None else []

    def _delivered_now(self):
        """--retreat-zone-clear: boxes the team ledger knows were delivered at the signs, as obstacle points (list frame)."""
        return [(x, y, 0.) for x, y in (self.delivered_source() or ())] if self.delivered_source is not None else []

    def _forget_robot_points(self):
        """--robot-points-fix: the floor points the own camera has put into the place memory that lie within ROBOT_POINT_M of a robot the ceiling cameras
        measure now are that robot's body, not a thing on the floor. Another robot is an obstacle at its measured place (_others_now), so its camera points
        only do harm once it has moved on: the memory keeps them for good, and in FIN-P2_N03_S03 r2 the nine points of r3 passing the door stood 0.3 m in
        front of the door lane and ruled out every stopping point (no_clear_way_to_door, the box set down in the box room, the successor order waiting
        700 s). Called after every frame of a look of the door, so the points go while the robot still stands on them. The listed boxes (self.others) and
        the walls are not touched."""
        robots = self.others_source() if self.others_source is not None else None
        if not robots or not self.places.obstacles:
            return
        gone = [key for key, q in self.places.obstacles.items() if any(math.hypot(q[0] - r[0], q[1] - r[1]) < ROBOT_POINT_M for r in robots)]
        for key in gone:
            del self.places.obstacles[key]
        self.robot_points_forgotten += len(gone)

    def _around(self):
        """Everything remembered near the robot, whichever side of the door: things, listed boxes, wall points."""
        seen = (list(self.places.obstacles.values()) + [(o[0], o[1], 0.) for o in self.others]
                + (self.known_walls if self.known_walls else list(getattr(self.places, 'walls', {}).values()))
                + self._others_now() + self._delivered_now())
        return [q for q in seen if math.hypot(q[0] - self.pose['x'], q[1] - self.pose['y']) < 1.2
                and (self.picked is None or math.hypot(q[0] - self.picked[0], q[1] - self.picked[1]) > .15)]

    def _door_side(self):
        """Door normal pointing to the robot's side, and the remembered things on that side (not the carried box)."""
        door = self.door
        tx, ty = door['right'][0] - door['left'][0], door['right'][1] - door['left'][1]
        n = math.hypot(tx, ty)
        nx, ny = -ty / n, tx / n
        if nx * (self.start[0] - door['x']) + ny * (self.start[1] - door['y']) < 0:
            nx, ny = -nx, -ny
        # the listed boxes are things on the floor as well, whatever the blob rule made of them
        camera = [] if self.camera_points_ignored else list(self.places.obstacles.values())
        if self.known_walls:
            # The arena is known (static map) and the pose is measured: the straight way through the door is free in
            # the map, so remembered camera points inside that corridor are dropped (stale or misread marks), the way
            # a costmap's static layer plus a clearing obstacle layer does it (ROS Nav2). Other robots (ceiling
            # camera, now) and the listed boxes still count. team-v10 90721 r2: one camera point 0.34 m in front of
            # the door centre, where nothing stood, ruled out every stopping point (no_clear_way_to_door)
            def in_corridor(q):
                front = (q[0] - door['x']) * nx + (q[1] - door['y']) * ny
                return -.10 < front < DOOR_CLEAR_DEPTH_M and abs(-(q[0] - door['x']) * ny + (q[1] - door['y']) * nx) < WALL_OPENING_M
            camera = [q for q in camera if not in_corridor(q)]
        dropped = [] if (self.dropped_ledger_fix and self.dropped_points_ignored) else self._dropped_now()
        seen = camera + [(o[0], o[1], 0.) for o in self.others] + self._others_now() + dropped + self._delivered_now()
        obstacles = [q for q in seen
                     if (q[0] - door['x']) * nx + (q[1] - door['y']) * ny > .10
                     and (self.picked is None or math.hypot(q[0] - self.picked[0], q[1] - self.picked[1]) > .15)]
        # the walls seen so far, as sparse points: everything on this side, and the door wall itself outside the
        # opening (WALL_OPENING_M to each side of the door centre stays free)
        # with the arena known, the known walls replace the walls read from the own camera (team-v11 90721 r2: a
        # camera wall point 0.34 m in front of the door centre still blocked the way after the camera obstacle points
        # there were dropped)
        walls = self.known_walls if self.known_walls else list(getattr(self.places, 'walls', {}).values())
        for q in walls:
            front = (q[0] - door['x']) * nx + (q[1] - door['y']) * ny
            lateral = abs(-(q[0] - door['x']) * ny + (q[1] - door['y']) * nx)
            if front > .10 or (front > -.10 and lateral > WALL_OPENING_M):
                obstacles.append(q)
        if self.seen_close:
            # The door was just seen from close by as an opening with floor behind it, so nothing stands in the
            # frame itself. A remembered point there is a jamb read a little short (one run: a single point
            # 0.13 m in front of the door line, 0.16 m from the centre, ruled out every stopping point).
            def in_frame(q):
                front = (q[0] - door['x']) * nx + (q[1] - door['y']) * ny
                lateral = abs(-(q[0] - door['x']) * ny + (q[1] - door['y']) * nx)
                return abs(front) < FRAME_DEPTH_M and lateral < FRAME_HALF_M
            obstacles = [q for q in obstacles if not in_frame(q)]
        return nx, ny, obstacles

    def _beyond_door(self, near=None):
        """How far past the door line the straight way is free: things seen standing within BEYOND_HALF_M of the
        door axis on the far side (another robot stood 0.62 m behind the door in one development scene). Zone
        paint lies farther from the axis than that in this arena. `near` (--pass-lane-clear, the distance of this robot to the door line): a robot
        in the lane in FRONT of this one (at least 0.10 m nearer to the line than this robot: two robots side by side do not wait for each other), on its own side of the door line, counts as well (P2-PILOT-3 P-shared 242.2 s: r1 started its drive 0.19 m behind r3, both still on the box
        room side; r1's box touched r3's rear cage from 222 s and r1 stopped 0.135 m short of the door line, not_at_zone)."""
        door = self.door
        nx, ny, _ = self._door_side()
        fx, fy = -nx, -ny
        ahead = []
        if self.known_walls and self.others_source is not None and self.others_source() is not None:
            # arena known and robots measured now: only another robot can stand beyond the door, and its current
            # place is known; remembered camera points there are stale (LLM X01: r2 gave up at the door because of
            # points left where r1 had stood before it moved on)
            self.tall_seen, self.beyond_robot = None, False
            for x, y in self.others_source():
                forward = (x - door['x']) * fx + (y - door['y']) * fy
                lateral = abs(-(x - door['x']) * fy + (y - door['y']) * fx)
                if (-.2 if not (near and self.pass_lane_clear) else min(-.2, -near + .10)) < forward < 1.6 and lateral < BEYOND_HALF_M + .15:
                    ahead.append(forward - .15)
                    self.beyond_robot = True
            return (min(ahead) - BEYOND_KEEP_M) if ahead else None
        for q in self.places.obstacles.values():
            forward = (q[0] - door['x']) * fx + (q[1] - door['y']) * fy
            lateral = abs(-(q[0] - door['x']) * fy + (q[1] - door['y']) * fx)
            if .05 < forward < 1.6 and lateral < BEYOND_HALF_M and q[2] < 2.5:
                ahead.append(forward)
        tall = self.places.tall_thing_beyond_door()
        self.tall_seen = tall
        if tall is not None and abs(tall['lateral_m']) < TALL_HALF_M:
            ahead.append(tall['beyond_m'])      # something as tall as the camera (another robot) on the way
        return (min(ahead) - BEYOND_KEEP_M) if ahead else None

    def _return_exit(self):
        """The way back, after the pass: leave the door lane and its zone. The robot drives RETURN_EXIT_M toward return_face (the middle of
        the boxes it remembers, list frame; along the door axis without it), or the first of a few other directions when that way is not
        clear of the boxes it remembers (self.others besides the box it set down) or ends close to one, and turns to face return_face so
        that the look-around that follows starts there. The target must lie out of the zone of the door (DOOR_ZONE_M)."""
        k, door, pose = self.kit, self.door, self.pose
        nx, ny, _ = self._door_side()
        face = self.return_face
        axis = math.atan2(-ny, -nx)                                # straight on, along the door axis into the box room
        base = math.atan2(face[1] - pose['y'], face[0] - pose['x']) if face is not None and math.hypot(face[0] - pose['x'], face[1] - pose['y']) > .3 else axis
        things = [(o[0], o[1], 0.) for o in self.others] + list(self.places.obstacles.values()) + self._delivered_now()
        if self.door_lane_fix:
            things += self._others_now()        # a robot that backed away from the door lane waits on the axis the way back leaves along
        chosen, tried = None, []
        for turn in (0., .52, -.52, 1.05, -1.05, 1.57, -1.57):    # 0, +-30, +-60, +-90 degrees off the first choice
            bearing = base + turn
            target = [pose['x'] + RETURN_EXIT_M * math.cos(bearing), pose['y'] + RETURN_EXIT_M * math.sin(bearing)]
            out_of_zone = math.hypot(target[0] - door['x'], target[1] - door['y']) >= DOOR_ZONE_M + .1
            way, straight = k.carry_route([pose['x'], pose['y']], target, things)
            room = k.carry_point_clearance(target, things)
            tried.append({'turn_deg': round(math.degrees(turn)), 'out_of_zone': out_of_zone, 'straight': bool(straight and not way), 'clearance_m': round(room, 2)})
            if out_of_zone and straight and not way and room >= RETURN_STAND_CLEAR_M:
                chosen = target
                break
        fallback = chosen is None
        if fallback:
            chosen = [pose['x'] + RETURN_EXIT_M * math.cos(axis), pose['y'] + RETURN_EXIT_M * math.sin(axis)]
        plan = k.carry_to_plan(pose, chosen, [], stop_m=0., face=face)
        self.phase = 'return_exit'
        self.steps.append({'decision': 'return_exit', 'target': chosen, 'face': face, 'spec': plan['spec'], 'tried': tried, 'fallback_axis': fallback})
        return self._extend(plan['spec'].replace('back:0p,', ''))

    def _door_wait_tries(self):
        return LANE_WAIT_TRIES if self.door_lane_fix else DOOR_WAIT_TRIES

    def _yield_door_lane(self):
        """--door-lane-fix: two robots met at the door, each on its stopping point 0.9 m from the centre on the axis, each the obstacle beyond the door of the
        other (the gap to the minimum pass was 3 mm: SPD-P2_N03_S01 R run, r1 out and r2 back). Both waited DOOR_WAIT_TRIES times and gave up, one of them
        for good in the lane. The robot with the higher number (the one door_right_of_way makes yield first) backs straight away from the door until it is
        LANE_CLEAR_M from the centre, where it no longer counts as beyond the door; the other passes. True when rows were planned."""
        if not self.door_lane_fix or self.lane_backs >= LANE_BACK_TRIES or self.right_of_way_source is None:
            return False
        who = self.right_of_way_source()
        if who is None:
            return False
        my_id, others = who
        door = self.door
        nx, ny, _ = self._door_side()
        fx, fy = -nx, -ny
        blockers = [r for r, (x, y) in others.items() if r != my_id
                    and -.2 < (x - door['x']) * fx + (y - door['y']) * fy < 1.6
                    and abs(-(x - door['x']) * fy + (y - door['y']) * fx) < BEYOND_HALF_M + .15]
        if not blockers or not any(r < my_id for r in blockers):
            return False                      # the robot beyond the door has the lower number: it backs away, this one waits as before
        k, p = self.kit, self.pose
        dist = math.hypot(p['x'] - door['x'], p['y'] - door['y'])
        unit = k.CARRY_UNIT['back']
        c, s_ = math.cos(p['yaw']), math.sin(p['yaw'])
        things = (list(self.places.obstacles.values()) + [(o[0], o[1], 0.) for o in self.others]
                  + (list(self.known_walls) if self.known_walls else list(getattr(self.places, 'walls', {}).values())) + self._others_now() + self._delivered_now())
        things = [q for q in things if self.picked is None or math.hypot(q[0] - self.picked[0], q[1] - self.picked[1]) > .15]
        for back in (LANE_CLEAR_M - dist, .8, .6, .4):
            pulses = int(min(max(back, 0.), 1.2) / unit)
            if pulses < 10:
                continue
            xy = [p['x'] - pulses * unit * c, p['y'] - pulses * unit * s_]
            if path_gap((p['x'], p['y']), xy, things, start_skip=0.) >= k.CARRY_BODY_M and k.carry_point_clearance(xy, things) >= k.CARRY_SWEEP_M:
                self.lane_backs += 1
                self.phase, self.yield_look = 'door_yield', 'at_door_1'
                self.far_stops = len(FAR_STOPS_M)
                self.steps.append({'decision': 'door_lane_back_off', 'try': self.lane_backs, 'blockers': sorted(blockers), 'from_door_m': round(dist, 2),
                                   'pulses': pulses, 'view_xy': xy})
                self._extend('back:%dp,pause:%.1f' % (pulses, YIELD_WAIT_S))
                return True
        self.steps.append({'decision': 'door_lane_no_room', 'blockers': sorted(blockers), 'from_door_m': round(dist, 2)})
        return False

    # -- --door-token (harness/door_token_v1.py) ---------------------------------------------------------------------------------------------

    def _token_wait(self, kind, look='at_door_1'):
        """The robot waits at the door (`kind`, one of door_token_v1.WAIT_EVENTS) and tells the arbiter. -> 'retreat' (the arbiter sent it to a parking point outside the door band: a retreat is under way
        or being planned, the caller returns), 'budget' (it is the passer: this wait is not charged to its tries) or None (go on as before)."""
        try:
            action = self.door_token.wait(kind, holding=self.held_kind is not None)
            if action != 'retreat':
                return action
            self.token_look, self.token_attempts = look, 0
            return 'retreat' if self._token_try_retreat() else None
        except Exception as exc:          # a bug here must not end a 3 hour run: the robot goes on as without the switch, the error stays in the record
            self._token_failed(exc)
            return None

    def _token_failed(self, exc):
        self.steps.append({'decision': 'door_token_error', 'error': repr(exc)})
        self.door_token, self.token_nav = None, None

    def _token_try_retreat(self):
        """Plan the retreat from the measured pose (the pose and the robots as measured now; boxes: the listed ones and the dropped-box ledger, and with --retreat-zone-clear also the ledger's delivered boxes and all sign zone rectangles). True: a RetreatNav is started or a new try is planned
        (pause rows); False: no way after TOKEN_RETREAT_TRIES tries, the robot waits as without the switch."""
        PA = _place_module()
        measured = self.pose_source() if self.pose_source is not None else None
        pose = dict(measured) if measured is not None else dict(self.pose)
        door = (self.door['x'], self.door['y'])
        walls = [(w[0], w[1]) for w in self.known_walls]
        if self.retreat_zone_clear:
            signs = list(self.retreat_signs_source() or ()) if self.retreat_signs_source is not None else []
            zone_rects = list(self.retreat_zones_source() or ()) if self.retreat_zones_source is not None else []
            boxes_fn = lambda: ([(o[0], o[1]) for o in self.others]
                                + ([tuple(b[:2]) for b in (self.dropped_source() or ())] if self.dropped_source is not None else [])
                                + ([tuple(b[:2]) for b in (self.delivered_source() or ())] if self.delivered_source is not None else []))
            boxes = boxes_fn()
        else:
            signs, zone_rects = [], ()
            boxes = [(o[0], o[1]) for o in self.others] + ([tuple(b[:2]) for b in (self.dropped_source() or ())] if self.dropped_source is not None else [])
            boxes_fn = lambda: boxes
        robots = [tuple(r[:2]) for r in (self.others_source() or [])] if self.others_source is not None else []
        extra = ({'zone_rects': zone_rects, 'allow_exit': True} if self.retreat_zone_clear else {})
        plan, back_m, leg_m = None, None, None
        for back_m, leg_m in ((PA.RETREAT_BACK_M, PA.RETREAT_LEG_ROBOT_M), (0., PA.RETREAT_LEG_ROBOT_M), (0., TOKEN_LEG_ROBOT_M)):
            plan = PA.choose_retreat(pose, signs, door, walls, robots, boxes, back_m=back_m, need_signs=False, leg_robot_m=leg_m, **extra)
            if plan['ok']:
                break
        if plan['ok']:
            self.token_nav = PA.RetreatNav(self.kit, pose, signs, door, walls, pose_source=self.pose_source, others_source=self.others_source, boxes_source=boxes_fn,
                                           back_m=back_m, need_signs=False, leg_robot_m=leg_m, **extra, **({'arrival_check': True} if self.arrival_check else {}))
            self.steps.append({'decision': 'door_token_retreat', 'try': self.token_attempts + 1, 'holding': self.held_kind is not None, 'plan': plan})
            self.door_token.retreat_started(plan)
            return True
        self.token_attempts += 1
        if self.token_attempts >= TOKEN_RETREAT_TRIES:
            self.steps.append({'decision': 'door_token_no_retreat', 'why': plan['why'], 'attempts': self.token_attempts})
            self.door_token.retreat_failed(plan['why'], self.token_attempts)
            return False
        self.steps.append({'decision': 'door_token_retreat_wait', 'why': plan['why'], 'try': self.token_attempts})
        self.phase = 'token_retry'
        self._extend('pause:%.1f' % TOKEN_RETRY_S)
        return True

    def _token_retry_step(self):
        if not self._token_try_retreat():
            return self._token_resume()

    def _token_step(self, jpeg, posture):
        """One tick of the retreat. The arm stays where this carry holds it (the retreat's own rows are planned for an empty, lowered arm)."""
        row = self.token_nav.step(jpeg, posture)
        if row is not None:
            return row[0], row[1], (self.arm[-1] if self.arm else 0.)
        nav, self.token_nav = self.token_nav, None
        outcome = nav.outcome
        self.steps.append({'decision': 'door_token_retreat_end', 'outcome': outcome, 'rows': nav.i})
        measured = self.pose_source() if self.pose_source is not None else None
        if measured is not None:
            self.pose = dict(measured)
        if outcome in ('no_retreat', 'retreat_blocked'):
            self.token_attempts += 1
            if self.token_attempts < TOKEN_RETREAT_TRIES:
                self.phase = 'token_retry'
                self._extend('pause:%.1f' % TOKEN_RETRY_S)
            else:
                self.door_token.retreat_failed(outcome, self.token_attempts)
                self._token_resume()
        else:
            self.door_token.retreat_ended(outcome)
            self.phase = 'token_hold'
            self._extend('pause:%.1f' % YIELD_WAIT_S)
        return self.step(jpeg, posture)

    def _token_hold_step(self):
        """At the parking point: wait while the arbiter has the robot in the order of the active token; then go on with the approach from here."""
        if self.door_token.holds():
            self.steps.append({'decision': 'door_token_hold'})
            return self._extend('pause:%.1f' % YIELD_WAIT_S)
        return self._token_resume()

    def _token_resume(self):
        measured = self.pose_source() if self.pose_source is not None else None
        if self.retreat_zone_clear and measured is not None:
            self.pose = dict(measured)
        self.steps.append({'decision': 'door_token_resume', 'pose': None if measured is None else {k_: round(v_, 3) for k_, v_ in measured.items()}})
        self.far_stops = 0
        return self._approach(look=self.token_look)

    def _pass(self, reach):
        """Drive through: reach metres to the door line, then as far beyond as is free (at most the usual)."""
        k = self.kit
        free = self._beyond_door(reach) if self.pass_lane_clear else self._beyond_door()
        beyond = k.CARRY_PASS_BEYOND_M if free is None else min(k.CARRY_PASS_BEYOND_M, free)
        if beyond < BEYOND_MIN_M and getattr(self, 'beyond_robot', False) and self._yield_door_lane():
            return
        if beyond < BEYOND_MIN_M and getattr(self, 'beyond_robot', False) and getattr(self, 'door_waits', 0) < self._door_wait_tries():
            # the robot beyond the door is moving on: wait and look again
            self.door_waits = getattr(self, 'door_waits', 0) + 1
            self.pass_reach, self.phase = reach, 'pass_wait'
            self.steps.append({'decision': 'robot_beyond_door_wait', 'try': self.door_waits, 'free_beyond_m': free})
            if self.door_token is not None:
                action = self._token_wait('robot_beyond_door_wait')       # --door-token (the robot stands at its stopping point; after a retreat it goes on from the approach)
                if action == 'retreat':
                    return
                if action == 'budget':
                    self.door_waits -= 1
            return self._extend('pause:%.1f' % DOOR_WAIT_S)
        if beyond < BEYOND_MIN_M:
            self.steps.append({'decision': 'something_stands_beyond_the_door', 'free_beyond_m': free, 'tall_thing': self.tall_seen})
            return self._stop('something_stands_beyond_the_door')
        if free is not None:
            self.steps.append({'decision': 'pass_shortened', 'free_beyond_m': free, 'beyond_m': beyond})
        self.phase, self.pass_beyond_m = 'pass', beyond
        return self._extend('fwd:%.3f' % (reach + beyond))

    def _back_out(self, obstacles):
        """Turning on the spot swings the held box through a circle of about 0.23 m. Standing closer than that to a
        wall or a thing, back straight out first (one run turned 0.11 m in front of a wall and the box scraped it).
        Only when backing really opens the gap to CARRY_SWEEP_M, and never through something remembered.
        Returns (pose after backing, pulses)."""
        k, start = self.kit, dict(self.pose)
        near = lambda x, y: min([math.hypot(x - q[0], y - q[1]) for q in obstacles] or [9.])
        if near(start['x'], start['y']) >= k.CARRY_SWEEP_M:
            return start, 0
        unit = k.CARRY_UNIT['back']
        c, s = math.cos(start['yaw']), math.sin(start['yaw'])
        last = near(start['x'], start['y'])
        for n in range(1, int(round(k.CARRY_BACK_MAX_M / unit)) + 1):
            gap = near(start['x'] - n * unit * c, start['y'] - n * unit * s)
            if gap < last - 1e-6 and gap < k.CARRY_SWEEP_M:
                return start, 0             # backing closes in on something before the swing is free
            if gap >= k.CARRY_SWEEP_M:
                start['x'], start['y'] = start['x'] - n * unit * c, start['y'] - n * unit * s
                return start, n
            last = gap
        return start, 0                     # backing does not open the gap: stay

    def _go(self, target, obstacles, decision, look, extra=None):
        """Drive to target around the remembered things, face the door, look. False when no clear way exists."""
        k, door = self.kit, self.door
        start, n_back = self._back_out(obstacles)
        strict = self._delivered_now() if (self.retreat_zone_clear and self.delivered_source is not None) else ()
        waypoints, clear = k.carry_route([start['x'], start['y']], target, obstacles, **({'strict_obstacles': strict} if strict else {}))
        if not clear:
            return False
        spec = ('back:%dp,' % n_back if n_back else '') + k.carry_legs_spec(start, waypoints + [list(target)], face=[door['x'], door['y']])
        self.steps.append(dict(extra or {}, decision=decision, stop_point=list(target), waypoints=waypoints,
                               obstacle_points=len(obstacles), backed_out_pulses=n_back, spec=spec))
        prefix = '' if self.arm and self.arm[-1] == 1. else 'arm:far,'
        self._extend(prefix + spec + ',pause:%.1f' % k.CARRY_LOOK_S, looks=[(-1, look, True)])
        return True

    def _door_normal(self):
        """Unit normal of the door line, pointing to the side where the robot started this carry."""
        door = self.door
        tx, ty = door['right'][0] - door['left'][0], door['right'][1] - door['left'][1]
        n = math.hypot(tx, ty)
        nx, ny = -ty / n, tx / n
        if nx * (self.start[0] - door['x']) + ny * (self.start[1] - door['y']) < 0:
            nx, ny = -nx, -ny
        return nx, ny

    def _yield_to_door_user(self):
        """--multi-carry: True (and one 2 s pause is planned by the caller) while another robot has the right of way at the door and this robot
        is still outside the zone of the door (see door_right_of_way). Never once the robot is in the zone, never without the source."""
        if self.right_of_way_source is None or self.yield_tries >= YIELD_TRIES:
            return False
        if self.door_token is not None and self.door_token.is_passer():
            return False                      # --door-token: the passer of the active token goes before the robots the right-of-way rule would put first
        door = self.door
        if math.hypot(self.pose['x'] - door['x'], self.pose['y'] - door['y']) <= DOOR_ZONE_M + .1:
            return False
        who = self.right_of_way_source()
        if who is None:
            return False
        my_id, others = who
        if not door_right_of_way(my_id, (self.pose['x'], self.pose['y']), (door['x'], door['y']), self._door_normal(), others,
                                 band_m=DOOR_BAND_LANE_M if self.door_lane_fix else DOOR_BAND_M):
            return False
        self.yield_tries += 1
        self.steps.append({'decision': 'yield_to_robot_at_the_door', 'try': self.yield_tries})
        return True

    def _approach(self, look='at_door_1'):
        """Toward the door in two stages: first to look stops 1.9 m and 1.25 m from it (close enough for the close-range rule and
        for a good look at what stands in front of it), then to a stopping point on the door axis."""
        if self._yield_to_door_user():
            self.phase, self.yield_look = 'door_yield', look
            if self.door_token is not None:
                action = self._token_wait('yield_to_robot_at_the_door', look)
                if action == 'retreat':
                    return
                if action == 'budget':
                    self.yield_tries -= 1
            return self._extend('pause:%.1f' % YIELD_WAIT_S)
        door = self.door
        nx, ny, obstacles = self._door_side()
        dist = math.hypot(self.pose['x'] - door['x'], self.pose['y'] - door['y'])
        radius = next((r for r in FAR_STOPS_M[self.far_stops:] if dist > r + .3), None)
        if radius is not None:
            self.far_stops = FAR_STOPS_M.index(radius) + 1
            # stop short on the line toward the door; if that spot or the way to it is taken, try beside it
            base = math.atan2(self.pose['y'] - door['y'], self.pose['x'] - door['x'])
            for swing in (0., .35, -.35, .7, -.7):
                target = [door['x'] + radius * math.cos(base + swing), door['y'] + radius * math.sin(base + swing)]
                if (target[0] - door['x']) * nx + (target[1] - door['y']) * ny < .5:
                    continue
                if self.kit.carry_point_clearance(target, obstacles) < STOP_CLEAR_M:
                    continue
                self.phase = 'approach_far'
                if self._go(target, obstacles, 'approach_far', 'far_stop_%d' % self.far_stops):
                    return
            self.steps.append({'decision': 'no_clear_far_stop'})
        # stopping point on the door axis: both jambs must stay in view (not closer than 0.75 m), the spot and the
        # straight way through the door must be clear of what is remembered
        tried = []

        def nearest(point):
            q = min(obstacles, key=lambda o: math.hypot(o[0] - point[0], o[1] - point[1]), default=None)
            if q is None:
                return None
            # in door coordinates: metres in front of the door line, metres along it from the centre
            return {'gap_m': round(math.hypot(q[0] - point[0], q[1] - point[1]), 3),
                    'front_m': round((q[0] - door['x']) * nx + (q[1] - door['y']) * ny, 3),
                    'along_m': round(-(q[0] - door['x']) * ny + (q[1] - door['y']) * nx, 3)}
        for standoff, look_again in STANDOFFS_M:
            if not look_again and not self.seen_close:
                tried.append({'standoff_m': standoff, 'why': 'door not seen from close by'})
                continue   # driving through without another look needs a door seen with the close-range rule
            target = [door['x'] + standoff * nx, door['y'] + standoff * ny]
            if self.kit.carry_point_clearance(target, obstacles) < STOP_CLEAR_M:
                tried.append({'standoff_m': standoff, 'why': 'stopping point taken', 'nearest': nearest(target)})
                continue
            # the straight way from that point through the door, with the robot's half width plus a margin
            detour, straight = self.kit.carry_route(target, [door['x'], door['y']], obstacles, clearance=CORRIDOR_CLEAR_M)
            if detour or not straight:
                in_way = [q for q in obstacles if 0. < (q[0] - door['x']) * nx + (q[1] - door['y']) * ny < standoff
                          and abs(-(q[0] - door['x']) * ny + (q[1] - door['y']) * nx) < CORRIDOR_CLEAR_M]
                tried.append({'standoff_m': standoff, 'why': 'straight way through the door not clear', 'points_in_way': len(in_way),
                              'first': None if not in_way else {'front_m': round((in_way[0][0] - door['x']) * nx + (in_way[0][1] - door['y']) * ny, 3),
                                                               'along_m': round(-(in_way[0][0] - door['x']) * ny + (in_way[0][1] - door['y']) * nx, 3)}})
                continue
            self.phase = 'approach' if look_again else 'approach_blind'
            self.blind_m = standoff
            if self._go(target, obstacles, self.phase, look, {'standoff_m': standoff, 'look_again': look_again}):
                return
            tried.append({'standoff_m': standoff, 'why': 'no clear way to the stopping point'})
        self.steps.append({'decision': 'no_clear_stopping_point', 'door_width_m': door.get('width_m'), 'tried': tried})
        # another robot (measured now) at the door: it is passing, so wait and try again instead of giving up
        # (LLM T1 C01: r2 looked while r1 went through the door; r1's points filled the way and r2 set its box down)
        robots_at_door = [q for q in self._others_now() if math.hypot(q[0] - door['x'], q[1] - door['y']) < DOOR_BUSY_M]
        if robots_at_door and getattr(self, 'door_waits', 0) < self._door_wait_tries():
            self.door_waits = getattr(self, 'door_waits', 0) + 1
            self.door_wait_look = look
            self.phase = 'door_wait'
            self.steps.append({'decision': 'door_busy_wait', 'try': self.door_waits})
            if self.door_token is not None:
                action = self._token_wait('door_busy_wait', look)
                if action == 'retreat':
                    return
                if action == 'budget':
                    self.door_waits -= 1
            return self._extend('pause:%.1f' % DOOR_WAIT_S)
        if self.robot_points_fix and not self.camera_points_ignored and self.known_walls and self.others_source is not None:
            # --robot-points-fix: with the walls known and the other robots measured now, what the camera remembered on the floor is all that is left to rule the way out, and
            # a point stays in that memory for good whatever stood there (the look that put it there may be minutes old). Plan once more without those points (the listed
            # boxes, the walls and the robots as measured now still count) instead of setting the box down here.
            self.camera_points_ignored = True
            self.steps.append({'decision': 'retry_without_camera_points', 'points': len(self.places.obstacles)})
            return self._approach(look=look)
        if self.dropped_ledger_fix and not self.dropped_points_ignored and self.dropped_source is not None:
            # --dropped-ledger-fix: a dropped-box ledger entry must never by itself make a robot give up at the door (P2-PILOT-5 L-star shared & P-local).
            # Retry the approach once ignoring ledger points on this side of the door, just as --robot-points-fix ignores stale camera points.
            dropped_side = [q for q in self._dropped_now()
                            if (q[0] - door['x']) * nx + (q[1] - door['y']) * ny > .10
                            and (self.picked is None or math.hypot(q[0] - self.picked[0], q[1] - self.picked[1]) > .15)]
            if dropped_side:
                self.dropped_points_ignored = True
                self.steps.append({'decision': 'retry_without_dropped_ledger', 'points': len(dropped_side)})
                return self._approach(look=look)
        self._stop('no_clear_way_to_door')

    def _see_boxes(self, jpeg, posture, pose):
        """--place-aside: the boxes of both colours that the own camera sees on the floor in a frame of the close look of the sign (the held-check finder: place_memory box_on_floor), list frame."""
        try:
            c, s = math.cos(pose['yaw']), math.sin(pose['yaw'])
            for kind in ('red', 'cyan'):
                for bx, by in self.places.box_on_floor(jpeg, posture, kind):
                    self.seen_boxes.append((pose['x'] + c * bx - s * by, pose['y'] + s * bx + c * by))
        except Exception:
            pass

    def _aside_target(self, zone):
        """--place-aside: the place for the box at this sign. The team ledger (self.place_aside_source) lists the boxes that already lie at the sign; the box goes to the nearest
        place along the wall that is harness/place_aside_v1.SLOT_GAP_M from all of them (the sign's own set-down point when none is near). Needs the wall faces of the arena
        (places.known_wall_segments): without them the point is left as it is. -> {'target': (x, y), 'info': record} """
        point = (zone['x'], zone['y'])
        try:
            PLACE = _place_module()
            axes = PLACE.wall_axes(point, getattr(self.places, 'known_wall_segments', None))
            boxes = [tuple(b) for b in (self.place_aside_source() or [])]
            extra = PLACE.camera_extra_boxes(self.seen_boxes, point, boxes)       # boxes the own camera saw at the sign that the ledger does not list
            if axes is None:
                return {'target': point, 'info': {'skipped': 'no_wall_face_near_the_point', 'boxes': len(boxes)}}
            res = PLACE.choose_slot(point, axes[0], axes[1], boxes + extra, approach_from=(self.pose['x'], self.pose['y']))
            return {'target': res['target'], 'info': dict(res, point=[round(point[0], 3), round(point[1], 3)], ledger_boxes=[[round(b[0], 3), round(b[1], 3)] for b in boxes],
                                                          camera_frames=len(self.seen_boxes), camera_extra=[[round(b[0], 3), round(b[1], 3)] for b in extra])}
        except Exception as exc:       # a bug here must not end a 3 hour run: the box goes to the point as without the switch, the error stays in the record
            return {'target': point, 'info': {'error': repr(exc)}}

    def _held_back_m(self):
        """How far the held check backs off: HELD_BACK_M, or less when a known wall stands behind the robot (within the body width,
        along its reverse heading) closer than that. Only with the arena known (known_walls); otherwise unchanged."""
        if not self.known_walls:
            return HELD_BACK_M
        p = self.pose_source() if self.pose_source is not None else None
        p = p if p is not None else self.pose
        c, s = math.cos(p['yaw']), math.sin(p['yaw'])
        free = None
        for q in self.known_walls:
            dx, dy = q[0] - p['x'], q[1] - p['y']
            behind, side = -(dx * c + dy * s), -dx * s + dy * c
            if behind > 0. and abs(side) < HELD_BACK_HALF_M and (free is None or behind < free):
                free = behind
        if free is None:
            return HELD_BACK_M
        return max(0., min(HELD_BACK_M, free - HELD_WALL_HALF_M - HELD_REAR_M - HELD_WALL_MARGIN_M))

    def _in_dest_room(self):
        """--zone-search-fix: True when self.pose lies inside the destination room polygon (or already_in_dest_room when no polygon was given)."""
        if self.dest_room_corners:
            return _point_in_poly((self.pose['x'], self.pose['y']), self.dest_room_corners)
        return bool(self.already_in_dest_room)

    def _sidestep_look(self):
        """The destination was not seen from the door, not even after the second look inside: move sideways and look again (see
        plan_sidestep). True when rows were added (the phase stays 'scan', the looks are 'zone_scan', so what was seen adds up with
        the earlier looks); False when this carry may not or cannot do it, and the carry ends as before. Needs the measured pose and
        the measured other robots (ceiling cameras) and the known walls and door."""
        tries = getattr(self, 'sidesteps', 0)
        limit = ZONE_SEARCH_TRIES if self.zone_search_fix else SIDESTEP_TRIES
        if (tries >= limit or not self.colour or self.pose_source is None or self.others_source is None
                or not self.known_walls or self.known_door is None):
            return False
        robots = self.others_source()
        if robots is None:
            return False
        pose = self.pose_source() or dict(self.pose)     # a stale ceiling reading: the pose of the start of this tick (measured)
        eyes = []
        look_slice = self.looks[self.zone_scan_look_start:] if self.zone_search_fix else self.looks
        for look in look_slice:
            if look['phase'] == 'zone_scan' and all(math.hypot(look['pose']['x'] - e[0], look['pose']['y'] - e[1]) > .15 for e in eyes):
                eyes.append((look['pose']['x'], look['pose']['y']))
        if not eyes:
            return False
        robots_xy = [tuple(r[:2]) for r in robots]
        door_xy = (self.known_door['x'], self.known_door['y'])
        choice, facts = plan_sidestep(pose, eyes, self.known_walls, robots_xy, door=door_xy)
        if choice is not None and self.zone_search_fix and self.dest_room_corners and not _point_in_poly(choice['target'], self.dest_room_corners):
            choice = None
        if choice is None and self.zone_search_fix:
            vchoice, vfacts = plan_zone_viewpoint(pose, eyes, self.known_walls, robots_xy, door=door_xy,
                                                  room_poly=self.dest_room_corners, delivered=self._delivered_now(),
                                                  dropped=self._dropped_now(), kit=self.kit)
            if vchoice is not None:
                self.sidesteps = tries + 1
                legs = self.kit.carry_legs_spec(pose, vchoice['waypoints'] + [vchoice['target']])
                self.pose = dict(pose)
                self.steps.append({'decision': 'zone_not_seen_viewpoint', 'try': self.sidesteps, 'choice': vchoice,
                                   'facts': vfacts, 'spec': legs})
                self._extend(legs + ',' + ','.join(['right:30,pause:0.8'] * 12), looks=[(n, 'zone_scan', False) for n in range(12)])
                return True
            self.steps.append({'decision': 'zone_not_seen_no_viewpoint', 'try': tries + 1, 'sidestep_hidden': facts['hidden_points'],
                               'viewpoint_facts': vfacts})
            return False
        if choice is None:
            self.steps.append({'decision': 'zone_not_seen_no_sidestep', 'try': tries + 1, 'hidden_points': facts['hidden_points'],
                               'groups': facts['groups'], 'candidates': facts['candidates']})
            return False
        self.sidesteps = tries + 1
        legs = self.kit.carry_legs_spec(pose, [choice['target']])
        self.pose = dict(pose)
        self.steps.append({'decision': 'zone_not_seen_sidestep', 'try': self.sidesteps, 'choice': choice, 'hidden_points': facts['hidden_points'],
                           'groups': facts['groups'], 'candidates': facts['candidates'], 'spec': legs})
        self._extend(legs + ',' + ','.join(['right:30,pause:0.8'] * 12), looks=[(n, 'zone_scan', False) for n in range(12)])
        return True

    def _retry_zone_look(self):
        """Back away with the gripper closed, then aim the sweep at the last hint. Only the new view can confirm it.
        --zone-approach-fix: NEVER back away from a sign that was already seen; move laterally or closer toward it instead,
        ignoring camera or dropped-ledger points once if blocked. --zone-fail-decide: return to a planner decision instead of ending."""
        reason = 'retry_limit'
        if self.zone_approach_fix:
            hint = self.zone_seen.get('from_door')
            if self.zone_retries < ZONE_RELOOK_TRIES and hint is not None:
                k, p = self.kit, self.pose
                start = (p['x'], p['y'])
                self.zone_close_poses.append(start)
                walls = [(q[0], q[1]) for q in self.known_walls] if self.known_walls else []
                robots_xy = [tuple(r[:2]) for r in (self.others_source() or [])] if self.others_source is not None else []
                delivered = [tuple(b[:2]) for b in (self.place_aside_source() or [])] if self.place_aside_source is not None else []
                delivered = delivered + [tuple(b[:2]) for b in self._delivered_now() if all(math.hypot(b[0] - d[0], b[1] - d[1]) > .05 for d in delivered)]

                def _obs_for_retry():
                    cam = [] if self.zone_camera_ignored else [(q[0], q[1]) for q in self.places.obstacles.values()]
                    drp = [] if self.zone_ledger_ignored else [(q[0], q[1]) for q in self._dropped_now()]
                    oth = [(q[0], q[1]) for q in self._others_now()]
                    return cam + drp + oth

                cand = plan_zone_standoffs(start, [hint['x'], hint['y']], self._zone_stop_m(), _obs_for_retry(), walls, robots_xy, delivered, k,
                                           avoid_poses=self.zone_close_poses, is_setdown=False, room_poly=self.dest_room_corners)
                if cand is None and not self.zone_camera_ignored and self.places.obstacles:
                    self.zone_camera_ignored = True
                    self.steps.append({'decision': 'zone_retry_without_camera_points', 'points': len(self.places.obstacles)})
                    cand = plan_zone_standoffs(start, [hint['x'], hint['y']], self._zone_stop_m(), _obs_for_retry(), walls, robots_xy, delivered, k,
                                               avoid_poses=self.zone_close_poses, is_setdown=False, room_poly=self.dest_room_corners)
                if cand is None and not self.zone_ledger_ignored and self._dropped_now():
                    dropped_pts = self._dropped_now()
                    self.zone_ledger_ignored = True
                    self.steps.append({'decision': 'zone_retry_without_dropped_ledger', 'points': len(dropped_pts)})
                    cand = plan_zone_standoffs(start, [hint['x'], hint['y']], self._zone_stop_m(), _obs_for_retry(), walls, robots_xy, delivered, k,
                                               avoid_poses=self.zone_close_poses, is_setdown=False, room_poly=self.dest_room_corners)
                self.zone_retries += 1
                self.close_look = 'zone_close_%d' % self.zone_retries
                if cand is not None:
                    d_before = math.hypot(start[0] - hint['x'], start[1] - hint['y'])
                    d_after = math.hypot(cand['target'][0] - hint['x'], cand['target'][1] - hint['y'])
                    legs = k.carry_legs_spec(p, cand['waypoints'] + [cand['target']], face=[hint['x'], hint['y']])
                    spec = '%s,pause:%.1f,%s' % (legs, k.CARRY_LOOK_S, ZONE_CLOSE_SWEEP)
                    self.steps.append({'decision': 'reobserve_zone_toward', 'try': self.zone_retries, 'view_xy': cand['target'],
                                       'waypoints': cand['waypoints'], 'dist_before_m': round(d_before, 3), 'dist_after_m': round(d_after, 3),
                                       'los_clear': cand['los_clear'], 'spec': legs})
                    return self._extend(spec, looks=[(n, self.close_look, True) for n in range(5)])
                # No reachable move without backing away: wait in place and sweep again toward the hint (never back away).
                aim = k.carry_legs_spec(p, [], face=[hint['x'], hint['y']])
                spec = 'pause:2.0,%s,pause:%.1f,%s' % (aim, k.CARRY_LOOK_S, ZONE_CLOSE_SWEEP)
                self.steps.append({'decision': 'reobserve_zone_wait', 'try': self.zone_retries, 'view_xy': [round(p['x'], 3), round(p['y'], 3)]})
                return self._extend(spec, looks=[(n, self.close_look, True) for n in range(1, 6)])
        elif self.zone_retries < ZONE_RELOOK_TRIES:
            k, p = self.kit, self.pose
            unit = k.CARRY_UNIT['back']
            pulses = int(min(ZONE_RELOOK_BACK_M, self._held_back_m()) / unit)
            view = dict(p, x=p['x'] - pulses * unit * math.cos(p['yaw']),
                        y=p['y'] - pulses * unit * math.sin(p['yaw']))
            obstacles = self._around()
            xy = [view['x'], view['y']]
            if (pulses and path_gap((p['x'], p['y']), xy, obstacles, start_skip=0.) >= k.CARRY_BODY_M
                    and k.carry_point_clearance(xy, obstacles) >= k.CARRY_SWEEP_M):
                self.zone_retries += 1
                self.close_look = 'zone_close_%d' % self.zone_retries
                hint = self.zone_seen['from_door']
                aim = k.carry_legs_spec(view, [], face=[hint['x'], hint['y']])
                spec = 'back:%dp,%s,pause:%.1f,%s' % (pulses, aim, k.CARRY_LOOK_S, ZONE_CLOSE_SWEEP)
                self.steps.append({'decision': 'back_off_and_reobserve_zone', 'try': self.zone_retries, 'view_xy': xy})
                return self._extend(spec, looks=[(n, self.close_look, True) for n in range(5)])
            reason = 'backoff_blocked'
        if self.zone_fail_decide:
            if self.zone_fail_retries < ZONE_FAIL_DECIDE_MAX:
                self.zone_fail_retries += 1
                self.zone_fail_reason = 'zone_unconfirmed'
                self.steps.append({'decision': 'zone_unconfirmed_decide', 'reason': reason, 'retries': self.zone_retries, 'asked': self.zone_fail_retries})
                self.phase, self.miss_answer = 'zone_miss', None
                return
            self.steps.append({'decision': 'zone_unconfirmed_put_down', 'reason': reason, 'retries': self.zone_retries, 'fail_retries': self.zone_fail_retries})
            self.zone_fail_reason = None
            return self._stop_not_arrived()
        self.steps.append({'decision': 'zone_unconfirmed', 'reason': reason, 'retries': self.zone_retries})
        self.phase, self.outcome, self.finished = 'done', 'zone_unconfirmed', True

    # -- arrival check (--arrival-check) ----------------------------------------------------------------
    def _measured_pose(self):
        """The measured own pose (ceiling cameras, list frame) now, or None (no source, or the last reading is stale)."""
        measured = self.pose_source() if self.pose_source is not None else None
        return None if measured is None else dict(measured)

    def _backout_spec(self, pose, front):
        """Rows that back a robot which stopped short of the door out to BACKOUT_FRONT_M from the door line, along its own heading: ('back:Np,pause:0.5,', facts) or ('', facts). Nothing when the centre is
        within BACKOUT_MIN_FRONT_M of the line (door frame: no move in the 0.305 m passage), when the robot does not face the door, or when what is remembered behind it leaves no room. The box set down
        afterwards lies SETDOWN_AHEAD_M in front of the robot: S19 r3 stood 0.25 m short of the door line, its box would have lain in the opening."""
        k = self.kit
        nx, ny = self._door_normal()
        facts = {'front_m': round(front, 3)}
        if front < BACKOUT_MIN_FRONT_M:
            return '', dict(facts, backout='in_door_frame')
        gain = -(math.cos(pose['yaw']) * nx + math.sin(pose['yaw']) * ny)       # metres from the door line gained per metre backed
        if gain < .5:
            return '', dict(facts, backout='not_facing_the_door', gain=round(gain, 3))
        if BACKOUT_FRONT_M - front < .05:
            return '', dict(facts, backout='far_enough')
        unit = k.CARRY_UNIT['back']
        things = self._around()
        for dist in (min((BACKOUT_FRONT_M - front) / gain, BACKOUT_MAX_M), .30, .20):
            n = int(max(dist, 0.) / unit)
            if n < 5:
                break
            xy = [pose['x'] - n * unit * math.cos(pose['yaw']), pose['y'] - n * unit * math.sin(pose['yaw'])]
            if path_gap((pose['x'], pose['y']), xy, things, start_skip=0.) >= k.CARRY_BODY_M and k.carry_point_clearance(xy, things) >= k.CARRY_SWEEP_M:
                return 'back:%dp,pause:0.5,' % n, dict(facts, backout='back', pulses=n, to=[round(xy[0], 3), round(xy[1], 3)])
        return '', dict(facts, backout='no_room_behind')

    def _zone_plan(self, dest, stop_m=None):
        """The drive to `dest` (the box point / the sign's floor point, list frame) from the own pose, ending stop_m short of it (SETDOWN_AHEAD_M without stop_m) facing it: the runner's straight carry_to_plan, which sees no
        obstacle. --zone-route-obstacles: when the straight way passes within the clearance of a box of the dropped-box ledger (self.dropped_source: also the boxes a carry set down short of its zone) or of a robot the ceiling
        cameras measure now (self.others_source), one waypoint beside it (carry_route, as every drive before the door); the last leg points at `dest` again. A detour that would come near a known wall, or no way around:
        the straight plan, recorded. --zone-approach-fix: never back away from an already-seen sign, try alternative approach directions / closer stand-off points with clear LOS, and ignore dropped-ledger points once if blocked. -> the plan dict (the callers read ['spec'])."""
        k = self.kit
        start = (self.pose['x'], self.pose['y'])
        eff_stop = stop_m
        if self.zone_approach_fix and stop_m is not None:
            d_start = math.hypot(dest[0] - start[0], dest[1] - start[1])
            if d_start < stop_m:
                eff_stop = d_start   # never plan 'back:...' away from a sign that was already seen
        straight = k.carry_to_plan(self.pose, dest, [], stop_m=eff_stop)
        if not self.zone_route_avoid:
            return straight
        dropped = [] if (self.zone_approach_fix and self.zone_ledger_ignored) else self._dropped_now()
        points = [(q[0], q[1]) for q in dropped + self._others_now()]
        if not points:
            return straight
        clearance = getattr(k, 'CARRY_ROUTE_CLEAR_M', ZONE_ROUTE_CLEAR_M)
        way, clear = k.carry_route(start, tuple(dest), points, clearance)
        if clear and not way:
            return straight                                  # nothing stands within the clearance of the straight way
        stop = getattr(k, 'CARRY_SETDOWN_M', SETDOWN_AHEAD_M) if eff_stop is None else eff_stop
        walls = [(q[0], q[1]) for q in self.known_walls] if self.known_walls else []
        delivered = [tuple(b[:2]) for b in (self.place_aside_source() or [])] if self.place_aside_source is not None else []      # the boxes already at this sign (the slot was chosen for the straight way)
        robots_xy = [tuple(r[:2]) for r in (self.others_source() or [])] if self.others_source is not None else []
        if clear:
            wp = way[0]
            length = math.hypot(dest[0] - wp[0], dest[1] - wp[1])
            if length > stop + .05:
                end = [dest[0] - stop * (dest[0] - wp[0]) / length, dest[1] - stop * (dest[1] - wp[1]) / length]
                los_ok = (not self.zone_approach_fix or stop_m is None
                          or _segment_clear(end, dest, robots_xy, ZONE_ALT_ROBOT_LOS_M, start_skip=0.10, end_skip=0.10))
                if (los_ok and (not walls or k.carry_point_clearance(wp, walls) >= ZONE_ROUTE_WALL_M) and not [q for q in points if math.hypot(q[0] - end[0], q[1] - end[1]) < clearance]
                        and path_gap(start, wp, delivered, start_skip=0.) >= clearance and path_gap(wp, end, delivered, start_skip=0.) >= clearance):
                    spec = k.carry_legs_spec(self.pose, [wp, end])
                    self.steps.append({'decision': 'zone_route_around', 'waypoint': [round(wp[0], 3), round(wp[1], 3)], 'stop_point': [round(end[0], 3), round(end[1], 3)], 'obstacle_points': len(points), 'spec': spec})
                    return {'spec': spec, 'turn_point': list(start), 'turn_clearance_m': None, 'turn_clear': True, 'path_near_listed': [], 'path_clear': True}
        if self.zone_approach_fix:
            alt = plan_zone_standoffs(start, dest, eff_stop, points, walls, robots_xy, delivered, k,
                                      is_setdown=(stop_m is None), room_poly=self.dest_room_corners)
            if alt is not None:
                spec = k.carry_legs_spec(self.pose, alt['waypoints'] + [alt['target']], face=dest)
                self.steps.append({'decision': 'zone_route_alt', 'standoff_m': alt['standoff_m'], 'angle_deg': alt['angle_deg'],
                                   'target': alt['target'], 'waypoints': alt['waypoints'], 'los_clear': alt['los_clear'],
                                   'obstacle_points': len(points), 'spec': spec})
                return {'spec': spec, 'turn_point': list(start), 'turn_clearance_m': None, 'turn_clear': True, 'path_near_listed': [], 'path_clear': True}
            if dropped and not self.zone_ledger_ignored:
                self.zone_ledger_ignored = True
                self.steps.append({'decision': 'zone_route_retry_without_ledger', 'points': len(dropped)})
                return self._zone_plan(dest, stop_m=stop_m)
        self.steps.append({'decision': 'zone_route_no_way', 'obstacle_points': len(points), 'detour': bool(clear)})
        return straight

    def _stop_not_arrived(self, prefix=''):
        """The carry ends here as not_at_zone: arm to the hold posture (the runner's release then sets the box down where the robot stands)."""
        self.phase, self.outcome = 'lower', 'not_at_zone'
        self._extend(prefix + 'arm:hold')

    def _pass_failed(self):
        """--arrival-check, phase 'pass' (the rows of the drive through the door are used up): is the robot centre past the door line by PASS_ARRIVE_FRAC of the planned distance? True when it is not and the
        carry has been ended (not_at_zone, after backing out of the lane when that is safe: _backout_spec). False when it is, or when there is no fresh measured pose (recorded: not verified; the carry goes on as without the switch)."""
        pose = self._measured_pose()
        if pose is None:
            self.steps.append({'decision': 'arrival_check', 'where': 'pass', 'verified': False, 'why': 'no fresh ceiling pose'})
            return False
        nx, ny = self._door_normal()
        door = self.door
        front = (pose['x'] - door['x']) * nx + (pose['y'] - door['y']) * ny      # > 0: still on the side the carry started from
        planned = self.pass_beyond_m if self.pass_beyond_m is not None else self.kit.CARRY_PASS_BEYOND_M
        need = PASS_ARRIVE_FRAC * planned
        ok = -front >= need
        fact = {'decision': 'arrival_check', 'where': 'pass', 'verified': True, 'ok': ok, 'beyond_m': round(-front, 3), 'needed_m': round(need, 3),
                'pose': {k_: round(v_, 3) for k_, v_ in pose.items()}}
        if ok:
            self.steps.append(fact)
            return False
        prefix, back = self._backout_spec(pose, front)
        self.steps.append(dict(fact, **back))
        self._stop_not_arrived(prefix)
        return True

    def _zone_missed(self):
        """--arrival-check, phase 'zone_final' (the rows of the drive to the set-down point are used up): is the box point (SETDOWN_AHEAD_M in front of the measured robot centre) within ZONE_ARRIVE_M of the
        planned set-down point? True when it is not and the carry has been ended (not_at_zone, the box is set down where the robot stands). False when it is, or when nothing can be judged (no fresh pose,
        no planned point; recorded as not verified)."""
        pose = self._measured_pose()
        if pose is None or self.set_down_target is None:
            self.steps.append({'decision': 'arrival_check', 'where': 'zone_final', 'verified': False, 'why': 'no fresh ceiling pose' if pose is None else 'no planned set-down point'})
            return False
        ahead = getattr(self.kit, 'CARRY_SETDOWN_M', SETDOWN_AHEAD_M)
        box = (pose['x'] + ahead * math.cos(pose['yaw']), pose['y'] + ahead * math.sin(pose['yaw']))
        gap = math.hypot(box[0] - self.set_down_target[0], box[1] - self.set_down_target[1])
        ok = gap <= ZONE_ARRIVE_M
        self.steps.append({'decision': 'arrival_check', 'where': 'zone_final', 'verified': True, 'ok': ok, 'gap_m': round(gap, 3), 'allowed_m': ZONE_ARRIVE_M,
                           'pose': {k_: round(v_, 3) for k_, v_ in pose.items()}, 'target': [round(self.set_down_target[0], 3), round(self.set_down_target[1], 3)]})
        if ok:
            return False
        if self.zone_miss_decide and self.zone_misses < ZONE_MISS_MAX:
            self.zone_misses += 1
            self.steps[-1]['asked'] = self.zone_misses       # --zone-miss-decide: the carry goes on holding the box, the planner side decides
            self.phase, self.miss_answer = 'zone_miss', None
            return True
        self._stop_not_arrived()
        return True

    # -- phase machine ---------------------------------------------------------------------------------
    def _next(self):
        k = self.kit
        if self.put_down_requested and self.phase not in ('lower', 'done'):
            return self._stop('put_down')       # asked during the leg through the door: its rows are used up now
        if self.phase in ('token_retry', 'token_hold'):
            try:
                return self._token_retry_step() if self.phase == 'token_retry' else self._token_hold_step()
            except Exception as exc:
                self._token_failed(exc)
                return self._approach(look=self.token_look)
        if self.phase == 'pass_wait':
            return self._pass(self.pass_reach)
        if self.returning and self.phase == 'pass':
            return self._return_exit()           # the way back is over at the door; no zone is looked for in the box room
        if self.returning and self.phase == 'return_exit':
            return self._stop('through_door')
        if self.arrival_check and self.phase == 'pass' and not self.returning and self.colour and self._pass_failed():
            return                              # --arrival-check: not through the door; the carry has been ended (not_at_zone)
        if self.phase == 'door_yield':
            return self._approach(look=getattr(self, 'yield_look', 'at_door_1'))
        if self.phase == 'door_wait':
            self.far_stops = len(FAR_STOPS_M)          # already near the door: go straight for the stopping point
            return self._approach(look=getattr(self, 'door_wait_look', 'at_door_1'))
        if self.phase == 'start' and self.check_held and self.held_result is None:
            self.held_result = 'looking'
            self.phase = 'held_look'
            back = self._held_back_m()
            self.steps.append({'decision': 'held_back_off', 'back_m': round(back, 3), 'full_m': HELD_BACK_M})
            return self._extend('arm:far,%spause:1.0' % ('back:%.2f,' % back if back >= HELD_BACK_SKIP_M else ''), looks=[(0, 'held_look', False)])
        if self.phase == 'held_look' and self.picked is not None and self.pose_source is not None \
                and self.pose_source() is not None and not getattr(self, 'held_turned', False):
            # also look where the box was picked from (measured pose): a missed box is not always straight ahead
            # (team-llm17 T1 X01: both robots missed, the boxes lay off to the side, the check read 'held')
            self.held_turned = True
            q = self.pose_source()
            turn = math.atan2(self.picked[1] - q['y'], self.picked[0] - q['x']) - q['yaw']
            turn = math.degrees(math.atan2(math.sin(turn), math.cos(turn)))
            if abs(turn) > HELD_TURN_MIN_DEG:
                return self._extend('%s:%.1f,pause:1.0' % ('left' if turn > 0 else 'right', abs(turn)), looks=[(0, 'held_look', False)])
        if self.phase == 'held_look':
            near, at_pick = [], []
            for pts, q in self.held_frames:
                near.append(any(HELD_NEAR_X[0] < x < HELD_NEAR_X[1] and abs(y) < HELD_NEAR_Y for x, y in pts))
                if self.picked is not None and self.pose_source is not None:
                    c, s_ = math.cos(q['yaw']), math.sin(q['yaw'])
                    at_pick.append(any(math.hypot(q['x'] + c * x - s_ * y - self.picked[0], q['y'] + s_ * x + c * y - self.picked[1])
                                       < HELD_AT_PICK_M for x, y in pts))
            left = sum(near) * 2 >= max(1, len(near)) or sum(at_pick) >= HELD_AT_PICK_FRAMES
            blind_empty, band = (False, None) if not (self.blind_grasp_check and self.blind_grasp) else blind_grasp_empty(True, self.held_fills)
            self.held_result = 'not_held' if left or blind_empty else 'held'
            self.steps.append({'decision': 'held_check', 'box_left_on_floor': left, 'frames': len(near), 'frames_with_box': sum(near),
                               'frames_box_at_pick_point': sum(at_pick)})
            if self.blind_grasp_check and self.blind_grasp:
                self.steps[-1].update(blind_grasp=True, band_fill=band, band_frames=len(self.held_fills), blind_grasp_empty=blind_empty)
            if self.held_edge_fix:
                self.steps[-1]['edge_excluded_blobs'] = [b for frame in self.held_edge_excluded for b in frame]
                self.steps[-1]['edge_excluded_frames'] = sum(1 for frame in self.held_edge_excluded if frame)
            if left or blind_empty:
                return self._stop('box_not_held')
            self.phase = 'start'
        if self.phase == 'start':
            if self.zone_search_fix and self.colour and not self.returning and self._in_dest_room():
                # --zone-search-fix: already in the destination room (e.g. re-grasped a box dropped there, RUN-07 S12 r3):
                # stay in the destination room and scan for the sign instead of crossing back through the door into the box room.
                self.steps.append({'decision': 'already_in_dest_room_skip_door', 'pose': {k_: round(v_, 3) for k_, v_ in self.pose.items()}})
                self.phase = 'scan'
                prefix = '' if self.arm and self.arm[-1] == 1. else 'arm:far,'
                return self._extend(prefix + ','.join(['right:30,pause:0.8'] * 12), looks=[(n, 'zone_scan', False) for n in range(12)])
            if self.door is None:
                return self._search()
            start, n_back = self._back_out(self._around())
            turn = math.atan2(self.door['y'] - start['y'], self.door['x'] - start['x']) - start['yaw']
            turn = math.atan2(math.sin(turn), math.cos(turn))
            self.phase = 'verify'
            return self._extend('arm:far,%s%s:%.2f,pause:1.0' % ('back:%dp,' % n_back if n_back else '',
                                'left' if turn >= 0 else 'right', math.degrees(abs(turn))), looks=[(-1, 'verify', False)])
        if self.phase == 'verify':
            seen = self._consistent(self.places.door('verify'))
            self.steps.append({'decision': 'verify', 'seen': seen is not None})
            if seen is None:
                return self._search()
            self.door = self._reanchor(seen, turn_only=True, phase='verify')
            return self._approach()
        if self.phase == 'search':
            name = 'search_%d' % self.searches
            found = self._consistent(self.places.door(name))
            if found is not None:
                # The door just found is where the robot really stands relative to it; the remembered door says where
                # that is in the frame of the memory. The heading from the drive record can be far off after circling
                # a box (two runs: 50 and 150 degrees), so the own pose is put back on the remembered door: heading
                # only from far away, position as well from close by.
                mem = self.door_remembered
                close = mem is not None and math.hypot(self.pose['x'] - found['x'], self.pose['y'] - found['y']) < 2.3
                self.door = self._reanchor(found, turn_only=not close, phase=name)
                return self._approach()
            if self.door is not None and self.moves == 0:
                # not visible from here, but remembered from the look-around: go by memory, look closely there
                self.steps.append({'decision': 'go_by_memory', 'after': name})
                return self._approach()
            if self.moves >= SEARCH_MOVES or not self.open:
                return self._stop('door_not_found_by_search')
            # move toward the most open direction that does not pass close to a listed box, then search again
            self.moves += 1
            # A doorway shows as a direction that is open much farther than its neighbours on both sides (one run went
            # 1 m toward the long open end of the room twice and never saw the door 2.7 m behind it). Try such narrow
            # openings first, then the most open directions.
            ring = sorted(self.open, key=lambda v: v[0])
            def narrowness(i):
                return ring[i][1] - max(ring[i - 1][1], ring[(i + 1) % len(ring)][1])
            order = sorted(range(len(ring)), key=lambda i: (-(narrowness(i) > NARROW_GAIN_M), -ring[i][1]))
            for yaw, reach in [ring[i] for i in order]:
                dist = max(SEARCH_MOVE_M[0], min(SEARCH_MOVE_M[1], .4 * reach))
                target = [self.pose['x'] + dist * math.cos(yaw), self.pose['y'] + dist * math.sin(yaw)]
                plan = k.carry_to_plan(self.pose, target, self.others, stop_m=0.)
                if plan['path_clear'] and reach >= 1.0:
                    break
            else:
                return self._stop('door_not_found_no_open_direction')
            self.steps.append({'decision': 'move_to_look_elsewhere', 'toward_yaw_deg': math.degrees(yaw), 'open_m': reach,
                               'spec': plan['spec']})
            self.phase = 'search_move'
            return self._extend(plan['spec'].replace('back:0p,', ''))
        if self.phase == 'search_move':
            return self._search()
        if self.phase == 'approach_far':
            name = self.looks[-1]['phase']
            seen = self._consistent(self.places.door(name))
            self.steps.append({'decision': 'looked_from_far_stop', 'seen': seen is not None})
            if seen is not None:
                self.door, self.seen_close = self._reanchor(seen, phase=name), True
            elif not self.far_searched:
                # Not where the memory put it: the own heading is probably off. Turn on the spot and look for it
                # from here (it is within the close-range rule now) before going any farther on a wrong heading.
                self.far_searched = True
                self.steps.append({'decision': 'search_from_far_stop'})
                return self._search()
            if not self.swept:
                # From the first look stop the floor in front of the door is about a metre ahead: look to both sides
                # of the door for things standing there (a bar beside the door axis was seen with one point from
                # the start and brushed twice). Closer in, the held box hides that floor.
                self.swept = True
                self.phase = 'sweep'
                return self._extend('left:%d,pause:0.6,right:%d,pause:0.6,left:%d' % (SWEEP_DEG, 2 * SWEEP_DEG, SWEEP_DEG),
                                    looks=[(0, 'area_left', False), (1, 'area_right', False)])
            return self._approach()
        if self.phase == 'sweep':
            self.steps.append({'decision': 'looked_beside_the_door', 'things_remembered': len(self.places.obstacles)})
            if not self.seen_close:
                # the door was not where the robot faced, but one of the sideways looks may have caught it: the
                # heading was off (one run faced 20 degrees past the door and drove on by memory alone)
                for look in self.looks[-2:]:
                    seen = self._consistent(self.places.door(look['phase']))
                    if seen is not None:
                        self.door = self._reanchor(seen, turn_only=True, phase=look['phase'], look_yaw=look['pose']['yaw'])
                        self.steps.append({'decision': 'door_seen_in_a_sideways_look', 'phase': look['phase']})
                        break
            return self._approach()
        if self.phase == 'approach_blind':
            # too close to see both jambs: straight through, on the door seen from the last look stop
            if self.goal == 'door':
                return self._stop('in_front_of_door')
            if self.door_lane_fix and self.known_door is not None and self.pose_source is not None and self.pose_source() is not None:
                # --door-lane-fix: the door is known and the own pose measured, so the lining up needs no picture. The open-loop way to the 0.6 m stop had
                # left the heading 22 degrees off the door axis (MC5-P2_N03_S04 r3) and the straight pass wedged the robot at the jamb: check it like any look stop
                self.phase = 'approach'
            else:
                self.steps.append({'decision': 'pass_without_another_look', 'from_m': self.blind_m})
                return self._pass(self.blind_m)
        if self.phase in ('approach', 'align'):
            name = self.looks[-1]['phase']
            seen = self._consistent(self.places.door(name))
            if seen is None and self.reseeks < 1:
                # too close or turned away: look again. Back up first only when nothing remembered stands behind
                # (one run backed into a bar 0.2 m behind it); otherwise look a little to each side on the spot.
                self.reseeks += 1
                c, s = math.cos(self.pose['yaw']), math.sin(self.pose['yaw'])
                behind = [q for q in list(self.places.obstacles.values()) + [(o[0], o[1], 0.) for o in self.others]
                          if -.60 < (q[0] - self.pose['x']) * c + (q[1] - self.pose['y']) * s < 0
                          and abs(-(q[0] - self.pose['x']) * s + (q[1] - self.pose['y']) * c) < .30]
                if behind:
                    self.steps.append({'decision': 'look_to_each_side_again', 'seen_from': name, 'things_behind': len(behind)})
                    return self._extend('left:12,pause:1.0,right:24,pause:1.0,left:12',
                                        looks=[(0, name + '_again', True), (1, name + '_again', True)])
                self.steps.append({'decision': 'back_up_and_look_again', 'seen_from': name, 'spec': 'back:0.25'})
                return self._extend('back:0.25,pause:%.1f' % k.CARRY_LOOK_S, looks=[(-1, name + '_again', True)])
            if seen is None:
                return self._stop('door_not_seen_from_%s' % name)
            self.door, self.seen_close = self._reanchor(seen, phase=name), True
            kind, move, facts = k.carry_door_step(self.door, self.pose)
            self.steps.append(dict(facts, seen_from=name, decision=kind, spec=move))
            if self.goal == 'door':
                return self._stop('in_front_of_door')
            if kind == 'pass':
                return self._pass(facts['straight_distance_m'])
            if self.tries >= k.CARRY_PASS_TRIES:
                return self._stop('not_lined_up_after_%d_tries' % self.tries)
            # line up again: a stopping point on the axis of the door as just seen, chosen and reached around the
            # remembered things like the first one (a run that simply backed onto the axis touched a bar behind it)
            self.tries += 1
            return self._approach(look='at_door_%d' % (self.tries + 1))
        if self.phase == 'pass' and self.colour and self.told:
            # told where the zone is relative to the door: go there without looking around first
            point = self.places.place_from_description(self.told, self.door, self.start)
            zone = {'kind': 'zone_' + self.colour, 'x': point[0], 'y': point[1], 'source': 'told'}
            self.zone_seen['told'] = zone
            plan = k.carry_to_plan(self.pose, point, [], stop_m=self._zone_stop_m())
            self.steps.append({'decision': 'go_to_told_zone', 'zone': zone, 'spec': plan['spec']})
            self.phase = 'zone_told'
            return self._extend(plan['spec'].replace('back:0p,', '') + ',pause:%.1f' % k.CARRY_LOOK_S,
                                looks=[(-1, self.close_look, self.zone_confirm_close)])
        if self.phase == 'zone_told':
            if self._zone(self.close_look) is None:
                # not there: look around after all
                self.steps.append({'decision': 'told_zone_not_seen_look_around'})
                self.phase = 'scan'
                return self._extend(','.join(['right:30,pause:0.8'] * 12), looks=[(n, 'zone_scan', False) for n in range(12)])
            self.zone_seen['from_door'] = self.zone_seen['told']
            self.phase = 'zone_near'
            return self._next()
        if self.phase == 'pass' and self.known_zone is not None:
            self.phase = 'scan'             # the destination is known: no need to look around for it
            return self._next()
        if self.phase == 'pass':
            self.phase = 'scan'
            return self._extend(','.join(['right:30,pause:0.8'] * 12),
                                looks=[(n, 'zone_scan', False) for n in range(12)] if self.colour else ())
        if self.phase == 'scan':
            if self.colour is None:
                return self._stop('through_door')
            zone = self._zone('zone_scan')
            self.zone_seen['from_door'] = zone
            if zone is None and self.zone_search_fix and self.dest_room_corners and not self._in_dest_room() and not self.reentered_dest_room and self.known_door is not None:
                # Defensive recovery: scanning in the wrong room (box room) — cross through the door into the destination room first.
                self.reentered_dest_room = True
                self.already_in_dest_room = False
                self.start = [self.pose['x'], self.pose['y']]
                self.far_stops = 0
                self.room_scanned = False
                self.sidesteps = 0
                self.steps.append({'decision': 'scan_in_wrong_room_cross_door', 'pose': {k_: round(v_, 3) for k_, v_ in self.pose.items()}})
                return self._approach()
            if zone is None and self.pose_source is not None and not getattr(self, 'room_scanned', False):
                # not seen from the door: drive 1.0 m further into the room and look around once more
                self.room_scanned = True
                if self.zone_search_fix and self.known_walls:
                    c, s = math.cos(self.pose['yaw']), math.sin(self.pose['yaw'])
                    target_in = [self.pose['x'] + 0.69 * c, self.pose['y'] + 0.69 * s]
                    walls_xy = [(q[0], q[1]) for q in self.known_walls]
                    robots_xy = [tuple(r[:2]) for r in (self.others_source() or [])] if self.others_source is not None else []
                    safe = ((not self.dest_room_corners or _point_in_poly(target_in, self.dest_room_corners))
                            and k.carry_point_clearance(target_in, walls_xy) >= SIDESTEP_WALL_CLEAR_M
                            and (not robots_xy or k.carry_point_clearance(target_in, robots_xy) >= SIDESTEP_ROBOT_CLEAR_M)
                            and path_gap((self.pose['x'], self.pose['y']), target_in, walls_xy) >= SIDESTEP_PATH_WALL_M)
                    if safe:
                        plan = k.carry_to_plan(self.pose, [self.pose['x'] + 1.0 * c, self.pose['y'] + 1.0 * s], [])
                        self.steps.append({'decision': 'zone_not_seen_from_door_look_again_inside', 'spec': plan['spec']})
                        return self._extend(plan['spec'].replace('back:0p,', '') + ',' + ','.join(['right:30,pause:0.8'] * 12),
                                            looks=[(n, 'zone_scan', False) for n in range(12)])
                    # Straight ahead is blocked or out of room: fall straight through to _sidestep_look / viewpoint search!
                else:
                    c, s = math.cos(self.pose['yaw']), math.sin(self.pose['yaw'])
                    plan = k.carry_to_plan(self.pose, [self.pose['x'] + 1.0 * c, self.pose['y'] + 1.0 * s], [])
                    self.steps.append({'decision': 'zone_not_seen_from_door_look_again_inside', 'spec': plan['spec']})
                    return self._extend(plan['spec'].replace('back:0p,', '') + ',' + ','.join(['right:30,pause:0.8'] * 12),
                                        looks=[(n, 'zone_scan', False) for n in range(12)])
            if zone is None and self._sidestep_look():
                return
            if zone is None:
                if self.zone_fail_decide:
                    if self.zone_fail_retries < ZONE_FAIL_DECIDE_MAX:
                        self.zone_fail_retries += 1
                        self.zone_fail_reason = 'zone_not_seen_from_door'
                        self.steps.append({'decision': 'zone_not_seen_decide', 'asked': self.zone_fail_retries})
                        self.phase, self.miss_answer = 'zone_miss', None
                        return
                    self.steps.append({'decision': 'zone_not_seen_put_down', 'fail_retries': self.zone_fail_retries})
                    self.zone_fail_reason = None
                    return self._stop_not_arrived()
                return self._stop('zone_not_seen_from_door')
            # go to 0.9 m short of the remembered paint, facing it, and look again
            plan = self._zone_plan([zone['x'], zone['y']], self._zone_stop_m())
            self.steps.append({'decision': 'go_to_zone', 'zone': zone, 'spec': plan['spec']})
            self.phase = 'zone_near'
            return self._extend(plan['spec'].replace('back:0p,', '') + ',pause:%.1f' % k.CARRY_LOOK_S,
                                looks=[(-1, self.close_look, self.zone_confirm_close)])
        if self.phase == 'zone_near':
            close = self._zone(self.close_look)
            if close is None and not getattr(self, 'zone_swept', False):
                # At 0.7 m the 25 cm sign spans about 20 degrees. A coarser sweep clipped it at the edge in X04 r1.
                self.zone_swept = True
                self.steps.append({'decision': 'zone_not_seen_close_sweep'})
                return self._extend(ZONE_CLOSE_SWEEP, looks=[(n, self.close_look, self.zone_confirm_close) for n in range(4)])
            self.zone_seen['close'] = close
            if close is None and self.zone_confirm_close:
                return self._retry_zone_look()
            zone = close or self.zone_seen['from_door']
            aside = self._aside_target(zone) if self.place_aside_source is not None else None
            plan = self._zone_plan([zone['x'], zone['y']] if aside is None else list(aside['target']))   # the box is set down on that point
            if self.arrival_check:
                self.set_down_target = (zone['x'], zone['y']) if aside is None else tuple(aside['target'])
            self.steps.append({'decision': 'set_down_in_zone', 'zone': zone, 'spec': plan['spec'], **({} if aside is None else {'place_aside': aside['info']})})
            self.phase = 'zone_final'
            return self._extend(plan['spec'].replace('back:0p,', ''))
        if self.phase == 'zone_miss':
            if self.miss_answer == 'retry':          # --zone-miss-decide / --zone-fail-decide: the planner chose the same zone again
                self.miss_answer = None
                if self.zone_fail_reason is not None:
                    why, self.zone_fail_reason = self.zone_fail_reason, None
                    self.steps.append({'decision': 'zone_fail_retry', 'reason': why, 'try': self.zone_fail_retries})
                    self.zone_camera_ignored = False
                    self.zone_ledger_ignored = False
                    if why == 'zone_unconfirmed':
                        self.zone_retries = 0
                        self.zone_swept = False
                        self.zone_close_poses = []
                        self.close_look = 'zone_close_r%d' % self.zone_fail_retries
                        zone = self.zone_seen.get('from_door') or self._zone('zone_scan')
                        if zone is not None:
                            plan = self._zone_plan([zone['x'], zone['y']], self._zone_stop_m())
                            self.steps.append({'decision': 'go_to_zone', 'zone': zone, 'spec': plan['spec']})
                            self.phase = 'zone_near'
                            return self._extend(plan['spec'].replace('back:0p,', '') + ',pause:%.1f' % k.CARRY_LOOK_S,
                                                looks=[(-1, self.close_look, self.zone_confirm_close)])
                    self.room_scanned = False
                    self.sidesteps = 0
                    self.zone_scan_look_start = len(self.looks)
                    if self.zone_search_fix and self.dest_room_corners and not self._in_dest_room() and self.known_door is not None:
                        self.reentered_dest_room = True
                        self.already_in_dest_room = False
                        self.start = [self.pose['x'], self.pose['y']]
                        self.far_stops = 0
                        return self._approach()
                    self.phase = 'scan'
                    return self._extend(','.join(['right:30,pause:0.8'] * 12), looks=[(n, 'zone_scan', False) for n in range(12)])
                self.steps.append({'decision': 'zone_miss_retry', 'try': self.zone_misses})
                self.phase = 'zone_near'
                return self._next()
            return self._extend('pause:%.1f' % ZONE_MISS_WAIT_S)       # standing, box held; the runner polls the planner side (a put_down() from outside ends the carry at once)
        if self.phase == 'zone_final':
            if self.arrival_check and self._zone_missed():
                return                          # --arrival-check: the set-down point was not reached; the carry has been ended (not_at_zone)
            return self._stop('at_zone')
        if self.phase == 'lower':
            self.phase, self.finished = 'done', True

    def step(self, jpeg, posture):
        """One control tick -> (wheels, pulse seconds, arm level 0..1), or None when the carry is over."""
        if self.i >= len(self.rows) and self.pose_source is not None:
            measured = self.pose_source()
            if measured is not None:
                self.pose = dict(measured)  # plan the next part from where the robot really is
        while self.i >= len(self.rows) and not self.finished and self.token_nav is None:
            self._next()
        if self.finished:
            return None
        if self.token_nav is not None:
            try:
                return self._token_step(jpeg, posture)          # --door-token: the retreat to the parking point is driven by its own rows
            except Exception as exc:
                self._token_failed(exc)
                self._approach(look=self.token_look)
                return self.step(jpeg, posture)
        for look in self.looks:
            if look['rows'][0] <= self.i < look['rows'][1]:
                p = look['pose']
                if self.pose_source is not None and self.pose_source() is not None:
                    p = self.pose_source()      # where the robot really stood for this frame
                if look['what'] == 'held':
                    if self.blind_grasp_check and self.blind_grasp and self.held_fill_source is not None:
                        self.held_fills.append(self.held_fill_source(jpeg))      # --blind-grasp-check: the band fill of this frame (the box in the gripper, if it is there)
                    # body-frame boxes of the held colour, with the pose they were seen from (list frame)
                    if self.held_edge_fix:
                        self.held_frames.append((self.places.box_on_floor(jpeg, posture, self.held_kind, edge_fix=True), dict(p)))
                        self.held_edge_excluded.append(list(self.places.last_edge_excluded))
                    else:
                        self.held_frames.append((self.places.box_on_floor(jpeg, posture, self.held_kind), dict(p)))
                    continue
                if look['what'] == 'zone':
                    self.places.observe_zone(jpeg, posture, self.colour, pose=(p['x'], p['y'], p['yaw']),
                                             phase=look['phase'], held_kind=self.held_kind, **({'close': True} if look['near'] else {}))
                    if self.place_aside_source is not None and look['phase'] == self.close_look:
                        self._see_boxes(jpeg, posture, p)
                else:
                    # while searching, the door may be far or close: both rules look at every frame
                    for near in ((False, True) if look['phase'].startswith(('search_', 'verify')) else (look['near'],)):
                        self.places.observe(jpeg, posture, pose=(p['x'], p['y'], p['yaw']), phase=look['phase'],
                                            ignore_below_row=self.kit.CARRY_BOX_ROW, near=near,
                                            held_kind=self.held_kind)
                    if self.robot_points_fix:
                        self._forget_robot_points()
                    if self.dropped_ledger_fix and self.dropped_camera_hook is not None and self.pose_source is not None:
                        _mp = self.pose_source()
                        if _mp is not None:
                            self.dropped_camera_hook(jpeg, posture, _mp, self.held_kind, self.held_edge_fix, self.places)
                    if look['phase'].startswith('search_') and self.i == look['rows'][0]:
                        self.open.append((p['yaw'], self.places.open_distance(jpeg, posture, self.kit.CARRY_BOX_ROW)))
        if self.sign_scan_early_stop:
            self._stop_scan_early()
        wheels, seconds = self.rows[self.i]
        level = self.arm[self.i]
        self.i += 1
        return wheels, seconds, level

    def _stop_scan_early(self):
        """At the last row of a destination-sign look window of the sweep: when the sign is already in the memory, drop the rows of the rest of the
        sweep. The row being issued now (the last tick of the pause) stays; the next tick plans the way to the zone from where the robot stands
        (the measured pose, or the nominal pose of this pause). The sweep is only cut at a pause, so the robot always stands still."""
        if self.phase != 'scan' or not (self.colour or '').startswith('sign'):
            return
        for look in self.looks:
            if look['phase'] == 'zone_scan' and look['rows'][1] - 1 == self.i and self.i + 1 < len(self.rows):
                break
        else:
            return
        zone = self._zone('zone_scan')
        if zone is None:
            return
        cut = self.i + 1
        self.steps.append({'decision': 'zone_scan_early_stop', 'row': self.i, 'rows_dropped': len(self.rows) - cut,
                           'points': zone.get('points')})
        del self.rows[cut:], self.arm[cut:]
        self.segments = [g for g in self.segments if g['first_row'] < cut]
        self.looks = [l for l in self.looks if l['rows'][0] < cut]
        self.pose = dict(look['pose'])      # the nominal pose of this pause: the rotations before it, none after

    def record(self):
        return {'goal': self.goal, 'told': self.told, 'held_kind': self.held_kind, 'zone_seen': self.zone_seen, 'outcome': self.outcome, 'phase': self.phase, 'tries': self.tries,
                'door_remembered': self.door_remembered, 'door_last_seen': self.door,
                'searches': self.searches, 'search_moves': self.moves, 'steps': self.steps, 'log': self.log, 'looks': self.looks, 'segments': self.segments,
                'rows_issued': self.i, 'rows_planned': len(self.rows), 'pose_estimate': dict(self.pose),
                **({'close_reads': list(self.places.close_reads)} if getattr(self.places, 'close_reads', None) is not None and self.zone_confirm_close else {}),
                **({'robot_points_forgotten': self.robot_points_forgotten, 'camera_points_ignored': self.camera_points_ignored} if self.robot_points_fix else {}),
                **({'dropped_points_ignored': self.dropped_points_ignored} if self.dropped_ledger_fix else {}),
                **({'zone_camera_ignored': self.zone_camera_ignored, 'zone_ledger_ignored': self.zone_ledger_ignored} if self.zone_approach_fix else {}),
                **({'already_in_dest_room': self.already_in_dest_room} if self.zone_search_fix else {}),
                **({'zone_fail_retries': self.zone_fail_retries} if self.zone_fail_decide else {}),
                **({'zone_misses': self.zone_misses} if self.zone_miss_decide else {}),
                **({'door_token': {'retreat_attempts': self.token_attempts}} if self.door_token is not None else {})}
