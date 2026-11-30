"""Dynamic order reveal (--order-reveal all|recipient, run_team_carry.OrderReveal). No simulator, no network, no LLM.

A P2R scene lets every robot know three of its five orders at the start. At the scene's fixed simulated time t_reveal_s the two hidden orders and the rule sentence are told
(brain.tell) to every robot (all) or to the scene's recipient only (recipient). There is no delivery trigger and no fallback.

Run:  python3 -B -m unittest discover -s tests -p 'test_order_reveal.py' -v   (in the worktree root)"""
import sys
sys.dont_write_bytecode = True

import copy
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import scripts.run_team_carry as TEAM  # noqa: E402
import test_exec_v39 as V39  # noqa: E402

GOLDEN = Path(__file__).resolve().parent / 'golden_order_reveal_off.json'
MAPGEN = ROOT.parents[1] / '20261117-phase2-mapgen'
RULE_SENTENCE = ('Rule of this task: the <red box> for the <sign11 zone> must be set down at its zone BEFORE the <blue box> for the <sign12 zone> is set down at its zone. '
                 'A box set down earlier than that does not count as delivered.')


def p2r_scene(t_reveal=2.05, recipient='r2', leader='r1'):
    """A small P2R-like scene (no arena, so no map machinery): five orders, three known at the start, the rule pair o1 -> o4 hidden."""
    orders = [{'id': 'o1', 'colour': 'red', 'count': 1, 'sign': 11}, {'id': 'o2', 'colour': 'blue', 'count': 1, 'sign': 11},
              {'id': 'o3', 'colour': 'red', 'count': 1, 'sign': 12}, {'id': 'o4', 'colour': 'blue', 'count': 1, 'sign': 12},
              {'id': 'o5', 'colour': 'red', 'count': 1, 'sign': 13}]
    initial = ['o2', 'o3', 'o5']
    return {'id': 'P2R_T', 'boxes': [{'colour': 'red', 'x': 1., 'y': 1., 'id': 'b1'}],
            'robots': [{'rid': 'r1', 'x': 0., 'y': 0., 'yaw': 0.}, {'rid': 'r2', 'x': 0., 'y': 1., 'yaw': 0.}, {'rid': 'r3', 'x': 0., 'y': 2., 'yaw': 0.}],
            'orders': orders, 'knows': {r: list(initial) for r in ('r1', 'r2', 'r3')},
            'constraints': [{'id': 'k1', 'type': 'order', 'orders': ['o1', 'o4'], 'known_by': []}],
            'reveal': {'version': 1, 'source_scene': 'P2_T', 'source_sha256': '0' * 64, 'initial_orders': initial, 'hidden_orders': ['o1', 'o4'], 'rule': 'k1',
                       'rule_sentence': RULE_SENTENCE, 't_reveal_s': t_reveal, 'leader_seed': 3, 'leader': leader, 'recipient': recipient,
                       'control': 'all robots at t_reveal_s', 'treatment': 'recipient only at t_reveal_s'}}


class ScriptBrain:
    """A planner stand-in that records what it is told, with the simulated time of every tell (the fake world's clock)."""
    sends_messages = True

    def __init__(self):
        self.events, self.world = [], None

    def now(self):
        return None if self.world is None else round(self.world.data.time - 1.0, 3)

    def tell(self, rid, facts):
        self.events.append(('tell', rid, self.now(), copy.deepcopy(facts)))

    def decide(self, rid, now_s, point, options):
        self.events.append(('decide', rid, round(now_s, 3), point))
        keys = [o['key'] for o in options]
        answer = {'option': 'continue' if point == 'report' else next((k for k in keys if k.startswith(('box:', 'zone:'))), keys[0]), 'wait_s': 0.0, 'sent': [], 'calls': 1}
        return answer

    def poll(self, rid, now_s):
        return False

    def record(self):
        return {'kind': 'order-reveal-script'}

    def told(self, rid=None):
        return [e for e in self.events if e[0] == 'tell' and (rid is None or e[1] == rid)]

    def reveals(self):
        return [e for e in self.told() if 'order_rule' in e[3]]


