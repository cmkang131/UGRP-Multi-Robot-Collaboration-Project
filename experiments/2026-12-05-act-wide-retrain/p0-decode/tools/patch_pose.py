import re
p='<LOCAL_ROOT>/eval/src/scripts/run_grasp_act_student.py'
s=open(p).read()
old="""                evaluations.write(json.dumps({'t': now, 'skill': obs['skill'],
                    'linear_speed': linear_speed, **evaluation}, allow_nan=False) + '\\n')
"""
new="""                if os.environ.get('POSE_LOG'):   # failure-analysis only: log base pose, cargo pose and finger geoms in the world frame
                    if '_POSE_F' not in globals():
                        globals()['_POSE_F'] = open(output / 'pose.jsonl', 'a')
                    globals()['_POSE_F'].write(json.dumps({'t': now, 'skill': obs['skill'],
                        'base': [float(v) for v in world.robot(rid).base_xyz()[:2]] + [float(world.robot(rid).base_rpy()[2])],
                        'cargo': [float(v) for v in world.data.xpos[body]],
                        'cargo_yaw': math.atan2(float(rotation[1, 0]), float(rotation[0, 0])),
                        'fingers': [[float(v) for v in world.data.geom_xpos[g]] for g in fingers]}) + '\\n')
                    globals()['_POSE_F'].flush()
"""
assert s.count(old)==1
s=s.replace(old,new+old)
if '\nimport os\n' not in s:
    s=s.replace('\nimport json\n','\nimport json\nimport os\n',1)
open(p,'w').write(s)
print('patched')
