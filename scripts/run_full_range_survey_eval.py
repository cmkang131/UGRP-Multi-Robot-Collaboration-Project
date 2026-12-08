#!/usr/bin/env python3
"""Run and summarize Suite 4: Full-Range (Close 16-22 cm + Far 31-55 cm) PR #741 Downward-Survey MuJoCo Evaluation.

Drives ``solo_pipeline/scripts/run_grasp_act_student.py --approach-survey-v1`` across the 20-episode
mixed-range bundle (``configs/eval/full_range_survey_20_v1.json``) comparing:
  - ``UGRP_SURVEY_LOOK_DOWN=0`` vs ``=1`` (39-frame level vs 81-frame 3-posture + recheck)
  - nominal wheels vs measured ``WheelDR`` (``configs/wheel_dr/measured_ras2_ugrp1_20261205.json``)

Supports offline ``--dry-run`` validation (no MuJoCo required), ``--materialize-plans`` export,
parallel execution on a CPU MuJoCo VM, and ``--summarize`` reporting split by close/far/total.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_BUNDLE = ROOT / 'configs' / 'eval' / 'full_range_survey_20_v1.json'
RUNNER_MODULE = 'solo_pipeline.scripts.run_grasp_act_student'


def load_bundle(path: Path) -> dict:
    data = json.loads(Path(path).read_text())
    if data.get('schema') != 'ugrp.full_range_survey_eval.v1':
        raise ValueError(f'unexpected bundle schema: {data.get("schema")!r}')
    if not data.get('episodes') or not data.get('conditions') or not data.get('protocol'):
        raise ValueError('bundle must define protocol, conditions, and episodes')
    return data


def validate_bundle(bundle: dict, *, check_scenes: bool = True) -> dict:
    """Validate all episodes in the bundle offline against the solo_pipeline runner and scene configs."""
    from solo_pipeline.scripts import run_grasp_act_student as runner

    protocol = bundle['protocol']
    counts = {'close': 0, 'far': 0, 'red': 0, 'cyan': 0}
    dists = {'close': [], 'far': []}
    seen_seeds = set()

    scene_cls = None
    if check_scenes:
        from sim.zone_scenario_scene import ScenarioFinalV3Scene
        scene_cls = ScenarioFinalV3Scene

    for ep in bundle['episodes']:
        seed = ep['seed']
        if seed in seen_seeds:
            raise ValueError(f'duplicate seed {seed} in bundle')
        seen_seeds.add(seed)
        runner.validate_plan(ep, protocol, teacher_start_v1=False)
        bucket = ep.get('range_bucket')
        if bucket not in ('close', 'far'):
            raise ValueError(f'seed {seed}: range_bucket must be close|far, got {bucket!r}')
        d = math.dist(ep['spawns'][ep['robot_id']][:2], ep['target_setup_xy'])
        counts[bucket] += 1
        counts[ep['object_kind']] = counts.get(ep['object_kind'], 0) + 1
        dists[bucket].append(d)
        if scene_cls is not None:
            scene = scene_cls.from_scenario(ep['scenario_id'], seed)
            obj = scene.config['setup_only']['objects'][ep['item_id']]
            if obj['kind'] != ep['object_kind'] or obj['position_m'][:2] != ep['target_setup_xy']:
                raise ValueError(f'seed {seed}: scene object mismatch for {ep["item_id"]}')

    return {
        'total': len(bundle['episodes']),
        'counts': counts,
        'close_dist_range_m': [round(min(dists['close']), 4), round(max(dists['close']), 4)] if dists['close'] else None,
        'far_dist_range_m': [round(min(dists['far']), 4), round(max(dists['far']), 4)] if dists['far'] else None,
    }


def materialize_plans(bundle: dict, plans_dir: Path) -> tuple[Path, dict[int, Path]]:
    plans_dir = Path(plans_dir)
    plans_dir.mkdir(parents=True, exist_ok=True)
    protocol_path = plans_dir / 'protocol.json'
    protocol_path.write_text(json.dumps(bundle['protocol'], indent=2) + '\n')
    plan_paths: dict[int, Path] = {}
    for ep in bundle['episodes']:
        p = plans_dir / f"plan-{ep['seed']}.json"
        p.write_text(json.dumps(ep, indent=2) + '\n')
        plan_paths[int(ep['seed'])] = p
    return protocol_path, plan_paths


def build_episode_command(
    *,
    sim_python: str,
    actor_python: str,
    model: Path,
    plan_path: Path,
    protocol_path: Path,
    output_dir: Path,
    cap_s: float,
    actor_threads: int,
    wheel_dr_path: Path | None,
    extra_runner_args: tuple[str, ...] = (),
) -> list[str]:
    cmd = [
        str(sim_python), '-m', RUNNER_MODULE,
        '--plan', str(plan_path),
        '--protocol', str(protocol_path),
        '--model', str(model),
        '--output', str(output_dir),
        '--actor-python', str(actor_python),
        '--cap-s', str(cap_s),
        '--actor-threads', str(actor_threads),
        '--approach-survey-v1',
    ]
    if wheel_dr_path is not None:
        cmd.extend(['--wheel-dr', str(wheel_dr_path)])
    cmd.extend(extra_runner_args)
    return cmd


def build_episode_env(base_env: dict[str, str], cond_env: dict[str, str], extra_env: dict[str, str]) -> dict[str, str]:
    env = dict(base_env)
    env.setdefault('MUJOCO_GL', 'osmesa')
    env.setdefault('OMP_NUM_THREADS', '1')
    env.setdefault('LP_NUM_THREADS', '1')
    env.update({str(k): str(v) for k, v in cond_env.items()})
    env.update({str(k): str(v) for k, v in extra_env.items()})
    return env


def _parse_extra_env(items: list[str]) -> dict[str, str]:
    out = {}
    for item in items:
        if '=' not in item:
            raise ValueError(f'--extra-env entries must be KEY=VALUE, got {item!r}')
        k, v = item.split('=', 1)
        out[k.strip()] = v
    return out


def _is_complete(ep_dir: Path) -> bool:
    summary = ep_dir / 'summary.json'
    if not summary.is_file():
        return False
    try:
        return bool(json.loads(summary.read_text()).get('complete'))
    except (OSError, ValueError):
        return False


def summarize_results(bundle: dict, out_root: Path, condition_names: list[str] | None = None) -> dict:
    """Aggregate completed episode summary.json files per condition and range bucket."""
    out_root = Path(out_root)
    ep_meta = {int(ep['seed']): ep for ep in bundle['episodes']}
    names = condition_names or list(bundle['conditions'])
    report = {'schema': 'ugrp.full_range_survey_summary.v1', 'conditions': {}}

    for cond in names:
        cond_dir = out_root / cond
        rows = []
        for seed, ep in sorted(ep_meta.items()):
            summary_path = cond_dir / str(seed) / 'summary.json'
            if not summary_path.is_file():
                continue
            s = json.loads(summary_path.read_text())
            surv = s.get('approach_survey_v1') or {}
            survey_info = surv.get('survey') or {}
            stage_log = surv.get('stage_log') or []
            recheck_events = [e for e in stage_log if e.get('stage') == 'recheck']
            rows.append({
                'seed': seed,
                'bucket': ep['range_bucket'],
                'kind': ep['object_kind'],
                'dist_m': round(math.dist(ep['spawns'][ep['robot_id']][:2], ep['target_setup_xy']), 4),
                'complete': bool(s.get('complete')),
                'selected': survey_info.get('selected_index') is not None,
                'survey_frames': (survey_info.get('evidence') or {}).get('frames'),
                'recheck_ran': bool(recheck_events),
                'recheck_confirmed': bool(recheck_events and recheck_events[-1].get('confirmed')),
                'reason': surv.get('reason'),
                'approach_reason': surv.get('approach_reason'),
                'align_reason': (surv.get('alignment') or {}).get('reason'),
                'lift_success': bool(s.get('lift_success')),
                'full_success': bool(s.get('grasp_release_success') or (s.get('lift_success') and s.get('release_success'))),
                'sim_s': s.get('sim_s'),
            })

        def _agg(sub: list[dict]) -> dict:
            n = len(sub)
            sim_vals = [r['sim_s'] for r in sub if isinstance(r['sim_s'], (int, float))]
            frame_vals = [r['survey_frames'] for r in sub if isinstance(r['survey_frames'], int)]
            reasons: dict[str, int] = {}
            for r in sub:
                key = str(r['reason'])
                reasons[key] = reasons.get(key, 0) + 1
            return {
                'n': n,
                'complete': sum(1 for r in sub if r['complete']),
                'selected': sum(1 for r in sub if r['selected']),
                'not_found': sum(1 for r in sub if r['reason'] == 'not_found'),
                'recheck_ran': sum(1 for r in sub if r['recheck_ran']),
                'recheck_confirmed': sum(1 for r in sub if r['recheck_confirmed']),
                'recheck_rejected': sum(1 for r in sub if r['reason'] == 'near_target_not_reconfirmed'),
                'lift_success': sum(1 for r in sub if r['lift_success']),
                'full_success': sum(1 for r in sub if r['full_success']),
                'median_survey_frames': median(frame_vals) if frame_vals else None,
                'median_sim_s': round(median(sim_vals), 2) if sim_vals else None,
                'reasons': reasons,
            }

        report['conditions'][cond] = {
            'total': _agg(rows),
            'close': _agg([r for r in rows if r['bucket'] == 'close']),
            'far': _agg([r for r in rows if r['bucket'] == 'far']),
            'episodes': rows,
        }
    return report


def format_summary_markdown(summary: dict) -> str:
    lines = [
        '# Suite 4: Full-Range Downward-Survey MuJoCo Evaluation Summary',
        '',
        '| Condition | Bucket | n | Selected | `not_found` | Recheck OK | Lift | Full | Med Frames | Med Sim s |',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|',
    ]
    for cond, data in summary['conditions'].items():
        for bucket in ('close', 'far', 'total'):
            a = data[bucket]
            mf = '-' if a['median_survey_frames'] is None else f"{a['median_survey_frames']:.0f}"
            ms = '-' if a['median_sim_s'] is None else f"{a['median_sim_s']:.1f}"
            rc = f"{a['recheck_confirmed']}/{a['recheck_ran']}" if a['recheck_ran'] else '-'
            lines.append(
                f"| `{cond}` | {bucket} | {a['n']} | {a['selected']}/{a['n']} | {a['not_found']} | {rc} "
                f"| {a['lift_success']}/{a['n']} | {a['full_success']}/{a['n']} | {mf} | {ms} |"
            )
    return '\n'.join(lines) + '\n'


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--bundle', type=Path, default=DEFAULT_BUNDLE, help='eval bundle JSON')
    ap.add_argument('--conditions', default='', help='comma-separated condition names (default: all in bundle)')
    ap.add_argument('--model', type=Path, help='ACT model directory containing model.safetensors')
    ap.add_argument('--output', type=Path, help='root output directory for condition/seed runs')
    ap.add_argument('--sim-python', default=sys.executable, help='Python interpreter with MuJoCo/cv2')
    ap.add_argument('--actor-python', default=sys.executable, help='Python interpreter with torch for ACT worker')
    ap.add_argument('--wheel-dr', type=Path, help='override WheelDR ranges JSON for *_dr conditions')
    ap.add_argument('--cap-s', type=float, default=200.0, help='per-episode SIM seconds cap (<=320)')
    ap.add_argument('--actor-threads', type=int, default=1, choices=(1, 2, 4, 8, 16))
    ap.add_argument('--workers', type=int, default=4, help='parallel episode workers')
    ap.add_argument('--extra-env', action='append', default=[], help='extra KEY=VALUE env var (repeatable)')
    ap.add_argument('--extra-runner-arg', action='append', default=[], help='extra arg passed to runner')
    ap.add_argument('--materialize-plans', type=Path, help='write protocol.json and plan-<seed>.json files here')
    ap.add_argument('--overwrite', action='store_true', help='re-run episodes even if summary.json is complete')
    ap.add_argument('--dry-run', action='store_true', help='validate bundle and print commands without running')
    ap.add_argument('--summarize', type=Path, help='summarize an existing output directory and exit')
    args = ap.parse_args(argv)

    bundle = load_bundle(args.bundle)
    selected_conditions = (
        [c.strip() for c in args.conditions.split(',') if c.strip()]
        if args.conditions else list(bundle['conditions'])
    )
    unknown = [c for c in selected_conditions if c not in bundle['conditions']]
    if unknown:
        ap.error(f'unknown conditions: {unknown}; expected subset of {list(bundle["conditions"])}')

    if args.summarize is not None:
        summary = summarize_results(bundle, args.summarize, selected_conditions)
        (args.summarize / 'full_range_summary.json').write_text(json.dumps(summary, indent=2) + '\n')
        md = format_summary_markdown(summary)
        (args.summarize / 'full_range_summary.md').write_text(md)
        print(md, end='')
        return 0

    info = validate_bundle(bundle, check_scenes=True)
    extra_env = _parse_extra_env(args.extra_env)

    wheel_dr_path = args.wheel_dr if args.wheel_dr is not None else (ROOT / bundle['default_wheel_dr'])
    needs_dr = any(bundle['conditions'][c].get('use_wheel_dr') for c in selected_conditions)

    if args.materialize_plans is not None:
        protocol_path, plan_paths = materialize_plans(bundle, args.materialize_plans)
    elif args.dry_run:
        plans_root = (args.output / 'plans') if args.output is not None else Path('<OUT>/plans')
        protocol_path = plans_root / 'protocol.json'
        plan_paths = {int(ep['seed']): plans_root / f"plan-{ep['seed']}.json" for ep in bundle['episodes']}
    else:
        if args.model is None or args.output is None:
            ap.error('--model and --output are required unless using --dry-run or --summarize')
        if needs_dr and not wheel_dr_path.is_file():
            ap.error(f'WheelDR ranges JSON not found: {wheel_dr_path} (pass --wheel-dr or run on merged tree)')
        args.output.mkdir(parents=True, exist_ok=True)
        protocol_path, plan_paths = materialize_plans(bundle, args.output / 'plans')

    jobs = []
    out_root = args.output or Path('<OUT>')
    model_path = args.model or Path('<MODEL>')
    for cond in selected_conditions:
        spec = bundle['conditions'][cond]
        dr_arg = wheel_dr_path if spec.get('use_wheel_dr') else None
        for ep in bundle['episodes']:
            seed = int(ep['seed'])
            ep_out = out_root / cond / str(seed)
            cmd = build_episode_command(
                sim_python=args.sim_python,
                actor_python=args.actor_python,
                model=model_path,
                plan_path=plan_paths[seed],
                protocol_path=protocol_path,
                output_dir=ep_out,
                cap_s=args.cap_s,
                actor_threads=args.actor_threads,
                wheel_dr_path=dr_arg,
                extra_runner_args=tuple(args.extra_runner_arg),
            )
            env = build_episode_env(os.environ, spec.get('env') or {}, extra_env)
            jobs.append((cond, seed, ep['range_bucket'], ep_out, cmd, env))

    if args.dry_run:
        print(json.dumps({
            'dry_run': True,
            'bundle': str(args.bundle),
            'validation': info,
            'conditions': selected_conditions,
            'total_jobs': len(jobs),
            'wheel_dr_path': str(wheel_dr_path),
            'wheel_dr_exists': wheel_dr_path.is_file(),
            'sample_commands': {
                cond: next(cmd for c, _, _, _, cmd, _ in jobs if c == cond)
                for cond in selected_conditions
            },
        }, indent=2))
        return 0

    def _run_one(job):
        cond, seed, bucket, ep_out, cmd, env = job
        if not args.overwrite and _is_complete(ep_out):
            return cond, seed, bucket, 0, 0.0, 'skipped'
        if ep_out.exists():
            import shutil
            shutil.rmtree(ep_out)
        ep_out.parent.mkdir(parents=True, exist_ok=True)
        log_path = ep_out.parent / f'{seed}.log'
        t0 = time.monotonic()
        with log_path.open('w') as logf:
            proc = subprocess.run(cmd, cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)
        dt = time.monotonic() - t0
        (ep_out.parent / f'{seed}.done').write_text(f'rc={proc.returncode} wall={dt:.1f}\n')
        return cond, seed, bucket, proc.returncode, dt, 'ran'

    failures = 0
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = [pool.submit(_run_one, j) for j in jobs]
        for fut in as_completed(futures):
            cond, seed, bucket, rc, dt, status = fut.result()
            print(f'[{status}] {cond}/{seed} ({bucket}) rc={rc} wall={dt:.1f}s', flush=True)
            if rc != 0:
                failures += 1

    summary = summarize_results(bundle, args.output, selected_conditions)
    (args.output / 'full_range_summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    md = format_summary_markdown(summary)
    (args.output / 'full_range_summary.md').write_text(md)
    print(md, end='')
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
