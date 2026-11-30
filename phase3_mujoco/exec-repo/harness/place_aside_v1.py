"""place_aside_v1: set a second box down beside the first one at the same wall sign, and park a robot that has finished off the zone and the door lanes.

Two switches of the executor, both DEFAULT OFF (harness/exec_opt.py: place_aside, end_retreat); this module is pure (no simulator, no camera, no files):

--place-aside   Where a box goes at a wall sign is the floor point SIGN_BOX_M in front of the sign that the own camera read (place_memory_v1), the same point for
                every box of that sign. CF-P2_N03_S02/S03/S07/S08/S10 (2be8eee): in 5 of 20 second set-downs at one sign the box came to rest within 3.6 cm of the first
                one and stood on it (clearance 0.02-0.03 m, tilt up to 27 degrees), while all 13 that came to rest 7 cm or more from the first lay on the floor. The team
                ledger (`shared['placed']`: where each finished set-down lies, the ceiling-camera pose of the robot plus the set-down offset, written when the release is
                over) says which boxes already lie at the sign; the new box goes to the nearest place along the wall that is at least SLOT_GAP_M from every one of them
                (choose_slot). The place is given relative to the ledger boxes, which are measured in the ceiling frame, so the error of the own reading of the sign does
                not enter the distance between the boxes. Nothing is changed while no box lies at the sign.
--end-retreat   A robot whose run is over stands where it set its last box down: at the inner edge of the zone, 0.31 m behind the box, on the line the robots that come
                later drive along. CF-P2_N03_S02 r3 and S05 r3 set their box down on the rear cage of the finished r2 (clearance 0.10 m, tilt 36-43 degrees). The finished robot
                backs 0.45 m and drives to a parking point (choose_retreat) that is outside every zone it knows, off the lines door -> set-down point and door -> sign, out of
                the zone of the door, clear of walls, robots and boxes; none -> it stays.
"""
import math

SIGN_DEPTH_M = 0.302            # a set-down point is this far in front of the wall (the scenes' `drop`)
ZONE_HALF_M, ZONE_DEPTH_M = 0.5, 0.655     # scoring rectangle of a sign (scene files): along the wall +-0.5 m, from the wall 0.655 m
SETDOWN_AHEAD_M = 0.31          # the box set down lies this far in front of the robot centre (the runner's CARRY_SETDOWN_M)
SLOT_GAP_M, SLOT_SIDE_M, SLOT_CAP_M, SLOT_STEP_M = 0.30, 0.15, 0.30, 0.01
SEEN_NEAR_M, SEEN_SAME_M, SEEN_LINK_M, SEEN_MIN_FRAMES = 0.8, 0.25, 0.15, 3   # own camera: a box this near the sign's set-down point, seen in this many frames within this distance of each other, not one of the ledger's (this close)
SLOT_PATH_M = 0.22              # the straight way to the new place stays this far from a box already there (the held box rides 0.2 m ahead of the robot, the gripper is about 0.12 m wide)
# a robot that has finished: back off, then drive to a parking point
RETREAT_BACK_M = 0.45           # the gripper reaches about 0.4 m ahead of the centre; the box lies 0.31 m ahead
RETREAT_BACK_WALL_M = 0.15      # least free room behind the robot to back at all
RETREAT_BACK_WALL_KEEP_M, RETREAT_BACK_ROBOT_KEEP_M, RETREAT_BACK_BOX_KEEP_M = 0.20, 0.30, 0.25     # the back-off stops this far (robot centre) from a wall point (centre line of the wall) / another robot's centre / a box
RETREAT_ZONE_M = 0.50           # the parking point is this far outside the scoring rectangle of every known sign (the sign point is the robot's own reading, up to ~0.2 m off)
RETREAT_LANE_M = 0.55           # ... and this far from the lines door -> set-down point and door -> sign
RETREAT_DOOR_M = 2.3            # ... and this far from the door centre: a robot on the far side of the door within 2.0 m of it (carry_nav_v1.DOOR_BAND_LANE_M) has the right of way over a lower-numbered one that wants through, which waits up to 90 s for it
RETREAT_WALL_M = 0.40           # ... and this far from every wall point (wall centre lines)
RETREAT_ROBOT_M = 0.55          # ... and this far from every other robot the ceiling cameras measure
RETREAT_BOX_M = 0.35            # ... and from every box in the ledger
RETREAT_REACH_M = 2.5           # parking points are looked for this far around the robot after the back-off (PL-F-P2_N03_S07 r1: the only point was 1.80 m away, no_parking_point with 1.8)
RETREAT_TRIM_M = 0.20           # after the drive, a robot farther than this from its parking point (measured) turns and drives once more
RETREAT_GRID_M = 0.10
RETREAT_LEG_WALL_M, RETREAT_LEG_BOX_M, RETREAT_LEG_ROBOT_M, RETREAT_LEG_ZONE_M = 0.30, 0.25, 0.45, 0.15
# --arrival-check (DEFAULT off): the retreat ends `retreated` only when the measured pose is within this of the parking point. Gate p2f-f067488-1: 73 of 74 retreats ended 0.06-0.62 m from it (median 0.13 m);
# S19 r3, jammed in the door frame, turned 45 degrees of the 166 planned and never drove: 2.47 m, and was reported `retreated`
RETREAT_ARRIVE_M = 0.8
# --dropped-ledger (DEFAULT off): a box that falls out of the gripper while carrying lies this far in front of the robot centre at the moment it is detected (S19 r2: 0.113 m, S30 r1: 0.152 m; it
# lay 0.16-0.17 m ahead when it landed, the robot had driven on a little)
DROPPED_AHEAD_M = 0.13
DROPPED_CLEAR_M = 0.5           # a robot that starts a carry of a box within this of a dropped-box entry has picked that box up: the entry goes
# --dropped-ledger-fix (DEFAULT off; 20261121-door task 4): prevent ghost points in the dropped-box ledger using only measured poses, own camera blobs, known arena walls and world time (never true positions)
PICKUP_AHEAD_M = 0.20           # CARRY_HELD_M: a grasped box lies this far ahead of the robot centre at pickup
LEDGER_TTL_S = 120.0            # an entry not re-observed for this many world seconds expires (covers a ~90 s regrasp cycle while preventing permanent ghost points)
LEDGER_ROBOT_OCCUPIED_M = 0.12  # ceiling-camera robot centre within this of a ledger entry physically occupies that spot (base 0.24 x 0.17 m; dropper starts 0.13 m away and stops)
LEDGER_SELF_GRACE_S = 5.0       # do not treat the dropper itself as occupying its own fresh entry during its immediate stop/back-off
LEDGER_OBS_MATCH_M = 0.45       # an own-camera box sighting of the same colour within this of an entry supports (refreshes) it
LEDGER_SURVEY_RANGE_M = (0.44, 1.90)     # completed 13-pan survey (empty gripper): reliably above lens bottom border (~0.41 m) and inside reliable detection range
LEDGER_SURVEY_HALF_RAD = math.radians(95)
LEDGER_NAV_RANGE_CARRY_M = (0.68, 1.90)  # CarryNav door look while holding a box: well above CARRY_BOX_ROW (row 360 ~ 0.51 m)
LEDGER_NAV_RANGE_EMPTY_M = (0.50, 1.90)  # CarryNav/ReturnNav door look with empty gripper
LEDGER_NAV_HALF_RAD = math.radians(18)   # same clear half-FOV as place_memory_v1.CLEAR_HALF_VIEW
LEDGER_CLEAR_FRAMES = 3         # consecutive unobstructed empty CarryNav look frames required to expire an entry
LEDGER_WALL_BLOCK_M = 0.15      # wall clearance along line of sight for negative camera clearing
LEDGER_ROBOT_BLOCK_M = 0.25     # another robot this close to line of sight blocks negative camera clearing
LEDGER_ROBOT_NEAR_M = 0.35      # another robot standing this close to the entry blocks negative camera clearing
LEDGER_BOX_BLOCK_M = 0.10       # another seen box directly in front of the entry along the ray blocks negative camera clearing (half-width ~0.04 m + margin)
LEDGER_BOX_SHADOW_RATIO = 1.60  # a 0.085 m tall box at range r viewed from camera height ~0.23 m only shadows the floor up to r * 0.23 / (0.23 - 0.085) ~= 1.59 * r
# --park-door-clear (DEFAULT off): a parked robot (it chose finish after the reveal, or has no box to take) that stands inside the door band drives the end-retreat like one parked after a delivery. The band is the
# door's right-of-way band (carry_nav_v1.DOOR_BAND_LANE_M); the parking point is RETREAT_DOOR_M (2.3 m) from the door centre. P2-PILOT-2 L-open shared: r3 stood at (2.22, -0.79), 0.886 m from the door (3.05, -1.1),
# from 640 s and parked there at 685.4 s (empty box list); r1 came back through the door at 693.9 s and found `robot_beyond_door_wait` 45 times, free_beyond_m 0.23 (3 failed ways back, 577 s of waiting)
PARK_DOOR_BAND_M = 2.0

