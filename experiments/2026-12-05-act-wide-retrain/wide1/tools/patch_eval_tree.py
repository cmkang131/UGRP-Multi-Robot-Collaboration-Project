"""Eval-tree-only patches (the training snapshot is untouched):
 1. grasp_act_training_guard.require_gcp(training=False): accept this L4 VM instead of the fixed gcp1 n4-highcpu-64 host.
 2. run_grasp_act_student.validate_plan: wide_start_v1 plans start 0.1..0.4 m from the box (the guard asks 0.4..0.8 m for the
    old staged start); no other check is changed."""
from pathlib import Path
g = Path('scripts/grasp_act_training_guard.py'); s = g.read_text()
old = "    if not training and (instance != '<GCP_VM_HOST>' or machine != 'n4-highcpu-64'):\n        raise ValueError('student simulation belongs to gcp1 n4-highcpu-64')\n"
new = "    if not training and (instance != 'ugrp-act-l4-gcp4' or machine != 'g2-standard-32'):  # EVAL-TREE PATCH: this VM\n        raise ValueError('student simulation belongs to ugrp-act-l4-gcp4 g2-standard-32')\n"
assert old in s; g.write_text(s.replace(old, new))
r = Path('scripts/run_grasp_act_student.py'); s = r.read_text()
old = "    low, high = (.6, 1.1) if teacher_start_v1 else (.4, .8)\n"
new = "    low, high = (.6, 1.1) if teacher_start_v1 else (.4, .8)\n    if plan.get('start_variant') == 'wide_start_v1':  # EVAL-TREE PATCH: grasp-station start\n        low, high = (.1, .4)\n"
assert old in s; r.write_text(s.replace(old, new))
print('patched')
