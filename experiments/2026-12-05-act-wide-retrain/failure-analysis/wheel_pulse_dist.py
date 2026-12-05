"""Distribution of the non-zero wheel entries (|value|, duration_s) issued before the close command: student (pwide) vs teacher commands (preplay).
Sim reference (repo/experiments/2026-11-19-sim2real-dr/sim_pulse_reference.jsonl): values <= 0.32 do not move the sim robot; 0.05 s pulses move ~0.2 mm forward / 3.6 mm strafe / 0.058 rad yaw (value 0.35)."""
import json, glob, statistics as st, collections
def load(tag):
    V=[]; D=[]; rows=0; ep=0
    for f in sorted(glob.glob(f'pose/{tag}/*/commands.jsonl')):
        cm=[json.loads(l) for l in open(f)]; ep+=1
        ic=next((i for i,r in enumerate(cm) if r['command']['pwm']['1']<1700),len(cm))
        for r in cm[:ic]:
            w=r['command']['wheels']; du=r['command']['duration_s']
            if any(abs(a)>0 for a in w): rows+=1
            for a,b in zip(w,du):
                if abs(a)>0: V.append(abs(a)); D.append(b)
    return ep,rows,V,D
q=lambda a,p: sorted(a)[min(len(a)-1,int(p*len(a)))]
for tag in ('pwide','ptrain','preplay'):
    ep,rows,V,D=load(tag)
    print(f'{tag}: {ep} episodes, {rows} wheel rows, {len(V)} wheel entries | |value| median {st.median(V):.3f} p10 {q(V,.1):.3f} p90 {q(V,.9):.3f}; share <=0.32 (no motion in sim): {sum(v<=0.32 for v in V)/len(V):.2f} | duration median {st.median(D):.3f} p10 {q(D,.1):.3f} p90 {q(D,.9):.3f}; share < 0.05 s: {sum(d<0.05 for d in D)/len(D):.2f}; share >= 0.09 s: {sum(d>=0.09 for d in D)/len(D):.2f}')
