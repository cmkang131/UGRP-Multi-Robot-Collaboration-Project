"""Aggregate per-episode summary.json of a student eval tag -> table + JSON. usage: aggregate_eval2.py <tag> <out.json> <seed_lo> <seed_hi_inclusive> <plans_dir>"""
import json, sys, glob, os
from collections import Counter
tag, out = sys.argv[1], sys.argv[2]
lo, hi, plans = int(sys.argv[3]), int(sys.argv[4]), sys.argv[5]
rows = []
for seed in range(lo, hi + 1):
    d = f'<LOCAL_ROOT>/eval/out-{tag}/{seed}'
    row = {'seed': seed}
    plan = json.load(open(f'{plans}/plan-{seed}.json'))
    row['kind'] = plan['kind']
    try:
        s = json.load(open(d + '/summary.json'))
    except Exception as e:
        row.update(status='missing', error=str(e)[:80]); rows.append(row); continue
    wheel = 0
    try:
        for l in open(d + '/commands.jsonl'):
            if any(abs(w) > 0 for w in json.loads(l)['command']['wheels']): wheel += 1
    except Exception: pass
    row.update(status=s.get('status'), complete=s.get('complete'), lift_success=s.get('lift_success'), release_success=s.get('release_success'),
               physical_success=s.get('physical_success'), failure_reason=s.get('failure_reason'), sim_s=s.get('sim_s'),
               done_times=s.get('done_times'), termination=s.get('termination'), wheel_rows=wheel,
               max_stable_lift_s=s.get('max_stable_lift_s'), model_sha256=s.get('model_sha256'), source_sha=s.get('source_sha'),
               drop_detected=s.get('drop_detected'))
    rows.append(row)
n = len(rows)
ok = [r for r in rows if r.get('status') == 'complete']
res = {'tag': tag, 'episodes_planned': n, 'episodes_with_summary': len(ok),
       'lift_success': sum(1 for r in ok if r['lift_success'] is True),
       'physical_success_lift_and_release': sum(1 for r in ok if r['physical_success'] is True),
       'release_success': sum(1 for r in ok if r['release_success'] is True),
       'by_kind': {k: {'n': sum(1 for r in rows if r['kind'] == k),
                       'lift': sum(1 for r in ok if r['kind'] == k and r['lift_success'] is True),
                       'full': sum(1 for r in ok if r['kind'] == k and r['physical_success'] is True)} for k in ('red', 'cyan')},
       'failure_reasons': dict(Counter(r.get('failure_reason') for r in ok if r['physical_success'] is not True)),
       'not_complete': [r['seed'] for r in rows if r.get('status') != 'complete'],
       'episodes': rows}
json.dump(res, open(out, 'w'), indent=1)
print(json.dumps({k: v for k, v in res.items() if k != 'episodes'}, indent=1))
