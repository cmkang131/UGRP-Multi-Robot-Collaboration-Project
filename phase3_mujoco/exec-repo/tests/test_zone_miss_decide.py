"""--zone-miss-decide (DEFAULT off, 2026-11-21, 20261121-pilot1 TASK-FIX2 item 2): a carry that ends short of its set-down point does not end the robot. No simulator, no LLM, no network.

Recorded (P2-PILOT-N03-K01-P-SHR-r3, scene P2R_N03_S02, a58dad1, `--arrival-check`): the check was right, the boxes lay outside the zone; the carry ended `not_at_zone` and with it the robot's run.
  r3 carry 1  540.6 s  zone_final: pose (0.818, 0.052, 0.594), target (1.74, 0.063) (its list frame), box point 0.685 m from the target (limit 0.60 m)   -> "My run is over" at 554.5 s
  r2 carry 2  620.3 s  zone_final: pose (-1.295, -3.459, -1.8), target (-1.251, -4.361), 0.611 m                                                         -> "my run ... stopped before the zone", ended at 634.1 s
The end is the else-branch after `sequence.update` in run_steps (`sequence_finished = True; break` for every outcome but at_zone / put_down) and, on the team side, planner_feedback (`chance_off`, the text
CARRY_STOPPED_TEXT "... my run ends here", the single option "finish my run"). With the switch (needs the planner side: a reference plan keeps the old end):
  zone_final miss  -> the box stays in the gripper (nav phase 'zone_miss'); the runner asks the planner side (hooks.zone_miss): the destination point again, options = the same zone / wait / put the box down here
                      (the existing option keys and texts), told "I stopped before reaching the <zone> and I still hold the <box>."; retry re-plans the drive from the measured pose; put_down is the existing path
                      (outcome put_down -> the 'next' point); at most ZONE_MISS_MAX = 2 decisions per carry and ZONE_MISS_ASKS_MAX = 3 asks per decision (then put_down).
  a carry that still ends not_at_zone (third miss, a failed pass) -> awaits_next: the 'next' point (look around / go back / finish), not the end of the run.

Run:  python3 -B -m unittest discover -s tests -p 'test_zone_miss_decide.py' -v   (in the worktree root)"""
import sys
sys.dont_write_bytecode = True

import argparse
import inspect
import itertools
import math
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_gatefail_fix as G  # noqa: E402  (the kinematic body and the fake place memory of the nav tests)
import test_order_reveal as R  # noqa: E402
import scripts.run_team_carry as TEAM  # noqa: E402
from harness import carry_nav_v1 as NM  # noqa: E402
from harness import exec_opt  # noqa: E402
from scripts import run_grasp_act_student as solo  # noqa: E402

R3_MISS = {'pose': {'x': 0.818, 'y': 0.052, 'yaw': 0.594}, 'target': (1.74, 0.063), 'gap_m': 0.685}      # P-SHR r3 carry 1, 540.6 s (summary carry_to.nav.steps arrival_check, list frame)
R2_MISS = {'pose': {'x': -1.295, 'y': -3.459, 'yaw': -1.8}, 'target': (-1.251, -4.361), 'gap_m': 0.611}   # P-SHR r2 carry 2, 620.3 s
SWITCHES = ('arrival_check', 'zone_miss_decide')


def at_the_miss(rec, switches=SWITCHES, **kw):
    """The real CarryNav at the end of the drive to the set-down point with the recorded pose and target; `_next()` runs the arrival check."""
    nav, body = G.carry_nav((rec['pose']['x'], rec['pose']['y'], rec['pose']['yaw']), switches=switches, **kw)
    nav.pose = dict(rec['pose'])
    nav.phase, nav.set_down_target = 'zone_final', tuple(rec['target'])
    nav._next()
    return nav, body


