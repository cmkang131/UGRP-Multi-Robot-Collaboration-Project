"""Fix 2 (--retreat-zone-clear, DEFAULT off) and Fix 3 (--end-door-clear on pick-point no_selection finish). No simulator, no LLM, no network.

Recorded in pilot batch 4 (20261121-pilot1/results4, scene P2R_N03_S02, commit aa008ea, door (3.05, -1.10)):
  - Fix 2 (P·shared, P2-PILOT-N03-K01-P-SHR-r5):
    * At 162.5 s r2 delivered cyan_2 to sign11 (ledger box (5.684, -1.11), sign point (5.655, -1.139), normal (-1, 0)).
      Scene sign rectangles: sign11 (5.32, 5.975, -1.55, -0.55), sign12 (5.32, 5.975, -3.25, -2.25), sign13 (3.40, 4.40, 0.77, 1.425).
    * At 222.5-231.0 s r2 stood at (5.383, -1.082, yaw=2.616) yielding to r1 (2.139, -1.096); r3 was at (3.633, -0.971).
      `door_token` fired and sent r2 to retreat (`_token_try_retreat` passed `signs=[]` and no ledger delivered boxes),
      so r2 parked inside sign11's scoring rectangle at (5.54, -0.83).
    * At 298.1 s r3 set cyan_1 down at (5.552, -0.794) (ledger [5.475, -0.815]) beside r2; at 303.5 s r2 resumed
      (`_token_resume` -> `_approach` -> `_door_side`, which did not include ledger delivered boxes) and pushed cyan_1
      out of sign11 to (4.353, -0.734), breaking scoring.
  - Fix 3 (P·local, P2-PILOT-N03-K01-P-LOC-r5):
    * At 920.9 s r2 ended via pick-point `no_selection` break at (1.523, -0.289, yaw=0.479), 1.73 m from door (3.05, -1.10),
      inside the 2.0 m door band, without calling `_end_clear_decide`.

Run:  python3 -B -m unittest discover -s tests -p 'test_door_fix2.py' -v   (in the worktree root)
"""
import sys
sys.dont_write_bytecode = True

import argparse
import importlib.util
import inspect
import json
import math
import random
import subprocess
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_gatefail_fix as G  # noqa: E402
import door_traffic_scenarios as DTS  # noqa: E402
from harness import carry_nav_v1 as NM  # noqa: E402
from harness import door_token_v1 as DT  # noqa: E402
from harness import exec_opt  # noqa: E402
from harness import place_aside_v1 as PA  # noqa: E402
from scripts import run_grasp_act_student as solo  # noqa: E402

DOOR = (3.05, -1.10)
SIGN11_RECT = (5.32, 5.975, -1.55, -0.55)
SIGN12_RECT = (5.32, 5.975, -3.25, -2.25)
SIGN13_RECT = (3.40, 4.40, 0.77, 1.425)
ALL_RECTS = (SIGN11_RECT, SIGN12_RECT, SIGN13_RECT)

# Recorded P·shared numbers (P2-PILOT-N03-K01-P-SHR-r5, arena frame)
PSHR_R2_START = {'x': 5.383, 'y': -1.082, 'yaw': 2.616}      # 222.5 s when door_token fired (inside sign11)
PSHR_R1_AT_DOOR = (2.139, -1.096)                             # passer at 222.5 s
PSHR_R3_IN_ROOM = (3.633, -0.971)                             # r3 at 222.5 s
PSHR_SIGN11_LEDGER = ((5.655, -1.139), (0., 1.), (-1., 0.))   # r2's 162.5 s ledger entry for sign11
PSHR_CYAN2_LEDGER = (5.684, -1.110)                           # r2's 162.5 s delivered box at sign11
PSHR_R2_OLD_PARK = {'x': 5.540, 'y': -0.833, 'yaw': 0.997}    # where r2 actually parked inside sign11 (231.0-303.5 s)
PSHR_CYAN1_SETDOWN = (5.552, -0.794)                          # where r3 set cyan_1 down at 298.1 s
PSHR_CYAN1_LEDGER = (5.475, -0.815)                           # r3's ledger entry for cyan_1
PSHR_R2_FRAME0 = (-0.62, -0.74, -0.2313)                      # r2's start pose (list-frame rotation)

