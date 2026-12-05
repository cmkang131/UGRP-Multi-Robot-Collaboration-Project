import json, subprocess, glob, os
out=[]
for d in sorted(glob.glob('/home/ubuntu/ugrp-sim/runs/t91-*/')):
    s=int(os.path.basename(d.rstrip('/')).split('-')[1])
    if not os.path.exists(d+'done') or 'rc=0' not in open(d+'done').read(): continue
    try:
        r=json.loads(subprocess.check_output(['zstd','-dc',d+'raw/result.json.zst']).decode())
    except Exception as e:
        out.append(dict(seed=s,err=str(e)[:60])); continue
    out.append(dict(seed=s,kind=r.get('object_kind'),physical_success=r.get('physical_success'),lift=r.get('lift_success'),release=r.get('release_success'),reason=r.get('failure_reason'),sim_s=r.get('sim_s'),
                    drop=r.get('drop_detected')))
json.dump(out,open('/home/ubuntu/histmask/teacher91_results.json','w'))
for o in out: print(o)
print('teacher physical_success', sum(1 for o in out if o.get('physical_success')), 'of', len(out))
