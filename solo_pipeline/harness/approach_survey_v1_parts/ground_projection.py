"""Command-only review-v3 mount FK and native fisheye floor projection.

Adapted from ground_geometry_v4.py without rectangle fitting or half-depth.
Assumes settled commanded joints, a level base and a flat floor. No sim inputs.
"""
import json
import math
import os

import cv2
import numpy as np


K = np.array([[619.5194540517232, 0., 287.68910608896766],
              [0., 622.1654884818748, 218.69686648455726], [0., 0., 1.]])
D = np.array([-.0199819517209417, -.1707593617153504,
              -.2568318201202376, .9650933421665181])
TOOL_OFFSET = np.array([(407.5-283)*343/806/1000, 0.,
                        (831.5-765)*185/437/1000])
PITCH_OFFSET_ENV = 'UGRP_CAMERA_PITCH_OFFSET_DEG'
PITCH_TABLE_ENV = 'UGRP_CAMERA_PITCH_TABLE'
_PITCH_OFFSET_DEG = None
_PITCH_TABLE = None          # explicit override: list of (servo 3 PWM, servo 4 PWM, offset deg), or None


def parse_pitch_table(raw):
    """Validate a posture pitch table: at least 2 rows [servo3_pwm, servo4_pwm, offset_deg], all finite.

    The rows are the arm postures along the approach's descent, in order (far first). The offset of any posture is
    interpolated on that polyline (see `pitch_table_offset`)."""
    if not isinstance(raw, (list, tuple)) or len(raw) < 2:
        raise ValueError('camera pitch table needs at least 2 rows [servo3_pwm, servo4_pwm, offset_deg]')
    rows = []
    for row in raw:
        if not isinstance(row, (list, tuple)) or len(row) != 3:
            raise ValueError('camera pitch table rows are [servo3_pwm, servo4_pwm, offset_deg]')
        vals = []
        for v in row:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError('camera pitch table values must be finite numbers')
            vals.append(float(v))
        rows.append(tuple(vals))
    return rows


def set_camera_pitch_table(table) -> None:
    """Explicitly set (or clear with None) the posture pitch table. A set table overrides the scalar offset."""
    global _PITCH_TABLE
    _PITCH_TABLE = None if table is None else parse_pitch_table(table)


def _active_pitch_table():
    if _PITCH_TABLE is not None:
        return _PITCH_TABLE
    raw = os.environ.get(PITCH_TABLE_ENV)
    if not raw:
        return None
    return parse_pitch_table(json.loads(raw))


def pitch_table_offset(table, p3, p4) -> float:
    """Offset (deg) at servo-3/servo-4 PWM (p3, p4): the closest point of the table polyline in (p3, p4) space, linear
    between its two rows, clamped at the ends. The postures the approach uses all lie on that polyline (its tilt
    schedule), so one number per row is enough; a posture off the line takes the value of its nearest point."""
    q = (float(p3), float(p4))
    best = None
    for (a3, a4, ao), (b3, b4, bo) in zip(table, table[1:]):
        dx, dy = b3 - a3, b4 - a4
        den = dx * dx + dy * dy
        t = 0.0 if den == 0 else max(0.0, min(1.0, ((q[0] - a3) * dx + (q[1] - a4) * dy) / den))
        d2 = (q[0] - (a3 + t * dx)) ** 2 + (q[1] - (a4 + t * dy)) ** 2
        if best is None or d2 < best[0]:
            best = (d2, ao + t * (bo - ao))
    return best[1]


def camera_pitch_offset_deg(posture=None) -> float:
    """Camera pitch offset in degrees (+ = actual camera pitched steeper downward than the model).

    With a posture table set (opt-in) the offset depends on the arm posture (servo 3, servo 4); otherwise it is the
    single opt-in number, 0.0 when unset, so the simulator and existing callers remain unchanged.
    """
    if posture is not None:
        table = _active_pitch_table()
        if table is not None:
            return pitch_table_offset(table, posture[3], posture[4])
    if _PITCH_OFFSET_DEG is not None:
        return _PITCH_OFFSET_DEG
    raw = os.environ.get(PITCH_OFFSET_ENV)
    if not raw:
        return 0.0
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError(f'{PITCH_OFFSET_ENV} must be finite, got {raw!r}')
    return val


def set_camera_pitch_offset_deg(offset_deg: float | None) -> float:
    """Explicitly set (or clear with None) the module-level camera pitch offset in degrees."""
    global _PITCH_OFFSET_DEG
    if offset_deg is None:
        _PITCH_OFFSET_DEG = None
        return camera_pitch_offset_deg()
    if isinstance(offset_deg, bool) or not isinstance(offset_deg, (int, float)) or not math.isfinite(offset_deg):
        raise ValueError(f'camera pitch offset must be a finite number, got {offset_deg!r}')
    _PITCH_OFFSET_DEG = float(offset_deg)
    return _PITCH_OFFSET_DEG


