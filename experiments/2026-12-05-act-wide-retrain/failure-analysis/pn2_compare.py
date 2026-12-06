"""n_action_steps 2 (pn2*) vs 8 (pwide/ptrain), same model, same seeds: outcome counts, class transitions, paired success changes, correction gain."""
import json, collections, math, sys
from pathlib import Path
root = Path(__file__).resolve().parent
rows = json.load(open(root/'pose_rows.json'))
def get(tag): return {r['seed']: r for r in rows if r['tag'] == tag}
for base, new in (('pwide', 'pn2wide'), ('ptrain', 'pn2train')):
    B, N = get(base), get(new); common = sorted(set(B) & set(N))
    if not N: print(new, 'no data'); continue
    print(f'== {new} vs {base}: {len(N)} episodes finished, {len(common)} paired')
    print(' n=8 on the same seeds: lift', sum(B[s]['lift'] for s in common), ' release', sum(B[s]['release'] for s in common), '| n=2: lift', sum(N[s]['lift'] for s in common), ' release', sum(N[s]['release'] for s in common))
    print(' n=2 classes:', dict(collections.Counter(N[s]['cls'] for s in common)), '| n=8 classes (same seeds):', dict(collections.Counter(B[s]['cls'] for s in common)))
    tr = collections.Counter((B[s]['cls'][:7], N[s]['cls'][:7]) for s in common)
    print(' transitions n=8 class -> n=2 class:', {f'{a}->{b}': v for (a, b), v in sorted(tr.items())})
    gained = [s for s in common if N[s]['lift'] and not B[s]['lift']]; lost = [s for s in common if B[s]['lift'] and not N[s]['lift']]
    print(f' paired: gained {len(gained)} {gained}, lost {len(lost)} {lost}', end='')
    n = len(gained)+len(lost)
    if n:   # exact two-sided McNemar (binomial) p
        k = min(len(gained), len(lost)); p = min(1.0, 2*sum(math.comb(n, i) for i in range(k+1))/2**n); print(f'; McNemar exact p = {p:.2f}')
    else: print()
