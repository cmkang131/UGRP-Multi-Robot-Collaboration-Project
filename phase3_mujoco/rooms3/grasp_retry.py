"""Donor grasp attempts for the rooms3 physical pilot.

motors.MovePolicy.pick calls pick_donor in place of the inherited Policy.pick, which makes two attempts (a literal
`for attempt in (1, 2)` in exec-repo/harness/handover_policy.py, which rooms3 does not edit). Measured cloud runs lost
25 of 84 executed moves to grasp_failed, so rooms3 makes GRASP_ATTEMPTS attempts: the first, then GRASP_ATTEMPTS - 1
retries.

Between two attempts pick_donor does what the inherited retry does: it opens the fingers (idle 12 ticks at OPEN_PWM) and
drives the donor back to its start pose in reverse. The next grasp() surveys the box again from there, through approach().
Each attempt is recorded as before (Policy.grasp writes attempt_start and grasp_attempt, approach writes approach_end).

Retries that differ (StandoffNudge)
-----------------------------------
The simulation is deterministic, so that retry repeated the first attempt: the same start pose, the same survey, the same
aligner stop. In the 2026-11-30 cloud pilot one aligner measurement (r3, contact_x 0.20933 m, cx -19.6 px, yaw 2.5 deg)
came back 10 times in a row with 10 misses, and another (r1, 0.20474 m) 15 times with 15 lifts. The aligner
(approach_survey_v1_parts/face_align.py, FaceAligner.step) stops at the first range measurement inside 0.196-0.210 m, so
a robot that comes from far stops near the far edge of the band. The same data say the stand matters (98 distinct
(robot, colour, contact_x, cx, yaw) situations of the six cloud executions, the first attempt's outcome of each):

    contact_x of the aligner's last measurement    all situations       without the wall box
    0.196 - 0.204 m                                24 of 35 lifted      24 of 27 lifted
    0.204 - 0.210 m (one at 0.2101 m)              25 of 63 lifted      23 of 42 lifted

"The wall box" is the 29 situations whose selected box stood more than 1.5 m from the robot: r3's red box, already
delivered and 5 cm from the wall (rules.UNMATCHED); 2 of them lifted. The other 69 lean the same way (Fisher exact
p = 0.003, unadjusted, small counts), so the retries aim near 0.200 m, each at
a different stand. After the aligner has accepted the stand, retry k moves the range, with forward pulses of the
aligner's kind, to the (k-1)th of STANDOFF_TARGETS_M. The candidates are the targets at least 3 mm from the measured
stand, those within 10 mm first, then nearest to 0.200 m first. For the stands the aligner leaves (0.196-0.210 m) that
gives three retries three different targets, 3 mm or more from the stand and from each other, all inside 0.197-0.209 m
(one millimetre inside the aligner's band), each within 10 mm of the stand except the last retry for a stand near
either end of the band (up to 13 mm). Typical stands: 0.2093 m gives 0.200, 0.203, 0.206 (closing by 9.3, 6.3 and
3.3 mm); 0.2047 m gives 0.200, 0.197, 0.209 (closing 4.7 and 7.7 mm, then opening 4.3 mm). The first attempt is never
touched.

The heading is left alone. The aligner centres only to 30 px, a 0.10 s turn pulse moves the box about 65 px, and the data
lean against more cx error (|cx| above 15 px lifted in 14 of 40 situations, at or below it in 35 of 58; without the wall box 12 of 23 and 35 of 46).

The targets are nominal choices from those 98 situations. They could not be run against the physics on the host that
wrote them. The first pulse is sized from Policy.drive's calibration (a 0.1 s pulse moves the base about 14 mm, limits
0.03-0.15 s); each later pulse from the speed the pulse before it showed, 25 ms longer when a pulse changed nothing (the
aligner's own rule). The nudge stops at 2 mm from its target, or once a pulse has carried the range across it while the
range is still inside the aligner's band, or after 6 pulses. Whether a real base moves the intended few millimetres is
unverified.

This module imports nothing from MuJoCo or the hand-over package, so the retry and the nudge are tested with fakes
(rooms3/tests/test_grasp_retry.py).
"""
import math
from statistics import median

GRASP_ATTEMPTS = 4   # 1 + 3 retries
OPEN_PWM = {"1": 2000, "3": 740, "4": 2320, "5": 1320, "6": 1500}   # the inherited retry's back-off posture