# --skip-delivered (DEFAULT off): a box the robot lists that lies this close to a box the team ledger (shared['placed']) says was set down at a sign is that delivered box (listed places are the own camera's:
# up to 0.3-0.5 m off at 2-3 m). P2-PILOT-2 P-SHR r3: the listed cyan box (5.734, -1.072) was 0.107 m from r2's ledger entry (5.633, -1.108) and was carried out of sign11; the two boxes that were set down
# short of that zone (not_at_zone) lay 0.57-0.61 m from the ledger entry, outside the radius, and stay listed
DELIVERED_NEAR_M = 0.40


def from_frame(xy, frame):
    """A point of the list frame `frame` = (x, y, yaw) of an arena pose -> the arena frame (the inverse of overhead_v1.to_frame)."""
    c, s = math.cos(frame[2]), math.sin(frame[2])
    return (frame[0] + c * xy[0] - s * xy[1], frame[1] + s * xy[0] + c * xy[1])


def to_frame_xy(xy, frame):
    """An arena point -> the list frame `frame` (overhead_v1.to_frame for a point)."""
    dx, dy = xy[0] - frame[0], xy[1] - frame[1]
    c, s = math.cos(frame[2]), math.sin(frame[2])
    return (dx * c + dy * s, -dx * s + dy * c)


def box_set_down(pose):
    """Where the box the robot has just set down lies: SETDOWN_AHEAD_M in front of the robot centre. pose: x, y, yaw (any one frame)."""
    return (pose['x'] + SETDOWN_AHEAD_M * math.cos(pose['yaw']), pose['y'] + SETDOWN_AHEAD_M * math.sin(pose['yaw']))


def _segment_distance(p, a, b):
    ex, ey = b[0] - a[0], b[1] - a[1]
    n2 = ex * ex + ey * ey
    along = 0. if n2 < 1e-12 else max(0., min(1., ((p[0] - a[0]) * ex + (p[1] - a[1]) * ey) / n2))
    cx, cy = a[0] + along * ex, a[1] + along * ey
    return math.hypot(p[0] - cx, p[1] - cy), (cx, cy)


def wall_axes(point, segments, near_m=0.6):
    """(tangent, normal) of the wall nearest to `point` (the set-down point of a sign, 0.3 m in front of its wall): both unit vectors, the normal pointing
    from the wall toward the point. segments: [((x, y), (x, y))] wall faces of one frame. None when no wall face lies within near_m or the faces are degenerate."""
    best = None
    for a, b in segments or ():
        d, c = _segment_distance(point, a, b)
        if best is None or d < best[0]:
            best = (d, a, b, c)
    if best is None or best[0] > near_m:
        return None
    _, a, b, c = best
    ex, ey = b[0] - a[0], b[1] - a[1]
    n = math.hypot(ex, ey)
    if n < 1e-6:
        return None
    t = (ex / n, ey / n)
    nrm = (-t[1], t[0])
    if (point[0] - c[0]) * nrm[0] + (point[1] - c[1]) * nrm[1] < 0:
        nrm = (-nrm[0], -nrm[1])
    return t, nrm


def zone_distance(xy, point, tangent, normal):
    """Distance from `xy` to the scoring rectangle of the sign whose set-down point is `point` (0 inside, metres)."""
    dx, dy = xy[0] - point[0], xy[1] - point[1]
    u = dx * tangent[0] + dy * tangent[1]
    d = SIGN_DEPTH_M + dx * normal[0] + dy * normal[1]          # distance from the wall face
    return math.hypot(max(abs(u) - ZONE_HALF_M, 0.), max(-d, d - ZONE_DEPTH_M, 0.))