def run_fake(team, scene, brain=None, ticks=60, order_reveal=None, ask=True, **kw):
    """run_team with fake robot generators of `ticks` ticks of 0.1 s each; every robot asks its pick at tick 3 and its destination at tick 6 (when `ask`).
    Returns (record, team.json text, brain)."""
    brain = brain or ScriptBrain()
    sim = types.ModuleType('sim.zone_scenario_scene')
    sim.ScenarioFinalV3Scene = types.SimpleNamespace(from_scenario=lambda sid, seed: types.SimpleNamespace(config={'setup_only': {'objects': {}}}))

    def run_steps(plan, protocol, model, output, **run_kw):
        shared = run_kw['shared']
        if 'world' not in shared:
            shared['world'] = V39.FakeWorld()
            brain.world = shared['world']
        world, rid = shared['world'], plan['robot_id']
        port = V39.FakePort(rid)
        yield {'world': world, 'robot': rid, 'port': port, 'wheels': None, 'deadlines': None, 'until': 1.0}
        for k in range(ticks):
            if ask and k == 3:
                run_kw['choose_box']([V39.entry('red', 1., 0.)])
            if ask and k == 6:
                run_kw['carry_to']()
            yield {'world': world, 'robot': rid, 'port': port, 'wheels': [.35] * 4, 'deadlines': [world.data.time + .1] * 4, 'until': 1.0 + .1 * (k + 1)}
        return {'status': 'complete', 'rid': rid}

    def advance(world, requests, until):
        world.data.time = until

    plan = {'scenario_id': 'x', 'seed': 1, 'robot_id': 'r1', 'spawns': {'r1': [0., 0., .03, 0.]}}
    extra = {} if order_reveal is None else {'order_reveal': order_reveal}
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(sys.modules, {'sim.zone_scenario_scene': sim}), \
            mock.patch.object(team.solo, 'run_steps', run_steps), mock.patch.object(team.solo, 'advance_physics', advance):
        out = Path(tmp) / 'out'
        record = team.run_team(plan, {}, 'model', out, brain=brain, orders={}, knows={}, scene=copy.deepcopy(scene), **extra, **kw)
        text = (out / 'team.json').read_text()
    return record, text, brain


def write_golden(team, path):
    """Used once, on the executor commit before this feature (fce9523): the team.json of the same fake run without the switch."""
    _record, text, _brain = run_fake(team, p2r_scene())
    Path(path).write_text(text)


class Unit(unittest.TestCase):
    def test_modes_and_recipients(self):
        scene = p2r_scene(recipient='r3')
        self.assertEqual(TEAM.ORDER_REVEAL_MODES, ('all', 'recipient'))
        self.assertEqual(TEAM.OrderReveal(scene, 'all').recipients, ['r1', 'r2', 'r3'])
        self.assertEqual(TEAM.OrderReveal(scene, 'recipient').recipients, ['r3'])
        with self.assertRaises(ValueError):
            TEAM.OrderReveal(scene, 'deliverer')
        with self.assertRaises(ValueError):
            TEAM.OrderReveal(scene, None)

    def test_facts_shape_matches_the_start_orders_and_carries_rule_and_line(self):
        reveal = TEAM.OrderReveal(p2r_scene(), 'all')
        facts = reveal.facts(201.58)
        self.assertEqual(list(facts), ['orders', 'order_rule', 'progress'])
        self.assertEqual(facts['orders'], [{'box': 'red', 'count': 1, 'zone': 'sign11'}, {'box': 'blue', 'count': 1, 'zone': 'sign12'}])
        self.assertEqual(facts['order_rule'], RULE_SENTENCE)
        self.assertEqual(facts['progress'], 'New orders were revealed to you at t=202 s.')
        start = [{'box': o['colour'], 'count': o['count'], 'zone': 'sign%d' % o['sign']} for o in p2r_scene()['orders'] if o['id'] in ('o2', 'o3', 'o5')]
        self.assertTrue(all(set(o) == set(start[0]) for o in facts['orders']))

    def test_bad_scenes_are_refused(self):
        with self.assertRaises(ValueError):
            TEAM.OrderReveal({'robots': [], 'orders': [], 'knows': {}}, 'all')                      # no reveal block
        for field, value in (('recipient', 'r9'), ('t_reveal_s', -1.0), ('t_reveal_s', float('inf')), ('hidden_orders', ['o1', 'o1']), ('hidden_orders', ['o1', 'o9'])):
            scene = p2r_scene()
            scene['reveal'][field] = value
            with self.assertRaises(ValueError, msg=(field, value)):
                TEAM.OrderReveal(scene, 'all')
        scene = p2r_scene(recipient='r1', leader='r1')                                              # the recipient is the leader
        with self.assertRaises(ValueError):
            TEAM.OrderReveal(scene, 'recipient')
        with self.assertRaises(ValueError):
            TEAM.OrderReveal(scene, 'all')                                                            # the scene itself is wrong, whatever the mode
        scene = p2r_scene()
        scene['knows']['r2'] = ['o2', 'o3', 'o5', 'o1']                                              # a hidden order is known at the start
        with self.assertRaises(ValueError):
            TEAM.OrderReveal(scene, 'all')

    def test_due_only_from_the_fixed_time_and_only_once(self):
        reveal = TEAM.OrderReveal(p2r_scene(t_reveal=5.0), 'all')
        self.assertFalse(reveal.due(4.99))
        self.assertTrue(reveal.due(5.0))
        reveal.fire(ScriptBrain(), 5.0)
        self.assertFalse(reveal.due(99.0))


