"""Robot-side part of the evaluated solo pick, as one object: (own JPEG, own clock) -> command row.

Copied branch by branch from solo_pipeline/scripts/run_grasp_act_student.py with the options of
the evaluated solo runs: approach_survey_v1 on, grasp_transition_rule on, release_code_v1 optional;
gaze, approach_code_v1 and carry_test_v1 off. Everything that reads the simulator (scoring, contact
forces, the evaluation-side box matching) is left out, so the same object can drive the simulator
and the real robot (scripts/real_skill_test.py).

One change, needed outside the simulator: which observed box to pick. The simulator runner matches
the designated box against the true scene (evaluation side). Here `select` is a rule over the
robot's own observed list only (default: the nearest entry of the wanted colour), and the sim
test uses the same rule, so both sides pick the same way.
"""
from __future__ import annotations

import base64
import importlib.util
import json
import math
import os
import selectors
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INITIAL_PWM = {'1': 2000, '3': 740, '4': 2320, '5': 1320, '6': 1500}   # runner: fixed far posture before the survey
ACT_HANDOVER_PWM = {'1': 2000, '3': 500, '4': 2500, '5': 1320, '6': 1500}  # sim ACT start posture (near look-down)
ACT_EFFECTIVE_WHEEL_THRESHOLD = 0.32
HANDOVER_HOLD_TICKS = 16   # same length as the --act-only prewarm (16 ticks = 1.6 s)
ACT_GRIPPER_OPEN_PWM = 1850
TARGET_VISIBLE_MIN_CC_PX = 40


def _target_visible(jpeg: bytes, kind: str) -> bool:
    """Fast 320x240 seg5_v1 check: True iff target class has a connected component >= 40 px."""
    import cv2
    import numpy as np
    from harness.seg_frontend_v1 import segment

    arr = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if arr is None:
        return False
    rgb = cv2.cvtColor(arr, cv2.COLOR_BGR2RGB)
    rgb320 = cv2.resize(rgb, (320, 240), interpolation=cv2.INTER_AREA)
    seg = segment(np.ascontiguousarray(rgb320.transpose(2, 0, 1)), kind).transpose(1, 2, 0)
    mask = ((seg[:, :, 0] == 255) & (seg[:, :, 1] == 0) & (seg[:, :, 2] == 0)).astype(np.uint8)
    n_cc, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    for i in range(1, n_cc):
        if int(stats[i, cv2.CC_STAT_AREA]) >= TARGET_VISIBLE_MIN_CC_PX:
            return True
    return False


def _target_cx(jpeg: bytes, kind: str):
    """Centroid column (640 px scale) of the largest target-class component of the 320x240 seg5_v1 mask, or None."""
    import cv2
    import numpy as np
    from harness.seg_frontend_v1 import segment

    arr = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    if arr is None:
        return None
    rgb = cv2.cvtColor(arr, cv2.COLOR_BGR2RGB)
    rgb320 = cv2.resize(rgb, (320, 240), interpolation=cv2.INTER_AREA)
    seg = segment(np.ascontiguousarray(rgb320.transpose(2, 0, 1)), kind).transpose(1, 2, 0)
    mask = ((seg[:, :, 0] == 255) & (seg[:, :, 1] == 0) & (seg[:, :, 2] == 0)).astype(np.uint8)
    n_cc, _, stats, cents = cv2.connectedComponentsWithStats(mask, 8)
    best = None
    for i in range(1, n_cc):
        a = int(stats[i, cv2.CC_STAT_AREA])
        if a >= TARGET_VISIBLE_MIN_CC_PX and (best is None or a > best[0]):
            best = (a, float(cents[i][0]) * 2.0)
    return None if best is None else best[1]


def _lateral_sign(wheels) -> int:
    """+1 / -1 for a strafe pattern (w0 and w3 one sign, w1 and w2 the other), 0 otherwise."""
    t = ACT_EFFECTIVE_WHEEL_THRESHOLD
    w0, w1, w2, w3 = (float(w) for w in wheels)
    if min(abs(w0), abs(w1), abs(w2), abs(w3)) <= t:
        return 0
    if w0 * w3 > 0 and w1 * w2 > 0 and w0 * w1 < 0:
        return 1 if w0 > 0 else -1
    return 0


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def nearest_of_kind(kind):
    """Pick rule over the robot's own observed list: the nearest entry of `kind`, or None."""
    def select(entries):
        own = [(math.hypot(e['x'], e['y']), i) for i, e in enumerate(entries) if e.get('kind') == kind]
        return min(own)[1] if own else None
    return select


