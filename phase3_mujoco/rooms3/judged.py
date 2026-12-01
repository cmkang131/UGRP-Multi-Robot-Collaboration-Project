"""Which body the grasp judgement reads while no body is locked yet. No MuJoCo, no hand-over package.

motors.MotionWorld.witness locks the lifted body by finger contact (the first tick on which criteria.held is true) and
reads that body from then on. Before the lock, and after a grasp that never locks, it still has to return one body's
measurement: the grasp events (`grasp_attempt` `pose`) and the release checks print it.

The first version picked the body with the largest bilateral finger force of the grasping robot. When no robot finger
touches any box, every force is 0.0 and Python's max returns the first body of the scene, box_01. In the 2026-11-30 cloud
pilot 22 of the 99 grasp attempts of r3 were recorded against box_01, on room 1's floor or the door[1,2] place, while r3
stood in room 3 in front of its own box (7 more ended in an ACT timeout and carry no pose; 28 of the 29 drove to the
delivered box at room 3's wall, see rules.UNMATCHED). The lift judgement was right (box_01 was not held), but the recorded body was
not the box the robot was working on.

pick() keeps the contact rule first and breaks the remaining ties by distance to the selected camera track: the body
nearest the track is the one the own-camera approach drives to, since the approach only accepts a blob inside
approach_core.POS_GATE_M of that track (motors.MovePolicy.box_survey). The lock itself is unchanged: it still needs
bilateral lift, so a grasp of another box is still reported as that box (rules.settle: grasp_identity), never relabelled
as the requested one.
"""
import math


def pick(measures, rid, focus=None):
    """The measurement witness() returns while no body is locked.

    measures holds one motors.MotionWorld.measure dict per body, in scene order. Order of the rule:
      1. the largest bilateral finger force of robot rid (the smaller of its two fingers);
      2. then the largest total force of that robot's fingers (a box one finger touches beats an untouched one);
      3. then the body nearest focus, the (x, y) of the selected camera track, when focus is given;
      4. then the first body in scene order (the old behaviour, kept when there is no focus).
    """
    if not measures:
        raise ValueError("no body measured")

    def key(p):
        forces = p["finger_n"][rid]
        near = 0.0 if focus is None else -math.dist((p["x"], p["y"]), focus)
        return (min(forces), sum(forces), near)

    return max(measures, key=key)
