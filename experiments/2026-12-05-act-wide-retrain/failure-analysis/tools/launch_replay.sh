#!/bin/bash
rm -rf ~/eval/out-preplay
cd ~
export POSE_LOG=1 ACTOR_PY=<LOCAL_ROOT>/eval/replay_python.sh
setsid nohup ~/histmask/run_eval_batch2.sh 8 <LOCAL_ROOT>/train/out-mask1/step-008000/actor ~/histmask/jobs-pose-replay.txt > ~/eval/run-pose-replay.log 2>&1 < /dev/null &
echo launched
