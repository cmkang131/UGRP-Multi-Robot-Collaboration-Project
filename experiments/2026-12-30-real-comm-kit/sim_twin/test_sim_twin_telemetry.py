#!/usr/bin/env python3
"""Unit tests for sim_twin wall-contact telemetry, cube drop accuracy metrics, and randomized reset."""
from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

SIM_TWIN = Path(__file__).resolve().parent
KIT = SIM_TWIN.parent
REPO = Path(__file__).resolve().parents[3]
for p in (str(REPO), str(KIT), str(SIM_TWIN)):
    if p not in sys.path:
        sys.path.insert(0, p)

import green_woodrock_arena as gwa  # noqa: E402
import sim_robot_fleet_server as srv_mod  # noqa: E402


def test_randomize_spawns_deterministic_and_safe_bounds():
    r1, c1, y1 = gwa.randomize_spawns(42, base_cubes=gwa.CUBE_PRESETS['blue_room0'])
    r2, c2, y2 = gwa.randomize_spawns(42, base_cubes=gwa.CUBE_PRESETS['blue_room0'])
    r3, c3, y3 = gwa.randomize_spawns(43, base_cubes=gwa.CUBE_PRESETS['blue_room0'])
    assert r1 == r2 and c1 == c2 and y1 == y2
    assert r1 != r3 and c1 != c3
    # Safe room X bounds (well clear of +/-0.30 dividers and +/-0.90 outer walls)
    assert -0.72 <= r1['r1'][0] <= -0.48
    assert -0.12 <= r1['r2'][0] <= 0.12
    assert 0.48 <= r1['r3'][0] <= 0.72
    # Blue cube stays inside Room 0 open floor with valid yaw in [0, pi/2)
    assert -0.72 <= c1['blue'][0] <= -0.48
    assert 0.08 <= c1['blue'][1] <= 0.24
    assert 0.0 <= y1['blue'] < math.pi / 2.0


def test_wall_contact_telemetry_and_drop_accuracy_metrics():
    srv = srv_mod.SimFleetServer(cmd_port=18765, cam_port=18766, admin_port=18799)
    try:
        assert len(srv._wall_geom_ids) >= 8
        assert len(srv._robot_geom_to_rig) >= 15

        # Initially settled at spawn: zero wall contacts, zero robot contacts, zero room violations
        m0 = srv.get_metrics_locked()
        for rig in ('ugrp1', 'ras2', 'ras1'):
            assert m0['telemetry'][rig]['wall_contact_steps'] == 0
            assert m0['telemetry'][rig]['robot_contact_steps'] == 0
            assert m0['telemetry'][rig]['room_violation_steps'] == 0
        # Default green cube at (-0.60, 0.16) -> ~34.0 cm from door01 (-0.30, 0.0) & 18.0 cm from sign0 (-0.60, 0.34)
        assert abs(m0['cubes']['green']['dist_sign0_cm'] - 18.0) < 1.5
        assert abs(m0['cubes']['green']['door01_signed_x_cm'] - (-30.0)) < 1.5

        # Drive ugrp1 straight into the north woodrock wall (y=+0.45) to verify wall_contact_steps & max_wall_force_n
        r1 = srv.world.robot('r1')
        r1.set_base_pose_for_test((-0.60, 0.34, gwa.WHEEL_RADIUS_M), yaw=math.pi / 2.0)
        r1.set_motor_commands([0.40, 0.40, 0.40, 0.40])
        dt_mj = float(srv.world.model.opt.timestep)
        for _ in range(120):
            srv.world._physics_step_for(r1)
            srv._record_contacts_locked(dt_mj)
        m1 = srv.get_metrics_locked()
        assert m1['telemetry']['ugrp1']['wall_contact_steps'] > 0
        assert m1['telemetry']['ugrp1']['max_wall_force_n'] > 0.0
        assert 'gw_north' in m1['telemetry']['ugrp1']['wall_hits_by_geom']

        # Reset telemetry counters cleanly
        srv._reset_telemetry_locked()
        m2 = srv.get_metrics_locked()
        assert m2['telemetry']['ugrp1']['wall_contact_steps'] == 0
        assert m2['telemetry']['ugrp1']['max_wall_force_n'] == 0.0
    finally:
        srv.world.close()
