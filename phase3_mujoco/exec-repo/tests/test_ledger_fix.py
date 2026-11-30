"""Tests for --dropped-ledger-fix (DEFAULT off; 20261121-door task 4). No simulator, no LLM, no network.

Recorded in pilot batch 5 (20261121-pilot1/results5, scene P2R_N03_S02, commit 4f0a57b, door (3.05, -1.10)):
  - L-star·shared (P2-PILOT-N03-K01-LSTAR-SHR-r6):
    * At 237.5 s r1 dropped red_2 on the box-room side of the door; dropped_ledger recorded [2.803, -1.019]
      (front_m=0.247, along_m=-0.081).
    * At 321.3 s r2 approached from the box room; [2.803, -1.019] blocked all 7 standoffs (points_in_way=1)
      even after retry_without_camera_points -> carry_no_clear_way_to_door.
    * At 382-396 s r3 returned through the door via (2.83, -1.01) (0.028 m from [2.803, -1.019]) and pushed
      red_2 ~0.75 m west to (2.082, -1.166). Nothing cleared or expired [2.803, -1.019].
    * At 557.8 s r1 and 968.1 s r3 approached from the box room and both ended carry_no_clear_way_to_door on
      that single ghost point.
  - P·local (P2-PILOT-N03-K01-P-LOC-r6):
    * At 253.1 s r3 dropped cyan_1 on the destination-room side of the door; dropped_ledger recorded [3.807, -1.131]
      (front_m=0.757, along_m=-0.031).
    * Between 298.6 and 313.1 s r1 drove across (3.88, -1.04) (0.117 m from [3.807, -1.131]) and pushed cyan_1 to
      (3.815, -2.025). At 330.9 s r3's approach to [3.919, -1.141] (0.11 m from the entry) ended box_not_seen
      (never reached carry start), and at 331.0 s r3 surveyed from (3.395, -0.935, yaw=-0.3478) right across
      [3.807, -1.131] seeing no cyan box there, then picked cyan_1 at (3.819, -2.026) at 428.0 s (0.90 m away).
    * At 549.6-735.1 s r1 (returns 0/1/2) and r3 (returns 0/1/2) all hit retry_without_camera_points and ended
      no_clear_way_to_door on the single ghost point [3.807, -1.131].

Run:  python3 -B -m unittest discover -s tests -p 'test_ledger_fix.py' -v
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
from harness import carry_nav_v1 as NM  # noqa: E402
from harness import exec_opt  # noqa: E402
from harness import place_aside_v1 as PA  # noqa: E402
from scripts import run_grasp_act_student as solo  # noqa: E402

DOOR = (3.05, -1.10)

# Recorded batch-5 numbers (arena frame)
LSTAR_DROP_POSE = {'x': 2.676, 'y': -1.042, 'yaw': 0.175}      # r1 237.5 s -> ~[2.804, -1.019]
LSTAR_GHOST = (2.803, -1.019)                                   # recorded dropped_ledger entry (front_m=0.247, along_m=-0.081)
LSTAR_RED2_FINAL = (2.082, -1.166)                              # red_2 end position after r3 pushed it
LSTAR_R3_PASS_POSE = (2.83, -1.01, math.radians(179))           # r3 at 382.0 s driving over the ghost point
LSTAR_R2_APPROACH = (1.94, -0.51, -0.40)                        # r2 at 321.3 s (box room)
LSTAR_R1_APPROACH = (1.80, -1.10, 0.0)                          # far stop facing the door from box room

PLOC_DROP_POSE = {'x': 3.679, 'y': -1.105, 'yaw': -0.2015}      # r3 253.1 s -> ~[3.806, -1.131]
PLOC_GHOST = (3.807, -1.131)                                    # recorded dropped_ledger entry (front_m=0.757, along_m=-0.031)
PLOC_RELISTED = (3.919, -1.141)                                 # recorded 331.0 s regrasp_continue box (0.11 m from ghost)
PLOC_R1_PUSH_POSE = (3.88, -1.04, -1.2)                         # r1 at 298.6 s pushing cyan_1 south
PLOC_R3_SURVEY_POSE = (3.395, -0.935, -0.3478)                  # r3 at 331.0 s survey facing across [3.807, -1.131]
PLOC_CYAN1_PUSHED = (3.815, -2.025)                             # cyan_1 after r1 pushed it
PLOC_R1_RETURN_POSE = (4.30, -1.05, math.pi)                    # destination room behind [3.807, -1.131]
PLOC_R3_RETURN_POSE = (4.30, -1.054, -3.13)                     # recorded r3 at 612.1 s (return 0)

S19_DROPPED_BOX = (2.266, -1.127)                               # S19 r2 real dropped box (front_m=0.784, detour around exists)


def load_at_commit(commit, relpath):
    try:
        src = subprocess.run(['git', 'show', f'{commit}:{relpath}'], cwd=HERE.parent, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    spec = importlib.util.spec_from_loader(f'ref_{commit}_{Path(relpath).stem}', loader=None)
    mod = importlib.util.module_from_spec(spec)
    exec(compile(src, f'{relpath}@{commit}', 'exec'), mod.__dict__)
    return mod


def make_door_nav(pose, *, ledger, fix, returning=False, goal='through_door', camera_pts=None):
    body = G.Body(pose[0], pose[1], pose[2])
    nav, _ = G.carry_nav(pose, goal=goal, body=body, returning=returning,
                         return_face=[0.8, -0.5] if returning else None,
                         switches=DTS.SWITCHES)
    nav.seen_close, nav.swept = True, True
    nav.far_stops = len(NM.FAR_STOPS_M)
    if camera_pts:
        nav.places.obstacles = dict(camera_pts)
    nav.dropped_source = lambda: list(ledger)
    nav.dropped_ledger_fix = bool(fix)
    return nav, body


class PickupClearMeasuredPoseAndColour(unittest.TestCase):
    """Part (a): clear matching-colour entries within 0.5 m using measured robot pose across carry, regrasp and recovery paths."""

    def test_plocal_same_colour_pickup_at_011m_clears_using_measured_pose(self):
        shared = {}
        entry = PA.record_dropped(shared, 'r3', PLOC_DROP_POSE, 253.1, 'ceiling', kind='cyan', world_t=255.4)
        self.assertEqual(entry['kind'], 'cyan')
        self.assertEqual(entry['id'], 1)
        # Robot measured pose picking up cyan_1 at [3.919, -1.141] (0.11 m away from entry):
        # base stands PICKUP_AHEAD_M (0.20 m) behind the box along yaw=0.
        measured = (PLOC_RELISTED[0] - PA.PICKUP_AHEAD_M, PLOC_RELISTED[1], 0.0)
        # Even if the noisy look-around estimate was 0.65 m off, measured pose clears it.
        gone, used_xy = PA.clear_dropped_on_pickup(shared, measured_pose=measured, picked_arena_xy=(4.45, -1.14), kind='cyan')
        self.assertEqual(len(gone), 1)
        self.assertEqual(gone[0]['id'], 1)
        self.assertAlmostEqual(used_xy[0], PLOC_RELISTED[0], places=3)
        self.assertAlmostEqual(used_xy[1], PLOC_RELISTED[1], places=3)
        self.assertEqual(PA.dropped_ledger(shared), [])

    def test_any_other_robot_picking_same_colour_clears_entry(self):
        shared = {}
        PA.record_dropped(shared, 'r3', PLOC_DROP_POSE, 253.1, 'ceiling', kind='cyan', world_t=255.4)
        # r2 picks up the cyan box from the opposite direction (yaw = pi).
        measured_r2 = (PLOC_RELISTED[0] + PA.PICKUP_AHEAD_M, PLOC_RELISTED[1], math.pi)
        gone, _ = PA.clear_dropped_on_pickup(shared, measured_pose=measured_r2, kind='cyan')
        self.assertEqual(len(gone), 1)
        self.assertEqual(PA.dropped_ledger(shared), [])

    def test_different_colour_pickup_within_radius_does_not_clear_entry(self):
        shared = {}
        entry = PA.record_dropped(shared, 'r3', PLOC_DROP_POSE, 253.1, 'ceiling', kind='cyan', world_t=255.4)
        measured = (PLOC_RELISTED[0] - PA.PICKUP_AHEAD_M, PLOC_RELISTED[1], 0.0)
        gone_red, _ = PA.clear_dropped_on_pickup(shared, measured_pose=measured, kind='red')
        gone_green, _ = PA.clear_dropped_on_pickup(shared, measured_pose=measured, kind='green')
        self.assertEqual(gone_red, [])
        self.assertEqual(gone_green, [])
        self.assertEqual(PA.dropped_ledger(shared), [entry])

    def test_green_and_red_share_visual_colour_key(self):
        shared = {}
        PA.record_dropped(shared, 'r1', LSTAR_DROP_POSE, 237.5, 'ceiling', kind='green', world_t=239.8)
        self.assertEqual(PA.dropped_ledger(shared)[0]['kind'], 'red')
        measured = (LSTAR_GHOST[0] - PA.PICKUP_AHEAD_M, LSTAR_GHOST[1], 0.0)
        gone, _ = PA.clear_dropped_on_pickup(shared, measured_pose=measured, kind='red')
        self.assertEqual(len(gone), 1)
        self.assertEqual(PA.dropped_ledger(shared), [])

    def test_fallback_to_picked_arena_xy_only_when_measured_pose_missing(self):
        shared = {}
        PA.record_dropped(shared, 'r3', PLOC_DROP_POSE, 253.1, 'ceiling', kind='cyan', world_t=255.4)
        gone, used_xy = PA.clear_dropped_on_pickup(shared, measured_pose=None, picked_arena_xy=PLOC_RELISTED, kind='cyan')
        self.assertEqual(len(gone), 1)
        self.assertEqual(used_xy, PLOC_RELISTED)


class ObservationExpiry(unittest.TestCase):
    """Part (b): expire entries unsupported by observation (camera negative sighting, ceiling robot occupancy, TTL; no true positions)."""

    def test_lstar_r3_driving_over_ghost_expires_entry_by_ceiling_occupancy(self):
        shared = {}
        PA.record_dropped(shared, 'r1', LSTAR_DROP_POSE, 237.5, 'ceiling', kind='red', world_t=239.8)
        # Immediately after drop, r1 itself stands 0.13 m away: must NOT expire.
        self.assertEqual(PA.expire_dropped_by_robots(shared, {'r1': (LSTAR_DROP_POSE['x'], LSTAR_DROP_POSE['y'], 0.)}, 240.0), [])
        self.assertEqual(len(PA.dropped_ledger(shared)), 1)
        # At 382.0 s, r3 drives through (2.83, -1.01), 0.028 m from [2.803, -1.019]: expires!
        gone = PA.expire_dropped_by_robots(shared, {'r3': LSTAR_R3_PASS_POSE}, 384.3)
        self.assertEqual(len(gone), 1)
        self.assertEqual(gone[0][1], 'r3')
        self.assertEqual(PA.dropped_ledger(shared), [])

    def test_plocal_r1_pushing_cyan1_expires_entry_by_ceiling_occupancy(self):
        shared = {}
        entry = {'rid': 'r3', 'xy': list(PLOC_GHOST), 't': 253.1, 'source': 'ceiling', 'id': 1, 'kind': 'cyan', 'world_t': 255.4, 'seen_t': 255.4, 'empty_looks': 0}
        PA.dropped_ledger(shared).append(entry)
        # r1 passes at (3.88, -1.04) -> 0.117 m <= 0.12 m from [3.807, -1.131]
        gone = PA.expire_dropped_by_robots(shared, {'r1': PLOC_R1_PUSH_POSE}, 300.9)
        self.assertEqual(len(gone), 1)
        self.assertEqual(gone[0][1], 'r1')
        self.assertEqual(PA.dropped_ledger(shared), [])

    def test_plocal_r3_survey_covering_ghost_with_no_cyan_box_expires_entry(self):
        shared = {}
        entry = {'rid': 'r3', 'xy': list(PLOC_GHOST), 't': 253.1, 'source': 'ceiling', 'id': 1, 'kind': 'cyan', 'world_t': 255.4, 'seen_t': 255.4, 'empty_looks': 0}
        PA.dropped_ledger(shared).append(entry)
        walls = G.arena_walls()
        # At 331.0 s r3 surveys from (3.395, -0.935, -0.3478) and only sees cyan_1 at its pushed spot (3.815, -2.025).
        res = PA.observe_dropped_camera(shared, PLOC_R3_SURVEY_POSE, [('cyan', PLOC_CYAN1_PUSHED)], walls,
                                        robots_arena=[(5.4, -2.9), (4.19, -0.60)], world_t=345.0,
                                        range_m=PA.LEDGER_SURVEY_RANGE_M, half_view_rad=PA.LEDGER_SURVEY_HALF_RAD, frames_to_clear=1)
        self.assertEqual(len(res['expired']), 1)
        self.assertEqual(PA.dropped_ledger(shared), [])

    def test_camera_sighting_of_same_colour_refreshes_seen_t_and_prevents_ttl_expiry(self):
        shared = {}
        entry = {'rid': 'r3', 'xy': list(PLOC_GHOST), 't': 253.1, 'source': 'ceiling', 'id': 1, 'kind': 'cyan', 'world_t': 255.4, 'seen_t': 255.4, 'empty_looks': 2}
        PA.dropped_ledger(shared).append(entry)
        walls = G.arena_walls()
        # Box IS still observed at (3.895, -1.128) (0.088 m from entry) at t=350 s: refreshes seen_t, resets empty_looks!
        res = PA.observe_dropped_camera(shared, PLOC_R3_SURVEY_POSE, [('cyan', (3.895, -1.128))], walls,
                                        robots_arena=[], world_t=350.0, frames_to_clear=1)
        self.assertEqual(res['expired'], [])
        self.assertEqual(len(res['refreshed']), 1)
        self.assertEqual(entry['seen_t'], 350.0)
        self.assertEqual(entry['empty_looks'], 0)
        # At t=400 s (144.6 s after drop, but only 50 s after refresh): still alive!
        self.assertEqual(PA.expire_dropped_by_ttl(shared, 400.0), [])
        # At t=471.0 s (>120 s after refresh): expires by TTL!
        gone = PA.expire_dropped_by_ttl(shared, 471.0)
        self.assertEqual(len(gone), 1)
        self.assertEqual(PA.dropped_ledger(shared), [])

    def test_occluding_robot_or_divider_wall_prevents_false_camera_expiry(self):
        shared = {}
        entry = {'rid': 'r1', 'xy': list(LSTAR_GHOST), 't': 237.5, 'source': 'ceiling', 'id': 1, 'kind': 'red', 'world_t': 239.8, 'seen_t': 239.8, 'empty_looks': 0}
        PA.dropped_ledger(shared).append(entry)
        walls = G.arena_walls()
        # Robot standing on the line of sight between eye (1.80, -1.10) and [2.803, -1.019] blocks clearing:
        res_occ = PA.observe_dropped_camera(shared, LSTAR_R1_APPROACH, [], walls, robots_arena=[(2.30, -1.06)], world_t=300.0,
                                            range_m=PA.LEDGER_NAV_RANGE_CARRY_M, half_view_rad=PA.LEDGER_NAV_HALF_RAD, frames_to_clear=1)
        self.assertEqual(res_occ['expired'], [])
        # Robot on destination-room side behind divider wall (x=3.9, y=-0.3) looking at [2.803, -1.019]: wall blocks clearing:
        res_wall = PA.observe_dropped_camera(shared, (3.9, -0.3, -2.5), [], walls, robots_arena=[], world_t=300.0,
                                             range_m=PA.LEDGER_NAV_RANGE_EMPTY_M, half_view_rad=PA.LEDGER_NAV_HALF_RAD, frames_to_clear=1)
        self.assertEqual(res_wall['expired'], [])
        # Another box sitting right in front of the entry (casting a shadow over it) blocks clearing:
        res_box = PA.observe_dropped_camera(shared, LSTAR_R1_APPROACH, [('cyan', (2.55, -1.04))], walls, robots_arena=[], world_t=300.0,
                                            range_m=PA.LEDGER_NAV_RANGE_CARRY_M, half_view_rad=PA.LEDGER_NAV_HALF_RAD, frames_to_clear=1)
        self.assertEqual(res_box['expired'], [])
        self.assertEqual(len(PA.dropped_ledger(shared)), 1)

    def test_lstar_carry_nav_3_empty_frames_clear_ghost_point(self):
        shared = {}
        entry = {'rid': 'r1', 'xy': list(LSTAR_GHOST), 't': 237.5, 'source': 'ceiling', 'id': 1, 'kind': 'red', 'world_t': 239.8, 'seen_t': 239.8, 'empty_looks': 0}
        PA.dropped_ledger(shared).append(entry)
        walls = G.arena_walls()
        # 2 empty frames do not expire yet (frames_to_clear=3); 3rd frame expires it!
        for k in range(2):
            r = PA.observe_dropped_camera(shared, LSTAR_R1_APPROACH, [('red', LSTAR_RED2_FINAL)], walls, robots_arena=[],
                                          world_t=500.0 + 0.1 * k, range_m=PA.LEDGER_NAV_RANGE_CARRY_M,
                                          half_view_rad=PA.LEDGER_NAV_HALF_RAD, frames_to_clear=PA.LEDGER_CLEAR_FRAMES)
            self.assertEqual(r['expired'], [])
        r3 = PA.observe_dropped_camera(shared, LSTAR_R1_APPROACH, [('red', LSTAR_RED2_FINAL)], walls, robots_arena=[],
                                       world_t=500.2, range_m=PA.LEDGER_NAV_RANGE_CARRY_M,
                                       half_view_rad=PA.LEDGER_NAV_HALF_RAD, frames_to_clear=PA.LEDGER_CLEAR_FRAMES)
        self.assertEqual(len(r3['expired']), 1)
        self.assertEqual(PA.dropped_ledger(shared), [])


class DoorApproachNeverGivesUpOnLedgerPointAlone(unittest.TestCase):
    """Part (c): exact reproduction of batch-5 L-star·shared and P·local door give-ups and fix verification."""

    def test_lstar_shared_reproduces_giveup_off_and_passes_on(self):
        # Batch 5 L-star·shared: [2.803, -1.019] (front_m=0.247, along_m=-0.081) ended r2 (321.3 s), r1 (557.8 s) and r3 (968.1 s).
        for start in (LSTAR_R2_APPROACH, LSTAR_R1_APPROACH, (1.765, -2.185, 0.074)):
            nav_off, _ = make_door_nav(start, ledger=[LSTAR_GHOST], fix=False, goal='through_door')
            nav_off._approach()
            self.assertEqual(nav_off.outcome, 'no_clear_way_to_door', start)
            self.assertIn('retry_without_camera_points', [s['decision'] for s in nav_off.steps])
            self.assertNotIn('retry_without_dropped_ledger', [s['decision'] for s in nav_off.steps])

            nav_on, body_on = make_door_nav(start, ledger=[LSTAR_GHOST], fix=True, goal='through_door')
            nav_on._approach()
            self.assertIsNone(nav_on.outcome, start)
            self.assertTrue(nav_on.dropped_points_ignored)
            decisions = [s['decision'] for s in nav_on.steps]
            self.assertIn('retry_without_dropped_ledger', decisions)
            self.assertEqual(decisions[-1], 'approach')
            self.assertEqual(nav_on.steps[-1]['standoff_m'], 0.9)
            # Closed-loop drive to the door succeeds through_door!
            G.run_nav(nav_on, body_on)
            self.assertEqual(nav_on.outcome, 'through_door', start)

    def test_plocal_returns_reproduce_giveup_off_and_pass_on(self):
        # Batch 5 P·local: [3.807, -1.131] (front_m=0.757, along_m=-0.031) ended r1 and r3 returns 0/1/2.
        for start in (PLOC_R1_RETURN_POSE, PLOC_R3_RETURN_POSE):
            nav_off, _ = make_door_nav(start, ledger=[PLOC_GHOST], fix=False, returning=True)
            nav_off._approach()
            self.assertEqual(nav_off.outcome, 'no_clear_way_to_door', start)

            nav_on, body_on = make_door_nav(start, ledger=[PLOC_GHOST], fix=True, returning=True)
            nav_on._approach()
            self.assertIsNone(nav_on.outcome, start)
            self.assertTrue(nav_on.dropped_points_ignored)
            self.assertIn('retry_without_dropped_ledger', [s['decision'] for s in nav_on.steps])
            G.run_nav(nav_on, body_on)
            self.assertEqual(nav_on.outcome, 'through_door', start)

    def test_s19_real_dropped_box_still_routed_around_without_ignoring_ledger(self):
        # S19 r2 dropped box at (2.266, -1.127) (front_m=0.784): standoff 0.5 m is reachable around it -> ledger NOT ignored!
        nav_on, _ = make_door_nav((1.8, -1.1, 0.0), ledger=[S19_DROPPED_BOX], fix=True, goal='through_door')
        nav_on._approach()
        self.assertIsNone(nav_on.outcome)
        self.assertFalse(nav_on.dropped_points_ignored)
        self.assertEqual(nav_on.steps[0]['decision'], 'approach_blind')
        self.assertEqual(nav_on.steps[0]['standoff_m'], 0.5)
        self.assertNotIn('retry_without_dropped_ledger', [s['decision'] for s in nav_on.steps])

    def test_non_ledger_blocker_still_stops_after_single_retry_without_loop(self):
        # A listed box at front_m=0.25 (NOT a ledger point) ALSO blocks every standoff: retry runs once, then stops cleanly.
        nav, _ = make_door_nav(LSTAR_R1_APPROACH, ledger=[LSTAR_GHOST], fix=True, goal='through_door')
        nav.others = [(2.80, -1.10)]
        nav._approach()
        self.assertEqual(nav.outcome, 'no_clear_way_to_door')
        self.assertEqual([s['decision'] for s in nav.steps].count('retry_without_dropped_ledger'), 1)

    def test_carry_nav_camera_hook_fires_during_door_look_and_clears_ghost(self):
        shared = {}
        PA.dropped_ledger(shared).append({'rid': 'r1', 'xy': list(LSTAR_GHOST), 't': 237.5, 'source': 'ceiling', 'id': 1, 'kind': 'red', 'world_t': 239.8, 'seen_t': 239.8, 'empty_looks': 0})
        body = G.Body(1.80, -1.10, 0.0)
        nav, _ = G.carry_nav((1.80, -1.10, 0.0), goal='through_door', body=body, switches=DTS.SWITCHES)
        nav.dropped_source = lambda: PA.dropped_in_list_frame(shared, (0., 0., 0.))
        nav.dropped_ledger_fix = True
        walls = G.arena_walls()
        hook_calls = []

        def hook(jpeg, posture, pose_list, held_kind, held_edge_fix, places):
            hook_calls.append(pose_list)
            PA.observe_dropped_camera(shared, (pose_list['x'], pose_list['y'], pose_list['yaw']), [], walls, [], 500.0,
                                      range_m=PA.LEDGER_NAV_RANGE_EMPTY_M, half_view_rad=PA.LEDGER_NAV_HALF_RAD, frames_to_clear=PA.LEDGER_CLEAR_FRAMES)

        nav.dropped_camera_hook = hook
        G.run_nav(nav, body)
        self.assertGreaterEqual(len(hook_calls), PA.LEDGER_CLEAR_FRAMES)
        self.assertEqual(PA.dropped_ledger(shared), [])
        self.assertEqual(nav.outcome, 'through_door')
        self.assertFalse(nav.dropped_points_ignored)


class OffStateByteIdenticalAndWiring(unittest.TestCase):
    """With --dropped-ledger-fix OFF, behaviour is byte-identical to commit 4f0a57b."""

    def test_golden_door_off_unchanged(self):
        golden = json.loads((HERE / 'golden_door_off.json').read_text())
        now = json.loads(json.dumps(DTS.golden_results()))
        self.assertEqual(now, golden)

    def test_place_aside_dropped_helpers_match_4f0a57b_when_fix_off(self):
        old_pa = load_at_commit('4f0a57b', 'harness/place_aside_v1.py')
        if old_pa is None:
            self.skipTest('git object 4f0a57b not available')
        s_new, s_old = {}, {}
        e_new = PA.record_dropped(s_new, 'r3', PLOC_DROP_POSE, 253.1, 'ceiling')
        e_old = old_pa.record_dropped(s_old, 'r3', PLOC_DROP_POSE, 253.1, 'ceiling')
        self.assertEqual(e_new, e_old)
        self.assertEqual(s_new, s_old)
        st_new = PA.record_stray(s_new, 'r1', LSTAR_DROP_POSE, 400.0, 'not_at_zone/ceiling')
        st_old = old_pa.record_stray(s_old, 'r1', LSTAR_DROP_POSE, 400.0, 'not_at_zone/ceiling')
        self.assertEqual(st_new, st_old)
        self.assertEqual(s_new, s_old)
        frame0 = (-0.62, -0.74, -0.2313)
        self.assertEqual(PA.dropped_in_list_frame(s_new, frame0), old_pa.dropped_in_list_frame(s_old, frame0))
        self.assertEqual(PA.clear_dropped_near(s_new, PLOC_RELISTED), old_pa.clear_dropped_near(s_old, PLOC_RELISTED))
        self.assertEqual(s_new, s_old)

    def test_carry_nav_record_and_steps_match_4f0a57b_when_fix_off(self):
        old_nm = load_at_commit('4f0a57b', 'harness/carry_nav_v1.py')
        if old_nm is None:
            self.skipTest('git object 4f0a57b not available')
        door_dict = {'x': 3.05, 'y': -1.10, 'left': [3.05, -0.85], 'right': [3.05, -1.35], 'width_m': 0.5}
        for start, ledger, ret in ((LSTAR_R1_APPROACH, [LSTAR_GHOST], False),
                                   (PLOC_R1_RETURN_POSE, [PLOC_GHOST], True),
                                   ((1.8, -1.1, 0.0), [S19_DROPPED_BOX], False)):
            b1, b2 = G.Body(*start), G.Body(*start)
            n1 = NM.CarryNav(solo, G.Places(), b1.pose(), [], 'through_door')
            n2 = old_nm.CarryNav(solo, G.Places(), b2.pose(), [], 'through_door')
            for n, b in ((n1, b1), (n2, b2)):
                n.returning = ret
                n.door_lane_fix = n.robot_points_fix = n.arrival_check = True
                n.pose_source, n.others_source = b.pose, lambda: []
                n.dropped_source = lambda l=ledger: list(l)
                n.set_arena(door_dict, G.arena_walls())
            r1, r2 = G.run_nav(n1, b1), G.run_nav(n2, b2)
            self.assertEqual(r1, r2)
            self.assertEqual(n1.record(), n2.record())
            self.assertNotIn('dropped_points_ignored', n1.record())

    def test_switch_defaults_off_and_validation(self):
        parser = argparse.ArgumentParser()
        parser.add_argument('--overhead', action='store_true')
        parser.add_argument('--multi-carry', action='store_true')
        exec_opt.add_arguments(parser)
        parse = lambda *a: exec_opt.from_args(parser, parser.parse_args(list(a)))
        self.assertIsNone(parse())
        self.assertFalse(exec_opt.Options().dropped_ledger_fix)
        self.assertNotIn('dropped_ledger_fix', exec_opt.Options().settings())
        self.assertEqual(parse('--dropped-ledger-fix', '--dropped-ledger', '--overhead', '--multi-carry').settings(),
                         {'dropped_ledger_fix': True, 'dropped_ledger': True})
        for bad in (('--dropped-ledger-fix',),
                    ('--dropped-ledger-fix', '--overhead', '--multi-carry'),
                    ('--dropped-ledger-fix', '--dropped-ledger', '--overhead'),
                    ('--dropped-ledger-fix', '--dropped-ledger', '--multi-carry')):
            with self.assertRaises(SystemExit), mock.patch('sys.stderr'):
                parse(*bad)

    def test_runner_wires_all_pickup_regrasp_recovery_and_expiry_paths(self):
        src = inspect.getsource(solo)
        # Pickup pose captured at skill=='release' before held_check back-off (reset on every trip/look_now/look_around/regrasp)
        self.assertIn("if dropped_ledger_fix and sequence.skill == 'release' and 'pickup_pose' not in carry_state:", src)
        self.assertIn("_ledger_dropped_picked_fix('held_check', carry_nav.picked)", src)
        self.assertIn("_ledger_dropped_picked_fix('carry_start', [_e['x'], _e['y']])", src)
        self.assertIn("_ledger_dropped_picked_fix('carry_plan', [_e['x'], _e['y']])", src)
        # Expiry hooks wired for ceiling occupancy, TTL, survey camera, and CarryNav/ReturnNav door looks
        self.assertIn("place_mod.expire_dropped_by_robots(shared, _poses, now)", src)
        self.assertIn("place_mod.expire_dropped_by_ttl(shared, now)", src)
        self.assertIn("_record_dropped_expired('camera_clear_survey', _res_s['expired'])", src)
        self.assertIn("_record_dropped_expired('camera_clear_nav', _res['expired'])", src)
        self.assertIn("nav.dropped_ledger_fix = True", src)
        self.assertIn("carry_nav.dropped_ledger_fix = True", src)
        # Every regrasp/recovery reset clears carry_state so pickup_pose and ledger_pick_cleared start fresh
        self.assertGreaterEqual(src.count("carry_state = {'started_at_s': None, 'arrived_at_s': None, 'wait_rows': 0, 'release_started_at_s': None,"), 5)


if __name__ == '__main__':
    unittest.main()
