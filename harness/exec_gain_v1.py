"""exec_gain_v1: sim-side perturbation of the EXECUTED wheel pulses. Evaluation side only, DEFAULT OFF.

The robot's issued commands (what it logs and what ACT/the code see as their own history) are not changed.
Only how long each wheel is driven in the simulator is scaled, to test a controller against the real
robot's measured gain differences (runs/ugrp1-act-wide-retrain/RECORD.md FA-7: real min forward step +40 %,
rotation 2-3 x, left/right wheel mismatch of about 5 %).

Spec string `fwd=0.7,strafe=0.7,rot=2.5,leak=0.05,lat=0.14,carry=1` (missing keys: gains 1, leak 0, lat 0, carry 0):
  wheel vector w (patterns used by the code: forward [1,1,1,1], strafe [-1,1,1,-1], turn [-1,1,-1,1])
  is split into f=(w0+w1+w2+w3)/4, s=(-w0+w1+w2-w3)/4, r=(-w0+w1-w2+w3)/4.
  duration scale of the command = (|f|*fwd + |s|*strafe + |r|*rot) / (|f|+|s|+|r|)   (exact for single-axis
  commands, a weighted mean for mixed rows; mixed ACT rows are therefore only approximately perturbed).
  leak: each wheel's duration is further multiplied by (1+m_i) with m = [-leak,+leak,-leak,+leak]
  (left/right mismatch; turns a forward pulse into a small yaw drift).
  lat: a lateral leak per forward pulse. Each wheel's duration is further multiplied by (1+m_i) with
  m = [-lat,+lat,+lat,-lat] (the strafe pattern): a pure forward pulse then also moves sideways by about lat x its
  forward travel (lat=0.14: the real robot's measured lateral leak, FA-7); lat < 0 leaks to the other side.
  carry: 1 lets a scaled pulse that is longer than the 0.1 s command tick keep running through the following all-zero (rest)
  rows (class PulseCarry). Without it the simulator loop ends every pulse at the next tick, so executed durations above 0.1 s
  do nothing (measured in RECORD.md P5-3). A new non-zero row still replaces a running pulse.
Durations may exceed the 0.15 s contract limit after scaling; the contract applies to the issued row only.
"""
import math

KEYS = ('fwd', 'strafe', 'rot', 'leak', 'lat', 'carry')


def parse(text):
    gains = {'fwd': 1., 'strafe': 1., 'rot': 1., 'leak': 0., 'lat': 0., 'carry': 0.}
    for part in [p for p in str(text).split(',') if p.strip()]:
        key, _, value = part.partition('=')
        key = key.strip()
        if key not in KEYS:
            raise ValueError('unknown exec gain key %r (allowed %s)' % (key, ', '.join(KEYS)))
        gains[key] = float(value)
        if (not math.isfinite(gains[key]) or (key in ('fwd', 'strafe', 'rot') and gains[key] <= 0) or abs(gains['leak']) >= 0.5
                or abs(gains['lat']) >= 0.5 or gains['carry'] not in (0., 1.)):
            raise ValueError('bad exec gain value for %s' % key)
    return gains


def scale_durations(wheels, durations, gains):
    w = [float(x) for x in wheels]
    f = (w[0] + w[1] + w[2] + w[3]) / 4.
    s = (-w[0] + w[1] + w[2] - w[3]) / 4.
    r = (-w[0] + w[1] - w[2] + w[3]) / 4.
    total = abs(f) + abs(s) + abs(r)
    mix = 1. if total == 0 else (abs(f) * gains['fwd'] + abs(s) * gains['strafe'] + abs(r) * gains['rot']) / total
    k, l = gains['leak'], gains['lat']
    m = (-k - l, k + l, -k + l, k - l)
    return [float(d) * mix * (1. + m[i]) if d > 0 else 0. for i, d in enumerate(durations)]


class PulseCarry:
    """Evaluation side, only used with carry=1. The simulator loop applies a row's wheels until min(pulse end, next tick); a scaled pulse
    that is longer than one tick would be cut by the next (rest) row. resolve() returns the (wheels, absolute deadlines) to use for this
    tick: the still-running pulse if the new row is a rest row, else the new row's own."""

    def __init__(self):
        self.wheels = None
        self.deadlines = None

    def resolve(self, wheels, deadlines, until):
        if self.wheels is not None and not any(wheels):
            w, d = self.wheels, self.deadlines
        else:
            w, d = list(wheels), list(deadlines)
        running = any(wi and di > until + 1e-9 for wi, di in zip(w, d))
        self.wheels, self.deadlines = (list(w), list(d)) if running else (None, None)
        return w, d