def _signed_zone_distance(xy, point, tangent, normal):
    """Signed distance from `xy` to the scoring rectangle of the sign (negative inside, 0 on edge, positive outside, metres)."""
    dx, dy = xy[0] - point[0], xy[1] - point[1]
    u = dx * tangent[0] + dy * tangent[1]
    d = SIGN_DEPTH_M + dx * normal[0] + dy * normal[1]
    du, dv = abs(u) - ZONE_HALF_M, max(-d, d - ZONE_DEPTH_M)
    return math.hypot(max(du, 0.), max(dv, 0.)) if (du > 0. or dv > 0.) else max(du, dv)


def rect_in_frame(area, frame0):
    """Arena axis-aligned sign rectangle (x0, x1, y0, y1) -> oriented rectangle (center, u_axis, v_axis, half_u, half_v) in list frame `frame0`."""
    x0, x1, y0, y1 = area
    cx, cy = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
    hu, hv = 0.5 * abs(x1 - x0), 0.5 * abs(y1 - y0)
    return (to_frame_xy((cx, cy), frame0), rotate((1., 0.), -frame0[2]), rotate((0., 1.), -frame0[2]), hu, hv)


def _signed_rect_distance(xy, rect):
    """Signed distance from `xy` to an oriented rectangle (center, u, v, hu, hv) or axis-aligned (x0, x1, y0, y1): negative inside, 0 on edge, positive outside."""
    if len(rect) == 4:
        x0, x1, y0, y1 = rect
        du = max(x0 - xy[0], xy[0] - x1)
        dv = max(y0 - xy[1], xy[1] - y1)
    else:
        center, u, v, hu, hv = rect
        rx, ry = xy[0] - center[0], xy[1] - center[1]
        du = abs(rx * u[0] + ry * u[1]) - hu
        dv = abs(rx * v[0] + ry * v[1]) - hv
    return math.hypot(max(du, 0.), max(dv, 0.)) if (du > 0. or dv > 0.) else max(du, dv)


def rect_distance(xy, rect):
    """Distance from `xy` to a sign zone rectangle (0 inside, metres)."""
    return max(0., _signed_rect_distance(xy, rect))


def _exit_ok(dists, margin):
    """True when every point stays >= margin, OR (starting inside/within margin) the leg never moves deeper into the keep-out region and never dips below margin once clear."""
    if dists[0] >= margin:
        return all(v >= margin for v in dists)
    cleared = False
    prev = dists[0]
    for v in dists[1:]:
        if cleared:
            if v < margin:
                return False
        else:
            if v < prev - 1e-6:
                return False
            if v >= margin:
                cleared = True
        prev = v
    return cleared


def choose_slot(point, tangent, normal, boxes, *, approach_from=None, gap=SLOT_GAP_M, side=SLOT_SIDE_M, cap=SLOT_CAP_M, step=SLOT_STEP_M, path_gap=SLOT_PATH_M):
    """The place for the next box at a sign: `point` moved along the wall by the smallest shift s (|s| <= cap) that keeps it `gap` from every box in `boxes`
    ([(x, y)], same frame as point) and, for a box not deeper or nearer than `gap` in front of it, `side` along the wall. s = 0 (the point itself) whenever it is free.
    approach_from (x, y): where the robot stands when it decides; the straight way from there to the new place (the held box rides along it) is kept `path_gap` from every box
    when some shift allows it (an approach that comes along the wall from the side of the first box would sweep past it).
    -> {'target': (x, y), 'shift_m': s, 'free': bool, 'clear_m': smallest distance to a box after the shift, 'boxes': n considered, 'path_ok': bool}. When no shift within the cap
    is free the one with the largest smallest distance is taken ('free' False)."""
    rel = []
    for bx, by in boxes:
        dx, dy = bx - point[0], by - point[1]
        rel.append((dx * tangent[0] + dy * tangent[1], dx * normal[0] + dy * normal[1]))

    def clearance(s):
        return min([math.hypot(s - u, v) for u, v in rel] or [9.])

    def free(s):
        return all(math.hypot(s - u, v) >= gap and (abs(v) >= gap or abs(s - u) >= side) for u, v in rel)

    def path_ok(s):
        if approach_from is None:
            return True
        end = (point[0] + s * tangent[0], point[1] + s * tangent[1])
        return all(_segment_distance(b, approach_from, end)[0] >= path_gap for b in boxes)
    n = int(round(cap / step))
    shifts = [0.] + [k * step * sg for k in range(1, n + 1) for sg in (1, -1)]
    chosen = next((s for s in shifts if free(s) and path_ok(s)), None)
    ok = chosen is not None
    if not ok:
        chosen = next((s for s in shifts if free(s)), None)
        ok = chosen is not None
        if not ok:
            chosen = max(shifts, key=lambda s: (round(clearance(s), 6), -abs(s)))
    return {'target': (point[0] + chosen * tangent[0], point[1] + chosen * tangent[1]), 'shift_m': round(chosen, 3), 'free': ok,
            'clear_m': round(clearance(chosen), 3), 'boxes': len(rel), 'path_ok': path_ok(chosen)}


def cluster_boxes(points, link=SEEN_LINK_M, min_frames=SEEN_MIN_FRAMES):
    """Boxes the own camera saw on the floor, one point per frame ([(x, y)], one frame): the clusters (greedy, points within `link` of a cluster centre) seen in at least `min_frames` frames
    -> [(x, y, n)] with the centre and the number of frames."""
    clusters = []
    for x, y in points:
        for c in clusters:
            if math.hypot(c[0] / c[2] - x, c[1] / c[2] - y) <= link:
                c[0] += x; c[1] += y; c[2] += 1
                break
        else:
            clusters.append([x, y, 1])
    return [(c[0] / c[2], c[1] / c[2], c[2]) for c in clusters if c[2] >= min_frames]


def camera_extra_boxes(seen, point, ledger_boxes, *, near=SEEN_NEAR_M, same=SEEN_SAME_M, link=SEEN_LINK_M, min_frames=SEEN_MIN_FRAMES):
    """The boxes the own camera saw at the sign that the ledger does not list: clusters of `seen` ([(x, y)]) within `near` of the sign's set-down point `point` and farther than `same` from every ledger box.
    -> [(x, y)] (the camera's place: tenths of a metre off at 2 m, so a ledger box within `same` is the same box)."""
    out = []
    for x, y, n in cluster_boxes(seen, link, min_frames):
        if math.hypot(x - point[0], y - point[1]) <= near and all(math.hypot(x - b[0], y - b[1]) > same for b in ledger_boxes):
            out.append((x, y))
    return out


