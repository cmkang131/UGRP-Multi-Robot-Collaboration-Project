"""approach_survey_v1: look around, approach, then square up to the box. Own RGB and own commands only.

Drop-in for the runner's approach slot (same step/arrived/reason/trace/record surface as
approach_servo_v1.ApproachServo), DEFAULT OFF. It replaces the start hint that used to be derived
from the real box position:

  1. survey   : stationary base, 13 camera pan poses by default. UGRP_SURVEY_LOOK_DOWN=1 adds
                mid and near tilted sweeps. Whole red/cyan blobs are projected to the floor with
                the settled commanded posture and merged into one observed list (survey_observe.Survey).
  2. select   : the task names one entry of that list by index. The index comes from the caller
                (in simulation the evaluator matches the designated box to an entry; later a
                planner picks from the list). Nothing but the integer reaches this module.
  3. approach : the pinned c7232b9 servo, started from the selected entry's bearing and range
                (survey_observe.Approach, variant "baseline").
  4. align    : read the box face tilt from the lower blob contour and orbit to the nearest face
                (face_align.FaceAligner). Skipped when the approach did not arrive.

Inputs are JPEG bytes, the caller's command clock and the integer index. No plan, seed, pose,
contact or simulator value is accepted. The component modules live in approach_survey_v1_parts/.
"""
import importlib.util
import math
import os
import sys
from pathlib import Path

PARTS = Path(__file__).resolve().parent / 'approach_survey_v1_parts'
FAR_POSTURE = {1: 2000, 3: 740, 4: 2320, 5: 1320, 6: 1500}
PAN_SEQUENCE = (1500, 1250, 1000, 750, 500, 1000, 1500, 1750, 2000, 2250, 2500, 2000, 1500)
MID_PAN_SEQUENCE = (1500, 1250, 1000, 1250, 1500, 1750, 2000, 1750, 1500)
NEAR_PAN_SEQUENCE = (1500, 1250, 1500, 1750, 1500)
INIT_TICKS = 10        # explicit fixed posture, then 1.0 s
POSE_SETTLE_TICKS = 5  # 0.5 s after each pan command
POSE_FRAMES = 3        # three own images per pan pose
RESTORE_TICKS = 7      # back to the far posture, 0.7 s
HANDOVER_FAR_TICKS = 10  # opt-in UGRP_SURVEY_FAR_HANDOVER=1 restore to FAR_POSTURE before ACT
ALIGN_LIMIT = 1600
RECHECK_DOWN_MAX_M = 0.27  # <=0.27 m centers cleanly in down (0.20) tilt; 0.27..RELOOK_DIST_M in mid (0.25)
RECHECK_PAN_DEADBAND_PWM = 15  # snap tiny (<~1.3 deg) bearings to 1500 to avoid unnecessary pan restore