class RecordedMisses(unittest.TestCase):
    def test_the_recorded_gaps(self):
        for rec in (R3_MISS, R2_MISS):
            p = rec['pose']
            box = (p['x'] + solo.CARRY_SETDOWN_M * math.cos(p['yaw']), p['y'] + solo.CARRY_SETDOWN_M * math.sin(p['yaw']))
            self.assertAlmostEqual(math.hypot(box[0] - rec['target'][0], box[1] - rec['target'][1]), rec['gap_m'], places=3)
            self.assertGreater(rec['gap_m'], NM.ZONE_ARRIVE_M)

    def test_off_the_carry_ends_not_at_zone_as_recorded(self):
        for rec in (R3_MISS, R2_MISS):
            nav, _ = at_the_miss(rec, switches=('arrival_check',))
            self.assertEqual((nav.outcome, nav.phase), ('not_at_zone', 'lower'))
            self.assertNotIn('zone_misses', nav.record())

    def test_on_the_box_stays_held_and_the_planner_side_decides(self):
        for rec in (R3_MISS, R2_MISS):
            nav, _ = at_the_miss(rec)
            self.assertEqual((nav.outcome, nav.phase, nav.finished), (None, 'zone_miss', False))
            check = [s for s in nav.steps if s['decision'] == 'arrival_check'][0]
            self.assertEqual((check['ok'], check['gap_m'], check['asked']), (False, rec['gap_m'], 1))
            self.assertEqual(nav.record()['zone_misses'], 1)

    def test_while_it_waits_the_robot_stands_with_the_arm_where_it_was(self):
        nav, _ = at_the_miss(R3_MISS)
        level = nav.arm[-1] if nav.arm else None
        for _ in range(60):
            wheels, seconds, lvl = nav.step(b'', {})
            self.assertFalse(any(wheels))
            if level is not None:
                self.assertEqual(lvl, level)
        self.assertEqual((nav.phase, nav.finished), ('zone_miss', False))


def drive(nav, body, answers, limit=20000):
    """Tick the nav; every tick it stands in 'zone_miss' the next answer of `answers` is given (None = no answer yet, 'retry', 'put_down'). -> (what was asked at each miss, rows ticked)."""
    asked, rows = [], 0
    for _ in range(limit):
        if nav.phase == 'zone_miss' and not nav.finished and answers:
            ans = answers.pop(0)
            if ans == 'retry':
                asked.append(('retry', nav.zone_misses, nav.retry_zone()))
            elif ans == 'put_down':
                self_ok = nav.put_down()
                asked.append(('put_down', nav.zone_misses, self_ok))
        row = nav.step(b'', {})
        if row is None:
            return asked, rows
        rows += 1
        body.move(row[0])
    raise AssertionError('nav did not end (phase %s)' % nav.phase)


