"""v8 executor trigger: --reveal-trigger time|holders (run_team_carry.holders_met, OrderReveal.due, the fire in _run_team). No simulator, no network, no LLM.

The real run_team loop runs with the fake robot steps and fake world of tests/test_order_reveal.py (run_scripted, run_fake): a scripted robot picks a box,
asks the destination question through the hooks (carry_to) and may pass the door (events['door_passed']). Acceptance lines of TASK-V8-EXEC: X1 option
off (default time, byte identical), X2 first tick with a blue and a red holder before the door, X3 a blue holder that passed the door gives no fire and a
later state does, X4 the state never appears -> fires at t_reveal_s with fired_by 'fallback', X5 the scene's withdrawn_orders key is accepted.
X6 (location in the loop) is checked by test_X6 and answered with line numbers in the report; X7 is report-only.
Golden files golden_reveal_v7_*.json are the team.json bytes of the runner before v8 (the original folder student-final2, HEAD 4569e62, its
scripts/run_team_carry.py with sha256 d59f7d55...), for the same scripted runs; see REPORT-V8-EXEC.md.

Run:  python3 -B -m unittest discover -s tests -p 'test_reveal_trigger.py' -v   (in the working copy root; set TMPDIR to a scratch folder)"""
import sys
sys.dont_write_bytecode = True

import importlib.util
import inspect
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import scripts.run_team_carry as TEAM  # noqa: E402
import test_exec_v39 as V39  # noqa: E402
import test_order_reveal as R  # noqa: E402

GOLDEN = Path(__file__).resolve().parent
PHASE3 = ROOT.parents[1] / '20261123-phase3'          # the v8 folder: the scoring tool and the v8 scene (read only here)
TOOLS = PHASE3 / 'tools' / 'reveal_metrics.py'
SCENE = PHASE3 / 'scenes' / 'P2R_N03_S10.json'
TICK = 0.1


def holder(colour, pick_at, door_after=None, confirm_after=0):
    """A fake motion loop: at tick `pick_at` it picks a box of `colour` ('cyan' is a blue box, 'red' a red one), then asks the destination question (carry_to)
    until it is answered, as the motion code does. door_after: ticks after the answer at which it passes the door (events door_passed); None = never.
    It carries for 200 ticks and then its run ends."""
    def behaviour(run_kw):
        for _ in range(pick_at):
            yield
        run_kw['choose_box']([V39.entry(colour, 1., 0.)])
        yield
        while run_kw['carry_to']() is None:
            yield
        for k in range(200):
            if k == confirm_after and run_kw.get('holders_event'):
                TEAM.solo.record_grasp_confirmation(run_kw['events'], 1, SimpleNamespace(held_result='held'), {})
            if door_after is not None and k == door_after:
                run_kw['events']['door_passed'] = 1.0
            yield
    return behaviour


def idler(ticks):
    return R.idler(ticks)


def run_holders(behaviours, t_reveal, trigger='holders', brain=None, scene=None, **kw):
    """The scripted run with order_reveal 'all' (every robot is told; the record keeps every robot's state). Returns (record, brain)."""
    brain = brain or R.ScriptBrain()
    scene = scene if scene is not None else R.p2r_scene(t_reveal=t_reveal)
    record = R.run_scripted(TEAM, scene, brain, behaviours, order_reveal='all', reveal_trigger=trigger, **kw)
    return record, brain


def first_destination_times(brain):
    """The first destination decision time of every robot (the runner's clock, the decisions are logged in brain.events)."""
    times = {}
    for event in brain.events:
        if event[0] == 'decide' and event[3] == 'destination':
            times.setdefault(event[1], event[2])
    return times


