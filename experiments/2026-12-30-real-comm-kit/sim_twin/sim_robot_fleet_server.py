#!/usr/bin/env python3
"""Simulated 3-robot MasterPi TCP server matching the exact `real_robot/server.py` + `camera.py` contract.

Exposes all 3 simulated MasterPi v3 robots in the 1:1 green-woodrock MuJoCo arena over
standard ports 8765 (command JSONL) and 8766 (640x480 JPEG stream) on loopback aliases:
  - ugrp1 (r1, Room 0): 127.0.0.11:8765 / 8766
  - ras2  (r2, Room 1): 127.0.0.12:8765 / 8766
  - ras1  (r3, Room 2): 127.0.0.13:8765 / 8766
Plus a JSON admin/control socket on 127.0.0.1:18790 (`ping`, `state`, `snapshot`, `reset`, `shutdown`).

Unmodified `green_room_skill.py`, `act_3color_pick.py` (`step8000` ACT), and `run_real_comm_exp.py`
connect directly to these endpoints with zero changes to their control logic.
"""
from __future__ import annotations

import argparse
import json
import os
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

os.environ.setdefault('MUJOCO_GL', 'osmesa')

import cv2
import mujoco
import numpy as np

SIM_TWIN_DIR = Path(__file__).resolve().parent
KIT_DIR = SIM_TWIN_DIR.parent
REPO_ROOT = Path(os.environ.get('UGRP_REPO_ROOT', str(Path(__file__).resolve().parents[3])))

