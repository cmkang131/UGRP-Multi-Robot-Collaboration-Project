#!/bin/bash
rm -rf ~/pose ~/pose.tgz; mkdir -p ~/pose
for t in pwide ptrain preplay; do
  for f in ~/eval/out-$t/*.done; do
    [ -e "$f" ] || continue
    s=$(basename $f .done); d=~/eval/out-$t/$s
    [ -e $d/summary.json ] && [ -e $d/pose.jsonl ] || continue
    mkdir -p ~/pose/$t/$s
    cp $d/pose.jsonl $d/commands.jsonl $d/summary.json $d/eval-only.jsonl $d/plan.json ~/pose/$t/$s/ 2>/dev/null
  done
done
cd ~ && tar czf pose.tgz pose && ls -la pose.tgz && find pose -name summary.json | wc -l
