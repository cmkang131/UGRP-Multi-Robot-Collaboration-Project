"""Calibrated deterministic red-cube grasp with left-first search and pan-hold verification.

CLI-parameterized (no hardcoded hosts or user paths). Runs against a live
`scripts/masterpi_robot_server.py` instance with `servos.4.offset_pwm = -100`
active in the calibration JSON (logical s4=2500 -> safe physical s4=2400).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np


def detect_warped(adapter, jpeg_bytes: bytes):
    warped = adapter.transform_frame(jpeg_bytes)
    im = cv2.imdecode(np.frombuffer(warped, np.uint8), cv2.IMREAD_COLOR)
    hsv = cv2.cvtColor(im, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    hue = (h <= 7) | (h >= 165)
    m = (hue & (((s > 100) & (v > 100)) | ((v >= 235) & (s >= 35)))).astype(np.uint8)
    n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
    best = None
    for i in range(1, n):
        area = int(st[i, cv2.CC_STAT_AREA])
        if area >= 200 and (best is None or area > best[0]):
            x = int(st[i, cv2.CC_STAT_LEFT])
            y = int(st[i, cv2.CC_STAT_TOP])
            w = int(st[i, cv2.CC_STAT_WIDTH])
            bh = int(st[i, cv2.CC_STAT_HEIGHT])
            best = (area, float(x + w / 2.0), float(y + bh / 2.0))
    return best, warped


class RobotSession:
    def __init__(self, host: str, cmd_port: int, cam_port: int, init_pwm: dict[str, int], do_init: bool, out_dir: Path):
        from real_robot.camera import CameraLink
        from real_robot.server import RobotLink

        self.out_dir = out_dir
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.link = RobotLink(host, cmd_port)
        self.link.seq = int(time.time() * 100) % 1_000_000_000
        self.cam = CameraLink(host, cam_port)
        self.pwm = {str(k): int(v) for k, v in init_pwm.items()}
        if do_init:
            r = self.link.init_servos(self.pwm, 2.0)
            print('init', r, flush=True)
            time.sleep(2.3)

    def _row(self, wheels=(0.0, 0.0, 0.0, 0.0), dur=0.0):
        return {
            't': time.monotonic(),
            'wheels': list(wheels),
            'duration_s': [dur if w else 0.0 for w in wheels],
            'pwm': dict(self.pwm),
        }

    def smooth_to(self, target: dict, max_step=160, pause=0.25):
        target = {str(k): int(v) for k, v in target.items()}
        while True:
            done = True
            for k, v in target.items():
                d = v - self.pwm[k]
                if d:
                    done = False
                    self.pwm[k] += max(-max_step, min(max_step, d))
            if done:
                break
            res = self.link.send(self._row())
            assert res['status'] == 'applied', res
            time.sleep(pause)
        time.sleep(0.35)

    def pulse(self, kind: str, n=1, speed=0.35, dur=0.08, gap=0.25):
        s = speed
        w = {
            'fwd': (s, s, s, s),
            'back': (-s, -s, -s, -s),
            'rot_r': (s, -s, s, -s),
            'rot_l': (-s, s, -s, s),
            'str_r': (s, -s, -s, s),
            'str_l': (-s, s, s, -s),
        }[kind]
        assert dur <= 0.10 and 0.33 <= speed <= 0.40
        for _ in range(n):
            res = self.link.send(self._row(w, dur))
            assert res['status'] == 'applied', res
            time.sleep(dur + gap)
        self.link.stop('pulse end')

    def frame(self, name: str | None = None, wait=0.50) -> bytes:
        time.sleep(wait)
        t0 = time.monotonic()
        while True:
            f = self.cam.newest()
            if f and f[0]['t_arrival_laptop'] > t0:
                break
            time.sleep(0.05)
        if name:
            (self.out_dir / name).write_bytes(f[1])
        return f[1]

    def close(self):
        try:
            print('stop', self.link.stop('script end'), flush=True)
        finally:
            self.link.close()
            self.cam.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--host', required=True, help='Robot server host/IP')
    ap.add_argument('--cmd-port', type=int, default=8765)
    ap.add_argument('--cam-port', type=int, default=8766)
    ap.add_argument('--calibration', required=True, help='Path to ras1_green_20261223.json')
    ap.add_argument('--repo-root', default=str(Path(__file__).resolve().parents[2]))
    ap.add_argument('--out-dir', default='runs/grasp_det')
    ap.add_argument('--init-pwm', default='{"1":2000,"3":500,"4":2500,"5":1320,"6":1500}')
    ap.add_argument('--do-init', action='store_true')
    ap.add_argument('--cx', type=float, default=304.0)
    ap.add_argument('--cy', type=float, default=386.0)
    ap.add_argument('--tol-x', type=float, default=5.0)
    ap.add_argument('--tol-y', type=float, default=6.0)
    ap.add_argument('--max-steps', type=int, default=40)
    ap.add_argument('--s6', type=int, default=1500)
    ap.add_argument('--s3-touch', type=int, default=1235)
    ap.add_argument('--s4-touch', type=int, default=2030)
    ap.add_argument('--s5-touch', type=int, default=2500)
    ap.add_argument('--s1-close', type=int, default=1480)
    ap.add_argument('--skip-align', action='store_true')
    args = ap.parse_args()

    sys.path.insert(0, str(Path(args.repo_root).resolve()))
    from real_robot.adapter import Sim2RealAdapter

    adapter = Sim2RealAdapter.from_file(args.calibration)
    r = RobotSession(args.host, args.cmd_port, args.cam_port, json.loads(args.init_pwm), args.do_init, Path(args.out_dir))

    try:
        near = {'1': 2000, '3': 500, '4': 2500, '5': 1320, '6': 1500}
        r.smooth_to(near, max_step=160, pause=0.25)

        if not args.skip_align:
            b0, _ = detect_warped(adapter, r.frame(wait=0.55))
            if b0 is None:
                found_pan = None
                for pan in (1750, 2000, 2250, 1250, 1000):
                    r.smooth_to({'6': pan}, max_step=200, pause=0.25)
                    bp, _ = detect_warped(adapter, r.frame(wait=0.50))
                    print(f'[FB_SEARCH] pan={pan} blob={bp}', flush=True)
                    if bp is not None:
                        found_pan = pan
                        break
                r.smooth_to({'6': 1500}, max_step=200, pause=0.25)
                if found_pan is not None:
                    rot_kind = 'rot_l' if found_pan > 1500 else 'rot_r'
                    for burst in range(12):
                        br, _ = detect_warped(adapter, r.frame(wait=0.45))
                        print(f'[FB_ROT] burst={burst} kind={rot_kind} blob={br}', flush=True)
                        if br is not None:
                            break
                        r.pulse(rot_kind, n=2, speed=0.36, dur=0.09, gap=0.22)
                else:
                    r.frame('search_not_found.jpg', wait=0.4)
                    raise RuntimeError('cube not found in pan scan')

            for step in range(args.max_steps):
                b, warped = detect_warped(adapter, r.frame(wait=0.50))
                print(f'[FB_ALIGN] step={step} blob={b}', flush=True)
                if b is None:
                    r.pulse('back', n=1, speed=0.35, dur=0.07, gap=0.25)
                    continue
                _, cx, cy = b
                dx, dy = cx - args.cx, cy - args.cy
                if abs(dx) <= args.tol_x and abs(dy) <= args.tol_y:
                    print('[FB_ALIGN] LOCKED!', flush=True)
                    break
                if abs(dx) > 120.0:
                    r.pulse('rot_l' if dx < 0 else 'rot_r', n=1, speed=0.35, dur=0.07, gap=0.25)
                elif abs(dy) > args.tol_y:
                    kind = 'back' if dy > 0 else 'fwd'
                    dur = 0.08 if abs(dy) > 28 else (0.05 if abs(dy) > 14 else 0.04)
                    r.pulse(kind, n=1, speed=0.35, dur=dur, gap=0.25)
                elif abs(dx) > args.tol_x:
                    kind = 'str_r' if dx > 0 else 'str_l'
                    dur = 0.08 if abs(dx) > 24 else (0.05 if abs(dx) > 12 else 0.04)
                    r.pulse(kind, n=1, speed=0.35, dur=dur, gap=0.25)

            b, warped = detect_warped(adapter, r.frame(wait=0.55))
            (r.out_dir / 'golden_fb.jpg').write_bytes(warped)
            print(f'[FB_GOLDEN] blob={b}', flush=True)

        # Calibrated p6-derived descent, pinch, smooth lift, and zero-open pan hold check.
        pre = {'1': 2000, '3': 740, '4': 1820, '5': 2260, '6': args.s6}
        touch = {'1': 2000, '3': args.s3_touch, '4': args.s4_touch, '5': args.s5_touch, '6': args.s6}
        pinch = {'1': args.s1_close, '3': args.s3_touch, '4': args.s4_touch, '5': args.s5_touch, '6': args.s6}
        mid_lift = {'1': args.s1_close, '3': 850, '4': 2020, '5': 2180, '6': 1500}
        verify_closed = {'1': args.s1_close, '3': 650, '4': 2100, '5': 1950, '6': 1500}

        r.smooth_to(pre, max_step=140, pause=0.25)
        r.smooth_to(touch, max_step=140, pause=0.25)
        time.sleep(0.45)
        r.frame('fb_straddle.jpg', wait=0.4)
        r.smooth_to(pinch, max_step=140, pause=0.25)
        time.sleep(0.50)
        r.frame('fb_pinch.jpg', wait=0.4)
        r.smooth_to(mid_lift, max_step=140, pause=0.28)
        r.smooth_to(verify_closed, max_step=140, pause=0.28)
        time.sleep(0.60)
        r.frame('verify_pick_closed.jpg', wait=0.5)
        r.smooth_to({'6': 1250}, max_step=150, pause=0.30)
        r.frame('verify_pan_1250.jpg', wait=0.5)
        r.smooth_to({'6': 1500}, max_step=150, pause=0.30)
        r.frame('verify_pan_1500.jpg', wait=0.5)
        print(f'[VERIFY_PWM_LOGICAL] {json.dumps(r.pwm)}', flush=True)
    finally:
        r.close()


if __name__ == '__main__':
    main()