def load_scoring_tool():
    """tools/reveal_metrics.py of the v8 folder, imported without writing bytecode into tools/ (the stdlib only)."""
    spec = importlib.util.spec_from_file_location('reveal_metrics_v8_probe', str(TOOLS))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class X1OptionOff(unittest.TestCase):
    def test_X1_default_trigger_is_time_and_the_record_has_no_v8_keys(self):
        self.assertEqual(TEAM.REVEAL_TRIGGERS, ('time', 'holders'))
        self.assertEqual(TEAM.OrderReveal(R.p2r_scene(), 'all').trigger, 'time')
        _record, text, _brain = R.run_fake(TEAM, R.p2r_scene(), order_reveal='all')
        reveal = json.loads(text)['reveal']
        self.assertFalse({'trigger', 'fired_by'} & set(reveal))
        for entry in reveal['recipient_state'].values():
            self.assertFalse({'passed_door', 'dest'} & set(entry))

    def test_X1_time_record_is_byte_identical_to_the_record_without_the_option(self):
        _record, absent, _brain = R.run_fake(TEAM, R.p2r_scene(), order_reveal='all')
        _record, time, _brain = R.run_fake(TEAM, R.p2r_scene(), order_reveal='all', reveal_trigger='time')
        self.assertEqual(absent, time)
        _record, absent, _brain = R.run_fake(TEAM, R.p2r_scene(), order_reveal='recipient', ticks=10)
        _record, time, _brain = R.run_fake(TEAM, R.p2r_scene(), order_reveal='recipient', ticks=10, reveal_trigger='time')
        self.assertEqual(absent, time)

    def test_X1_time_record_equals_the_golden_bytes_of_the_code_before_v8(self):
        cases = (('golden_reveal_v7_fake_all.json', dict(order_reveal='all')),
                 ('golden_reveal_v7_fake_recipient.json', dict(order_reveal='recipient')),
                 ('golden_reveal_v7_fake_all_not_fired.json', dict(order_reveal='all', ticks=10)))
        for name, kw in cases:
            with self.subTest(golden=name):
                _record, text, _brain = R.run_fake(TEAM, R.p2r_scene(), reveal_trigger='time', **kw)
                self.assertEqual(text, (GOLDEN / name).read_text())

    def test_X1_the_time_trigger_ignores_the_holders_state(self):
        reveal = TEAM.OrderReveal(R.p2r_scene(t_reveal=5.0), 'all')
        self.assertFalse(reveal.due(4.99, True))
        self.assertTrue(reveal.due(5.0, False))


class X2FirstBlueAndRedHolderBeforeTheDoor(unittest.TestCase):
    def test_X2_fires_at_the_first_tick_after_the_second_holder_chooses_its_destination(self):
        record, brain = run_holders({'r1': holder('cyan', 2), 'r2': holder('red', 2), 'r3': idler(300)}, t_reveal=50.0)
        info = record['reveal']
        self.assertEqual((info['fired'], info['fired_by'], info['trigger']), (True, 'holders', 'holders'))
        decided = first_destination_times(brain)
        self.assertEqual(sorted(decided), ['r1', 'r2'])
        last = max(decided.values())
        self.assertAlmostEqual(info['t_actual_s'], last + TICK, places=6)      # the first tick after the decision that completes the state
        self.assertLess(info['t_actual_s'], 50.0)                             # before the scene's t_reveal_s
        self.assertEqual({e[2] for e in brain.reveals()}, {info['t_actual_s']})
        self.assertFalse([e for e in brain.reveals() if e[2] < last])

    def test_X2_the_recipient_state_at_the_fire_shows_the_two_holders(self):
        record, brain = run_holders({'r1': holder('cyan', 2), 'r2': holder('red', 2), 'r3': idler(300)}, t_reveal=50.0)
        state = record['reveal']['recipient_state']
        self.assertEqual((state['r1']['picked'], state['r1']['holding'], state['r1']['passed_door']), ('blue', True, False))
        self.assertEqual((state['r2']['picked'], state['r2']['holding'], state['r2']['passed_door']), ('red', True, False))
        self.assertTrue(state['r1']['dest'].startswith('zone_') and state['r2']['dest'].startswith('zone_'))
        self.assertEqual((state['r3']['holding'], state['r3']['dest']), (False, None))

    def test_X2_holders_met_on_a_scripted_state_of_the_runner(self):
        """holders_met on a plain state dict (the runner's own states and events): a blue and a red holder before the door."""
        robots = ['r1', 'r2', 'r3']
        states = {'r1': {'holding': True, 'picked': 'blue', 'dest': 'zone_orange'}, 'r2': {'holding': True, 'picked': 'red', 'dest': 'zone_blue'},
                  'r3': {'holding': False, 'picked': None, 'dest': None}}
        events = {r: {'grasp_confirmed': [1, 0]} for r in robots}
        self.assertTrue(TEAM.holders_met(robots, states, events, {}, {}))

    def test_X2_due_fires_once_on_the_state_or_on_the_fixed_time(self):
        reveal = TEAM.OrderReveal(R.p2r_scene(t_reveal=5.0), 'all', trigger='holders')
        self.assertFalse(reveal.due(4.0, False))
        self.assertTrue(reveal.due(4.0, True))                # the state, before the fixed time
        self.assertTrue(reveal.due(5.0, False))               # the fallback at the fixed time
        reveal.fire(R.ScriptBrain(), 4.0)
        self.assertFalse(reveal.due(9.0, True))               # once only


