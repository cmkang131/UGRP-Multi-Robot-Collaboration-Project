#!/usr/bin/env python3
"""1:1 real-scale MuJoCo digital twin of the physical 3-room green-woodrock MasterPi arena.

Matches the physical lab arena (`media_1798792842745_ed550d03.png`):
- Total footprint: 1.80 m (X) x 0.90 m (Y) -> 3 side-by-side rooms of 0.60 m x 0.90 m:
    Room 0 (ugrp1 / r1): x in [-0.90, -0.30]
    Room 1 (ras2  / r2): x in [-0.30, +0.30]
    Room 2 (ras1  / r3): x in [+0.30, +0.90]
- Dark forest-green woodrock walls (0.45 m tall, 6 mm thick, white foam top/door edges).
- Two interior dividers at x = -0.30 m (Doorway 0|1) and x = +0.30 m (Doorway 1|2),
  each with a centered 0.30 m doorway opening (y in [-0.15, +0.15]).
- Procedural grey speckled carpet floor + three A4 (0.21 x 0.297 m) AprilTag 36h11
  posters (ID 0, ID 1, ID 2) mounted flush on the north wall of Rooms 0/1/2.
- 3 Hiwonder MasterPi v3 robots (exact repo physical model + REAL-fitted wrist robot_cam)
  and 3 x 3.0 cm free-body cubes (green in Room 0, blue in Room 1, red in Room 2).

1:1 3-room green-wall MuJoCo digital twin.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

os.environ.setdefault('MUJOCO_GL', 'osmesa')

import cv2
import mujoco
import numpy as np
from PIL import Image

SIM_TWIN_DIR = Path(__file__).resolve().parent
KIT_DIR = SIM_TWIN_DIR.parent
TEX_DIR = SIM_TWIN_DIR / 'textures'
REPO_ROOT = Path(os.environ.get('UGRP_REPO_ROOT', str(Path(__file__).resolve().parents[3])))

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(KIT_DIR) not in sys.path:
    sys.path.insert(0, str(KIT_DIR))

from sim.masterpi_dynamics_v2 import WHEEL_RADIUS_M  # noqa: E402
from sim.masterpi_robot_models import v3_robot_xml_transform  # noqa: E402
from sim.multi_masterpi_production import MultiMasterPiProductionV2  # noqa: E402

# ---- 1:1 Physical Arena Constants (meters) ----------------------------------------------------
ARENA_W_M = 1.80          # 3 rooms x 0.60 m
ARENA_D_M = 0.90          # room depth
ROOM_W_M = 0.60
WALL_H_M = 0.45
WALL_T_M = 0.006
DOOR_W_M = 0.30           # centered y in [-0.15, +0.15]
POSTER_W_M = 0.210        # A4 width
POSTER_H_M = 0.297        # A4 height
CUBE_HALF_M = 0.015       # 3.0 cm cube

# Logical rig -> MuJoCo robot_id in MultiMasterPiProductionV2
RIG_TO_SIM_ID: dict[str, str] = {
    'ugrp1': 'r1',
    'ras2': 'r2',
    'ras1': 'r3',
}
SIM_ID_TO_RIG: dict[str, str] = {v: k for k, v in RIG_TO_SIM_ID.items()}

# Default 1:1 room spawns: each robot faces North (+Y, yaw=+pi/2) with its cube ~28 cm ahead.
DEFAULT_ROBOT_SPAWNS: dict[str, tuple[float, float, float]] = {
    'r1': (-0.60, -0.22, math.pi / 2.0),   # ugrp1 in Room 0
    'r2': (0.00, -0.22, math.pi / 2.0),    # ras2  in Room 1
    'r3': (0.60, -0.22, math.pi / 2.0),    # ras1  in Room 2
}

# Cube body name mapping inside MultiMasterPiProductionV2 (we recolor yellow_block -> green!)
CUBE_BODY_MAP: dict[str, str] = {
    'green': 'yellow_block',
    'blue': 'blue_block',
    'red': 'red_block',
}

DEFAULT_CUBE_SPAWNS: dict[str, tuple[float, float, float]] = {
    'green': (-0.72, 0.24, CUBE_HALF_M),   # Room 0 (symmetric, >=25 cm from Sign 0 drop, 18 cm from west wall, crisp in FAR FOV)
    'blue': (0.00, 0.16, CUBE_HALF_M),     # Room 1 (centered in Room 1, crisp in FAR FOV)
    'red': (0.72, 0.24, CUBE_HALF_M),      # Room 2 (symmetric, >=25 cm from Sign 2 drop, 18 cm from east wall, crisp in FAR FOV)
}

CUBE_PRESETS: dict[str, dict[str, tuple[float, float, float]]] = {
    'default': dict(DEFAULT_CUBE_SPAWNS),
    'blue_room0': {
        'blue': (-0.60, 0.16, CUBE_HALF_M),
        'green': (0.00, 0.16, CUBE_HALF_M),
        'red': (0.60, 0.16, CUBE_HALF_M),
    },
    'red_room0': {
        'red': (-0.60, 0.16, CUBE_HALF_M),
        'blue': (0.00, 0.16, CUBE_HALF_M),
        'green': (0.60, 0.16, CUBE_HALF_M),
    },
}

DOORWAY_CENTERS: dict[str, tuple[float, float]] = {
    'door01': (-0.30, 0.00),
    'door12': (0.30, 0.00),
}
SIGN_DROP_CENTERS: dict[str, tuple[float, float]] = {
    'sign0': (-0.60, 0.34),
    'sign1': (0.00, 0.34),
    'sign2': (0.60, 0.34),
}


def randomize_spawns(
    seed: int,
    *,
    base_robots: dict[str, tuple[float, float, float]] = DEFAULT_ROBOT_SPAWNS,
    base_cubes: dict[str, tuple[float, float, float]] = DEFAULT_CUBE_SPAWNS,
) -> tuple[dict[str, tuple[float, float, float]], dict[str, tuple[float, float, float]], dict[str, float]]:
    """Generate deterministic randomized robot/cube spawns inside safe room bounds (including rotated cubes)."""
    rng = np.random.default_rng(int(seed))
    r_out: dict[str, tuple[float, float, float]] = {}
    room_x_safe = {'r1': (-0.72, -0.48), 'r2': (-0.12, 0.12), 'r3': (0.48, 0.72)}
    for sim_id, (rx, ry, ryaw) in base_robots.items():
        xlo, xhi = room_x_safe.get(sim_id, (rx - 0.06, rx + 0.06))
        nx = float(np.clip(rx + rng.uniform(-0.06, 0.06), xlo, xhi))
        ny = float(np.clip(ry + rng.uniform(-0.06, 0.06), -0.28, -0.14))
        nyaw = float(ryaw + math.radians(rng.uniform(-18.0, 18.0)))
        r_out[sim_id] = (round(nx, 4), round(ny, 4), round(nyaw, 5))

    c_out: dict[str, tuple[float, float, float]] = {}
    c_yaws: dict[str, float] = {}
    for col, (cx, cy, cz) in base_cubes.items():
        # Determine room center for clamping so cube stays comfortably away from walls/door jambs
        room_cx = -0.60 if cx < -0.30 else (0.00 if cx < 0.30 else 0.60)
        nx = float(np.clip(cx + rng.uniform(-0.08, 0.08), room_cx - 0.12, room_cx + 0.12))
        ny = float(np.clip(cy + rng.uniform(-0.06, 0.06), 0.08, 0.24))
        c_out[col] = (round(nx, 4), round(ny, 4), float(cz))
        c_yaws[col] = round(float(rng.uniform(0.0, math.pi / 2.0)), 5)
    return r_out, c_out, c_yaws

# Real-MasterPi calibrated reduced-mecanum dynamics:
#   fwd 0.35 / 0.08s -> ~1.00 cm (0.10s -> ~1.38 cm, matching real ugrp1 15.5 mm/0.10s)
#   back 0.35 / 0.07s -> ~0.83 cm
#   rot_r / rot_l 0.40 / 0.12s -> ~+/-14.96 deg (matching real MasterPi ~15 deg/pulse)
#   strafe 0.35 / 0.08s -> ~0.78 cm
REAL_MASTERPI_DYNAMICS: dict[str, float] = {
    'motor_time_constant_s': 0.035,
    'max_forward_force_n': 6.4,
    'max_lateral_force_n': 5.0,
    'max_yaw_torque_nm': 1.28,
    'linear_damping_n_per_mps': 2.0,
    'yaw_damping_nm_per_radps': 0.10,
    'stop_linear_damping_n_per_mps': 24.0,
    'stop_yaw_damping_nm_per_radps': 1.2,
}

# Photorealistic colors tuned to match physical arena HSV profiles under MuJoCo lighting
WALL_GREEN_RGBA = '0.055 0.255 0.145 1.0'
WALL_FOAM_EDGE_RGBA = '0.93 0.94 0.93 1.0'
CUBE_RGBA: dict[str, str] = {
    'green': '0.14 0.88 0.44 1.0',   # bright mint-green (H~72, S~210, V~225)
    'blue': '0.10 0.46 0.94 1.0',    # vivid blue (H~108, S~225, V~240)
    'red': '0.90 0.07 0.22 1.0',     # crimson red (H~175, S~235, V~230, 0 orange halo)
}


def ensure_textures(tex_dir: Path = TEX_DIR) -> dict[str, Path]:
    """Generate deterministic grey speckled carpet + A4 AprilTag 36h11 (ID 0, 1, 2) PNG textures."""
    tex_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}

    # 1. Grey speckled carpet (low saturation S <= 30, V ~ 125, realistic texture for Laplacian)
    carpet_path = tex_dir / 'carpet_grey.png'
    if not carpet_path.exists():
        rng = np.random.default_rng(20270101)
        base = np.full((512, 512, 3), 126, dtype=np.int16)
        fine = rng.integers(-22, 23, size=(512, 512, 1), dtype=np.int16)
        coarse_small = rng.integers(-10, 11, size=(64, 64, 1), dtype=np.int16).astype(np.float32)
        coarse = cv2.resize(coarse_small, (512, 512), interpolation=cv2.INTER_LINEAR)[:, :, None].astype(np.int16)
        tint = np.array([[[2, 0, -2]]], dtype=np.int16)
        img = np.clip(base + fine + coarse + tint, 40, 210).astype(np.uint8)
        Image.fromarray(img).save(carpet_path)
    paths['carpet'] = carpet_path

    # 2. A4 AprilTag 36h11 posters (ID 0, 1, 2) — white A4 sheet (512 x 724) with crisp black tag
    aruco_dict = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)
    for tag_id in (0, 1, 2):
        p = tex_dir / f'poster_apriltag_id{tag_id}.png'
        if not p.exists():
            # 512 x 724 matches 210 x 297 mm A4 ratio
            canvas = np.full((724, 512, 3), 248, dtype=np.uint8)
            marker_px = 232  # ~95 mm square tag on 210 mm A4 sheet (matches real print)
            marker = cv2.aruco.generateImageMarker(aruco_dict, tag_id, marker_px)
            marker_rgb = cv2.cvtColor(marker, cv2.COLOR_GRAY2RGB)
            x0 = (512 - marker_px) // 2
            y0 = 190  # upper-mid of A4 sheet (matches media_1798792842745_ed550d03.png & carry_search FOV)
            canvas[y0:y0 + marker_px, x0:x0 + marker_px] = marker_rgb
            # Subtle bottom caption line like real printed sheets
            cv2.putText(
                canvas, f'AprilTag 36h11 - ID {tag_id}', (110, 665),
                cv2.FONT_HERSHEY_SIMPLEX, 0.72, (40, 40, 40), 2, cv2.LINE_AA,
            )
            Image.fromarray(canvas).save(p)
        paths[f'poster_{tag_id}'] = p

    return paths


def _f(vals: tuple[float, ...]) -> str:
    return ' '.join(f'{v:.5f}' for v in vals)


def _add_woodrock_wall(
    wb: ET.Element,
    name: str,
    x0: float,
    x1: float,
    y0: float,
    y1: float,
    *,
    height: float = WALL_H_M,
    foam_edges: bool = True,
) -> None:
    """Add one dark-green woodrock wall panel with white foamboard top edge."""
    cx = 0.5 * (x0 + x1)
    cy = 0.5 * (y0 + y1)
    hx = max(0.001, 0.5 * abs(x1 - x0))
    hy = max(0.001, 0.5 * abs(y1 - y0))
    hz = 0.5 * height
    ET.SubElement(wb, 'geom', {
        'name': f'gw_{name}',
        'type': 'box',
        'pos': _f((cx, cy, hz)),
        'size': _f((hx, hy, hz)),
        'material': 'gw_wall_green',
        'contype': '1',
        'conaffinity': '1',
        'friction': '0.8 0.01 0.001',
    })
    if foam_edges:
        ET.SubElement(wb, 'geom', {
            'name': f'gw_{name}_top_edge',
            'type': 'box',
            'pos': _f((cx, cy, height + 0.0015)),
            'size': _f((hx + 0.0005, hy + 0.0005, 0.0015)),
            'material': 'gw_foam_edge',
            'contype': '0',
            'conaffinity': '0',
        })


def _build_arena_xml_transform(
    tex_paths: dict[str, Path],
    *,
    robot_spawns: dict[str, tuple[float, float, float]] = DEFAULT_ROBOT_SPAWNS,
    cube_spawns: dict[str, tuple[float, float, float]] = DEFAULT_CUBE_SPAWNS,
):
    """Return an xml_transform callable that turns MultiMasterPiProductionV2 into the 1:1 3-room twin."""
    v3_tx = v3_robot_xml_transform()

    def transform(xml: str) -> str:
        xml = v3_tx(xml)
        root = ET.fromstring(xml)
        opt = root.find('option')
        if opt is not None:
            # Apply repo's documented cargo_noslip_v1 solver setting (pure friction contact hold!)
            opt.set('noslip_iterations', '15')

        # Calibrate parallel-jaw rubber pad contact & servo pinch stiffness (condim=4 torsional friction)
        # while preserving full open jaw clearance (~59 mm at s1=2000) and floor clearance at touch.
        for g in root.iter('geom'):
            gname = g.get('name', '')
            if gname.endswith('left_finger') or gname.endswith('right_finger'):
                g.set('size', '0.0095 0.0056 0.0065')
                g.set('condim', '4')
                g.set('friction', '5.0 0.30 0.02')
                g.set('solref', '.006 1')
                g.set('solimp', '.97 .998 .0008')
            elif gname.endswith('_block_geom'):
                g.set('condim', '4')
                g.set('friction', '2.0 0.15 0.01')
        for act in root.iter('position'):
            if 'servo_gripper_' in act.get('name', ''):
                act.set('kp', '3200.0')
                act.set('forcerange', '-35 35')
        asset = root.find('asset')
        if asset is None:
            asset = ET.SubElement(root, 'asset')
        wb = root.find('worldbody')
        assert wb is not None

        # Even lab-ceiling skybox (V~205: satisfies top_sky >= 180 while distinct from glossy white A4 paper V>=230)
        for tx in list(asset.findall('texture')):
            if tx.get('type') == 'skybox':
                tx.set('rgb1', '0.82 0.83 0.84')
                tx.set('rgb2', '0.76 0.77 0.78')
        if not any(tx.get('type') == 'skybox' for tx in asset.findall('texture')):
            ET.SubElement(asset, 'texture', {
                'name': 'gw_skybox', 'type': 'skybox', 'builtin': 'gradient',
                'rgb1': '0.82 0.83 0.84', 'rgb2': '0.76 0.77 0.78', 'width': '256', 'height': '256',
            })

        # Textures & materials for grey carpet, green woodrock, white foam edge, and A4 AprilTag posters
        ET.SubElement(asset, 'texture', {
            'name': 'gw_carpet_tex', 'type': '2d', 'file': str(tex_paths['carpet']),
        })
        ET.SubElement(asset, 'material', {
            'name': 'gw_carpet_mat', 'texture': 'gw_carpet_tex',
            'texrepeat': '8 4', 'texuniform': 'true', 'specular': '0.02', 'shininess': '0.02', 'reflectance': '0.0',
        })
        ET.SubElement(asset, 'material', {
            'name': 'gw_wall_green', 'rgba': WALL_GREEN_RGBA,
            'specular': '0.04', 'shininess': '0.05', 'reflectance': '0.0',
        })
        ET.SubElement(asset, 'material', {
            'name': 'gw_foam_edge', 'rgba': WALL_FOAM_EDGE_RGBA,
            'specular': '0.05', 'shininess': '0.05', 'reflectance': '0.0',
        })
        for tag_id in (0, 1, 2):
            ET.SubElement(asset, 'texture', {
                'name': f'gw_poster_tex_{tag_id}', 'type': '2d', 'file': str(tex_paths[f'poster_{tag_id}']),
            })
            ET.SubElement(asset, 'material', {
                'name': f'gw_poster_mat_{tag_id}', 'texture': f'gw_poster_tex_{tag_id}',
                'texrepeat': '1 1', 'specular': '0.02', 'shininess': '0.02', 'reflectance': '0.0',
            })

        # Even bright overhead lab lighting across all 3 rooms (avoiding dark shadows in corners)
        for light in list(wb.findall('light')):
            wb.remove(light)
        for lx in (-0.60, 0.0, 0.60):
            ET.SubElement(wb, 'light', {
                'pos': _f((lx, 0.0, 2.2)), 'dir': '0 0 -1',
                'diffuse': '0.45 0.45 0.45', 'ambient': '0.28 0.28 0.28',
                'specular': '0.08 0.08 0.08', 'castshadow': 'false',
            })

        # Update floor to grey speckled carpet
        for g in wb.findall('geom'):
            name = g.get('name', '')
            if name == 'floor':
                g.set('material', 'gw_carpet_mat')
                g.set('size', '4.0 4.0 0.05')
                g.set('friction', '1.0 0.005 0.0001')
            elif name in (
                'team_beam_start_zone', 'team_beam_goal_zone',
                'warehouse_zone_a', 'warehouse_zone_b', 'warehouse_zone_c',
                'mixed_event_barrier',
            ):
                g.set('pos', '-20 -20 -1')
                g.set('rgba', '0 0 0 0')
                g.set('contype', '0')
                g.set('conaffinity', '0')

        # Move unused warehouse / beam bodies far outside the 3-room arena
        off_idx = 0
        for body in wb.findall('body'):
            bname = body.get('name', '')
            if bname in ('team_beam', 'warehouse_oak_plank', 'warehouse_steel_pipe', 'warehouse_wood_crate') or bname.startswith('warehouse_'):
                body.set('pos', f'{-18.0 - off_idx * 1.5:.2f} -18.0 0.05')
                off_idx += 1

        # Recolor the 3 cubes ONLY (preserve repo's exact calibrated mass/friction/solimp for rock-solid grasp physics!)
        body_to_color = {v: k for k, v in CUBE_BODY_MAP.items()}
        for body in wb.findall('body'):
            bname = body.get('name', '')
            if bname in body_to_color:
                col = body_to_color[bname]
                cx, cy, cz = cube_spawns[col]
                body.set('pos', _f((cx, cy, cz)))
                for g in body.findall('geom'):
                    g.set('rgba', CUBE_RGBA[col])
                    if 'material' in g.attrib:
                        del g.attrib['material']

        # Place the 3 MasterPi robots at their room spawns
        for body in wb.findall('body'):
            bname = body.get('name', '')
            for sim_id, (rx, ry, ryaw) in robot_spawns.items():
                if bname == f'{sim_id}__robot':
                    body.set('pos', _f((rx, ry, WHEEL_RADIUS_M)))
                    half_yaw = 0.5 * ryaw
                    body.set('quat', _f((math.cos(half_yaw), 0.0, 0.0, math.sin(half_yaw))))

        # Build the 1:1 3-room green woodrock walls
        x_min, x_max = -0.5 * ARENA_W_M, 0.5 * ARENA_W_M   # -0.90 .. +0.90
        y_min, y_max = -0.5 * ARENA_D_M, 0.5 * ARENA_D_M   # -0.45 .. +0.45
        ht = 0.5 * WALL_T_M
        d_half = 0.5 * DOOR_W_M                            # 0.15 m

        # Perimeter walls
        _add_woodrock_wall(wb, 'north', x_min - ht, x_max + ht, y_max - ht, y_max + ht)
        _add_woodrock_wall(wb, 'south', x_min - ht, x_max + ht, y_min - ht, y_min + ht)
        _add_woodrock_wall(wb, 'west', x_min - ht, x_min + ht, y_min, y_max)
        _add_woodrock_wall(wb, 'east', x_max - ht, x_max + ht, y_min, y_max)

        # Two interior divider walls (x = -0.30 for Doorway 0|1, x = +0.30 for Doorway 1|2)
        for div_name, dx in (('div01', -0.30), ('div12', 0.30)):
            _add_woodrock_wall(wb, f'{div_name}_north', dx - ht, dx + ht, d_half, y_max + 0.04)
            _add_woodrock_wall(wb, f'{div_name}_south', dx - ht, dx + ht, y_min - 0.04, -d_half)
            # Crisp white foam vertical edge strips on the doorway jambs (matches real woodrock cut edges)
            for jname, jy in (('n_jamb', d_half - 0.001), ('s_jamb', -d_half + 0.001)):
                ET.SubElement(wb, 'geom', {
                    'name': f'gw_{div_name}_{jname}_edge',
                    'type': 'box',
                    'pos': _f((dx, jy, 0.5 * WALL_H_M)),
                    'size': _f((ht + 0.0005, 0.001, 0.5 * WALL_H_M)),
                    'material': 'gw_foam_edge',
                    'contype': '0',
                    'conaffinity': '0',
                })

        # Mount the 3 A4 AprilTag 36h11 posters on the upper half of the north wall (matching real photo:
        # top edge ~1.5 cm below top of 45 cm green wall -> z center = 0.285 m, spanning z = 0.136..0.434 m).
        for tag_id, px in ((0, -0.60), (1, 0.00), (2, 0.60)):
            # Place a thin textured box: MuJoCo box +Z face maps PNG upright (+X right, +Y up);
            # rotate +90 deg around X so +Z faces South (-Y) cleanly into each room!
            ET.SubElement(wb, 'geom', {
                'name': f'gw_poster_id{tag_id}',
                'type': 'box',
                'pos': _f((px, y_max - ht - 0.0015, 0.285)),
                'size': _f((0.5 * POSTER_W_M, 0.5 * POSTER_H_M, 0.0008)),
                'euler': '1.5707963 0 0',
                'material': f'gw_poster_mat_{tag_id}',
                'contype': '0',
                'conaffinity': '0',
            })

        # Overhead top-down camera (matching media_1798792842745_ed550d03.png perspective) + iso camera
        ET.SubElement(wb, 'camera', {
            'name': 'arena_top',
            'pos': '0.00 -0.22 2.25',
            'xyaxes': '1 0 0 0 0.995 0.097',
            'fovy': '42',
        })
        ET.SubElement(wb, 'camera', {
            'name': 'arena_iso',
            'pos': '0.00 -1.35 1.45',
            'xyaxes': '1 0 0 0 0.73 0.68',
            'fovy': '45',
        })

        return ET.tostring(root, encoding='unicode')

    return transform


def build_green_woodrock_world(
    *,
    robot_spawns: dict[str, tuple[float, float, float]] = DEFAULT_ROBOT_SPAWNS,
    cube_spawns: dict[str, tuple[float, float, float]] = DEFAULT_CUBE_SPAWNS,
    render: bool = True,
) -> MultiMasterPiProductionV2:
    """Instantiate the 1:1 3-room green-woodrock MuJoCo world with 3 MasterPi v3 robots."""
    tex_paths = ensure_textures()
    tx = _build_arena_xml_transform(tex_paths, robot_spawns=robot_spawns, cube_spawns=cube_spawns)
    world = MultiMasterPiProductionV2(
        xml_transform=tx,
        dynamics=REAL_MASTERPI_DYNAMICS,
        render=render,
    )
    reset_arena_poses(world, robot_spawns=robot_spawns, cube_spawns=cube_spawns)
    return world


def reset_arena_poses(
    world: MultiMasterPiProductionV2,
    *,
    robot_spawns: dict[str, tuple[float, float, float]] = DEFAULT_ROBOT_SPAWNS,
    cube_spawns: dict[str, tuple[float, float, float]] = DEFAULT_CUBE_SPAWNS,
    cube_yaws: dict[str, float] | None = None,
    init_pwm: dict[int, int] | None = None,
) -> None:
    """Place all 3 robots and 3 cubes cleanly at their 1:1 room coordinates and settle physics."""
    far_pwm = init_pwm or {1: 2000, 3: 740, 4: 2320, 5: 1320, 6: 1500}
    mujoco.mj_resetData(world.model, world.data)
    # Deactivate any multi-robot grasp constraints cleanly
    for eid in getattr(world, 'grasp_weld_ids', {}).values():
        if int(eid) >= 0:
            world.data.eq_active[int(eid)] = 0

    # Keep unused bodies off-arena
    for bname in ('team_beam', 'warehouse_oak_plank', 'warehouse_steel_pipe', 'warehouse_wood_crate'):
        bid = mujoco.mj_name2id(world.model, mujoco.mjtObj.mjOBJ_BODY, bname)
        if bid >= 0:
            jadr = world.model.body_jntadr[bid]
            if jadr >= 0 and world.model.jnt_type[jadr] == mujoco.mjtJoint.mjJNT_FREE:
                qadr = world.model.jnt_qposadr[jadr]
                world.data.qpos[qadr:qadr + 3] = [-18.0, -18.0, 0.05]
                world.data.qpos[qadr + 3:qadr + 7] = [1.0, 0.0, 0.0, 0.0]

    for sim_id, (rx, ry, ryaw) in robot_spawns.items():
        r = world.robot(sim_id)
        r.set_base_pose_for_test((rx, ry, WHEEL_RADIUS_M), yaw=ryaw)
        r.set_motor_commands([0.0, 0.0, 0.0, 0.0])
        r.set_servo_pulses(far_pwm)

    for col, (cx, cy, cz) in cube_spawns.items():
        bname = CUBE_BODY_MAP[col]
        bid = mujoco.mj_name2id(world.model, mujoco.mjtObj.mjOBJ_BODY, bname)
        assert bid >= 0, f'cube body not found: {bname}'
        jadr = world.model.body_jntadr[bid]
        qadr = world.model.jnt_qposadr[jadr]
        vadr = world.model.jnt_dofadr[jadr]
        world.data.qpos[qadr:qadr + 3] = [cx, cy, cz]
        cyaw = float((cube_yaws or {}).get(col, 0.0))
        world.data.qpos[qadr + 3:qadr + 7] = [math.cos(0.5 * cyaw), 0.0, 0.0, math.sin(0.5 * cyaw)]
        world.data.qvel[vadr:vadr + 6] = 0.0

    mujoco.mj_forward(world.model, world.data)
    # Settle arm joints cleanly into FAR pose (~0.6 s of sim time)
    for _ in range(300):
        world._physics_step_for(world.robot('r1'))


def get_arena_state(world: MultiMasterPiProductionV2) -> dict[str, Any]:
    """Return ground-truth 3D positions of all 3 robots and 3 cubes (for offline eval/verification only)."""
    state: dict[str, Any] = {'sim_time': round(float(world.data.time), 4), 'robots': {}, 'cubes': {}}
    for rig, sim_id in RIG_TO_SIM_ID.items():
        bid = mujoco.mj_name2id(world.model, mujoco.mjtObj.mjOBJ_BODY, f'{sim_id}__robot')
        pos = world.data.xpos[bid]
        xmat = world.data.xmat[bid].reshape(3, 3)
        yaw = math.atan2(float(xmat[1, 0]), float(xmat[0, 0]))
        room = 0 if pos[0] < -0.30 else (1 if pos[0] < 0.30 else 2)
        state['robots'][rig] = {
            'sim_id': sim_id,
            'xyz': [round(float(v), 4) for v in pos],
            'yaw_deg': round(math.degrees(yaw), 1),
            'room': room,
        }
    for col, bname in CUBE_BODY_MAP.items():
        bid = mujoco.mj_name2id(world.model, mujoco.mjtObj.mjOBJ_BODY, bname)
        pos = world.data.xpos[bid]
        room = 0 if pos[0] < -0.30 else (1 if pos[0] < 0.30 else 2)
        state['cubes'][col] = {
            'xyz': [round(float(v), 4) for v in pos],
            'room': room,
        }
    return state


def compute_cube_drop_metrics(world: MultiMasterPiProductionV2) -> dict[str, dict[str, Any]]:
    """Compute exact 3D cube positions & cm distances to doorway centerlines (+/-0.30, 0) and sign drop zones."""
    out: dict[str, dict[str, Any]] = {}
    for col, bname in CUBE_BODY_MAP.items():
        bid = mujoco.mj_name2id(world.model, mujoco.mjtObj.mjOBJ_BODY, bname)
        pos = world.data.xpos[bid]
        cx, cy, cz = float(pos[0]), float(pos[1]), float(pos[2])
        room = 0 if cx < -0.30 else (1 if cx < 0.30 else 2)
        d01 = math.hypot(cx - DOORWAY_CENTERS['door01'][0], cy - DOORWAY_CENTERS['door01'][1]) * 100.0
        d12 = math.hypot(cx - DOORWAY_CENTERS['door12'][0], cy - DOORWAY_CENTERS['door12'][1]) * 100.0
        sign_dists = {
            sname: round(math.hypot(cx - sx, cy - sy) * 100.0, 2)
            for sname, (sx, sy) in SIGN_DROP_CENTERS.items()
        }
        all_lm = {'door01': round(d01, 2), 'door12': round(d12, 2), **sign_dists}
        nearest_lm = min(all_lm, key=all_lm.get)
        out[col] = {
            'xyz': [round(cx, 4), round(cy, 4), round(cz, 4)],
            'room': room,
            'dist_door01_cm': round(d01, 2),
            'door01_signed_x_cm': round((cx - (-0.30)) * 100.0, 2),
            'door01_abs_y_cm': round(abs(cy) * 100.0, 2),
            'dist_door12_cm': round(d12, 2),
            'door12_signed_x_cm': round((cx - 0.30) * 100.0, 2),
            'door12_abs_y_cm': round(abs(cy) * 100.0, 2),
            **{f'dist_{k}_cm': v for k, v in sign_dists.items()},
            'nearest_landmark': nearest_lm,
            'nearest_dist_cm': all_lm[nearest_lm],
        }
    return out


def render_preview(out_dir: Path) -> dict[str, Any]:
    """Render overhead + iso + all 3 wrist views (FAR + carry_search + doorway) and run real vision detectors."""
    import green_room_skill as grs

    out_dir.mkdir(parents=True, exist_ok=True)
    world = build_green_woodrock_world()
    report: dict[str, Any] = {'state': get_arena_state(world), 'views': {}}
    try:
        (out_dir / 'arena_top.jpg').write_bytes(world.render_team_jpeg(camera='arena_top', quality=90))
        (out_dir / 'arena_iso.jpg').write_bytes(world.render_team_jpeg(camera='arena_iso', quality=90))

        # 1. FAR wrist-camera views: check color cube detection for each room
        rig_colors = {'ugrp1': 'green', 'ras2': 'blue', 'ras1': 'red'}
        rig_signs = {'ugrp1': 0, 'ras2': 1, 'ras1': 2}
        for rig, sim_id in RIG_TO_SIM_ID.items():
            jpg = world.render_jpeg(robot_id=sim_id, camera='robot_cam', quality=85)
            p = out_dir / f'{rig}_far.jpg'
            p.write_bytes(jpg)
            col = rig_colors[rig]
            blob = grs.detect_color_raw(jpg, color=col)
            other_fps = {
                oc: grs.detect_color_raw(jpg, color=oc)
                for oc in ('green', 'blue', 'red') if oc != col
            }
            tag = grs.detect_aruco_sign(jpg, rig_signs[rig], marker_dict='apriltag36h11')
            report['views'][f'{rig}_far'] = {
                'path': str(p),
                'target_color': col,
                'target_blob': list(blob) if blob else None,
                'other_color_fps': other_fps,
                'tag_in_far': {'id': tag['id'], 'cx': round(tag['cx'], 1), 'h': round(tag['height_px'], 1)} if tag else None,
            }

        # 2. Upright carry_search wall views: check AprilTag ID 0/1/2 + front_wall_clearance
        carry_wall = {1: 1480, 3: 960, 4: 2100, 5: 1380, 6: 1500}
        for sim_id in RIG_TO_SIM_ID.values():
            world.robot(sim_id).set_servo_pulses(carry_wall)
        for _ in range(300):
            world._physics_step_for(world.robot('r1'))
        for rig, sim_id in RIG_TO_SIM_ID.items():
            jpg = world.render_jpeg(robot_id=sim_id, camera='robot_cam', quality=85)
            p = out_dir / f'{rig}_wall_id{rig_signs[rig]}.jpg'
            p.write_bytes(jpg)
            tag = grs.detect_aruco_sign(jpg, rig_signs[rig], marker_dict='apriltag36h11')
            clr = grs.analyze_front_wall_clearance(jpg)
            door_fp = grs.detect_carpet_doorway_gap(jpg)
            report['views'][f'{rig}_wall'] = {
                'path': str(p),
                'expected_tag_id': rig_signs[rig],
                'tag': {'id': tag['id'], 'cx': round(tag['cx'], 1), 'h': round(tag['height_px'], 1)} if tag else None,
                'front_blocked': clr['front_blocked'],
                'door_fp_on_poster': door_fp is not None,
            }

        # 3. Rotate ugrp1 to face East (yaw=0) toward Doorway 0|1 and check detect_carpet_doorway_gap
        world.robot('r1').set_base_pose_for_test((-0.62, 0.0, WHEEL_RADIUS_M), yaw=0.0)
        mujoco.mj_forward(world.model, world.data)
        for _ in range(50):
            world._physics_step_for(world.robot('r1'))
        jpg_door = world.render_jpeg(robot_id='r1', camera='robot_cam', quality=85)
        p_door = out_dir / 'ugrp1_door01.jpg'
        p_door.write_bytes(jpg_door)
        gap = grs.detect_carpet_doorway_gap(jpg_door)
        report['views']['ugrp1_door01'] = {
            'path': str(p_door),
            'doorway_gap': gap,
        }

        (out_dir / 'preview_report.json').write_text(json.dumps(report, indent=2) + '\n')
    finally:
        world.close()
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--preview', type=Path, default=SIM_TWIN_DIR / 'preview')
    a = ap.parse_args()
    rep = render_preview(a.preview)
    print(json.dumps(rep, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
