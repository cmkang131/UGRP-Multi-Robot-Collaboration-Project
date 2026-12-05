"""Relative L2 change of the ACT weights between checkpoints, per layer group. Parses .safetensors by hand (no torch on Oracle).
Output: data/weights_diff.json. Learned parameters only; BatchNorm running_mean/var are reported separately."""
import json, struct, sys
from pathlib import Path
import numpy as np
M = Path('/home/ubuntu/projects/ugrp/sim2real-work/models')
OUT = Path(__file__).resolve().parent.parent / 'data' / 'weights_diff.json'
PATHS = {'old': M/'solo-act-model-gseg-step4000/actor', 'r1': M/'solo-act-model-wide1-seg-step8000/actor', 'r2': M/'solo-act-model-wide1-histmask-seg-step8000/actor'}
def load(d):
    f = open(d/'model.safetensors', 'rb'); n = struct.unpack('<Q', f.read(8))[0]; h = json.loads(f.read(n)); base = 8+n
    out = {}
    for k, v in h.items():
        assert v['dtype'] == 'F32'
        a, b = v['data_offsets']; f.seek(base+a)
        out[k] = np.frombuffer(f.read(b-a), dtype='<f4').reshape(v['shape']).astype(np.float64)
    return out
def group(k):
    if k.startswith('model.backbone'): return 'backbone'
    if k.startswith('model.encoder.'): return 'encoder'
    if k.startswith('model.decoder.'): return 'decoder'
    if k.startswith('model.vae_encoder.'): return 'vae'
    if k.startswith('model.action_head'): return 'head'
    return 'inputs'   # input projections, positional embeddings, cls embed
def isbuf(k): return k.endswith('running_mean') or k.endswith('running_var') or k.endswith('num_batches_tracked')
W = {n: load(p) for n, p in PATHS.items()}
masked = json.load(open(PATHS['r2']/'adapter.json'))['input_transform']['columns']
assert len(masked) == 128
unm = [i for i in range(252) if i not in set(masked)]
def diff(a, b):
    A, B = W[a], W[b]; assert A.keys() == B.keys()
    num = {}; den = {}; res = {}
    for k in A:
        g = 'bn_stats' if isbuf(k) else group(k)
        d = B[k]-A[k]; num[g] = num.get(g, 0)+float((d**2).sum()); den[g] = den.get(g, 0)+float((A[k]**2).sum())
        res.setdefault('_n', {})[g] = res.setdefault('_n', {}).get(g, 0)+A[k].size
    allp = [k for k in A if not isbuf(k)]
    tn = sum(float(((B[k]-A[k])**2).sum()) for k in allp); td = sum(float((A[k]**2).sum()) for k in allp)
    r = {g: dict(rel_l2=(num[g]/den[g])**.5, n_values=res['_n'][g]) for g in num}
    r['all_params'] = dict(rel_l2=(tn/td)**.5, n_values=sum(A[k].size for k in allp))
    # fine split: backbone stages, encoder/decoder layers, state input projection masked vs other columns
    fine = {}
    def add(name, keys):
        n = sum(float(((B[k]-A[k])**2).sum()) for k in keys); d = sum(float((A[k]**2).sum()) for k in keys); fine[name] = (n/d)**.5
    bk = [k for k in A if k.startswith('model.backbone') and not isbuf(k)]
    add('backbone.conv1+bn1', [k for k in bk if k.startswith('model.backbone.conv1') or k.startswith('model.backbone.bn1')])
    for s in 1, 2, 3, 4: add(f'backbone.layer{s}', [k for k in bk if k.startswith(f'model.backbone.layer{s}.')])
    for i in range(4): add(f'encoder.layer{i}', [k for k in A if k.startswith(f'model.encoder.layers.{i}.')])
    for i in range(1): add('decoder.layer0', [k for k in A if k.startswith('model.decoder.layers.0.')])
    ka = 'model.encoder_robot_state_input_proj.weight'
    for nm, cols in (('state_proj(enc).masked128cols', masked), ('state_proj(enc).other124cols', unm)):
        n = float(((B[ka][:, cols]-A[ka][:, cols])**2).sum()); d = float((A[ka][:, cols]**2).sum()); fine[nm] = (n/d)**.5
    r['fine'] = fine
    return r
out = {'self_check_old_vs_old': diff('old', 'old')['all_params']['rel_l2'], 'n_layers_encoder': sum(1 for k in W['old'] if k.startswith('model.encoder.layers.') and k.endswith('norm1.bias')), 'n_layers_decoder': sum(1 for k in W['old'] if k.startswith('model.decoder.layers.') and k.endswith('norm1.bias'))}
for a, b in (('old', 'r1'), ('old', 'r2'), ('r1', 'r2')): out[f'{a}->{b}'] = diff(a, b)
json.dump(out, open(OUT, 'w'), indent=1)
for k, v in out.items():
    if isinstance(v, dict): print(k, {g: round(x['rel_l2'], 5) for g, x in v.items() if g != 'fine'}); print('   fine', {g: round(x, 5) for g, x in v['fine'].items()})
    else: print(k, v)
