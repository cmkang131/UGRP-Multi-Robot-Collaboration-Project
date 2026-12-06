"""Deployment-path unit check: GraspActor.predict applies exactly transform_state (the training transform) and nothing else."""
import sys; sys.path.insert(0, sys.argv[1])
import numpy as np, torch
import harness.grasp_act_policy as gp
from harness.beamact_input import MASK_COLUMNS
rng = np.random.default_rng(0)
state = rng.normal(size=252).astype(np.float32)
img = rng.normal(size=(3, 8, 8)).astype(np.float32)
gp.observation_batch = lambda *a, **k: {gp.IMAGE_KEYS[0]: img.copy(), 'observation.state': state.copy()}
class Stub:
    seen = None
    def eval(self): return self
    def predict_action_chunk(self, batch):
        Stub.seen = {k: v.clone() for k, v in batch.items()}
        return torch.zeros(1, 8, 14)
for mode in ('off', 'wheel_pulse_train_mean'):
    a = gp.GraspActor(Stub(), {'action_std': [1.] * 14, 'action_mean': [0.] * 14}, done_mode='balanced_bce_v1', history_mask=mode)
    a.predict({}, [])
    got = Stub.seen['observation.state'][0].numpy()
    expect = state.copy()
    if mode != 'off': expect[list(MASK_COLUMNS)] = 0.
    assert np.array_equal(got, expect), mode
    assert np.array_equal(Stub.seen[gp.IMAGE_KEYS[0]][0].numpy(), img)
    print(mode, 'masked columns', int((got == 0).sum()), 'of', got.size, 'other columns unchanged, image unchanged: OK')
print('MASKED COLUMN COUNT expected', len(MASK_COLUMNS), '= 16 slots x (4 wheels + 4 durations); PWM5, age, task tokens, clocks untouched')
