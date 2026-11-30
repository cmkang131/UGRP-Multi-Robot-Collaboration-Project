"""Tests for --zone-approach-fix, --zone-search-fix and --zone-fail-decide (DEFAULT off; 20261121-door task 7). No simulator, no LLM, no network.

Recorded checkpoint defects (20261121-door/main/a, commit 374eb57):
  1. Defect 1 — RUN-05, scene P2R_N03_S07, r1 (carry 2, zone_sign12):
     - After arrival_check ok past door_1 (3.05, -1.10), r1 stood at W(3.674, -0.946), 2.318 m from
       zone_sign12 drop W(3.869, -3.255) (2.637 m from sign12 wall W(3.9, -3.572)).
     - r3 was returning from sign12 along W(3.65, -2.53) -> W(3.77, -2.12), directly on the ray r1->sign12
       (perp = -0.001..-0.10 m); 18 obstacle points = 9 (r2) + 9 (r3).
     - _zone_plan hit zone_route_no_way (detour=True, but length(wp, dest) <= 2.3 + 0.05) and fell back to
       straight fwd:0.020 (2 cm).
     - r3 occluded sign12 during zone_close & zone_close_sweep; _retry_zone_look backed r1 AWAY twice
       (W(3.640, -0.614) -> W(3.610, -0.261), 3.325 m from sign12 wall > ZONE_CLOSE_FAR_M 3.3 m), rejecting
       13 clear whole-card sightings as too_far -> zone_unconfirmed (retry_limit) ending r1 holding the box.
  2. Defect 2 — RUN-07, scene P2R_N03_S12, r3 (carry 1, zone_sign11):
     - r3 carried cyan_2 into destination room D1 ([3.05, 6.0] x [-3.6, 1.45]), dropped it at W(4.435, -0.514),
       and re-grasped it inside D1 at pickup_pose W(4.348, -0.636).
     - CarryNav had no destination-room check and drove r3 BACK through door_1 into box room B1
       (W(2.458, -1.061) -> W(1.786, -0.969)), where no signs exist.
     - plan_sidestep found hidden wall points through the narrow doorway (r1 at W(3.67, -1.02)) but all 6
       perpendicular candidates inside B1 had revealed=0 -> zone_not_seen_from_door ending r3 holding the box.

Run:  python3 -B -m unittest discover -s tests -p 'test_zone_retry.py' -v
"""
import sys
sys.dont_write_bytecode = True

import argparse
import importlib.util
import inspect
import json
import math
import subprocess
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_gatefail_fix as G  # noqa: E402
import door_traffic_scenarios as DTS  # noqa: E402
import scripts.run_team_carry as TEAM  # noqa: E402
from harness import carry_nav_v1 as NM  # noqa: E402
from harness import exec_opt  # noqa: E402
from scripts import run_grasp_act_student as solo  # noqa: E402

DOOR = (3.05, -1.10)
DEST_RECT = (3.10, 5.95, -3.55, 1.40)  # D1 [3.05, 6.0] x [-3.6, 1.45] inset by 0.05 m
DEST_POLY = [(DEST_RECT[0], DEST_RECT[2]), (DEST_RECT[1], DEST_RECT[2]),
             (DEST_RECT[1], DEST_RECT[3]), (DEST_RECT[0], DEST_RECT[3])]

# Recorded Defect 1 numbers (RUN-05, P2R_N03_S07, r1, arena frame)
S07_R1_PASS = {'x': 3.674, 'y': -0.946, 'yaw': 0.165}
S07_SIGN12_DROP = (3.869, -3.255)
S07_SIGN12_WALL = (3.90, -3.572)
S07_R2_POS = (0.39, 0.41)
S07_R3_BLOCK = (3.731, -2.253)    # t=490 s directly on r1 -> sign12
S07_R3_PAUSE = (3.771, -2.118)    # t=495 s perp = -0.002 m on r1 -> sign12

# Recorded Defect 2 numbers (RUN-07, P2R_N03_S12, r3, arena frame)
S12_R3_REGRASP = {'x': 4.348, 'y': -0.636, 'yaw': 0.896}
S12_R3_AFTER_HELD = {'x': 4.098, 'y': -0.949, 'yaw': 0.896}
S12_SIGN11_DROP = (5.67, 0.60)
S12_SIGN11_WALL = (5.972, 0.60)
S12_R1_AT_DOOR = (3.671, -1.020)
S12_R2_POS = (1.625, -2.841)