class Kinematic(unittest.TestCase):
    def carry(self, blocked, switches=SWITCHES):
        body = G.Body(1.6, -1.0, 0.0)
        body.blocked = blocked
        nav, body = G.carry_nav((1.6, -1.0, 0.0), body=body, switches=switches)
        return nav, body

    def test_a_jam_short_of_the_zone_stops_in_zone_miss_off_it_ends_not_at_zone(self):
        for switches, phase, outcome in (((SWITCHES), 'zone_miss', None), (('arrival_check',), 'done', 'not_at_zone')):
            nav, body = self.carry(lambda x, y: x > 4.9, switches)
            for _ in range(20000):
                row = nav.step(b'', {})
                if row is None or nav.phase == 'zone_miss':
                    break
                body.move(row[0])
            self.assertEqual((nav.phase, nav.outcome), (phase, outcome))
            self.assertGreater([s for s in nav.steps if s['decision'] == 'arrival_check'][-1]['gap_m'], NM.ZONE_ARRIVE_M)

    def test_retry_replans_from_the_measured_pose_and_arrives_when_the_way_is_free(self):
        jam = {'on': True}
        nav, body = self.carry(lambda x, y: jam['on'] and x > 4.9)
        # run to the first miss, free the way (what a routed-around retry does), then answer retry
        for _ in range(20000):
            row = nav.step(b'', {})
            if nav.phase == 'zone_miss':
                break
            body.move(row[0])
        self.assertEqual(nav.phase, 'zone_miss')
        jam['on'] = False
        self.assertTrue(nav.retry_zone())
        asked, _ = drive(nav, body, [])
        self.assertEqual((nav.outcome, nav.finished), ('at_zone', True))
        decisions = [s['decision'] for s in nav.steps]
        self.assertIn('zone_miss_retry', decisions)
        self.assertEqual([s['ok'] for s in nav.steps if s['decision'] == 'arrival_check' and s['where'] == 'zone_final'], [False, True])

    def test_a_third_miss_ends_the_carry_not_at_zone_after_two_decisions(self):
        nav, body = self.carry(lambda x, y: x > 4.9)          # the way stays blocked: every retry misses again
        asked, _ = drive(nav, body, [None, 'retry', None, 'retry'])
        self.assertEqual(NM.ZONE_MISS_MAX, 2)
        self.assertEqual((nav.outcome, nav.finished), ('not_at_zone', True))
        self.assertEqual(nav.record()['zone_misses'], 2)
        self.assertEqual(asked, [('retry', 1, True), ('retry', 2, True)])
        self.assertEqual(len([s for s in nav.steps if s['decision'] == 'arrival_check' and s['where'] == 'zone_final']), 3)

    def test_put_down_in_zone_miss_ends_the_carry_put_down(self):
        nav, body = self.carry(lambda x, y: x > 4.9)
        asked, _ = drive(nav, body, [None, 'put_down'])
        self.assertEqual(asked, [('put_down', 1, True)])
        self.assertEqual((nav.outcome, nav.finished), ('put_down', True))

    def test_switched_off_the_phase_never_exists_and_the_record_keys_are_the_old_ones(self):
        nav, body = self.carry(lambda x, y: x > 4.9, ('arrival_check',))
        seen = set()
        for _ in range(20000):
            row = nav.step(b'', {})
            seen.add(nav.phase)
            if row is None:
                break
            body.move(row[0])
        self.assertNotIn('zone_miss', seen)
        self.assertNotIn('zone_misses', nav.record())
        self.assertFalse(NM.CarryNav(solo, G.Places(), {'x': 0., 'y': 0., 'yaw': 0.}, [], 'zone_sign12').zone_miss_decide)


class PlacesByPhase(G.Places):
    """The place memory of the pilot's configuration: no known zone; `zone(colour, phase)` answers from what was seen in that look phase (PlaceMemory.zone filters its stored paint points by phase)."""

    def __init__(self):
        super().__init__()
        self.calls = []

    def zone(self, colour, phase=None):
        self.calls.append(phase)
        return {'kind': 'zone_' + colour, 'x': 5.67, 'y': -2.75, 'points': 60, 'spread_m': [0.1, 0.1]} if phase in ('zone_close', 'zone_scan') else None


class RetryWithTheMemoryOfThePilot(unittest.TestCase):
    """The pilot runs with --zone-confirm-close and no known zone: re-entering `zone_near` asks the place memory for the close look again; it must find the reading it already had, else the carry would go to
    _retry_zone_look and possibly end zone_unconfirmed (the robot lost). PlaceMemory.zone(colour, phase) is a pure filter of the stored points, so a second call gives the same reading."""

    def test_the_retry_reuses_the_close_reading_and_plans_the_drive_again(self):
        places = PlacesByPhase()
        nav = NM.CarryNav(solo, places, {'x': 4.3, 'y': -2.6, 'yaw': 0.0}, [], 'zone_sign12', held_kind='red', zone_confirm_close=True)
        nav.set_arena(G.door_dict(), G.arena_walls())
        body = G.Body(4.3, -2.6, 0.0)
        nav.pose_source = body.pose
        nav.others_source = lambda: []
        for name in SWITCHES:
            setattr(nav, name, True)
        nav.pose = body.pose()
        nav.phase, nav.set_down_target = 'zone_final', (5.67, -2.75)
        nav.zone_seen['close'] = places.zone('sign12', 'zone_close')
        body.x, body.y = 4.3, -2.6
        nav.pose = body.pose()
        nav._next()                                                          # the drive ended 1.0 m short: the arrival check misses
        self.assertEqual((nav.phase, nav.outcome), ('zone_miss', None))
        self.assertTrue(nav.retry_zone())
        calls_before = len(places.calls)
        row = nav.step(b'', {})
        self.assertIsNotNone(row)
        self.assertEqual(nav.phase, 'zone_final')                            # re-planned, driving again
        self.assertEqual(places.calls[calls_before:], ['zone_close'])         # asked for the close reading of the look phase, and got it
        self.assertEqual(nav.zone_retries, 0)                                # no `_retry_zone_look`, no `zone_unconfirmed`
        self.assertNotIn('zone_not_seen_close_sweep', [s['decision'] for s in nav.steps])
        self.assertIn('set_down_in_zone', [s['decision'] for s in nav.steps])


