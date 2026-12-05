"""List wide1 seeds that pass the same physical/EXIT checks convert() enforces. Read-only."""
import json, subprocess
from pathlib import Path
RUNS = Path('/home/ubuntu/ugrp-sim/runs')
plan = json.load(open('/home/ubuntu/wide-train.json'))
good, bad = [], []
for ep in plan['episodes']:
    seed = ep['seed']; run = RUNS / f'wide1-{seed}'; raw = run / 'raw'
    try:
        ok_exit = (run / 'EXIT').read_text().strip() == '0'
        rp = raw / 'result.json.zst'
        res = json.loads(subprocess.check_output(['zstd', '-dc', str(rp)]))
        ok = (ok_exit and res.get('status') == 'complete' and res.get('physical_success') is True
              and res.get('training_rgb') is True and res.get('student_execution') is False
              and res.get('recording_mode') == 'training')
    except Exception as e:
        ok = False
    (good if ok else bad).append(seed)
print(json.dumps({'good': len(good), 'bad': bad}))
json.dump(good, open('/home/ubuntu/train/good_seeds.json', 'w'))