class Run(unittest.TestCase):
    def reveal_run(self, mode, **kw):
        record, _text, brain = run_fake(TEAM, p2r_scene(), order_reveal=mode, **kw)
        return record, brain

    def test_all_robots_are_told_once_at_the_fixed_time(self):
        record, brain = self.reveal_run('all')
        tells = brain.reveals()
        self.assertEqual(sorted(e[1] for e in tells), ['r1', 'r2', 'r3'])
        self.assertEqual({e[2] for e in tells}, {2.1})                    # the first tick at or after t_reveal_s = 2.05
        self.assertEqual(len({json.dumps(e[3], sort_keys=True) for e in tells}), 1)
        self.assertEqual(tells[0][3]['progress'], 'New orders were revealed to you at t=2 s.')
        info = record['reveal']
        self.assertEqual((info['mode'], info['fired'], info['t_planned_s'], info['recipients']), ('all', True, 2.05, ['r1', 'r2', 'r3']))
        self.assertAlmostEqual(info['t_actual_s'], 2.1, places=2)
        self.assertEqual(record['conditions']['order_reveal'], 'all')
        self.assertEqual(info['facts'], tells[0][3])
        self.assertEqual(sorted(info['recipient_state']), ['r1', 'r2', 'r3'])
        self.assertEqual(info['hidden_orders'], ['o1', 'o4'])

    def test_only_the_recipient_is_told_in_the_treatment(self):
        record, brain = self.reveal_run('recipient')
        tells = brain.reveals()
        self.assertEqual([e[1] for e in tells], ['r2'])
        info = record['reveal']
        self.assertEqual((info['mode'], info['fired'], info['recipients'], info['scene_recipient']), ('recipient', True, ['r2'], 'r2'))
        self.assertEqual(list(info['recipient_state']), ['r2'])
        for rid in ('r1', 'r3'):                                          # nobody else hears an order or the rule from the runner
            self.assertFalse([e for e in brain.told(rid) if 'order_rule' in e[3] or any(o['box'] == 'blue' and o['zone'] == 'sign12' for o in e[3].get('orders', []))])

    def test_the_recipients_entry_is_byte_identical_in_both_conditions(self):
        _r, control = self.reveal_run('all')
        _r, treatment = self.reveal_run('recipient')
        mine = lambda brain: json.dumps([e for e in brain.reveals() if e[1] == 'r2'], sort_keys=True)
        self.assertEqual(mine(control), mine(treatment))
        self.assertTrue(mine(control).count('order_rule') == 1)

    def test_the_start_tell_holds_only_the_three_initial_orders_and_nothing_is_told_before_the_time(self):
        _record, brain = self.reveal_run('all')
        for rid in ('r1', 'r2', 'r3'):
            start = brain.told(rid)[0]
            self.assertIsNone(start[2])                                 # told before the world exists: the start of the run
            self.assertEqual(sorted((o['box'], o['zone']) for o in start[3]['orders']), [('blue', 'sign11'), ('red', 'sign12'), ('red', 'sign13')])
            self.assertNotIn('order_rule', start[3])
            self.assertTrue(all(e[2] is None or e[2] < 2.05 or 'order_rule' in e[3] for e in brain.told(rid) if 'orders' in e[3]))
        before = [e for e in brain.events if e[2] is not None and e[2] < 2.05 and e[0] == 'tell']
        self.assertTrue(before and not [e for e in before if 'order_rule' in e[3]])

    def test_no_delivery_trigger_and_no_fallback(self):
        """The reveal fires at the fixed time although nobody delivered anything; and it does not fire earlier when something is delivered (no trigger at all)."""
        record, brain = self.reveal_run('recipient', ask=False)
        self.assertEqual(len(brain.reveals()), 1)
        scene = p2r_scene(t_reveal=4.05)
        _record, _text, brain = run_fake(TEAM, scene, order_reveal='all')
        self.assertEqual({e[2] for e in brain.reveals()}, {4.1})
        self.assertFalse([k for k in record['reveal'] if 'fallback' in k or 'trigger' in k])

    def test_a_decision_after_the_reveal_sees_it_in_the_planner_state(self):
        """Fired before this tick's planner feedback: the first decision of any robot at or after the reveal tick comes after the reveal tell."""
        _record, brain = self.reveal_run('all')
        times = [e[2] for e in brain.reveals()]
        later = [i for i, e in enumerate(brain.events) if e[0] == 'decide' and e[2] >= times[0]]
        revealed = [i for i, e in enumerate(brain.events) if 'order_rule' in (e[3] if e[0] == 'tell' else {})]
        if later:
            self.assertGreater(min(later), max(revealed))

    def test_a_run_that_ends_before_the_time_records_fired_false(self):
        record, brain = self.reveal_run('all', ticks=10)
        self.assertEqual(brain.reveals(), [])
        self.assertFalse(record['reveal']['fired'])
        self.assertNotIn('t_actual_s', record['reveal'])
        self.assertEqual(record['reveal']['t_planned_s'], 2.05)

    def test_decision_rows_carry_the_held_colour_only_with_the_switch(self):
        record, _brain = self.reveal_run('all')
        rows = [r for r in record['decisions'] if r['point'] == 'destination']
        self.assertTrue(rows and all(r['picked'] == 'red' for r in rows))
        self.assertFalse([r for r in record['decisions'] if r['point'] == 'pick' and 'picked' in r])
        record, _text, _b = run_fake(TEAM, p2r_scene())
        self.assertFalse([r for r in record['decisions'] if 'picked' in r])

    def test_refusals(self):
        scene = p2r_scene()
        with self.assertRaises(ValueError):
            run_fake(TEAM, scene, order_reveal='all', full_info=True)
        scene.pop('reveal')
        with self.assertRaises(ValueError):
            run_fake(TEAM, scene, order_reveal='all')
        with self.assertRaises(ValueError):
            run_fake(TEAM, p2r_scene(), order_reveal='deliverer')

    def test_a_reference_plan_gets_the_event_and_does_not_react(self):
        scene = p2r_scene()
        plan = TEAM.MultiFixedPlan({'r1': [('red', 'sign11')], 'r2': [('blue', 'sign12')], 'r3': [('red', 'sign13')]}, ['r1', 'r2', 'r3'])
        before = (dict(plan.trip), set(plan.delivered_boxes), set(plan.went), set(plan.ready))
        record, _text, _brain = run_fake(TEAM, scene, brain=plan, order_reveal='all', ask=False)
        self.assertTrue(record['reveal']['fired'])
        self.assertEqual((dict(plan.trip), set(plan.delivered_boxes), set(plan.went), set(plan.ready)), before)