class Worker:
    """ACT in its own process (scripts/grasp_act_student_worker.py), as the runner does."""

    def __init__(self, actor_python, model, threads=1, timeout_s=120.):
        self.p = subprocess.Popen([actor_python, '-m', 'scripts.grasp_act_student_worker', '--model', str(model),
                                   '--threads', str(threads)], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True, bufsize=1)
        self.timeout_s = timeout_s
        if self._read() != {'ready': True}:
            raise RuntimeError('student worker did not load')
        self.latencies = []

    def _read(self):
        with selectors.DefaultSelector() as sel:
            sel.register(self.p.stdout, selectors.EVENT_READ)
            if not sel.select(self.timeout_s):
                raise TimeoutError('student inference timeout')
        line = self.p.stdout.readline()
        if not line:
            raise RuntimeError('student worker exited')
        return json.loads(line)

    def predict(self, observation, jpegs):
        t = time.monotonic()
        self.p.stdin.write(json.dumps({'observation': observation, 'jpegs': [base64.b64encode(x).decode() for x in jpegs]},
                                      allow_nan=False) + '\n')
        self.p.stdin.flush()
        out = self._read()
        self.latencies.append(time.monotonic() - t)
        if set(out) != {'chunk'}:
            raise ValueError('student response whitelist mismatch')
        return out['chunk']

    def close(self):
        if self.p.poll() is None:
            self.p.kill()
            self.p.wait()


