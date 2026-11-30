"""--empty-park (DEFAULT off, 2026-11-21, 20261121-pilot1 TASK-FIX item 3): a robot with an empty box list is parked, not ended. No simulator, no LLM, no network.

Recorded (P2-PILOT-N03-K01, scene P2R_N03_S02, reveal at 204.9 s, local condition, recipient r3, leader r2):
  LOPEN-LOC r3  its box list was empty after three look-arounds (460.7, 491.3, 513.2 s); it was asked at the empty list at 550.8, 553.0, 563.1, 565.8, 575.9 s (answer wait each time; two of those
                asks were speech turns and do not count), and its run ENDED at 576.0 s: run_team_carry EMPTY_ASKS_MAX = 3, `return None` in choose_box. Not a `finish` choice: reveal.finish has no entry, the
                robot cannot be woken. The leader's line `assign r3: red -> sign11` (615.5 s) was written to a robot that had ended.
  P-LOC r3      the same end at 688.0 s (the only robot that knew the new orders).
  LOPEN-LOC r2 (the leader) ended the same way at 874.3 s, LSTAR-SHR r2 (the star leader) at 511.9 s (its relay went on: decisions at the point `relay` until 919.3 s): four robots in three cells.
With the switch the robot waits (before the reveal: nobody may end before it) and after it is parked like one that chose finish, with the record key because = 'empty_asks', woken by news of a new order
(brain.news), and gets ONE more real ask when woken (and one after the reveal when its asks were all used before it) (at the limit it would be parked again with no planner contact, and the server's news counter moves only at a decision).

Run:  python3 -B -m unittest discover -s tests -p 'test_empty_park.py' -v   (in the worktree root)"""
import sys
sys.dont_write_bytecode = True

import argparse
import inspect
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_order_reveal as R  # noqa: E402
import scripts.run_team_carry as TEAM  # noqa: E402
from harness import exec_opt  # noqa: E402

T_REVEAL = 204.9
ASKS = (553.0, 565.8, 575.9)                 # the counted asks of LOPEN-LOC r3 at the empty list (all answered wait)
LEADER_LINE_READABLE = 620.0                 # the leader's `assign r3: red -> sign11` was written at 615.5 s


class Brain:
    """A planner stand-in: wait at every question, news only once the leader's line is readable."""

    def __init__(self, sends_messages=True):
        self.sends_messages = sends_messages
        self.decisions, self.told, self.now = [], [], 0.

    def tell(self, rid, facts):
        self.told.append((rid, facts))

    def decide(self, rid, now_s, point, options):
        self.decisions.append((round(now_s, 1), point, [o['key'] for o in options]))
        return {'option': 'wait', 'wait_s': 0.0, 'sent': [], 'calls': 1}

    def poll(self, rid, now_s):
        return True                           # every ask is after a new message (the recorded asks came 2-12 s apart, well inside RETHINK_S = 20 s)

    def news(self, rid, now_s):
        return now_s >= LEADER_LINE_READABLE


def build(*, empty_park, fired=True, sends_messages=True):
    clock = [0.]
    brain = Brain(sends_messages)
    scene = R.p2r_scene(t_reveal=204.8, recipient='r3', leader='r2')
    reveal = TEAM.OrderReveal(scene, 'recipient')
    if fired:
        reveal.fire(brain, T_REVEAL)
    log = []
    choose_box, _dest, _gate, state = TEAM.hooks('r3', brain, lambda: clock[0], log, multi_carry=True, llm_moves=True, reveal=reveal, **({'empty_park': True} if empty_park else {}))
    return choose_box, state, reveal, brain, clock


def exhaust(choose_box, clock, state):
    """The three counted asks of the recorded run; returns what choose_box answered at each."""
    out = []
    for t in ASKS:
        clock[0] = t
        out.append(choose_box([]))
    assert state['empty_asks'] == TEAM.EMPTY_ASKS_MAX, state['empty_asks']
    return out


class OffState(unittest.TestCase):
    """Switched off the run ends at the empty list, as in the pilot (576.0 s): choose_box returns None after the last ask."""

    def test_the_run_ends_after_the_third_ask(self):
        choose_box, state, reveal, brain, clock = build(empty_park=False)
        self.assertEqual(exhaust(choose_box, clock, state), ['wait', 'wait', 'wait'])
        clock[0] = 576.0
        self.assertIsNone(choose_box([]))                          # the executor ends the run: the recorded 576.0 s
        self.assertIsNone(state.get('parked'))
        self.assertEqual(reveal.finish_record(), {'withheld': {}, 'parked': [], 'woken': [], 'released': []})   # and the end is not in reveal.finish
        self.assertEqual(len(brain.decisions), 3)

    def test_the_hook_signature_default_is_off(self):
        self.assertFalse(inspect.signature(TEAM.hooks).parameters['empty_park'].default)