class FinishBrain(ScriptBrain):
    """ScriptBrain with scripted answers: answers[(rid, point)] = a callable(now_s) -> option key (or None for the default), and `news_at` {rid: time from which brain.news is True}."""

    def __init__(self, answers=None, news_at=None):
        super().__init__()
        self.answers, self.news_at, self.menus, self.news_calls = answers or {}, news_at or {}, [], []

    def decide(self, rid, now_s, point, options):
        keys = [o['key'] for o in options]
        self.menus.append((rid, point, round(now_s, 2), keys))
        choice = self.answers.get((rid, point), lambda t: None)(now_s)
        out = super().decide(rid, now_s, point, options)
        if choice is not None:
            out['option'] = choice
        return out

    def news(self, rid, now_s):
        self.news_calls.append((rid, round(now_s, 2)))
        t = self.news_at.get(rid)
        if t is not None and now_s >= t:
            self.news_at.pop(rid)
            return True
        return False


def picker(start=3, hold=20):
    """A fake motion loop: from tick `start` it asks choose_box every tick (as the motion code does) until it gets a box (then `hold` ticks) or None (the run ends)."""
    def behaviour(run_kw):
        for _ in range(start):
            yield
        while True:
            result = run_kw['choose_box']([V39.entry('red', 1., 0.)])
            if result is None:
                return
            if result != 'wait':
                break
            yield
        for _ in range(hold):
            yield
    return behaviour


