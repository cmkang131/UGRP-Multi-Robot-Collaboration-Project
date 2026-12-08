"""Success rate vs how well the cargo was aligned at the close command (pwide = 40 wide-eval reruns with pose logging)."""
import json, numpy as np, collections
rows = [r for r in json.load(open('pose_rows.json')) if r['tag'] == 'pwide']
R = [r for r in rows if 'fwd_c' in r]
print('episodes with a close command:', len(R), 'of', len(rows), '(no close command:', [r['seed'] for r in rows if 'fwd_c' not in r], ')')
def al(r, lat, yaw, fwd): return abs(r['left_c']) <= lat and abs(r['yaw_c']) <= yaw and abs(r['fwd_c'] - .2) <= fwd
for lat, yaw, fwd in ((.02, 10, .03), (.01, 10, .03), (.02, 15, .03)):
    a = [r for r in R if al(r, lat, yaw, fwd)]; n = [r for r in R if not al(r, lat, yaw, fwd)]
    print(f'aligned(|left|<={lat*100:.0f}cm,|yaw|<={yaw}deg,|fwd-20|<={fwd*100:.0f}cm): n={len(a)} success={sum(r["lift"] for r in a)} classes={dict(collections.Counter(r["cls"] for r in a))} | not aligned: n={len(n)} success={sum(r["lift"] for r in n)} classes={dict(collections.Counter(r["cls"] for r in n))}')
for c in ('A_no_contact', 'B_one_finger', 'B2_weak_touch', 'C_both_no_lift', 'D_lifted_unstable', 'success'):
    X = [r for r in R if r['cls'] == c]
    if X: print(f'{c:18s} n={len(X):2d} |left| cm median {np.median([abs(r["left_c"]) for r in X])*100:.1f} (max {max(abs(r["left_c"]) for r in X)*100:.1f})  |yaw| deg median {np.median([abs(r["yaw_c"]) for r in X]):.1f}  |fwd-20| cm median {np.median([abs(r["fwd_c"]-.2) for r in X])*100:.1f}')