def load_at_commit(commit, relpath):
    try:
        src = subprocess.run(['git', 'show', f'{commit}:{relpath}'], cwd=HERE.parent,
                             capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    spec = importlib.util.spec_from_loader(f'ref_{commit}_{Path(relpath).stem}', loader=None)
    mod = importlib.util.module_from_spec(spec)
    exec(compile(src, f'{relpath}@{commit}', 'exec'), mod.__dict__)
    return mod


class OccludingPlaces(G.Places):
    """Fake place memory where sign sightings depend on geometric LOS clear of walls and robots, and range <= 3.3 m for close."""

    def __init__(self, sign_drop, sign_wall, walls, robots_fn, *, close_max_m=3.3, scan_max_m=5.0, always_miss_close=False, always_miss_scan=False):
        super().__init__()
        self.sign_drop = sign_drop
        self.sign_wall = sign_wall
        self.walls_xy = [(w[0], w[1]) for w in walls]
        self.robots_fn = robots_fn
        self.close_max_m = close_max_m
        self.scan_max_m = scan_max_m
        self.always_miss_close = always_miss_close
        self.always_miss_scan = always_miss_scan
        self.seen_by_phase = {}

    def observe_zone(self, jpeg, posture, colour, pose=(0., 0., 0.), phase='zone_scan', held_kind=None, close=False):
        if close and self.always_miss_close:
            return
        if not close and self.always_miss_scan:
            return
        px, py = pose[0], pose[1]
        dist = math.hypot(self.sign_wall[0] - px, self.sign_wall[1] - py)
        limit = self.close_max_m if close else self.scan_max_m
        if dist > limit:
            return
        # Check wall occlusion and robot occlusion along eye -> sign_wall
        if not NM._segment_clear((px, py), self.sign_wall, self.walls_xy, 0.12, start_skip=0.05, end_skip=0.12):
            return
        robots = self.robots_fn() or []
        if not NM._segment_clear((px, py), self.sign_wall, robots, NM.SIDESTEP_ROBOT_R_M, start_skip=0.10, end_skip=0.10):
            return
        self.seen_by_phase[phase] = {'kind': 'zone_' + colour, 'x': self.sign_drop[0], 'y': self.sign_drop[1], 'points': 90, 'spread_m': [0.0, 0.0]}

    def zone(self, colour, phase=None):
        return self.seen_by_phase.get(phase)


class FakeBrain:
    sends_messages = True

    def __init__(self, answers):
        self.answers, self.decisions, self.told = list(answers), [], []

    def tell(self, rid, facts):
        self.told.append((rid, facts))

    def decide(self, rid, now_s, point, options):
        self.decisions.append((round(now_s, 1), point, [o['key'] for o in options]))
        return {'option': self.answers.pop(0) if self.answers else 'wait', 'wait_s': 0.0, 'sent': [], 'calls': 1}

    def poll(self, rid, now_s):
        return False


def drive_with_zone_miss(nav, body, answers, limit=30000):
    """Step CarryNav kinematically, feeding `answers` ('retry', 'put_down', None) whenever phase == 'zone_miss'."""
    asked = []
    for _ in range(limit):
        if nav.phase == 'zone_miss' and not nav.finished and nav.miss_answer is None and answers:
            ans = answers.pop(0)
            if ans == 'retry':
                asked.append(('retry', nav.zone_fail_reason, nav.zone_fail_retries, nav.retry_zone()))
            elif ans == 'put_down':
                asked.append(('put_down', nav.zone_fail_reason, nav.zone_fail_retries, nav.put_down()))
        row = nav.step(b'', {})
        if row is None:
            return asked
        body.move(row[0])
    raise AssertionError('nav did not finish (phase=%s, outcome=%s)' % (nav.phase, nav.outcome))


class Defect1S07ZoneApproachFix(unittest.TestCase):
    """Defect 1 (RUN-05, P2R_N03_S07, r1): zone_route_no_way 2 cm move + backing away past 3.3 m -> zone_unconfirmed."""

    def make_nav(self, *, approach_fix, fail_decide=False, r3_pos=S07_R3_BLOCK, always_miss_close=False):
        walls = G.arena_walls()
        robots_state = {'list': [S07_R2_POS, r3_pos]}
        places = OccludingPlaces(S07_SIGN12_DROP, S07_SIGN12_WALL, walls, lambda: robots_state['list'],
                                 always_miss_close=always_miss_close)
        # Sign12 was already seen from the door during zone_scan:
        places.seen_by_phase['zone_scan'] = {'kind': 'zone_sign12', 'x': S07_SIGN12_DROP[0], 'y': S07_SIGN12_DROP[1], 'points': 90, 'spread_m': [0.0, 0.0]}
        body = G.Body(S07_R1_PASS['x'], S07_R1_PASS['y'], S07_R1_PASS['yaw'])
        nav = NM.CarryNav(solo, places, body.pose(), [], 'zone_sign12', held_kind='red',
                          zone_confirm_close=True, zone_close_fix=True, zone_close_far=True)
        nav.set_arena(G.door_dict(), walls)
        nav.pose_source = body.pose
        nav.others_source = lambda: list(robots_state['list'])
        nav.zone_route_avoid = True
        nav.arrival_check = True
        nav.zone_miss_decide = True
        nav.zone_approach_fix = approach_fix
        nav.zone_fail_decide = fail_decide
        if approach_fix:
            nav.dest_room_corners = list(DEST_POLY)
        nav._extend('arm:far')
        nav.i = len(nav.rows)
        nav.phase = 'scan'
        return nav, body, robots_state, places

    def test_reproduces_recorded_defect1_with_switch_off(self):
        """With --zone-approach-fix OFF: reproduces zone_route_no_way, ~2 cm fwd, backing away past 3.3 m, and zone_unconfirmed."""
        nav, body, _, _ = self.make_nav(approach_fix=False, r3_pos=S07_R3_PAUSE)
        G.run_nav(nav, body)
        decisions = [s['decision'] for s in nav.steps]
        self.assertIn('zone_route_no_way', decisions)
        go_step = next(s for s in nav.steps if s['decision'] == 'go_to_zone')
        self.assertIn('fwd:0.0', go_step['spec'])
        backoffs = [s for s in nav.steps if s['decision'] == 'back_off_and_reobserve_zone']
        self.assertEqual(len(backoffs), 2)
        # Backing away increased distance to sign12 beyond 3.3 m:
        d0 = math.hypot(S07_R1_PASS['x'] - S07_SIGN12_WALL[0], S07_R1_PASS['y'] - S07_SIGN12_WALL[1])
        d2 = math.hypot(backoffs[-1]['view_xy'][0] - S07_SIGN12_WALL[0], backoffs[-1]['view_xy'][1] - S07_SIGN12_WALL[1])
        self.assertLess(d0, 2.7)
        self.assertGreater(d2, 3.3)
        self.assertEqual(nav.outcome, 'zone_unconfirmed')

    def test_with_zone_approach_fix_picks_angled_standoff_around_r3_and_delivers(self):
        """With --zone-approach-fix ON: picks clear angled stand-off around r3 with unobstructed LOS to sign12 and delivers at_zone."""
        nav, body, _, _ = self.make_nav(approach_fix=True, r3_pos=S07_R3_PAUSE)
        G.run_nav(nav, body)
        decisions = [s['decision'] for s in nav.steps]
        self.assertIn('zone_route_alt', decisions)
        alt = next(s for s in nav.steps if s['decision'] == 'zone_route_alt')
        self.assertTrue(alt['los_clear'])
        self.assertLessEqual(math.hypot(alt['target'][0] - S07_SIGN12_DROP[0], alt['target'][1] - S07_SIGN12_DROP[1]),
                             math.hypot(S07_R1_PASS['x'] - S07_SIGN12_DROP[0], S07_R1_PASS['y'] - S07_SIGN12_DROP[1]) + 1e-3)
        self.assertNotIn('back_off_and_reobserve_zone', decisions)
        self.assertEqual(nav.outcome, 'at_zone')

    def test_retry_zone_look_never_backs_away_from_seen_sign(self):
        """Even when close sweep fails, _retry_zone_look moves laterally/closer and NEVER increases distance to the seen sign."""
        nav, body, _, _ = self.make_nav(approach_fix=True, fail_decide=False, r3_pos=S07_R3_PAUSE, always_miss_close=True)
        G.run_nav(nav, body)
        decisions = [s['decision'] for s in nav.steps]
        self.assertNotIn('back_off_and_reobserve_zone', decisions)
        reobs = [s for s in nav.steps if s['decision'] == 'reobserve_zone_toward']
        self.assertGreaterEqual(len(reobs), 1)
        for st in reobs:
            self.assertLessEqual(st['dist_after_m'], st['dist_before_m'] + 1e-3)

    def test_zone_plan_never_backs_up_when_closer_than_stop_m(self):
        """When robot is already 1.8 m from seen sign (< stop_m 2.3 m), _zone_plan does NOT plan 'back:...'."""
        nav, body, _, _ = self.make_nav(approach_fix=True, r3_pos=(5.5, 0.5))
        nav.pose = {'x': 3.85, 'y': -1.45, 'yaw': -math.pi / 2}  # 1.805 m from S07_SIGN12_DROP
        plan = nav._zone_plan(list(S07_SIGN12_DROP), 2.3)
        self.assertNotIn(',back:', plan['spec'])

    def test_ignores_ledger_and_camera_points_once_when_blocked(self):
        """When ledger or camera points block every zone approach / retry viewpoint, ignores each once like --robot-points-fix."""
        nav, body, _, _ = self.make_nav(approach_fix=True, r3_pos=(0.5, -2.0))
        # Ring of dropped-ledger ghost points around r1 blocking every set-down route to sign12:
        ring = [(S07_R1_PASS['x'] + 0.50 * math.cos(a), S07_R1_PASS['y'] + 0.50 * math.sin(a))
                for a in [k * math.pi / 8 for k in range(16)]]
        nav.dropped_source = lambda: list(ring)
        nav._zone_plan(list(S07_SIGN12_DROP), stop_m=None)
        self.assertTrue(nav.zone_ledger_ignored)
        self.assertIn('zone_route_retry_without_ledger', [s['decision'] for s in nav.steps])

        # Camera obstacle points blocking every retry viewpoint -> ignored once!
        nav2, body2, _, _ = self.make_nav(approach_fix=True, r3_pos=(0.5, -2.0), always_miss_close=True)
        nav2.zone_seen['from_door'] = {'kind': 'zone_sign12', 'x': S07_SIGN12_DROP[0], 'y': S07_SIGN12_DROP[1], 'points': 90}
        for k in range(24):
            a = k * math.pi / 12
            qx, qy = S07_R1_PASS['x'] + 0.50 * math.cos(a), S07_R1_PASS['y'] + 0.50 * math.sin(a)
            nav2.places.obstacles[(round(qx / .05), round(qy / .05))] = (qx, qy, 0.5, S07_R1_PASS['x'], S07_R1_PASS['y'], 'at_door_1')
        nav2.phase = 'zone_near'
        nav2._retry_zone_look()
        self.assertTrue(nav2.zone_camera_ignored)
        self.assertIn('zone_retry_without_camera_points', [s['decision'] for s in nav2.steps])


class Defect2S12ZoneSearchFix(unittest.TestCase):
    """Defect 2 (RUN-07, P2R_N03_S12, r3): regrasp in D1 crossed back into B1 + sidestep exhausted -> zone_not_seen_from_door."""

    def make_regrasp_nav(self, *, search_fix, fail_decide=False):
        walls = G.arena_walls()
        # Recorded RUN-07 r1 positions: in B1 at (-0.172, -1.914) while r3 crosses door_1 into B1 (t=385 s),
        # then standing right behind door_1 in D1 at (3.671, -1.020) when r3 scans from B1 (t=455 s).
        body = G.Body(S12_R3_AFTER_HELD['x'], S12_R3_AFTER_HELD['y'], S12_R3_AFTER_HELD['yaw'])
        def robots_fn():
            r1_pos = S12_R1_AT_DOOR if body.x < DOOR[0] else (-0.172, -1.914)
            return [r1_pos, S12_R2_POS]
        places = OccludingPlaces(S12_SIGN11_DROP, S12_SIGN11_WALL, walls, robots_fn)
        nav = NM.CarryNav(solo, places, body.pose(), [], 'zone_sign11', held_kind='cyan',
                          zone_confirm_close=True, zone_close_fix=True, zone_close_far=True)
        nav.set_arena(G.door_dict(), walls)
        nav.pose_source = body.pose
        nav.others_source = robots_fn
        nav.zone_route_avoid = True
        nav.arrival_check = True
        nav.zone_miss_decide = True
        nav.zone_search_fix = search_fix
        nav.zone_approach_fix = search_fix
        nav.zone_fail_decide = fail_decide
        if search_fix:
            nav.dest_room_corners = list(DEST_POLY)
            nav.already_in_dest_room = True
        return nav, body, robots_fn

    def test_reproduces_recorded_defect2_with_switch_off(self):
        """With --zone-search-fix OFF: r3 starting in D1 crosses BACK through door_1 into B1 and ends zone_not_seen_from_door."""
        nav, body, _ = self.make_regrasp_nav(search_fix=False)
        G.run_nav(nav, body)
        self.assertLess(body.x, DOOR[0])  # crossed back into box room B1!
        self.assertEqual(nav.outcome, 'zone_not_seen_from_door')
        self.assertIn('zone_not_seen_no_sidestep', [s['decision'] for s in nav.steps])

    def test_with_zone_search_fix_stays_in_dest_room_and_delivers(self):
        """With --zone-search-fix ON: r3 detects it is already in D1, skips crossing into B1, scans D1, finds sign11, and delivers."""
        nav, body, _ = self.make_regrasp_nav(search_fix=True)
        G.run_nav(nav, body)
        self.assertGreater(body.x, DOOR[0])  # stayed in D1!
        self.assertIn('already_in_dest_room_skip_door', [s['decision'] for s in nav.steps])
        self.assertEqual(nav.outcome, 'at_zone')

    def test_viewpoint_search_exhausts_room_viewpoints_when_sidestep_fails(self):
        """Even inside D1 when plan_sidestep yields None (e.g., sign hidden by grazing/range or blocker geometry),
        plan_zone_viewpoint explores distinct clear viewpoints across D1 until the sign is seen."""
        walls = G.arena_walls()
        # Start near door in D1; sign11 is at (5.972, 0.60); place another robot right on the doorway->sign11 line
        # AND make sign only readable from east half (x > 4.6) so door scan + look_again_inside miss it.
        body = G.Body(3.65, -1.10, 0.0)

        class EastOnlyPlaces(G.Places):
            def __init__(self):
                super().__init__()
                self.seen_by_phase = {}
                self.scan_poses = []

            def observe_zone(self, jpeg, posture, colour, pose=(0., 0., 0.), phase='zone_scan', held_kind=None, close=False):
                if phase == 'zone_scan':
                    self.scan_poses.append((round(pose[0], 2), round(pose[1], 2)))
                # Visible only once robot moves into the eastern / northern quadrant of D1 (x >= 4.4 and y >= -0.8)
                if pose[0] >= 4.4 and pose[1] >= -0.8:
                    self.seen_by_phase[phase] = {'kind': 'zone_' + colour, 'x': S12_SIGN11_DROP[0], 'y': S12_SIGN11_DROP[1], 'points': 90, 'spread_m': [0.0, 0.0]}

            def zone(self, colour, phase=None):
                return self.seen_by_phase.get(phase)

        places = EastOnlyPlaces()
        nav = NM.CarryNav(solo, places, body.pose(), [], 'zone_sign11', held_kind='cyan',
                          zone_confirm_close=True, zone_close_fix=True, zone_close_far=True)
        nav.set_arena(G.door_dict(), walls)
        nav.pose_source = body.pose
        nav.others_source = lambda: [(1.0, -1.0)]   # no robot in D1 -> plan_sidestep finds 0 hidden points and returns None!
        nav.zone_search_fix = True
        nav.zone_approach_fix = True
        nav.zone_route_avoid = True
        nav.dest_room_corners = list(DEST_POLY)
        nav._extend('arm:far')
        nav.i = len(nav.rows)
        nav.phase = 'pass'
        G.run_nav(nav, body)
        decisions = [s['decision'] for s in nav.steps]
        self.assertIn('zone_not_seen_viewpoint', decisions)
        self.assertEqual(nav.outcome, 'at_zone')


class ZoneFailDecideLLMMode(unittest.TestCase):
    """Part 2(b) (--zone-fail-decide): in LLM mode, zone_unconfirmed & zone_not_seen_from_door return to planner decision, never ending the robot."""

    def test_zone_unconfirmed_returns_to_decision_and_succeeds_on_retry(self):
        walls = G.arena_walls()
        blocker = {'active': True}
        places = OccludingPlaces(S07_SIGN12_DROP, S07_SIGN12_WALL, walls,
                                 lambda: [S07_R2_POS, S07_R3_PAUSE] if blocker['active'] else [S07_R2_POS],
                                 always_miss_close=True)
        places.seen_by_phase['zone_scan'] = {'kind': 'zone_sign12', 'x': S07_SIGN12_DROP[0], 'y': S07_SIGN12_DROP[1], 'points': 90, 'spread_m': [0.0, 0.0]}
        body = G.Body(S07_R1_PASS['x'], S07_R1_PASS['y'], S07_R1_PASS['yaw'])
        nav = NM.CarryNav(solo, places, body.pose(), [], 'zone_sign12', held_kind='red',
                          zone_confirm_close=True, zone_close_fix=True, zone_close_far=True)
        nav.set_arena(G.door_dict(), walls)
        nav.pose_source = body.pose
        nav.others_source = lambda: [S07_R2_POS, S07_R3_PAUSE] if blocker['active'] else [S07_R2_POS]
        nav.zone_route_avoid = True
        nav.zone_approach_fix = True
        nav.arrival_check = True
        nav.zone_miss_decide = True
        nav.zone_fail_decide = True
        nav.dest_room_corners = list(DEST_POLY)
        nav._extend('arm:far')
        nav.i = len(nav.rows)
        nav.phase = 'scan'
        # Step until it enters zone_miss for zone_unconfirmed:
        for _ in range(20000):
            row = nav.step(b'', {})
            if nav.phase == 'zone_miss':
                break
            body.move(row[0])
        self.assertEqual((nav.phase, nav.finished, nav.outcome, nav.zone_fail_reason), ('zone_miss', False, None, 'zone_unconfirmed'))
        # Now the sign becomes readable; planner chooses retry -> succeeds at_zone!
        places.always_miss_close = False
        blocker['active'] = False
        self.assertTrue(nav.retry_zone())
        G.run_nav(nav, body)
        self.assertEqual(nav.outcome, 'at_zone')
        self.assertIn('zone_fail_retry', [s['decision'] for s in nav.steps])

    def test_zone_unconfirmed_exhausts_bounded_retries_puts_box_down_and_continues(self):
        walls = G.arena_walls()
        places = OccludingPlaces(S07_SIGN12_DROP, S07_SIGN12_WALL, walls, lambda: [S07_R2_POS], always_miss_close=True)
        places.seen_by_phase['zone_scan'] = {'kind': 'zone_sign12', 'x': S07_SIGN12_DROP[0], 'y': S07_SIGN12_DROP[1], 'points': 90, 'spread_m': [0.0, 0.0]}
        body = G.Body(S07_R1_PASS['x'], S07_R1_PASS['y'], S07_R1_PASS['yaw'])
        nav = NM.CarryNav(solo, places, body.pose(), [], 'zone_sign12', held_kind='red',
                          zone_confirm_close=True, zone_close_fix=True, zone_close_far=True)
        nav.set_arena(G.door_dict(), walls)
        nav.pose_source = body.pose
        nav.others_source = lambda: [S07_R2_POS]
        nav.zone_route_avoid = True
        nav.zone_approach_fix = True
        nav.arrival_check = True
        nav.zone_miss_decide = True
        nav.zone_fail_decide = True
        nav.dest_room_corners = list(DEST_POLY)
        nav._extend('arm:far')
        nav.i = len(nav.rows)
        nav.phase = 'scan'
        asked = drive_with_zone_miss(nav, body, ['retry', 'retry'])
        self.assertEqual(len(asked), NM.ZONE_FAIL_DECIDE_MAX)
        self.assertEqual(nav.zone_fail_retries, NM.ZONE_FAIL_DECIDE_MAX)
        # Box is put down (arm lowered, outcome not_at_zone -> awaits_next True, robot continues to next carry!)
        self.assertEqual((nav.finished, nav.outcome), (True, 'not_at_zone'))
        self.assertTrue(solo.awaits_next(nav.outcome, True))
        self.assertIn('zone_unconfirmed_put_down', [s['decision'] for s in nav.steps])

    def test_zone_not_seen_returns_to_decision_retry_putdown_and_bounded_fallback(self):
        walls = G.arena_walls()
        for mode in ('put_down', 'exhaust'):
            with self.subTest(mode=mode):
                places = OccludingPlaces(S12_SIGN11_DROP, S12_SIGN11_WALL, walls, lambda: [S12_R2_POS], always_miss_scan=True)
                body = G.Body(3.65, -1.10, 0.0)
                nav = NM.CarryNav(solo, places, body.pose(), [], 'zone_sign11', held_kind='cyan',
                                  zone_confirm_close=True, zone_close_fix=True, zone_close_far=True)
                nav.set_arena(G.door_dict(), walls)
                nav.pose_source = body.pose
                nav.others_source = lambda: [S12_R2_POS]
                nav.zone_search_fix = True
                nav.arrival_check = True
                nav.zone_miss_decide = True
                nav.zone_fail_decide = True
                nav.dest_room_corners = list(DEST_POLY)
                nav.start = [1.6, -1.10]  # carry started in B1 and just passed door_1 into D1
                nav._extend('arm:far')
                nav.i = len(nav.rows)
                nav.phase = 'pass'
                answers = ['put_down'] if mode == 'put_down' else ['retry', 'retry']
                asked = drive_with_zone_miss(nav, body, answers)
                if mode == 'put_down':
                    self.assertEqual(len(asked), 1)
                    self.assertEqual(asked[0][:2], ('put_down', 'zone_not_seen_from_door'))
                    self.assertEqual(nav.outcome, 'put_down')
                    self.assertTrue(solo.awaits_next(nav.outcome, True))
                else:
                    self.assertEqual(len(asked), NM.ZONE_FAIL_DECIDE_MAX)
                    self.assertEqual(nav.outcome, 'not_at_zone')
                    self.assertTrue(solo.awaits_next(nav.outcome, True))
                    self.assertIn('zone_not_seen_put_down', [s['decision'] for s in nav.steps])

    def test_planner_hooks_zone_miss_handles_zone_fail_reasons(self):
        for reason, expected_substr in (
            ('zone_unconfirmed', 'could not confirm the <sign12 zone> up close'),
            ('zone_not_seen_from_door', 'could not see the <sign12 zone> yet'),
            (None, 'stopped before reaching the <sign12 zone>'),
        ):
            with self.subTest(reason=reason):
                clock, log = [200.], []
                brain = FakeBrain(['zone:sign12'])
                with mock.patch.object(TEAM, 'ZONES', TEAM.SIGN_ZONES):
                    _, _, _, state = TEAM.hooks('r1', brain, lambda: clock[0], log, multi_carry=True, zone_miss_decide=True)
                    state.update(picked='red', dest='zone_sign12', holding=True, go=True)
                    info = {'zone': 'sign12', 'miss': 1}
                    if reason is not None:
                        info['reason'] = reason
                    ans = state['zone_miss_fn'](info)
                self.assertEqual(ans, 'retry')
                self.assertEqual(brain.decisions, [(200.0, 'destination', ['zone:sign12', 'wait', 'put_down'])])
                self.assertTrue(any(expected_substr in f.get('progress', '') for _r, f in brain.told))


class OffStateByteIdenticalAndWiring(unittest.TestCase):
    """With the three new switches OFF, behaviour and records are byte-identical to commit 374eb57."""

    def test_golden_door_off_unchanged(self):
        golden = json.loads((HERE / 'golden_door_off.json').read_text())
        now = json.loads(json.dumps(DTS.golden_results()))
        self.assertEqual(now, golden)

    def test_carry_nav_off_state_byte_identical_to_374eb57(self):
        old_nm = load_at_commit('374eb57', 'harness/carry_nav_v1.py')
        if old_nm is None:
            self.skipTest('git object 374eb57 not available')
        walls = G.arena_walls()
        door = G.door_dict()
        # Scenario 1: Defect 1 geometry with new switches OFF
        for scenario in ('defect1', 'defect2'):
            with self.subTest(scenario=scenario):
                outs = []
                for mod in (NM, old_nm):
                    if scenario == 'defect1':
                        places = OccludingPlaces(S07_SIGN12_DROP, S07_SIGN12_WALL, walls, lambda: [S07_R2_POS, S07_R3_PAUSE])
                        places.seen_by_phase['zone_scan'] = {'kind': 'zone_sign12', 'x': S07_SIGN12_DROP[0], 'y': S07_SIGN12_DROP[1], 'points': 90, 'spread_m': [0.0, 0.0]}
                        body = G.Body(S07_R1_PASS['x'], S07_R1_PASS['y'], S07_R1_PASS['yaw'])
                        nav = mod.CarryNav(solo, places, body.pose(), [], 'zone_sign12', held_kind='red',
                                           zone_confirm_close=True, zone_close_fix=True, zone_close_far=True)
                        nav.set_arena(door, walls)
                        nav.pose_source = body.pose
                        nav.others_source = lambda: [S07_R2_POS, S07_R3_PAUSE]
                        nav.zone_route_avoid = True
                        nav.arrival_check = True
                        nav.zone_miss_decide = True
                        nav._extend('arm:far')
                        nav.i = len(nav.rows)
                        nav.phase = 'scan'
                    else:
                        body = G.Body(S12_R3_AFTER_HELD['x'], S12_R3_AFTER_HELD['y'], S12_R3_AFTER_HELD['yaw'])
                        rfn = lambda b=body: [S12_R1_AT_DOOR if b.x < DOOR[0] else (-0.172, -1.914), S12_R2_POS]
                        places = OccludingPlaces(S12_SIGN11_DROP, S12_SIGN11_WALL, walls, rfn)
                        nav = mod.CarryNav(solo, places, body.pose(), [], 'zone_sign11', held_kind='cyan',
                                           zone_confirm_close=True, zone_close_fix=True, zone_close_far=True)
                        nav.set_arena(door, walls)
                        nav.pose_source = body.pose
                        nav.others_source = rfn
                        nav.zone_route_avoid = True
                        nav.arrival_check = True
                        nav.zone_miss_decide = True
                    rows = G.run_nav(nav, body)
                    outs.append(json.dumps([rows, nav.record()], separators=(',', ':'), allow_nan=False))
                self.assertEqual(outs[0], outs[1])

    def test_switches_default_off_and_validation(self):
        parser = argparse.ArgumentParser()
        parser.add_argument('--overhead', action='store_true')
        parser.add_argument('--multi-carry', action='store_true')
        exec_opt.add_arguments(parser)
        parse = lambda *a: exec_opt.from_args(parser, parser.parse_args(list(a)))
        self.assertIsNone(parse())
        for name in ('zone_approach_fix', 'zone_search_fix', 'zone_fail_decide'):
            self.assertFalse(getattr(exec_opt.Options(), name))
            self.assertNotIn(name, exec_opt.Options().settings())
        ok = parse('--zone-approach-fix', '--zone-search-fix', '--zone-fail-decide',
                   '--zone-route-obstacles', '--zone-miss-decide', '--arrival-check', '--dropped-ledger',
                   '--overhead', '--multi-carry')
        self.assertTrue(ok.zone_approach_fix and ok.zone_search_fix and ok.zone_fail_decide)
        for bad in (('--zone-approach-fix', '--overhead', '--multi-carry'),
                    ('--zone-search-fix',),
                    ('--zone-fail-decide', '--arrival-check', '--overhead', '--multi-carry'),
                    ('--zone-fail-decide', '--zone-miss-decide', '--overhead', '--multi-carry')):
            with self.assertRaises(SystemExit), mock.patch('sys.stderr'):
                parse(*bad)

    def test_runner_wires_all_three_switches(self):
        src = inspect.getsource(solo)
        self.assertIn("zone_approach_fix = exec_options is not None and exec_options.zone_approach_fix", src)
        self.assertIn("zone_search_fix = exec_options is not None and exec_options.zone_search_fix", src)
        self.assertIn("zone_fail_decide = exec_options is not None and exec_options.zone_fail_decide", src)
        self.assertIn("carry_nav.zone_approach_fix = bool(zone_approach_fix)", src)
        self.assertIn("carry_nav.zone_search_fix = bool(zone_search_fix)", src)
        self.assertIn("carry_nav.zone_fail_decide = bool(zone_fail_decide and zone_miss is not None)", src)


if __name__ == '__main__':
    unittest.main()
