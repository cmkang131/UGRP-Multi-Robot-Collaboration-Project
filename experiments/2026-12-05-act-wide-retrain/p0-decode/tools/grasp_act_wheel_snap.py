"""Opt-in wheel decode rule for the ACT output rows (default OFF everywhere; nothing changes unless a caller passes the mode).

Why: harness.grasp_act_contract.decode_action clamps every nonzero wheel output into [.31, .40]. The simulator (and the real
executor, real_robot/calibration.board_speed) treat wheel magnitudes <= .32 as "no motion" (sim_pulse_reference.jsonl,
configs/real_robot/ugrp1.json sim_no_motion_max = .32). The teacher always sends exactly .35 x .04 s. So a student output
that lands in [.155, .32] is decoded to .31 and is inert although the model asked for a move.

Mode 'snap35_v1' (the only mode), applied to the dict returned by decode_action, per wheel entry:
    decode_action wheel == 0          -> 0           (|raw| < .155, or duration < .001 s, or done)   unchanged
    decode_action wheel != 0          -> copysign(.35, wheel)                                          sign kept
Durations, PWM targets, done flag and done score are never touched. So in terms of the raw model output w and predicted
duration d (decode: dt = clip(d * .15, 0, .15)):
    |w| <  .155                       -> 0 (as before)
    |w| >= .155 and dt >= .001 s      -> copysign(.35, w) for dt seconds   (before: copysign(clip(|w|, .31, .40), w))
This module is pure Python (math only) so the simulator runner and the real-robot executor share the identical rule through
harness.grasp_act_policy.ChunkExecutor(wheel_snap='snap35_v1')."""
import math

MODES = ('snap35_v1',)
SNAP_MAGNITUDE = .35


def validate(mode):
    if mode is not None and mode not in MODES:
        raise ValueError(f'unknown wheel_snap mode {mode!r}; expected None or one of {MODES}')
    return mode


def snap_decoded(decoded, mode):
    """decoded: the dict decode_action returns. Returns it unchanged for mode None, else a copy with snapped wheels."""
    if validate(mode) is None:
        return decoded
    out = dict(decoded)
    out['wheels'] = [0. if w == 0. else math.copysign(SNAP_MAGNITUDE, w) for w in decoded['wheels']]
    return out


def describe(mode):
    if validate(mode) is None:
        return {'mode': None}
    return {'mode': mode, 'snap_magnitude': SNAP_MAGNITUDE,
            'rule': 'after decode_action: every nonzero wheel entry -> copysign(.35, wheel); zeros, durations, pwm, done untouched',
            'raw_output_map': {'|w| < .155': 0., '|w| >= .155 and dt >= .001 s': '+-.35 for dt = clip(d * .15, 0, .15) s'}}
