"""Wheel effort before the close command: rows with any wheel command, and sum over rows of mean_i(|w_i|*dur_i) (wheel-seconds).
student = pose/pwide, ptrain; teacher reference = pose/preplay (teacher commands replayed through the same runner)."""
import json, sys, statistics as st
from pathlib import Path
root = Path(__file__).resolve().parent
rows = {(r['tag'], r['seed']): r for r in json.load(open(root/'pose_rows.json'))}
def eff(d):
    cm = [json.loads(l) for l in open(d/'commands.jsonl')]
    ic = next((i for i, r in enumerate(cm) if r['command']['pwm']['1'] < 1700), len(cm))
    n = 0; e = 0.0
    for r in cm[:ic]:
        w, du = r['command']['wheels'], r['command']['duration_s']
        x = sum(abs(a)*b for a, b in zip(w, du))/4
        if any(abs(a) > 0 for a in w): n += 1
        e += x
    return n, e
out = {}
for tag in ('pwide', 'ptrain', 'preplay'):
    for d in sorted((root/'pose'/tag).glob('*')):
        if (d/'commands.jsonl').exists() and (tag, int(d.name)) in rows:
            r = rows[(tag, int(d.name))]; n, e = eff(d); out.setdefault((tag, r['cls']), []).append((n, e))
def show(name, L):
    ns = [a for a, _ in L]; es = [b for _, b in L]
    print(f'{name:28s} n={len(L):2d} wheel-rows-before-close median {st.median(ns):5.1f} (zero in {sum(1 for x in ns if x == 0)})  effort median {st.median(es):.2f} wheel-s (min {min(es):.2f} max {max(es):.2f})')
allw = [x for (t, c), L in out.items() if t == 'pwide' for x in L]; show('pwide all', allw)
for c in ('A_no_contact', 'B_one_finger', 'B2_weak_touch', 'C_both_no_lift', 'D_lifted_unstable', 'success'):
    if ('pwide', c) in out: show('pwide ' + c, out[('pwide', c)])
show('ptrain all', [x for (t, c), L in out.items() if t == 'ptrain' for x in L])
show('teacher replay (preplay)', [x for (t, c), L in out.items() if t == 'preplay' for x in L])
