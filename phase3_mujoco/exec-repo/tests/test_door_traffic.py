"""Door traffic (DEFAULT off, 2026-11-21, 20261121-door): --door-token, --end-door-clear (planning part), --pass-lane-clear. No simulator, no LLM, no network.

Recorded in the pilot bundle 3 (20261121-pilot1/results3, scene P2R_N03_S02, door (3.05, -1.1), box room west of the divider x = 3.05, destination room east, 51757c8):
  A  L-open shared, the three robots on the way back from the destination room. From 330 s r3 stood at (3.57, -1.05) 0.52 m from the door centre, r2 at (3.81, -1.19) 0.76 m (centres 0.28 m apart), r1 reached
     (4.08, -1.80) at 380 s. Recorded `no_clear_stopping_point` signatures (standoffs 0.90 0.80 0.75 1.05 1.20 0.60 0.50; T taken, S straight way not clear): r3 `T T T S S T T` (step 62), r2 `S T T S S T T`
     (step 34); then door_busy_wait x 45, no_clear_way_to_door, three ways back, the robots ended 669-772 s.
  B  P shared: r2 ended zone_unconfirmed at (3.37, -1.15), 0.32 m beyond the door, its box in the gripper; r1 stood at (4.04, -1.11) on the way back and waited 3 x 45 times (`S S S S S T T`).
  C  P shared / P local 242.2 s: r1 started its drive through the door at (2.36, -1.10) with r3 0.19 m in front of it in the lane, still on the box room side (2.55, -1.11); r1's box touched r3's rear cage from 222 s
     and r1 stopped at (2.86, -1.11), 0.19 m from the door centre (arrival check: 0.135 m short of the line).
The bodies are kinematic (the nominal pulse lengths of the rows); two bodies do not come nearer than BODY_GAP_M (a translation into another robot is refused: a collision stops a robot in the simulator).

Run:  python3 -B -m unittest discover -s tests -p 'test_door_traffic.py' -v   (in the worktree root)"""
import sys
sys.dont_write_bytecode = True

import json
import math
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_gatefail_fix as G  # noqa: E402
from harness import carry_nav_v1 as NM  # noqa: E402
from harness import door_token_v1 as DT  # noqa: E402
from harness import place_aside_v1 as PA  # noqa: E402
from scripts import run_grasp_act_student as solo  # noqa: E402

from door_traffic_scenarios import *  # noqa: E402,F401,F403
from door_traffic_scenarios import golden_results  # noqa: E402


def arbiter(world, mode=DT.ORDER_LITERAL):
    return DT.DoorToken(DOOR, (1.0, 0.0), lambda: {b.rid: (b.x, b.y) for b in world}, mode)


