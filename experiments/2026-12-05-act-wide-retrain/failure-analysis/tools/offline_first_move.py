"""Offline, TRAINING episodes: at the teacher's FIRST wheel-active row of each episode (the moment the robot must start moving from standstill, empty
command history) and the 3 rows after it, does the model's first-step wheel command move too?  Usage: offline_first_move.py name=actor_dir ..."""
import sys, json
sys.path.insert(0, '/home/ubuntu/train/src')
import numpy as np, torch
from harness.grasp_act_data import GraspDataset
from harness.grasp_act_policy import GraspActor
from harness.beamact_input import transform_state
ds = GraspDataset('/home/ubuntu/train/data-wide1', 'train', image_frontend='seg5_v1')
am = np.asarray(ds.stats['action_mean']); asd = np.asarray(ds.stats['action_std'])
eps = list(range(0, 298, 12))   # 25 episodes
by_ep = {}
for k, (j, i) in enumerate(ds.index):
    if j in eps: by_ep.setdefault(j, {})[i] = k
first = {}
for j in eps:
    for i in sorted(by_ep[j]):
        lab = (ds[by_ep[j][i]]['action'][0] * asd + am)[:4]
        if np.abs(lab).max() > 0.2:
            first[j] = i; break
print('first teacher wheel-active row index per episode:', first, flush=True)
for spec in sys.argv[1:]:
    name, path = spec.split('=', 1)
    actor = GraspActor.load(path, device='cuda'); pol = actor.policy.eval(); mask = getattr(actor, 'history_mask', 'off')
    res = {}
    for off in (-3, 0, 1, 2, 3):
        n = hit = 0; pa_total = 0
        for j, f in first.items():
            i = f + off
            if i not in by_ep[j]: continue
            b = ds[by_ep[j][i]]
            st = transform_state(b['observation.state'], mask)
            x = {kk: torch.from_numpy(v).unsqueeze(0).cuda() for kk, v in b.items() if kk.startswith('observation.')}
            x['observation.state'] = torch.from_numpy(np.asarray(st, np.float32)).unsqueeze(0).cuda()
            with torch.inference_mode():
                out = pol.predict_action_chunk(x)[0, 0].cpu().numpy()
            pred = (out * asd + am)[:4]; lab = (b['action'][0] * asd + am)[:4]
            la, pa = np.abs(lab).max() > 0.2, np.abs(pred).max() > 0.2
            n += 1; pa_total += int(pa); hit += int(la and pa)
        res[f'first{off:+d}'] = dict(rows=n, pred_wheel_active=pa_total, teacher_active_and_pred_active=hit)
    print(name, mask, json.dumps(res), flush=True)
    del actor, pol; torch.cuda.empty_cache()
