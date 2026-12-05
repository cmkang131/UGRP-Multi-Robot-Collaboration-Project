import sys, json, importlib.util
from pathlib import Path
import numpy as np
T = Path('/home/ubuntu/projects/ugrp/sim2real-work/wt/wheel-dr-prep')
def load(name, rel):
    s = importlib.util.spec_from_file_location(name, T/rel); m = importlib.util.module_from_spec(s); s.loader.exec_module(m); return m
gp = load('gp', 'solo_pipeline/harness/approach_survey_v1_parts/ground_projection.py')
R = Path('/home/ubuntu/projects/ugrp/sim2real-work/runs')
TOTAL = json.loads(sys.argv[1])        # [[p3,p4,total_deg],...]
gp.set_camera_pitch_table(TOTAL)
def est(rec):
    post = {1:2000,3:rec['p3'],4:rec['p4'],5:1320,6:1500}
    v=[]
    for fr in rec['frames']:
        bb = fr['bbox']
        if not fr['whole'] or fr['clipped'] or bb[1] <= 3 or bb[3] >= 470 or fr['A'] < 1500: continue
        uv = np.asarray(fr['bottom'], float)
        if len(uv) < 6: continue
        hits = gp.project_pixels(uv, post)
        if not np.isfinite(hits).all(): continue
        hits = hits[np.argsort(uv[:,0], kind='stable')]
        v.append(float(((np.median(hits[:3],0)+np.median(hits[-3:],0))/2.)[0]))
    return float(np.median(v)) if v else None
for tag, f, key in (('cal2','ras2-posture-cal2-20261205',None), ('cal3','ras2-posture-cal3-20261205',None)):
    d = json.load(open(R/f/'table_cal.json'))
    for pos in d['positions']:
        tr = pos['truth']; xt = tr.get('x_front_odo') or (0.2175 + 0.0108*tr['back_pulses'])
        e = {n: est(r) for n, r in pos['postures'].items()}
        e = {n: round(x,3) for n,x in e.items() if x is not None}
        vals = list(e.values())
        print(tag, 'truth(odo)', round(xt,3), 'spread_cm', round(100*(max(vals)-min(vals)),1) if vals else None, 'dev_from_odo_cm', {n: round(100*(x-xt),1) for n,x in e.items()})