def _min_dist(p, points):
    return min([math.hypot(p[0] - q[0], p[1] - q[1]) for q in points] or [9.])


def in_door_band(xy, door, band_m=PARK_DOOR_BAND_M):
    """--park-door-clear: does `xy` lie within band_m of the door centre `door` (x, y), on either side of the door? (Within 2.0 m covers the door lane: a robot beyond the door counts as standing in the lane within 1.6 m, 0.35 m
    off the axis.) Pure."""
    return door is not None and math.hypot(xy[0] - door[0], xy[1] - door[1]) < band_m


def choose_retreat(pose, signs, door, walls, robots=(), boxes=(), *, back_m=RETREAT_BACK_M, need_signs=True, leg_robot_m=RETREAT_LEG_ROBOT_M, zone_rects=(), allow_exit=False):
    """Where a robot that has finished parks. pose: x, y, yaw (list frame, measured). signs: [(point, tangent, normal)] of the signs the team has located (the robot's own
    first), list frame. door: (x, y) of the door centre or None. walls: [(x, y)] wall points. robots: [(x, y)] other robots measured now. boxes: [(x, y)] boxes at the signs.
    zone_rects (--retreat-zone-clear, DEFAULT ()): sign zone rectangles (axis-aligned (x0, x1, y0, y1) or oriented from rect_in_frame) that the parking point must stay RETREAT_ZONE_M outside.
    allow_exit (--retreat-zone-clear, DEFAULT False): when q0 starts inside/within margin of a sign zone or a box, allow a straight leg that exits without moving deeper into it (target still keeps full margin).
    -> {'ok': True, 'back_m', 'turn_deg', 'drive_m', 'target', 'after_back'} or {'ok': False, 'why'}.
    The robot first backs `back_m` along its heading (less when a wall, a robot or a box is behind it; not at all when less than RETREAT_BACK_WALL_M is free), then turns to
    the parking point and drives straight to it. The parking point is the nearest (to the position after the back-off) of the points of a RETREAT_GRID_M grid within
    RETREAT_REACH_M that is: RETREAT_ZONE_M outside the scoring rectangle of every sign; RETREAT_LANE_M from the lines door -> set-down point and door -> sign of every sign;
    RETREAT_DOOR_M from the door centre; RETREAT_WALL_M from the wall points; RETREAT_ROBOT_M from the robots; RETREAT_BOX_M from the boxes; with a straight way from the
    position after the back-off that keeps RETREAT_LEG_* from walls, boxes, robots and the zones. leg_robot_m (--door-token, DEFAULT RETREAT_LEG_ROBOT_M): the clearance a leg keeps from the robots; a robot that stands
    0.28 m in front of another one (the recorded L-open r3) has no leg at 0.45 m, because its own start is inside that distance, and may leave with a smaller one."""
    if need_signs and not signs and not zone_rects:
        return {'ok': False, 'why': 'no_sign_known'}
    yaw = pose['yaw']
    bx, by = -math.cos(yaw), -math.sin(yaw)
    room = 9.
    for points, keep in ((walls, RETREAT_BACK_WALL_KEEP_M), (robots, RETREAT_BACK_ROBOT_KEEP_M), (boxes, RETREAT_BACK_BOX_KEEP_M)):
        for q in points:
            dx, dy = q[0] - pose['x'], q[1] - pose['y']
            behind, side = dx * bx + dy * by, -dx * by + dy * bx
            if behind > 0. and abs(side) < 0.25:
                room = min(room, behind - keep)
    back = max(0., min(back_m, room))
    if back_m > 0. and back < RETREAT_BACK_WALL_M:
        return {'ok': False, 'why': 'no_room_behind'}
    q0 = (pose['x'] + back * bx, pose['y'] + back * by)
    lines = []
    if door is not None:
        for point, tangent, normal in signs:
            lines += [(door, tuple(point)), (door, (point[0] - SIGN_DEPTH_M * normal[0], point[1] - SIGN_DEPTH_M * normal[1]))]

    def point_ok(p, wall_m, box_m, robot_m, zone_m, lane_m, door_m):
        if _min_dist(p, walls) < wall_m or _min_dist(p, boxes) < box_m or _min_dist(p, robots) < robot_m:
            return False
        if any(zone_distance(p, pt, t, n) < zone_m for pt, t, n in signs):
            return False
        if zone_rects and any(rect_distance(p, r) < zone_m for r in zone_rects):
            return False
        if door is not None:
            if math.hypot(p[0] - door[0], p[1] - door[1]) < door_m:
                return False
            if any(_segment_distance(p, a, b)[0] < lane_m for a, b in lines):
                return False
        return True
    best = None
    steps = int(RETREAT_REACH_M / RETREAT_GRID_M)
    for i in range(-steps, steps + 1):
        for j in range(-steps, steps + 1):
            p = (q0[0] + i * RETREAT_GRID_M, q0[1] + j * RETREAT_GRID_M)
            d = math.hypot(p[0] - q0[0], p[1] - q0[1])
            if d < 0.3 or d > RETREAT_REACH_M or (best is not None and d >= best[0]):
                continue
            if not point_ok(p, RETREAT_WALL_M, RETREAT_BOX_M, RETREAT_ROBOT_M, RETREAT_ZONE_M, RETREAT_LANE_M, RETREAT_DOOR_M):
                continue
            n = max(2, int(d / 0.05))
            way = [(q0[0] + (p[0] - q0[0]) * k / n, q0[1] + (p[1] - q0[1]) * k / n) for k in range(n + 1)]
            # the way is judged by the clearances of a leg, not by the lanes: only the end point has to be off the lines
            if not allow_exit:
                if all(_min_dist(w, walls) >= RETREAT_LEG_WALL_M and _min_dist(w, boxes) >= RETREAT_LEG_BOX_M and _min_dist(w, robots) >= leg_robot_m
                       and all(zone_distance(w, pt, t, nn) >= RETREAT_LEG_ZONE_M for pt, t, nn in signs)
                       and (not zone_rects or all(rect_distance(w, r) >= RETREAT_LEG_ZONE_M for r in zone_rects)) for w in way):
                    best = (d, p)
            else:
                if (all(_min_dist(w, walls) >= RETREAT_LEG_WALL_M and _min_dist(w, robots) >= leg_robot_m for w in way)
                        and all(_exit_ok([math.hypot(w[0] - b[0], w[1] - b[1]) for w in way], RETREAT_LEG_BOX_M) for b in boxes)
                        and all(_exit_ok([_signed_zone_distance(w, pt, t, nn) for w in way], RETREAT_LEG_ZONE_M) for pt, t, nn in signs)
                        and all(_exit_ok([_signed_rect_distance(w, r) for w in way], RETREAT_LEG_ZONE_M) for r in zone_rects)):
                    best = (d, p)
    if best is None:
        return {'ok': False, 'why': 'no_parking_point', 'back_m': round(back, 3)}
    d, p = best
    bearing = math.atan2(p[1] - q0[1], p[0] - q0[0])
    turn = math.atan2(math.sin(bearing - yaw), math.cos(bearing - yaw))
    return {'ok': True, 'back_m': round(back, 3), 'turn_deg': round(math.degrees(turn), 1), 'drive_m': round(d, 3), 'target': (round(p[0], 3), round(p[1], 3)),
            'after_back': (round(q0[0], 3), round(q0[1], 3))}