def idler(ticks):
    def behaviour(run_kw):
        for _ in range(ticks):
            yield
    return behaviour


def run_scripted(team, scene, brain, behaviours, order_reveal='all', **kw):
    sim = types.ModuleType('sim.zone_scenario_scene')
    sim.ScenarioFinalV3Scene = types.SimpleNamespace(from_scenario=lambda sid, seed: types.SimpleNamespace(config={'setup_only': {'objects': {}}}))

    def run_steps(plan, protocol, model, output, **run_kw):
        shared = run_kw['shared']
        if 'world' not in shared:
            shared['world'] = V39.FakeWorld()
            brain.world = shared['world']
        world, rid = shared['world'], plan['robot_id']
        port = V39.FakePort(rid)
        yield {'world': world, 'robot': rid, 'port': port, 'wheels': None, 'deadlines': None, 'until': 1.0}
        gen = behaviours[rid](run_kw)
        for k in range(100000):
            try:
                next(gen)
            except StopIteration:
                return {'status': 'complete', 'rid': rid}
            yield {'world': world, 'robot': rid, 'port': port, 'wheels': [.35] * 4, 'deadlines': [world.data.time + .1] * 4, 'until': 1.0 + .1 * (k + 1)}

    def advance(world, requests, until):
        world.data.time = until

    plan = {'scenario_id': 'x', 'seed': 1, 'robot_id': 'r1', 'spawns': {'r1': [0., 0., .03, 0.]}}
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(sys.modules, {'sim.zone_scenario_scene': sim}), \
            mock.patch.object(team.solo, 'run_steps', run_steps), mock.patch.object(team.solo, 'advance_physics', advance):
        return team.run_team(plan, {}, 'model', Path(tmp) / 'out', brain=brain, orders={}, knows={}, scene=copy.deepcopy(scene), order_reveal=order_reveal, **kw)


