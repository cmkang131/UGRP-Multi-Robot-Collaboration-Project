"""ras2 strafe gain: lateral shift of a static cube (lowest-pixel/contact projection in the warped near view) per strafe pulse."""
import sys, json, math, time, importlib.util
from pathlib import Path
import numpy as np
T = Path('/home/ubuntu/projects/ugrp/sim2real-work/wt/wheel-dr-prep')
sys.path.insert(0, str(T)); sys.path.insert(0, str(T / 'solo_pipeline'))
from real_robot.adapter import Sim2RealAdapter
from real_robot.server import RobotLink
from real_robot.camera import CameraLink
out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
def load(name, rel):
    s = importlib.util.spec_from_file_location(name, T/rel); m = importlib.util.module_from_spec(s); s.loader.exec_module(m); return m
ad = Sim2RealAdapter.from_file(str(T/'configs/real_robot/ras2_pick_20261205.json'))
rl = RobotLink('ras2', 8765, 3.0); cam = CameraLink('ras2', 8766, 3.0)
while cam.newest() is None: time.sleep(0.05)
NEAR = {1:2000,3:500,4:2500,5:1320,6:1500}
LEFT = [-0.35, 0.35, 0.35, -0.35]       # approach 'lat' +1 (cube on the left -> move left), sim convention
rl.init_servos({str(k): int(v) for k, v in NEAR.items()}, 1.0); time.sleep(3.2)
res = {'rows': []}
with ad.vision_context():
    ac = load('ac', 'solo_pipeline/harness/approach_survey_v1_parts/approach_core.py'); gp = ac._ground_projection()
    def measure(tag, n=6):
        v = []; last = None
        for _ in range(n):
            hdr, jpg = cam.newest(); wj = ad.transform_frame(jpg); last = wj
            comps = ac.components(wj, 'red')
            if comps:
                b = comps[0]
                if ac._is_whole(b) and not b['clipped'] and b['x0'] > 2 and b['x1'] < 637 and b['y1'] < 470 and b['A'] > 1500:
                    c = gp.measure_contact(b, NEAR)
                    if c: v.append((c[0], c[1], b['cx']))
            time.sleep(0.12)
        if last: (out/f'{tag}.jpg').write_bytes(last)
        if len(v) < 3: return None
        a = np.array(v); return np.median(a, 0)
    def pulse(sign, dur):
        row = {'t': 0.0, 'wheels': [sign*w for w in LEFT], 'duration_s': [dur]*4, 'pwm': {str(k): int(v) for k, v in NEAR.items()}}
        r = rl.send(row)
        if r.get('status') != 'applied': raise SystemExit(f'rejected {r}')
        time.sleep(1.3)
    m0 = measure('start'); print('start', m0, flush=True)
    tries = 0
    while m0 is None and tries < 25:      # cube not whole in view: step left with 0.1 s pulses (allowed strafe)
        pulse(+1, 0.10); tries += 1; m0 = measure(f'find{tries}'); print('find', tries, m0, flush=True)
    if m0 is None: raise SystemExit('cube not found')
    c = 0
    while m0[2] < 230 and c < 20:      # centre the cube in the view first (left pulses, allowed strafe)
        pulse(+1, 0.10); c += 1; m0 = measure(f'centre{c}'); print('centre', c, m0, flush=True)
        if m0 is None: raise SystemExit('lost cube while centring')
    PERIOD = 0.14
    def train(sign, n, dur):
        for _ in range(n):
            row = {'t': 0.0, 'wheels': [sign*w for w in LEFT], 'duration_s': [dur]*4, 'pwm': {str(k): int(v) for k, v in NEAR.items()}}
            r = rl.send(row)
            if r.get('status') != 'applied': raise SystemExit(f'rejected {r}')
            time.sleep(PERIOD)
        time.sleep(1.3)
    for n in (6,):
        for rep in range(4):
            a = measure(f'ta_{n}_{rep}'); train(+1, n, 0.042); b = measure(f'tb_{n}_{rep}'); train(-1, n, 0.042); c = measure(f'tc_{n}_{rep}')
            if a is None or b is None or c is None: print('lost view', n, rep, flush=True); continue
            row = {'train_pulses': n, 'dur': 0.042, 'period': PERIOD, 'rep': rep, 'left_train_dy_mm': round(1000*(b[1]-a[1]), 1), 'right_train_dy_mm': round(1000*(c[1]-b[1]), 1),
                   'cx_left_px': round(float(b[2]-a[2]), 1), 'cx_right_px': round(float(c[2]-b[2]), 1)}
            res['rows'].append(row); print(json.dumps(row), flush=True)
rl.stop('strafe probe end')
json.dump(res, open(out/'strafe_probe.json', 'w'), indent=1)
print('done', flush=True)