class Options(unittest.TestCase):
    def test_destination_options_for_a_miss_are_the_existing_keys_and_texts(self):
        with mock.patch.object(TEAM, 'ZONES', TEAM.SIGN_ZONES):
            full = TEAM.destination_options(True)
            miss = TEAM.zone_miss_options('sign11', True)
        self.assertEqual([o['key'] for o in miss], ['zone:sign11', 'wait', 'put_down'])
        for o in miss:
            self.assertIn(o, full)                           # no new key, no new text: the planner host reads the same menu
        self.assertEqual(miss[0]['text'], 'transport the box I am holding to the <sign11 zone>')
        self.assertNotIn('zone:sign12', [o['key'] for o in miss])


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


class PlannerSide(unittest.TestCase):
    def build(self, answers, *, switch=True, sends_messages=True):
        clock, log = [100.], []
        brain = FakeBrain(answers)
        brain.sends_messages = sends_messages
        with mock.patch.object(TEAM, 'ZONES', TEAM.SIGN_ZONES):
            choose_box, destination, gate, state = TEAM.hooks('r3', brain, lambda: clock[0], log, multi_carry=True, **({'zone_miss_decide': True} if switch else {}))
        state.update(picked='cyan', dest='zone_sign11', holding=True, go=True)
        return state, brain, clock, log

    def ask(self, state, clock, miss=1):
        with mock.patch.object(TEAM, 'ZONES', TEAM.SIGN_ZONES):
            return state['zone_miss_fn']({'zone': 'sign11', 'miss': miss})

    def test_retry(self):
        state, brain, clock, log = self.build(['zone:sign11'])
        self.assertEqual(self.ask(state, clock), 'retry')
        self.assertEqual(brain.decisions, [(100.0, 'destination', ['zone:sign11', 'wait', 'put_down'])])
        self.assertIn('I stopped before reaching the <sign11 zone> and I still hold the <cyan box>.', [f['progress'] for _r, f in brain.told if 'progress' in f])
        self.assertEqual(state['dest'], 'zone_sign11')                   # the destination is unchanged
        self.assertEqual([(m['miss'], m['answer']) for m in state['zone_misses']], [(1, 'retry')])
        self.assertEqual([row.get('zone_miss') for row in log if row['point'] == 'destination'], [1])    # the ask is marked in the decision log

    def test_put_down_is_the_existing_path(self):
        state, brain, clock, log = self.build(['put_down'])
        self.assertEqual(self.ask(state, clock), 'put_down')
        self.assertEqual(state['dest'], 'put_down')
        self.assertEqual(state['put_down']['point'], 'zone_miss')

    def test_waiting_three_times_puts_the_box_down_the_robot_cannot_stand_for_good(self):
        state, brain, clock, log = self.build(['wait', 'wait', 'wait', 'wait'])
        answers = []
        for t in range(100, 400, 21):                                      # RETHINK_S = 20 s between asks
            clock[0] = float(t)
            answers.append(self.ask(state, clock))
            if answers[-1] is not None:
                break
        self.assertEqual([a for a in answers if a is not None], ['put_down'])
        self.assertEqual(len(brain.decisions), TEAM.ZONE_MISS_ASKS_MAX)
        self.assertTrue(state['zone_misses'][-1]['forced'])
        self.assertEqual(state['dest'], 'put_down')

    def test_a_second_miss_is_a_new_decision(self):
        state, brain, clock, log = self.build(['zone:sign11', 'put_down'])
        self.assertEqual(self.ask(state, clock, miss=1), 'retry')
        clock[0] = 150.0
        self.assertEqual(self.ask(state, clock, miss=2), 'put_down')
        self.assertEqual([(m['miss'], m['answer']) for m in state['zone_misses']], [(1, 'retry'), (2, 'put_down')])

    def test_off_and_for_a_reference_plan_there_is_no_hook(self):
        state, *_ = self.build([], switch=False)
        self.assertNotIn('zone_miss_fn', state)
        state, *_ = self.build([], switch=True, sends_messages=False)
        self.assertNotIn('zone_miss_fn', state)
        self.assertFalse(inspect.signature(TEAM.hooks).parameters['zone_miss_decide'].default)

    def test_the_report_text_after_a_not_at_zone_that_does_not_end_the_run(self):
        self.assertIn('my run ends here', TEAM.carry_end_report('not_at_zone', 'zone_sign11', multi_carry=True))      # off: as recorded
        text = TEAM.carry_end_report('not_at_zone', 'zone_sign11', multi_carry=True, zone_miss=True)
        self.assertEqual(text, 'My carry stopped before the zone. I set the box down where I stand.')
        self.assertNotIn('ends here', text)
        for outcome, dest in itertools.product(('at_zone', 'put_down', 'box_not_held', 'door_not_found', None), ('zone_sign11', None)):
            for multi in (False, True):
                self.assertEqual(TEAM.carry_end_report(outcome, dest, multi_carry=multi, zone_miss=True), TEAM.carry_end_report(outcome, dest, multi_carry=multi))      # only not_at_zone changes