class OnState(unittest.TestCase):
    def test_after_the_reveal_the_third_ask_parks_the_robot_and_it_is_in_reveal_finish(self):
        choose_box, state, reveal, brain, clock = build(empty_park=True)
        self.assertEqual(exhaust(choose_box, clock, state), ['wait', 'wait', 'wait'])
        clock[0] = 576.0
        self.assertEqual(choose_box([]), 'wait')                   # not None: the run does not end
        self.assertEqual(state['parked'], {'t': 576.0, 'point': 'pick', 'because': 'empty_asks'})
        self.assertEqual(reveal.parked, [{'rid': 'r3', 't': 576.0, 'point': 'pick', 'because': 'empty_asks'}])
        self.assertEqual(len(brain.decisions), 3)                  # parking is not a planner contact

    def test_the_leaders_line_wakes_it_and_it_gets_one_real_ask(self):
        choose_box, state, reveal, brain, clock = build(empty_park=True)
        exhaust(choose_box, clock, state)
        clock[0] = 576.0
        choose_box([])
        for t in (590.0, 600.0, 610.0):
            clock[0] = t
            self.assertEqual(choose_box([]), 'wait')               # parked: nothing new yet
        self.assertEqual(len(reveal.woken), 0)
        clock[0] = LEADER_LINE_READABLE + 1.0
        self.assertEqual(choose_box([]), 'wait')                   # news has arrived (the poll is once per RELAY_POLL_S): woken, the wake call itself only waits
        self.assertEqual([(w['rid'], w['point'], w['why']) for w in reveal.woken], [('r3', 'pick', 'news')])
        self.assertEqual(len(brain.decisions), 3)
        self.assertIsNone(state['parked'])
        clock[0] = LEADER_LINE_READABLE + 2.0
        self.assertEqual(choose_box([]), 'wait')                   # the next call is a real ask (the planner is told the list is still empty and answers wait)
        self.assertEqual(len(brain.decisions), 4)
        self.assertEqual(brain.decisions[-1][1], 'pick')
        # the planner said wait again: parked again, and no further ask until the next news
        clock[0] = LEADER_LINE_READABLE + 60.0
        self.assertEqual(choose_box([]), 'wait')
        self.assertEqual(len(brain.decisions), 4)
        self.assertEqual(len(reveal.parked), 2)
        self.assertEqual(reveal.parked[-1]['because'], 'empty_asks')

    def test_asks_used_up_before_the_reveal_get_one_real_ask_after_it(self):
        """A robot that used its three asks before the reveal would be parked the instant the reveal fires: the poll ignores its own reveal tell, so a local recipient in that state could never tell anyone."""
        choose_box, state, reveal, brain, clock = build(empty_park=True, fired=False)
        for t in (20., 40., 60.):
            clock[0] = t
            choose_box([])
        self.assertEqual(state['empty_asks'], TEAM.EMPTY_ASKS_MAX)
        clock[0] = 100.
        self.assertEqual(choose_box([]), 'wait')
        self.assertEqual(reveal.parked, [])
        self.assertEqual(len(brain.decisions), 3)
        self.assertTrue(all('finish' not in d[2] for d in brain.decisions))              # before the reveal no finish is offered
        reveal.fire(brain, T_REVEAL)
        clock[0] = 205.
        self.assertEqual(choose_box([]), 'wait')                   # the reveal has fired: one real ask is granted, not a park
        self.assertEqual(reveal.parked, [])
        clock[0] = 206.
        self.assertEqual(choose_box([]), 'wait')
        self.assertEqual(len(brain.decisions), 4)                  # the ask
        self.assertIn('finish', brain.decisions[-1][2])            # with the finish entry back in the menu
        clock[0] = 230.
        self.assertEqual(choose_box([]), 'wait')
        self.assertEqual(len(brain.decisions), 4)                  # no more asks
        self.assertEqual([(p['rid'], p['because']) for p in reveal.parked], [('r3', 'empty_asks')])

    def test_asks_used_up_after_the_reveal_are_not_given_another(self):
        choose_box, state, reveal, brain, clock = build(empty_park=True)                  # the reveal has fired before the asks
        exhaust(choose_box, clock, state)
        clock[0] = 576.0
        choose_box([])
        self.assertEqual(len(brain.decisions), 3)
        self.assertEqual(len(reveal.parked), 1)

    def test_a_released_robot_ends(self):
        choose_box, state, reveal, brain, clock = build(empty_park=True)
        exhaust(choose_box, clock, state)
        clock[0] = 576.0
        choose_box([])
        state['released'] = True                                   # run_team: every robot is parked or ended
        self.assertIsNone(choose_box([]))
        self.assertEqual(state['ended'], 'finish')

    def test_before_the_reveal_it_waits_and_is_not_parked(self):
        choose_box, state, reveal, brain, clock = build(empty_park=True, fired=False)
        for t in (10., 30., 50.):
            clock[0] = t
            choose_box([])
        clock[0] = 70.
        self.assertEqual(choose_box([]), 'wait')                   # off: None, the run ends before the reveal
        self.assertIsNone(state.get('parked'))
        self.assertEqual(reveal.parked, [])
        self.assertFalse(reveal.fired)

    def test_a_planner_that_cannot_deliver_news_is_unchanged(self):
        choose_box, state, reveal, brain, clock = build(empty_park=True, sends_messages=False)
        exhaust(choose_box, clock, state)
        clock[0] = 576.0
        self.assertIsNone(choose_box([]))                          # a reference plan: nobody could wake the robot
        self.assertIsNone(state.get('parked'))

    def test_without_an_order_reveal_nothing_changes(self):
        brain, clock, log = Brain(), [0.], []
        choose_box, _d, _g, state = TEAM.hooks('r3', brain, lambda: clock[0], log, multi_carry=True, llm_moves=True, empty_park=True)
        for t in ASKS:
            clock[0] = t
            choose_box([])
        clock[0] = 576.0
        self.assertIsNone(choose_box([]))


