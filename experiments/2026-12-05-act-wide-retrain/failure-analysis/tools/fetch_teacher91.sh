#!/bin/bash
rm -rf ~/t91x ~/t91x.tgz; mkdir -p ~/t91x
for d in ~/ugrp-sim/runs/t91-*/; do
  s=$(basename $d | sed 's/t91-//')
  [ -e $d/done ] && grep -q "rc=0" $d/done || continue
  mkdir -p ~/t91x/$s
  cp $d/raw/evaluation/eval-only.jsonl.zst $d/raw/plan.json $d/raw/teacher-r1.jsonl.zst ~/t91x/$s/ 2>/dev/null
  cp $d/done ~/t91x/$s/done.txt
done
cd ~ && tar czf t91x.tgz t91x && ls -la t91x.tgz && ls t91x | wc -l
