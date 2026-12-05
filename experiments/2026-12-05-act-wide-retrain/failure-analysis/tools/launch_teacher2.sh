#!/bin/bash
cd ~
rm -rf ~/ugrp-sim/runs/t91-*
export TRAINING_RGB=" "
setsid nohup bash ~/record_batch.sh /home/ubuntu/wide-eval.json 0 0 1 t91 > ~/eval/run-teacher91.log 2>&1 < /dev/null &
echo launched