class FinishControl(unittest.TestCase):
    """Before the reveal no robot can finish; after it a finish answer parks the robot (woken by news, released when everybody is parked or ended)."""

    def test_no_finish_offered_before_the_reveal_and_it_is_back_after(self):
        brain = FinishBrain(answers={(r, 'pick'): (lambda t: 'wait') for r in ('r1', 'r2', 'r3')})
        record = run_scripted(TEAM, p2r_scene(t_reveal=2.05), brain, {r: idler(60) for r in ('r1', 'r2', 'r3')})
        self.assertTrue(record['reveal']['fired'])
        record = run_scripted(TEAM, p2r_scene(t_reveal=2.05), brain, {r: picker(start=3, hold=2) for r in ('r1', 'r2', 'r3')})
        picks = [m for m in brain.menus if m[1] == 'pick']
        before = [m for m in picks if m[2] < 2.05]
        after = [m for m in picks if m[2] >= 2.1]
        self.assertTrue(before and after)
        self.assertTrue(all('finish' not in m[3] for m in before), before)
        self.assertTrue(all('finish' in m[3] for m in after), after)
        self.assertGreaterEqual(sum(record['reveal']['finish']['withheld'].values()), 3)

    def test_a_finish_answer_before_the_reveal_cannot_end_the_run(self):
        """A planner that would answer finish (the answer is not in the menu) is read as wait: every robot is still there at the reveal."""
        brain = FinishBrain(answers={(r, 'pick'): (lambda t: 'finish') for r in ('r1', 'r2', 'r3')})
        record = run_scripted(TEAM, p2r_scene(t_reveal=3.05), brain, {r: picker(start=1, hold=0) for r in ('r1', 'r2', 'r3')})
        self.assertTrue(record['reveal']['fired'])
        revealed_before_any_end = [e for e in brain.reveals()]
        self.assertEqual(len(revealed_before_any_end), 3)
        first_finish = min(m[2] for m in brain.menus if m[1] == 'pick' and 'finish' in m[3])
        self.assertGreaterEqual(first_finish, 3.05)

    def test_finish_after_the_reveal_parks_the_robot_and_news_wakes_it(self):
        t_news = 6.0
        brain = FinishBrain(answers={('r1', 'pick'): lambda t: 'finish' if t < t_news else 'box:0'}, news_at={'r1': t_news})
        record = run_scripted(TEAM, p2r_scene(t_reveal=2.05), brain, {'r1': picker(start=25, hold=5), 'r2': idler(200), 'r3': idler(200)}, order_reveal='recipient')
        fin = record['reveal']['finish']
        self.assertEqual([(p['rid'], p['point']) for p in fin['parked']], [('r1', 'pick')])
        self.assertEqual([(w['rid'], w['point'], w['why']) for w in fin['woken']], [('r1', 'pick', 'news')])
        decisions = [m for m in brain.menus if m[0] == 'r1' and m[1] == 'pick']
        self.assertEqual(sum(1 for m in decisions if m[2] >= t_news), 1)                    # asked again right after the news
        self.assertGreaterEqual(decisions[-1][2], t_news)
        polls = [c for c in brain.news_calls if c[0] == 'r1']
        self.assertTrue(polls and all(b[1] - a[1] >= TEAM.RELAY_POLL_S - 0.15 for a, b in zip(polls, polls[1:])))     # once per RELAY_POLL_S

    def test_a_relay_marked_leader_is_woken_by_any_message(self):
        """The star leader (answers carry relay=True) keeps relaying while parked: any new message wakes it (poll), not only news of a new order."""
        class RelayLeader(FinishBrain):
            def decide(self, rid, now_s, point, options):
                out = super().decide(rid, now_s, point, options)
                if rid == 'r1':
                    out['relay'] = True
                return out

            def poll(self, rid, now_s):
                return rid == 'r1' and now_s >= 6.0 and not getattr(self, 'polled', False) and not setattr(self, 'polled', True)
        brain = RelayLeader(answers={('r1', 'pick'): lambda t: 'finish' if t < 6.0 else 'box:0'})
        record = run_scripted(TEAM, p2r_scene(t_reveal=2.05), brain, {'r1': picker(start=25, hold=5), 'r2': idler(200), 'r3': idler(200)}, order_reveal='all')
        fin = record['reveal']['finish']
        self.assertEqual([(w['rid'], w['why']) for w in fin['woken']], [('r1', 'message')])
        self.assertFalse([c for c in brain.news_calls if c[0] == 'r1'])                     # the news question is not used for a relay leader

    def test_parked_robots_are_released_when_everybody_is_parked_or_ended(self):
        brain = FinishBrain(answers={('r1', 'pick'): lambda t: 'finish', ('r2', 'pick'): lambda t: 'finish'})
        record = run_scripted(TEAM, p2r_scene(t_reveal=2.05), brain, {'r1': picker(start=3, hold=5), 'r2': picker(start=3, hold=5), 'r3': idler(80)})
        fin = record['reveal']['finish']
        self.assertEqual(sorted(p['rid'] for p in fin['parked']), ['r1', 'r2'])
        self.assertEqual(sorted(r['rid'] for r in fin['released']), ['r1', 'r2'])
        self.assertEqual(sorted(record['finished']), ['r1', 'r2', 'r3'])
        self.assertGreaterEqual(min(r['t'] for r in fin['released']), 8.0 - 0.2)              # r3 ran until about tick 80 (8 s)
        self.assertFalse(fin['woken'])

    def test_a_reference_plan_cannot_be_woken_so_finish_still_ends_its_run(self):
        plan = TEAM.MultiFixedPlan({'r1': [('red', 'sign11')], 'r2': [('blue', 'sign12')], 'r3': [('red', 'sign13')]}, ['r1', 'r2', 'r3'])
        scene = p2r_scene(t_reveal=2.05)
        record = run_scripted(TEAM, scene, plan, {r: idler(40) for r in ('r1', 'r2', 'r3')})
        self.assertEqual(record['reveal']['finish'], {'withheld': {}, 'parked': [], 'woken': [], 'released': []})

    def test_finish_at_the_next_point_before_and_after_the_reveal(self):
        """--multi-carry next menu: back / finish; no finish before the reveal; a finish after it parks the robot until news wakes it."""
        def carrier(run_kw):
            for _ in range(5):
                yield
            run_kw['events']['trip'] = 1
            run_kw['events']['carry_finished'] = {'at_s': 0.3, 'outcome': 'at_zone'}
            while run_kw['trip_next']() in (None, 'wait'):
                yield
        calls = {'n': 0}

        def answer(t):
            return 'finish' if t < 6.0 else 'back'
        brain = FinishBrain(answers={('r1', 'next'): answer}, news_at={'r1': 6.0})
        # before the reveal r1's carry ends at 0.5 s: the next menu has no finish and the (impossible) finish answer is read as wait; it asks again every 2 s
        record = run_scripted(TEAM, p2r_scene(t_reveal=2.05), brain, {'r1': carrier, 'r2': idler(120), 'r3': idler(120)}, multi_carry=True, overhead=True)
        nexts = [m for m in brain.menus if m[0] == 'r1' and m[1] == 'next']
        self.assertTrue(nexts)
        self.assertTrue(all('finish' not in m[3] for m in nexts if m[2] < 2.05), nexts)
        self.assertTrue(all('finish' in m[3] for m in nexts if m[2] >= 2.1), nexts)
        fin = record['reveal']['finish']
        self.assertEqual([(p['rid'], p['point']) for p in fin['parked']], [('r1', 'next')])
        self.assertEqual([(w['rid'], w['point']) for w in fin['woken']], [('r1', 'next')])