for p in (str(REPO_ROOT), str(KIT_DIR), str(SIM_TWIN_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from green_woodrock_arena import (  # noqa: E402
    CUBE_BODY_MAP,
    CUBE_PRESETS,
    DEFAULT_CUBE_SPAWNS,
    DEFAULT_ROBOT_SPAWNS,
    RIG_TO_SIM_ID,
    build_green_woodrock_world,
    compute_cube_drop_metrics,
    get_arena_state,
    randomize_spawns,
    reset_arena_poses,
)
from real_robot.camera import encode as encode_cam_frame  # noqa: E402
from real_robot.executor import MAX_PULSE_DURATION_S, contract  # noqa: E402

DEFAULT_RIG_HOSTS: dict[str, str] = {
    'ugrp1': '127.0.0.11',
    'ras2': '127.0.0.12',
    'ras1': '127.0.0.13',
}
# Physical doorway wheel-curb X bounds per robot (keeps every chassis cleanly inside its own room
# while the +20.5 cm arm & cubes cross the +/-0.30 m doorway lines freely for handover, #580/#588).
SIM_ROOM_X_BOUNDS: dict[str, tuple[float, float]] = {
    'ugrp1': (-0.82, -0.34),
    'ras2': (-0.24, 0.24),
    'ras1': (0.34, 0.82),
}
ADMIN_PORT_DEFAULT = 18790
SIM_SERVO_SLEW_PWM_PER_S = 2000.0
SERVOS = (1, 3, 4, 5, 6)

# Per-rig servo horn offset compensation so physical rig-calibrated PWMs in `green_room_skill.py`
# and `act_3color_pick.py` map cleanly to canonical MuJoCo MasterPi v3 joint angles!
# Real robot server applies s4_offset_pwm (ras1: -100) and real physical horn offsets differ from sim:
#   ras1 logical touch: 1235/2030/2500 -> canonical sim touch: 1235/1930/2500 (s4 -= 100)
#   ras2 logical touch: 1155/1930/2410 -> canonical sim touch: 1235/1930/2500 (s3 += 80, s5 += 90 at touch)
#   ugrp1 logical touch: 1000/1930/2410 -> canonical sim touch: 1235/1930/2500 (s3 += 235, s5 += 90 at touch)
# Note: FAR (740/2320/1320) and NEAR (500/2400/1320) are shared across all rigs, so we apply
# piecewise-linear inverse mapping on s3/s5 only below FAR/NEAR, matching `act_3color_pick.py`!
RIG_SIM_S4_OFFSET: dict[str, int] = {
    'ugrp1': 0,
    'ras2': 0,
    'ras1': -100,
}


def map_rig_pwm_to_sim(rig: str, pwm: dict[int, int], *, apply_rig_offsets: bool = True) -> dict[int, int]:
    """Map logical rig PWM -> exact canonical MuJoCo v3 PWM.

    Upright search poses (`s5 <= 1500`: FAR, NEAR, carry_search) are already canonical across
    rigs except for `ras1`'s hardware `s4_offset_pwm = -100`. Lowered grasp/place poses
    (`s5 >= 2000`: ACT trajectories, floor-touch) smoothly blend into `act_3color_pick.rig_to_canonical_pwm`.
    """
    out = {int(k): int(v) for k, v in pwm.items()}
    if not apply_rig_offsets:
        return out
    s5 = float(out.get(5, 1320))
    # 0.0 for upright poses (s5 <= 1500), 1.0 for lowered ACT/touch/place poses (s5 >= 2000)
    lower_blend = max(0.0, min(1.0, (s5 - 1500.0) / 500.0))
    base = dict(out)
    s4_off = RIG_SIM_S4_OFFSET.get(rig, 0)
    if 4 in base and s4_off:
        base[4] = max(500, min(2400, base[4] + s4_off))
    if lower_blend <= 1e-6:
        out = base
    else:
        try:
            import act_3color_pick as act3
            str_pwm = {str(k): int(v) for k, v in out.items()}
            canon = act3.rig_to_canonical_pwm(rig, str_pwm)
            blended = {}
            for k, bv in base.items():
                cv = float(canon.get(str(k), bv))
                blended[k] = max(500, min(2500, int(round((1.0 - lower_blend) * bv + lower_blend * cv))))
            out = blended
        except Exception:
            out = base
    # Cap s4 safely in sim as well (canonical FAR=2320, NEAR=2400, touch=2097)
    if 4 in out:
        out[4] = max(500, min(2400, out[4]))
    return out


class SimRobotChannel:
    """Per-robot command state (mirrors `real_robot/executor.py` semantics on one MuJoCo robot)."""

    def __init__(self, rig: str, sim_id: str, *, apply_rig_offsets: bool = True):
        self.rig = rig
        self.sim_id = sim_id
        self.apply_rig_offsets = apply_rig_offsets
        self.last_seq: int | None = None
        self.logical_pwm: dict[int, int] = {}
        self.sim_applied_pwm: dict[int, float] = {1: 2000.0, 3: 740.0, 4: 2320.0, 5: 1320.0, 6: 1500.0}
        self.sim_target_pwm: dict[int, float] = dict(self.sim_applied_pwm)
        self.servo_slew_rate: dict[int, float] = {s: SIM_SERVO_SLEW_PWM_PER_S for s in SERVOS}
        self.wheel_cmd: list[float] = [0.0, 0.0, 0.0, 0.0]
        self.wheel_deadlines: list[float | None] = [None, None, None, None]
        self.locked_sim_color: str | None = None
        self.latest_jpeg: bytes | None = None
        self.latest_frame_t: float = 0.0
        self.frame_id: int = 0

    def reset_state(self, init_pwm: dict[int, int] | None = None) -> None:
        base = init_pwm or {1: 2000, 3: 740, 4: 2320, 5: 1320, 6: 1500}
        self.last_seq = None
        self.logical_pwm = {}
        self.sim_applied_pwm = {int(k): float(v) for k, v in base.items()}
        self.sim_target_pwm = dict(self.sim_applied_pwm)
        self.servo_slew_rate = {s: SIM_SERVO_SLEW_PWM_PER_S for s in SERVOS}
        self.wheel_cmd = [0.0, 0.0, 0.0, 0.0]
        self.wheel_deadlines = [None, None, None, None]
        self.locked_sim_color = None

    def handle_message(self, msg: dict[str, Any], sim_now: float) -> dict[str, Any]:
        t_wall = time.monotonic()
        if 'init_servos' in msg:
            try:
                pwm_in = msg['init_servos']
                dur = max(0.05, float(msg.get('duration_s', 1.5)))
                parsed: dict[int, int] = {}
                for k, v in pwm_in.items():
                    s = int(k)
                    if s not in SERVOS or type(v) is not int or not (500 <= v <= 2500):
                        raise ValueError(f'invalid initial servo {k}={v}')
                    parsed[s] = v
                self.logical_pwm = dict(parsed)
                sim_tgt = map_rig_pwm_to_sim(self.rig, parsed, apply_rig_offsets=self.apply_rig_offsets)
                for s, tv in sim_tgt.items():
                    cur = self.sim_applied_pwm.get(s, float(tv))
                    self.sim_target_pwm[s] = float(tv)
                    self.servo_slew_rate[s] = max(200.0, abs(float(tv) - cur) / dur)
                self.wheel_cmd = [0.0, 0.0, 0.0, 0.0]
                self.wheel_deadlines = [None, None, None, None]
                self.last_seq = None
                return {'status': 'initialized', 't_recv': t_wall}
            except (ValueError, KeyError, TypeError) as exc:
                return {'status': 'rejected', 'reason': str(exc), 't_recv': t_wall}

        if 'command' in msg:
            seq = int(msg.get('seq', -1))
            try:
                if self.last_seq is not None and seq <= self.last_seq:
                    raise ValueError(f'stale sequence {seq} <= {self.last_seq}')
                val = contract.command(msg['command'])
                # Allow attaching without init_servos (e.g. --skip-pick Stage 2 handoff)
                parsed = {int(k): int(v) for k, v in val['pwm'].items()}
                self.logical_pwm = dict(parsed)
                sim_tgt = map_rig_pwm_to_sim(self.rig, parsed, apply_rig_offsets=self.apply_rig_offsets)
                for s, tv in sim_tgt.items():
                    self.sim_target_pwm[s] = float(tv)
                    self.servo_slew_rate[s] = SIM_SERVO_SLEW_PWM_PER_S
                for i in range(4):
                    w = float(val['wheels'][i])
                    dt = min(MAX_PULSE_DURATION_S, float(val['duration_s'][i]))
                    self.wheel_cmd[i] = w
                    self.wheel_deadlines[i] = (sim_now + dt) if (w != 0.0 and dt > 0.0) else None
                self.last_seq = seq
                return {'seq': seq, 'status': 'applied', 't_recv': t_wall}
            except (ValueError, KeyError, TypeError) as exc:
                return {'seq': seq, 'status': 'rejected', 'reason': str(exc), 't_recv': t_wall}

        if 'stop' in msg:
            self.wheel_cmd = [0.0, 0.0, 0.0, 0.0]
            self.wheel_deadlines = [None, None, None, None]
            return {'status': 'stopped', 't_recv': t_wall}

        if 'shutdown' in msg:
            self.wheel_cmd = [0.0, 0.0, 0.0, 0.0]
            self.wheel_deadlines = [None, None, None, None]
            return {'status': 'shutdown', 't_recv': t_wall}

        return {'status': 'rejected', 'reason': 'unknown message', 't_recv': t_wall}

    def step_actuators(self, robot_ctrl: Any, sim_now: float, dt: float) -> None:
        # Enforce wheel pulse deadlines
        for i in range(4):
            dl = self.wheel_deadlines[i]
            if dl is not None and sim_now >= dl:
                self.wheel_cmd[i] = 0.0
                self.wheel_deadlines[i] = None
        robot_ctrl.set_motor_commands(list(self.wheel_cmd))

        # Slew servos smoothly toward target PWM
        updates: dict[int, int] = {}
        for s in SERVOS:
            cur = self.sim_applied_pwm[s]
            tgt = self.sim_target_pwm[s]
            if abs(tgt - cur) > 1e-6:
                max_step = self.servo_slew_rate[s] * dt
                moved = cur + max(-max_step, min(max_step, tgt - cur))
                self.sim_applied_pwm[s] = moved
                updates[s] = int(round(moved))
        if updates:
            robot_ctrl.set_servo_pulses(updates)


class SimFleetServer:
    """Runs the shared MuJoCo 3-room digital twin + TCP command/camera servers for all 3 robots."""

    def __init__(
        self,
        *,
        rig_hosts: dict[str, str] = DEFAULT_RIG_HOSTS,
        cmd_port: int = 8765,
        cam_port: int = 8766,
        admin_port: int = ADMIN_PORT_DEFAULT,
        apply_rig_offsets: bool = True,
        cam_period_s: float = 0.10,
    ):
        self.rig_hosts = dict(rig_hosts)
        self.cmd_port = int(cmd_port)
        self.cam_port = int(cam_port)
        self.admin_port = int(admin_port)
        self.cam_period_s = float(cam_period_s)
        self.world = build_green_woodrock_world(render=True)
        self.lock = threading.Lock()
        self.stop_evt = threading.Event()
        self.channels: dict[str, SimRobotChannel] = {
            rig: SimRobotChannel(rig, sim_id, apply_rig_offsets=apply_rig_offsets)
            for rig, sim_id in RIG_TO_SIM_ID.items()
        }
        self.active_cam_rigs: set[str] = set()
        self._threads: list[threading.Thread] = []
        self._listeners: list[socket.socket] = []
        # Zero-overhead trajectory video recorder (records qpos at sim-time fps in <0.02 ms;
        # renders crisp 1280x516 side-by-side arena_iso + arena_top H.264 mp4 offline on stop_record!)
        self._rec_active: bool = False
        self._rec_mp4_path: Path | None = None
        self._rec_fps: float = 6.0
        self._rec_max_frames: int = 240
        self._rec_title: str = ''
        self._rec_traj: list[tuple[float, np.ndarray, str]] = []
        self._rec_last_sim_t: float = -1e9
        self._rec_start_sim_t: float = 0.0
        self._rec_keep_frames: bool = False
        # Exact MuJoCo wall-contact, robot-contact & room-violation telemetry (#624)
        self._wall_geom_ids: dict[int, str] = {}
        self._robot_geom_to_rig: dict[int, str] = {}
        self._build_contact_geom_maps()
        self._telemetry: dict[str, dict[str, Any]] = {}
        self._reset_telemetry_locked()

    def _build_contact_geom_maps(self) -> None:
        m = self.world.model
        sim_to_rig = {sid: rig for rig, sid in RIG_TO_SIM_ID.items()}
        for gid in range(int(m.ngeom)):
            name = mujoco.mj_id2name(m, mujoco.mjtObj.mjOBJ_GEOM, gid) or ''
            if name.startswith('gw_') and int(m.geom_contype[gid]) != 0:
                self._wall_geom_ids[gid] = name
            else:
                for sid, rig in sim_to_rig.items():
                    if name.startswith(f'{sid}__'):
                        self._robot_geom_to_rig[gid] = rig
                        break

    def _reset_telemetry_locked(self) -> None:
        self._telemetry = {
            rig: {
                'physics_steps': 0,
                'wall_contact_steps': 0,
                'wall_contact_s': 0.0,
                'max_wall_force_n': 0.0,
                'wall_hits_by_geom': {},
                'robot_contact_steps': 0,
                'room_violation_steps': 0,
            }
            for rig in self.channels
        }

    def _record_contacts_locked(self, dt_mj: float) -> None:
        d = self.world.data
        m = self.world.model
        wall_hit_rigs: set[str] = set()
        robot_hit_rigs: set[str] = set()
        for rig in self._telemetry:
            self._telemetry[rig]['physics_steps'] += 1
        wrench = np.zeros(6, dtype=float)
        for ci in range(int(d.ncon)):
            con = d.contact[ci]
            g1, g2 = int(con.geom1), int(con.geom2)
            r1 = self._robot_geom_to_rig.get(g1)
            r2 = self._robot_geom_to_rig.get(g2)
            if r1 is not None and r2 is not None and r1 != r2:
                robot_hit_rigs.add(r1)
                robot_hit_rigs.add(r2)
                continue
            w1 = self._wall_geom_ids.get(g1)
            w2 = self._wall_geom_ids.get(g2)
            if (r1 is not None and w2 is not None) or (r2 is not None and w1 is not None):
                rig = r1 if r1 is not None else r2
                wname = w2 if w2 is not None else w1
                assert rig is not None and wname is not None
                wall_hit_rigs.add(rig)
                t = self._telemetry[rig]
                t['wall_hits_by_geom'][wname] = int(t['wall_hits_by_geom'].get(wname, 0)) + 1
                if int(con.efc_address) >= 0:
                    wrench[:] = 0.0
                    mujoco.mj_contactForce(m, d, ci, wrench)
                    fn = abs(float(wrench[0]))
                    if fn > t['max_wall_force_n']:
                        t['max_wall_force_n'] = round(fn, 3)
        for rig in wall_hit_rigs:
            self._telemetry[rig]['wall_contact_steps'] += 1
            self._telemetry[rig]['wall_contact_s'] = round(self._telemetry[rig]['wall_contact_steps'] * dt_mj, 4)
        for rig in robot_hit_rigs:
            self._telemetry[rig]['robot_contact_steps'] += 1

    def get_metrics_locked(self) -> dict[str, Any]:
        return {
            'sim_time': round(float(self.world.data.time), 4),
            'telemetry': {
                rig: {
                    **vals,
                    'wall_hits_by_geom': dict(vals['wall_hits_by_geom']),
                }
                for rig, vals in self._telemetry.items()
            },
            'cubes': compute_cube_drop_metrics(self.world),
            'held_cubes': {r: ch.locked_sim_color for r, ch in self.channels.items()},
        }

    def _update_carry_locks_locked(self) -> None:
        """Engage MultiMasterPiProductionV2 carry weld ONLY after genuine pure-friction lift.

        - Grasp & lift (z: 0.015 -> 0.050 m) are 100% pure MuJoCo contact friction (zero weld).
        - Once a cube is physically lifted >= 0.050 m off the floor with bilateral finger contact
          while s1 <= 1650, engage the built-in carry constraint so discrete-timestep numerical
          centrifugal creep during DOOR_PAN & 360-deg chassis spins cannot artificially fling it.
        - The instant s1 opens (>= 1750 applied or >= 1800 target), release immediately so the
          cube drops under pure gravity & floor contact (catching both real placements and bugs!).
        """
        sim_colors = ('yellow', 'blue', 'red')
        for ch in self.channels.values():
            robot = self.world.robot(ch.sim_id)
            s1_cur = float(ch.sim_applied_pwm.get(1, 2000.0))
            s1_tgt = float(ch.sim_target_pwm.get(1, 2000.0))
            if ch.locked_sim_color is not None:
                if s1_cur >= 1750.0 or s1_tgt >= 1800.0:
                    try:
                        self.world._release_grasp_constraint(robot, ch.locked_sim_color)
                    except Exception:
                        pass
                    print(f'[SIM_CARRY] {ch.rig} RELEASED {ch.locked_sim_color} (s1={s1_cur:.0f}->{s1_tgt:.0f})', flush=True)
                    ch.locked_sim_color = None
                continue
            if s1_cur <= 1650.0 and s1_tgt <= 1650.0:
                for scol in sim_colors:
                    if any(other.locked_sim_color == scol for other in self.channels.values()):
                        continue
                    bid = mujoco.mj_name2id(self.world.model, mujoco.mjtObj.mjOBJ_BODY, f'{scol}_block')
                    if bid < 0:
                        continue
                    cz = float(self.world.data.xpos[bid][2])
                    if cz < 0.050:
                        continue
                    contact = robot.finger_block_contact(scol)
                    if bool(contact.get('bilateral')):
                        try:
                            self.world._activate_grasp_constraint(robot, scol)
                            ch.locked_sim_color = scol
                            print(f'[SIM_CARRY] {ch.rig} LOCKED {scol} after pure-friction lift (z={cz:.4f}m, s1={s1_cur:.0f})', flush=True)
                            break
                        except Exception:
                            pass

    def _capture_record_frame_locked(self, sim_now: float) -> None:
        """Record qpos snapshot in <0.02 ms (zero live render lag -> keeps physics at 1.00x real-time!)."""
        if not self._rec_active:
            return
        rel_t = max(0.0, sim_now - self._rec_start_sim_t)
        held = [f'{r}:{ch.locked_sim_color}' for r, ch in self.channels.items() if ch.locked_sim_color]
        held_str = ','.join(held) if held else 'none'
        self._rec_traj.append((rel_t, self.world.data.qpos.copy(), held_str))
        self._rec_last_sim_t = sim_now

    def _finalize_recording(self) -> dict[str, Any]:
        with self.lock:
            if not self._rec_active and self._rec_mp4_path is None:
                return {'ok': False, 'error': 'not recording'}
            mp4 = self._rec_mp4_path
            fps = self._rec_fps
            max_frames = max(10, int(self._rec_max_frames))
            title = self._rec_title
            traj_raw = list(self._rec_traj)
            keep = self._rec_keep_frames
            self._rec_active = False
            self._rec_mp4_path = None
            self._rec_traj = []
        if mp4 is None or not traj_raw:
            return {'ok': False, 'error': f'no frames captured ({len(traj_raw)})'}

        # Uniformly subsample very long trajectories (e.g. 13-min 3-block runs -> <=240 frames) so
        # OSMesa offline rendering completes in <45s instead of 20+ min and never starves TCP :8765!
        subsampled = len(traj_raw) > max_frames
        if subsampled:
            idxs = np.linspace(0, len(traj_raw) - 1, max_frames, dtype=int)
            traj = [traj_raw[int(i)] for i in idxs]
            out_fps = max(8.0, float(fps))
        else:
            traj = traj_raw
            out_fps = float(fps)

        fdir = mp4.parent / f'.{mp4.stem}_frames'
        shutil.rmtree(fdir, ignore_errors=True)
        fdir.mkdir(parents=True, exist_ok=True)
        h, w, bar_h = 480, 640, 36
        title_part = f'  |  {title}' if title else ''

        # Render ONE frame per lock acquisition so TCP :8765 preflight & streams NEVER hang/timeout (#580)!
        t_ren0 = time.monotonic()
        rendered_unique = 0
        prev_qpos: np.ndarray | None = None
        prev_side: np.ndarray | None = None
        for idx, (rel_t, qpos, held_str) in enumerate(traj):
            need_render = (
                prev_qpos is None
                or prev_side is None
                or float(np.max(np.abs(qpos - prev_qpos))) >= 2.5e-3
            )
            if need_render:
                with self.lock:
                    saved_qpos = self.world.data.qpos.copy()
                    saved_qvel = self.world.data.qvel.copy()
                    try:
                        self.world.data.qpos[:] = qpos
                        mujoco.mj_forward(self.world.model, self.world.data)
                        iso_jpg = self.world.render_team_jpeg(camera='arena_iso', quality=90)
                        top_jpg = self.world.render_team_jpeg(camera='arena_top', quality=90)
                    finally:
                        self.world.data.qpos[:] = saved_qpos
                        self.world.data.qvel[:] = saved_qvel
                        mujoco.mj_forward(self.world.model, self.world.data)
                iso_dec = cv2.imdecode(np.frombuffer(iso_jpg, dtype=np.uint8), cv2.IMREAD_COLOR)
                top_dec = cv2.imdecode(np.frombuffer(top_jpg, dtype=np.uint8), cv2.IMREAD_COLOR)
                iso_bgr = cv2.resize(iso_dec, (w, h), interpolation=cv2.INTER_AREA)
                top_bgr = cv2.resize(top_dec, (w, h), interpolation=cv2.INTER_AREA)
                prev_side = np.hstack([iso_bgr, top_bgr])
                prev_qpos = qpos
                rendered_unique += 1
                time.sleep(0.005)
            canvas = np.zeros((h + bar_h, w * 2, 3), dtype=np.uint8)
            canvas[:bar_h, :] = (24, 28, 32)
            canvas[bar_h:, :] = prev_side
            hud = f'SIM t={rel_t:6.1f}s{title_part}  |  held: {held_str}  |  LEFT: 3D Iso   RIGHT: Top-Down'
            cv2.putText(canvas, hud[:138], (12, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.56, (235, 240, 245), 1, cv2.LINE_AA)
            ok, enc = cv2.imencode('.jpg', canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
            if ok:
                (fdir / f'frame_{idx:06d}.jpg').write_bytes(enc.tobytes())
        render_s = round(time.monotonic() - t_ren0, 2)

        mp4.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg_bin = shutil.which('ffmpeg') or '/usr/bin/ffmpeg'
        cmd = [
            ffmpeg_bin, '-y', '-loglevel', 'error',
            '-framerate', f'{out_fps:.3f}',
            '-i', str(fdir / 'frame_%06d.jpg'),
            '-c:v', 'libx264', '-preset', 'fast', '-crf', '20',
            '-pix_fmt', 'yuv420p', '-movflags', '+faststart',
            str(mp4),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if res.returncode != 0:
            return {'ok': False, 'error': f'ffmpeg rc={res.returncode}: {res.stderr.strip()}', 'frames': len(traj)}
        if not keep:
            shutil.rmtree(fdir, ignore_errors=True)
        return {
            'ok': True,
            'mp4': str(mp4),
            'frames': len(traj),
            'raw_captured_frames': len(traj_raw),
            'subsampled': subsampled,
            'rendered_unique': rendered_unique,
            'render_s': render_s,
            'fps': out_fps,
            'duration_s': round(len(traj) / max(0.1, out_fps), 2),
            'bytes': mp4.stat().st_size if mp4.exists() else 0,
        }

    def _render_active_cams_locked(self, *, force_all: bool = False) -> None:
        now = time.monotonic()
        rigs = list(self.channels) if force_all else list(self.active_cam_rigs)
        for rig in rigs:
            ch = self.channels[rig]
            jpg = self.world.render_jpeg(robot_id=ch.sim_id, camera='robot_cam', quality=80)
            ch.latest_jpeg = jpg
            ch.latest_frame_t = now
            ch.frame_id += 1

    def _enforce_room_wheel_bounds_locked(self) -> None:
        """Gentle doorway wheel-curb: keeps each robot chassis inside its own room while arms/cubes cross freely."""
        clamped = False
        for rig, ch in self.channels.items():
            lo, hi = SIM_ROOM_X_BOUNDS.get(rig, (-0.88, 0.88))
            robot = self.world.robot(ch.sim_id)
            qadr = int(robot.base_qadr)
            dadr = int(robot.base_dadr)
            x = float(self.world.data.qpos[qadr])
            if x < lo:
                self.world.data.qpos[qadr] = lo
                if float(self.world.data.qvel[dadr]) < 0.0:
                    self.world.data.qvel[dadr] = 0.0
                self._telemetry[rig]['room_violation_steps'] += 1
                clamped = True
            elif x > hi:
                self.world.data.qpos[qadr] = hi
                if float(self.world.data.qvel[dadr]) > 0.0:
                    self.world.data.qvel[dadr] = 0.0
                self._telemetry[rig]['room_violation_steps'] += 1
                clamped = True
        if clamped:
            mujoco.mj_forward(self.world.model, self.world.data)

    def _physics_loop(self) -> None:
        dt_mj = float(self.world.model.opt.timestep)
        with self.lock:
            self._render_active_cams_locked(force_all=True)
            sim_origin = float(self.world.data.time)
        wall_origin = time.monotonic()
        last_render = wall_origin

        while not self.stop_evt.is_set():
            now_wall = time.monotonic()
            with self.lock:
                # Track 1.00x real-time so servo slew (2000 PWM/s) and wheel pulse deadlines
                # match physical MasterPi wall-clock timing even under OSMesa CPU rendering!
                sim_now = float(self.world.data.time)
                if sim_now < sim_origin:
                    # Arena was reset -> re-anchor clocks
                    sim_origin = sim_now
                    wall_origin = now_wall
                target_sim = sim_origin + (now_wall - wall_origin)
                delta_sim = min(0.20, max(0.0, target_sim - sim_now))
                n_steps = int(round(delta_sim / dt_mj))
                for _ in range(n_steps):
                    cur_t = float(self.world.data.time)
                    for ch in self.channels.values():
                        ch.step_actuators(self.world.robot(ch.sim_id), cur_t, dt_mj)
                    self.world._physics_step_for(self.world.robot('r1'))
                    self._record_contacts_locked(dt_mj)
                if n_steps > 0:
                    self._enforce_room_wheel_bounds_locked()
                    self._update_carry_locks_locked()
                sim_after = float(self.world.data.time)
                if self._rec_active and (sim_after - self._rec_last_sim_t) >= (1.0 / max(1.0, self._rec_fps)):
                    self._capture_record_frame_locked(sim_after)
                if self.active_cam_rigs and (time.monotonic() - last_render) >= self.cam_period_s:
                    self._render_active_cams_locked(force_all=False)
                    last_render = time.monotonic()
            time.sleep(0.005)

    def _cmd_server_loop(self, rig: str, host: str) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((host, self.cmd_port))
        srv.listen(4)
        srv.settimeout(0.25)
        self._listeners.append(srv)
        ch = self.channels[rig]
        print(f'[SIM_CMD] {rig} ({ch.sim_id}) listening on {host}:{self.cmd_port}', flush=True)

        while not self.stop_evt.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.settimeout(0.5)
            buf = b''
            try:
                while not self.stop_evt.is_set():
                    try:
                        data = conn.recv(65536)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not data:
                        break
                    buf += data
                    while b'\n' in buf:
                        line, buf = buf.split(b'\n', 1)
                        if not line.strip():
                            continue
                        try:
                            msg = json.loads(line)
                        except json.JSONDecodeError as exc:
                            reply = {'status': 'rejected', 'reason': f'bad json: {exc}', 't_recv': time.monotonic()}
                        else:
                            with self.lock:
                                sim_now = float(self.world.data.time)
                                reply = ch.handle_message(msg, sim_now)
                        try:
                            conn.sendall((json.dumps(reply) + '\n').encode())
                        except OSError:
                            break
            finally:
                with self.lock:
                    ch.wheel_cmd = [0.0, 0.0, 0.0, 0.0]
                    ch.wheel_deadlines = [None, None, None, None]
                try:
                    conn.close()
                except OSError:
                    pass

    def _cam_server_loop(self, rig: str, host: str) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((host, self.cam_port))
        srv.listen(4)
        srv.settimeout(0.25)
        self._listeners.append(srv)
        ch = self.channels[rig]
        print(f'[SIM_CAM] {rig} ({ch.sim_id}) streaming on {host}:{self.cam_port}', flush=True)

        while not self.stop_evt.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.settimeout(2.0)
            with self.lock:
                self.active_cam_rigs.add(rig)
            try:
                while not self.stop_evt.is_set():
                    with self.lock:
                        jpeg = ch.latest_jpeg
                        fid = ch.frame_id
                        t_cap = ch.latest_frame_t
                    if jpeg is not None:
                        hdr = {
                            'frame_id': fid,
                            't_capture': t_cap,
                            't_send': time.monotonic(),
                            'bytes': len(jpeg),
                            'width': 640,
                            'height': 480,
                        }
                        conn.sendall(encode_cam_frame(hdr, jpeg))
                    time.sleep(self.cam_period_s)
            except OSError:
                pass
            finally:
                with self.lock:
                    self.active_cam_rigs.discard(rig)
                try:
                    conn.close()
                except OSError:
                    pass

    def _admin_server_loop(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(('127.0.0.1', self.admin_port))
        srv.listen(4)
        srv.settimeout(0.25)
        self._listeners.append(srv)
        print(f'[SIM_ADMIN] listening on 127.0.0.1:{self.admin_port}', flush=True)

        while not self.stop_evt.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(10.0)
                try:
                    raw = conn.recv(65536).decode('utf-8').strip()
                    req = json.loads(raw) if raw else {}
                    cmd = req.get('cmd', 'ping')
                    if cmd == 'ping':
                        resp = {'ok': True, 'hosts': self.rig_hosts, 'cmd_port': self.cmd_port, 'cam_port': self.cam_port}
                    elif cmd == 'state':
                        with self.lock:
                            st = get_arena_state(self.world)
                            st['held_cubes'] = {r: ch.locked_sim_color for r, ch in self.channels.items()}
                            st['recording'] = {'active': self._rec_active, 'frames': len(self._rec_traj)}
                            resp = {'ok': True, 'state': st}
                    elif cmd == 'metrics':
                        with self.lock:
                            resp = {'ok': True, **self.get_metrics_locked()}
                    elif cmd == 'reset_metrics':
                        with self.lock:
                            self._reset_telemetry_locked()
                            resp = {'ok': True, **self.get_metrics_locked()}
                    elif cmd == 'snapshot':
                        out_dir = Path(req['out_dir'])
                        out_dir.mkdir(parents=True, exist_ok=True)
                        with self.lock:
                            (out_dir / 'arena_top.jpg').write_bytes(self.world.render_team_jpeg(camera='arena_top', quality=90))
                            (out_dir / 'arena_iso.jpg').write_bytes(self.world.render_team_jpeg(camera='arena_iso', quality=88))
                            for rig, ch in self.channels.items():
                                (out_dir / f'{rig}_cam.jpg').write_bytes(
                                    self.world.render_jpeg(robot_id=ch.sim_id, camera='robot_cam', quality=85)
                                )
                            st = get_arena_state(self.world)
                            st['held_cubes'] = {r: ch.locked_sim_color for r, ch in self.channels.items()}
                        resp = {'ok': True, 'out_dir': str(out_dir), 'state': st}
                    elif cmd == 'start_record':
                        mp4_path = Path(req['mp4_path'])
                        fps = max(1.0, min(20.0, float(req.get('fps', 6.0))))
                        max_frames = max(10, int(req.get('max_frames', 240)))
                        title = str(req.get('title', ''))
                        keep_frames = bool(req.get('keep_frames', False))
                        with self.lock:
                            self._rec_mp4_path = mp4_path
                            self._rec_fps = fps
                            self._rec_max_frames = max_frames
                            self._rec_title = title
                            self._rec_keep_frames = keep_frames
                            self._rec_traj = []
                            sim_now = float(self.world.data.time)
                            self._rec_start_sim_t = sim_now
                            self._rec_last_sim_t = sim_now - (1.0 / fps)
                            self._rec_active = True
                            self._capture_record_frame_locked(sim_now)
                        print(f'[SIM_REC] Recording trajectory -> {mp4_path} @ {fps:.1f} fps (max_frames={max_frames})', flush=True)
                        resp = {'ok': True, 'mp4_path': str(mp4_path), 'fps': fps, 'max_frames': max_frames}
                    elif cmd == 'stop_record':
                        resp = self._finalize_recording()
                        print(f'[SIM_REC] Recording finished -> {resp}', flush=True)
                    elif cmd == 'reset':
                        r_spawns = dict(DEFAULT_ROBOT_SPAWNS)
                        preset_name = str(req.get('cube_preset', 'default'))
                        c_spawns = dict(CUBE_PRESETS.get(preset_name, DEFAULT_CUBE_SPAWNS))
                        c_yaws: dict[str, float] | None = None
                        rseed = req.get('randomize_seed')
                        if rseed is not None:
                            r_spawns, c_spawns, c_yaws = randomize_spawns(
                                int(rseed), base_robots=r_spawns, base_cubes=c_spawns
                            )
                        if 'robot_spawns' in req:
                            for k, v in req['robot_spawns'].items():
                                sid = RIG_TO_SIM_ID.get(k, k)
                                r_spawns[sid] = tuple(float(x) for x in v)
                        if 'cube_spawns' in req:
                            for k, v in req['cube_spawns'].items():
                                c_spawns[k] = tuple(float(x) for x in v)
                        with self.lock:
                            reset_arena_poses(
                                self.world,
                                robot_spawns=r_spawns,
                                cube_spawns=c_spawns,
                                cube_yaws=c_yaws,
                            )
                            for ch in self.channels.values():
                                ch.reset_state()
                            self._reset_telemetry_locked()
                            self._render_active_cams_locked(force_all=True)
                            st = get_arena_state(self.world)
                        resp = {'ok': True, 'preset': preset_name, 'randomize_seed': rseed, 'state': st}
                    elif cmd == 'shutdown':
                        if self._rec_active:
                            self._finalize_recording()
                        resp = {'ok': True, 'stopping': True}
                        self.stop_evt.set()
                    else:
                        resp = {'ok': False, 'error': f'unknown cmd: {cmd!r}'}
                except Exception as exc:
                    resp = {'ok': False, 'error': f'{type(exc).__name__}: {exc}'}
                try:
                    conn.sendall((json.dumps(resp) + '\n').encode())
                except OSError:
                    pass

    def serve_forever(self) -> int:
        def _sig(_signum, _frame):
            self.stop_evt.set()

        signal.signal(signal.SIGTERM, _sig)
        signal.signal(signal.SIGINT, _sig)

        self._threads.append(threading.Thread(target=self._physics_loop, name='sim-physics', daemon=True))
        self._threads.append(threading.Thread(target=self._admin_server_loop, name='sim-admin', daemon=True))
        for rig, host in self.rig_hosts.items():
            self._threads.append(threading.Thread(target=self._cmd_server_loop, args=(rig, host), daemon=True))
            self._threads.append(threading.Thread(target=self._cam_server_loop, args=(rig, host), daemon=True))

        for t in self._threads:
            t.start()
        print('[SIM_FLEET] All 3 simulated MasterPi servers READY!', flush=True)
        try:
            while not self.stop_evt.is_set():
                time.sleep(0.2)
        finally:
            self.stop_evt.set()
            for s in self._listeners:
                try:
                    s.close()
                except OSError:
                    pass
            for t in self._threads:
                t.join(timeout=2.0)
            self.world.close()
            print('[SIM_FLEET] Stopped cleanly.', flush=True)
        return 0


def admin_rpc(cmd: dict[str, Any], port: int = ADMIN_PORT_DEFAULT, timeout: float = 10.0) -> dict[str, Any]:
    s = socket.create_connection(('127.0.0.1', port), timeout=timeout)
    try:
        s.sendall((json.dumps(cmd) + '\n').encode())
        s.shutdown(socket.SHUT_WR)
        chunks = []
        while True:
            d = s.recv(65536)
            if not d:
                break
            chunks.append(d)
        return json.loads(b''.join(chunks).decode('utf-8'))
    finally:
        s.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--cmd-port', type=int, default=8765)
    ap.add_argument('--cam-port', type=int, default=8766)
    ap.add_argument('--admin-port', type=int, default=ADMIN_PORT_DEFAULT)
    ap.add_argument('--host-prefix', type=str, default='127.0.0.', help='Loopback host prefix (e.g. 127.0.10. -> .11/.12/.13)')
    ap.add_argument('--no-rig-offsets', action='store_true')
    ap.add_argument('--ping', action='store_true')
    ap.add_argument('--state', action='store_true')
    ap.add_argument('--metrics', action='store_true', help='Query wall-contact, robot-contact, room-violation & cube drop metrics')
    ap.add_argument('--reset-metrics', action='store_true', help='Reset wall/robot/room contact telemetry counters without moving robots')
    ap.add_argument('--snapshot', type=Path, default=None)
    ap.add_argument('--reset', action='store_true')
    ap.add_argument('--cube-preset', choices=sorted(CUBE_PRESETS.keys()), default='default')
    ap.add_argument('--randomize-seed', type=int, default=None, help='Deterministic seed to randomize robot/cube spawns on --reset')
    ap.add_argument('--record-start', type=Path, default=None, help='Start side-by-side H.264 mp4 recording')
    ap.add_argument('--record-fps', type=float, default=6.0, help='Sim-time recording fps (default 6.0)')
    ap.add_argument('--record-max-frames', type=int, default=240, help='Max rendered output frames (subsampled for fast <45s render)')
    ap.add_argument('--record-title', type=str, default='', help='Optional HUD title banner on recorded video')
    ap.add_argument('--record-stop', action='store_true', help='Stop recording and encode H.264 mp4 via ffmpeg')
    ap.add_argument('--stop', action='store_true')
    a = ap.parse_args()

    if a.ping:
        print(json.dumps(admin_rpc({'cmd': 'ping'}, port=a.admin_port), indent=2))
        return 0
    if a.state:
        print(json.dumps(admin_rpc({'cmd': 'state'}, port=a.admin_port), indent=2))
        return 0
    if a.metrics:
        print(json.dumps(admin_rpc({'cmd': 'metrics'}, port=a.admin_port), indent=2))
        return 0
    if a.reset_metrics:
        print(json.dumps(admin_rpc({'cmd': 'reset_metrics'}, port=a.admin_port), indent=2))
        return 0
    if a.snapshot is not None:
        print(json.dumps(admin_rpc({'cmd': 'snapshot', 'out_dir': str(a.snapshot)}, port=a.admin_port), indent=2))
        return 0
    if a.record_start is not None:
        print(json.dumps(admin_rpc({
            'cmd': 'start_record',
            'mp4_path': str(a.record_start),
            'fps': float(a.record_fps),
            'max_frames': int(a.record_max_frames),
            'title': str(a.record_title),
        }, port=a.admin_port), indent=2))
        return 0
    if a.record_stop:
        print(json.dumps(admin_rpc({'cmd': 'stop_record'}, port=a.admin_port, timeout=1800.0), indent=2))
        return 0
    if a.reset:
        req: dict[str, Any] = {'cmd': 'reset', 'cube_preset': a.cube_preset}
        if a.randomize_seed is not None:
            req['randomize_seed'] = int(a.randomize_seed)
        print(json.dumps(admin_rpc(req, port=a.admin_port), indent=2))
        return 0
    if a.stop:
        print(json.dumps(admin_rpc({'cmd': 'shutdown'}, port=a.admin_port), indent=2))
        return 0

    prefix = str(a.host_prefix)
    rig_hosts = {
        'ugrp1': f'{prefix}11',
        'ras2': f'{prefix}12',
        'ras1': f'{prefix}13',
    }
    srv = SimFleetServer(
        rig_hosts=rig_hosts,
        cmd_port=a.cmd_port,
        cam_port=a.cam_port,
        admin_port=a.admin_port,
        apply_rig_offsets=not a.no_rig_offsets,
    )
    return srv.serve_forever()


if __name__ == '__main__':
    raise SystemExit(main())
