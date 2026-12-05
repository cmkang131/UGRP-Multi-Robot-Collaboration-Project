"""Collect every number used in before-after.md from the per-episode files. Output: data/numbers.json.  Nothing here is estimated."""
import json, math, glob
from pathlib import Path
import numpy as np
SW = Path('/home/ubuntu/projects/ugrp/sim2real-work')
M = SW/'models'; R = SW/'runs/ugrp1-act-wide-retrain'; FA = R/'failure-analysis'; P0 = R/'p0-decode/results'
OUT = Path(__file__).resolve().parent.parent/'data'/'numbers.json'

def wilson(k, n, z=1.959964):
    p = k/n; d = 1+z*z/n; c = (p+z*z/(2*n))/d; h = z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/d
    return [c-h, c+h]
def fisher(a, b, c, d):   # two-sided exact, table [[a,b],[c,d]]
    from math import comb
    r1, r2, c1, n = a+b, c+d, a+c, a+b+c+d
    pr = lambda x: comb(c1, x)*comb(n-c1, r1-x)/comb(n, r1)
    p0 = pr(a); return sum(pr(x) for x in range(max(0, r1-(n-c1)), min(r1, c1)+1) if pr(x) <= p0*(1+1e-9))

seeds = list(range(91000, 91040))
def from_summary(p):
    d = json.load(open(p)); e = {x['seed']: x for x in d['episodes']}; assert len(e) == 40
    return e
models = {}
models['old'] = from_summary(M/'solo-act-model-wide1-seg-step8000/run/eval/summary-old.json')
models['r1'] = from_summary(M/'solo-act-model-wide1-seg-step8000/run/eval/summary-new.json')
models['r2'] = from_summary(M/'solo-act-model-wide1-histmask-seg-step8000/run/eval/summary-maskfin.json')
fix = {}
for s in seeds:
    d = json.load(open(P0/f'pose/p0fix-wide/{s}/summary.json'))
    fix[s] = dict(seed=s, kind=d['object_kind'], lift_success=d['lift_success'], release_success=d['release_success'], physical_success=d['physical_success'], failure_reason=d['failure_reason'], drop_detected=d['drop_detected'], wheel_rows=None)
models['r2fix'] = fix
rows = json.load(open(FA/'pose_rows.json'))
prow = {t: {x['seed']: x for x in rows if x['tag'] == t} for t in ('pwide', 'ptrain', 'preplay')}
rows0 = json.load(open(P0/'pose_rows.json'))
p0row = {t: {x['seed']: x for x in rows0 if x['tag'] == t} for t in ('p0fix-wide', 'p0base-wide', 'p0fix-train', 'p0base-train')}
out = {'models': {}, 'per_seed': {}}
for m, e in models.items():
    lift = sum(e[s]['lift_success'] for s in seeds); full = sum(e[s]['physical_success'] for s in seeds); rel = sum(e[s]['release_success'] for s in seeds)
    out['models'][m] = dict(lift=lift, full=full, release=rel, n=40, lift_ci=wilson(lift, 40), full_ci=wilson(full, 40),
        red_lift=sum(e[s]['lift_success'] for s in seeds if e[s]['kind'] == 'red'), cyan_lift=sum(e[s]['lift_success'] for s in seeds if e[s]['kind'] == 'cyan'),
        reasons={r: sum(e[s]['failure_reason'] == r for s in seeds) for r in {e[s]['failure_reason'] for s in seeds} if r})
    if m != 'r2fix': out['models'][m]['zero_wheel_episodes_whole_episode'] = sum((e[s]['wheel_rows'] or 0) == 0 for s in seeds)