class SwitchOff(unittest.TestCase):
    def test_team_json_is_byte_identical_to_the_one_of_the_commit_before_the_feature(self):
        """GOLDEN = the team.json of the same fake run (this file's run_fake without the switch) produced by run_team_carry.py of fce9523."""
        _record, text, _brain = run_fake(TEAM, p2r_scene())
        self.assertEqual(text, GOLDEN.read_text())

    def test_no_reveal_key_without_the_switch_even_on_a_reveal_scene(self):
        record, _text, brain = run_fake(TEAM, p2r_scene())
        self.assertNotIn('reveal', record)
        self.assertNotIn('order_reveal', record.get('conditions', {}))
        self.assertEqual(brain.reveals(), [])

    def test_the_command_line_default_is_off_and_the_switch_needs_a_scene(self):
        argv = ['run_team_carry.py', '--plan', 'p', '--protocol', 'q', '--model', 'm', '--output', 'o', '--actor-python', 'py', '--scene-source', 's']
        with mock.patch.object(sys, 'argv', argv + ['--order-reveal', 'all']), self.assertRaises(SystemExit) as caught:
            TEAM.main()
        self.assertEqual(caught.exception.code, 2)
        with mock.patch.object(sys, 'argv', argv + ['--order-reveal', 'deliverer']), self.assertRaises(SystemExit) as caught:
            TEAM.main()
        self.assertEqual(caught.exception.code, 2)
        with mock.patch.object(sys, 'argv', argv + ['--scenes', 'x.json', '--scene-id', 'y', '--order-reveal', 'all', '--full-info']), self.assertRaises(SystemExit) as caught:
            TEAM.main()
        self.assertEqual(caught.exception.code, 2)


