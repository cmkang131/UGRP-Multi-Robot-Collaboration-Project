#!/bin/bash
set -euo pipefail
rm -rf ~/eval && mkdir -p ~/eval
rsync -a --exclude .venv-sim --exclude .git ~/wide/src/ ~/eval/src/
cd ~/eval/src
# student-side files from the training snapshot (identical to claude-work student tree used for the g-seg evaluations)
for f in grasp_act_data grasp_act_policy grasp_act_rollout grasp_act_inference grasp_act_input grasp_act_loss grasp_act_contract seg_frontend_v1 act_training json_encoding; do
  [ -f ~/train/src/harness/$f.py ] && cp ~/train/src/harness/$f.py harness/$f.py
done
for f in run_grasp_act_student grasp_act_student_worker grasp_act_training_guard run_grasp_act_recovery solo_appearance_v1; do
  cp ~/train/src/scripts/$f.py scripts/$f.py
done
git init -q && git add -A && git -c user.email=a@b -c user.name=eval commit -qm "eval tree: wide/src sim + student runner overlay" && git rev-parse HEAD