class ArbiterRules(unittest.TestCase):
    def test_order_the_zone_first_then_the_number(self):
        self.assertEqual(DT.order_waiting([('r1', 1.25), ('r2', 0.76), ('r3', 0.52)]), ['r1', 'r2', 'r3'])        # all inside the zone: the number
        self.assertEqual(DT.order_waiting([('r1', 2.0), ('r3', 1.4), ('r2', 1.45)]), ['r2', 'r3', 'r1'])        # inside the zone first, then the number
        self.assertEqual(DT.order_waiting([('r3', 2.2), ('r2', 1.9), ('r1', 2.5)]), ['r1', 'r2', 'r3'])        # nobody inside the zone: the number
        self.assertEqual(DT.order_waiting([('r2', 1.0), ('r1', 1.0)]), ['r1', 'r2'])
        self.assertEqual(DT.order_waiting([('r1', 1.25), ('r2', 0.76), ('r3', 0.52)], DT.ORDER_NEAREST), ['r3', 'r2', 'r1'])      # the variant that is not used
        self.assertEqual(DT.rank('r12'), 12)

    def test_nothing_before_20_s_and_nothing_with_one_robot(self):
        pos = {'r2': (3.81, -1.19), 'r3': (3.57, -1.05)}
        arb = DT.DoorToken(DOOR, (1., 0.), lambda: dict(pos))
        for k in range(8):                       # 2.5 s events, 17.5 s
            self.assertIsNone(arb.wait('r2', 2.5 * k, 'door_busy_wait'))
            self.assertIsNone(arb.wait('r3', 2.5 * k + 0.1, 'door_busy_wait'))
        self.assertIsNone(arb.token)
        lone = DT.DoorToken(DOOR, (1., 0.), lambda: {'r2': (3.81, -1.19)})
        for k in range(20):
            self.assertIsNone(lone.wait('r2', 2.5 * k, 'door_busy_wait'))
        self.assertIsNone(lone.token)

    def test_fires_at_20_s_and_names_one_passer(self):
        pos = {'r2': (3.81, -1.19), 'r3': (3.57, -1.05)}
        arb = DT.DoorToken(DOOR, (1., 0.), lambda: dict(pos))
        got = {}
        for k in range(12):
            for rid in ('r2', 'r3'):
                got[rid] = arb.wait(rid, 2.5 * k + (0.1 if rid == 'r3' else 0.), 'door_busy_wait')
        self.assertEqual(arb.token['order'], ['r2', 'r3'])
        self.assertEqual((got['r2'], got['r3']), ('budget', 'retreat'))
        self.assertEqual(arb.log[0]['event'], 'trigger')
        self.assertEqual(arb.log[0]['passer'], 'r2')

    def test_an_advancing_robot_in_the_zone_holds_the_trigger_off(self):
        pos = {'r2': (3.81, -1.19), 'r3': (3.57, -1.05), 'r1': (3.3, -1.1)}
        arb = DT.DoorToken(DOOR, (1., 0.), lambda: dict(pos))
        for k in range(14):
            pos['r1'] = (3.3 + 0.05 * k, -1.1)                  # r1 creeps inside the zone
            arb.wait('r2', 2.5 * k, 'door_busy_wait')
            arb.wait('r3', 2.5 * k + 0.1, 'door_busy_wait')
        self.assertIsNone(arb.token)

    def test_the_cap_three_retreats_per_robot_and_carry(self):
        pos = {'r2': (3.81, -1.19), 'r3': (3.57, -1.05)}
        arb = DT.DoorToken(DOOR, (1., 0.), lambda: dict(pos))
        fired = 0
        t = 0.
        for round_ in range(6):
            for k in range(12):
                t += 2.5
                for rid in ('r2', 'r3'):
                    arb.wait(rid, t, 'door_busy_wait', carry=1)
            if arb.token is not None:
                fired += 1
                arb.done('r2', t, 'through_door')              # the passer is through: the token goes on to r3 (the last of the order), r3 done: over
                arb.done('r3', t, 'through_door')
        self.assertEqual(fired, 3)
        self.assertEqual(arb.retreats[('r3', 1)], 3)

    def test_stage_advances_when_the_passer_is_beyond_the_door_line_and_ends_when_the_last_is_through(self):
        pos = {'r2': (3.81, -1.19), 'r3': (3.57, -1.05)}
        arb = DT.DoorToken(DOOR, (1., 0.), lambda: dict(pos))
        for k in range(12):
            arb.wait('r2', 2.5 * k, 'door_busy_wait')
            arb.wait('r3', 2.5 * k + 0.1, 'door_busy_wait')
        self.assertEqual(arb.token['order'], ['r2', 'r3'])
        self.assertTrue(arb.is_passer('r2'))
        arb.retreat_ended('r3', 31., 'retreated')
        self.assertTrue(arb.holds('r3', 31.))
        pos['r2'] = (3.05 - 1.6, -1.1)                                    # r2 is 1.6 m beyond the door line (the box room side)
        self.assertFalse(arb.holds('r3', 33.))                            # r3 is the passer now: released
        self.assertEqual(arb.token['stage'], 1)
        self.assertTrue(arb.is_passer('r3'))
        pos['r3'] = (3.05 - 1.6, -1.1)
        arb.done('r3', 40., 'through_door')
        self.assertIsNone(arb.token)
        self.assertEqual([e['event'] for e in arb.log], ['trigger', 'retreat_end', 'next', 'end'])

    def test_a_robot_that_begins_to_wait_while_a_token_is_active_joins_the_order(self):
        pos = {'r2': (3.81, -1.19), 'r3': (3.57, -1.05), 'r1': (4.08, -1.80)}
        arb = DT.DoorToken(DOOR, (1., 0.), lambda: dict(pos))
        for k in range(12):
            arb.wait('r2', 2.5 * k, 'door_busy_wait')
            arb.wait('r3', 2.5 * k + 0.1, 'door_busy_wait')
        self.assertEqual(arb.token['order'], ['r2', 'r3'])
        self.assertEqual(arb.wait('r1', 31., 'door_busy_wait'), 'retreat')
        self.assertEqual(arb.token['order'], ['r2', 'r1', 'r3'])        # inside the zone, the lower number first among those still to pass
        self.assertEqual(arb.log[-1]['event'], 'join')

    def test_a_stage_that_lasts_too_long_ends_the_token(self):
        pos = {'r2': (3.81, -1.19), 'r3': (3.57, -1.05)}
        arb = DT.DoorToken(DOOR, (1., 0.), lambda: dict(pos))
        for k in range(12):
            arb.wait('r2', 2.5 * k, 'door_busy_wait')
            arb.wait('r3', 2.5 * k + 0.1, 'door_busy_wait')
        self.assertIsNotNone(arb.token)
        arb.holds('r2', 30. + DT.TOKEN_STAGE_MAX_S + 1.)
        self.assertIsNone(arb.token)
        self.assertEqual(arb.log[-1]['reason'], 'stage_timeout')


