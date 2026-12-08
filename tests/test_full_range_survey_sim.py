"""Offline unit tests for Suite 4: Full-Range (Close + Far) PR #741 Downward-Survey MuJoCo eval wiring."""
from __future__ import annotations

import inspect
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_full_range_bundle_validates_all_20_episodes_and_far_clearances():
    from scripts import run_full_range_survey_eval as ev
    from sim.zone_scenario_scene import ScenarioFinalV3Scene

    bundle = ev.load_bundle(ev.DEFAULT_BUNDLE)
    info = ev.validate_bundle(bundle, check_scenes=True)
    assert info['total'] == 20
    assert info['counts'] == {'close': 10, 'far': 10, 'red': 10, 'cyan': 10}
    assert 0.16 <= info['close_dist_range_m'][0] <= info['close_dist_range_m'][1] <= 0.23
    assert 0.30 <= info['far_dist_range_m'][0] <= info['far_dist_range_m'][1] <= 0.55

    # Verify every far start maintains >= 0.60 m clearance from walls, other objects, and other robots.
    arena_map = json.loads((ROOT / 'maps' / 'zones' / 'zone_wide_door_geometry_v3.json').read_text())
    for ep in bundle['episodes']:
        if ep['range_bucket'] != 'far':
            continue
        px, py = ep['spawns'][ep['robot_id']][:2]
        scene = ScenarioFinalV3Scene.from_scenario(ep['scenario_id'], ep['seed'])
        objs = scene.config['setup_only']['objects']
        for k, o in objs.items():
            if k != ep['item_id'] and 'position_m' in o:
                assert math.hypot(px - o['position_m'][0], py - o['position_m'][1]) >= 0.60
        for rk, s in ep['spawns'].items():
            if rk != ep['robot_id']:
                assert math.hypot(px - s[0], py - s[1]) >= 0.60
        for w in arena_map['obstacles']:
            cx, cy = w['center_m']
            hx, hy = w['half_extents_m']
            dx = max(abs(px - cx) - hx, 0.0)
            dy = max(abs(py - cy) - hy, 0.0)
            assert math.hypot(dx, dy) >= 0.60


def test_solo_pipeline_runner_validate_plan_preserves_default_and_supports_full_range():
    from solo_pipeline.scripts import run_grasp_act_student as runner

    protocol = {'closed_loop_seeds': [91000], 'train_seeds': [], 'validation_seeds': []}

    def _plan(dist_m: float, start_variant: str | None = None) -> dict:
        p = {
            'seed': 91000,
            'skill': 'grasp_release',
            'object_kind': 'red',
            'role': 'west',
            'robot_id': 'r1',
            'target_setup_xy': [0.0, 0.0],
            'spawns': {'r1': [-dist_m, 0.0, 0.032, 0.0]},
        }
        if start_variant is not None:
            p['start_variant'] = start_variant
        return p

    # Default (no start_variant): strictly 0.40..0.80 m.
    runner.validate_plan(_plan(0.50), protocol)
    with pytest.raises(ValueError):
        runner.validate_plan(_plan(0.20), protocol)
    with pytest.raises(ValueError):
        runner.validate_plan(_plan(0.35), protocol)
    with pytest.raises(ValueError):
        runner.validate_plan(_plan(0.90), protocol)

    # wide_start_v1: 0.10..0.40 m.
    runner.validate_plan(_plan(0.18, 'wide_start_v1'), protocol)
    with pytest.raises(ValueError):
        runner.validate_plan(_plan(0.50, 'wide_start_v1'), protocol)

    # full_range_v1: 0.14..0.80 m (covers both close 16-23 cm and far 30-55 cm).
    runner.validate_plan(_plan(0.17, 'full_range_v1'), protocol)
    runner.validate_plan(_plan(0.31, 'full_range_v1'), protocol)
    runner.validate_plan(_plan(0.55, 'full_range_v1'), protocol)
    with pytest.raises(ValueError):
        runner.validate_plan(_plan(0.10, 'full_range_v1'), protocol)
    with pytest.raises(ValueError):
        runner.validate_plan(_plan(0.85, 'full_range_v1'), protocol)