# -- the team ledger ------------------------------------------------------------------------------------------------------------------------------------------

def rotate(v, yaw):
    c, s = math.cos(yaw), math.sin(yaw)
    return (c * v[0] - s * v[1], s * v[0] + c * v[1])


def set_down_entry(frame0, own_arena, own_fresh, carry_pose, zone, segments):
    """What a robot tells the team when the release of its carry at a sign is over. frame0: the arena pose (x, y, yaw) of the list frame of this look-around. own_arena: the last
    ceiling-camera pose (x, y, yaw, arena frame); own_fresh: that reading is recent enough. carry_pose: the carry's own estimate (x, y, yaw, list frame), used when the reading is not
    fresh. zone: the set-down point of the sign as this robot read it (dict with x, y; list frame) or None. segments: the wall faces (list frame).
    -> {'box': (x, y) arena, 'source': 'ceiling' | 'dead_reckoned', 'point': (x, y) arena | None, 'normal': (x, y) arena | None}"""
    if own_fresh:
        pose, source = {'x': own_arena[0], 'y': own_arena[1], 'yaw': own_arena[2]}, 'ceiling'
    else:
        xy = from_frame((carry_pose['x'], carry_pose['y']), frame0)
        pose, source = {'x': xy[0], 'y': xy[1], 'yaw': carry_pose['yaw'] + frame0[2]}, 'dead_reckoned'
    point = normal = None
    if zone is not None:
        axes = wall_axes((zone['x'], zone['y']), segments)
        if axes is not None:
            point = from_frame((zone['x'], zone['y']), frame0)
            normal = rotate(axes[1], frame0[2])
    return {'box': box_set_down(pose), 'source': source, 'point': point, 'normal': normal}


def delivered_matches(entries, boxes, near_m=DELIVERED_NEAR_M):
    """--skip-delivered: the list entries that are boxes the team ledger says were set down at a sign. entries: [{'x', 'y', ...}] (list frame, the robot's own look-around); boxes: {sign: [(x, y)]} the ledger in the
    same frame (ledger_in_list_frame()[0]). -> {entry index: {'sign', 'xy' (the ledger box), 'gap_m'}} for every entry within near_m of a ledger box (the nearest one names the sign). Pure; nothing else is read."""
    out = {}
    for i, e in enumerate(entries or ()):
        best = None
        for sign, pts in (boxes or {}).items():
            for bx, by in pts:
                gap = math.hypot(e['x'] - bx, e['y'] - by)
                if best is None or gap < best['gap_m']:
                    best = {'sign': sign, 'xy': [round(float(bx), 3), round(float(by), 3)], 'gap_m': round(gap, 3)}
        if best is not None and best['gap_m'] <= near_m:
            out[i] = best
    return out


def ledger_in_list_frame(led, frame0):
    """The ledger for the robot whose list frame is `frame0`: ({sign: [(x, y)]} boxes, [(point, tangent, normal)] of the signs the team has located, all in that list frame)."""
    boxes = {sign: [to_frame_xy(b['xy'], frame0) for b in lst] for sign, lst in led['boxes'].items()}
    signs = []
    for g in led['signs'].values():
        n = rotate(g['normal'], -frame0[2])
        signs.append((to_frame_xy(g['point'], frame0), (-n[1], n[0]), n))
    return boxes, signs


def ledger_boxes_in_list_frame(led, frame0):
    """Flat list [(x, y)] of every box the team ledger knows was delivered at any sign, in list frame `frame0`."""
    return [to_frame_xy(b['xy'], frame0) for lst in led['boxes'].values() for b in lst]

def ledger(shared):
    """The team's record of what lies where at the wall signs, in the arena (ceiling) frame: {'boxes': {sign: [{'rid', 'xy', 't', 'source'}]}, 'signs': {sign: {'point', 'normal'}}}."""
    return shared.setdefault('placed', {'boxes': {}, 'signs': {}})


def record_set_down(shared, sign, rid, xy, t, source, point=None, normal=None):
    """A release is over: the box lies at `xy` (arena frame). `point`, `normal`: the set-down point of the sign and the wall normal (arena frame) when known."""
    led = ledger(shared)
    led['boxes'].setdefault(sign, []).append({'rid': rid, 'xy': [round(float(xy[0]), 3), round(float(xy[1]), 3)], 't': round(float(t), 1), 'source': source})
    if point is not None and normal is not None:
        led['signs'][sign] = {'point': [round(float(point[0]), 3), round(float(point[1]), 3)], 'normal': [round(float(normal[0]), 4), round(float(normal[1]), 4)]}


def box_colour_key(kind):
    """Visual box colour shared by survey, held-check and dropped-ledger ('red' for red/green, 'cyan' for cyan/blue, else None)."""
    if not kind:
        return None
    k = str(kind).lower()
    if k in ('red', 'green'):
        return 'red'
    if k in ('cyan', 'blue'):
        return 'cyan'
    return k


def pickup_box_xy(pose, ahead_m=PICKUP_AHEAD_M):
    """Arena-frame position of the grasped box from the robot's measured pose {'x','y','yaw'} or (x, y, yaw)."""
    if isinstance(pose, dict):
        x, y, yaw = float(pose['x']), float(pose['y']), float(pose['yaw'])
    else:
        x, y, yaw = float(pose[0]), float(pose[1]), float(pose[2])
    return (x + ahead_m * math.cos(yaw), y + ahead_m * math.sin(yaw))


