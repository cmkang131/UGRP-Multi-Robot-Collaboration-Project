"""Donor grasp attempts for the rooms3 physical pilot.

motors.MovePolicy.pick calls pick_donor in place of the inherited Policy.pick, which makes two attempts (a literal
`for attempt in (1, 2)` in exec-repo/harness/handover_policy.py, which rooms3 does not edit). Measured cloud runs lost
25 of 84 executed moves to grasp_failed, so rooms3 makes GRASP_ATTEMPTS attempts: the first, then GRASP_ATTEMPTS - 1
retries.

Between two attempts pick_donor does what the inherited retry does: it opens the fingers (idle 12 ticks at OPEN_PWM) and
drives the donor back to its start pose in reverse. The next grasp() surveys the box again from there, through approach().
Each attempt is recorded as before (Policy.grasp writes attempt_start and grasp_attempt, approach writes approach_end).

This module imports nothing from MuJoCo or the hand-over package, so the retry is tested with a fake policy
(rooms3/tests/test_grasp_retry.py).
"""

GRASP_ATTEMPTS = 4   # 1 + 3 retries
OPEN_PWM = {"1": 2000, "3": 740, "4": 2320, "5": 1320, "6": 1500}   # the inherited retry's back-off posture


def pick_donor(policy, rid, start):
    """True when an attempt lifts the donor's box, False when all GRASP_ATTEMPTS attempts miss.

    policy needs grasp(role, attempt) -> bool, idle(rid, times, pwm) and drive(rid, target, face, reverse=...).
    start is the donor's start pose (x, y, heading), where the back-off drives it back.
    """
    for attempt in range(1, GRASP_ATTEMPTS + 1):
        if policy.grasp("donor", attempt):
            return True
        if attempt < GRASP_ATTEMPTS:
            policy.idle(rid, 12, dict(OPEN_PWM))
            policy.drive(rid, start[:2], start[2], reverse=True)
    return False
