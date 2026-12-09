#!/bin/bash
# Rebuild the wide-eval tree (the one the original maskfin / maskfin-train evals ran on) from the surviving inputs.
# usage: build_eval_tree.sh <inputs_dir> <out_src_dir> <instance_name> <machine_type>
#   inputs_dir holds wide-src.tgz and train-src.tgz (copied from Oracle /tmp, see inputs/SHA256SUMS.txt) plus the model run/tools files.
# Steps mirror run/tools/setup_eval.sh + patch_eval_tree.py of the original VM; only the host-guard names differ.
set -euo pipefail
IN=$1; OUT=$2; INST=$3; MACH=$4
TOOLS=$(cd "$(dirname "$0")" && pwd)
MT=${MODEL_TOOLS:-$TOOLS/model_tools}
rm -rf "$OUT"; mkdir -p "$OUT"; TMP=$(mktemp -d)
mkdir -p $TMP/wide $TMP/train
tar xzf "$IN/wide-src.tgz" -C $TMP/wide; tar xzf "$IN/train-src.tgz" -C $TMP/train
rsync -a --exclude .venv-sim --exclude .git --exclude __pycache__ $TMP/wide/ "$OUT"/
cd "$OUT"
# (1) student overlay exactly as in setup_eval.sh
for f in grasp_act_data grasp_act_policy grasp_act_rollout grasp_act_inference grasp_act_input grasp_act_loss grasp_act_contract seg_frontend_v1 act_training json_encoding; do
  [ -f $TMP/train/harness/$f.py ] && cp $TMP/train/harness/$f.py harness/$f.py
done
for f in run_grasp_act_student grasp_act_student_worker grasp_act_training_guard run_grasp_act_recovery solo_appearance_v1; do
  cp $TMP/train/scripts/$f.py scripts/$f.py
done
# (2) "add student harness modules" exactly as the original VM did it (history: "for f in ~/train/src/harness/grasp_act_*.py; do [ -f harness/$b ] || cp ..."),
#     then a static import check that copies anything else the runner/worker/recovery scripts still need and reports what stays unresolved
for f in $TMP/train/harness/grasp_act_*.py; do b=$(basename $f); [ -f harness/$b ] || { cp $f harness/$b; echo "added $b"; }; done
python3 "$TOOLS/copy_missing_modules.py" "$OUT" $TMP/train
# (3) eval-tree patches (host guard for this VM, wide-start distance), as patch_eval_tree.py
python3 "$TOOLS/patch_eval_tree_p0.py" "$INST" "$MACH"
# (4) histmask loader (patched GraspActor + beamact_input), hash-checked
cp $MT/grasp_act_policy.py harness/grasp_act_policy.py; cp $MT/beamact_input.py harness/beamact_input.py
echo "af65ec18c55f7f8ee67b9a9696998a5706a4febcc62c2ddc2cefbd27b1859b52  harness/grasp_act_policy.py
1f0047abcc9e5a3f0f8da862513e98882f82e958ca082e93de6e6b2a917f81d9  harness/beamact_input.py
6bc58d6f9707abd5d854c6dbbb63357ed14dab6c37bcf055ddd8d1d66d171056  harness/grasp_act_contract.py" | sha256sum -c -
rm -rf $TMP