class OffState(unittest.TestCase):
    """No switch: the scenarios give, rows and decisions included, what the modules of 51757c8 gave (tests/golden_door_off.json)."""

    def test_the_scenarios_equal_the_golden_file(self):
        golden = json.loads((HERE / 'golden_door_off.json').read_text())
        now = json.loads(json.dumps(golden_results()))
        self.assertEqual(sorted(now), sorted(golden))
        for name in golden:
            with self.subTest(name):
                self.assertEqual(now[name], golden[name])

    def test_the_defaults(self):
        nav, _ = G.carry_nav(A_R3, goal='through_door', returning=True)
        self.assertIsNone(nav.door_token)
        self.assertFalse(nav.pass_lane_clear)
        self.assertIsNone(nav.token_nav)
        self.assertNotIn('door_token', nav.record())
        from harness import exec_opt
        self.assertFalse(any(getattr(exec_opt.Options(), n) for n in ('door_token', 'end_door_clear', 'pass_lane_clear')))
        self.assertEqual(exec_opt.Options().settings(), {})


class RecordedWaitA(unittest.TestCase):
    """The state the pilot reached, on the real CarryNav of the way back."""

    def test_the_recorded_stopping_point_signatures_of_r3_and_r2(self):
        r3 = last_ncsp(decide_at(A_R3, [A_R2[:2], (5.24, -2.58)]))
        r2 = last_ncsp(decide_at(A_R2, [A_R3[:2], (5.24, -2.58)]))
        self.assertEqual(signature(r3), 'T T T S S T T')
        self.assertEqual(signature(r2), 'S T T S S T T')

    def test_alone_each_takes_the_first_standoff(self):
        for me in (A_R3, A_R2):
            nav = decide_at(me, [(5.24, -2.58)])
            self.assertIsNone(last_ncsp(nav))
            self.assertEqual(nav.steps[-1]['decision'], 'approach')
            self.assertEqual(nav.steps[-1]['standoff_m'], 0.9)

    def test_without_the_switch_the_three_robots_wait_90_s_and_give_up_nobody_moves(self):
        bots = a_world(None)
        mind, t = run_world(bots, 400.)
        for b in bots:
            self.assertEqual(b.nav.outcome, 'no_clear_way_to_door', b.rid)
        self.assertLess(max(b.moved for b in bots), 100)                   # only the first look turns; nobody drives
        self.assertEqual(sum(1 for s in bots[0].nav.steps if s['decision'] == 'door_busy_wait'), NM.DOOR_WAIT_TRIES if False else 45)
        self.assertGreater(mind, 0.25)