class X3PassedBeforeTheOtherPicks(unittest.TestCase):
    def test_X3_a_blue_holder_that_passed_the_door_gives_no_fire_and_a_later_blue_holder_does(self):
        behaviours = {'r1': holder('cyan', 2, door_after=5),       # blue: decides about 0.3 s, passes the door about 0.8 s
                      'r2': holder('red', 20),                     # red picks at 2 s, after r1 has passed the door
                      'r3': holder('cyan', 80)}                    # a second blue box picks at 8 s
        record, brain = run_holders(behaviours, t_reveal=50.0)
        info = record['reveal']
        self.assertEqual((info['fired'], info['fired_by']), (True, 'holders'))
        decided = first_destination_times(brain)
        self.assertLess(decided['r2'], decided['r3'])
        self.assertGreater(info['t_actual_s'], decided['r2'])                    # no fire when the red holder chose: the blue one had passed
        self.assertAlmostEqual(info['t_actual_s'], decided['r3'] + TICK, places=6)   # the fire when the later blue holder chose
        self.assertFalse([e for e in brain.reveals() if e[2] < decided['r3']])
        state = info['recipient_state']
        self.assertTrue(state['r1']['passed_door'])
        self.assertEqual((state['r2']['picked'], state['r2']['passed_door']), ('red', False))
        self.assertEqual((state['r3']['picked'], state['r3']['passed_door']), ('blue', False))


class X4Fallback(unittest.TestCase):
    def test_X4_the_state_never_appears_and_the_reveal_fires_at_t_reveal_with_the_fallback(self):
        """The blue box passes the door before any red box is picked, so the state never holds in this run: the fire is the scene's fixed time."""
        behaviours = {'r1': holder('cyan', 2, door_after=5), 'r2': holder('red', 40), 'r3': idler(300)}
        record, brain = run_holders(behaviours, t_reveal=20.05)
        info = record['reveal']
        self.assertEqual((info['fired'], info['fired_by'], info['trigger']), (True, 'fallback', 'holders'))
        self.assertEqual(info['t_planned_s'], 20.05)
        self.assertGreaterEqual(info['t_actual_s'], 20.05)
        self.assertLess(info['t_actual_s'], 20.05 + TICK)                     # the first tick at or after the scene's time
        decided = first_destination_times(brain)
        self.assertLess(decided['r2'], info['t_actual_s'])                    # the red box was chosen (about 8 s): the blue one had already passed
        state = info['recipient_state']
        self.assertEqual((state['r1']['passed_door'], state['r2']['holding'], state['r2']['passed_door']), (True, True, False))

    def test_X4_a_run_that_ends_before_the_fixed_time_is_not_fired_under_holders(self):
        record, brain = run_holders({'r1': holder('red', 2), 'r2': idler(10), 'r3': idler(10)}, t_reveal=50.0)
        self.assertEqual((record['reveal']['fired'], record['reveal']['trigger']), (False, 'holders'))
        self.assertNotIn('fired_by', record['reveal'])
        self.assertEqual(brain.reveals(), [])