@unittest.skipUnless((MAPGEN / 'scenes_reveal').is_dir(), 'mapgen reveal scenes not found')
class RealScenes(unittest.TestCase):
    """The committed P2R scenes (mapgen e571d3c) with the executor's own reader."""

    def load(self, name):
        return json.loads((MAPGEN / name).read_text())['scenes'][0]

    def test_all_p2r_scenes_are_accepted_in_both_modes(self):
        files = sorted((MAPGEN / 'scenes_reveal').glob('P2R_N03_S*.json'))
        self.assertGreaterEqual(len(files), 30)
        for path in files:
            scene = json.loads(path.read_text())['scenes'][0]
            control, treatment = TEAM.OrderReveal(scene, 'all'), TEAM.OrderReveal(scene, 'recipient')
            self.assertEqual(control.recipients, ['r1', 'r2', 'r3'])
            self.assertEqual(treatment.recipients, [scene['reveal']['recipient']])
            self.assertNotEqual(scene['reveal']['recipient'], scene['reveal']['leader'])
            self.assertEqual(control.t_planned, treatment.t_planned)
            self.assertEqual(control.facts(100.0), treatment.facts(100.0))
            self.assertEqual(len(control.facts(1.0)['orders']), 2)

    def test_the_oracle_plan_of_a_p2r_scene_is_the_reveal_aware_one_and_waits_for_the_reveal(self):
        for seed in (2, 12, 24):
            scene = self.load('scenes_reveal/P2R_N03_S%02d.json' % seed)
            plan = TEAM.oracle_fixed_plan(scene, True)
            hidden = scene['reveal']['hidden_orders']
            self.assertEqual(sorted(plan.not_before), sorted(hidden))
            self.assertTrue(all(abs(t - scene['reveal']['t_reveal_s']) < 0.011 for t in plan.not_before.values()))
            self.assertEqual(sorted(trips[0]['order'] for trips in plan.itinerary.values()), sorted(scene['reveal']['initial_orders']))      # the first trips are the initial orders
            self.assertEqual(sorted(trips[1]['order'] for trips in plan.itinerary.values() if len(trips) == 2), sorted(hidden))             # the hidden orders are second trips
            self.assertTrue(plan.prerequisites)                             # the rule is still enforced by the oracle although nobody is told it
            self.assertEqual(plan.record()['not_before'], plan.not_before)
            source = self.load('scenes/P2_N03_S%02d.json' % seed)
            self.assertNotEqual(plan.assignment, TEAM.oracle_fixed_plan(source, True).assignment)           # the source plan is not the reveal-aware one
            self.assertFalse(TEAM.oracle_fixed_plan(source, True).not_before)

    def test_a_fixed_plan_does_not_start_a_hidden_order_before_its_time(self):
        plan = TEAM.MultiFixedPlan({'r1': [('red', 'sign11')], 'r2': [('red', 'sign12')]}, ['r1', 'r2'], itinerary={'r1': [{'box': 'b1', 'order': 'o1', 'xy': (1., 1.)}],
                                                                                                                 'r2': [{'box': 'b2', 'order': 'o3', 'xy': (2., 1.)}]},
                                   starts={'r1': (0., 0., 0.), 'r2': (0., 1., 0.)}, not_before={'o1': 50.0})
        options = [{'key': 'box:0', 'text': 'go grasp target object <red box> in the box room, 1.4 m away, 45\u00b0 left of me (my label r1-box0)'}, {'key': 'wait', 'text': 'wait'},
                   {'key': 'finish', 'text': 'finish'}]
        self.assertEqual(plan.decide('r1', 10.0, 'pick', options)['option'], 'wait')                 # o1 is revealed at 50 s
        self.assertEqual(plan.pick_log, [])                                                         # the pick logic did not even run
        plan.decide('r1', 51.0, 'pick', options)
        self.assertEqual(len(plan.pick_log), 1)                                                     # from 50 s on it runs
        plan.decide('r1', 52.0, 'destination', [{'key': 'zone:sign11', 'text': 'x'}])
        plan.decide('r2', 10.0, 'destination', [{'key': 'zone:sign12', 'text': 'x'}])
        self.assertEqual(plan.decide('r2', 11.0, 'door', [{'key': 'go', 'text': 'go'}, {'key': 'wait', 'text': 'wait'}])['option'], 'go')    # o3 has no time limit
        plan.went.discard('r2')
        plan.ready.discard('r2')
        plan.ready.add('r1')
        plan2 = TEAM.MultiFixedPlan({'r1': [('red', 'sign11')]}, ['r1'], itinerary={'r1': [{'box': 'b1', 'order': 'o1', 'xy': (1., 1.)}]}, not_before={'o1': 50.0})
        plan2.decide('r1', 1.0, 'destination', [{'key': 'zone:sign11', 'text': 'x'}])
        self.assertEqual(plan2.decide('r1', 40.0, 'door', [{'key': 'go', 'text': 'go'}, {'key': 'wait', 'text': 'wait'}])['option'], 'wait')
        self.assertEqual(plan2.decide('r1', 60.0, 'door', [{'key': 'go', 'text': 'go'}, {'key': 'wait', 'text': 'wait'}])['option'], 'go')

    def test_default_plans_have_no_not_before(self):
        plan = TEAM.MultiFixedPlan({'r1': [('red', 'sign11')]}, ['r1'])
        self.assertEqual(plan.not_before, {})
        self.assertNotIn('not_before', plan.record())


if __name__ == '__main__':
    unittest.main()