class PickBrain:
    def __init__(self, predict, *, kind, role='west', with_release=False, act_only=False, select=None, log=None,
                 align_only=None):
        from harness import grasp_act_contract as c
        from harness.grasp_act_policy import ChunkExecutor
        from harness.grasp_act_rollout import OwnHistory, SoloSequence, GraspTransitionRule
        self.c, self.GraspTransitionRule, self._OwnHistory = c, GraspTransitionRule, OwnHistory
        self.kind, self.role, self.log = kind, role, log
        self.act_only = bool(act_only)
        surv = _load('approach_survey_v1', ROOT / 'solo_pipeline' / 'harness' / 'approach_survey_v1.py')
        self.select_rule = select or nearest_of_kind(kind)
        self.selected = {}
        def _select(entries):
            i = self.select_rule(entries)
            self.selected = {'entries': entries, 'selected_index': i}
            return i
        if align_only:
            # Opt-in (default off): near-range code alignment from the own RGB instead of survey/approach
            # (harness/approach_align_only_v1.py; the same class the simulator runner uses with --align-only-v1).
            if self.act_only or align_only not in ('far', 'look_down'):
                raise ValueError('align_only is far|look_down and excludes act_only')
            ao = _load('approach_align_only_v1', ROOT / 'harness' / 'approach_align_only_v1.py')
            self.approach = ao.AlignOnlyApproach(c, kind, handover=align_only, strict=True,
                                                 survey_dir=ROOT / 'solo_pipeline' / 'harness')
        else:
            self.approach = surv.SurveyApproach(c, _select)
        self.D_STOP_M = self.approach.D_STOP_M
        if self.act_only:
            self.approach.arrived = True
            self.approach.reason = 'act_only'
            self.approach.stage = 'act_only'
        self.executor = ChunkExecutor(predict, n_action_steps=c.CHUNK, temporal_ensemble_coeff=None)
        self.sequence = SoloSequence(with_release, grasp_rule=False)
        self.release_on, self.release_mod, self.release_code = with_release, None, None
        self._finish_on_lift = not with_release and os.environ.get('UGRP_GRASP_STOP_AFTER_LIFT') == '1'
        if with_release:
            self.release_mod = _load('release_code_v1', ROOT / 'solo_pipeline' / 'harness' / 'release_code_v1.py')
        self.issued_hist, self.hold_pwm = [], None
        self.rule_state = {'wanted': True, 'armed_at_handover': False, 'note': 'pending handover'}
        self.previous = None
        self.history = None
        self.finished = False
        self.ignored_done = 0
        self.abort_reason = None
        self._act_lost_ticks = 0
        self._act_drive_ticks = 0
        self._act_lat_sign = 0
        self._act_lat_run = 0
        self._act_cx0 = None
        self._act_wheel_ticks = 0
        # Opt-in (env UGRP_HANDOVER_PREWARM=1, default off): after a successful approach, hold still at
        # ACT_HANDOVER_PWM for HANDOVER_HOLD_TICKS, then restart ACT's own history exactly as --act-only does.
        # Basis (real ugrp1, 2026-12-04): --act-only (prewarmed, still history) grasped 1/1; the integrated
        # e2e-10 handed over at nearly the same image position (cx 293/cy 247 vs 294/236) but ACT's first
        # rows drove forward (wheels 0.31) right after the approach's last forward pulses and lost the cube.
        self._handover_hold = 0
        self._prewarm_pending = False

    def start(self):
        """The fixed initial posture. The caller applies it, waits 1 s (as the runner does), then calls begin()."""
        return dict(ACT_HANDOVER_PWM if self.act_only else INITIAL_PWM)

    def begin(self, now):
        init_pwm = dict(ACT_HANDOVER_PWM if self.act_only else INITIAL_PWM)
        t0 = round(now - 1.6, 4) if self.act_only else now
        self.previous = {'t': t0, 'wheels': [0.] * 4, 'duration_s': [0.] * 4, 'pwm': init_pwm}
        self.history = self._OwnHistory('r1', 'skill-test', self.previous)
        self._act_only_warmed = not self.act_only

    @property
    def stage(self):
        if not self.approach.arrived:
            return 'approach:' + str(self.approach.stage)
        return self.sequence.skill

    def _zero_hold(self, now):
        return self.c.command({'t': now, 'wheels': [0.0] * 4, 'duration_s': [0.0] * 4,
                               'pwm': dict(self.previous['pwm'])})

    def step(self, jpeg, now):
        """One 0.1 s tick. Returns (command row, source) or None once the sequence has finished."""
        c, seq, approach = self.c, self.sequence, self.approach
        if (self.act_only or self._prewarm_pending) and not self._act_only_warmed:
            # Populate settled handover history (16 ticks at ACT_HANDOVER_PWM + realistic approach elapsed time)
            # so ACT sees the same temporal/clock distribution as after real approach/align handover.
            for k in range(16):
                tk = round(now - 1.6 + 0.1 * k, 4)
                self.history.observe(tk, jpeg, skill=seq.skill, object_kind=self.kind, role=self.role,
                                     destination_zone='pickup_site' if seq.skill == 'release' else 'none')
                self.history.issue({'t': tk, 'wheels': [0.0] * 4, 'duration_s': [0.0] * 4,
                                    'pwm': dict(ACT_HANDOVER_PWM)})
            clock = c.IssuedClock()
            clock.skill = (seq.skill, self.kind, self.role, 'none')
            clock.started = now - 15.0
            self.history.clock = clock
            self.rule_state['act_clock'] = {'rebased_at_s': now, 'approach_s': 15.0}
            self._act_only_warmed = True
            self._prewarm_pending = False
        obs, jpegs, _rel = self.history.observe(now, jpeg, skill=seq.skill, object_kind=self.kind, role=self.role,
                                                destination_zone='pickup_site' if seq.skill == 'release' else 'none')
        c.validate_observation(obs)
        code = approach.step(jpeg, now) if not approach.arrived else None
        # Opt-in real-robot safety: never enter ACT blindly after a failed approach/align.
        # An approach oscillation (watchdog) always aborts: handing a hunting robot to ACT is never right.
        if (code is None and approach.arrived and seq.skill == 'grasp'
                and (os.environ.get('UGRP_ABORT_ON_APPROACH_FAIL') == '1'
                     or approach.reason == 'approach_oscillation')):
            ok_reasons = ('arrived', 'settled', 'act_only')
            align_aborted = approach.align_reason in ('lost_target_abort',)
            if (getattr(approach, 'far_handover', False)
                    and approach.align_reason is not None
                    and not str(approach.align_reason).startswith('aligned_')):
                align_aborted = True
            if approach.reason not in ok_reasons or align_aborted:
                why = approach.align_reason if align_aborted else approach.reason
                self.abort_reason = f'approach_failed:{why}'
                value = self._zero_hold(now)
                self.previous = value
                self.finished = True
                if self.log is not None:
                    self.log({'t': now, 'stage': self.stage, 'source': 'abort', 'command': value,
                              'done_requested': True, 'abort_reason': self.abort_reason})
                return value, 'abort'
        if approach.arrived and 'act_clock' not in self.rule_state:
            clock = c.IssuedClock()
            clock.skill = (seq.skill, self.kind, self.role, 'none')
            clock.started = now + c.PERIOD_S - approach.approach_seconds()
            self.history.clock = clock
            self.rule_state['act_clock'] = {'rebased_at_s': now, 'approach_s': approach.approach_seconds()}
        reset_history = False
        if (code is None and approach.arrived and seq.skill == 'grasp' and not self.act_only
                and getattr(approach, 'handover', None) != 'far'
                and os.environ.get('UGRP_HANDOVER_PREWARM') == '1'
                and approach.reason in ('arrived', 'settled') and self._handover_hold < HANDOVER_HOLD_TICKS):
            self._handover_hold += 1
            code = c.command({'t': now, 'wheels': [0.0] * 4, 'duration_s': [0.0] * 4, 'pwm': dict(ACT_HANDOVER_PWM)})
            reset_history = self._handover_hold == HANDOVER_HOLD_TICKS
        if code is not None:
            value, done, source = code, False, 'code'
        elif self.release_on and seq.skill == 'release':
            if self.release_code is None:
                self.release_code = self.release_mod.ReleaseCodeV1(c, self.previous['pwm'])
            value, done = self.release_code.step(now)
            source = 'release_code'
        elif self.release_on and seq.skill == 'grasp' and seq.rule is not None and seq.rule.fired:
            if self.hold_pwm is None:
                self.hold_pwm = self.hold()
            value = c.command({'t': now, 'wheels': [0.0] * 4, 'duration_s': [0.0] * 4, 'pwm': dict(self.hold_pwm)})
            done, source = False, 'release_hold'
        else:
            value, done = self.executor.step(obs, jpegs)
            source = 'act'
            # Opt-in real-robot ACT safety guards: stop on lost target (while gripper open) or excessive drive.
            lost_limit = int(os.environ.get('UGRP_LOST_STOP_TICKS') or 0)
            drive_limit = int(os.environ.get('UGRP_ACT_MAX_DRIVE_TICKS') or 0)
            driving = any(abs(w) > ACT_EFFECTIVE_WHEEL_THRESHOLD for w in value['wheels'])
            if drive_limit > 0 and driving:
                self._act_drive_ticks += 1
                if self._act_drive_ticks > drive_limit:
                    self.abort_reason = 'act_drive_limit'
            # Opt-in: the same strafe direction more than N ticks in a row, or the cube sliding more than M px sideways
            # from where ACT took over while the wheels were driving, means ACT is driving away from the cube.
            lat_limit = int(os.environ.get('UGRP_ACT_MAX_LATERAL_RUN') or 0)
            shift_limit = float(os.environ.get('UGRP_ACT_MAX_CUBE_SHIFT_PX') or 0.0)
            lat = _lateral_sign(value['wheels'])
            self._act_lat_run = (self._act_lat_run + 1) if (lat and lat == self._act_lat_sign) else (1 if lat else 0)
            self._act_lat_sign = lat
            if driving:
                self._act_wheel_ticks += 1
            if self.abort_reason is None and lat_limit > 0 and self._act_lat_run > lat_limit:
                self.abort_reason = 'act_lateral_run'
            if self.abort_reason is None and shift_limit > 0:
                cx = _target_cx(jpeg, self.kind)
                if cx is not None:
                    if self._act_cx0 is None:
                        self._act_cx0 = cx
                    elif self._act_wheel_ticks >= 2 and abs(cx - self._act_cx0) > shift_limit:
                        self.abort_reason = 'act_cube_shift'
            if self.abort_reason is None and lost_limit > 0:
                gripper_open = int(value['pwm']['1']) >= ACT_GRIPPER_OPEN_PWM
                # During stationary arm reach-down (s3 raises from 500 -> ~680, tilting the wrist camera up
                # off the cube while wheels stay 0), temporary disappearance is expected occlusion, not runaway.
                stationary_reach = (
                    not driving
                    and (
                        int(value['pwm']['3']) > 560
                        or int(value['pwm']['4']) < 2440
                        or int(value['pwm']['5']) > 1360
                    )
                )
                if gripper_open and not stationary_reach and not _target_visible(jpeg, self.kind):
                    self._act_lost_ticks += 1
                    if self._act_lost_ticks >= lost_limit:
                        self.abort_reason = 'act_lost_target'
                else:
                    self._act_lost_ticks = 0
            if self.abort_reason is not None:
                value = self._zero_hold(now)
                self.previous = value
                self.finished = True
                if self.log is not None:
                    self.log({'t': now, 'stage': self.stage, 'source': 'abort', 'command': value,
                              'done_requested': True, 'abort_reason': self.abort_reason})
                return value, 'abort'
        # kept also without release: hold() gives the posture that a following carry holds
        self.issued_hist.append({s: int(value['pwm'][s]) for s in ('1', '3', '4', '5', '6')})
        self.issued_hist = self.issued_hist[-45:]
        self.history.issue(value)
        self.previous = value
        if reset_history:
            # Same start as begin() for --act-only: fresh own history at the handover posture, prewarmed next tick.
            self.previous = {'t': round(now - 1.6, 4), 'wheels': [0.] * 4, 'duration_s': [0.] * 4,
                             'pwm': dict(ACT_HANDOVER_PWM)}
            self.history = self._OwnHistory('r1', 'skill-test', self.previous)
            self.previous = value
            self._act_only_warmed = False
            self._prewarm_pending = True
        if self.rule_state['wanted'] and seq.rule is None and approach.arrived:
            d_drive = approach.trace[-1]['d_est_m'] if approach.trace else None
            near_stop = d_drive is not None and abs(d_drive - self.D_STOP_M) <= 0.10
            if approach.reason in ('arrived', 'settled', 'act_only') or (approach.reason == 'handover_near_no_blob' and near_stop):
                # On a solo pickup, 15 stationary end-pose commands settle the lift before stopping.
                seq.rule = self.GraspTransitionRule(hold_rows=15 if self._finish_on_lift else None)
                self.rule_state.update(armed_at_handover=True, note='armed: approach %s' % approach.reason)
            else:
                self.rule_state['note'] = 'off: approach %s' % approach.reason
            self.rule_state['wanted'] = False
        if done and seq.skill == 'grasp' and seq.rule is not None:
            self.ignored_done += 1
            done = False
        if self.log is not None:
            self.log({'t': now, 'stage': self.stage, 'source': source, 'command': value, 'done_requested': done})
        if seq.update(now, done, issued=value):
            self.finished = True
        return value, source

    def hold(self):
        """The grasp posture: per servo the median of the last 45 issued rows (as the runner's release_hold)."""
        out = {}
        for s in ('1', '3', '4', '5', '6'):
            vals = sorted(r[s] for r in self.issued_hist) or [self.previous['pwm'][s]]
            m = len(vals)
            out[s] = int(round(vals[m // 2] if m % 2 else 0.5 * (vals[m // 2 - 1] + vals[m // 2])))
        return out

    def record(self):
        return {'approach': self.approach.record(), 'selected': self.selected, 'rule': self.rule_state,
                'learned_done_ignored_rows': self.ignored_done, 'skill': self.sequence.skill,
                'done_times': self.sequence.done_times, 'finished': self.finished,
                'abort_reason': self.abort_reason,
                'act_only': self.act_only,
                'act_drive_ticks': self._act_drive_ticks,
                'release': self.release_code.record() if self.release_code is not None else None}
