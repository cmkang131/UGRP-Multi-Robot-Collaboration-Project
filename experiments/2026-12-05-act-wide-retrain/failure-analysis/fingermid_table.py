"""Lateral error measured against the FINGER midline (not the base axis): cube centre vs mid-point of the two finger geoms at the close command.
Also: finger height above the cube centre at the close command (cube half-height 1.6 cm; a finger resting on the cube top gives ~2.2-2.3 cm)."""
import json, math, collections
from pathlib import Path
root = Path(__file__).resolve().parent
import sys
TAG = sys.argv[1] if len(sys.argv) > 1 else 'pwide'
rows = {r['seed']: r for r in json.load(open(root/'pose_rows.json')) if r['tag'] == TAG and 'fwd_c' in r}
def rd(p): return [json.loads(l) for l in open(p)]
def rel(p, q):
    x, y, yaw = p['base']; dx, dy = q[0]-x, q[1]-y
    return math.cos(yaw)*dx + math.sin(yaw)*dy, -math.sin(yaw)*dx + math.cos(yaw)*dy
out = []
for s, r in sorted(rows.items()):
    P = rd(root/'pose'/TAG/str(s)/'pose.jsonl'); C = rd(root/'pose'/TAG/str(s)/'commands.jsonl')
    ic = next(i for i, c in enumerate(C) if c['command']['pwm']['1'] < 1700); p = P[min(ic, len(P)-1)]
    cf, cl = rel(p, p['cargo'][:2]); fl = [rel(p, f[:2]) for f in p['fingers']]
    lat = (fl[0][1]+fl[1][1])/2 - cl                      # finger midline minus cube centre (left +), m
    fwd = (fl[0][0]+fl[1][0])/2 - cf
    zf = max(f[2] for f in p['fingers']) - p['cargo'][2]  # highest finger above cube centre
    out.append(dict(seed=s, cls=r['cls'], lift=r['lift'], lat=lat, fwd=fwd, zmax=zf))
json.dump(out, open(root/f'fingermid_rows_{TAG}.json', 'w'), indent=1)
print('thr |cube - finger midline|: n_within success classes(within) | n_outside success')
for thr in (0.004, 0.005, 0.007, 0.01, 0.02):
    a = [o for o in out if abs(o['lat']) <= thr]; b = [o for o in out if abs(o['lat']) > thr]
    print(f'{thr*100:.1f} cm: {len(a):2d} within, {sum(o["lift"] for o in a)} success {dict(collections.Counter(o["cls"][:7] for o in a))} | {len(b):2d} outside, {sum(o["lift"] for o in b)} success')
print('class |cube-finger midline| lateral cm: median / max ; finger-above-cube-centre cm median / max ; share with a finger >=1.9 cm above the cube centre (resting on top)')
for c in ('success', 'A_no_contact', 'B_one_finger', 'B2_weak_touch', 'C_both_no_lift', 'D_lifted_unstable'):
    X = [o for o in out if o['cls'] == c]
    if X:
        import statistics as st
        print(f"{c:18s} n={len(X):2d} lat {st.median(abs(o['lat']) for o in X)*100:4.1f} / {max(abs(o['lat']) for o in X)*100:4.1f}   z {st.median(o['zmax'] for o in X)*100:4.1f} / {max(o['zmax'] for o in X)*100:4.1f}   on_top {sum(o['zmax']>=0.019 for o in X)} of {len(X)}")
