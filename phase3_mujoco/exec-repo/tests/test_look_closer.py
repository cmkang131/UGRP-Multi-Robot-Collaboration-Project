"""--look-closer (DEFAULT off, 2026-11-20): the look-around the plan repeats because its box was not listed first drives to a viewpoint near the box. No world, no simulator.
The numbers are those of CF-P2_N03_S03 r2 (second look-around, 288-334 s): the robot stood at (1.58, -2.23, yaw 1.44), box c at (0.83, 0.33) was 2.67 m away (the survey keeps
blobs of 100 px or more: a box of 0.034 x 0.040 x 0.032 m is that big up to about 2.3 m), and robot r1 waited with a blue box at (0.87, -0.41), 0.17 m beside the line to c, 1.95 m in front."""
import argparse
import math
import unittest

import scripts.run_grasp_act_student as SOLO
import scripts.run_team_carry as TEAM
from harness import exec_opt

OWN = (1.58, -2.23, 1.44)
PLACE = (0.83, 0.33)
R1, R3 = (0.87, -0.41), (3.67, -1.12)
BOXES = [(0.41, 1.00), (0.88, 0.45)]          # what the survey listed there (list entries mapped to the world: box d and the held blue box misplaced onto c)


def wall_points(step=0.1):
    """The box room of P2_N03_S03: x -1.05..3.05, y -3.6..1.45, the door (0.5 m) in the divider at y -1.1."""
    pts = []
    n = lambda a, b: [a + step * i for i in range(int(round((b - a) / step)) + 1)]
    pts += [(x, 1.45) for x in n(-1.05, 3.05)] + [(x, -3.6) for x in n(-1.05, 3.05)]
    pts += [(-1.05, y) for y in n(-3.6, 1.45)]
    pts += [(3.05, y) for y in n(-3.6, -1.35)] + [(3.05, y) for y in n(-0.85, 1.45)]
    return pts


WALLS = wall_points()


def plan(own=OWN, place=PLACE, robots=(R1, R3), boxes=BOXES, walls=WALLS):
    return SOLO.look_closer_plan(own, place, list(robots), list(boxes), list(walls))


def final_pose(result, own=OWN):
    """Nominal pose after the planned pulses (what carry_rows can do)."""
    _, segments, _ = SOLO.carry_rows(result['spec'])
    return SOLO.carry_nominal_pose({'x': own[0], 'y': own[1], 'yaw': own[2]}, segments)


