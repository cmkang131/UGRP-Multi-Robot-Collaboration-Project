"""Reproducible MuJoCo runner & report aggregator for Sim2Real Stress Suites 2 & 3.

Suite 2 (End-to-End Realistic WheelDR):
  40 wide-eval plans (91000..91039), histmask-8k, --align-only-v1 far, cap 200 s,
  with continuous per-episode WheelDR (`configs/wheel_dr/measured_ras2_ugrp1_20261205.json`).

Suite 3 (Real 30 mm Cube / Apparent-Size Gap + Handover Distance Sweep):
  30x30x30 mm target box, sweeping handover distances (16, 17, 18, 20 cm) on balanced
  red/cyan wide-eval seeds across 3 arms:
    - histmask_gray_norim  (--sim-gray-corners, UGRP_DARK_V_MAX=0, UGRP_SEG5_SIM_RIM=0)
    - histmask_gray_simrim (--sim-gray-corners, UGRP_DARK_V_MAX=0, UGRP_SEG5_SIM_RIM=1)
    - step4000_gray_norim  (--sim-gray-corners, UGRP_DARK_V_MAX=0, UGRP_SEG5_SIM_RIM=0)
  Logs lift, full success, arm reach, gripper close, handover truth + seg5 A/cy/rim,
  and pre-ACT approach bump / finger-contact safety.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.sim2real_stress_v1 import aggregate_condition, summarize_episode  # noqa: E402

DEFAULT_SUITE2_SEEDS = list(range(91000, 91040))
# Balanced 16 wide-eval seeds (8 red + 8 cyan) spanning easy-to-hard offsets
DEFAULT_SUITE3_SEEDS = [
    91000, 91001, 91002, 91003, 91004, 91005, 91006, 91007,
    91008, 91009, 91010, 91011, 91012, 91013, 91014, 91015,
]
DEFAULT_SUITE3_DISTANCES = (0.16, 0.17, 0.18, 0.20)
DEFAULT_WHEEL_DR_CONFIG = 'configs/wheel_dr/measured_ras2_ugrp1_20261205.json'


def parse_seed_list(text: str) -> list[int]:
    out = []
    for part in str(text).split(','):
        part = part.strip()
        if not part:
            continue
        if '-' in part:
            a, b = part.split('-', 1)
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    if not out:
        raise ValueError('empty seed list')
    return out


def parse_float_list(text: str) -> list[float]:
    vals = [float(p.strip()) for p in str(text).split(',') if p.strip()]
    if not vals:
        raise ValueError('empty float list')
    return vals


def build_jobs(args) -> list[dict]:
    """Construct deterministic job descriptors for Suite 2 and/or Suite 3."""
    plans_dir = Path(args.plans_dir)
    protocol = Path(args.protocol)
    out_root = Path(args.out)
    runner = Path(args.runner) if args.runner else (ROOT / 'scripts' / 'run_grasp_act_student.py')
    jobs = []

    base_env = {
        'MUJOCO_GL': os.environ.get('MUJOCO_GL', 'osmesa'),
        'OMP_NUM_THREADS': '1',
        'LP_NUM_THREADS': '2',
        'POSE_LOG': '1',
    }

    if args.suite in ('suite2', 'all'):
        if not args.histmask_model:
            raise ValueError('--histmask-model is required for suite2')
        wdr_cfg = Path(args.wheel_dr_config)
        if not wdr_cfg.is_absolute():
            wdr_cfg = ROOT / wdr_cfg
        seeds = parse_seed_list(args.suite2_seeds)
        for seed in seeds:
            cond = 'suite2_wheel_dr'
            ep_out = out_root / cond / str(seed)
            cmd = [
                args.sim_python, str(runner),
                '--plan', str(plans_dir / f'plan-{seed}.json'),
                '--protocol', str(protocol),
                '--model', str(args.histmask_model),
                '--actor-python', str(args.actor_python),
                '--output', str(ep_out),
                '--align-only-v1', 'far',
                '--grasp-transition-rule',
                '--cap-s', str(args.cap_s),
                '--actor-threads', str(args.actor_threads),
            ]
            env = dict(base_env, UGRP_WHEEL_DR_CONFIG=str(wdr_cfg))
            jobs.append({'suite': 'suite2', 'condition': cond, 'seed': seed, 'out': str(ep_out), 'cmd': cmd, 'env': env})

    if args.suite in ('suite3', 'all'):
        if not args.histmask_model:
            raise ValueError('--histmask-model is required for suite3')
        seeds = parse_seed_list(args.suite3_seeds)
        distances = parse_float_list(args.suite3_distances)
        arms = [
            ('histmask_gray_norim', args.histmask_model, 'look_down', True,
             {'UGRP_DARK_V_MAX': '0', 'UGRP_SEG5_SIM_RIM': '0'}),
            ('histmask_gray_simrim', args.histmask_model, 'look_down', True,
             {'UGRP_DARK_V_MAX': '0', 'UGRP_SEG5_SIM_RIM': '1'}),
        ]
        if args.step4000_model:
            arms.append((
                'step4000_gray_norim', args.step4000_model, 'look_down', True,
                {'UGRP_DARK_V_MAX': '0', 'UGRP_SEG5_SIM_RIM': '0'},
            ))
        if args.suite3_far_arm:
            arms.append((
                'histmask_far_simrim', args.histmask_model, 'far', True,
                {'UGRP_DARK_V_MAX': '0', 'UGRP_SEG5_SIM_RIM': '1'},
            ))
        for arm_name, model_path, handover_mode, gray_corners, extra_env in arms:
            for dist_m in distances:
                cm_tag = f'{int(round(dist_m * 100))}cm'
                cond = f'suite3_30mm_{arm_name}_{cm_tag}'
                for seed in seeds:
                    ep_out = out_root / cond / str(seed)
                    cmd = [
                        args.sim_python, str(runner),
                        '--plan', str(plans_dir / f'plan-{seed}.json'),
                        '--protocol', str(protocol),
                        '--model', str(model_path),
                        '--actor-python', str(args.actor_python),
                        '--output', str(ep_out),
                        '--align-only-v1', handover_mode,
                        '--box-size-mm', args.box_size_mm,
                        '--handover-distance-m', f'{dist_m:.3f}',
                        '--grasp-transition-rule',
                        '--cap-s', str(args.cap_s),
                        '--actor-threads', str(args.actor_threads),
                    ]
                    if gray_corners:
                        cmd.append('--sim-gray-corners')
                    env = dict(base_env, **extra_env)
                    jobs.append({
                        'suite': 'suite3',
                        'condition': cond,
                        'arm': arm_name,
                        'handover_distance_m': dist_m,
                        'seed': seed,
                        'out': str(ep_out),
                        'cmd': cmd,
                        'env': env,
                    })
    return jobs


def _run_one(job: dict) -> dict:
    ep_out = Path(job['out'])
    done_file = ep_out.parent / f"{job['seed']}.done"
    if done_file.exists() and (ep_out / 'summary.json').exists():
        return {'condition': job['condition'], 'seed': job['seed'], 'rc': 0, 'skipped': True}
    ep_out.parent.mkdir(parents=True, exist_ok=True)
    log_file = ep_out.parent / f"{job['seed']}.log"
    env = dict(os.environ)
    env.update(job['env'])
    with log_file.open('w') as lf:
        proc = subprocess.run(job['cmd'], stdout=lf, stderr=subprocess.STDOUT, env=env, cwd=str(ROOT))
    done_file.write_text(f'rc={proc.returncode}\n')
    return {'condition': job['condition'], 'seed': job['seed'], 'rc': proc.returncode, 'skipped': False}


def write_reports(out_root: Path, jobs: list[dict]) -> dict:
    """Aggregate all completed episodes under out_root into JSON and Markdown tables."""
    by_cond = {}
    env_by_cond = {}
    for j in jobs:
        by_cond.setdefault(j['condition'], []).append(j)
        env_by_cond[j['condition']] = {k: j['env'][k] for k in ('UGRP_DARK_V_MAX', 'UGRP_SEG5_SIM_RIM') if k in j['env']}

    report = {'conditions': {}}
    md_lines = [
        '# Sim2Real Stress Suite Results',
        '',
        r'| Condition | n | Lift (Wilson95) | Full | Arm Reach | Grip Close | Handover fwd mm | Handover \|lat\| mm | Handover A640 | Handover cy | Bump (>5mm) | Pre-ACT Contact | Max Force N |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ]
    for cond in sorted(by_cond):
        cdir = out_root / cond
        rows = []
        if cdir.exists():
            for d in sorted(cdir.iterdir()):
                if d.is_dir() and (d / 'summary.json').exists():
                    rows.append(summarize_episode(d, seg5_env=env_by_cond.get(cond)))
        agg = aggregate_condition(rows)
        report['conditions'][cond] = {'summary': agg, 'episodes': rows}
        lo, hi = agg['lift_wilson95']
        md_lines.append(
            f"| {cond} | {agg['n']} | {agg['lift_k']}/{agg['n']} ({lo:.2f}-{hi:.2f}) | "
            f"{agg['full_k']}/{agg['n']} | {agg['arm_reached_k']}/{agg['n']} | {agg['gripper_closed_k']}/{agg['n']} | "
            f"{agg['handover_fwd_mm_med']} | {agg['handover_abs_lat_mm_med']} | "
            f"{agg['handover_seg5_area_640_med']} | {agg['handover_seg5_cy_med']} | "
            f"{agg['approach_bump_k']}/{agg['n']} ({agg['approach_bump_mm_med']} mm) | "
            f"{agg['approach_finger_contact_k']}/{agg['n']} | {agg['max_finger_force_N_med']} |"
        )

    out_root.mkdir(parents=True, exist_ok=True)
    (out_root / 'stress_suite_report.json').write_text(json.dumps(report, indent=2) + '\n')
    (out_root / 'stress_suite_report.md').write_text('\n'.join(md_lines) + '\n')
    return report


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description='Run or summarize Sim2Real Stress Suites 2 (WheelDR) and 3 (30mm handover sweep).')
    p.add_argument('--suite', choices=('suite2', 'suite3', 'all'), default='all')
    p.add_argument('--plans-dir', required=True, help='Directory containing plan-<seed>.json files')
    p.add_argument('--protocol', required=True, help='Path to eval protocol.json')
    p.add_argument('--histmask-model', required=True, help='Path to histmask-seg-step8000/actor')
    p.add_argument('--step4000-model', help='Optional path to gseg-step4000/actor for Suite 3 comparison')
    p.add_argument('--wheel-dr-config', default=DEFAULT_WHEEL_DR_CONFIG, help='Wheel DR JSON config for Suite 2')
    p.add_argument('--sim-python', default=sys.executable, help='Python binary with MuJoCo installed')
    p.add_argument('--actor-python', required=True, help='Python binary with torch/lerobot installed')
    p.add_argument('--runner', help='Optional override path to run_grasp_act_student.py')
    p.add_argument('--out', required=True, help='Output root directory')
    p.add_argument('--jobs', type=int, default=8, help='Parallel worker count')
    p.add_argument('--cap-s', type=float, default=200.0, help='Per-episode sim time cap (seconds)')
    p.add_argument('--actor-threads', type=int, default=1, choices=(1, 2, 4, 8, 16))
    p.add_argument('--suite2-seeds', default='91000-91039')
    p.add_argument('--suite3-seeds', default=','.join(str(s) for s in DEFAULT_SUITE3_SEEDS))
    p.add_argument('--suite3-distances', default=','.join(f'{d:.2f}' for d in DEFAULT_SUITE3_DISTANCES))
    p.add_argument('--box-size-mm', default='30,30,30', help='Suite 3 box dimensions L,W,H in mm')
    p.add_argument('--suite3-far-arm', action='store_true', help='Also include histmask --align-only-v1 far arm in Suite 3')
    p.add_argument('--dry-run', action='store_true', help='Write job manifest and exit without running MuJoCo')
    p.add_argument('--report-only', action='store_true', help='Aggregate existing outputs under --out without running')
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out_root = Path(args.out)
    jobs = build_jobs(args)
    out_root.mkdir(parents=True, exist_ok=True)
    (out_root / 'jobs_manifest.json').write_text(json.dumps(jobs, indent=2) + '\n')

    if args.dry_run:
        conds = sorted({j['condition'] for j in jobs})
        print(f'DRY_RUN: {len(jobs)} jobs across {len(conds)} conditions -> {out_root / "jobs_manifest.json"}')
        for c in conds:
            print(f'  {c}: {sum(1 for j in jobs if j["condition"] == c)} episodes')
        return 0

    if not args.report_only:
        failed = 0
        with ThreadPoolExecutor(max_workers=max(1, int(args.jobs))) as pool:
            futs = [pool.submit(_run_one, j) for j in jobs]
            for fut in as_completed(futs):
                res = fut.result()
                if res['rc'] != 0:
                    failed += 1
                    print(f"FAIL {res['condition']}/{res['seed']} rc={res['rc']}", flush=True)
        if failed:
            print(f'WARNING: {failed}/{len(jobs)} jobs exited non-zero', flush=True)

    report = write_reports(out_root, jobs)
    print(f'Wrote {out_root / "stress_suite_report.md"} ({len(report["conditions"])} conditions)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
