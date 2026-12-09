#!/bin/bash
cd ~
sed 's#--actor-threads 1#--actor-threads 1 --n-action-steps ${NSTEPS:-8}#; s#run_eval_one.sh#run_eval_one3.sh#' ~/eval/run_eval_one.sh > ~/eval/run_eval_one3.sh
chmod +x ~/eval/run_eval_one3.sh
sed 's#run_eval_one.sh#run_eval_one3.sh#' ~/histmask/run_eval_batch.sh > ~/histmask/run_eval_batch3.sh; chmod +x ~/histmask/run_eval_batch3.sh
(for s in $(seq 91000 91039); do echo "pn2wide <LOCAL_ROOT>/eval/plans $s"; done; for s in $(seq 87000 87009); do echo "pn2train <LOCAL_ROOT>/eval/plans-train $s"; done) > ~/histmask/jobs-pn2.txt
grep -c n-action-steps ~/eval/run_eval_one3.sh
export POSE_LOG=1 NSTEPS=2
setsid nohup ~/histmask/run_eval_batch3.sh 20 <LOCAL_ROOT>/train/out-mask1/step-008000/actor ~/histmask/jobs-pn2.txt > ~/eval/run-pn2.log 2>&1 < /dev/null &
echo launched