class Viewpoint(unittest.TestCase):
    def test_cf_s03_r2_moves_off_the_line_of_r1_and_closer(self):
        got = plan()
        self.assertIsNotNone(got)
        self.assertEqual(got['why'], 'far')
        vx, vy = got['to']
        self.assertAlmostEqual(math.hypot(vx - PLACE[0], vy - PLACE[1]), 1.5, delta=0.01)          # inside the 100 px range with margin (about 250 px)
        self.assertFalse(SOLO.look_sight_blocked((vx, vy), PLACE, [R1, R3]))                      # r1 and its box are off the line
        self.assertGreater(SOLO.carry_point_clearance((vx, vy), [R1, R3]), SOLO.LOOK_ROBOT_CLEAR_M)
        self.assertLess(got['drive_m'], 3.0)

    def test_the_straight_way_is_not_the_way(self):
        """Driving at c along the line would pass r1 at 0.17 m: the plan never points the viewpoint onto that line."""
        got = plan()
        vx, vy = got['to']
        self.assertTrue(SOLO.look_sight_blocked(OWN[:2], PLACE, [R1]))                              # the recorded situation: blocked from where it stood
        self.assertGreater(abs(math.atan2(vy - PLACE[1], vx - PLACE[0]) - math.atan2(-0.41 - PLACE[1], 0.87 - PLACE[0])), math.radians(20))

    def test_spec_is_executable_and_ends_at_the_viewpoint_facing_the_place(self):
        got = plan()
        rows, segments, _ = SOLO.carry_rows(got['spec'])
        self.assertTrue(rows)
        self.assertEqual(segments[-1]['kind'], 'pause')                                            # stands still before the new list frame is read
        pose = final_pose(got)
        self.assertLess(math.hypot(pose['x'] - got['to'][0], pose['y'] - got['to'][1]), 0.12)     # whole 0.1 s pulses
        face = math.atan2(PLACE[1] - pose['y'], PLACE[0] - pose['x'])
        self.assertLess(abs(math.atan2(math.sin(pose['yaw'] - face), math.cos(pose['yaw'] - face))), math.radians(12))

    def test_route_keeps_clear_of_robots_walls_and_boxes(self):
        got = plan()
        pts = [OWN[:2]] + [tuple(w) for w in got['waypoints']] + [tuple(got['to'])]
        for a, b in zip(pts, pts[1:]):
            for i in range(21):
                q = (a[0] + (b[0] - a[0]) * i / 20., a[1] + (b[1] - a[1]) * i / 20.)
                self.assertGreater(SOLO.carry_point_clearance(q, [R1, R3] + BOXES), 0.2)
                self.assertGreater(SOLO.carry_point_clearance(q, WALLS), 0.12)

    def test_nothing_changes_when_it_already_looks_from_the_right_distance_with_a_clear_line(self):
        for d in (0.9, 1.3, 1.9):
            own = (PLACE[0] + d, PLACE[1], math.pi)
            self.assertIsNone(plan(own=own, robots=(R3,)), d)

    def test_nothing_changes_closer_than_the_blind_zone_edge(self):
        self.assertIsNone(plan(own=(PLACE[0] + 0.5, PLACE[1], math.pi), robots=()))                 # the regrasp back-off owns that case

    def test_a_robot_on_the_line_makes_it_move_even_from_the_right_distance(self):
        own = (PLACE[0], PLACE[1] - 1.6, math.pi / 2)
        blocker = (PLACE[0] + 0.05, PLACE[1] - 0.8)
        got = plan(own=own, robots=(blocker,))
        self.assertIsNotNone(got)
        self.assertEqual(got['why'], 'sight_blocked')
        self.assertFalse(SOLO.look_sight_blocked(tuple(got['to']), PLACE, [blocker]))

    def test_a_point_behind_the_robot_is_reached_backwards(self):
        spec = SOLO.look_legs_spec({'x': 0., 'y': 0., 'yaw': 0.}, [(-0.6, 0.2)], (-0.6, 1.2))
        self.assertIn('back:', spec)
        self.assertNotIn('fwd', spec)
        _, segments, _ = SOLO.carry_rows(spec)
        pose = SOLO.carry_nominal_pose({'x': 0., 'y': 0., 'yaw': 0.}, segments)
        self.assertLess(math.hypot(pose['x'] + 0.6, pose['y'] - 0.2), 0.12)
        self.assertLess(abs(math.atan2(math.sin(pose['yaw'] - math.pi / 2), math.cos(pose['yaw'] - math.pi / 2))), math.radians(12))     # faces the place (north)
        ahead = SOLO.look_legs_spec({'x': 0., 'y': 0., 'yaw': 0.}, [(0.6, 0.2)], (0.6, 1.2))
        self.assertIn('fwd:', ahead)

    def test_a_robot_beside_the_box_at_the_same_range_does_not_make_it_move(self):
        """CF-P2_N03_S09 r3 (468 s): box 0.99 m away, the other robot 0.39 m off the line (0.88 m along): 24 degrees away from the box, hides nothing."""
        own, place = (0., 0., 0.), (0.99, 0.)
        self.assertIsNone(SOLO.look_closer_plan(own, place, [(0.88, 0.39)], [], []))
        self.assertIsNotNone(SOLO.look_closer_plan(own, place, [(0.88, 0.17)], [], []))

    def test_a_robot_behind_the_place_hides_nothing(self):
        self.assertFalse(SOLO.look_sight_blocked((0., 0.), (0., 1.5), [(0., 2.5)]))
        self.assertFalse(SOLO.look_sight_blocked((0., 0.), (0., 1.5), [(0.6, 0.7)]))               # beside the line, not near enough
        self.assertTrue(SOLO.look_sight_blocked((0., 0.), (0., 1.5), [(0.2, 0.7)]))

    def test_does_not_drive_when_no_clear_viewpoint_exists(self):
        ring = [(PLACE[0] + 0.9 * math.cos(math.radians(20. * k)), PLACE[1] + 0.9 * math.sin(math.radians(20. * k))) for k in range(18)]
        self.assertIsNone(plan(robots=ring + [R1]))                                                # every viewpoint is within LOOK_ROBOT_CLEAR_M of a robot

    def test_no_viewpoint_in_the_other_room(self):
        """A place next to the divider: no viewpoint on the far side of the wall, whatever the ring offers there."""
        place = (2.8, 0.5)
        got = plan(own=(0.2, 0.0, 0.), place=place, robots=(), boxes=())
        self.assertIsNotNone(got)
        self.assertLess(got['to'][0], 3.05 - SOLO.LOOK_WALL_CLEAR_M + 1e-6)


