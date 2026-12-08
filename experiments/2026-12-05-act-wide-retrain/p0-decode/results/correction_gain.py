"""How much of the start offset does the controller remove before the gripper closes?  Needed = cargo-in-base-frame at tick 0 minus the target (0.200 fwd, 0 left, 0 yaw);
executed = change of that quantity until the close command.  slope = fraction of the needed correction that was executed (1.0 = perfect)."""
import json, math, sys
from pathlib import Path
import numpy as np
root = Path(__file__).resolve().parent
rows = json.load(open(root/'pose_rows.json'))
def fit(tag):
    R = [r for r in rows if r['tag'] == tag and 'fwd_c' in r]
    out = {}
    for name, k0, kc, tgt in (('lateral(left) m', 'left0', 'left_c', 0.0), ('forward m', 'fwd0', 'fwd_c', 0.200), ('yaw deg', 'yaw0', 'yaw_c', 0.0)):
        need = np.array([r[k0]-tgt for r in R]); res = np.array([r[kc]-tgt for r in R])
        corr = need - res                       # what was actually removed
        slope = float(np.dot(need, corr)/np.dot(need, need))
        out[name] = dict(n=len(R), need_rms=round(float(np.sqrt(np.mean(need**2))), 4), left_rms=round(float(np.sqrt(np.mean(res**2))), 4), gain=round(slope, 2))
    return out
for tag in sys.argv[1:]:
    print(tag, json.dumps(fit(tag)))

# direction check: does the executed correction have the sign of the needed correction?
for tag in sys.argv[1:]:
    R = [r for r in rows if r['tag'] == tag and 'fwd_c' in r]
    for name, k0, kc, tgt in (('lateral', 'left0', 'left_c', 0.0), ('yaw', 'yaw0', 'yaw_c', 0.0)):
        need = np.array([r[k0]-tgt for r in R]); corr = need - np.array([r[kc]-tgt for r in R])
        big = np.abs(need) > (0.02 if name == 'lateral' else 8)   # only episodes that needed a real correction
        same = int(np.sum(np.sign(need[big]) == np.sign(corr[big]))); 
        print(f'{tag} {name}: needed |{"2cm" if name=="lateral" else "8deg"}|+ in {int(big.sum())} eps; correction has the right sign in {same}; corr(need, executed)={np.corrcoef(need, corr)[0,1]:.2f}; median executed/needed in those = {np.median(corr[big]/need[big]):.2f}')