def dropped_ledger(shared):
    """--dropped-ledger: the boxes robots lost while carrying, arena frame: [{'rid', 'xy', 't', 'source'}]. Kept apart from ledger() (the set-down boxes at the signs that --place-aside and --end-retreat read)."""
    return shared.setdefault('dropped', [])


def record_dropped(shared, rid, pose, t, source, *, kind=None, world_t=None):
    """A robot lost its box while carrying: it lies DROPPED_AHEAD_M in front of the robot (pose: x, y, yaw in the arena frame). -> the entry."""
    entry = {'rid': rid, 'xy': [round(pose['x'] + DROPPED_AHEAD_M * math.cos(pose['yaw']), 3), round(pose['y'] + DROPPED_AHEAD_M * math.sin(pose['yaw']), 3)],
             't': round(float(t), 1), 'source': source}
    if kind is not None or world_t is not None:
        seq = int(shared.get('dropped_seq', 0)) + 1
        shared['dropped_seq'] = seq
        entry['id'] = seq
        if kind is not None:
            entry['kind'] = box_colour_key(kind)
        if world_t is not None:
            wt = round(float(world_t), 1)
            entry['world_t'] = wt
            entry['seen_t'] = wt
        entry['empty_looks'] = 0
    dropped_ledger(shared).append(entry)
    return entry


def record_stray(shared, rid, pose, t, source, *, kind=None, world_t=None):
    """--zone-route-obstacles: a carry ended short of its zone (not_at_zone) and the box was set down where the robot stands: it lies SETDOWN_AHEAD_M in front of the robot (pose: x, y, yaw, arena frame). It goes into the
    dropped-box ledger (an obstacle of every later approach until a robot starts a carry of a box within DROPPED_CLEAR_M of it). -> the entry."""
    entry = {'rid': rid, 'xy': [round(v, 3) for v in box_set_down(pose)], 't': round(float(t), 1), 'source': source}
    if kind is not None or world_t is not None:
        seq = int(shared.get('dropped_seq', 0)) + 1
        shared['dropped_seq'] = seq
        entry['id'] = seq
        if kind is not None:
            entry['kind'] = box_colour_key(kind)
        if world_t is not None:
            wt = round(float(world_t), 1)
            entry['world_t'] = wt
            entry['seen_t'] = wt
        entry['empty_looks'] = 0
    dropped_ledger(shared).append(entry)
    return entry


def dropped_in_list_frame(shared, frame0):
    """The dropped boxes for the robot whose list frame is `frame0`: [(x, y)]."""
    return [to_frame_xy(e['xy'], frame0) for e in dropped_ledger(shared)]


def clear_dropped_near(shared, xy, radius=DROPPED_CLEAR_M, *, kind=None):
    """A robot starts a carry of the box at `xy` (arena frame): the entries within `radius` of it (and of the same colour when `kind` is given) are that box (picked up again) and go. -> the removed entries."""
    led = dropped_ledger(shared)
    ck = box_colour_key(kind) if kind is not None else None
    gone = [e for e in led if math.hypot(e['xy'][0] - xy[0], e['xy'][1] - xy[1]) <= radius
            and (ck is None or e.get('kind') is None or box_colour_key(e.get('kind')) == ck)]
    led[:] = [e for e in led if e not in gone]
    return gone


def clear_dropped_on_pickup(shared, *, measured_pose=None, picked_arena_xy=None, kind=None, radius=DROPPED_CLEAR_M, ahead_m=PICKUP_AHEAD_M):
    """--dropped-ledger-fix: clear matching-colour dropped-box entries when any robot picks up a box, preferring the robot's measured ceiling pose (box lies `ahead_m` in front of base) and falling back to `picked_arena_xy` only when no measured pose is available. -> (removed_entries, used_xy)."""
    xy = pickup_box_xy(measured_pose, ahead_m=ahead_m) if measured_pose is not None else (tuple(picked_arena_xy) if picked_arena_xy is not None else None)
    if xy is None:
        return [], None
    return clear_dropped_near(shared, xy, radius=radius, kind=kind), xy


def _wrap_rad(a):
    return math.atan2(math.sin(a), math.cos(a))


def _ray_clear_for_ledger(eye, target, walls, robots, blockers=()):
    """True when the line of sight from `eye` to `target` (same frame) is not occluded by known walls, other robots, or other floor boxes."""
    dx, dy = target[0] - eye[0], target[1] - eye[1]
    dist = math.hypot(dx, dy)
    if dist <= 1e-6:
        return False
    ux, uy = dx / dist, dy / dist
    for wx, wy in walls:
        rx, ry = wx - eye[0], wy - eye[1]
        along = rx * ux + ry * uy
        if 0.0 < along < dist - 0.12 and abs(-rx * uy + ry * ux) < LEDGER_WALL_BLOCK_M:
            return False
    for rxy in robots:
        if math.hypot(rxy[0] - eye[0], rxy[1] - eye[1]) <= 0.15:
            continue  # own body
        if math.hypot(rxy[0] - target[0], rxy[1] - target[1]) < LEDGER_ROBOT_NEAR_M:
            return False
        rx, ry = rxy[0] - eye[0], rxy[1] - eye[1]
        along = rx * ux + ry * uy
        if 0.0 < along < dist and abs(-rx * uy + ry * ux) < LEDGER_ROBOT_BLOCK_M:
            return False
    for bxy in blockers:
        rx, ry = bxy[0] - eye[0], bxy[1] - eye[1]
        along = rx * ux + ry * uy
        if 0.0 < along < dist - 0.10 and dist <= along * LEDGER_BOX_SHADOW_RATIO and abs(-rx * uy + ry * ux) < LEDGER_BOX_BLOCK_M:
            return False
    return True


def _entry_in_camera_view(entry, pose_arena, walls_arena, robots_arena, *, pan_rad=0.0, range_m=LEDGER_SURVEY_RANGE_M, half_view_rad=LEDGER_SURVEY_HALF_RAD, blockers=()):
    ex, ey = entry['xy'][0], entry['xy'][1]
    px, py, pyaw = float(pose_arena[0]), float(pose_arena[1]), float(pose_arena[2])
    c, s = math.cos(pyaw), math.sin(pyaw)
    dx, dy = ex - px, ey - py
    bx, by = dx * c + dy * s, -dx * s + dy * c
    dist = math.hypot(bx, by)
    if not (range_m[0] <= dist <= range_m[1]):
        return False
    if abs(_wrap_rad(math.atan2(by, bx) - pan_rad)) > half_view_rad:
        return False
    return _ray_clear_for_ledger((px, py), (ex, ey), walls_arena, robots_arena, blockers=blockers)


