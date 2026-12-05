#!/bin/bash
rm -rf ~/pose2 ~/pose2.tgz; mkdir -p ~/pose2
for t in pn2wide pn2train; do
  for d in ~/eval/out-$t/9* ~/eval/out-$t/8*; do
    [ -d "$d" ] || continue
    s=$(basename $d); [ -e ~/eval/out-$t/$s.done ] || continue
    [ -e $d/summary.json ] && [ -e $d/pose.jsonl ] || continue
    mkdir -p ~/pose2/$t/$s
    cp $d/pose.jsonl $d/commands.jsonl $d/summary.json $d/eval-only.jsonl $d/plan.json ~/pose2/$t/$s/ 2>/dev/null
  done
done
cd ~ && tar czf pose2.tgz pose2 && ls -la pose2.tgz && find pose2 -name summary.json | wc -l