def _load(name):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, str(PARTS / (name + '.py')))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class SurveyApproach:
    """Tick-driven: call step(jpeg, now) once per 0.1 s control tick until arrived is True."""

    def __init__(self, contract, select_index):
        if not callable(select_index):
            raise ValueError('select_index must be a callable taking the observed list')
        self.c = contract
        self._select = select_index
        _load('ground_projection')
        self.baseline = _load('approach_core')
        self.student = _load('survey_observe')
        self.align_mod = _load('face_align')
        self.D_STOP_M = self.baseline.D_STOP_M
        self.look_down = os.environ.get('UGRP_SURVEY_LOOK_DOWN') == '1'
        self.early_stop = os.environ.get('UGRP_SURVEY_EARLY_STOP') == '1'
        self.far_handover = os.environ.get('UGRP_SURVEY_FAR_HANDOVER') == '1'
        self.handover = 'far' if self.far_handover else 'near'
        sweeps = [('level', FAR_POSTURE, PAN_SEQUENCE)]
        if self.look_down:
            sweeps += [('mid', self.baseline.posture_for(.25), MID_PAN_SEQUENCE),
                       ('down', self.baseline.posture_for(.20), NEAR_PAN_SEQUENCE)]
        self._survey_poses = [(level, {**posture, 6: pan}) for level, posture, pans in sweeps for pan in pans]
        self.survey = self.student.Survey(
            self.baseline, tilt_postures=[posture for _, posture, _ in sweeps] if self.look_down else ())
        self.stage = 'init'
        self.arrived = False
        self.reason = None
        self.trace = []           # approach-stage rows (same shape the runner already reads)
        self.stage_log = []
        self.entries = None
        self.index = None
        self.servo = None
        self.aligner = None
        self.align_reason = None
        self.approach_reason = None
        self._issued = dict(FAR_POSTURE)
        self._count = 0
        self._pose = 0
        self._recheck = None
        self._ticks = {'init': 0, 'survey': 0, 'restore': 0, 'approach': 0, 'align': 0}

    @property
    def survey_level(self):
        return self._survey_poses[self._pose][0] if self.stage == 'survey' else None

    def _hold(self, now, posture):
        self._issued = {int(k): int(v) for k, v in posture.items()}
        return self.c.command({'t': now, 'wheels': [0.] * 4, 'duration_s': [0.] * 4,
                               'pwm': {str(s): int(self._issued[s]) for s in self.c.SERVOS}})

    def _track(self, value):
        self._issued = {int(k): int(v) for k, v in value['pwm'].items()}
        return value

    def _recheck_posture(self, target):
        """Aim recheck pan toward the target's observed bearing and pick the non-clipping tilt posture."""
        down_posture = self.baseline.posture_for(.20)
        mid_posture = self.baseline.posture_for(.25)
        down_fixed = {k: v for k, v in down_posture.items() if k != 6}
        mid_fixed = {k: v for k, v in mid_posture.items() if k != 6}
        seen = self.survey.observed_postures(target) if hasattr(self.survey, 'observed_postures') else []
        down_hits = sum(1 for p in seen if p == down_fixed)
        mid_hits = sum(1 for p in seen if p == mid_fixed)
        if target['distance_m'] <= RECHECK_DOWN_MAX_M or (down_hits > 0 and mid_hits == 0):
            base_posture = down_posture
            pan_lo, pan_hi = min(NEAR_PAN_SEQUENCE), max(NEAR_PAN_SEQUENCE)
        else:
            base_posture = mid_posture
            pan_lo, pan_hi = min(MID_PAN_SEQUENCE), max(MID_PAN_SEQUENCE)
        raw_pan = int(round(FAR_POSTURE[6] + target['bearing_rad'] * 2000.0 / math.pi))
        if abs(raw_pan - FAR_POSTURE[6]) <= RECHECK_PAN_DEADBAND_PWM:
            aim_pan = FAR_POSTURE[6]
        else:
            aim_pan = max(pan_lo, min(pan_hi, raw_pan))
        return {**base_posture, 6: aim_pan}

    def _start_approach(self, now, entries, index, *, survey_pose=None):
        self.entries = entries
        self.index = index
        self.stage_log.append({'stage': 'select', 'result': 'selected', 'index': index,
                               'entries': len(entries)})
        if survey_pose is not None:
            level, posture = survey_pose
            self.stage_log[-1].update(result='selected_early', level=level,
                                      pan_pwm=posture[6], pan_pose=self._pose)
        self.servo = self.student.Approach(self.baseline, self.c, [dict(e) for e in entries], index)
        target = entries[index]
        if self.look_down and target['distance_m'] < self.baseline.RELOOK_DIST_M:
            posture = self._recheck_posture(target)
            self._recheck = self.student.Survey(self.baseline, tilt_postures=(posture,))
            self.stage, self._count = 'recheck', 0
            self._ticks['recheck'] = 0
            return self._hold(now, posture)
        if self.look_down and survey_pose is not None and survey_pose[1] != FAR_POSTURE:
            # Align the camera before handing the selected target to the moving base.
            self.stage, self._count = 'restore', 0
        else:
            self.stage = 'approach'
        return self._hold(now, FAR_POSTURE)

    def step(self, jpeg, now):
        if type(jpeg) is not bytes or type(now) not in (int, float):
            raise ValueError('step accepts only JPEG bytes and the command clock')
        if self.arrived:
            return None
        self._ticks[self.stage] += 1
        if self.stage == 'init':
            self._count += 1
            if self._count >= INIT_TICKS:
                self.stage, self._count, self._pose = 'survey', 0, 0
            return self._hold(now, FAR_POSTURE)
        if self.stage == 'survey':
            level, posture = self._survey_poses[self._pose]
            # Frames taken after the settle wait were captured under this pan command.
            if self._count >= POSE_SETTLE_TICKS:
                self.survey.observe(jpeg, dict(posture))
            self._count += 1
            if self._count >= POSE_SETTLE_TICKS + POSE_FRAMES:
                if self.early_stop and (self.look_down or posture[6] == 1500):
                    if self.look_down:
                        candidates = [entry for entry in self.survey.entries(recent_frames=POSE_FRAMES)
                                      if entry['observations'] == POSE_FRAMES]
                    else:
                        candidates = self.survey.entries()
                    index = self._select([dict(entry) for entry in candidates])
                    if type(index) is int and 0 <= index < len(candidates):
                        return self._start_approach(now, candidates, index, survey_pose=(level, posture))
                self._pose, self._count = self._pose + 1, 0
                if self._pose >= len(self._survey_poses):
                    self.stage = 'restore'
                    return self._hold(now, FAR_POSTURE)
                _, posture = self._survey_poses[self._pose]
            return self._hold(now, posture)
        if self.stage == 'restore':
            self._count += 1
            if self._count >= RESTORE_TICKS:
                if self.index is not None:
                    self.stage = 'approach'
                    return self._hold(now, FAR_POSTURE)
                self.entries = self.survey.entries()
                index = self._select([dict(e) for e in self.entries])
                if type(index) is not int or not 0 <= index < len(self.entries):
                    self.index, self.arrived, self.reason = None, True, 'not_found'
                    self.stage_log.append({'stage': 'select', 'result': 'not_found', 'entries': len(self.entries)})
                    return self._hold(now, FAR_POSTURE)
                return self._start_approach(now, self.entries, index)
            return self._hold(now, FAR_POSTURE)
        if self.stage == 'recheck':
            if self._count >= RESTORE_TICKS:
                self._recheck.observe(jpeg, dict(self._issued))
            self._count += 1
            if self._count >= RESTORE_TICKS + POSE_FRAMES:
                target = self.entries[self.index]
                confirmed = any(
                    item['kind'] == target['kind'] and item['observations'] >= POSE_FRAMES
                    and math.hypot(item['x'] - target['x'], item['y'] - target['y']) <= self.student.MERGE_RADIUS_M
                    for item in self._recheck.entries()
                )
                self.stage_log.append({'stage': 'recheck', 'confirmed': confirmed,
                                       'pwm': dict(self._issued), 'evidence': dict(self._recheck.evidence)})
                if confirmed:
                    if self._issued[6] != FAR_POSTURE[6]:
                        # Re-center pan to 1500 (wheels stopped) before handing off to ApproachServo.
                        self.stage, self._count = 'restore', 0
                        return self._hold(now, FAR_POSTURE)
                    self.stage = 'approach'
                else:
                    self.arrived, self.reason = True, 'near_target_not_reconfirmed'
                    self.approach_reason = self.reason
            return self._hold(now, self._issued)
        if self.stage == 'approach':
            value = self.servo.step(jpeg, now)
            self.trace = self.servo.trace
            if not self.servo.arrived and self.servo.reason is None:
                if value is None:
                    return self._hold(now, self._issued)
                return self._track(value)
            self.reason = self.servo.reason
            self.stage_log.append({'stage': 'approach', 'reason': self.reason, 'ticks': self._ticks['approach']})
            posture = {int(k): int(v) for k, v in (value['pwm'] if value is not None else
                                                   {str(k): v for k, v in self._issued.items()}).items()}
            self.approach_reason = self.reason
            # A near-range handover (box cut off or lost close to the stop point) also goes to the aligner,
            # which first brings the box back into view. Other endings (search exhausted, timeout) do not.
            skip_align_cfg = os.environ.get('UGRP_SKIP_FACE_ALIGN') == '1'
            if not skip_align_cfg and self.reason in ('arrived', 'settled', 'handover_near_clipped', 'handover_near_no_blob'):
                self.aligner = self.align_mod.FaceAligner(
                    self.baseline, self.c, [dict(e) for e in self.entries], self.index, posture)
                self.stage = 'align'
            else:
                if skip_align_cfg and self.reason in ('arrived', 'settled'):
                    self.align_reason = 'skipped_by_config'
                elif skip_align_cfg and self.reason in ('handover_near_clipped', 'handover_near_no_blob'):
                    self.align_reason = 'skipped_near_loss'
                self.arrived = True
            return self._hold(now, posture)
        if self.stage == 'align':
            value = self.aligner.step(jpeg, now)
            if self.aligner.done or self._ticks['align'] >= ALIGN_LIMIT:
                self.align_reason = self.aligner.reason or 'alignment_budget'
                if self.approach_reason.startswith('handover_near') and self.align_reason.startswith('aligned_'):
                    self.reason = 'arrived'  # recovered and squared up: same handover state as an arrival
                self.stage_log.append({'stage': 'align', 'reason': self.align_reason,
                                       'ticks': self._ticks['align'], 'pulses': len(self.aligner.pulses)})
                if self.far_handover and self.align_reason.startswith('aligned_'):
                    self.stage, self._count = 'handover_far', 0
                    self._ticks['handover_far'] = 0
                    return self._hold(now, FAR_POSTURE)
                self.arrived = True
                return self._hold(now, self._issued)
            return self._track(value)
        if self.stage == 'handover_far':
            self._count += 1
            if self._count >= HANDOVER_FAR_TICKS:
                self.arrived = True
                self.stage_log.append({'stage': 'handover_far', 'ticks': self._ticks['handover_far']})
            return self._hold(now, FAR_POSTURE)
        raise RuntimeError('unknown stage')

    def approach_seconds(self):
        """Own clock time spent in the approach stage only (0.1 s control ticks)."""
        if self.far_handover and self._ticks.get('handover_far', 0) > 0:
            return 0.1
        return max(0.1, 0.1 * self._ticks['approach'])

    def record(self):
        base = self.servo.record() if self.servo is not None else {}
        survey = {'entries': self.entries, 'selected_index': self.index,
                  'evidence': dict(self.survey.evidence), 'pan_sequence': list(PAN_SEQUENCE)}
        if self.look_down:
            survey['scan_poses'] = [{'level': level, 'pwm': dict(posture)}
                                    for level, posture in self._survey_poses]
        return dict(base, enabled=True, variant='approach_survey_v1', reason=self.reason,
                    inputs='own RGB, own issued commands, one observed-list index',
                    survey=survey,
                    approach_reason=self.approach_reason,
                    alignment={'ran': self.aligner is not None, 'reason': self.align_reason,
                               'recover_steps': self.aligner.recover_used if self.aligner is not None else 0,
                               'pulses': list(self.aligner.pulses) if self.aligner is not None else [],
                               'face_type': self.aligner.face if self.aligner is not None else None,
                               'quarter_orbit_used': bool(self.aligner.quarter_used) if self.aligner is not None else False},
                    stage_ticks=dict(self._ticks), stage_log=list(self.stage_log))

    def alignment_trace(self):
        return list(self.aligner.trace) if self.aligner is not None else []
