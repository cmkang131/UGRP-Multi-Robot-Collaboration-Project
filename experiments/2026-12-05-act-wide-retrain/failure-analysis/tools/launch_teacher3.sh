#!/bin/bash
cd ~
export TRAINING_RGB=" "
setsid nohup bash ~/record_batch.sh <LOCAL_ROOT>/wide-eval.json 1 39 6 t91 > ~/eval/run-teacher91b.log 2>&1 < /dev/null &
echo launched
