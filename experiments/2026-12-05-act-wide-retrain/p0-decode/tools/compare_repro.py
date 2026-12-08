"""Layered comparison of one new run directory against a saved reference run (same seed).
usage: compare_repro.py <new_dir> <ref_dir>    each holds summary.json (with `artifacts` sha256 map) and commands.jsonl.
Layers: L0 scene/start files, L1 rendered frames (rgb/r1/*.jpg), L2 student inputs + chunk predictions, L3 commands.jsonl, outcome."""
import json, sys, re
from pathlib import Path
new, ref = Path(sys.argv[1]), Path(sys.argv[2])
a, b = json.load(open(new/'summary.json')), json.load(open(ref/'summary.json'))
A, B = a['artifacts'], b['artifacts']
def same(k): return k in A and k in B and A[k] == B[k]
print('seed', a['seed'], '| outcome new', (a.get('lift_success'), a.get('release_success'), a.get('failure_reason')), 'ref', (b.get('lift_success'), b.get('release_success'), b.get('failure_reason')), '| sim_s new/ref', a.get('sim_s'), b.get('sim_s'))
for k in ('scene.xml', 'scene.json', 'camera-runtime.json', 'initial-issued.json', 'plan.json'):
    print(f'L0 {k:22s}', 'MATCH' if same(k) else f'DIFF new={A.get(k, "-")[:12]} ref={B.get(k, "-")[:12]}')
rgb = sorted(k for k in B if k.startswith('rgb/'))
key = lambda k: int(re.findall(r'(\d+)', k)[-1])
rgb.sort(key=key)
m = [same(k) for k in rgb]
first_bad = next((i for i, x in enumerate(m) if not x), None)
print(f'L1 rgb frames: ref {len(rgb)}, new {sum(1 for k in A if k.startswith("rgb/"))}, identical {sum(m)}, first differing index {first_bad}')
for k in ('student-inputs.jsonl', 'chunk-predictions.jsonl', 'commands.jsonl', 'eval-only.jsonl'):
    print(f'L2/3 {k:24s}', 'MATCH' if same(k) else f'DIFF new={A.get(k, "-")[:12]} ref={B.get(k, "-")[:12]}')
ca = [json.loads(l) for l in open(new/'commands.jsonl')]; cb = [json.loads(l) for l in open(ref/'commands.jsonl')]
d = next((i for i, (x, y) in enumerate(zip(ca, cb)) if x != y), None)
print(f'commands rows new {len(ca)} ref {len(cb)}; first differing row {d if d is not None else ("none" if len(ca) == len(cb) else "length only")}')
if d is not None:
    print('  new', json.dumps(ca[d])[:300]); print('  ref', json.dumps(cb[d])[:300])