class X5WithdrawnOrdersKey(unittest.TestCase):
    def test_X5_the_scenes_withdrawn_orders_key_is_accepted_by_both_triggers(self):
        scene = R.p2r_scene()
        scene['reveal']['withdrawn_orders'] = ['o2']
        for trigger in TEAM.REVEAL_TRIGGERS:
            with self.subTest(trigger=trigger):
                self.assertEqual(TEAM.OrderReveal(scene, 'all', trigger=trigger).mode, 'all')
        _record, text, _brain = R.run_fake(TEAM, scene, order_reveal='all', reveal_trigger='holders')
        self.assertTrue(json.loads(text)['reveal']['fired'])

    @unittest.skipUnless(SCENE.is_file(), 'the v8 scene P2R_N03_S10 of 20261123-phase3/scenes is not here')
    def test_X5_the_real_v8_scene_with_withdrawn_orders_is_accepted(self):
        scene = json.loads(SCENE.read_text())['scenes'][0]
        self.assertEqual(scene['reveal']['withdrawn_orders'], ['o2'])
        for trigger in TEAM.REVEAL_TRIGGERS:
            with self.subTest(trigger=trigger):
                reveal = TEAM.OrderReveal(scene, 'all', trigger=trigger)
                self.assertEqual(reveal.trigger, trigger)
                self.assertEqual(reveal.recipients, ['r1', 'r2', 'r3'])


class GuardsOfTheHoldersState(unittest.TestCase):
    """The state of holders_met is read at the top of a tick, before the runner has processed the events of that tick. Each guard is one case."""

    ROBOTS = ['r1', 'r2', 'r3']

    @staticmethod
    def held(picked, dest='zone_orange', events=None, **state):
        st = {'holding': True, 'picked': picked, 'dest': dest}
        st.update(state)
        ev = dict(events or {})
        ev['grasp_confirmed'] = [st.get('trip', 1), st.get('fails_told', 0)]
        return st, ev

    def check(self, cells, reports=None, failed=None):
        states = {r: {'holding': False, 'picked': None, 'dest': None} for r in self.ROBOTS}
        events = {r: {} for r in self.ROBOTS}
        for rid, (st, ev) in cells.items():
            states[rid], events[rid] = st, ev
        return TEAM.holders_met(self.ROBOTS, states, events, reports or {}, failed or {})

    def test_holders_met_table(self):
        blue, red = 'blue', 'red'
        cases = [
            ('blue and red held before the door', {'r1': self.held(blue), 'r2': self.held(red)}, {}, {}, True),
            ('the other order of the robots', {'r1': self.held(red), 'r2': self.held(blue)}, {}, {}, True),
            ('blue passed the door (events door_passed)', {'r1': self.held(blue, events={'door_passed': 1.}), 'r2': self.held(red)}, {}, {}, False),
            ('blue carry finished before the door', {'r1': self.held(blue, events={'carry_finished': {'outcome': 'not_at_zone'}}), 'r2': self.held(red)}, {}, {}, False),
            ('red has not chosen a destination yet', {'r1': self.held(blue), 'r2': self.held(red, dest=None)}, {}, {}, False),
            ('red chose put_down (not a carry to a zone)', {'r1': self.held(blue), 'r2': self.held(red, dest='put_down')}, {}, {}, False),
            ('red is not holding yet', {'r1': self.held(blue), 'r2': self.held(red, holding=False)}, {}, {}, False),
            ('red robot has ended its run', {'r1': self.held(blue), 'r2': self.held(red)}, {'r2': {'t': 1.}}, {}, False),
            ('red robot is frozen (failed)', {'r1': self.held(blue), 'r2': self.held(red)}, {}, {'r2': {'t': 1.}}, False),
            ('a drop is not processed yet (not_holding ahead of fails_told)',
             {'r1': self.held(blue), 'r2': self.held(red, events={'not_holding': [1.]})}, {}, {}, False),
            ('the drop is processed (fails_told counts it)',
             {'r1': self.held(blue), 'r2': self.held(red, events={'not_holding': [1.]}, fails_told=1)}, {}, {}, True),
            ('a new carry began, the state is not reset yet (trip rollover)',
             {'r1': self.held(blue, events={'trip': 2}), 'r2': self.held(red)}, {}, {}, False),
            ('the state is of the new carry (trip reset by new_trip)',
             {'r1': self.held(blue, events={'trip': 2}, trip=2), 'r2': self.held(red, events={'trip': 2}, trip=2)}, {}, {}, True),
            ('no red holder', {'r1': self.held(blue)}, {}, {}, False),
            ('no blue holder', {'r2': self.held(red)}, {}, {}, False),
            ('two blue holders and no red', {'r1': self.held(blue), 'r3': self.held(blue)}, {}, {}, False),
        ]
        for name, cells, reports, failed, expected in cases:
            with self.subTest(case=name):
                self.assertIs(self.check(cells, reports, failed), expected)


