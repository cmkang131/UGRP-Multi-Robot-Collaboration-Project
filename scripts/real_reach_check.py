#!/usr/bin/env python3
"""Zero-wheel static arm reach and pinch check for a real MasterPi robot.

Moves ONLY the arm servos slowly through a calibration profile (`configs/real_robot/<robot>.json`)
while keeping all four wheels stopped (`0`), saving camera snapshots so teammates can verify
T04 servo offsets (`servos.{3,4,5}.offset_pwm`) before running a closed-loop ACT pick.

Examples:
  # Check battery and verify static pinch reach with ACT's nominal grasp pose (1290, 2065, 2495)
  python3 scripts/real_reach_check.py --host <pi-host> --calibration configs/real_robot/ras1.json \\
      --mode pinch --out runs/ras1-reach-check

  # Sweep candidate elbow/wrist PWM poses open-gripper (never closes jaws)
  python3 scripts/real_reach_check.py --host <pi-host> --calibration configs/real_robot/ras1.json \\
      --mode sweep --out runs/ras1-reach-sweep
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from real_robot.calibration import load as load_calibration

FAR_PWM = {1: 2000, 3: 740, 4: 2320, 5: 1320, 6: 1500}
NEAR_PWM = {1: 2000, 3: 500, 4: 2500, 5: 1320, 6: 1500}
HOVER_OPEN_PWM = {1: 2000, 3: 900, 4: 2000, 5: 1900, 6: 1500}
LIFT_CLOSED_PWM = {1: 1500, 3: 850, 4: 1950, 5: 2050, 6: 1500}
ACT_NOMINAL_GRASP_SIM = (1290, 2065, 2495)  # (s3, s4, s5) sim PWM at pinch
DEFAULT_SWEEP_DELTAS = (
    ('off_0_0', 0, 0),
    ('off_0_m100', 0, -100),
    ('off_0_m180', 0, -180),
    ('off_m80_m180', -80, -180),
)


def apply_servo_calibration(sim_pwm: dict[int, int], cal) -> dict[str, int]:
    """Map simulator PWM dict {1,3,4,5,6} through Calibration.servo_pwm (or identity when cal is None)."""
    out: dict[str, int] = {}
    for sid, val in sim_pwm.items():
        if cal is not None:
            mapped, _clamped = cal.servo_pwm(int(sid), int(val))
        else:
            mapped = max(500, min(2500, int(val)))
        out[str(sid)] = int(mapped)
    return out


def build_pinch_sequence(s3: int, s4: int, s5: int, cal=None) -> list[tuple[str, dict[str, int], float]]:
    """Return ordered (label, physical_pwm, duration_s) poses for a safe static pinch-and-lift test."""
    grasp_open = {1: 2000, 3: s3, 4: s4, 5: s5, 6: 1500}
    grasp_closed = {1: 1500, 3: s3, 4: s4, 5: s5, 6: 1500}
    return [
        ('hover_open', apply_servo_calibration(HOVER_OPEN_PWM, cal), 1.0),
        ('before_close', apply_servo_calibration(grasp_open, cal), 1.2),
        ('closed', apply_servo_calibration(grasp_closed, cal), 0.6),
        ('lifted', apply_servo_calibration(LIFT_CLOSED_PWM, cal), 1.2),
        ('setdown_closed', apply_servo_calibration(grasp_closed, cal), 1.2),
        ('setdown_open', apply_servo_calibration(grasp_open, cal), 0.6),
        ('return_hover', apply_servo_calibration(HOVER_OPEN_PWM, cal), 1.0),
        ('after_putdown_near', apply_servo_calibration(NEAR_PWM, cal), 1.0),
    ]


def build_sweep_sequence(s3: int, s4: int, s5: int, cal=None) -> list[tuple[str, dict[str, int], float]]:
    """Return ordered (label, physical_pwm, duration_s) open-gripper sweep poses."""
    seq = [('hover_open', apply_servo_calibration(HOVER_OPEN_PWM, cal), 1.2)]
    for name, d3, d4 in DEFAULT_SWEEP_DELTAS:
        pose = {
            1: 2000,
            3: max(500, min(2500, s3 + d3)),
            4: max(500, min(2500, s4 + d4)),
            5: max(500, min(2500, s5)),
            6: 1500,
        }
        seq.append((name, apply_servo_calibration(pose, cal), 1.2))
    seq.append(('return_hover', apply_servo_calibration(HOVER_OPEN_PWM, cal), 1.2))
    seq.append(('after_sweep_near', apply_servo_calibration(NEAR_PWM, cal), 1.2))
    return seq


def _grab_fresh(cam, timeout_s: float = 3.0) -> bytes:
    cur = cam.newest()
    cur_id = cur[0]['frame_id'] if cur is not None else -1
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        item = cam.newest()
        if item is not None and item[0]['frame_id'] > cur_id + 2:
            return item[1]
        time.sleep(0.04)
    raise RuntimeError('camera timeout waiting for fresh frame')


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--host', help='Raspberry Pi hostname or IP (required unless --dry-run)')
    ap.add_argument('--cmd-port', type=int, default=8765)
    ap.add_argument('--cam-port', type=int, default=8766)
    ap.add_argument('--calibration', type=Path, help='robot calibration JSON (e.g. configs/real_robot/ras1.json)')
    ap.add_argument('--mode', choices=('pinch', 'sweep'), default='pinch')
    ap.add_argument('--s3', type=int, default=ACT_NOMINAL_GRASP_SIM[0], help='sim wrist PWM (default 1290)')
    ap.add_argument('--s4', type=int, default=ACT_NOMINAL_GRASP_SIM[1], help='sim elbow PWM (default 2065)')
    ap.add_argument('--s5', type=int, default=ACT_NOMINAL_GRASP_SIM[2], help='sim shoulder PWM (default 2495)')
    ap.add_argument('--out', type=Path, default=Path('runs/reach-check'))
    ap.add_argument('--min-battery-v', type=float, default=6.9, help='abort before moving if battery is below this V')
    ap.add_argument('--dry-run', action='store_true', help='print calibrated PWM sequence and exit without connecting')
    args = ap.parse_args(argv)

    cal = load_calibration(args.calibration) if args.calibration is not None else None
    seq = (build_pinch_sequence(args.s3, args.s4, args.s5, cal) if args.mode == 'pinch'
           else build_sweep_sequence(args.s3, args.s4, args.s5, cal))

    if args.dry_run:
        print(json.dumps({
            'dry_run': True,
            'mode': args.mode,
            'robot_id': None if cal is None else cal.robot_id,
            'poses': [{'label': lbl, 'pwm': pwm, 'duration_s': dur} for lbl, pwm, dur in seq],
        }, indent=2))
        return 0

    if not args.host:
        ap.error('--host is required unless --dry-run is set')

    from real_robot.camera import CameraLink
    from real_robot.server import RobotLink

    args.out.mkdir(parents=True, exist_ok=True)
    robot = RobotLink(args.host, args.cmd_port, 3.0)
    cam = CameraLink(args.host, args.cam_port, 3.0)
    try:
        st = robot.ping()
        mv = st.get('battery_mv')
        if mv is not None and (mv / 1000.0) < args.min_battery_v:
            raise RuntimeError(f'battery too low ({mv / 1000.0:.2f} V < {args.min_battery_v:.2f} V)')
        print(f'Connected to {args.host} | battery={mv} mV | mode={args.mode}', flush=True)
        for label, pwm, dur in seq:
            print(f'-> {label}: {pwm} ({dur:.1f}s)', flush=True)
            rep = robot.init_servos(pwm, duration_s=dur)
            if rep.get('status') != 'initialized':
                raise RuntimeError(f'init_servos failed on {label}: {rep}')
            time.sleep(dur + 0.3)
            jpg = _grab_fresh(cam)
            out_jpg = args.out / f'{args.mode}_{label}.jpg'
            out_jpg.write_bytes(jpg)
            print(f'   saved {out_jpg}', flush=True)
        return 0
    finally:
        try:
            robot.stop('real_reach_check end')
        finally:
            robot.close()
            cam.close()


if __name__ == '__main__':
    raise SystemExit(main())