def test_solo_pipeline_runner_wires_wheel_dr_survey_abort_and_cli():
    from solo_pipeline.scripts import run_grasp_act_student as runner
    from sim.wheel_dynamics_dr import make_wheel_dr

    sig = inspect.signature(runner.run)
    assert 'wheel_dr' in sig.parameters and sig.parameters['wheel_dr'].default is None

    # Verify CLI accepts --wheel-dr and --approach-survey-v1 cleanly.
    proc = subprocess.run(
        [sys.executable, '-m', 'solo_pipeline.scripts.run_grasp_act_student', '--help'],
        cwd=ROOT, capture_output=True, text=True, check=True,
    )
    assert '--wheel-dr' in proc.stdout
    assert '--approach-survey-v1' in proc.stdout

    # Verify WheelDR config instantiates cleanly for our eval seeds.
    dr_cfg = ROOT / 'configs' / 'wheel_dr' / 'ras2_forward_run4_20261205.json'
    wdr = make_wheel_dr(dr_cfg, seed=91000, robot_ids=('r1', 'r2', 'r3'))
    assert wdr is not None and 'r1' in wdr.record()['robots']

    # Verify runner source wires PR #738/#741 abort guards and solo_pipeline SurveyApproach.
    src = Path(runner.__file__).read_text()
    assert 'wheel_dr=wheel_dr' in src
    assert 'near_target_not_reconfirmed' in src
    assert 'approach_oscillation' in src
    assert 'no_selection' in src
    assert 'learned_done_latch_released' in src


def test_eval_script_dry_run_materialize_commands_and_summarize(tmp_path):
    from scripts import run_full_range_survey_eval as ev

    # 1. Dry-run CLI succeeds offline and lists all 4 conditions x 20 episodes = 80 jobs.
    proc = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'run_full_range_survey_eval.py'), '--dry-run'],
        cwd=ROOT, capture_output=True, text=True, check=True,
    )
    dry = json.loads(proc.stdout)
    assert dry['dry_run'] is True
    assert dry['total_jobs'] == 80
    assert dry['conditions'] == ['lookdown0_nom', 'lookdown1_nom', 'lookdown0_dr', 'lookdown1_dr']
    assert '--approach-survey-v1' in dry['sample_commands']['lookdown1_nom']
    assert '--wheel-dr' not in dry['sample_commands']['lookdown1_nom']
    assert '--wheel-dr' in dry['sample_commands']['lookdown1_dr']

    # 2. Materialize plans & verify env wiring.
    bundle = ev.load_bundle(ev.DEFAULT_BUNDLE)
    proto_path, plan_paths = ev.materialize_plans(bundle, tmp_path / 'plans')
    assert proto_path.is_file() and len(plan_paths) == 20
    env0 = ev.build_episode_env({}, bundle['conditions']['lookdown0_nom']['env'], {'UGRP_SEG5_SIM_RIM': '1'})
    env1 = ev.build_episode_env({}, bundle['conditions']['lookdown1_dr']['env'], {})
    assert env0['UGRP_SURVEY_LOOK_DOWN'] == '0' and env0['UGRP_APPROACH_STABLE_CORRECTIONS'] == '1'
    assert env0['UGRP_SEG5_SIM_RIM'] == '1' and env0['MUJOCO_GL'] == 'osmesa'
    assert env1['UGRP_SURVEY_LOOK_DOWN'] == '1' and env1['UGRP_APPROACH_STABLE_CORRECTIONS'] == '1'

    # 3. Summarizer accurately splits close vs far vs total metrics.
    out_root = tmp_path / 'out'
    for cond, frames, close_found, close_lift in (
        ('lookdown0_nom', 39, False, False),
        ('lookdown1_nom', 81, True, True),
    ):
        for ep in bundle['episodes']:
            seed = ep['seed']
            is_close = ep['range_bucket'] == 'close'
            found = close_found if is_close else True
            lift = close_lift if is_close else True
            ep_dir = out_root / cond / str(seed)
            ep_dir.mkdir(parents=True, exist_ok=True)
            stage_log = [{'stage': 'recheck', 'confirmed': True}] if (cond == 'lookdown1_nom' and is_close) else []
            (ep_dir / 'summary.json').write_text(json.dumps({
                'complete': True,
                'sim_s': 45.0 if found else 14.0,
                'lift_success': lift,
                'grasp_release_success': lift,
                'approach_survey_v1': {
                    'reason': 'arrived' if found else 'not_found',
                    'approach_reason': 'arrived' if found else None,
                    'survey': {
                        'selected_index': 0 if found else None,
                        'evidence': {'frames': frames},
                    },
                    'alignment': {'reason': 'aligned_wide_face' if found else None},
                    'stage_log': stage_log,
                },
            }))

    summary = ev.summarize_results(bundle, out_root, ['lookdown0_nom', 'lookdown1_nom'])
    c0 = summary['conditions']['lookdown0_nom']
    c1 = summary['conditions']['lookdown1_nom']
    assert c0['close']['not_found'] == 10 and c0['close']['selected'] == 0 and c0['close']['median_survey_frames'] == 39
    assert c0['far']['selected'] == 10 and c0['far']['lift_success'] == 10
    assert c1['close']['selected'] == 10 and c1['close']['recheck_confirmed'] == 10 and c1['close']['lift_success'] == 10
    assert c1['total']['median_survey_frames'] == 81 and c1['total']['full_success'] == 20
    md = ev.format_summary_markdown(summary)
    assert '`lookdown0_nom`' in md and '`lookdown1_nom`' in md and '10/10' in md