class DueAndRecord(unittest.TestCase):
    def test_record_keys_before_and_after_the_fire_under_holders(self):
        reveal = TEAM.OrderReveal(R.p2r_scene(), 'all', trigger='holders')
        self.assertEqual(reveal.record()['trigger'], 'holders')
        self.assertNotIn('fired_by', reveal.record())
        fired = reveal.fire(R.ScriptBrain(), 2.1, {'r1': {'passed_door': False, 'dest': None}}, fired_by='fallback')
        self.assertEqual((fired['trigger'], fired['fired_by'], fired['fired']), ('holders', 'fallback', True))
        self.assertEqual(fired['recipient_state'], {'r1': {'passed_door': False, 'dest': None}})

    def test_record_has_no_v8_key_under_time(self):
        reveal = TEAM.OrderReveal(R.p2r_scene(), 'all')
        self.assertNotIn('trigger', reveal.record())
        fired = reveal.fire(R.ScriptBrain(), 2.1, {'r1': {'ended': False}}, fired_by='holders')
        self.assertNotIn('fired_by', fired)
        self.assertNotIn('trigger', fired)

    @unittest.skipUnless(TOOLS.is_file(), 'the scoring tool tools/reveal_metrics.py of 20261123-phase3 is not here')
    def test_scoring_tool_reads_the_record_of_a_holders_run(self):
        """tools/reveal_metrics.py: holders_before_door(info) on the team.json of a run with two holders at the fire gives 2; a time-trigger record gives None."""
        tool = load_scoring_tool()
        _record, text, brain = R.run_fake(TEAM, R.p2r_scene(), order_reveal='all', reveal_trigger='time')
        self.assertIsNone(tool.holders_before_door(json.loads(text)['reveal']))
        scene = R.p2r_scene(t_reveal=50.0)
        behaviours = {'r1': holder('cyan', 2), 'r2': holder('red', 2), 'r3': idler(300)}
        record, _brain = run_holders(behaviours, t_reveal=50.0, scene=scene)
        team = json.loads(json.dumps(record))                      # what team.json holds
        self.assertEqual(tool.holders_before_door(team['reveal']), 2)
        scene_w = json.loads(json.dumps(scene))
        scene_w['reveal']['withdrawn_orders'] = ['o2']
        columns = tool.event_columns(scene_w, team, None, team['reveal']['t_actual_s'], {'withdrawal': {'o2': {'exempt': False, 'delivered': 0}}})
        self.assertEqual((columns['event_trigger'], columns['event_fired_by'], columns['holders_before_door_at_event']), ('holders', 'holders', 2))


