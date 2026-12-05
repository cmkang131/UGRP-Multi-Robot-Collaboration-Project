"""Synthetic robot + cube + camera for dry-running scripts/real_camera_pulse_bench.py without hardware.

The rig is a test oracle, not a model of the real robot: its pulse response (gain, dead time, leaks) is made
up to be roughly T03-like so that a bench run produces drift, resets and nonzero cross-axis motion. The true
rigid motion of every pulse is recorded in ``Rig.truth`` so the bench's measurement chain (JPEG, fisheye
projection, red-blob mask, lower envelope, rigid solve) can be checked against ground truth.

It renders the 30 mm cube through the same ground-projection model the bench inverts
(solo_pipeline/harness/approach_survey_v1_parts/ground_projection.py) with the pitch offset already set
by the caller, so it checks the bookkeeping, not the camera calibration itself.
"""
from __future__ import annotations

import dataclasses
import math

import numpy as np

from .boards import FakeBoard
from .calibration import SIM_WHEELS

CUBE_M = 0.030
OVERSAMPLE = 4
# Cube front-edge midpoint at the home pose, from the T03 bench with the +8 deg pitch correction (contact 0.2606, 0.0248).
HOME_CONTACT = (0.2606, 0.0248)


@dataclasses.dataclass(frozen=True)
class RigParams:
    tau_s: float = 0.023           # wheel dead time (FA-7 two-point fit)
    k_forward: float = 5.68        # mm per (board speed * s) -> 15.3 mm at speed 35, 0.10 s
    k_strafe: float = 5.0
    k_rotate: float = 0.0445       # rad per (board speed * s) -> 0.137 rad at speed 40, 0.10 s
    forward_to_lateral: float = -0.10
    forward_to_yaw_per_mm: float = -0.0005
    strafe_to_forward: float = 0.30
    strafe_to_yaw_per_mm: float = 0.006
    rotate_to_forward_mm_per_rad: float = 30.0
    pace_s: float = 0.005          # I2CBoard motor_gap_s
    floor_bgr: tuple = (200, 200, 200)  # white desk; a brown floor (60, 110, 160) has V below a brightness-edge mask
    cube_bgr: tuple = (0, 0, 200)


class FakeClock:
    """Every now() advances a little so busy-wait loops end; sleep(s) advances s."""

    def __init__(self, tick: float = 0.0005):
        self.t = 100.0
        self.tick = tick

    def now(self):
        self.t += self.tick
        return self.t

    def sleep(self, s):
        self.t += s


