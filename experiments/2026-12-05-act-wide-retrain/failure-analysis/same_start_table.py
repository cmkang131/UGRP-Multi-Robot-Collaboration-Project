"""Same start pose, student (histmask step8000, closed loop) vs teacher commands replayed through the same runner.  Training seeds 87000-87007 (8 replays done).
Columns: start offset of the cube in the base frame (lateral cm, yaw deg, forward cm), then geometry at the close command and outcome class.
Also: lateral-only split of the 39 wide-eval episodes that closed."""
import json, collections
from pathlib import Path
root = Path(__file__).resolve().parent
rows = json.load(open(root/'pose_rows.json'))
P = {r['seed']: r for r in rows if r['tag'] == 'ptrain'}; T = {r['seed']: r for r in rows if r['tag'] == 'preplay'}
print('seed kind | start lat_cm yaw_deg fwd_cm | STUDENT class lat_cm yaw_deg fwd_cm base_moved_cm | TEACHER-REPLAY class lat_cm yaw_deg fwd_cm base_moved_cm')
for s in sorted(set(P) & set(T)):
    p, t = P[s], T[s]
    f = lambda r: f"{r['cls'][:9]:9s} {r['left_c']*100:5.1f} {r['yaw_c']:6.1f} {r['fwd_c']*100:5.1f} {r['base_moved']*100:4.1f}"
    print(f"{s} {p['kind'][:3]} | {p['left0']*100:5.1f} {p['yaw0']:6.1f} {p['fwd0']*100:5.1f} | {f(p)} | {f(t)}")
print('student on the same 8 seeds: lift', sum(P[s]['lift'] for s in set(P) & set(T)), 'of 8; teacher replay lift', sum(T[s]['lift'] for s in set(P) & set(T)), 'of 8')
R = [r for r in rows if r['tag'] == 'pwide' and 'fwd_c' in r]
for thr in (0.01, 0.02):
    a = [r for r in R if abs(r['left_c']) > thr]; b = [r for r in R if abs(r['left_c']) <= thr]
    print(f'wide-eval |lateral at close| > {thr*100:.0f} cm: n={len(a)} successes={sum(r["lift"] for r in a)} {dict(collections.Counter(r["cls"] for r in a))};  <= {thr*100:.0f} cm: n={len(b)} successes={sum(r["lift"] for r in b)} {dict(collections.Counter(r["cls"] for r in b))}')