class RunnerSide(unittest.TestCase):
    def test_awaits_next_truth_table(self):
        for outcome in (None, 'at_zone', 'put_down', 'not_at_zone', 'box_not_held', 'zone_unconfirmed', 'door_not_found'):
            self.assertEqual(solo.awaits_next(outcome, False), outcome in ('at_zone', solo.PUT_DOWN))                    # off: the condition of a58dad1
            self.assertEqual(solo.awaits_next(outcome, True), outcome in ('at_zone', solo.PUT_DOWN, 'not_at_zone'))

    def test_the_runner_polls_the_planner_side_while_the_nav_stands_in_zone_miss(self):
        source = inspect.getsource(solo)
        self.assertIn("elif (zone_miss is not None and carry_nav is not None and carry_nav.phase == 'zone_miss' and not carry_nav.finished and carry_nav.miss_answer is None", source)
        self.assertIn("carry_nav.zone_miss_decide = zone_miss is not None", source)
        self.assertIn("if multi_carry and awaits_next(outcome, zone_miss is not None):", source)
        self.assertIn("if carry_nav.finished and not (multi_carry and awaits_next(carry_nav.outcome, zone_miss is not None)):", source)
        self.assertFalse(inspect.signature(solo.run_steps).parameters['zone_miss'].default)

    def test_the_team_runner_hands_the_hook_only_with_the_switch(self):
        source = inspect.getsource(TEAM._run_team)
        self.assertIn("if 'zone_miss_fn' in states[rid]:\n            extra['zone_miss'] = states[rid]['zone_miss_fn']", source)
        self.assertIn("**({'zone_miss_decide': True} if getattr(kw.get('exec_options'), 'zone_miss_decide', False) else {})", source)