class Rig:
    def __init__(self, calibration, gp, pitch_offset_deg: float, params: RigParams, seed: int, noise_px: float,
                 posture=None, cube_home=None):
        import cv2
        gp.set_camera_pitch_offset_deg(pitch_offset_deg)  # the module instance the bench measures with
        self.cv2, self.gp = cv2, gp
        self.params = params
        self.rng = np.random.default_rng(seed)
        self.noise_px = noise_px
        self.clock = FakeClock()
        self.pose = np.zeros(3)  # robot x, y, yaw in the world
        front, lateral = HOME_CONTACT if cube_home is None else cube_home  # front face distance and left offset, m
        self.cube_world = np.array([front + CUBE_M / 2, lateral])
        self.cube_yaw = 0.0  # world yaw of the cube; 0 = a face looks straight at the robot
        self.truth = []
        self.pulses = 0
        self._motor = {cal.motor: (i, cal.sign) for i, cal in enumerate(calibration.wheels[n] for n in SIM_WHEELS)}
        self._on = {}
        self._acc = np.zeros(4)
        rig = self

        class Board(FakeBoard):
            def write_motor(self, motor, speed):
                super().write_motor(motor, speed)
                rig.clock.sleep(rig.params.pace_s)
                rig._motor_write(motor, speed)

        self.board = Board(clock=self.clock.now)
        self.camera = self
        self.posture = dict({1: 2000, 3: 500, 4: 2320, 5: 1320, 6: 1500} if posture is None else posture)

    # -- physics oracle ------------------------------------------------------------------------
    def _motor_write(self, motor, speed):
        index, sign = self._motor[motor]
        now = self.clock.t
        if speed:
            self._on[motor] = (now, speed * sign)
        elif motor in self._on:
            t0, sim_speed = self._on.pop(motor)
            self._acc[index] += sim_speed * max(0.0, now - t0 - self.params.tau_s)
            if not self._on:
                self._apply_pulse(self._acc.copy())
                self._acc[:] = 0.0

    def _apply_pulse(self, acc):
        p = self.params
        m = [float(np.dot(pattern, acc)) / 4.0 for pattern in
             ((1, 1, 1, 1), (-1, 1, 1, -1), (-1, 1, -1, 1))]
        fwd = p.k_forward * m[0] + p.strafe_to_forward * p.k_strafe * m[1]
        lat = p.k_strafe * m[1] + p.forward_to_lateral * p.k_forward * m[0]
        yaw = p.k_rotate * m[2] + p.forward_to_yaw_per_mm * p.k_forward * m[0] + p.strafe_to_yaw_per_mm * p.k_strafe * m[1]
        fwd += p.rotate_to_forward_mm_per_rad * p.k_rotate * m[2]
        t = np.array([fwd, lat]) / 1000.0
        c, s = math.cos(self.pose[2]), math.sin(self.pose[2])
        self.pose[:2] += np.array([[c, -s], [s, c]]) @ t
        self.pose[2] += yaw
        self.truth.append({'rx_mm': fwd, 'ry_mm': lat, 'ryaw_rad': yaw})
        self.pulses += 1

    def voltage(self):
        return int(7500 - 0.4 * self.pulses)

    def reset_to_home(self):
        """What the user does at a reset: put the robot back, about 1 mm and 0.3 deg off."""
        self.pose = np.array([*self.rng.normal(0, 0.001, 2), self.rng.normal(0, 0.005)])
        return ''

    # -- camera --------------------------------------------------------------------------------
    def _corners_in_robot_frame(self):
        half = CUBE_M / 2
        cy, sy_ = math.cos(self.cube_yaw), math.sin(self.cube_yaw)
        pts = []
        for sx in (-1, 1):
            for sy in (-1, 1):
                ox, oy = half * (cy * sx - sy_ * sy), half * (sy_ * sx + cy * sy)  # corner offset, cube turned by cube_yaw
                for z in (0.0, CUBE_M):
                    pts.append((self.cube_world[0] + ox, self.cube_world[1] + oy, z))
        c, s = math.cos(self.pose[2]), math.sin(self.pose[2])
        out = []
        for x, y, z in pts:
            dx, dy = x - self.pose[0], y - self.pose[1]
            out.append((c * dx + s * dy, -s * dx + c * dy, z))
        return np.array(out)

    def _cube_edge_points(self, samples: int = 24):
        """Points along the 12 cube edges in the robot frame. A fisheye bends straight edges, so the hull is built
        from dense samples, not from the 8 corners."""
        corners = self._corners_in_robot_frame()
        # corner order from _corners_in_robot_frame: (sx, sy, z) with z fastest -> index = 4*sx_i + 2*sy_i + z_i
        edges = [(a, b) for a in range(8) for b in range(a + 1, 8) if bin(a ^ b).count('1') == 1]
        t = np.linspace(0.0, 1.0, samples)[:, None]
        return np.vstack([corners[a] * (1 - t) + corners[b] * t for a, b in edges])

    def grab(self, timeout_s: float = 2.0):
        cv2, gp = self.cv2, self.gp
        origin, axes = gp.camera_extrinsics(self.posture)
        cam = (axes @ (self._cube_edge_points() - origin).T).T  # right, down, forward
        xy = (cam[:, :2] / cam[:, 2:3]).reshape(-1, 1, 2).astype(np.float64)
        px = cv2.fisheye.distortPoints(xy, gp.K, gp.D).reshape(-1, 2)
        if self.noise_px:
            px = px + self.rng.normal(0.0, self.noise_px, 2)  # one common jitter per frame (camera shake), not edge noise
        # exact pixel coverage: fill 4x oversampled, box-average down (pixel i covers [i - 0.5, i + 0.5])
        big = np.zeros((480 * OVERSAMPLE, 640 * OVERSAMPLE), np.uint8)
        hull = cv2.convexHull(np.round(((px + 0.5) * OVERSAMPLE - 0.5) * 16).astype(np.int32))
        cv2.fillConvexPoly(big, hull, 255, shift=4)
        cover = cv2.resize(big, (640, 480), interpolation=cv2.INTER_AREA).astype(np.float32)[:, :, None] / 255.0
        img = (np.array(self.params.floor_bgr, np.float32) * (1 - cover) + np.array(self.params.cube_bgr, np.float32) * cover).astype(np.uint8)
        # quality 70 = real_robot.camera.OpenCVSource default
        ok, jpg = cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 70])
        self.clock.sleep(1 / 30)
        return self.clock.t, jpg.tobytes(), 640, 480


def make_rig(calibration, gp, pitch_offset_deg: float = 8.0, params: RigParams = RigParams(), seed: int = 0,
             noise_px: float = 0.0, posture=None, cube_home=None) -> Rig:
    """``posture``: arm PWM dict the camera is mounted on (default ugrp1's bench posture); ``cube_home``: (front face
    distance, left offset) in metres of the cube's start position (default ugrp1's T03 spot)."""
    return Rig(calibration, gp, pitch_offset_deg, params, seed, noise_px, posture, cube_home)