def camera_extrinsics(posture):
    """Return origin and ROW axes right/down/forward in the base floor frame."""
    try:
        p = np.array([posture[i] for i in (6, 5, 4, 3)], dtype=float)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError('posture requires PWM keys 3,4,5,6') from exc
    if p.shape != (4,) or not np.isfinite(p).all():
        raise ValueError('posture commands must be finite scalars')
    p = np.clip(p, 500, 2500)
    yaw, shoulder, elbow, wrist = np.clip(
        [(p[0]-1500)*math.pi/2000, math.pi/2-(p[1]-1589)*math.pi/2000,
         -(p[2]-1553)*math.pi/2000, (p[3]-1554)*math.pi/2000],
        [-1.75, -.15, -1.80, -1.80], [1.75, 2.80, 1.80, 1.80])
    c, s = math.cos(yaw), math.sin(yaw)
    beta = shoulder + elbow + wrist
    cb, sb = math.cos(beta), math.sin(beta)
    ex, ey, ez = np.array([c*cb, s*cb, sb]), np.array([-s, c, 0.]), np.array([-c*sb, -s*sb, cb])
    r = .065*math.cos(shoulder) + .062*math.cos(shoulder+elbow)
    origin = np.array([.0482+c*r, s*r,
                       .1277+.065*math.sin(shoulder)+.062*math.sin(shoulder+elbow)])
    origin = origin + TOOL_OFFSET[0]*ex + TOOL_OFFSET[2]*ez
    a = math.radians(10.0 - camera_pitch_offset_deg(posture))
    return origin, np.array([-ey, math.sin(a)*ex-math.cos(a)*ez,
                              math.cos(a)*ex+math.sin(a)*ez])


def pixel_rays(pixels, posture):
    """Invalid pixels/inversions return NaN rays, never plausible defaults."""
    uv = np.asarray(pixels, dtype=float).reshape(-1, 2)
    origin, axes = camera_extrinsics(posture)
    rays = np.full((len(uv), 3), np.nan)
    inside = (np.isfinite(uv).all(axis=1) & (uv[:, 0] >= 0) & (uv[:, 0] <= 639)
              & (uv[:, 1] >= 0) & (uv[:, 1] <= 479))
    ids = np.flatnonzero(inside)
    if len(ids):
        try:
            xy = cv2.fisheye.undistortPoints(uv[ids, None, :], K, D).reshape(-1, 2)
            back = cv2.fisheye.distortPoints(xy[:, None, :], K, D).reshape(-1, 2)
        except cv2.error:
            return origin, rays
        valid = np.isfinite(xy).all(axis=1) & (np.linalg.norm(back-uv[ids], axis=1) < 1e-5)
        good = np.column_stack((xy[valid], np.ones(int(valid.sum())))) @ axes
        rays[ids[valid]] = good / np.linalg.norm(good, axis=1)[:, None]
    return origin, rays


def project_pixels(pixels, posture):
    origin, rays = pixel_rays(pixels, posture)
    hits = np.full((len(rays), 2), np.nan)
    valid = np.isfinite(rays).all(axis=1) & (rays[:, 2] < -1e-6) & (origin[2] > 0)
    hits[valid] = origin[:2] - origin[2]*rays[valid, :2]/rays[valid, 2, None]
    return hits


def blob_body_bearing(blob, posture):
    """Camera-origin centroid ray azimuth expressed in body-oriented axes.

    Rotation is accounted for, but camera translation is NOT: without depth,
    this is not an exact base-origin point bearing. Bearing-only updates use
    that approximation at the retained predicted range; contact projection
    separately includes the full camera origin and supplies metric position.
    """
    _origin, rays = pixel_rays([[blob['cx'], blob['cy']]], posture)
    ray = rays[0]
    if not np.isfinite(ray).all() or math.hypot(*ray[:2]) <= 1e-6:
        return None
    return math.atan2(ray[1], ray[0])


def measure_contact(blob, posture):
    """Midpoint of endpoint medians of the projected lower envelope.

    Endpoint groups are exactly the first and last three occupied columns.
    Reject the entire measurement if any contour ray is invalid. This is a
    visible ground contact proxy, NOT a reconstructed box center.
    """
    uv = np.asarray(blob.get('bottom_pixels', []), dtype=float)
    if uv.ndim != 2 or uv.shape[1] != 2 or len(uv) < 6 or blob.get('clipped', False):
        return None
    if np.any((uv[:, 0] <= 1) | (uv[:, 0] >= 638) | (uv[:, 1] <= 1) | (uv[:, 1] >= 478)):
        return None
    hits = project_pixels(uv, posture)
    if not np.isfinite(hits).all():
        return None
    hits = hits[np.argsort(uv[:, 0], kind='stable')]
    n = 3
    contact = (np.median(hits[:n], axis=0) + np.median(hits[-n:], axis=0)) / 2.
    return float(contact[0]), float(contact[1])
