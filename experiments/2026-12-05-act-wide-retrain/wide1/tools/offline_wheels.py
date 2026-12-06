"""Offline check on TRAINING rows: do the models reproduce the teacher's wheel commands (first step of the chunk)?"""
import sys, json
sys.path.insert(0, '<LOCAL_ROOT>/train/src')
import numpy as np, torch
from harness.grasp_act_data import GraspDataset
from harness.grasp_act_policy import GraspActor
ds = GraspDataset('<LOCAL_ROOT>/train/data-wide1', 'train', image_frontend='seg5_v1')
eps = [0, 50, 100, 150, 200, 250]
idx = []
for e in eps:
    idx += [k for k, (j, i) in enumerate(ds.index) if j == e]
am = np.asarray(ds.stats['action_mean']); asd = np.asarray(ds.stats['action_std'])
for name, path in (('old', '<LOCAL_ROOT>/train/models/solo-act-model-gseg-step4000/actor'), ('new', '<LOCAL_ROOT>/train/out-wide1-main/step-008000/actor')):
    actor = GraspActor.load(path, device='cuda'); pol = actor.policy.eval()
    tp = fp = fn = 0; same_sign = 0; err = []
    n_active = 0
    for k in idx:
        b = ds[k]
        x = {kk: torch.from_numpy(v).unsqueeze(0).cuda() for kk, v in b.items() if kk.startswith('observation.')}
        with torch.inference_mode():
            out = pol.predict_action_chunk(x)[0, 0].cpu().numpy()
        pred = out * asd + am; lab = b['action'][0] * asd + am
        lw, pw = lab[:4], pred[:4]
        la, pa = np.abs(lw).max() > 0.2, np.abs(pw).max() > 0.2
        n_active += la
        tp += la and pa; fn += la and not pa; fp += (not la) and pa
        if la and pa: same_sign += int(np.all(np.sign(lw[np.abs(lw) > .2]) == np.sign(pw[np.abs(lw) > .2])))
        err.append(np.abs(lw - pw).mean())
    print(name, 'rows', len(idx), 'label wheel-active', int(n_active), 'pred active & label active', int(tp), 'missed', int(fn), 'false active', int(fp), 'same sign', same_sign, 'mean|wheel err|', round(float(np.mean(err)), 4))
