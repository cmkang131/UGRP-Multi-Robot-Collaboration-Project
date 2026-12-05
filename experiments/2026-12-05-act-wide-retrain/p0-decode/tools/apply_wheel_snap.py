"""Apply the opt-in wheel-snap flag to an eval tree (run from the tree root; idempotence is NOT supported, run once).
Edits: harness/grasp_act_policy.py (ChunkExecutor wheel_snap kwarg, default None = byte-for-byte old behaviour),
scripts/run_grasp_act_student.py (--wheel-snap-v1 flag, run_steps kwarg, 3 ChunkExecutor sites, summary field),
adds harness/grasp_act_wheel_snap.py. Every anchor is asserted exactly once."""
import shutil, sys
from pathlib import Path
src = Path(sys.argv[1])
shutil.copy(src, 'harness/grasp_act_wheel_snap.py')
def sub(path, old, new, count=1):
    p = Path(path); s = p.read_text()
    assert s.count(old) == count, (path, old[:60], s.count(old))
    p.write_text(s.replace(old, new))
P = 'harness/grasp_act_policy.py'
sub(P, "class ChunkExecutor:\n", "from harness import grasp_act_wheel_snap as _wheel_snap\n\n\nclass ChunkExecutor:\n")
sub(P, "    def __init__(self, predict, *, n_action_steps=c.CHUNK, temporal_ensemble_coeff=None):\n",
       "    def __init__(self, predict, *, n_action_steps=c.CHUNK, temporal_ensemble_coeff=None, wheel_snap=None):\n")
sub(P, "        self.predict = predict\n        self.n_action_steps, self.temporal_ensemble_coeff = n_action_steps, temporal_ensemble_coeff\n        self.reset()\n",
       "        self.predict = predict\n        self.n_action_steps, self.temporal_ensemble_coeff = n_action_steps, temporal_ensemble_coeff\n"
       "        self.wheel_snap = _wheel_snap.validate(wheel_snap)  # opt-in decode rule, default None = decode_action unchanged\n        self.reset()\n\n"
       "    def _decode(self, row):\n        return _wheel_snap.snap_decoded(c.decode_action(row), self.wheel_snap)\n")
sub(P, "            decoded = [c.decode_action(row) for row in values]\n", "            decoded = [self._decode(row) for row in values]\n")
sub(P, "            action = c.decode_action(averaged)\n", "            action = self._decode(averaged)\n")
R = 'scripts/run_grasp_act_student.py'
sub(R, "        grasp_transition_rule=False, gaze_code_v1=False, approach_code_v1=False, release_code_v1=False,\n        approach_survey_v1=False,",
       "        grasp_transition_rule=False, gaze_code_v1=False, approach_code_v1=False, release_code_v1=False, wheel_snap=None,\n        approach_survey_v1=False,")
sub(R, "    ChunkExecutor(None, n_action_steps=n_action_steps, temporal_ensemble_coeff=temporal_ensemble_coeff)\n",
       "    ChunkExecutor(None, n_action_steps=n_action_steps, temporal_ensemble_coeff=temporal_ensemble_coeff, wheel_snap=wheel_snap)\n")
sub(R, "executor = ChunkExecutor(predict, n_action_steps=n_action_steps, temporal_ensemble_coeff=temporal_ensemble_coeff)\n",
       "executor = ChunkExecutor(predict, n_action_steps=n_action_steps, temporal_ensemble_coeff=temporal_ensemble_coeff, wheel_snap=wheel_snap)\n", count=2)
sub(R, "                      'temporal_ensemble_coeff': temporal_ensemble_coeff,\n",
       "                      'temporal_ensemble_coeff': temporal_ensemble_coeff,\n                      'wheel_snap': wheel_snap,\n")
sub(R, "    p.add_argument('--robot-tags',",
       "    p.add_argument('--wheel-snap-v1', action='store_true',\n"
       "                   help='opt-in (default off): after decode_action, every nonzero wheel entry becomes +-.35 (sign kept; '\n"
       "                        'zeros, durations, pwm, done untouched). harness/grasp_act_wheel_snap.py')\n"
       "    p.add_argument('--robot-tags',")
sub(R, "approach_code_v1=a.approach_code_v1, release_code_v1=a.release_code_v1,\n",
       "approach_code_v1=a.approach_code_v1, release_code_v1=a.release_code_v1,\n            wheel_snap='snap35_v1' if a.wheel_snap_v1 else None,\n")
print('wheel-snap flag applied')