# FaceAligner.step: a 'fwd' pulse while contact_x_m is below 0.196 or above 0.210; the pulse aims at 0.203.
BAND_M = (0.196, 0.210)
STANDOFF_TARGETS_M = (0.197, 0.200, 0.203, 0.206, 0.209)   # 3 mm apart, 1 mm inside the aligner's band at both ends
PREFERRED_M = 0.200                # retries take the targets in the order of their nearness to this
MIN_CHANGE_M, MAX_CHANGE_M = 0.003, 0.010   # a retry's target is at least MIN from the stand, and within MAX where it can be
TOLERANCE_M = 0.002                # the nudge stops this close to its target (under MIN_CHANGE_M: it always moves)
MAX_PULSES, MAX_TICKS, BAD_BATCHES = 6, 80, 3
WHEEL, REST_TICKS, BATCH = 0.35, 2, 3   # the aligner's wheel command, its --align-fast rest ticks, its pictures per read
PULSE_S = (0.03, 0.15)             # pulse length limits (the aligner's 'fwd' pulse is 0.05-0.15 s; a few mm needs shorter)
MOVE_M_S = 0.014 / 0.1             # Policy.drive's calibration: one 0.1 s pulse moves the base about 14 mm
DEAD_M = 0.002                     # a pulse that changes the range by less than this lengthens the next one
CX_CENTRE = 286.9                  # FaceAligner.step's image-centre column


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


def standoff_target(attempt, measured_m):
    """The contact_x_m this attempt's stand aims at, or None for an attempt that keeps the aligner's stand.

    measured_m is the own-camera range after the aligner stopped. The candidates are the STANDOFF_TARGETS_M at least
    MIN_CHANGE_M from measured_m. Those within MAX_CHANGE_M come first, nearest to PREFERRED_M first (ties: the larger,
    where the data is thicker); a candidate farther than that (only for a stand near either end of the band) comes
    after them. Attempt 2 takes the first, attempt 3 the second, attempt 4 the third. The targets are 3 mm
    apart, so at most two are under 3 mm away from any one stand and attempts 2-4 always get a target, no two the same.
    """
    candidates = sorted((t for t in STANDOFF_TARGETS_M if abs(t - measured_m) >= MIN_CHANGE_M - 1e-9),
                        key=lambda t: (abs(t - measured_m) > MAX_CHANGE_M + 1e-9, abs(t - PREFERRED_M), -t))
    index = attempt - 2
    return candidates[index] if 0 <= index < len(candidates) else None


class AnnotatedRecord:
    """A stand-in for the world's Record. annotate(name, **fields) adds those fields to the next event(name), once.

    motors.MovePolicy uses it so that the frozen Policy.grasp's attempt_start event carries the retry's offset without
    editing Policy.grasp. Everything else (now, out, seq, observe, ...) is the real record's.
    """

    def __init__(self, record):
        self._record, self._notes = record, {}

    def annotate(self, name, **fields):
        self._notes[name] = fields

    def event(self, name, **fields):
        return self._record.event(name, **{**self._notes.pop(name, {}), **fields})

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._record, name)


