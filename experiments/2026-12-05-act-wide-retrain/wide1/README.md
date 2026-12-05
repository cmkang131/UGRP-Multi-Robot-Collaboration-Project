# solo-act-model-wide1-seg-step8000

Fine-tuned from solo-act-model-gseg-step4000 on 298 wide-start sim teacher demos (82,958 rows), 8000 steps, lr 5e-5, batch 8, seed 20261015,
seg5_v1 front end, balanced_bce_v1 done loss (weight 0.1), photo_aug_v1 (lighting/reflection jitter before seg5, 70% of samples), same input
normalization as the base model. Dev-class run (run_class dev, research_result false).

Sim result on 40 held-out wide-start episodes: lift 6/40, full 0/40 (old step4000: lift 2/40, full 0/40). The new model also fails to redo
10 of its own training episodes in closed loop (0/10). Not ready as a fix; see /home/ubuntu/projects/ugrp/sim2real-work/runs/ugrp1-act-wide-retrain/RECORD.md.

Load with harness.grasp_act_policy.GraspActor.load(<dir>/actor) (needs LeRobot pinned at 89236ea0 and the same grasp_act_contract.py, sha 6bc58d6f...).