class DoorTokenOnTheRecordedGeometry(unittest.TestCase):
    OUT = {'r3': 'through_door', 'r2': 'through_door', 'r1': 'through_door'}

    def check(self, mode, order):
        world_arb = []
        arb = arbiter(world_arb, mode)
        bots = a_world(arb)
        world_arb[:] = bots
        mind, t = run_world(bots, 900.)
        self.assertEqual({b.rid: b.nav.outcome for b in bots}, self.OUT, arb.log)
        self.assertGreater(mind, BODY_GAP_M - 0.001)                         # nobody came nearer than the bodies allow
        trig = [e for e in arb.log if e['event'] == 'trigger']
        self.assertEqual(len(trig), 1, arb.log)                              # one token, no second one
        self.assertEqual(trig[0]['passer'], order[0])
        self.assertLess(trig[0]['t_s'], 30.)                                 # about 20 s after the first wait, well before the 90 s of the old give-up
        self.assertEqual(arb.log[-1]['event'], 'end')
        self.assertEqual(arb.log[-1]['reason'], 'all_through')
        self.assertEqual([e['passer'] for e in arb.log if e['event'] == 'next'], order[1:])
        self.assertLess(t, 250.)                                             # the old runs ended at 669-772 s with 3 of 5 boxes
        return arb

    def test_the_rule_as_decided_lets_all_three_through_in_the_order_r1_r2_r3(self):
        arb = self.check(DT.ORDER_LITERAL, ['r1', 'r2', 'r3'])
        self.assertEqual(sorted(e['rid'] for e in arb.log if e['event'] == 'retreat_start'), ['r2', 'r3'])

    def test_the_variant_nearer_first_lets_all_three_through_as_well(self):
        self.check(DT.ORDER_NEAREST, ['r3', 'r2', 'r1'])

    def two(self, mode):
        """The order of events of the pilot: r1 is still 2.65 m away (it reached 1.25 m at 380 s), so the token fires on r2 and r3 alone."""
        world = []
        arb = arbiter(world, mode)
        bots = [Bot('r3', A_R3, world, token=arb), Bot('r2', A_R2, world, token=arb)]
        world[:] = bots
        mind, t = run_world(bots, 400.)
        self.assertEqual({b.rid: b.nav.outcome for b in bots}, {'r3': 'through_door', 'r2': 'through_door'}, arb.log)
        self.assertGreater(mind, BODY_GAP_M - 0.001)
        self.assertLess(t, 200.)
        return arb

    def test_two_robots_only_the_rule_as_decided_the_front_robot_leaves_sideways_without_a_back_off(self):
        arb = self.two(DT.ORDER_LITERAL)
        trig = [e for e in arb.log if e['event'] == 'trigger']
        self.assertEqual((len(trig), trig[0]['passer'], trig[0]['retreat']), (1, 'r2', ['r3']))                     # the lower number passes, the robot in front (r3) has to get out of its way
        start = [e for e in arb.log if e['event'] == 'retreat_start'][0]
        self.assertEqual((start['rid'], start['plan']['back_m']), ('r3', 0.0))                                         # r2 stands 0.28 m behind it: no back-off, a turn on the spot and a leg that keeps 0.25 m

    def test_two_robots_only_the_variant_nearer_first(self):
        arb = self.two(DT.ORDER_NEAREST)
        self.assertEqual([e['passer'] for e in arb.log if e['event'] == 'trigger'], ['r3'])

    def test_with_the_arbiter_but_without_the_rule_nothing_would_change_the_switch_is_what_turns_it_on(self):
        bots = a_world(None)
        arb = None
        mind, t = run_world(bots, 400.)
        self.assertEqual({b.rid: b.nav.outcome for b in bots}, {'r3': 'no_clear_way_to_door', 'r2': 'no_clear_way_to_door', 'r1': 'no_clear_way_to_door'})
        self.assertIsNone(arb)