class StandoffNudge:
    """Wraps a SurveyApproach (approach_survey_v1): after the aligner accepts the stand, move the range to this
    attempt's target and only then report arrived.

    Policy.approach drives the wrapped object tick by tick (step, arrived, alignment_trace, ...): everything but step and
    arrived is the wrapped object's own. The rows the nudge issues go through the same history.issue as the aligner's,
    so the grasp model sees them as more range pulses of the approach. Attempt 1 and an approach that did not end
    aligned pass straight through. The nudge never raises: an estimate that fails ends it, and the stand stays where the
    aligner left it.

    What happened is annotated onto the next attempt_start event as `retry_standoff`: attempt, applied, stop (first_attempt,
    not_aligned, reached, crossed, pulse_budget, no_target, no_estimate, estimate_error, tick_budget), and for an attempt that took a
    measurement before_m, target_m, offset_mm (target minus before), after_m, in_band (after_m inside the aligner's band),
    pulses, cx_error_px, yaw_deg. For a retry, approach_end's alignment_measurement is the aligner's, before the nudge;
    the stand the grasp starts from is after_m.
    """

    def __init__(self, inner, attempt, kind, record=None, estimate=None):
        self.inner, self.attempt, self.kind, self.record = inner, attempt, kind, record
        self._estimate = estimate
        self.state, self.posture = "inner", None
        self.rest, self.samples, self.previous, self.bad = 0, [], None, 0
        self.ticks, self.pulses, self.last, self.speed = 0, [], None, MOVE_M_S
        self.start = self.target = self.cx = self.yaw = self.x = self.error = None
        self.result = {}
        self._set(None, "pending")

    def __getattr__(self, name):
        if name == "inner" or (name.startswith("__") and name.endswith("__")):
            raise AttributeError(name)
        return getattr(self.inner, name)   # including the wrapped approach's own _select, _tracks, ...

    @property
    def arrived(self):
        return self.state == "done"

    def _set(self, state, stop):
        """Record the outcome so far (the default until a nudge ends) and hand it to the record."""
        if state:
            self.state = state
        self.result = {"attempt": self.attempt, "applied": bool(self.pulses), "stop": stop}
        if self.start is not None:
            self.result.update(before_m=self.start, target_m=self.target,
                               offset_mm=(self.target - self.start) * 1000, after_m=self.x,
                               in_band=BAND_M[0] <= self.x <= BAND_M[1], pulses=len(self.pulses),
                               cx_error_px=self.cx, yaw_deg=self.yaw)
        if self.error:
            self.result["error"] = self.error
        if self.record is not None:
            self.record.annotate("attempt_start", retry_standoff=dict(self.result))

    def _skip_reason(self):
        inner = self.inner
        if self.attempt < 2:
            return "first_attempt"
        if inner.index is None or inner.box_not_seen or not (inner.align_reason or "").startswith("aligned_"):
            return "not_aligned"
        return "no_posture" if self.posture is None else None

    def _row(self, now, wheels=0., duration=0.):
        return self.inner.c.command({"t": now, "wheels": [wheels] * 4, "duration_s": [duration] * 4,
                                     "pwm": {str(k): v for k, v in self.posture.items()}})

    def step(self, jpeg, now):
        if self.state == "done":
            return None
        if self.state == "nudge":
            return self._nudge(jpeg, now)
        row = self.inner.step(jpeg, now)
        if row is not None:
            self.posture = {int(k): int(v) for k, v in row["pwm"].items()}
        if self.inner.arrived:
            skip = self._skip_reason()
            if skip:
                self._set("done", skip)
            else:
                self.state, self.rest = "nudge", REST_TICKS
        return row

    def _read(self, jpeg):
        estimate = self._estimate if self._estimate is not None else self.inner.align_mod.estimate
        try:
            return estimate(jpeg, self.kind, self.posture, self.previous)
        except Exception as exc:   # an optional perturbation must not end the episode
            self.error = f"{type(exc).__name__}: {exc}"
            return None

    def _nudge(self, jpeg, now):
        self.ticks += 1
        if self.ticks > MAX_TICKS:
            self._set("done", "tick_budget")
            return self._row(now)
        if self.rest:
            self.rest -= 1
            return self._row(now)
        read = self._read(jpeg)
        if read is None:
            self._set("done", "estimate_error")
            return self._row(now)
        self.samples.append(read)
        if read["valid"]:
            self.previous = [read["cx"], read["cy"]]
        if len(self.samples) < BATCH:
            return self._row(now)
        valid, self.samples = [v for v in self.samples if v["valid"]], []
        if len(valid) < 2:
            self.bad += 1
            if self.bad >= BAD_BATCHES:
                self._set("done", "no_estimate")
            return self._row(now)
        self.x = float(median(v["contact_x_m"] for v in valid))
        self.cx = float(median(v["cx"] for v in valid)) - CX_CENTRE
        self.yaw = math.degrees(float(median(v["yaw_rad"] for v in valid)))
        if self.start is None:
            self.start = self.x
            self.target = standoff_target(self.attempt, self.x)
            if self.target is None:
                self._set("done", "no_target")
                return self._row(now)
        error = self.x - self.target   # above 0: too far from the box, a forward pulse
        dead = False
        if self.last is not None:
            sign, before, seconds = self.last
            moved = (before - self.x) * sign   # a forward pulse shortens the range
            dead = moved < DEAD_M
            if not dead:
                self.speed = min(max(moved / seconds, MOVE_M_S / 4), MOVE_M_S * 4)   # what this base really does per second
        in_band = BAND_M[0] <= self.x <= BAND_M[1]
        if abs(error) <= TOLERANCE_M and in_band:
            self._set("done", "reached")
        elif self.last is not None and self.last[0] * error < 0 and in_band:
            self._set("done", "crossed")   # the last pulse carried the range across the target, and it is still in the band
        elif len(self.pulses) >= MAX_PULSES:
            self._set("done", "pulse_budget")
        else:
            sign = 1.0 if error > 0 else -1.0
            seconds = min(max(abs(error) / self.speed, PULSE_S[0]), PULSE_S[1])
            if dead:   # the aligner's rule for a pulse that changed nothing: the next one is 25 ms longer
                seconds = min(PULSE_S[1], self.last[2] + 0.025)
            self.last = (sign, self.x, seconds)
            self.pulses.append({"sign": sign, "duration_s": seconds, "from_m": self.x})
            self.rest = REST_TICKS
            self._set(None, "running")
            return self._row(now, WHEEL * sign, seconds)
        return self._row(now)