class TeamRun(unittest.TestCase):
    """run_team with fake bodies: a carry that ended not_at_zone."""

    def run_it(self, answers, **kw):
        seen = {}

        def carrier(run_kw):
            for _ in range(30):                                      # after the reveal (2.05 s): finish is offered at the next point
                yield
            seen['hook'] = 'zone_miss' in run_kw
            run_kw['events']['trip'] = 1
            run_kw['events']['carry_finished'] = {'at_s': 0.3, 'outcome': 'not_at_zone'}
            for _ in range(60):
                seen.setdefault('answers', []).append(run_kw['trip_next']())
                yield
        brain = R.FinishBrain(answers=answers)
        record = R.run_scripted(TEAM, R.p2r_scene(t_reveal=2.05), brain, {'r1': carrier, 'r2': R.idler(80), 'r3': R.idler(80)}, multi_carry=True, overhead=True, **kw)
        return seen, brain, record

    def test_off_the_planner_gets_the_report_with_the_single_option_finish_my_run(self):
        seen, brain, record = self.run_it({})
        reports = [m for m in brain.menus if m[0] == 'r1' and m[1] == 'report']
        self.assertTrue(reports)
        self.assertFalse([m for m in brain.menus if m[0] == 'r1' and m[1] == 'next'])
        self.assertFalse(seen['hook'])
        texts = [f['progress'] for e in brain.told('r1') for f in [e[3]] if 'progress' in f]
        self.assertTrue(any('my run ends here' in t for t in texts))

    def test_on_it_gets_the_next_point_and_the_run_does_not_end(self):
        seen, brain, record = self.run_it({('r1', 'next'): lambda t: 'back'}, exec_options=exec_opt.Options(arrival_check=True, zone_miss_decide=True))
        self.assertTrue(seen['hook'])
        nexts = [m for m in brain.menus if m[0] == 'r1' and m[1] == 'next']
        self.assertTrue(nexts)
        self.assertEqual(nexts[0][3], ['back', 'finish'])           # not 'finish my run' as the single option of a report
        self.assertFalse([m for m in brain.menus if m[0] == 'r1' and m[1] == 'report'])
        self.assertIn('back', seen['answers'])
        texts = [f['progress'] for e in brain.told('r1') for f in [e[3]] if 'progress' in f]
        self.assertIn('My carry stopped before the zone. I set the box down where I stand.', texts)
        self.assertFalse(any('my run ends here' in t for t in texts))

    def test_a_reference_plan_keeps_the_old_end(self):
        brain_cls = R.FinishBrain

        class Ref(brain_cls):
            sends_messages = False
        seen = {}

        def carrier(run_kw):
            for _ in range(5):
                yield
            seen['hook'] = 'zone_miss' in run_kw
        record = R.run_scripted(TEAM, R.p2r_scene(t_reveal=2.05), Ref(), {'r1': carrier, 'r2': R.idler(10), 'r3': R.idler(10)}, multi_carry=True, overhead=True,
                                exec_options=exec_opt.Options(arrival_check=True, zone_miss_decide=True))
        self.assertFalse(seen['hook'])


class Switch(unittest.TestCase):
    def parsed(self, *argv):
        parser = argparse.ArgumentParser()
        parser.add_argument('--overhead', action='store_true')
        parser.add_argument('--multi-carry', action='store_true')
        exec_opt.add_arguments(parser)
        return exec_opt.from_args(parser, parser.parse_args(list(argv)))

    def test_default_off_and_absent_from_the_settings(self):
        self.assertIsNone(self.parsed())
        self.assertFalse(exec_opt.Options().zone_miss_decide)
        self.assertNotIn('zone_miss_decide', exec_opt.Options().settings())

    def test_the_flag_needs_the_arrival_check_the_ceiling_and_multi_carry(self):
        self.assertEqual(self.parsed('--zone-miss-decide', '--arrival-check', '--overhead', '--multi-carry').settings(), {'zone_miss_decide': True, 'arrival_check': True})
        for argv in (('--zone-miss-decide',), ('--zone-miss-decide', '--arrival-check'), ('--zone-miss-decide', '--arrival-check', '--overhead'), ('--zone-miss-decide', '--overhead', '--multi-carry')):
            with self.assertRaises(SystemExit), mock.patch('sys.stderr'):
                self.parsed(*argv)


if __name__ == '__main__':
    unittest.main()
