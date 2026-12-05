"""HARNESS CONTROL ONLY (not a policy): answers each chunk request with the TEACHER's recorded commands of the same training
episode, indexed by the observation's tick number (sample_id student-<seed>:<n>:r1 -> teacher row n..n+7). Same stdin/stdout protocol as
grasp_act_student_worker. If the student runner's world matches the recording world, replaying these commands should reproduce the
teacher's grasp. Never used for the model evaluation."""
import json, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness import grasp_act_contract as c
cache = {}
def labels(seed):
    if seed not in cache:
        p = f'/home/ubuntu/ugrp-sim/runs/wide1-{seed}/raw/teacher-r1.jsonl.zst'
        cache[seed] = [json.loads(l) for l in subprocess.check_output(['zstd', '-dc', p]).decode().splitlines()]
    return cache[seed]
print(json.dumps({'ready': True}), flush=True)
for line in sys.stdin:
    obs = json.loads(line)['observation']
    seed, n = obs['sample_id'].split(':')[0].split('-')[1], int(obs['sample_id'].split(':')[1])
    L = labels(int(seed))
    rows = [c.encode_action(L[min(n + j, len(L) - 1)]['clean_teacher_command'], done=False) for j in range(c.CHUNK)]
    print(json.dumps({'chunk': rows}, allow_nan=False), flush=True)
