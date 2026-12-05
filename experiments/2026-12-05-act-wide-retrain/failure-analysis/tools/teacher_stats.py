"""Per-demo timeline stats from the 298 teacher recordings (wide1-87000..87299): wheel/arm timing in the grasp skill. Output JSON lines."""
import json, subprocess, os, sys, glob
def rd(p):
    raw = subprocess.check_output(['zstd','-dc',p]).decode()
    return [json.loads(l) for l in raw.splitlines() if l.strip()]
out=[]
for d in sorted(glob.glob('/home/ubuntu/ugrp-sim/runs/wide1-87*/raw')):
    seed=int(d.split('wide1-')[1].split('/')[0])
    try:
        t=rd(d+'/teacher-r1.jsonl.zst'); plan=json.load(open(d+'/plan.json'))
    except Exception as e:
        continue
    ep=plan['episodes'][0] if 'episodes' in plan else plan
    rows=[]
    for r in t:
        c=r['clean_teacher_command']
        rows.append(dict(t=c['t'],skill=r['skill'],w=c['wheels'],dur=c['duration_s'],pwm=[c['pwm'][k] for k in '13456'],phase=r['teacher_phase'],done=r['done']))
    g=[r for r in rows if r['skill']=='grasp']; rel=[r for r in rows if r['skill']!='grasp']
    gw=[r for r in g if max(abs(x) for x in r['w'])>0]
    p0=g[0]['pwm']
    mv=[r for r in g if max(abs(a-b) for a,b in zip(r['pwm'],p0))>20]
    out.append(dict(seed=seed,kind=ep.get('kind'),s2c=ep.get('start_to_cargo_m'),yaw=ep['spawns']['r1'][3],
        n_grasp=len(g),n_rel=len(rel),grasp_wheel_rows=len(gw),first_wheel_t=gw[0]['t'] if gw else None,last_wheel_t=gw[-1]['t'] if gw else None,
        arm_start_t=mv[0]['t'] if mv else None,t0=g[0]['t'],t_end_grasp=g[-1]['t'],
        rel_wheel_rows=sum(1 for r in rel if max(abs(x) for x in r['w'])>0),
        phases=[ (r['phase'],round(r['t'],1)) for i,r in enumerate(g) if i==0 or r['phase']!=g[i-1]['phase']]))
json.dump(out,open('/home/ubuntu/histmask/teacher_stats.json','w'))
print(len(out))
