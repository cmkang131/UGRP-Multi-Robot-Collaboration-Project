"""Turn wide-eval.json (solo_plan.v1 / wide_start_v1, heldout_start) into per-episode student-runner plans + one protocol file.
Adds only the keys run_grasp_act_student needs: skill, object_kind, target_setup_xy (read from the scene the runner will build).
Run under the sim venv from ~/eval/src."""
import json, sys
from pathlib import Path
sys.path.insert(0, '.')
from sim.zone_scenario_scene import ScenarioFinalV3Scene
from sim.render_profile import install
from sim.final_pair_highpose_nearclip import wrap

out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
plan = json.load(open('<LOCAL_ROOT>/wide-eval.json'))
train = json.load(open('<LOCAL_ROOT>/wide-train.json'))
seeds = []
for ep in plan['episodes']:
    scene = wrap(install(ScenarioFinalV3Scene.from_scenario(ep['scenario_id'], ep['seed']), 'floor_light_v1'))
    obj = scene.config['setup_only']['objects'][ep['item_id']]
    assert obj['kind'] == ep['kind'], (obj['kind'], ep['kind'])
    row = {**ep, 'skill': 'grasp_release', 'object_kind': ep['kind'], 'target_setup_xy': obj['position_m'][:2],
           'start_variant': 'wide_start_v1'}
    (out / f"plan-{ep['seed']}.json").write_text(json.dumps(row, indent=2))
    seeds.append(ep['seed'])
    print(ep['seed'], ep['kind'], obj['position_m'][:2], ep['cargo_pose_m'], flush=True)
protocol = {'closed_loop_seeds': seeds, 'train_seeds': [e['seed'] for e in train['episodes']], 'validation_seeds': []}
(out / 'protocol.json').write_text(json.dumps(protocol))
print('plans', len(seeds))
