"""Eval-tree-only patches, same two edits as the original run/tools/patch_eval_tree.py; run from the tree root.
 1. grasp_act_training_guard.require_gcp(training=False): accept THIS VM (instance/machine name given as argv) instead of the fixed gcp1/gcp4 host. Pure host check, no effect on the sim.
 2. run_grasp_act_student.validate_plan: wide_start_v1 plans start 0.1..0.4 m from the box (unchanged otherwise)."""
import sys
from pathlib import Path
inst, mach = sys.argv[1], sys.argv[2]
g = Path('scripts/grasp_act_training_guard.py'); s = g.read_text()
old = "    if not training and (instance != 'ugrp-sim-gcp1' or machine != 'n4-highcpu-64'):\n        raise ValueError('student simulation belongs to gcp1 n4-highcpu-64')\n"
new = f"    if not training and (instance != {inst!r} or machine != {mach!r}):  # EVAL-TREE PATCH: this VM\n        raise ValueError('student simulation belongs to {inst} {mach}')\n"
assert old in s; g.write_text(s.replace(old, new))
r = Path('scripts/run_grasp_act_student.py'); s = r.read_text()
old = "    low, high = (.6, 1.1) if teacher_start_v1 else (.4, .8)\n"
new = "    low, high = (.6, 1.1) if teacher_start_v1 else (.4, .8)\n    if plan.get('start_variant') == 'wide_start_v1':  # EVAL-TREE PATCH: grasp-station start\n        low, high = (.1, .4)\n"
assert old in s; r.write_text(s.replace(old, new))
print('patched')
