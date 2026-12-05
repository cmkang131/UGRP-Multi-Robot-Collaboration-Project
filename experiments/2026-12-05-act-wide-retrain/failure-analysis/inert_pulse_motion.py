"""Do wheel rows whose entries are all <= 0.32 move the simulated base?  Per episode (pwide + ptrain), before the close command:
path length of the base (sum |d xy|), total |d yaw|, and the number of rows by type: moving (any entry > 0.32), inert-only (entries present, all <= 0.32), mixed (both)."""
import json, glob, math
import numpy as np
def rd(p): return [json.loads(l) for l in open(p)]
E = []
for tag in ('pwide', 'ptrain'):
    for d in sorted(glob.glob(f'pose/{tag}/*/')):
        cm = rd(d+'commands.jsonl'); P = rd(d+'pose.jsonl')
        ic = next((i for i, r in enumerate(cm) if r['command']['pwm']['1'] < 1700), len(cm)); ic = min(ic, len(P)-1)
        mv = inert = mixed = 0
        for r in cm[:ic]:
            V = [abs(a) for a in r['command']['wheels'] if abs(a) > 0]
            if not V: continue
            hi = [v > 0.32 for v in V]
            if all(hi): mv += 1
            elif not any(hi): inert += 1
            else: mixed += 1
        path = sum(math.dist(P[i]['base'][:2], P[i-1]['base'][:2]) for i in range(1, ic+1))*100
        yaw = sum(abs(P[i]['base'][2]-P[i-1]['base'][2]) for i in range(1, ic+1))*180/math.pi
        E.append(dict(tag=tag, seed=int(d.split('/')[2]), mv=mv, inert=inert, mixed=mixed, path=path, yaw=yaw))
print('episodes', len(E))
inert_only = [e for e in E if e['mv'] == 0 and e['mixed'] == 0 and e['inert'] > 0]; none = [e for e in E if e['mv']+e['inert']+e['mixed'] == 0]
for name, g in (('episodes with inert-only rows (no moving/mixed rows)', inert_only), ('episodes with no wheel row before the close', none)):
    print(f'{name}: n={len(g)}  base path cm median {np.median([e["path"] for e in g]):.2f} (max {max(e["path"] for e in g):.2f})  |yaw| deg median {np.median([e["yaw"] for e in g]):.2f} (max {max(e["yaw"] for e in g):.2f})  inert rows median {np.median([e["inert"] for e in g]) if g and g[0]["inert"] else 0}')
X = np.array([[e['mv'], e['inert'], e['mixed']] for e in E], float); 
for tgt in ('path', 'yaw'):
    y = np.array([e[tgt] for e in E]); A = np.c_[X, np.ones(len(E))]
    c, *_ = np.linalg.lstsq(A, y, rcond=None); print(f'regress {tgt} on [moving rows, inert-only rows, mixed rows, 1]: coefficients per row {np.round(c[:3], 3)}, intercept {c[3]:.2f}; R^2 {1-np.sum((y-A@c)**2)/np.sum((y-y.mean())**2):.2f}')
print('rows by type, all episodes: moving', int(X[:, 0].sum()), 'inert-only', int(X[:, 1].sum()), 'mixed', int(X[:, 2].sum()))
