"""How many of the student's pre-close wheel entries lie in the sim dead zone?  decode_action (harness/grasp_act_contract.py): |w| < 0.155 -> 0, otherwise clamp(|w|, 0.31, 0.40).
The sim does not move for values <= 0.32 (sim_pulse_reference.jsonl: 0.31/0.32 -> 0.01-0.02 mm per 0.1 s pulse).  Teacher entries are all 0.35 x 0.04 s."""
import json, glob, collections, statistics as st
rows = {(r['tag'], r['seed']): r for r in json.load(open('pose_rows.json'))}
def stats(tag):
    out = []
    for f in sorted(glob.glob(f'pose/{tag}/*/commands.jsonl')):
        s = int(f.split('/')[2]); cm = [json.loads(l) for l in open(f)]
        ic = next((i for i, r in enumerate(cm) if r['command']['pwm']['1'] < 1700), len(cm))
        V = [abs(a) for r in cm[:ic] for a in r['command']['wheels'] if abs(a) > 0]
        mv = sum(v > 0.32 for v in V)
        out.append(dict(seed=s, n=len(V), moving=mv, at_floor=sum(abs(v-0.31) < 1e-6 for v in V), lift=rows[(tag, s)]['lift'], cls=rows[(tag, s)]['cls'], gain_lat=(rows[(tag, s)].get('left0', 0)-rows[(tag, s)].get('left_c', 0))))
    return out
for tag in ('pwide', 'ptrain'):
    X = [x for x in stats(tag) if x['n']]
    tot = sum(x['n'] for x in X); mv = sum(x['moving'] for x in X); fl = sum(x['at_floor'] for x in X)
    print(f'{tag}: {len(X)} episodes with wheel entries; {tot} entries; exactly 0.31 (clamp floor): {fl} ({fl/tot:.0%}); 0.31-0.32 dead zone: {tot-mv} ({(tot-mv)/tot:.0%}); moving (>0.32): {mv} ({mv/tot:.0%})')
    for lab, grp in (('success', [x for x in X if x['lift']]), ('fail', [x for x in X if not x['lift']])):
        if grp: print(f'   {lab:7s} n={len(grp):2d}: moving entries per episode median {st.median(x["moving"] for x in grp):.0f}, share moving median {st.median(x["moving"]/x["n"] for x in grp):.2f}, entries per episode median {st.median(x["n"] for x in grp):.0f}')
X = [x for x in stats('pwide') if x['n']]
import numpy as np
print('episodes with 0 moving entries (all entries in dead zone):', sum(x['moving'] == 0 for x in X), 'of', len(X), '; of the 40 episodes', 40-len(X), 'had no wheel entry at all')
print('corr(moving entries, |lateral correction| cm) over pwide:', np.corrcoef([x['moving'] for x in X], [abs(x['gain_lat'])*100 for x in X])[0, 1].round(2))