out['models']['old']['zero_wheel_and_lifted'] = sum((models['old'][s]['wheel_rows'] or 0) == 0 and models['old'][s]['lift_success'] for s in seeds)
# consistency checks between independent files
assert out['models']['r2']['lift'] == sum(prow['pwide'][s]['lift'] for s in seeds) == sum(p0row['p0base-wide'][s]['lift'] for s in seeds)
assert out['models']['r2fix']['lift'] == sum(p0row['p0fix-wide'][s]['lift'] for s in seeds)
# per-seed grid
cls = {'r2': {s: prow['pwide'][s]['cls'] for s in seeds}, 'r2fix': {s: p0row['p0fix-wide'][s]['cls'] for s in seeds}}
def outcome(x):
    if x['physical_success']: return 'full'
    if x['lift_success']: return 'lifted_not_full'
    return 'no_lift'
out['per_seed'] = {m: {s: dict(kind=models[m][s]['kind'], outcome=outcome(models[m][s]), reason=models[m][s]['failure_reason'], wheel_rows=models[m][s]['wheel_rows'], cls=cls.get(m, {}).get(s)) for s in seeds} for m in models}
# stats quoted in the text
f = lambda a, b: fisher(a, 40-a, b, 40-b)
out['fisher'] = {'lift_r1_vs_old': f(6, 2), 'lift_r2_vs_old': f(7, 2), 'lift_r2_vs_r1': f(7, 6), 'full_r2_vs_old': f(7, 0), 'full_r2fix_vs_r2': f(7, 7)}
out['paired_r2_vs_r2fix'] = dict(gained=[s for s in seeds if outcome(models['r2fix'][s]) == 'full' and outcome(models['r2'][s]) != 'full'], lost=[s for s in seeds if outcome(models['r2'][s]) == 'full' and outcome(models['r2fix'][s]) != 'full'])
# start offsets (same for all models: same seeds)
out['start_offsets_wide'] = {k: [min(prow['pwide'][s][k] for s in seeds), max(prow['pwide'][s][k] for s in seeds)] for k in ('left0', 'fwd0', 'yaw0')}
# correction gain per model with pose data
def gain(R, fixed_n=None):
    r = {}
    for name, k0, kc, tgt in (('lateral', 'left0', 'left_c', 0.0), ('forward', 'fwd0', 'fwd_c', 0.2), ('yaw', 'yaw0', 'yaw_c', 0.0)):
        need = np.array([x[k0]-tgt for x in R.values() if 'fwd_c' in x]); res = np.array([x[kc]-tgt for x in R.values() if 'fwd_c' in x])
        corr = need-res; r[name] = dict(n=len(need), gain=float(np.dot(need, corr)/np.dot(need, need)))
    return r
out['gain'] = {'r2': gain(prow['pwide']), 'r2fix': gain(p0row['p0fix-wide']), 'teacher': gain(prow['preplay'])}
# wheel entries before the close (|value|)
def entries(tag_dir):
    V = []; per = []
    for f in sorted(glob.glob(str(tag_dir/'*/commands.jsonl'))):
        cm = [json.loads(l) for l in open(f)]
        ic = next((i for i, r in enumerate(cm) if r['command']['pwm']['1'] < 1700), len(cm)); n = 0
        for r in cm[:ic]:
            for w in r['command']['wheels']:
                if abs(w) > 0: V.append(abs(w)); n += 1
        per.append(n)
    return V, per
for k, d in (('r2', FA/'pose/pwide'), ('r2fix', P0/'pose/p0fix-wide'), ('teacher', FA/'pose/preplay')):
    V, per = entries(d)
    out.setdefault('wheel_entries', {})[k] = dict(n_entries=len(V), n_episodes=len(per), share_le_032=float(np.mean(np.array(V) <= 0.32)), median=float(np.median(V)), zero_wheel_before_close=sum(p == 0 for p in per), values=V)
json.dump(out, open(OUT, 'w'))
for m, v in out['models'].items(): print(m, {k: v[k] for k in v if k not in ('lift_ci', 'full_ci')}, 'liftCI', [round(x, 3) for x in v['lift_ci']], 'fullCI', [round(x, 3) for x in v['full_ci']])
print(out['fisher']); print(out['paired_r2_vs_r2fix']); print(out['start_offsets_wide'])
print(json.dumps(out['gain'], indent=0))
print({k: {a: b for a, b in v.items() if a != 'values'} for k, v in out['wheel_entries'].items()})