def dropped_entries_in_view(shared, pose_arena, walls_arena, robots_arena, *, pan_rad=0.0, range_m=LEDGER_NAV_RANGE_CARRY_M, half_view_rad=LEDGER_NAV_HALF_RAD):
    """Active dropped-ledger entries currently inside the unobstructed camera frustum of a robot at `pose_arena` (ceiling pose, arena frame)."""
    return [e for e in dropped_ledger(shared)
            if _entry_in_camera_view(e, pose_arena, walls_arena, robots_arena, pan_rad=pan_rad, range_m=range_m, half_view_rad=half_view_rad)]


def observe_dropped_camera(shared, pose_arena, seen_boxes_arena, walls_arena, robots_arena, world_t, *, pan_rad=0.0, range_m=LEDGER_SURVEY_RANGE_M, half_view_rad=LEDGER_SURVEY_HALF_RAD, frames_to_clear=1, match_m=LEDGER_OBS_MATCH_M):
    """--dropped-ledger-fix: update dropped-box ledger entries covered by a robot's own camera (arena frame, ceiling pose, known arena walls, ceiling robot positions; no true positions).
    `seen_boxes_arena`: [(kind, (x, y))] of box-coloured blobs seen on the floor by the own camera.
    Entries with a matching-colour sighting within `match_m` refresh `seen_t`; entries cleanly covered with no matching sighting increment `empty_looks` and expire at `frames_to_clear`.
    -> {'expired': [...], 'refreshed': [...]}."""
    led = dropped_ledger(shared)
    if not led:
        return {'expired': [], 'refreshed': []}
    norm_seen = [(box_colour_key(k), (float(xy[0]), float(xy[1]))) for k, xy in seen_boxes_arena]
    expired, refreshed = [], []
    wt = round(float(world_t), 1)
    for e in list(led):
        ex, ey = e['xy'][0], e['xy'][1]
        ek = box_colour_key(e.get('kind'))
        blockers = [bxy for ck, bxy in norm_seen
                    if not (math.hypot(bxy[0] - ex, bxy[1] - ey) <= match_m and (ek is None or ck is None or ck == ek))]
        if not _entry_in_camera_view(e, pose_arena, walls_arena, robots_arena, pan_rad=pan_rad, range_m=range_m, half_view_rad=half_view_rad, blockers=blockers):
            continue
        supported = any(math.hypot(bxy[0] - ex, bxy[1] - ey) <= match_m and (ek is None or ck is None or ck == ek)
                        for ck, bxy in norm_seen)
        if supported:
            e['seen_t'] = wt
            e['empty_looks'] = 0
            refreshed.append(e)
        else:
            e['empty_looks'] = int(e.get('empty_looks', 0)) + 1
            if e['empty_looks'] >= frames_to_clear:
                expired.append(e)
    if expired:
        led[:] = [e for e in led if e not in expired]
    return {'expired': expired, 'refreshed': refreshed}


def expire_dropped_by_robots(shared, robot_poses, world_t, *, occ_m=LEDGER_ROBOT_OCCUPIED_M, self_grace_s=LEDGER_SELF_GRACE_S):
    """--dropped-ledger-fix: expire entries whose floor coordinate is physically occupied by a robot measured by the ceiling cameras (the box was pushed away).
    `robot_poses`: {rid: (x, y, ...)} in arena frame. -> [(removed_entry, occupier_rid)]."""
    led = dropped_ledger(shared)
    if not led or not robot_poses:
        return []
    gone = []
    for e in list(led):
        ex, ey = e['xy'][0], e['xy'][1]
        created = float(e.get('world_t', e.get('t', 0.0)))
        occupier = None
        for r_id, rp in robot_poses.items():
            if r_id == e.get('rid') and float(world_t) - created < self_grace_s:
                continue
            if math.hypot(float(rp[0]) - ex, float(rp[1]) - ey) <= occ_m:
                occupier = r_id
                break
        if occupier is not None:
            gone.append((e, occupier))
    if gone:
        dead = {id(e) for e, _ in gone}
        led[:] = [e for e in led if id(e) not in dead]
    return gone


def expire_dropped_by_ttl(shared, world_t, ttl_s=LEDGER_TTL_S):
    """--dropped-ledger-fix: expire entries that have not been re-observed within `ttl_s` world seconds. -> removed entries."""
    led = dropped_ledger(shared)
    if not led:
        return []
    gone = [e for e in led if float(world_t) - float(e.get('seen_t', e.get('world_t', e.get('t', 0.0)))) > ttl_s]
    if gone:
        dead = {id(e) for e in gone}
        led[:] = [e for e in led if id(e) not in dead]
    return gone


# -- the way to the parking point --------------------------------------------------------------------------------------------------------------------------

