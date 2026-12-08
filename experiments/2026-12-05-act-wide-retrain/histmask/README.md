# solo-act-model-wide1-histmask-seg-step8000

ACT grasp+release model for the real robot (ugrp1), fine-tuned from solo-act-model-gseg-step4000 with the command-history wheel mask
`history_causal_split_v1 = wheel_pulse_train_mean` (16 history slots x (4 wheel commands + 4 pulse durations) = 128 of 252 state columns are set to the
TRAIN mean; PWM targets, ages, task tokens and clocks stay visible). The same function (`harness.beamact_input.transform_state`) masks the training
batches and the deployed input; the patched `GraspActor` applies it in `predict`.

- Data: 298 wide-start sim teacher demos (82,958 rows), same as solo-act-model-wide1-seg-step8000. Normalization = base model's stats (checked equal).
- Training: 8000 steps (1000 smoke + resume to 8000, one continuous run), lr 5e-5, batch 8, seed 20261015, seg5_v1, balanced_bce_v1 (weight 0.1), photo_aug_v1.
  Dev class (run_class dev, research_result false). Training wall 164.7 s for steps 1-1000 (smoke) + 1157.7 s for steps 1001-8000 = 1322 s (22.0 min) on the L4.
- Sim result (40 held-out wide-start episodes, seeds 91000-91039, cap 90 sim-s, same runner/flags as before): lift 7/40, release 7/7 of the lifted, full 7/40.
  Earlier models: step4000 lift 2/40 full 0/40; wide1 step8000 (no mask) lift 6/40 full 0/40. On the 10 training seeds (87000-87009): lift 2/10, full 2/10.
- NOT verified: real robot; effect of photo_aug; the mask is not tested on real camera images.

## Using it
The adapter schema is `ugrp.grasp_act.adapter.v2.histmask1`. The stock `GraspActor.load` REJECTS it ("checkpoint adapter mismatch"), so it cannot be run
with full history by accident. To load it you need the patched `harness/grasp_act_policy.py` (run/tools/grasp_act_policy.py, diff in run/tools/histmask.diff
against the repo file, sha of the repo file 941cafe3...) and `harness/beamact_input.py` (sha 1f0047ab...) on the python path of the actor process.
`intermediate/step-004000/actor` is the 4000-step checkpoint of the same run (sim: lift 6/40, full 6/40; train seeds 2/10).
Files: SHA256SUMS.txt lists every file here.