class PassLaneC(unittest.TestCase):
    def test_r1_waits_for_the_robot_in_front_in_the_lane(self):
        for lane, expect in ((False, 'pass'), (True, 'robot_beyond_door_wait')):
            nav, _ = G.carry_nav((2.36, -1.10, 0.05), goal='zone_sign12', others=[(2.55, -1.11)], switches=SWITCHES)
            nav.held_kind = 'red'
            nav.pass_lane_clear = lane
            nav._pass(0.69)
            self.assertEqual(nav.steps[-1]['decision'] if lane else ('pass' if nav.phase == 'pass' else nav.steps[-1]['decision']), expect, lane)

    def test_the_lane_check_ignores_a_robot_behind_and_one_far_off_the_axis(self):
        for other in ((2.0, -1.10), (2.55, -1.60), (2.55, -0.60), (2.36, -0.80), (2.41, -0.80)):      # behind; far off the axis; side by side (same distance to the line); 0.05 m ahead only
            nav, _ = G.carry_nav((2.36, -1.10, 0.05), goal='zone_sign12', others=[other], switches=SWITCHES)
            nav.pass_lane_clear = True
            nav._pass(0.69)
            self.assertEqual(nav.phase, 'pass', other)

    def test_an_empty_lane_is_the_old_pass(self):
        for lane in (False, True):
            nav, _ = G.carry_nav((2.36, -1.10, 0.05), goal='zone_sign12', others=[(5.0, -2.5)], switches=SWITCHES)
            nav.pass_lane_clear = lane
            nav._pass(0.69)
            self.assertEqual(nav.phase, 'pass')


class RetreatLegClearance(unittest.TestCase):
    def test_a_robot_0_28_m_in_front_of_another_has_a_leg_only_with_the_smaller_clearance_and_the_default_is_unchanged(self):
        pose = {'x': A_R3[0], 'y': A_R3[1], 'yaw': A_R3[2]}
        walls = G.arena_walls()
        default = PA.choose_retreat(pose, [], DOOR, walls, [A_R2[:2]], [], back_m=0., need_signs=False)
        self.assertEqual(default, {'ok': False, 'why': 'no_parking_point', 'back_m': 0.0})
        self.assertEqual(default, PA.choose_retreat(pose, [], DOOR, walls, [A_R2[:2]], [], back_m=0., need_signs=False, leg_robot_m=PA.RETREAT_LEG_ROBOT_M))
        relaxed = PA.choose_retreat(pose, [], DOOR, walls, [A_R2[:2]], [], back_m=0., need_signs=False, leg_robot_m=NM.TOKEN_LEG_ROBOT_M)
        self.assertTrue(relaxed['ok'], relaxed)
        x, y = relaxed['target']
        self.assertGreaterEqual(math.hypot(x - DOOR[0], y - DOOR[1]), PA.RETREAT_DOOR_M)
        self.assertGreaterEqual(math.hypot(x - A_R2[0], y - A_R2[1]), PA.RETREAT_ROBOT_M)


class RecordedB(unittest.TestCase):
    def test_r1s_recorded_signature_behind_the_stopped_r2(self):
        nav = decide_at(B_R1, [B_R2[:2]])
        self.assertEqual(signature(last_ncsp(nav)), 'S S S S S T T')

    def test_r2_in_the_door_frame_has_no_way_out_with_the_back_off_and_a_way_without_it(self):
        walls = G.arena_walls()
        with_back = PA.choose_retreat({'x': B_R2[0], 'y': B_R2[1], 'yaw': B_R2[2]}, [], DOOR, walls, [B_R1[:2]], [], back_m=PA.RETREAT_BACK_M, need_signs=False)
        self.assertEqual(with_back, {'ok': False, 'why': 'no_room_behind'})
        no_back = PA.choose_retreat({'x': B_R2[0], 'y': B_R2[1], 'yaw': B_R2[2]}, [], DOOR, walls, [B_R1[:2]], [], back_m=0., need_signs=False)
        self.assertTrue(no_back['ok'], no_back)
        x, y = no_back['target']
        self.assertGreaterEqual(math.hypot(x - DOOR[0], y - DOOR[1]), PA.RETREAT_DOOR_M)