class RetreatNav:
    """Tick-driven like carry_nav_v1.CarryNav (the runner drives it through return_or_stand_command): step(jpeg, posture) -> (wheels, seconds, arm level) or None when it is over;
    `outcome` is 'retreated', 'retreat_blocked' (a robot stands at the parking point when the drive would start) or 'no_retreat' (no room behind, no parking point, no pose).
    Every phase is planned from the pose measured then (the nominal pose when the ceiling cameras lost the robot): 'back' (rows of the back-off), 'turn' (a turn on the spot toward the parking
    point chosen at the start), 'drive' (the correction of the heading the turn left, then straight to the point), 'trim' (once, when the measured pose is more than RETREAT_TRIM_M from the point).
    The turn is a separate phase because the carry's turn unit (0.0885 rad per pulse) was measured with the box held: the empty robot turned 177 degrees as 213 (PL-F-P2_N03_S07 r2, 1.4 m drive
    after it ended 0.8 m off, 1.5 m from the door). The motion rows are the carry's (`kit`: carry_rows, carry_to_plan), the posture is held (level 0)."""

    def __init__(self, kit, pose, signs, door, walls, *, pose_source=None, others_source=None, boxes_source=None, arrival_check=False, back_m=RETREAT_BACK_M, need_signs=True, leg_robot_m=RETREAT_LEG_ROBOT_M, zone_rects=(), allow_exit=False):
        self.arrival_check = bool(arrival_check)
        self.leg_robot_m = leg_robot_m
        self.zone_rects, self.allow_exit = list(zone_rects), bool(allow_exit)
        self.back_m, self.need_signs = back_m, need_signs         # --park-door-clear: a robot that has no box in front of it does not back off first (back_m 0), and a box room without a located sign is planned too
        self.kit, self.pose, self.signs, self.door, self.walls = kit, dict(pose), list(signs), door, list(walls)
        self.pose_source, self.others_source, self.boxes_source = pose_source, others_source, boxes_source
        self.rows, self.arm, self.i = [], [], 0
        self.phase, self.outcome, self.finished = 'start', None, False
        self.plan, self.steps = None, []

    def _robots(self):
        return [tuple(r[:2]) for r in (self.others_source() or [])] if self.others_source is not None else []

    def _boxes(self):
        return [tuple(b[:2]) for b in (self.boxes_source() or [])] if self.boxes_source is not None else []

    def _end(self, outcome):
        self.outcome, self.finished = outcome, True

    def _extend(self, spec):
        rows, _, arm = self.kit.carry_rows(spec, level=0.)
        self.rows += rows
        self.arm += arm

    def _measured(self, nominal):
        measured = self.pose_source() if self.pose_source is not None else None
        return dict(measured) if measured is not None else dict(nominal)

    def _legs(self, pose):
        """(turn item, rest of the spec) of the way from `pose` to the parking point: carry_to_plan's 'back:0p,left:..,fwd:..'."""
        spec = self.kit.carry_to_plan(pose, list(self.plan['target']), [], stop_m=0.)['spec']
        items = [x for x in spec.split(',') if x and not x.startswith('back:0p')]
        turn = [x for x in items if x.split(':')[0] in ('left', 'right')]
        return (turn[0] if turn else None), [x for x in items if x not in turn], spec

    def _next(self):
        target = None if self.plan is None or not self.plan.get('ok') else self.plan['target']
        if self.phase == 'start':
            self.pose = self._measured(self.pose)
            self.plan = choose_retreat(self.pose, self.signs, self.door, self.walls, self._robots(), self._boxes(),
                                       **({} if self.back_m == RETREAT_BACK_M and self.need_signs else {'back_m': self.back_m, 'need_signs': self.need_signs}),
                                       **({} if self.leg_robot_m == RETREAT_LEG_ROBOT_M else {'leg_robot_m': self.leg_robot_m}),
                                       **({'zone_rects': self.zone_rects} if self.zone_rects else {}),
                                       **({'allow_exit': True} if self.allow_exit else {}))
            self.steps.append({'decision': 'retreat_plan', 'pose': {k: round(v, 3) for k, v in self.pose.items()}, 'plan': self.plan})
            if not self.plan['ok']:
                return self._end('no_retreat')
            self.phase = 'back'
            return self._extend(('back:%.3f,' % self.plan['back_m'] if self.plan['back_m'] > 0. else '') + 'pause:0.8')
        if self.phase == 'back':
            pose = self._measured(dict(self.pose, x=self.plan['after_back'][0], y=self.plan['after_back'][1]))
            if any(math.hypot(target[0] - r[0], target[1] - r[1]) < RETREAT_LEG_ROBOT_M for r in self._robots()):
                self.steps.append({'decision': 'retreat_drive_blocked', 'pose': {k: round(v, 3) for k, v in pose.items()}, 'robots': [list(r) for r in self._robots()]})
                return self._end('retreat_blocked')
            turn, _, spec = self._legs(pose)
            self.steps.append({'decision': 'retreat_turn', 'pose': {k: round(v, 3) for k, v in pose.items()}, 'target': list(target), 'spec': spec})
            self.phase = 'turn'
            self.turn_planned = turn
            return self._extend((turn + ',' if turn else '') + 'pause:0.8')
        if self.phase == 'turn':
            # the pose after the turn: measured, else the pose after the back-off turned toward the point
            nominal = dict(self.pose, x=self.plan['after_back'][0], y=self.plan['after_back'][1],
                           yaw=math.atan2(target[1] - self.plan['after_back'][1], target[0] - self.plan['after_back'][0]))
            pose = self._measured(nominal)
            _, rest, spec = self._legs(pose)
            self.steps.append({'decision': 'retreat_drive', 'pose': {k: round(v, 3) for k, v in pose.items()}, 'target': list(target), 'spec': spec})
            self.phase = 'drive'
            return self._extend(','.join(rest + ['pause:0.8']) if rest else 'pause:0.5')
        if self.phase == 'drive':
            pose = self.pose_source() if self.pose_source is not None else None
            if pose is not None and RETREAT_TRIM_M < math.hypot(target[0] - pose['x'], target[1] - pose['y']) <= 1.5 and not any(
                    math.hypot(target[0] - r[0], target[1] - r[1]) < RETREAT_LEG_ROBOT_M for r in self._robots()):
                items = [x for x in self.kit.carry_to_plan(dict(pose), list(target), [], stop_m=0.)['spec'].split(',') if x and not x.startswith('back:0p')]
                self.steps.append({'decision': 'retreat_trim', 'pose': {k: round(v, 3) for k, v in pose.items()}, 'target': list(target), 'spec': ','.join(items)})
                self.phase = 'trim'
                return self._extend(','.join(items + ['pause:0.5']))
        if self.arrival_check and target is not None:
            # --arrival-check: the retreat is over; is the robot where it was sent? (S19 r3 was not and said `retreated`.) No fresh pose: not judged, recorded.
            pose = self.pose_source() if self.pose_source is not None else None
            if pose is None:
                self.steps.append({'decision': 'retreat_arrival', 'verified': False, 'why': 'no fresh ceiling pose'})
            else:
                gap = math.hypot(target[0] - pose['x'], target[1] - pose['y'])
                self.steps.append({'decision': 'retreat_arrival', 'verified': True, 'ok': gap <= RETREAT_ARRIVE_M, 'gap_m': round(gap, 3), 'allowed_m': RETREAT_ARRIVE_M,
                                   'pose': {k: round(v, 3) for k, v in pose.items()}, 'target': list(target)})
                if gap > RETREAT_ARRIVE_M:
                    return self._end('not_retreated')
        self._end('retreated')

    def step(self, jpeg, posture):
        while self.i >= len(self.rows) and not self.finished:
            self._next()
        if self.finished:
            return None
        row, level = self.rows[self.i], self.arm[self.i]
        self.i += 1
        return row[0], row[1], level

    def record(self):
        return {'goal': 'retreat', 'outcome': self.outcome, 'phase': self.phase, 'steps': self.steps, 'rows_issued': self.i, 'rows_planned': len(self.rows)}
