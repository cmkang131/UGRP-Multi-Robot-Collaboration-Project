"""--look-explore and --own-view-narrow (DEFAULT off, 2026-11-20). No world, no simulator.
look_explore_plan on the numbers of CF-P2_N03_S03 r2 (second look-around, box c 2.67 m away, r1 waiting 0.17 m beside the line with a held box); own_view_centre on the tag reads of
CF-P2_N03_S09 r2 (a read in the first frames after a pan command put r1 0.85 m off)."""
import argparse
import math
import unittest

import scripts.run_grasp_act_student as SOLO
import scripts.run_team_carry as TEAM
from harness import exec_opt

R1, R3, PLACE = (0.87, -0.41), (3.67, -1.12), (0.83, 0.33)


def wall_points(step=0.1):
    """The box room of P2_N03_S03: x -1.05..3.05, y -3.6..1.45, the door (0.5 m) in the divider at y -1.1."""
    n = lambda a, b: [a + step * i for i in range(int(round((b - a) / step)) + 1)]
    pts = [(x, 1.45) for x in n(-1.05, 3.05)] + [(x, -3.6) for x in n(-1.05, 3.05)] + [(-1.05, y) for y in n(-3.6, 1.45)]
    return pts + [(3.05, y) for y in n(-3.6, -1.35)] + [(3.05, y) for y in n(-0.85, 1.45)]


WALLS = wall_points()

ROOM = (-1.05, 3.05, -3.6, 1.45)
OWN = (1.58, -2.23, 1.44)
LOOKS = [(-0.2, -2.08, 0.1589), (1.58, -2.23, 1.44)]       # where r2 looked from: its start, then the way back's end
BOXES = [(0.41, 1.00), (0.88, 0.45)]


def plan(own=OWN, looks=LOOKS, robots=(R1, R3), boxes=BOXES, room=ROOM, walls=WALLS):
    return SOLO.look_explore_plan(own, list(looks), room, list(robots), list(boxes), list(walls))


def sees(point, facing_deg, target, hidden_by=()):
    """Whether a look from point (facing facing_deg) reaches target: 0.5-2.0 m (boxes 0.67 and 0.78 m away were listed in CF-P2_N03_S09 r2's first look), within the arc, no robot of hidden_by on the line."""
    d = math.hypot(target[0] - point[0], target[1] - point[1])
    a = math.atan2(target[1] - point[1], target[0] - point[0]) - math.radians(facing_deg)
    a = abs(math.atan2(math.sin(a), math.cos(a)))
    return 0.5 <= d <= SOLO.EXPLORE_RANGE_M and a <= SOLO.EXPLORE_HALF_ARC_RAD and not SOLO.look_sight_blocked(point, target, list(hidden_by), clear=0.2)    # 0.2 m: body half width and the box it holds


class Explore(unittest.TestCase):
    def test_cf_s03_r2_goes_where_box_c_comes_into_view(self):
        got = plan()
        self.assertIsNotNone(got)
        self.assertEqual(got['why'], 'explore')
        self.assertGreaterEqual(got['gain_m2'], SOLO.EXPLORE_MIN_GAIN_M2)
        # neither earlier look saw box c (2.6 m and 2.67 m away); the new one does, and r1 does not stand in the way
        self.assertFalse(any(sees(l[:2], math.degrees(l[2]), PLACE) for l in LOOKS))
        self.assertTrue(sees(got['to'], got['facing_deg'], PLACE, hidden_by=[R1, R3]))
        self.assertLessEqual(got['drive_m'], SOLO.EXPLORE_MAX_DRIVE_M)

    def test_viewpoint_does_not_sit_on_the_box_it_is_meant_to_show(self):
        """OC2-P2_N03_S03: the viewpoint 0.59 m from box c ended 0.47 m from it, the approach started that close and the box slipped out of the gripper. With the 1.0 m viewing minimum
        the plan for the same state keeps box c in view at least 1.0 m away (about 1.5 m)."""
        self.assertEqual(SOLO.EXPLORE_VIEW_MIN_M, 1.0)
        for own in (OWN, (1.582, -2.225, 1.406)):                 # the recorded pose and the pose the runner measured at the look (OC2-P2_N03_S03 summary)
            got = plan(own=own)
            d = math.hypot(got['to'][0] - PLACE[0], got['to'][1] - PLACE[1])
            self.assertGreaterEqual(d, 1.0)
            self.assertLessEqual(d, SOLO.EXPLORE_RANGE_M)

    def test_viewpoint_is_clear_and_inside_the_room(self):
        got = plan()
        x, y = got['to']
        self.assertTrue(ROOM[0] + SOLO.LOOK_WALL_CLEAR_M - 1e-6 <= x <= ROOM[1] - SOLO.LOOK_WALL_CLEAR_M + 1e-6)
        self.assertTrue(ROOM[2] + SOLO.LOOK_WALL_CLEAR_M - 1e-6 <= y <= ROOM[3] - SOLO.LOOK_WALL_CLEAR_M + 1e-6)
        self.assertGreater(SOLO.carry_point_clearance((x, y), [R1, R3]), SOLO.LOOK_ROBOT_CLEAR_M)
        self.assertGreater(SOLO.carry_point_clearance((x, y), BOXES), SOLO.LOOK_BOX_CLEAR_M)

    def test_spec_is_executable_and_ends_at_the_viewpoint_facing_the_heading(self):
        got = plan()
        _, segments, _ = SOLO.carry_rows(got['spec'])
        self.assertEqual(segments[-1]['kind'], 'pause')
        pose = SOLO.carry_nominal_pose({'x': OWN[0], 'y': OWN[1], 'yaw': OWN[2]}, segments)
        self.assertLess(math.hypot(pose['x'] - got['to'][0], pose['y'] - got['to'][1]), 0.15)
        d = pose['yaw'] - math.radians(got['facing_deg'])
        self.assertLess(abs(math.atan2(math.sin(d), math.cos(d))), math.radians(12))

    def test_a_third_look_goes_to_floor_still_unseen(self):
        """After the move the new standpoint is in the memory: the next repeated look does not go back to the same place."""
        first = plan()
        again = plan(own=(first['to'][0], first['to'][1], math.radians(first['facing_deg'])),
                     looks=LOOKS + [(first['to'][0], first['to'][1], math.radians(first['facing_deg']))])
        if again is not None:
            self.assertGreater(math.hypot(again['to'][0] - first['to'][0], again['to'][1] - first['to'][1]), 0.4)

    def test_does_not_move_when_little_unseen_floor_is_left(self):
        full = [(x, y, a) for x in (-0.2, 0.9, 2.0) for y in (-2.4, -1.0, 0.4) for a in (0., math.pi / 2, math.pi, -math.pi / 2)]
        self.assertIsNone(plan(looks=full))

    def test_does_not_drive_when_every_viewpoint_is_taken(self):
        ring = [(x * 0.5 - 1.0, y * 0.5 - 3.4) for x in range(10) for y in range(10)]              # robots all over the room
        self.assertIsNone(plan(robots=ring))

    def test_never_plans_beyond_the_drive_limit(self):
        got = plan(own=(-0.9, -3.4, 0.))
        if got is not None:
            self.assertLessEqual(got['drive_m'], SOLO.EXPLORE_MAX_DRIVE_M)

    def test_a_robot_on_the_line_hides_the_cells_behind_it(self):
        """With r1 right in front of the unseen cells the viewpoint is chosen so that r1 does not stand between it and them (gain counts only cells in view)."""
        got = plan()
        self.assertFalse(SOLO.look_sight_blocked(got['to'], PLACE, [R1], clear=0.2))       # r1 (0.35 m off the line) and the box it holds (0.17 m, 0.06-0.09 m high) do not hide box c