class ReviewRules(unittest.TestCase):
    def test_R2_exact_clock_and_private_grasp_state_in_the_tell(self):
        t = 85.399999999997
        b = R.ScriptBrain()
        state = {'r1': {'holding': True}, 'r2': {'holding': False}, 'r3': {'holding': False}}
        info = TEAM.OrderReveal(R.p2r_scene(), 'all', trigger='holders').fire(b, t, state, 'fallback')
        self.assertEqual(info['facts']['event_s'], t)
        for _, rid, _, facts in b.reveals():
            self.assertEqual(facts['event_s'], t)
            self.assertEqual(facts['event_holding'], state[rid]['holding'])
            self.assertIn('t=85 s.', facts['progress'])
        self.assertNotIn('event_s', TEAM.OrderReveal(R.p2r_scene(), 'all').facts(t))

    def test_R8_waits_for_positive_grasp_and_clears_rollover_snapshot(self):
        record, _ = run_holders({'r1': holder('cyan', 1), 'r2': holder('red', 1, confirm_after=None), 'r3': idler(200)}, 12.0)
        info = record['reveal']
        self.assertEqual(info['fired_by'], 'fallback')
        self.assertIs(info['recipient_state']['r2']['holding'], False)
        if TOOLS.is_file():        # the scoring tool lives outside the runner tree (absent in the container image)
            self.assertEqual(load_scoring_tool().holders_before_door(info), 1)
        record, brain = run_holders({'r1': holder('cyan', 1), 'r2': holder('red', 1, confirm_after=9), 'r3': idler(200)}, 12.0)
        self.assertEqual(record['reveal']['fired_by'], 'holders')
        self.assertAlmostEqual(record['reveal']['facts']['event_s'], first_destination_times(brain)['r2'] + 10 * TICK)
        # The generator has advanced the trip while runner feedback still describes trip one.
        st = {'trip': 1, 'holding': True, 'dest': 'zone_sign12', 'picked': 'blue'}
        ev = {'trip': 2, 'grasp_confirmed': [1, 0]}
        state = TEAM.holder_state('r1', st, ev, {}, {})
        self.assertEqual((state['trip'], state['holding'], state['picked'], state['dest'], state['passed_door']),
                         (2, False, None, None, False))
        ev = {'trip': 1, 'grasp_confirmed': [1, 0], 'not_holding': [5.]}
        st['fails_told'] = 1
        for result in ('looking', 'not_held'):
            TEAM.solo.record_grasp_confirmation(ev, 1, SimpleNamespace(held_result=result), {})
        self.assertFalse(TEAM.holder_state('r1', st, ev, {}, {})['holding'])
        TEAM.solo.record_grasp_confirmation(ev, 1, SimpleNamespace(held_result='held'), {})
        self.assertTrue(TEAM.holder_state('r1', st, ev, {}, {})['holding'])

    def test_R9_place_aside_uses_the_redirected_zone(self):
        import ast
        nav = SimpleNamespace(colour='sign11', phase='approach')
        shared = {'boxes': {'sign11': [{'xy': [1, 2]}], 'sign12': [{'xy': [3, 4]}]}}
        place = SimpleNamespace(ledger=lambda s: s, to_frame_xy=lambda xy, frame: tuple(xy))
        tree = ast.parse(inspect.getsource(TEAM.solo.run_steps))
        callback = next(n.value for n in ast.walk(tree) if isinstance(n, ast.Assign)
                        and any(getattr(target, 'attr', '') == 'place_aside_source' for target in n.targets))
        code = compile(ast.Expression(callback), '<run_steps place_aside_source>', 'eval')
        sources = [eval(code, dict(carry_nav=nav, place_mod=place, shared=shared, oh={'frame0': ()}, holders_event=active))
                   for active in (False, True)]
        self.assertEqual([s() for s in sources], [[(1, 2)], [(1, 2)]])
        TEAM.solo.change_planner_destination({'rule': 'zone_sign11'}, nav, 'zone_sign12', 100)
        self.assertEqual([s() for s in sources], [[(1, 2)], [(3, 4)]])

    def test_R10_nominal_post_door_leg_includes_settling_rows(self):
        solo = TEAM.solo
        rows, segments, _ = solo.carry_rows('fwd:%.3f' % solo.CARRY_PASS_BEYOND_M)
        self.assertEqual((segments[0]['pulses'], len(rows)), (43, 53))
        self.assertAlmostEqual(len(rows) * solo.c.PERIOD_S, 5.3)

    def test_R13_door_abandonment_records_one_exact_destination_change(self):
        brain = R.ScriptBrain()
        brain.decide = lambda *args: {'option': 'put_down', 'wait_s': 0, 'sent': [], 'calls': 0}
        now = 100.043
        reveal = TEAM.OrderReveal(R.p2r_scene(), 'all', trigger='holders')
        _, _, gate, state = TEAM.hooks('r1', brain, lambda: now, [], multi_carry=True, reveal=reveal)
        state.update(picked='blue', dest='zone_sign11', holding=True)
        self.assertFalse(gate())
        self.assertTrue(gate())
        self.assertEqual(state['redecisions'], [{'t': round(now, 1), 'at_s': now, 'from': 'zone_sign11', 'to': 'put_down'}])