# Recorded P·local numbers (P2-PILOT-N03-K01-P-LOC-r5, arena frame)
PLOC_R2_FINISH = {'x': 1.523, 'y': -0.289, 'yaw': 0.479}      # 920.9 s pick-point no_selection finish (1.73 m from door)
PLOC_R1_END = (0.45, -2.48)
PLOC_R3_END = (0.70, -1.06)


def path_of_spec(spec, pose):
    rows, _segs, _arm = solo.carry_rows(spec)
    body = G.Body(pose['x'], pose['y'], pose['yaw'])
    pts = [(body.x, body.y)]
    for w, _s in rows:
        body.move(w)
        pts.append((body.x, body.y))
    return pts


def min_dist_to_path(pts, xy):
    return min(math.hypot(x - xy[0], y - xy[1]) for x, y in pts)


def load_at_commit(commit, relpath):
    try:
        src = subprocess.run(['git', 'show', f'{commit}:{relpath}'], cwd=HERE.parent, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    spec = importlib.util.spec_from_loader(f'ref_{commit}_{Path(relpath).stem}', loader=None)
    mod = importlib.util.module_from_spec(spec)
    exec(compile(src, f'{relpath}@{commit}', 'exec'), mod.__dict__)
    return mod


class PSharedDoorTokenRetreat(unittest.TestCase):
    """Exact reproduction of pilot 4 P·shared (r2 222.5-303.5 s, sign11, cyan_1)."""

    def _make_r2_nav(self, *, retreat_zone_clear, frame0=(0., 0., 0.), others=(), delivered=(PSHR_CYAN2_LEDGER,), signs=(PSHR_SIGN11_LEDGER,), rects=ALL_RECTS):
        to_f = lambda xy: PA.to_frame_xy(xy, frame0)
        pose_f = {'x': to_f((PSHR_R2_START['x'], PSHR_R2_START['y']))[0],
                  'y': to_f((PSHR_R2_START['x'], PSHR_R2_START['y']))[1],
                  'yaw': PSHR_R2_START['yaw'] - frame0[2]}
        body = G.Body(pose_f['x'], pose_f['y'], pose_f['yaw'])
        nav, _ = G.carry_nav((pose_f['x'], pose_f['y'], pose_f['yaw']), goal='through_door', body=body, returning=True,
                             return_face=list(to_f((0.8, -0.5))), switches=DTS.SWITCHES)
        # Re-anchor door and walls in `frame0`
        door_f = to_f(DOOR)
        nav.set_arena({'x': door_f[0], 'y': door_f[1], 'left': list(to_f((3.05, -0.85))), 'right': list(to_f((3.05, -1.35))), 'width_m': 0.5},
                      [to_f(w) for w in G.arena_walls()])
        nav.others = [to_f(PSHR_CYAN2_LEDGER)]
        nav.others_source = lambda: [to_f(r) for r in others]
        nav.pose_source = body.pose
        arb = DT.DoorToken(DOOR, (1., 0.), lambda: {'r1': PSHR_R1_AT_DOOR, 'r2': PA.from_frame((body.x, body.y), frame0)})
        nav.door_token = arb.port('r2', 1, lambda: 224.8)
        if retreat_zone_clear:
            nav.retreat_zone_clear = True
            nav.delivered_source = lambda: [to_f(b) for b in delivered]
            nav.retreat_signs_source = lambda: [(to_f(pt), PA.rotate(t, -frame0[2]), PA.rotate(n, -frame0[2])) for pt, t, n in signs]
            nav.retreat_zones_source = lambda: [PA.rect_in_frame(r, frame0) for r in rects]
        return nav, body, arb

    def test_off_reproduces_r2_parking_inside_sign11_in_both_arena_and_rotated_list_frame(self):
        """With --retreat-zone-clear OFF, door_token retreat parks r2 inside sign11 (the recorded P·shared defect)."""
        for frame0 in ((0., 0., 0.), PSHR_R2_FRAME0):
            nav, body, _ = self._make_r2_nav(retreat_zone_clear=False, frame0=frame0, others=[PSHR_R1_AT_DOOR, PSHR_R3_IN_ROOM])
            self.assertTrue(nav._token_try_retreat())
            step = [s for s in nav.steps if s['decision'] == 'door_token_retreat'][0]
            target_arena = PA.from_frame(step['plan']['target'], frame0)
            self.assertEqual(PA.rect_distance(target_arena, SIGN11_RECT), 0.0, (frame0, target_arena))

    def test_on_r2_retreats_out_of_sign11_and_stays_outside_every_sign_zone_with_margin(self):
        """With --retreat-zone-clear ON, r2 drives out of sign11 to a parking point >= RETREAT_ZONE_M outside sign11/sign12/sign13 and clear of cyan_2."""
        for frame0 in ((0., 0., 0.), PSHR_R2_FRAME0):
            nav, body, _ = self._make_r2_nav(retreat_zone_clear=True, frame0=frame0, others=[PSHR_R1_AT_DOOR, PSHR_R3_IN_ROOM])
            self.assertTrue(nav._token_try_retreat(), frame0)
            step = [s for s in nav.steps if s['decision'] == 'door_token_retreat'][0]
            target_arena = PA.from_frame(step['plan']['target'], frame0)
            for rect in ALL_RECTS:
                self.assertGreaterEqual(PA.rect_distance(target_arena, rect), PA.RETREAT_ZONE_M - 1e-3, (frame0, target_arena, rect))
            self.assertGreaterEqual(math.hypot(target_arena[0] - DOOR[0], target_arena[1] - DOOR[1]), PA.RETREAT_DOOR_M - 1e-3)
            self.assertGreaterEqual(math.hypot(target_arena[0] - PSHR_CYAN2_LEDGER[0], target_arena[1] - PSHR_CYAN2_LEDGER[1]), PA.RETREAT_BOX_M - 1e-3)
            # Run the real RetreatNav to completion and verify the body lands outside every sign zone and far from cyan_1's future set-down.
            G.run_nav(nav.token_nav, body)
            self.assertEqual(nav.token_nav.outcome, 'retreated')
            end_arena = PA.from_frame((body.x, body.y), frame0)
            for rect in ALL_RECTS:
                self.assertGreater(PA.rect_distance(end_arena, rect), 0.35, (frame0, end_arena, rect))
            self.assertGreater(math.hypot(end_arena[0] - PSHR_CYAN1_SETDOWN[0], end_arena[1] - PSHR_CYAN1_SETDOWN[1]), 0.65)

    def test_on_even_with_empty_ledger_all_three_sign_rectangles_are_avoided(self):
        """Before any box is delivered (empty ledger signs), parking points still stay RETREAT_ZONE_M outside sign11, sign12 and sign13."""
        walls = G.arena_walls()
        for start in (PSHR_R2_START, {'x': 5.38, 'y': -2.70, 'yaw': 2.5}, {'x': 3.90, 'y': 0.80, 'yaw': -1.5}):
            plan = PA.choose_retreat(start, [], DOOR, walls, robots=[PSHR_R1_AT_DOOR], boxes=[], back_m=0., need_signs=False, zone_rects=ALL_RECTS, allow_exit=True)
            self.assertTrue(plan['ok'], (start, plan))
            tx, ty = plan['target']
            for rect in ALL_RECTS:
                self.assertGreaterEqual(PA.rect_distance((tx, ty), rect), PA.RETREAT_ZONE_M - 1e-6, (start, plan, rect))
            self.assertGreaterEqual(math.hypot(tx - DOOR[0], ty - DOOR[1]), PA.RETREAT_DOOR_M - 1e-6)

    def test_on_a_delivered_box_near_a_candidate_parking_point_pushes_the_parking_point_away(self):
        """A box the ledger knows was delivered keeps parking points RETREAT_BOX_M away from it."""
        walls = G.arena_walls()
        base = PA.choose_retreat(PSHR_R2_START, [PSHR_SIGN11_LEDGER], DOOR, walls, robots=[PSHR_R1_AT_DOOR], boxes=[PSHR_CYAN2_LEDGER],
                                 back_m=0., need_signs=False, zone_rects=ALL_RECTS, allow_exit=True)
        self.assertTrue(base['ok'])
        extra_box = base['target']
        moved = PA.choose_retreat(PSHR_R2_START, [PSHR_SIGN11_LEDGER], DOOR, walls, robots=[PSHR_R1_AT_DOOR], boxes=[PSHR_CYAN2_LEDGER, extra_box],
                                  back_m=0., need_signs=False, zone_rects=ALL_RECTS, allow_exit=True)
        self.assertTrue(moved['ok'])
        self.assertGreaterEqual(math.hypot(moved['target'][0] - extra_box[0], moved['target'][1] - extra_box[1]), PA.RETREAT_BOX_M - 1e-6)

    def test_on_robot_starting_inside_sign11_never_moves_deeper_into_sign11_while_exiting(self):
        walls = G.arena_walls()
        plan = PA.choose_retreat(PSHR_R2_START, [PSHR_SIGN11_LEDGER], DOOR, walls, robots=[PSHR_R1_AT_DOOR], boxes=[PSHR_CYAN2_LEDGER],
                                 back_m=0., need_signs=False, zone_rects=ALL_RECTS, allow_exit=True)
        self.assertTrue(plan['ok'])
        q0 = plan['after_back']
        p = plan['target']
        d0 = PA._signed_rect_distance(q0, SIGN11_RECT)
        self.assertLess(d0, 0.0)
        for k in range(1, 21):
            w = (q0[0] + (p[0] - q0[0]) * k / 20, q0[1] + (p[1] - q0[1]) * k / 20)
            self.assertGreaterEqual(PA._signed_rect_distance(w, SIGN11_RECT), d0 - 1e-6)

    def test_closed_loop_pshr_r2_retreats_holds_while_cyan1_delivered_then_resumes_through_door_clear_of_boxes(self):
        """Full closed-loop P·shared scenario: door_token triggers on r1/r2, r2 retreats outside sign11/12/13,
        r3 delivers cyan_1 at (5.552, -0.794) into the ledger while r2 holds, r1 finishes passing, and r2 resumes
        and passes through the door without touching cyan_1 or cyan_2."""
        delivered = [PSHR_CYAN2_LEDGER]
        t_world = [200.0]
        r1_pos = [PSHR_R1_AT_DOOR]
        body = G.Body(PSHR_R2_START['x'], PSHR_R2_START['y'], PSHR_R2_START['yaw'])
        nav, _ = G.carry_nav((PSHR_R2_START['x'], PSHR_R2_START['y'], PSHR_R2_START['yaw']), goal='through_door',
                             body=body, returning=True, return_face=[0.8, -0.5], switches=DTS.SWITCHES)
        nav.others = [PSHR_CYAN2_LEDGER]
        nav.others_source = lambda: [r1_pos[0]]
        nav.right_of_way_source = lambda: ('r2', {'r1': r1_pos[0]})
        nav.pose_source = body.pose
        arb = DT.DoorToken(DOOR, (1., 0.), lambda: {'r1': r1_pos[0], 'r2': (body.x, body.y)})
        nav.door_token = arb.port('r2', 1, lambda: t_world[0])
        nav.retreat_zone_clear = True
        nav.delivered_source = lambda: list(delivered)
        nav.retreat_signs_source = lambda: [PSHR_SIGN11_LEDGER]
        nav.retreat_zones_source = lambda: list(ALL_RECTS)
        # Prime r1 waiting at the door (passer) for >20 s so door_token fires as soon as r2 yields for 20 s
        for k in range(12):
            arb.wait('r1', 200.0 + 2.5 * k, 'robot_beyond_door_wait', holding=True, carry=1)
        released = False
        held_pose = None
        min_cyan1, min_cyan2 = 9., 9.
        for step_i in range(6000):
            t_world[0] = 200.0 + step_i * 0.1
            if not released and step_i % 25 == 0:
                arb.wait('r1', t_world[0], 'robot_beyond_door_wait', holding=True, carry=1)
            row = nav.step(b'', {})
            if row is None:
                break
            body.move(row[0])
            if not released and any(s.get('decision') == 'door_token_hold' for s in nav.steps):
                held_pose = (body.x, body.y)
                # r3 delivers cyan_1 to sign11 and writes it to the team ledger, then r1 finishes passing
                delivered.append(PSHR_CYAN1_SETDOWN)
                r1_pos[0] = (5.48, -2.58)
                arb.done('r1', t_world[0], 'at_zone')
                released = True
            if released:
                min_cyan1 = min(min_cyan1, math.hypot(body.x - PSHR_CYAN1_SETDOWN[0], body.y - PSHR_CYAN1_SETDOWN[1]))
                min_cyan2 = min(min_cyan2, math.hypot(body.x - PSHR_CYAN2_LEDGER[0], body.y - PSHR_CYAN2_LEDGER[1]))
        self.assertIsNotNone(held_pose)
        for rect in ALL_RECTS:
            self.assertGreater(PA.rect_distance(held_pose, rect), 0.35, (held_pose, rect))
        self.assertEqual(nav.outcome, 'through_door')
        self.assertGreater(min_cyan1, 0.30)
        self.assertGreater(min_cyan2, 0.30)

    def test_end_door_clear_and_park_retreat_with_empty_ledger_keep_out_of_all_sign_zone_rectangles(self):
        """RetreatNav as used by end-door-clear / park-retreat / end-retreat avoids all sign zone rectangles even before any sign is in the ledger."""
        walls = G.arena_walls()
        for start in (PSHR_R2_START, {'x': 5.36, 'y': -2.70, 'yaw': 2.6}, {'x': 3.90, 'y': 0.80, 'yaw': -1.5}):
            body = G.Body(start['x'], start['y'], start['yaw'])
            nav = PA.RetreatNav(solo, body.pose(), [], DOOR, walls, pose_source=body.pose,
                                others_source=lambda: [PSHR_R1_AT_DOOR], boxes_source=lambda: [PSHR_CYAN2_LEDGER],
                                back_m=0., need_signs=False, zone_rects=ALL_RECTS, allow_exit=True)
            G.run_nav(nav, body)
            self.assertEqual(nav.outcome, 'retreated', start)
            for rect in ALL_RECTS:
                self.assertGreater(PA.rect_distance((body.x, body.y), rect), 0.35, (start, body.x, body.y, rect))
            self.assertGreater(math.hypot(body.x - PSHR_CYAN2_LEDGER[0], body.y - PSHR_CYAN2_LEDGER[1]), 0.30)


class LeavingParkingPointNearDeliveredBox(unittest.TestCase):
    """On leaving a parking point near a delivered box, the robot must not drive through the box."""

    def test_leaving_parking_point_with_delivered_box_on_direct_path_routes_around_it(self):
        """A delivered box sitting 0.45 m along the direct line from the parking point to the far stop."""
        park = {'x': 5.38, 'y': 0.02, 'yaw': -2.7}
        delivered_box = (4.98, -0.15)
        for on in (False, True):
            nav, _ = G.carry_nav((park['x'], park['y'], park['yaw']), goal='through_door', returning=True, return_face=[0.8, -0.5], switches=DTS.SWITCHES)
            nav.pose = dict(park)
            nav.pose_source = lambda: dict(park)
            nav.others = []
            if on:
                nav.retreat_zone_clear = True
                nav.delivered_source = lambda: [delivered_box]
            nav._token_resume()
            step = [s for s in nav.steps if s['decision'] == 'approach_far'][0]
            pts = path_of_spec(step['spec'], park)
            gap = min_dist_to_path(pts, delivered_box)
            if not on:
                self.assertLess(gap, 0.10, (step, gap))                  # without the switch, drives straight through the delivered box
            else:
                self.assertGreaterEqual(gap, 0.24, (step, gap))          # with the switch, detours clear of the delivered box

    def test_leaving_recorded_pshr_parking_point_right_beside_cyan1_does_not_drive_through_cyan1(self):
        """Even in the extreme recorded geometry where r2 stood at (5.54, -0.83) and cyan_1 lay 0.07 m away at (5.475, -0.815),
        carry_route with strict_obstacles routes away from cyan_1 instead of driving straight through it."""
        start = (PSHR_R2_OLD_PARK['x'], PSHR_R2_OLD_PARK['y'])
        target = (4.74, -0.07)
        obs = [(PSHR_CYAN1_LEDGER[0], PSHR_CYAN1_LEDGER[1], 0.), (PSHR_CYAN2_LEDGER[0], PSHR_CYAN2_LEDGER[1], 0.)]
        way_off, ok_off = solo.carry_route(start, target, obs)
        self.assertTrue(ok_off)
        self.assertEqual(way_off, [])                                     # default along > 0.15 ignored cyan_1 at 0.07 m
        way_on, ok_on = solo.carry_route(start, target, obs, strict_obstacles=obs)
        self.assertTrue(ok_on)
        self.assertEqual(len(way_on), 1)                                  # routes via a waypoint that leaves cyan_1 behind instead of pushing it
        d0 = math.hypot(start[0] - PSHR_CYAN1_LEDGER[0], start[1] - PSHR_CYAN1_LEDGER[1])
        wp = way_on[0]
        # Neither leg moves closer to cyan_1 than start already was, and the second leg keeps full clearance.
        self.assertGreaterEqual(PA._segment_distance(PSHR_CYAN1_LEDGER, start, wp)[0], d0 - 1e-3)
        self.assertGreaterEqual(PA._segment_distance(PSHR_CYAN1_LEDGER, wp, target)[0], solo.CARRY_ROUTE_CLEAR_M - 1e-3)

    def test_token_resume_refreshes_pose_when_retreat_zone_clear_is_on(self):
        """If the robot drifted or was bumped while holding at the parking point, _token_resume uses the current measured pose."""
        nav, _ = G.carry_nav((5.38, -1.08, 2.6), goal='through_door', returning=True, switches=DTS.SWITCHES)
        drifted = {'x': 5.38, 'y': 0.05, 'yaw': 1.2}
        nav.pose_source = lambda: dict(drifted)
        nav.retreat_zone_clear = True
        nav.delivered_source = lambda: [PSHR_CYAN2_LEDGER]
        nav._token_resume()
        self.assertEqual(nav.steps[0]['decision'], 'door_token_resume')
        # Approach planned from `drifted`, not the stale pre-hold pose (5.38, -1.08).
        self.assertAlmostEqual(nav.pose_source()['y'], 0.05, places=3)
        step = [s for s in nav.steps if s['decision'] == 'approach_far'][0]
        self.assertGreater(step['stop_point'][1], -0.8)


class Fix3EndDoorClearOnNoSelection(unittest.TestCase):
    """Fix 3: --end-door-clear runs on the pick-point `no_selection` finish path (P·local r2 at 1.73 m from door)."""

    def test_plocal_r2_was_inside_door_band_and_retreats_outside_it(self):
        dist = math.hypot(PLOC_R2_FINISH['x'] - DOOR[0], PLOC_R2_FINISH['y'] - DOOR[1])
        self.assertAlmostEqual(dist, 1.729, places=3)
        self.assertTrue(PA.in_door_band((PLOC_R2_FINISH['x'], PLOC_R2_FINISH['y']), DOOR))
        body = G.Body(PLOC_R2_FINISH['x'], PLOC_R2_FINISH['y'], PLOC_R2_FINISH['yaw'])
        nav = PA.RetreatNav(solo, body.pose(), [], DOOR, G.arena_walls(), pose_source=body.pose,
                            others_source=lambda: [PLOC_R1_END, PLOC_R3_END], boxes_source=lambda: [],
                            back_m=PA.RETREAT_BACK_M, need_signs=False, zone_rects=ALL_RECTS, allow_exit=True)
        G.run_nav(nav, body)
        self.assertEqual(nav.outcome, 'retreated')
        end_dist = math.hypot(body.x - DOOR[0], body.y - DOOR[1])
        self.assertGreaterEqual(end_dist, PA.PARK_DOOR_BAND_M + 0.15)
        self.assertFalse(PA.in_door_band((body.x, body.y), DOOR))

    def test_no_selection_end_clear_helper_respects_switch(self):
        called = []
        decide = lambda where: (called.append(where), ('retreat', 'nav'))[1]
        self.assertIsNone(solo.no_selection_end_clear(False, decide))
        self.assertEqual(called, [])                                      # switch OFF: never called
        self.assertEqual(solo.no_selection_end_clear(True, decide), ('retreat', 'nav'))
        self.assertEqual(called, ['no_selection'])

    def test_runner_wires_no_selection_path_and_all_retreat_callers(self):
        src = inspect.getsource(solo)
        # Fix 3: no_selection calls _end_clear_decide behind end_door_clear and guards act_clock
        self.assertIn("_ec = no_selection_end_clear(end_door_clear, _end_clear_decide)", src)
        self.assertIn("if return_nav is None and not end_clear['wait']:", src)
        self.assertIn("if approach_survey_v1 and approach.arrived and approach.index is not None and 'act_clock' not in rule_state:", src)
        # Fix 2: every RetreatNav / choose_retreat caller receives zone_rects and allow_exit when retreat_zone_clear is on
        self.assertEqual(src.count("_rz = {'zone_rects': _sign_zone_rects(), 'allow_exit': True} if retreat_zone_clear else {}"), 3)
        self.assertIn("_nav.retreat_zone_clear = True", src)
        self.assertIn("_nav.delivered_source = _delivered_source", src)
        self.assertIn("_nav.retreat_signs_source = _retreat_signs_source", src)
        self.assertIn("_nav.retreat_zones_source = _sign_zone_rects", src)


class OffStateByteIdentical(unittest.TestCase):
    """With --retreat-zone-clear OFF, behaviour is byte-identical to commit aa008ea."""

    def test_golden_door_off_unchanged(self):
        golden = json.loads((HERE / 'golden_door_off.json').read_text())
        now = json.loads(json.dumps(DTS.golden_results()))
        self.assertEqual(now, golden)

    def test_choose_retreat_and_retreat_nav_match_aa008ea_when_defaults_used(self):
        old_pa = load_at_commit('aa008ea', 'harness/place_aside_v1.py')
        if old_pa is None:
            self.skipTest('git object aa008ea not available')
        rnd = random.Random(21)
        walls = G.arena_walls()
        signs = [PSHR_SIGN11_LEDGER, ((5.67, -2.75), (0., 1.), (-1., 0.))]
        n_ok = 0
        for _ in range(30):
            pose = {'x': rnd.uniform(3.3, 5.6), 'y': rnd.uniform(-3.2, 1.0), 'yaw': rnd.uniform(-3.1, 3.1)}
            robots = [(rnd.uniform(-1, 5.8), rnd.uniform(-3.4, 1.3)) for _ in range(rnd.randint(0, 2))]
            boxes = [(rnd.uniform(3.3, 5.8), rnd.uniform(-3.4, 1.3)) for _ in range(rnd.randint(0, 3))]
            new_p = PA.choose_retreat(pose, signs, DOOR, walls, robots, boxes)
            old_p = old_pa.choose_retreat(pose, signs, DOOR, walls, robots, boxes)
            self.assertEqual(new_p, old_p)
            n_ok += bool(new_p['ok'])
            if new_p['ok']:
                ba, bb = G.Body(pose['x'], pose['y'], pose['yaw']), G.Body(pose['x'], pose['y'], pose['yaw'])
                na = PA.RetreatNav(solo, ba.pose(), signs, DOOR, walls, pose_source=ba.pose, others_source=lambda r=robots: list(r), boxes_source=lambda b=boxes: list(b))
                nb = old_pa.RetreatNav(solo, bb.pose(), signs, DOOR, walls, pose_source=bb.pose, others_source=lambda r=robots: list(r), boxes_source=lambda b=boxes: list(b))
                self.assertEqual(G.run_nav(na, ba), G.run_nav(nb, bb))
                self.assertEqual(na.record(), nb.record())
        self.assertGreater(n_ok, 5)

    def test_carry_route_matches_aa008ea_when_strict_obstacles_omitted(self):
        rnd = random.Random(99)
        for _ in range(100):
            start = (rnd.uniform(3.2, 5.8), rnd.uniform(-3.2, 1.2))
            target = (rnd.uniform(3.2, 5.8), rnd.uniform(-3.2, 1.2))
            obs = [(rnd.uniform(3.2, 5.8), rnd.uniform(-3.2, 1.2), 0.) for _ in range(rnd.randint(0, 5))]
            self.assertEqual(solo.carry_route(start, target, obs), solo.carry_route(start, target, obs, strict_obstacles=()))

    def test_rect_in_frame_is_isometric(self):
        for frame0 in ((0., 0., 0.), PSHR_R2_FRAME0, (2.1, -1.7, 1.9)):
            rf = PA.rect_in_frame(SIGN11_RECT, frame0)
            for pt in ((5.54, -0.83), (5.38, 0.02), (4.5, -1.1), (5.32, -0.55)):
                self.assertAlmostEqual(PA.rect_distance(PA.to_frame_xy(pt, frame0), rf), PA.rect_distance(pt, SIGN11_RECT), places=9)

    def test_switch_defaults_off_and_validation(self):
        parser = argparse.ArgumentParser()
        parser.add_argument('--overhead', action='store_true')
        parser.add_argument('--multi-carry', action='store_true')
        exec_opt.add_arguments(parser)
        parse = lambda *a: exec_opt.from_args(parser, parser.parse_args(list(a)))
        self.assertIsNone(parse())
        self.assertFalse(exec_opt.Options().retreat_zone_clear)
        self.assertNotIn('retreat_zone_clear', exec_opt.Options().settings())
        self.assertEqual(parse('--retreat-zone-clear', '--place-aside', '--overhead', '--multi-carry').settings(),
                         {'retreat_zone_clear': True, 'place_aside': True})
        self.assertEqual(parse('--retreat-zone-clear', '--end-retreat', '--overhead', '--multi-carry').settings(),
                         {'retreat_zone_clear': True, 'end_retreat': True})
        for bad in (('--retreat-zone-clear',), ('--retreat-zone-clear', '--overhead', '--multi-carry'),
                    ('--retreat-zone-clear', '--place-aside', '--overhead')):
            with self.assertRaises(SystemExit), mock.patch('sys.stderr'):
                parse(*bad)


if __name__ == '__main__':
    unittest.main()
