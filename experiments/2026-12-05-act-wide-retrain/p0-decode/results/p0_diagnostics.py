"""Extra diagnostics for the P0 result (run after pose_analysis.py p0fix-wide p0base-wide p0fix-train p0base-train ...): why did the gain rise but the success not?
Reads pose_rows.json and pose/<tag>/*/{commands,summary}.jsonl. Everything here is computed from the logs; nothing is fitted."""
import json, glob, statistics as st, numpy as np
from pathlib import Path
rows = {(r['tag'], r['seed']): r for r in json.load(open('pose_rows.json'))}
def summ(tag): return {int(Path(f).parent.name): json.load(open(f)) for f in sorted(glob.glob(f'pose/{tag}/*/summary.json'))}
for fx, bs in (('p0fix-wide', 'p0base-wide'), ('p0fix-train', 'p0base-train')):
    A, B = summ(fx), summ(bs)
    print(f'##### {fx} vs {bs}')
    print('seed kind  base(lift,full)  fix(lift,full)   base class -> fix class   |  lateral at close base/fix (mm)  yaw (deg) base/fix')
    for s in sorted(A):
        ra, rb = rows.get((fx, s), {}), rows.get((bs, s), {})
        print(f"{s} {A[s]['object_kind']:5s} {int(B[s]['lift_success'])},{int(B[s]['physical_success'])}  {int(A[s]['lift_success'])},{int(A[s]['physical_success'])}   {rb.get('cls','-'):15s} -> {ra.get('cls','-'):15s} | {rb.get('fmid_left_off',float('nan'))*1000:7.1f} {ra.get('fmid_left_off',float('nan'))*1000:7.1f} | {rb.get('yaw_c',float('nan')):6.1f} {ra.get('yaw_c',float('nan')):6.1f}")
    print()
for tag in ('p0base-wide', 'p0fix-wide'):
    R = [r for r in rows.values() if r['tag'] == tag and 'fwd_c' in r]
    fl = np.array([r['fmid_left_off'] for r in R]); lc = np.array([r['left_c'] for r in R]); need = np.array([r['left0'] for r in R]); corr = need - lc
    tc = np.array([r['t_close'] for r in R]); big = abs(need) > 0.02; ratio = corr[big] / need[big]
    last = []
    for r in R:
        cm = [json.loads(l) for l in open(f'pose/{tag}/{r["seed"]}/commands.jsonl')]
        ic = next(i for i, x in enumerate(cm) if x['command']['pwm']['1'] < 1700)
        mv = [i for i in range(ic) if any(abs(w) > 0 for w in cm[i]['command']['wheels'])]
        if mv: last.append((ic - mv[-1]) * 0.1)
    print(f'## {tag} (n={len(R)} with a close)')
    print(f'  finger-midline lateral offset at close: median |{np.median(abs(fl))*1000:.1f}| mm; within 4 mm {int((abs(fl)<=.004).sum())}/{len(R)}; within 8 mm {int((abs(fl)<=.008).sum())}')
    print(f'  close time median {np.median(tc):.1f} s (p10 {np.percentile(tc,10):.1f}, p90 {np.percentile(tc,90):.1f}); base moved before close median {np.median([r["base_moved"] for r in R])*100:.1f} cm; moving rows before close median {np.median([r["wheel_rows_grasp"] for r in R]):.1f}')
    print(f'  last moving wheel row is a median {np.median(last):.1f} s before the close ({sum(1 for g in last if g<=1.0)}/{len(last)} episodes still moving in the last 1 s)')
    print(f'  lateral need > 2 cm (n={int(big.sum())}): executed/needed median {np.median(ratio):.2f}, IQR [{np.percentile(ratio,25):.2f},{np.percentile(ratio,75):.2f}]; overshoot >1.2x in {int((ratio>1.2).sum())}, 0..0.5x in {int(((ratio>=0)&(ratio<.5)).sum())}, wrong sign in {int((ratio<0).sum())}')
    print(f'  lateral need <= 2 cm (n={int((~big).sum())}): residual rms {np.sqrt(np.mean(lc[~big]**2))*100:.1f} cm vs need rms {np.sqrt(np.mean(need[~big]**2))*100:.1f} cm')
