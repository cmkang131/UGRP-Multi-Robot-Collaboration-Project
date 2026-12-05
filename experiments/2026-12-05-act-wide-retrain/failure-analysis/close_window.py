"""Cube vs finger geometry around the close for the aligned-but-failed (C, D) vs successes: finger height relative to the cube centre,
finger mid forward/left offset and finger gap at the close command and 0.5 s later (pose.jsonl, base frame)."""
import json, math
from pathlib import Path
root = Path(__file__).resolve().parent
rows = {r['seed']: r for r in json.load(open(root/'pose_rows.json')) if r['tag'] == 'pwide'}
def rd(p): return [json.loads(l) for l in open(p)]
def rel(p, q):
    x, y, yaw = p['base']; dx, dy = q[0]-x, q[1]-y
    return math.cos(yaw)*dx + math.sin(yaw)*dy, -math.sin(yaw)*dx + math.cos(yaw)*dy
print('seed cls | at close cmd: finger z - cube z (cm) | +0.5 s: fmid_fwd_off fmid_left_off gap(cm) cube_z(cm) cube_moved_since_close(cm)')
for s in sorted(rows):
    r = rows[s]
    if r['cls'] not in ('C_both_no_lift', 'D_lifted_unstable', 'success'): continue
    P = rd(root/'pose/pwide'/str(s)/'pose.jsonl'); C = rd(root/'pose/pwide'/str(s)/'commands.jsonl')
    ic = next(i for i, c in enumerate(C) if c['command']['pwm']['1'] < 1700); pc = P[ic]; pe = P[min(ic+5, len(P)-1)]
    zf = sum(f[2] for f in pc['fingers'])/2 - pc['cargo'][2]
    fl = [rel(pe, f[:2]) for f in pe['fingers']]; cl = rel(pe, pe['cargo'][:2]); mid = ((fl[0][0]+fl[1][0])/2, (fl[0][1]+fl[1][1])/2)
    print(s, r['cls'][:7], f"| {zf*100:5.1f} | {(mid[0]-cl[0])*100:5.1f} {(mid[1]-cl[1])*100:5.1f} {math.dist(fl[0], fl[1])*100:4.1f} {pe['cargo'][2]*100:4.1f} {math.dist(pe['cargo'][:2], pc['cargo'][:2])*100:4.1f}")