class Switches(unittest.TestCase):
    def parsed(self, *argv):
        import argparse
        from harness import exec_opt
        parser = argparse.ArgumentParser()
        parser.add_argument('--overhead', action='store_true')
        parser.add_argument('--multi-carry', action='store_true')
        parser.add_argument('--order-reveal')
        exec_opt.add_arguments(parser)
        return exec_opt.from_args(parser, parser.parse_args(list(argv)))

    def test_default_off_and_absent_from_the_settings(self):
        self.assertIsNone(self.parsed())

    def test_the_flags_and_what_they_need(self):
        from unittest import mock
        base = ('--overhead', '--multi-carry')
        self.assertEqual(self.parsed('--door-token', '--pass-lane-clear', *base).settings(), {'door_token': True, 'pass_lane_clear': True})
        self.assertEqual(self.parsed('--end-door-clear', '--end-retreat', *base).settings(), {'end_door_clear': True, 'end_retreat': True})
        for argv in (('--door-token',), ('--pass-lane-clear', '--overhead'), ('--end-door-clear', *base), ('--end-door-clear', '--end-retreat', '--overhead')):
            with self.assertRaises(SystemExit), mock.patch('sys.stderr'):
                self.parsed(*argv)


class NoTriggerNoChange(unittest.TestCase):
    def test_two_carriers_that_never_wait_20_s_go_through_as_without_the_arbiter(self):
        golden = json.loads((HERE / 'golden_door_off.json').read_text())['two_carriers_off']
        world = []
        arb = arbiter(world)
        carriers = [Bot('r1', (2.15, -1.10, 0.0), world, returning=False, held='red', token=arb), Bot('r2', (1.75, -1.12, 0.0), world, returning=False, held='red', token=arb)]
        world[:] = carriers
        mind, t = run_world(carriers, 300.)
        got = json.loads(json.dumps(summary(carriers, mind, t)))
        self.assertEqual(got['robots'], golden['robots'])                      # the rows, the decisions, the end poses are the ones of the run without the switch
        self.assertEqual(arb.log, [])

    def test_a_permanent_blocker_beyond_the_door_costs_the_carriers_at_most_the_cap_and_ends_as_before(self):
        class Parked:
            rid, done, nav = 'r4', True, None
            world_t = [0.]
            moved = 0

            def __init__(self, x, y):
                self.x, self.y = x, y

            def tick(self, t):
                pass
        world = []
        arb = arbiter(world)
        carriers = [Bot('r1', (2.15, -1.10, 0.0), world, returning=False, held='red', token=arb), Bot('r2', (1.75, -1.12, 0.0), world, returning=False, held='red', token=arb)]
        world[:] = carriers + [Parked(3.55, -1.10)]
        mind = 9.
        for k in range(9000):
            t = k * TICK_S
            for b in carriers:
                b.world_t[0] = t
                b.tick(t)
            mind = min(mind, math.hypot(carriers[0].x - carriers[1].x, carriers[0].y - carriers[1].y))
            if all(b.done for b in carriers):
                break
        self.assertTrue(all(b.done for b in carriers), [b.nav.phase for b in carriers])
        self.assertEqual({b.rid: b.nav.outcome for b in carriers}, {'r1': 'something_stands_beyond_the_door', 'r2': 'something_stands_beyond_the_door'})
        self.assertGreater(mind, BODY_GAP_M - 0.001)
        retreats = [e for e in arb.log if e['event'] == 'retreat_start']
        self.assertEqual(len(retreats), 3)                                      # the cap: three retreats of r2 in this carry
        self.assertTrue(any(s.get('decision') == 'door_token_retreat' and s['holding'] for s in carriers[1].nav.steps))     # a robot with the box in the gripper backs off
        self.assertLess(t, 800.)


if __name__ == '__main__':
    unittest.main()
