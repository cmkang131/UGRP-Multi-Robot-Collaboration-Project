"""align_only_v1: centre the box with the robot's own RGB and own issued commands, then hand over to ACT.

DEFAULT OFF. Drop-in for the runner's approach slot (same step/arrived/reason/trace/record surface as
approach_survey_v1.SurveyApproach), for starts already at the grasp station (wide-eval starts: box 158-232 mm ahead,
up to 71 mm sideways, up to 27 deg of yaw). No simulator value, plan value or evaluator value is read; the only task
input is the box colour. Pulses are .35 (contract: 0 or .31-.40) with a duration of 0.05-0.15 s.

Stages: look_down_settle (hold the near look-down posture so the camera settles; the look-around of
approach_survey_v1 sees nothing from this start: 0 components in 39 frames) -> align (the existing FaceAligner of
approach_survey_v1_parts, centre / square up to the face / fix the range 0.196-0.210 m; only its colour rule is
changed, see approach_align_only_parts/face_align.py) -> restore (optional: back to the far start posture that ACT
saw at every training start) -> arrived.
"""
import importlib.util
import sys
from pathlib import Path

HARNESS = Path(__file__).resolve().parent
OWN_PARTS = HARNESS / 'approach_align_only_parts'
FAR_POSTURE = {1: 2000, 3: 740, 4: 2320, 5: 1320, 6: 1500}
LOOK_DOWN_POSTURE = {1: 2000, 3: 500, 4: 2500, 5: 1320, 6: 1500}   # = ACT_HANDOVER_PWM of real_robot/pick_brain.py
D_STOP_M = 0.20


def _load(name, parts):
    spec = importlib.util.spec_from_file_location(name, str(Path(parts) / (name + '.py')))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class AlignOnlyApproach:
    D_STOP_M = D_STOP_M

    def __init__(self, contract, kind, *, handover='far', settle_ticks=10, limit_ticks=700, controller='face_align_v1',
                 survey_dir=None, align_parts=None, strict=False):
        if handover not in ('far', 'look_down'):
            raise ValueError('handover must be far or look_down')
        if controller != 'face_align_v1':
            raise ValueError('unknown controller')
        self.c = contract
        self.kind = {'green': 'red'}.get(kind, kind)
        if self.kind not in ('red', 'cyan'):
            raise ValueError('box colour must be red or cyan')
        # survey_dir: folder holding approach_survey_v1_parts/ (default: this folder; real_robot/pick_brain passes
        # solo_pipeline/harness, the copy it already uses). face_align comes from approach_align_only_parts/.
        survey_dir = Path(survey_dir) if survey_dir is not None else HARNESS
        parts = survey_dir / 'approach_survey_v1_parts'
        _load('ground_projection', parts)
        self.baseline = _load('approach_core', parts)
        _load('survey_observe', parts)
        self.align_mod = _load('face_align', align_parts or OWN_PARTS)
        self.handover, self.settle_ticks, self.limit_ticks = handover, int(settle_ticks), int(limit_ticks)
        self.strict = bool(strict)   # True: hand over as 'arrived' only when the aligner ended 'aligned_*' (real robot safety)
        self.stage, self.arrived, self.reason = 'look_down_settle', False, None
        self.trace, self.stage_log = [], []
        self.entries, self.index, self.box_not_seen = None, 0, False
        self.aligner, self.align_reason = None, None
        self._issued = dict(FAR_POSTURE)
        self._count = 0
        self._ticks = {'look_down_settle': 0, 'align': 0, 'restore': 0}

    def _hold(self, now, posture):
        self._issued = {int(k): int(v) for k, v in posture.items()}
        return self.c.command({'t': now, 'wheels': [0.] * 4, 'duration_s': [0.] * 4,
                               'pwm': {str(s): int(self._issued[s]) for s in self.c.SERVOS}})

    def _arrive(self):
        aligned = str(self.align_reason).startswith('aligned_')
        self.reason, self.arrived = ('arrived' if aligned or not self.strict else 'align_failed'), True

    def _finish(self):
        if self.handover == 'far':
            self.stage, self._count = 'restore', 0
        else:
            self._arrive()

    def step(self, jpeg, now):
        if type(jpeg) is not bytes or type(now) not in (int, float):
            raise ValueError('step accepts only JPEG bytes and the command clock')
        if self.arrived:
            return None
        self._ticks[self.stage] += 1
        if self.stage == 'look_down_settle':
            self._count += 1
            if self._count >= self.settle_ticks:
                entry = {'kind': self.kind, 'x': .2, 'y': 0., 'bearing_rad': 0., 'distance_m': .2,
                         'observations': 2, 'dispersion': 0.}   # placeholder: the aligner reads only the colour
                self.aligner = self.align_mod.FaceAligner(self.baseline, self.c, [entry], 0, dict(LOOK_DOWN_POSTURE))
                self.stage, self._count = 'align', 0
            return self._hold(now, LOOK_DOWN_POSTURE)
        if self.stage == 'align':
            value = self.aligner.step(jpeg, now)
            self._issued = {int(k): int(v) for k, v in value['pwm'].items()}
            if self.aligner.done or self._ticks['align'] >= self.limit_ticks:
                self.align_reason = self.aligner.reason or 'alignment_budget'
                self.stage_log.append({'stage': 'align', 'reason': self.align_reason, 'ticks': self._ticks['align'],
                                       'pulses': len(self.aligner.pulses)})
                self._finish()
                return self._hold(now, self._issued)
            return value
        if self.stage == 'restore':
            self._count += 1
            if self._count >= self.settle_ticks:
                self._arrive()
            return self._hold(now, FAR_POSTURE)
        raise RuntimeError('unknown stage')

    def approach_seconds(self):
        return 0.1   # one control tick: the actor's skill clock reads 0 at the handover tick, as at a training start

    def record(self):
        al = {'ran': self.aligner is not None, 'reason': self.align_reason,
              'recover_steps': self.aligner.recover_used if self.aligner is not None else 0,
              'pulses': list(self.aligner.pulses) if self.aligner is not None else [],
              'face_type': self.aligner.face if self.aligner is not None else None,
              'quarter_orbit_used': bool(self.aligner.quarter_used) if self.aligner is not None else False}
        return {'enabled': True, 'variant': 'align_only_v1', 'reason': self.reason, 'handover': self.handover,
                'inputs': 'own RGB, own issued commands, box colour', 'approach_reason': None,
                'box_not_seen': False, 'alignment': al,
                'stage_ticks': dict(self._ticks), 'stage_log': list(self.stage_log)}

    def alignment_trace(self):
        return list(self.aligner.trace) if self.aligner is not None else []
