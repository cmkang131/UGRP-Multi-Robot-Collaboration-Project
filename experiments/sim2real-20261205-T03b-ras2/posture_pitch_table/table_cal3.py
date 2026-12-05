"""Measure the cube's lower-edge pixels at every approach posture for several known cube distances (ras2).
Truth: far posture (offset 14, tape-checked) for positions visible there; odometry (10.75 mm/pulse, measured both ways) otherwise."""
import sys, json, math, time, os, importlib.util
from pathlib import Path
import numpy as np
T = Path('/home/ubuntu/projects/ugrp/sim2real-work/wt/wheel-dr-prep')
sys.path.insert(0, str(T)); sys.path.insert(0, str(T / 'solo_pipeline'))
os.environ.update({'UGRP_APPROACH_CONTACT_TARGET_M':'0.17','UGRP_RED_HUE_MAX':'0','UGRP_RED_HUE_MIN_HIGH':'158','UGRP_RED_SAT_MIN':'185','UGRP_RED_V_MIN':'150','UGRP_RED_GLARE_V_MIN':'240','UGRP_RED_GLARE_SAT_MIN':'24'})
from real_robot.server import RobotLink
from real_robot.camera import CameraLink
def load(name, rel):
    s = importlib.util.spec_from_file_location(name, T/rel); m = importlib.util.module_from_spec(s); s.loader.exec_module(m); return m
gp = load('gp', 'solo_pipeline/harness/approach_survey_v1_parts/ground_projection.py')
ac = load('ac', 'solo_pipeline/harness/approach_survey_v1_parts/approach_core.py')
out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
P = [('d030',700,2440),('d027',670,2440),('d025',640,2440),('d023',600,2460),('d022',556,2476),('d020',500,2500)]
rl = RobotLink('ras2', 8765, 3.0); cam = CameraLink('ras2', 8766, 3.0)
while cam.newest() is None: time.sleep(0.05)
FAR = {1:2000,3:740,4:2320,5:1320,6:1500}
def post(p3,p4): return {1:2000,3:p3,4:p4,5:1320,6:1500}
def go(p3,p4):
    rl.init_servos({str(k): int(v) for k, v in post(p3,p4).items()}, 1.0); time.sleep(3.2)
def grab(n=5):
    res = []
    for _ in range(n):
        hdr, jpg = cam.newest()
        comps = ac.components(jpg, 'red')
        if comps:
            b = comps[0]
            res.append({'A': b['A'], 'bbox': [b['x0'], b['y0'], b['x1'], b['y1']], 'whole': bool(ac._is_whole(b)), 'clipped': bool(b['clipped']),
                        'bottom': np.asarray(b['bottom_pixels']).tolist(), 'cx': b['cx'], 'cy': b['cy'], 'n': len(comps)})
        time.sleep(0.12)
    return res, jpg
def far_contact():
    go(740, 2320)
    res, jpg = grab(6)
    pts = []
    for r in res:
        if r['whole'] and not r['clipped'] and r['bbox'][3] < 470:
            blob = {'bottom_pixels': r['bottom'], 'clipped': False}
            gp.set_camera_pitch_offset_deg(14.0)
            c = None
            import numpy as _np
            uv = _np.asarray(r['bottom'], float)
            hits = gp.project_pixels(uv, FAR)
            if _np.isfinite(hits).all() and len(uv) >= 6:
                hits = hits[_np.argsort(uv[:,0], kind='stable')]
                c = ((_np.median(hits[:3],0) + _np.median(hits[-3:],0))/2.).tolist()
                pts.append(c)
    return (np.median(np.array(pts),0).tolist() if pts else None), len(pts)
def pulses(n, sign):
    for i in range(n):
        r = rl.send({'t': round(i*0.1,3), 'wheels': [sign*0.35]*4, 'duration_s': [0.10]*4, 'pwm': {str(k): int(v) for k,v in FAR.items()}})
        if r.get('status') != 'applied': raise SystemExit(f'rejected {r}')
        time.sleep(0.25)
    time.sleep(1.0)
data = {'positions': []}
rl.init_servos({str(k): int(v) for k, v in FAR.items()}, 1.0); time.sleep(2.0)
X_START = 0.2175 + 0.0108*23     # cube front distance at the start of this run (odometry chain from table_cal2)
fwd_total = 0
for step in (20, 2, 2, 2):
    go(740, 2320); pulses(step, 1); fwd_total += step
    x_front = X_START - 0.01065*fwd_total
    truth = {'fwd_pulses': fwd_total, 'x_front_odo': x_front}
    rec = {'truth': truth, 'postures': {}}
    print('POS TRUTH', json.dumps(truth), flush=True)
    for name, p3, p4 in P:
        go(p3, p4); res, jpg = grab(5)
        rec['postures'][name] = {'p3': p3, 'p4': p4, 'frames': res}
        (out / f'pos_f{fwd_total:02d}_{name}.jpg').write_bytes(jpg)
        print(f'pos f{fwd_total} {name}: n={len(res)}', [(r['A'], r['bbox'], r['whole']) for r in res[-1:]], flush=True)
    data['positions'].append(rec)
rl.init_servos({str(k): int(v) for k, v in FAR.items()}, 1.0); time.sleep(1.5); rl.stop('cal end')
json.dump(data, open(out / 'table_cal.json', 'w'))
print('done', flush=True)