class OwnView(unittest.TestCase):
    def test_median_of_the_reads(self):
        self.assertIsNone(SOLO.own_view_centre([]))
        self.assertEqual(SOLO.own_view_centre([(1., 2.)]), (1., 2.))
        self.assertEqual(SOLO.own_view_centre([(1., 2.), (3., 4.)]), (2., 3.))
        # CF-P2_N03_S09 r2, r1's reads of the first look (true centre (1.19,-1.12)): one read taken during a pan jump is far off
        reads = [(1.18, -1.24), (1.30, -1.14), (1.30, -1.14), (1.29, -1.14), (1.19, -1.25), (1.30, -1.13), (1.68, -0.42)]
        c = SOLO.own_view_centre(reads)
        self.assertLess(math.hypot(c[0] - 1.19, c[1] + 1.12), 0.15)
        self.assertGreater(math.hypot(1.68 - 1.19, -0.42 + 1.12), 0.8)                              # the last read alone would be 0.85 m off

    def test_radius_is_derived_from_a_held_box_and_the_read_error(self):
        self.assertAlmostEqual(OWN_HELD := 0.20 + 0.02 + 0.12, 0.34)
        self.assertEqual(SOLO.OWN_VIEW_BODY_M, 0.35)
        self.assertLess(SOLO.OWN_VIEW_BODY_M, SOLO.SEEN_ROBOT_BOX_M)
        self.assertEqual(SOLO.OWN_VIEW_SETTLE_FRAMES, 3)


class Switches(unittest.TestCase):
    def parsed(self, *argv):
        parser = argparse.ArgumentParser()
        parser.add_argument('--overhead', action='store_true')
        exec_opt.add_arguments(parser)
        return exec_opt.from_args(parser, parser.parse_args(list(argv)))

    def test_default_off_and_absent_from_the_settings(self):
        self.assertIsNone(self.parsed())
        for name in ('look_explore', 'own_view_narrow'):
            self.assertFalse(getattr(exec_opt.Options(), name))
            self.assertNotIn(name, exec_opt.Options().settings())

    def test_flags_set_only_their_field(self):
        self.assertEqual(self.parsed('--look-explore').settings(), {'look_explore': True})
        self.assertEqual(self.parsed('--own-view-narrow').settings(), {'own_view_narrow': True})

    def test_option_text_changes_only_with_the_switch(self):
        class Brain:
            sends_messages = False
            def __init__(self): self.asked = []
            def tell(self, rid, facts): pass
            def decide(self, rid, now_s, point, options):
                self.asked.append([o['text'] for o in options]); return {'option': 'finish', 'wait_s': 2., 'sent': [], 'calls': 0}
            def poll(self, rid, now_s): return True
        entries = [{'kind': 'red', 'x': 1., 'y': 0., 'distance_m': 1., 'bearing_rad': 0.}]
        for kw, text in (({}, TEAM.LOOK_AROUND_TEXT), ({'look_text': TEAM.LOOK_EXPLORE_TEXT}, TEAM.LOOK_EXPLORE_TEXT)):
            brain = Brain()
            choose = TEAM.hooks('r1', brain, lambda: 0., [], look_around=True, **kw)[0]
            choose(entries)
            self.assertIn(text, brain.asked[0])
        self.assertNotEqual(TEAM.LOOK_AROUND_TEXT, TEAM.LOOK_EXPLORE_TEXT)


if __name__ == '__main__':
    unittest.main()
