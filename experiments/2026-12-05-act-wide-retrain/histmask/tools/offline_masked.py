"""Offline sanity on TRAINING episodes: does a model reproduce the teacher's wheel command (first step of the chunk) at the START of an episode,
where the issued-command history is empty?  Usage: offline_masked.py name=actor_dir [name=actor_dir ...]
Episode start = rows with in-episode index < 10 (history empty); approach = index < 80. Teacher active = max |wheel| > 0.2.
For a masked actor the same transform_state used at training/deployment is applied to the normalized state first."""
import sys, json
sys.path.insert(0, '/home/ubuntu/train/src')
import numpy as np, torch
from harness.grasp_act_data import GraspDataset
from harness.grasp_act_policy import GraspActor
from harness.beamact_input import transform_state
ds = GraspDataset('/home/ubuntu/train/data-wide1', 'train', image_frontend='seg5_v1')
eps = list(range(0, 298, 25))
rows = [(k, i) for k, (j, i) in enumerate(ds.index) if j in eps and i < 80]
am = np.asarray(ds.stats['action_mean']); asd = np.asarray(ds.stats['action_std'])
result = {}
for spec in sys.argv[1:]:
    name, path = spec.split('=', 1)
    actor = GraspActor.load(path, device='cuda'); pol = actor.policy.eval(); mask = getattr(actor, 'history_mask', 'off')
    stat = {w: dict(n=0, lab=0, pred=0, both=0, sign=0, err=[], mag_lab=[], mag_pred=[]) for w in ('start<10', 'approach<80')}
    for k, i in rows:
        b = ds[k]
        state = transform_state(b['observation.state'], mask)
        x = {kk: torch.from_numpy(v).unsqueeze(0).cuda() for kk, v in b.items() if kk.startswith('observation.')}
        x['observation.state'] = torch.from_numpy(np.asarray(state, np.float32)).unsqueeze(0).cuda()
        with torch.inference_mode():
            out = pol.predict_action_chunk(x)[0, 0].cpu().numpy()
        pred = (out * asd + am)[:4]; lab = (b['action'][0] * asd + am)[:4]
        la, pa = np.abs(lab).max() > 0.2, np.abs(pred).max() > 0.2
        for w, cond in (('start<10', i < 10), ('approach<80', True)):
            if not cond: continue
            s = stat[w]; s['n'] += 1; s['lab'] += int(la); s['pred'] += int(pa); s['both'] += int(la and pa)
            if la:
                s['sign'] += int(la and np.all(np.sign(lab[np.abs(lab) > .2]) == np.sign(pred[np.abs(lab) > .2])))
                s['err'].append(float(np.abs(lab - pred).mean())); s['mag_lab'].append(float(np.abs(lab).max())); s['mag_pred'].append(float(np.abs(pred).max()))
    res = {w: dict(rows=s['n'], teacher_active=s['lab'], pred_active=s['pred'], both=s['both'], same_sign=s['sign'],
                   mean_abs_wheel_err_on_teacher_active=round(float(np.mean(s['err'])), 4) if s['err'] else None,
                   mean_max_abs_wheel_teacher=round(float(np.mean(s['mag_lab'])), 3) if s['mag_lab'] else None,
                   mean_max_abs_wheel_pred_on_teacher_active=round(float(np.mean(s['mag_pred'])), 3) if s['mag_pred'] else None) for w, s in stat.items()}
    result[name] = dict(history_mask=mask, **res)
    print(name, json.dumps(result[name]), flush=True)
    del actor, pol; torch.cuda.empty_cache()
print('EPISODES', eps, 'ROWS', len(rows))
