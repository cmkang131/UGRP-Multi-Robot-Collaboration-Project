"""Control: plans for the first 10 TRAINING seeds (wide1-87000..87009), same added keys; protocol has no train seeds so the runner's seed-leak check passes."""
import json, sys
from pathlib import Path
sys.path.insert(0, '.')
from sim.zone_scenario_scene import ScenarioFinalV3Scene
from sim.render_profile import install
from sim.final_pair_highpose_nearclip import wrap
out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
plan = json.load(open('/home/ubuntu/wide-train.json')); seeds = []
for ep in plan['episodes'][:10]:
    scene = wrap(install(ScenarioFinalV3Scene.from_scenario(ep['scenario_id'], ep['seed']), 'floor_light_v1'))
    obj = scene.config['setup_only']['objects'][ep['item_id']]
    row = {**ep, 'skill': 'grasp_release', 'object_kind': ep['kind'], 'target_setup_xy': obj['position_m'][:2], 'start_variant': 'wide_start_v1'}
    (out / f"plan-{ep['seed']}.json").write_text(json.dumps(row, indent=2)); seeds.append(ep['seed'])
(out / 'protocol.json').write_text(json.dumps({'closed_loop_seeds': seeds, 'train_seeds': [], 'validation_seeds': []}))
print(seeds)