class Hint(unittest.TestCase):
    TARGET = {'r2': {'box': 'c', 'xy': (0.83, 0.33)}}
    NOT_RED = {'key': 'box:0', 'text': 'go grasp target object <blue box> in the box room, 2.8 m away, 22° left of me (my label r2-box0)'}
    LOOK = {'key': 'look_around', 'text': TEAM.LOOK_AROUND_TEXT}
    TAIL = [{'key': 'wait', 'text': 'wait here for now'}, {'key': 'finish', 'text': 'finish'}]

    def fixed(self):
        p = TEAM.MultiFixedPlan({'r2': [('red', 'sign13')]}, ['r2'], itinerary={'r2': [dict(self.TARGET['r2'], order='o5')]})
        p.pose_source = lambda rid: OWN
        return p

    def test_hint_is_the_plans_place_only_while_it_looks_again_for_its_box(self):
        p = self.fixed()
        self.assertIsNone(p.look_hint('r2'))                                                         # nothing asked yet
        self.assertEqual(p.decide('r2', 297., 'pick', [self.NOT_RED, self.LOOK] + self.TAIL)['option'], 'look_around')
        self.assertEqual(p.look_hint('r2'), [0.83, 0.33])
        for _ in range(TEAM.LOOK_AROUND_MAX - 1):
            p.decide('r2', 309., 'pick', [self.NOT_RED, self.LOOK] + self.TAIL)
        self.assertEqual(p.decide('r2', 334., 'pick', [self.NOT_RED] + self.TAIL)['option'], 'finish')
        self.assertIsNone(p.look_hint('r2'))                                                         # finished: nothing to look for

    def test_hint_is_none_for_a_robot_that_found_its_box_and_for_others(self):
        p = self.fixed()
        red = {'key': 'box:0', 'text': 'go grasp target object <red box> in the box room, 2.7 m away, 24° left of me (my label r2-box0)'}
        self.assertEqual(p.decide('r2', 297., 'pick', [red, self.LOOK] + self.TAIL)['option'], 'box:0')
        self.assertIsNone(p.look_hint('r2'))
        self.assertIsNone(p.look_hint('r1'))


class Switch(unittest.TestCase):
    def parsed(self, *argv):
        parser = argparse.ArgumentParser()
        parser.add_argument('--overhead', action='store_true')
        exec_opt.add_arguments(parser)
        return exec_opt.from_args(parser, parser.parse_args(list(argv)))

    def test_default_off_and_absent_from_the_settings(self):
        self.assertIsNone(self.parsed())
        self.assertFalse(exec_opt.Options().look_closer)
        self.assertNotIn('look_closer', exec_opt.Options().settings())

    def test_flag_sets_only_its_field(self):
        self.assertEqual(self.parsed('--look-closer'), exec_opt.Options(look_closer=True))
        self.assertEqual(self.parsed('--look-closer').settings(), {'look_closer': True})


if __name__ == '__main__':
    unittest.main()
