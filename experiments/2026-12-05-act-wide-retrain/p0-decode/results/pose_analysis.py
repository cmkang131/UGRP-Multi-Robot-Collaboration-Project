"""Geometry at the moment the gripper is told to close, for the student reruns (pwide/ptrain) and the teacher-command replays (preplay).
All values in the robot base frame (x forward, y left), metres / degrees."""
import json, math, sys, glob
from pathlib import Path
import numpy as np
root = Path(__file__).resolve().parent
def rd(p): return [json.loads(l) for l in open(p)]
def wrap90(a): return (a + math.pi/4) % (math.pi/2) - math.pi/4
def episode(d):
    pose = rd(d/'pose.jsonl'); cmd = rd(d/'commands.jsonl'); ev = rd(d/'eval-only.jsonl'); sm = json.load(open(d/'summary.json'))
    # close command: first row where the gripper servo 1 goes below 1700 (open = ~2000, closed = ~1500)
    ic = next((i for i, r in enumerate(cmd) if r['command']['pwm']['1'] < 1700), None)
    out = dict(seed=sm['seed'], kind=sm['object_kind'], lift=bool(sm['lift_success']), release=bool(sm['release_success']), reason=sm.get('failure_reason'))
    g = [r for r in ev if r['skill'] == 'grasp']
    f0 = max(r['forces'][0] for r in g); f1 = max(r['forces'][1] for r in g); clr = max(r['clearance'] for r in g)
    out.update(f0=f0, f1=f1, clr=clr)
    def rel(p, q):  # position q (world xy) in base frame of pose p
        x, y, yaw = p['base']; dx, dy = q[0]-x, q[1]-y
        return math.cos(yaw)*dx + math.sin(yaw)*dy, -math.sin(yaw)*dx + math.cos(yaw)*dy
    p0 = pose[0]; fw0, lf0 = rel(p0, p0['cargo'][:2]); out.update(fwd0=fw0, left0=lf0, yaw0=math.degrees(wrap90(p0['cargo_yaw'] - p0['base'][2])))
    if ic is not None:
        pc = pose[min(ic, len(pose)-1)]
        fw, lf = rel(pc, pc['cargo'][:2]); out.update(t_close=cmd[ic]['command']['t'], fwd_c=fw, left_c=lf, yaw_c=math.degrees(wrap90(pc['cargo_yaw'] - pc['base'][2])))
        fl = [rel(pc, f[:2]) for f in pc['fingers']]
        mid = ((fl[0][0]+fl[1][0])/2, (fl[0][1]+fl[1][1])/2)
        out.update(fmid_fwd_off=mid[0]-fw, fmid_left_off=mid[1]-lf, fgap=math.dist(fl[0], fl[1]), base_moved=math.dist(pc['base'][:2], p0['base'][:2]),
                   base_yaw_change=math.degrees(pc['base'][2]-p0['base'][2]), cargo_moved=math.dist(pc['cargo'][:2], p0['cargo'][:2]))
        # cargo displacement 1.0 s after the close command (pushed by a single finger?)
        pe = pose[min(ic+10, len(pose)-1)]; out['cargo_moved_after_close_1s'] = math.dist(pe['cargo'][:2], pc['cargo'][:2])
        out['cargo_z_after_close_1s'] = pe['cargo'][2]
    out['wheel_rows_grasp'] = sum(1 for r in cmd if r['skill'] == 'grasp' and max(abs(w) for w in r['command']['wheels']) > 0 and (ic is None or r['command']['t'] <= cmd[ic]['command']['t']))
    return out
def cls(o):
    if o['lift']: return 'success'
    m = max(o['f0'], o['f1']); n = min(o['f0'], o['f1'])
    if m < .05: return 'A_no_contact'
    if n < .5 and m >= .5: return 'B_one_finger'
    if n < .5: return 'B2_weak_touch'
    if o['clr'] <= .012: return 'C_both_no_lift'
    return 'D_lifted_unstable'
if __name__ == '__main__':
    rows = []
    for tag in sys.argv[1:]:
        for d in sorted((root/'pose'/tag).glob('*')):
            if (d/'pose.jsonl').exists() and (d/'summary.json').exists():
                try: o = episode(d); o['tag'] = tag; o['cls'] = cls(o); rows.append(o)
                except Exception as e: print('skip', d, e)
    json.dump(rows, open(root/'pose_rows.json', 'w'), indent=1)
    import collections
    for tag in sys.argv[1:]:
        R = [r for r in rows if r['tag'] == tag]
        print('==', tag, len(R), dict(collections.Counter(r['cls'] for r in R)))
        for c in sorted(set(r['cls'] for r in R)):
            S = [r for r in R if r['cls'] == c and 'fwd_c' in r]
            if not S: continue
            f = lambda k: (round(float(np.mean([r[k] for r in S])), 3), round(float(np.std([r[k] for r in S])), 3))
            print(f'  {c:14s} n={len(S):2d} fwd_c {f("fwd_c")} left_c {f("left_c")} yaw_c(deg) {f("yaw_c")} fmid_left_off {f("fmid_left_off")} fmid_fwd_off {f("fmid_fwd_off")} fgap {f("fgap")} base_moved {f("base_moved")} cargo_moved_before_close {f("cargo_moved")} wheelrows {f("wheel_rows_grasp")}')
