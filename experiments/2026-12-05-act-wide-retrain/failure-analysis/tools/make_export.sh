#!/bin/bash
set -e
rm -rf ~/export4 ~/export4.tgz; mkdir -p ~/export4/run/eval ~/export4/run/train ~/export4/run/tools ~/export4/actor ~/export4/intermediate/step-004000/actor
for t in maskfin maskfin-train mask4k-wide mask4k mask1k; do
  for d in ~/eval/out-$t/*/; do
    s=$(basename $d); mkdir -p ~/export4/run/eval/$t/$s
    for f in summary.json plan.json commands.jsonl; do cp $d/$f ~/export4/run/eval/$t/$s/ 2>/dev/null || true; done
    cp ~/eval/out-$t/$s.done ~/export4/run/eval/$t/$s/done.txt 2>/dev/null || true
  done
done
cp ~/eval/summary-maskfin.json ~/eval/summary-maskfin-train.json ~/eval/summary-mask4k-wide.json ~/eval/summary-mask4k-train.json ~/eval/summary-mask1k-train.json ~/export4/run/eval/ 2>&1 || true
cp ~/train/out-mask1/step-008000/actor/* ~/export4/actor/
cp ~/train/out-mask1/step-004000/actor/* ~/export4/intermediate/step-004000/actor/
cp ~/train/out-mask1/summary.json ~/train/out-mask1/progress.jsonl ~/train/out-mask1/step-008000/resume.json ~/export4/run/train/
cp ~/train/train-mask-smoke.log ~/train/train-mask-main.log ~/export4/run/train/
cp ~/histmask/grasp_act_policy.py ~/histmask/grasp_act_policy.orig.py ~/histmask/histmask.diff ~/histmask/train_masked_inner.py ~/histmask/offline_masked.py ~/histmask/offline_first_move.py ~/histmask/unit_mask_test.py ~/histmask/stock_rejects.py ~/histmask/aggregate_eval2.py ~/histmask/run_eval_batch.sh ~/histmask/show_agg.py ~/histmask/jobs-*.txt ~/export4/run/tools/
cp ~/train/src/harness/beamact_input.py ~/export4/run/tools/
(cd ~/eval/src && git log --oneline | head -6 > ~/export4/run/tools/eval_tree_git_log.txt; git rev-parse HEAD >> ~/export4/run/tools/eval_tree_git_log.txt)
sha256sum ~/train/src/harness/grasp_act_policy.py ~/train/src/inner/train_masked_inner.py ~/train/src/harness/beamact_input.py ~/train/src/harness/grasp_act_contract.py > ~/export4/run/tools/SOURCE_SHA256SUMS_histmask.txt
cd ~ && tar czf export4.tgz export4 && ls -la export4.tgz && du -sh export4 && find export4 -type f | wc -l
