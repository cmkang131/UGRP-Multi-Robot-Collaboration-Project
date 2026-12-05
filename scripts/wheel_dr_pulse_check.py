#!/usr/bin/env python3
"""Measure randomized wheel pulses in the real v7 sim (needs MuJoCo; NOT run on the Oracle host).

Same measurement as ``experiments/2026-11-19-sim2real-dr/sim_pulse_reference.py`` (one robot, no ACT,
no rendering, body displacement of one pulse followed by 0.6 s of settling), with two additions:

* ``--wheel-dr RANGES.json``: for each of ``--episodes`` seeds a fresh parameter set is drawn
  (``sim.wheel_dynamics_dr.sample_params``) and installed on the same world (no rebuild), then every
  pulse length is driven. A first episode without randomization (episode -1) is the baseline.
* pulse lengths 0.03 0.04 0.06 0.10 s by default: the policy's regime, which the old table skipped.

The rows are judged with ``sim.wheel_dr_fidelity.compare_rows``, the same criterion as the offline
surrogate check, for the targets defined at 0.10 s. Shorter pulses are only tabulated (percentiles),
because the sim reference there is stick-slip noise and there is no real measurement yet.

    python3 scripts/wheel_dr_pulse_check.py PLAN.json --wheel-dr configs/wheel_dr/ugrp1_fa7_placeholder.json \
        --episodes 40 --out dr_pulse_rows.jsonl

PLAN.json is the plan file ``sim_pulse_reference.py`` takes (scenario_id, seed, spawns, robot_id).
Compute: one pulse needs about 0.7 sim-s; 40 episodes x 3 motions x 4 pulses x 2 repeats is ~4 sim-minutes.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PATTERNS = {'forward': (1, 1, 1, 1), 'left': (-1, 1, 1, -1), 'yaw_left': (-1, 1, -1, 1)}
INIT_SERVOS = {'1': 2000, '3': 740, '4': 2320, '5': 1320, '6': 1500}


def percentile_table(rows) -> str:
    """Median and central 95% of each displacement per (direction, pulse length)."""
    groups = {}
    for r in rows:
        if r['episode'] >= 0:
            groups.setdefault((r['direction'], r['pulse_s']), []).append(r)
    lines = ['| direction | pulse s | n | forward mm P2.5/med/P97.5 | lateral mm | yaw rad |', '|---|---|---|---|---|---|']
    for (direction, t), g in sorted(groups.items()):
        cells = []
        for key in ('forward_mm', 'lateral_mm', 'dyaw_rad'):
            lo, med, hi = np.percentile([x[key] for x in g], [2.5, 50, 97.5])
            cells.append(f'{lo:.3g} / {med:.3g} / {hi:.3g}')
        lines.append(f'| {direction} | {t:.2f} | {len(g)} | ' + ' | '.join(cells) + ' |')
    return '\n'.join(lines)


def build(plan):
    # identical to sim_pulse_reference.py
    from sim.zone_scenario_scene import ScenarioFinalV3Scene
    from sim.render_profile import install
    from sim.final_pair_highpose_nearclip import wrap
    from sim import masterpi_camera_review_v3 as camera
    from sim.s2_servo_stiffness import transform_xml as stiffness
    from sim.masterpi_drive_friction_v7 import build_world, PROFILE
    scene = wrap(install(ScenarioFinalV3Scene.from_scenario(plan['scenario_id'], plan['seed']), 'floor_light_v1'))
    scene.config['setup_only']['spawns'] = plan['spawns']
    orig = scene.robot_transform

    def tr(xml, **kw):
        xml = camera.transform_xml(orig(xml, **kw), profile_id=camera.PROFILE_ID)
        for rid in ('r1', 'r2', 'r3'):
            xml = stiffness(xml, servo_stiffness='real_v1', robot_id=rid)
        return xml
    scene.robot_transform = tr
    return build_world(scene, drive_profile=PROFILE, seed=plan['seed'], width=640, height=480, render=False,
                       warehouse_layout=scene.engine_layout, warehouse_cargo_ids=None, roller_collision='mesh',
                       idle_robot_contacts='off')


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('plan')
    ap.add_argument('--wheel-dr', required=True, help='ranges JSON (configs/wheel_dr/...)')
    ap.add_argument('--episodes', type=int, default=40)
    ap.add_argument('--seed0', type=int, default=88000)
    ap.add_argument('--durations', type=float, nargs='+', default=[0.03, 0.04, 0.06, 0.10])
    ap.add_argument('--value', type=float, default=0.35, help='wheel value (teacher issues 0.35)')
    ap.add_argument('--reps', type=int, default=2)
    ap.add_argument('--out', required=True)
    a = ap.parse_args(argv)

    from sim.camera_robot_port import CameraRobotPort
    from sim.wheel_dynamics_dr import WheelDR, load_ranges, sample_params
    from sim.wheel_dr_fidelity import compare_rows
    ranges = load_ranges(a.wheel_dr)
    plan = json.load(open(a.plan))
    world = build(plan)
    rid = plan['robot_id']
    port, robot = CameraRobotPort(world, rid), world.robot(rid)
    for s, v in INIT_SERVOS.items():
        port.apply({'kind': 'look', 'pan_pulse': v} if s == '6' else {'kind': 'arm', 'servo_id': int(s), 'pulse': v},
                   float(world.data.time))

    def settle(sec):
        end = float(world.data.time) + sec
        while float(world.data.time) < end - 1e-8:
            port.tick(float(world.data.time))
            port._set_motors((0.,) * 4)
            world._physics_step_for(robot)

    def pose():
        x, y, _ = robot.base_xyz()
        return np.array([x, y]), float(robot.base_rpy()[2])

    settle(1.0)
    rows = []
    for episode in range(-1, a.episodes):
        params = None
        world.wheel_dr = None
        if episode >= 0:
            params = sample_params(ranges, a.seed0 + episode, rid)
            world.wheel_dr = WheelDR({rid: params})
        for direction, pattern in PATTERNS.items():
            for dur in a.durations:
                for rep in range(a.reps):
                    p0, y0 = pose()
                    start = float(world.data.time)
                    while float(world.data.time) < start + dur - 1e-8:
                        port._set_motors(tuple(a.value * s for s in pattern))
                        world._physics_step_for(robot)
                    settle(0.6)
                    p1, y1 = pose()
                    d = p1 - p0
                    rows.append({'episode': episode, 'rep': rep, 'direction': direction, 'value': a.value,
                                 'pulse_s': dur,
                                 'forward_mm': round(float((d[0] * math.cos(y0) + d[1] * math.sin(y0)) * 1000), 3),
                                 'lateral_mm': round(float((-d[0] * math.sin(y0) + d[1] * math.cos(y0)) * 1000), 3),
                                 'dyaw_rad': round(math.atan2(math.sin(y1 - y0), math.cos(y1 - y0)), 5),
                                 'params': None if params is None else params.record()})
    Path(a.out).write_text(''.join(json.dumps(r) + '\n' for r in rows))
    print(percentile_table(rows))
    judged = compare_rows([r for r in rows if r['episode'] >= 0], ranges)
    print(json.dumps(judged, indent=1))
    return 0 if all(j['covered'] in (True, None) or j['suspect'] for j in judged) else 1


if __name__ == '__main__':
    raise SystemExit(main())