class Refusals(unittest.TestCase):
    def test_holders_without_order_reveal_is_refused_by_run_team(self):
        with self.assertRaises(ValueError):
            R.run_fake(TEAM, R.p2r_scene(), reveal_trigger='holders')

    def test_an_unknown_trigger_is_refused(self):
        with self.assertRaises(ValueError):
            TEAM.OrderReveal(R.p2r_scene(), 'all', trigger='deliverer')
        with self.assertRaises(ValueError):
            R.run_fake(TEAM, R.p2r_scene(), order_reveal='all', reveal_trigger='deliverer')

    def test_the_command_line_refuses_holders_without_order_reveal_and_passes_the_trigger_on(self):
        argv = ['run_team_carry.py', '--plan', 'p', '--protocol', 'q', '--model', 'm', '--output', 'o', '--actor-python', 'py', '--scene-source', 's']
        with mock.patch.object(sys, 'argv', argv + ['--reveal-trigger', 'holders']), self.assertRaises(SystemExit) as caught:
            TEAM.main()
        self.assertEqual(caught.exception.code, 2)
        with mock.patch.object(sys, 'argv', argv + ['--reveal-trigger', 'deliverer']), self.assertRaises(SystemExit) as caught:
            TEAM.main()
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("extra['reveal_trigger'] = a.reveal_trigger", inspect.getsource(TEAM.main))


class X6Location(unittest.TestCase):
    def test_X6_the_fire_is_in_the_loop_before_the_first_planner_feedback_of_the_tick(self):
        source = inspect.getsource(TEAM._run_team)
        loop = source.index('while requests:')
        fire = source.index('reveal.due(clock(), by_state)', loop)
        feedback = source.index('planner_feedback(rid)', loop)
        self.assertLess(loop, fire)
        self.assertLess(fire, feedback)

    def test_X6_a_decision_at_or_after_the_fire_comes_after_the_told_orders(self):
        """Dynamic check: robot r3 asks its pick 4.5 s into the run, after the fire at 4.4 s; the decision is logged after the reveal tells."""
        def late_picker(run_kw):
            for _ in range(45):
                yield
            run_kw['choose_box']([V39.entry('red', 1., 0.)])
            for _ in range(300):
                yield
        record, brain = run_holders({'r1': holder('cyan', 2), 'r2': holder('red', 2), 'r3': late_picker}, t_reveal=50.0)
        fire = record['reveal']['t_actual_s']
        tells = [i for i, e in enumerate(brain.events) if e[0] == 'tell' and 'order_rule' in e[3]]
        later = [i for i, e in enumerate(brain.events) if e[0] == 'decide' and e[2] >= fire - 1e-9]
        self.assertTrue(tells and later)
        self.assertGreater(min(later), max(tells))


if __name__ == '__main__':
    unittest.main()