def empty_picker(run_kw):
    """A fake motion loop: it asks choose_box every tick with an empty list (the robot sees no box it can grasp) until the answer is None (the executor ends the run)."""
    while True:
        if run_kw['choose_box']([]) is None:
            return
        yield


class Integration(unittest.TestCase):
    """The real run_team (fake bodies): the robot with the empty list, the others idle for 80 s."""

    def run_it(self, **kw):
        brain = R.FinishBrain(answers={('r1', 'pick'): lambda t: 'wait'})
        record = R.run_scripted(TEAM, R.p2r_scene(t_reveal=2.05), brain, {'r1': empty_picker, 'r2': R.idler(800), 'r3': R.idler(800)}, order_reveal='all', multi_carry=True, llm_moves=True, overhead=True, **kw)
        return record, brain

    def test_off_the_run_ends_after_three_asks_and_reveal_finish_is_empty(self):
        record, brain = self.run_it()
        asks = [m for m in brain.menus if m[0] == 'r1' and m[1] == 'pick']
        self.assertEqual(len(asks), 3)
        self.assertEqual(record['reveal']['finish']['parked'], [])
        self.assertEqual(record['reveal']['finish']['released'], [])

    def test_on_the_robot_is_parked_with_the_reason_and_released_with_the_others(self):
        record, brain = self.run_it(exec_options=exec_opt.Options(empty_park=True))
        asks = [m for m in brain.menus if m[0] == 'r1' and m[1] == 'pick']
        self.assertEqual(len(asks), 3)                              # the same three asks
        fin = record['reveal']['finish']
        self.assertEqual([(p['rid'], p['point'], p['because']) for p in fin['parked']], [('r1', 'pick', 'empty_asks')])
        self.assertEqual([r['rid'] for r in fin['released']], ['r1'])   # r2 and r3 ended (idle for 80 s): nobody is left to produce news
        self.assertGreaterEqual(fin['released'][0]['t'], 79.0)
        self.assertFalse(fin['woken'])


class Switch(unittest.TestCase):
    def parsed(self, *argv):
        parser = argparse.ArgumentParser()
        parser.add_argument('--overhead', action='store_true')
        exec_opt.add_arguments(parser)
        return exec_opt.from_args(parser, parser.parse_args(list(argv)))

    def test_default_off_and_absent_from_the_settings(self):
        self.assertIsNone(self.parsed())
        self.assertFalse(exec_opt.Options().empty_park)
        self.assertNotIn('empty_park', exec_opt.Options().settings())

    def test_the_flag_sets_only_its_field(self):
        self.assertEqual(self.parsed('--empty-park').settings(), {'empty_park': True})

    def test_the_team_runner_refuses_it_without_an_order_reveal_and_hands_it_to_the_hooks(self):
        source = inspect.getsource(TEAM.main)
        self.assertIn("if opts is not None and opts.empty_park and not a.order_reveal:", source)
        run_source = inspect.getsource(TEAM._run_team)
        self.assertIn("**({'empty_park': True} if getattr(kw.get('exec_options'), 'empty_park', False) else {}))", run_source)


if __name__ == '__main__':
    unittest.main()
