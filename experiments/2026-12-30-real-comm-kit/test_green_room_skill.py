"""Offline unit and safety tests for green_room_skill.py."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

KIT_DIR = Path(__file__).resolve().parent
MARKERS_DIR = KIT_DIR / 'markers'
SCRIPT_PATH = KIT_DIR / 'green_room_skill.py'

if str(KIT_DIR) not in sys.path:
    sys.path.insert(0, str(KIT_DIR))

import green_room_skill as grs


# ---- Helpers for mocked live sessions ---------------------------------------------------------

def _make_red_cube_jpeg(cx: int = 304, cy: int = 386, size: int = 80, width: int = 640, height: int = 480) -> bytes:
    """Synthesize a clean BGR JPEG containing a bright red square centered at (cx, cy)."""
    img = np.full((height, width, 3), (40, 140, 40), dtype=np.uint8)  # green room background
    half = size // 2
    x0, x1 = max(0, cx - half), min(width, cx + half)
    y0, y1 = max(0, cy - half), min(height, cy + half)
    img[y0:y1, x0:x1] = (20, 20, 235)  # vivid red in BGR
    # Add a white glare specular spot inside one corner to verify glare-immune bbox center.
    gx0, gx1 = x0 + 4, min(x1, x0 + 16)
    gy0, gy1 = y0 + 4, min(y1, y0 + 16)
    img[gy0:gy1, gx0:gx1] = (240, 240, 255)
    ok, buf = cv2.imencode('.jpg', img)
    assert ok
    return buf.tobytes()


def _make_blank_green_jpeg(width: int = 640, height: int = 480) -> bytes:
    img = np.full((height, width, 3), (40, 140, 40), dtype=np.uint8)
    ok, buf = cv2.imencode('.jpg', img)
    assert ok
    return buf.tobytes()


def _make_aruco_frame_jpeg(
    sign_id: int,
    marker_size: int = 120,
    cx: int = 320,
    cy: int = 240,
    dict_name: str = '4x4_50',
) -> bytes:
    """Render an ArUco/AprilTag marker on a white border card inside a 640x480 frame."""
    img = np.full((480, 640, 3), (50, 130, 50), dtype=np.uint8)
    dictionary = cv2.aruco.getPredefinedDictionary(grs.ARUCO_DICT_MAP[dict_name])
    marker = cv2.aruco.generateImageMarker(dictionary, sign_id, marker_size)
    marker_bgr = cv2.cvtColor(marker, cv2.COLOR_GRAY2BGR)
    pad = 24
    x0, y0 = cx - marker_size // 2, cy - marker_size // 2
    img[y0 - pad:y0 + marker_size + pad, x0 - pad:x0 + marker_size + pad] = (255, 255, 255)
    img[y0:y0 + marker_size, x0:x0 + marker_size] = marker_bgr
    ok, buf = cv2.imencode('.jpg', img)
    assert ok
    return buf.tobytes()


class _IdentityAdapter:
    def transform_frame(self, jpeg_bytes: bytes) -> bytes:
        return jpeg_bytes


class _FakeRobotLink:
    def __init__(self) -> None:
        self.init_calls: list[dict[str, int]] = []
        self.sent_rows: list[dict[str, Any]] = []
        self.stops: list[str] = []
        self.closed = False

    def init_servos(self, pwm: dict[str, int], duration: float) -> dict[str, Any]:
        self.init_calls.append(dict(pwm))
        return {'status': 'applied', 'pwm': dict(pwm)}

    def send(self, row: dict[str, Any]) -> dict[str, Any]:
        self.sent_rows.append(row)
        return {'status': 'applied'}

    def stop(self, reason: str) -> dict[str, Any]:
        self.stops.append(reason)
        return {'status': 'stopped', 'reason': reason}

    def close(self) -> None:
        self.closed = True


class _FakeCameraLink:
    def __init__(self, frame_provider) -> None:
        self._provider = frame_provider
        self.closed = False
        self.reads = 0

    def newest(self):
        self.reads += 1
        data = self._provider(self.reads)
        return ({'t_arrival_laptop': time.monotonic() + 10.0}, data)

    def close(self) -> None:
        self.closed = True


# ---- 1. Servo cap tests across ras1 / ras2 / ugrp1 --------------------------------------------

@pytest.mark.parametrize('rig', ['ras1', 'ras2', 'ugrp1'])
def test_rig_presets_pass_validation_and_caps(rig: str):
    grs.validate_rig_preset(rig)
    preset = grs.RIG_PRESETS[rig]
    offset = preset['s4_offset_pwm']
    for key in grs.POSE_KEYS:
        pose = preset[key]
        s4 = pose['4']
        assert s4 <= preset['s4_cap'], f'{rig}.{key} s4={s4} > {preset["s4_cap"]}'
        assert s4 + offset <= 2400, f'{rig}.{key} raw s4={s4 + offset} > 2400'


def test_ras2_and_ugrp1_hard_s4_cap_2400_all_poses():
    for rig in ('ras2', 'ugrp1'):
        preset = grs.RIG_PRESETS[rig]
        assert preset['s4_offset_pwm'] == 0
        assert preset['s4_cap'] == 2400
        assert preset['far']['4'] == 2320
        assert preset['near']['4'] == 2400
        assert preset['pre']['4'] == 1720
        assert preset['touch']['4'] == 1930
        assert preset['mid_lift']['4'] == 1950
        assert preset['verify_closed']['4'] == 2000
        assert preset['carry_search'] == {'1': 1480, '3': 960, '4': 2100, '5': 1380, '6': 1500}
        for key in grs.POSE_KEYS:
            assert preset[key]['4'] <= 2400
    # ras2 calibrated touch (1155/1930/2410) & floor-contact place_touch/release (1220/2000/2380, raw s4 <= 2400)
    ras2 = grs.RIG_PRESETS['ras2']
    assert ras2['touch']['3'] == 1155 and ras2['touch']['4'] == 1930 and ras2['touch']['5'] == 2410
    for k in ('place_touch', 'place_release'):
        assert ras2[k]['3'] == 1220
        assert ras2[k]['4'] == 2000
        assert ras2[k]['5'] == 2380
    # ugrp1 calibrated touch (1000/1930/2410, cx=328, cy=360, far_stop_cy=435) & floor-contact place (1075/2025/2420)
    ugrp1 = grs.RIG_PRESETS['ugrp1']
    assert ugrp1['target_cx'] == 328.0
    assert ugrp1['target_cy'] == 360.0
    assert ugrp1['far_stop_cy'] == 435.0
    assert ugrp1['touch']['3'] == 1000 and ugrp1['touch']['4'] == 1930 and ugrp1['touch']['5'] == 2410
    for k in ('place_touch', 'place_release'):
        assert ugrp1[k]['3'] == 1075
        assert ugrp1[k]['4'] == 2025
        assert ugrp1[k]['5'] == 2420


def test_ras1_offset_and_handoff_conversion():
    ras1 = grs.RIG_PRESETS['ras1']
    assert ras1['s4_offset_pwm'] == -100
    assert ras1['s4_cap'] == 2500
    assert ras1['touch']['4'] == 2030
    assert ras1['verify_closed']['4'] == 2100
    assert ras1['carry_search'] == {'1': 1480, '3': 960, '4': 2200, '5': 1380, '6': 1500}
    assert ras1['default_direction'] == 'left'
    assert grs.RIG_PRESETS['ras2']['default_direction'] == 'right'

    raw = grs.logical_to_raw_handoff_pose('ras1', ras1['verify_closed'])
    assert raw == {'1': 1480, '3': 650, '4': 2000, '5': 1950, '6': 1500}

    raw_r2 = grs.logical_to_raw_handoff_pose('ras2', grs.RIG_PRESETS['ras2']['verify_closed'])
    assert raw_r2 == {'1': 1480, '3': 650, '4': 2000, '5': 1950, '6': 1500}


def test_runtime_s4_cap_and_carry_gripper_guard(tmp_path: Path):
    link = _FakeRobotLink()
    cam = _FakeCameraLink(lambda _: _make_blank_green_jpeg())
    session = grs.RobotSession(
        '127.0.0.1',
        8765,
        8766,
        grs.RIG_PRESETS['ras2']['verify_closed'],
        s4_cap=2400,
        do_init=True,
        out_dir=tmp_path,
        link=link,
        cam=cam,
        sleep_fn=lambda _: None,
    )
    with pytest.raises(ValueError, match='servo 4 cap 2400 exceeded'):
        session.smooth_to({'4': 2401})

    session.lock_gripper_for_carry()
    with pytest.raises(RuntimeError, match='refused gripper open'):
        session.smooth_to({'1': 2000})

    # Arm release explicitly unlocks gripper open for floor-touch release.
    session.arm_release()
    session.smooth_to({'1': 2000})
    assert session.pwm['1'] == 2000
    session.close()
    assert link.closed and cam.closed and link.stops


# ---- 2. Real ArUco DICT_4X4_50 detection on printed sign PNGs ---------------------------------

@pytest.mark.parametrize(
    ('filename', 'expected_id'),
    [
        ('page-2.png', 11),
        ('page-3.png', 12),
        ('page-4.png', 13),
    ],
)
def test_real_aruco_marker_pages_11_12_13(filename: str, expected_id: int):
    png_path = MARKERS_DIR / filename
    assert png_path.exists(), f'missing marker file {png_path}'

    marker = grs.detect_aruco_sign(png_path, expected_id)
    assert marker is not None, f'failed to detect ArUco DICT_4X4_50 ID {expected_id} in {filename}'
    assert marker['id'] == expected_id
    assert marker['marker_dict'] == '4x4_50'
    assert marker['height_px'] > 100
    assert marker['width_px'] > 100
    assert marker['area_px'] > 10000.0

    # Also verify JPEG bytes input path works identically.
    marker_bytes = grs.detect_aruco_sign(png_path.read_bytes(), expected_id, marker_dict='4x4_50')
    assert marker_bytes is not None and marker_bytes['id'] == expected_id and marker_bytes['marker_dict'] == '4x4_50'

    # Wrong ID must return None.
    wrong_id = 11 if expected_id != 11 else 12
    assert grs.detect_aruco_sign(png_path, wrong_id) is None


@pytest.mark.parametrize('tag_id', [0, 1, 2])
def test_synthetic_apriltag_36h11_detection_ids_0_1_2(tag_id: int):
    jpeg = _make_aruco_frame_jpeg(tag_id, marker_size=140, cx=320, cy=240, dict_name='apriltag36h11')

    # Detect via auto (both dicts) AND explicit apriltag36h11.
    m_auto = grs.detect_aruco_sign(jpeg, tag_id, marker_dict='auto')
    assert m_auto is not None
    assert m_auto['id'] == tag_id
    assert m_auto['marker_dict'] == 'apriltag36h11'
    assert m_auto['height_px'] > 100

    m_explicit = grs.detect_aruco_sign(jpeg, tag_id, marker_dict='apriltag36h11')
    assert m_explicit is not None
    assert m_explicit['id'] == tag_id
    assert m_explicit['marker_dict'] == 'apriltag36h11'

    # Wrong ID returns None.
    assert grs.detect_aruco_sign(jpeg, tag_id + 1, marker_dict='apriltag36h11') is None


def test_cli_dry_run_apriltag36h11_sign_0(tmp_path: Path):
    out_dir = tmp_path / 'at36h11_sign0'
    cmd = [
        sys.executable,
        str(SCRIPT_PATH),
        'pick-and-sign-place',
        '--rig', 'ras1',
        '--host', '<ras1-host>',
        '--sign', '0',
        '--marker-dict', 'apriltag36h11',
        '--out-dir', str(out_dir),
        '--dry-run',
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, f'stderr={proc.stderr}\nstdout={proc.stdout}'
    summ = json.loads((out_dir / 'summary.json').read_text())
    assert summ['finished'] is True
    assert summ['sign'] == 0
    assert summ['marker_dict'] == 'apriltag36h11'
    assert summ['handoff_pose'] == {'1': 1480, '3': 650, '4': 2000, '5': 1950, '6': 1500}


# ---- 3. CLI --dry-run tests for all 4 modes ---------------------------------------------------

@pytest.mark.parametrize('mode', grs.MODES)
@pytest.mark.parametrize('use_flag_mode', [False, True])
def test_cli_dry_run_all_modes(tmp_path: Path, mode: str, use_flag_mode: bool):
    out_dir = tmp_path / f'{mode}_{"flag" if use_flag_mode else "pos"}'
    cmd = [sys.executable, str(SCRIPT_PATH)]
    if use_flag_mode:
        cmd.extend(['--mode', mode])
    else:
        cmd.append(mode)
    cmd.extend([
        '--rig', 'ras2',
        '--host', '<ras2-host>',
        '--out-dir', str(out_dir),
        '--min-battery-mv', '6850',
        '--cap-s', '240',
        '--dry-run',
    ])
    if mode in ('pick-and-sign-place', 'door-to-pick'):
        cmd.extend(['--sign', '12'])

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, f'stderr={proc.stderr}\nstdout={proc.stdout}'

    summary_path = out_dir / 'summary.json'
    assert summary_path.exists()
    summ = json.loads(summary_path.read_text())
    for required_key in ('finished', 'abort_reason', 'mode', 'rig', 'sign', 'wb_restored', 'dry_run'):
        assert required_key in summ
    assert summ['finished'] is True
    assert summ['abort_reason'] is None
    assert summ['mode'] == mode
    assert summ['rig'] == 'ras2'
    assert summ['wb_restored'] is True
    assert summ['dry_run'] is True
    assert summ['handoff_pose']['4'] <= 2400
    assert summ['handoff_pose']['1'] <= 1700
    if mode == 'pick-and-door-place':
        assert summ['door_detector'] == 'carpet'
        assert 'carry_wall_detect_carpet_doorway_gap' in summ['planned_steps']

    # Also verify --door-detector v2 dry-run builds remote track_door_segment_v2.py command with --stop-distance-cm 28.0.
    if mode == 'pick-and-door-place' and not use_flag_mode:
        out_v2 = tmp_path / 'door_v2_dry'
        proc_v2 = subprocess.run(
            [
                sys.executable, str(SCRIPT_PATH), 'pick-and-door-place',
                '--rig', 'ras2', '--host', '<ras2-host>', '--door-detector', 'v2',
                '--out-dir', str(out_v2), '--dry-run',
            ],
            capture_output=True, text=True, timeout=20,
        )
        assert proc_v2.returncode == 0, proc_v2.stderr
        summ_v2 = json.loads((out_v2 / 'summary.json').read_text())
        assert summ_v2['door_detector'] == 'v2'
        assert '--place-on-door-line' in summ_v2['remote_door_cmd']
        assert '--direction right' in summ_v2['remote_door_cmd']
        assert '--stop-distance-cm 28.0' in summ_v2['remote_door_cmd']


def test_dry_run_rejects_battery_below_floor(tmp_path: Path):
    summ = grs.execute_skill(
        mode='pick',
        rig='ras2',
        host='127.0.0.1',
        out_dir=tmp_path / 'low_batt',
        min_battery_mv=6500,
        dry_run=True,
    )
    assert summ['finished'] is False
    assert '6850' in (summ['abort_reason'] or '')
    assert (tmp_path / 'low_batt' / 'summary.json').exists()


# ---- 4. Mocked session tests: WB ordering, gripper closed, zero init_servos while carrying ----

def test_mocked_pick_and_sign_place_wb_order_and_carry_invariants(tmp_path: Path):
    wb_calls: list[str | int] = []
    link = _FakeRobotLink()

    red_jpeg = _make_red_cube_jpeg(cx=270, cy=386, size=90)
    sign_far_jpeg = _make_aruco_frame_jpeg(11, marker_size=64, cx=320, cy=240)
    sign_close_jpeg = _make_aruco_frame_jpeg(11, marker_size=180, cx=320, cy=240)

    state = {'sign_frames': 0}

    def frame_provider(_n: int) -> bytes:
        # Before Auto WB is restored (Stage 1 pick), return red cube locked at (304, 386).
        if not wb_calls or wb_calls[-1] == 3800:
            return red_jpeg
        # During Stage 2 sign place (Auto WB), first return far sign then close sign at standoff.
        state['sign_frames'] += 1
        return sign_far_jpeg if state['sign_frames'] <= 2 else sign_close_jpeg

    cam = _FakeCameraLink(frame_provider)
    sessions: list[grs.RobotSession] = []

    def make_session(**kwargs):
        s = grs.RobotSession(
            kwargs['host'],
            kwargs['cmd_port'],
            kwargs['cam_port'],
            kwargs['init_pwm'],
            kwargs['s4_cap'],
            kwargs['do_init'],
            kwargs['out_dir'],
            cap_s=kwargs['cap_s'],
            link=link,
            cam=cam,
            sleep_fn=lambda _: None,
        )
        sessions.append(s)
        return s

    out_dir = tmp_path / 'sign_place_mock'
    summ = grs.execute_skill(
        mode='pick-and-sign-place',
        rig='ras2',
        host='203.0.113.10',
        ssh_target='ras2',
        calibration='fake_cal.json',
        sign=11,
        out_dir=out_dir,
        skip_far=True,
        check_battery_fn=lambda _t, _c, _m: 7600,
        set_wb_fn=lambda _t, _c, m: wb_calls.append(m),
        adapter_factory=lambda _r, _c: _IdentityAdapter(),
        session_factory=make_session,
    )

    assert summ['finished'] is True
    assert summ['abort_reason'] is None
    assert summ['wb_restored'] is True
    assert summ['marker_dict'] == '4x4_50'
    # WB ordering: 3800 K for Stage 1 pick -> auto for Stage 2 sign place.
    assert wb_calls[0] == 3800
    assert wb_calls[-1] == 'auto'
    # init_servos called ONLY once at start, NEVER while carrying.
    assert len(link.init_calls) == 1
    assert sessions[0].init_servos_calls == 1
    # Every sent row respected ras2 s4 <= 2400.
    assert all(row['pwm']['4'] <= 2400 for row in link.sent_rows)
    # After pinch closed (first s1 <= 1700), s1 stayed <= 1700 through every motion until floor-touch release.
    s1_series = [row['pwm']['1'] for row in link.sent_rows]
    first_closed = next(i for i, v in enumerate(s1_series) if v <= 1700)
    # Find the release transition back to > 1700; during carry (between pinch and floor-touch), s1 <= 1700.
    reopen_idx = next(i for i in range(first_closed + 1, len(s1_series)) if s1_series[i] > 1700)
    # Ensure wheels moved (approach) strictly while s1 <= 1700.
    wheel_moves_during_carry = [
        row for row in link.sent_rows[first_closed:reopen_idx]
        if any(abs(w) > 0 for w in row['wheels'])
    ]
    assert wheel_moves_during_carry, 'expected approach wheel pulses while carrying'
    assert all(row['pwm']['1'] <= 1700 for row in wheel_moves_during_carry)
    # Release happened only at ras2 floor-contact place_touch pose (s3=1220, s4=2000, s5=2380).
    assert link.sent_rows[reopen_idx]['pwm']['3'] == 1220
    assert link.sent_rows[reopen_idx]['pwm']['4'] == 2000
    assert link.sent_rows[reopen_idx]['pwm']['5'] == 2380
    # Required verification images written.
    assert (out_dir / 'verify_pan_1250.jpg').exists()
    assert (out_dir / 'verify_pan_1500.jpg').exists()
    assert (out_dir / 'post_place_verify_sign11.jpg').exists()
    post_place_backs = [
        row for row in link.sent_rows[reopen_idx:]
        if all(w < 0 for w in row['wheels'])
    ]
    assert 2 <= len(post_place_backs) <= 10
    assert all(max(row['duration_s']) <= 0.08 for row in post_place_backs)
    assert (out_dir / 'summary.json').exists()
    assert link.closed and cam.closed and link.stops


def test_mocked_pick_and_sign_place_apriltag36h11_id0_auto_dict(tmp_path: Path):
    wb_calls: list[str | int] = []
    link = _FakeRobotLink()
    red_jpeg = _make_red_cube_jpeg(cx=270, cy=386, size=90)
    tag0_jpeg = _make_aruco_frame_jpeg(0, marker_size=180, cx=320, cy=240, dict_name='apriltag36h11')
    cam = _FakeCameraLink(lambda _n: red_jpeg if (not wb_calls or wb_calls[-1] == 3800) else tag0_jpeg)

    def make_session(**kwargs):
        return grs.RobotSession(
            kwargs['host'],
            kwargs['cmd_port'],
            kwargs['cam_port'],
            kwargs['init_pwm'],
            kwargs['s4_cap'],
            kwargs['do_init'],
            kwargs['out_dir'],
            cap_s=kwargs['cap_s'],
            link=link,
            cam=cam,
            sleep_fn=lambda _: None,
        )

    out_dir = tmp_path / 'sign0_apriltag_mock'
    summ = grs.execute_skill(
        mode='pick-and-sign-place',
        rig='ras2',
        host='203.0.113.10',
        ssh_target='ras2',
        calibration='fake_cal.json',
        sign=0,
        marker_dict='auto',
        out_dir=out_dir,
        skip_far=True,
        check_battery_fn=lambda _t, _c, _m: 7600,
        set_wb_fn=lambda _t, _c, m: wb_calls.append(m),
        adapter_factory=lambda _r, _c: _IdentityAdapter(),
        session_factory=make_session,
    )

    assert summ['finished'] is True
    assert summ['sign'] == 0
    assert summ['marker_dict'] == 'apriltag36h11'
    assert summ['marker_dict_requested'] == 'auto'
    assert summ['wb_restored'] is True
    assert wb_calls == [3800, 'auto']
    assert (out_dir / 'post_place_verify_sign0.jpg').exists()


def test_mocked_pick_and_door_place_sequence_and_handoff(tmp_path: Path):
    events: list[tuple[str, Any]] = []
    link = _FakeRobotLink()
    cam = _FakeCameraLink(lambda _: _make_red_cube_jpeg(cx=328, cy=398, size=90))

    def make_session(**kwargs):
        return grs.RobotSession(
            kwargs['host'],
            kwargs['cmd_port'],
            kwargs['cam_port'],
            kwargs['init_pwm'],
            kwargs['s4_cap'],
            kwargs['do_init'],
            kwargs['out_dir'],
            cap_s=kwargs['cap_s'],
            link=link,
            cam=cam,
            sleep_fn=lambda _: None,
        )

    out_dir = tmp_path / 'door_place_mock'
    summ = grs.execute_skill(
        mode='pick-and-door-place',
        rig='ras1',
        host='203.0.113.11',
        ssh_target='ras1',
        calibration='fake_cal.json',
        door_detector='v2',
        out_dir=out_dir,
        skip_far=True,
        check_battery_fn=lambda _t, _c, _m: 7500,
        set_wb_fn=lambda _t, _c, m: events.append(('wb', m)),
        stop_server_fn=lambda _t, _c: events.append(('kill_term', True)),
        run_door_fn=lambda _t, _c, cmd, _to: (
            events.append(('door_cmd', cmd)) or (0, '{"status":"placed_on_door_line"}\n', '')
        ),
        adapter_factory=lambda _r, _c: _IdentityAdapter(),
        session_factory=make_session,
    )

    assert summ['finished'] is True
    assert summ['wb_restored'] is True
    # Strict handoff order: WB=3800 -> kill -TERM -> WB=auto -> track_door_segment_v2.py
    assert [e[0] for e in events] == ['wb', 'kill_term', 'wb', 'door_cmd']
    assert events[0][1] == 3800
    assert events[2][1] == 'auto'
    door_cmd = events[3][1]
    assert 'track_door_segment_v2.py' in door_cmd
    assert '--place-on-door-line' in door_cmd
    assert '--direction left' in door_cmd
    assert '--min-battery-mv 6850' in door_cmd
    # ras1 logical s4=2100 -> raw handoff s4=2000, s1=1480 <= 1700.
    assert summ['handoff_pose'] == {'1': 1480, '3': 650, '4': 2000, '5': 1950, '6': 1500}
    assert (out_dir / 'stage2_door_result.json').exists()


def test_mocked_door_to_pick_wb_order_and_far_fallback(tmp_path: Path):
    wb_calls: list[str | int] = []
    link = _FakeRobotLink()
    sign_jpeg = _make_aruco_frame_jpeg(11, marker_size=100, cx=320, cy=240)
    blank_jpeg = _make_blank_green_jpeg()
    red_jpeg = _make_red_cube_jpeg(cx=270, cy=386, size=90)

    state = {'wb3800_reads': 0}

    def frame_provider(_n: int) -> bytes:
        if not wb_calls or wb_calls[-1] == 'auto':
            return sign_jpeg
        # First read in WB=3800 (NEAR_PROBE) returns blank -> triggers FAR fallback!
        state['wb3800_reads'] += 1
        if state['wb3800_reads'] == 1:
            return blank_jpeg
        return red_jpeg

    cam = _FakeCameraLink(frame_provider)

    def make_session(**kwargs):
        return grs.RobotSession(
            kwargs['host'],
            kwargs['cmd_port'],
            kwargs['cam_port'],
            kwargs['init_pwm'],
            kwargs['s4_cap'],
            kwargs['do_init'],
            kwargs['out_dir'],
            cap_s=kwargs['cap_s'],
            link=link,
            cam=cam,
            sleep_fn=lambda _: None,
        )

    out_dir = tmp_path / 'door_to_pick_mock'
    summ = grs.execute_skill(
        mode='door-to-pick',
        rig='ras2',
        host='203.0.113.10',
        ssh_target='ras2',
        calibration='fake_cal.json',
        sign=11,
        out_dir=out_dir,
        check_battery_fn=lambda _t, _c, _m: 7600,
        set_wb_fn=lambda _t, _c, m: wb_calls.append(m),
        adapter_factory=lambda _r, _c: _IdentityAdapter(),
        session_factory=make_session,
    )

    assert summ['finished'] is True
    assert summ['wb_restored'] is True
    # Auto WB check -> WB=3800 K pick -> Auto WB restored in finally.
    assert wb_calls == ['auto', 3800, 'auto']
    assert summ['door_check']['sign_detected'] is True
    assert (out_dir / 'door_check_auto_wb.jpg').exists()
    assert (out_dir / 'after_far.jpg').exists()  # proves FAR fallback ran!
    assert (out_dir / 'verify_pan_1250.jpg').exists()
    assert (out_dir / 'verify_pan_1500.jpg').exists()


def test_miss_streak_abort_still_restores_auto_wb_and_stops_wheels(tmp_path: Path):
    wb_calls: list[str | int] = []
    link = _FakeRobotLink()
    cam = _FakeCameraLink(lambda _: _make_blank_green_jpeg())

    def make_session(**kwargs):
        return grs.RobotSession(
            kwargs['host'],
            kwargs['cmd_port'],
            kwargs['cam_port'],
            kwargs['init_pwm'],
            kwargs['s4_cap'],
            kwargs['do_init'],
            kwargs['out_dir'],
            cap_s=kwargs['cap_s'],
            link=link,
            cam=cam,
            sleep_fn=lambda _: None,
        )

    out_dir = tmp_path / 'miss_abort'
    summ = grs.execute_skill(
        mode='pick',
        rig='ras2',
        host='203.0.113.10',
        ssh_target='ras2',
        calibration='fake_cal.json',
        out_dir=out_dir,
        skip_far=True,
        check_battery_fn=lambda _t, _c, _m: 7600,
        set_wb_fn=lambda _t, _c, m: wb_calls.append(m),
        adapter_factory=lambda _r, _c: _IdentityAdapter(),
        session_factory=make_session,
    )

    assert summ['finished'] is False
    assert 'after 2 back pulses' in (summ['abort_reason'] or '')
    back_rows = [row for row in link.sent_rows if all(w < 0 for w in row['wheels'])]
    assert len(back_rows) == 2
    assert all(max(row['duration_s']) <= 0.06 for row in back_rows)
    assert summ['wb_restored'] is True
    assert wb_calls == [3800, 'auto']
    assert link.closed and cam.closed and link.stops
    assert (out_dir / 'near_not_found.jpg').exists()
    assert (out_dir / 'summary.json').exists()


def test_rig_default_cx_cy_and_cli_override(tmp_path: Path):
    assert grs.RIG_PRESETS['ras1']['target_cx'] == 328.0
    assert grs.RIG_PRESETS['ras1']['target_cy'] == 398.0
    assert grs.RIG_PRESETS['ras2']['target_cx'] == 272.0
    assert grs.RIG_PRESETS['ras2']['target_cy'] == 385.0

    out_dir = tmp_path / 'cx_override'
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            'pick',
            '--rig', 'ras2',
            '--cx', '268.5',
            '--cy', '382.0',
            '--out-dir', str(out_dir),
            '--dry-run',
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc.returncode == 0, proc.stderr
    summ = json.loads((out_dir / 'summary.json').read_text())
    assert summ['target_cx'] == 268.5
    assert summ['target_cy'] == 382.0


def test_verify_pan_hold_synthetic_and_recorded_frames():
    # Rigidly held cube at bottom edge moves < 5 px across pan 1250 -> 1500.
    held_1250 = _make_red_cube_jpeg(cx=326, cy=455, size=50)
    held_1500 = _make_red_cube_jpeg(cx=328, cy=454, size=50)
    ok, info = grs.verify_pan_hold(held_1250, held_1500)
    assert ok is True and info['shift_px'] < 10.0

    # Dropped cube on floor shifts ~200 px across pan 1250 -> 1500.
    drop_1250 = _make_red_cube_jpeg(cx=70, cy=340, size=70)
    drop_1500 = _make_red_cube_jpeg(cx=280, cy=345, size=70)
    ok_drop, info_drop = grs.verify_pan_hold(drop_1250, drop_1500)
    assert ok_drop is False and info_drop['shift_px'] > 150.0

    # Missing cube in one pan frame fails.
    ok_miss, info_miss = grs.verify_pan_hold(_make_blank_green_jpeg(), held_1500)
    assert ok_miss is False and info_miss['reason'] == 'cube_missing_in_pan_verify'

    # If real recorded hold/miss frames exist in scratch, verify against them too!
    ras1_hold_dir = KIT_DIR.parent / 'green_room_ras1_20261223'
    if (ras1_hold_dir / 'verify_pan_1250.jpg').exists() and (ras1_hold_dir / 'verify_pan_1500.jpg').exists():
        ok_r1, info_r1 = grs.verify_pan_hold(
            (ras1_hold_dir / 'verify_pan_1250.jpg').read_bytes(),
            (ras1_hold_dir / 'verify_pan_1500.jpg').read_bytes(),
        )
        assert ok_r1 is True and info_r1['shift_px'] < 10.0

    ras2_miss_dir = KIT_DIR / 'runs' / 'ras2_sign0_live_1'
    if (ras2_miss_dir / 'verify_pan_1250.jpg').exists() and (ras2_miss_dir / 'verify_pan_1500.jpg').exists():
        ok_r2, info_r2 = grs.verify_pan_hold(
            (ras2_miss_dir / 'verify_pan_1250.jpg').read_bytes(),
            (ras2_miss_dir / 'verify_pan_1500.jpg').read_bytes(),
        )
        assert ok_r2 is False and (info_r2['shift_px'] is None or info_r2['shift_px'] > 150.0)


def test_dropped_cube_aborts_before_stage2_sign_place(tmp_path: Path):
    wb_calls: list[str | int] = []
    link = _FakeRobotLink()
    locked_jpeg = _make_red_cube_jpeg(cx=270, cy=386, size=90)
    drop_1250 = _make_red_cube_jpeg(cx=65, cy=340, size=75)
    drop_1500 = _make_red_cube_jpeg(cx=280, cy=345, size=75)
    tag0_jpeg = _make_aruco_frame_jpeg(0, marker_size=180, cx=320, cy=240, dict_name='apriltag36h11')

    # Track pan servo in link.sent_rows to return shifted floor cube during pan=1250 verify!
    def frame_provider(_n: int) -> bytes:
        if wb_calls and wb_calls[-1] == 'auto':
            return tag0_jpeg
        if link.sent_rows and link.sent_rows[-1]['pwm']['6'] <= 1350:
            return drop_1250
        # After verify pan happened, next frame is pan=1500 with floor cube back at x=280.
        if any(row['pwm']['6'] <= 1350 for row in link.sent_rows):
            return drop_1500
        return locked_jpeg

    cam = _FakeCameraLink(frame_provider)

    def make_session(**kwargs):
        return grs.RobotSession(
            kwargs['host'],
            kwargs['cmd_port'],
            kwargs['cam_port'],
            kwargs['init_pwm'],
            kwargs['s4_cap'],
            kwargs['do_init'],
            kwargs['out_dir'],
            cap_s=kwargs['cap_s'],
            link=link,
            cam=cam,
            sleep_fn=lambda _: None,
        )

    out_dir = tmp_path / 'dropped_abort'
    summ = grs.execute_skill(
        mode='pick-and-sign-place',
        rig='ras2',
        host='203.0.113.10',
        ssh_target='ras2',
        calibration='fake_cal.json',
        sign=0,
        marker_dict='apriltag36h11',
        out_dir=out_dir,
        skip_far=True,
        check_battery_fn=lambda _t, _c, _m: 7600,
        set_wb_fn=lambda _t, _c, m: wb_calls.append(m),
        adapter_factory=lambda _r, _c: _IdentityAdapter(),
        session_factory=make_session,
    )

    assert summ['finished'] is False
    assert summ['abort_reason'] == 'pick_verify_failed'
    assert summ['pan_hold_check']['ok'] is False
    assert summ['pan_hold_check']['shift_px'] > 150.0
    assert summ['wb_restored'] is True
    assert wb_calls == [3800, 'auto']
    # Must NOT have entered Stage 2 or created post_place_verify_sign0.jpg.
    assert 'sign_place' not in summ
    assert not (out_dir / 'post_place_verify_sign0.jpg').exists()
    assert link.closed and cam.closed and link.stops

    # Debug flag --skip-hold-check bypasses the abort.
    wb_calls2: list[str | int] = []
    link2 = _FakeRobotLink()

    def frame_provider2(_n: int) -> bytes:
        if wb_calls2 and wb_calls2[-1] == 'auto':
            return tag0_jpeg
        if link2.sent_rows and link2.sent_rows[-1]['pwm']['6'] == 1250:
            return drop_1250
        if any(row['pwm']['6'] == 1250 for row in link2.sent_rows):
            return drop_1500
        return locked_jpeg

    cam2 = _FakeCameraLink(frame_provider2)
    out_dir2 = tmp_path / 'dropped_skip_check'
    summ2 = grs.execute_skill(
        mode='pick-and-sign-place',
        rig='ras2',
        host='203.0.113.10',
        ssh_target='ras2',
        calibration='fake_cal.json',
        sign=0,
        marker_dict='apriltag36h11',
        out_dir=out_dir2,
        skip_far=True,
        skip_hold_check=True,
        check_battery_fn=lambda _t, _c, _m: 7600,
        set_wb_fn=lambda _t, _c, m: wb_calls2.append(m),
        adapter_factory=lambda _r, _c: _IdentityAdapter(),
        session_factory=lambda **kw: grs.RobotSession(
            kw['host'], kw['cmd_port'], kw['cam_port'], kw['init_pwm'], kw['s4_cap'],
            kw['do_init'], kw['out_dir'], cap_s=kw['cap_s'], link=link2, cam=cam2, sleep_fn=lambda _: None,
        ),
    )
    assert summ2['finished'] is True
    assert summ2['pan_hold_check']['skipped'] is True
    assert (out_dir2 / 'post_place_verify_sign0.jpg').exists()


def _make_rotated_red_cube_jpeg(cx: int = 275, cy: int = 386, size: int = 80, angle_deg: float = 0.0) -> bytes:
    """Synthesize a red square rotated by angle_deg centered at (cx, cy) on neutral grey carpet."""
    img = np.full((480, 640, 3), (55, 55, 55), dtype=np.uint8)
    box = cv2.boxPoints(((float(cx), float(cy)), (float(size), float(size)), float(angle_deg)))
    cv2.fillConvexPoly(img, np.int32(np.round(box)), (20, 20, 235))
    ok, buf = cv2.imencode('.jpg', img)
    assert ok
    return buf.tobytes()


def test_diamond_cube_detection_and_auto_orbit(tmp_path: Path):
    flat_jpeg = _make_rotated_red_cube_jpeg(cx=270, cy=386, size=80, angle_deg=0.0)
    diamond_jpeg = _make_rotated_red_cube_jpeg(cx=270, cy=386, size=80, angle_deg=45.0)

    flat_err = grs.detect_cube_flat_err_deg(flat_jpeg)
    diamond_err = grs.detect_cube_flat_err_deg(diamond_jpeg)
    assert flat_err is not None and flat_err < 5.0
    assert diamond_err is not None and diamond_err > 40.0

    # Mock NEAR_ALIGN: first frame shows 45-deg diamond, after orbit frames show flat face.
    link = _FakeRobotLink()
    state = {'reads': 0}

    def frame_provider(_n: int) -> bytes:
        state['reads'] += 1
        return diamond_jpeg if state['reads'] == 1 else flat_jpeg

    cam = _FakeCameraLink(frame_provider)
    out_dir = tmp_path / 'diamond_orbit'
    summ = grs.execute_skill(
        mode='pick',
        rig='ras2',
        host='203.0.113.10',
        ssh_target='ras2',
        calibration='fake_cal.json',
        out_dir=out_dir,
        skip_far=True,
        check_battery_fn=lambda _t, _c, _m: 7600,
        set_wb_fn=lambda _t, _c, _m: None,
        adapter_factory=lambda _r, _c: _IdentityAdapter(),
        session_factory=lambda **kw: grs.RobotSession(
            kw['host'], kw['cmd_port'], kw['cam_port'], kw['init_pwm'], kw['s4_cap'],
            kw['do_init'], kw['out_dir'], cap_s=kw['cap_s'], link=link, cam=cam, sleep_fn=lambda _: None,
        ),
    )

    assert summ['finished'] is True
    assert grs.MAX_DIAMOND_ORBITS == 6
    assert grs.DIAMOND_FLAT_ERR_DEG == 15.0
    # Confirm str_r (n=3) + rot_l (n=2) monotonic orbit pulses fired before lowering arm!
    wheel_rows = [row['wheels'] for row in link.sent_rows if any(abs(w) > 0 for w in row['wheels'])]
    str_r_rows = [w for w in wheel_rows if w[0] > 0 and w[1] < 0 and w[2] < 0 and w[3] > 0]
    rot_l_rows = [w for w in wheel_rows if w[0] < 0 and w[1] > 0 and w[2] < 0 and w[3] > 0]
    assert len(str_r_rows) == 3
    assert len(rot_l_rows) == 2


def test_skip_pick_handoff_validation_and_carry_without_init_servos(tmp_path: Path):
    # Missing --handoff-pose fails cleanly.
    s_missing = grs.execute_skill(
        mode='pick-and-sign-place',
        rig='ras2',
        host='127.0.0.1',
        sign=0,
        skip_pick=True,
        out_dir=tmp_path / 'sp_missing',
        dry_run=True,
    )
    assert s_missing['finished'] is False and '--handoff-pose' in (s_missing['abort_reason'] or '')

    # Open gripper s1 > 1700 refused.
    with pytest.raises(RuntimeError, match='not closed'):
        grs.parse_handoff_pose_json('{"1":1900,"3":650,"4":2000,"5":1950,"6":1500}', 'ras2')

    # ras2 s4 > 2400 refused.
    with pytest.raises(ValueError, match='exceeds s4_cap=2400'):
        grs.parse_handoff_pose_json('{"1":1480,"3":650,"4":2450,"5":1950,"6":1500}', 'ras2')

    # Live mocked skip-pick carry to AprilTag 36h11 ID 0: ZERO init_servos, Auto WB=1 immediately, s1 locked!
    wb_calls: list[str | int] = []
    link = _FakeRobotLink()
    tag0_far = _make_aruco_frame_jpeg(0, marker_size=64, cx=320, cy=240, dict_name='apriltag36h11')
    tag0_close = _make_aruco_frame_jpeg(0, marker_size=180, cx=320, cy=240, dict_name='apriltag36h11')
    state = {'reads': 0}

    def frame_provider(_n: int) -> bytes:
        state['reads'] += 1
        return tag0_far if state['reads'] <= 2 else tag0_close

    cam = _FakeCameraLink(frame_provider)
    out_dir = tmp_path / 'sp_live_mock'
    handoff = '{"1":1420,"3":650,"4":2000,"5":1950,"6":1500}'
    summ = grs.execute_skill(
        mode='pick-and-sign-place',
        rig='ras2',
        host='203.0.113.20',
        ssh_target='ras2',
        sign=0,
        marker_dict='apriltag36h11',
        skip_pick=True,
        handoff_pose_json=handoff,
        out_dir=out_dir,
        check_battery_fn=lambda _t, _c, _m: 7600,
        set_wb_fn=lambda _t, _c, m: wb_calls.append(m),
        session_factory=lambda **kw: grs.RobotSession(
            kw['host'], kw['cmd_port'], kw['cam_port'], kw['init_pwm'], kw['s4_cap'],
            kw['do_init'], kw['out_dir'], cap_s=kw['cap_s'], link=link, cam=cam, sleep_fn=lambda _: None,
        ),
    )

    assert summ['finished'] is True
    assert summ['abort_reason'] is None
    assert summ['marker_dict'] == 'apriltag36h11'
    assert summ['wb_restored'] is True
    assert wb_calls == ['auto']
    assert len(link.init_calls) == 0  # ZERO init_servos calls!
    assert all(row['pwm']['4'] <= 2400 for row in link.sent_rows)
    # Gripper stayed at 1420 (never loosened!) until arm reached ras2 floor-contact place_touch (1220/2000/2380).
    s1_vals = [row['pwm']['1'] for row in link.sent_rows]
    first_release_step = next(i for i, v in enumerate(s1_vals) if v != 1420)
    assert all(v == 1420 for v in s1_vals[:first_release_step])
    assert link.sent_rows[first_release_step]['pwm']['3'] == 1220
    assert link.sent_rows[first_release_step]['pwm']['4'] == 2000
    assert link.sent_rows[first_release_step]['pwm']['5'] == 2380
    assert s1_vals[-1] == 2000
    assert (out_dir / 'post_place_verify_sign0.jpg').exists()
    assert (out_dir / 'summary.json').exists()


def test_sign_approach_edge_loss_rotates_toward_last_dx(tmp_path: Path):
    """When marker drops off the right frame edge (last_dx > 80), rotate rot_r before backing up."""
    assert grs.DEFAULT_SIGN_TARGET_HEIGHT_PX == 95.0
    link = _FakeRobotLink()
    # Frame 1 (pan=1500 search): marker seen far right (cx=500 -> dx=+180 > 80).
    # Frame 2 (approach step 0): marker briefly lost off right edge (blank frame) -> MUST rotate rot_r!
    # Frame 3 (approach step 1): marker centered and at standoff height (180 px >= 160 px).
    tag0_edge_right = _make_aruco_frame_jpeg(0, marker_size=80, cx=500, cy=240, dict_name='apriltag36h11')
    blank = _make_blank_green_jpeg()
    tag0_centered = _make_aruco_frame_jpeg(0, marker_size=180, cx=320, cy=240, dict_name='apriltag36h11')

    seq = [tag0_edge_right, blank, tag0_centered, tag0_centered, tag0_centered]
    idx = {'i': 0}

    def frame_provider(_n: int) -> bytes:
        i = min(idx['i'], len(seq) - 1)
        idx['i'] += 1
        return seq[i]

    cam = _FakeCameraLink(frame_provider)
    out_dir = tmp_path / 'edge_recover'
    summ = grs.execute_skill(
        mode='pick-and-sign-place',
        rig='ras2',
        host='203.0.113.20',
        ssh_target='ras2',
        sign=0,
        marker_dict='apriltag36h11',
        skip_pick=True,
        handoff_pose_json='{"1":1480,"3":650,"4":2000,"5":1950,"6":1500}',
        out_dir=out_dir,
        check_battery_fn=lambda _t, _c, _m: 7600,
        set_wb_fn=lambda _t, _c, _m: None,
        session_factory=lambda **kw: grs.RobotSession(
            kw['host'], kw['cmd_port'], kw['cam_port'], kw['init_pwm'], kw['s4_cap'],
            kw['do_init'], kw['out_dir'], cap_s=kw['cap_s'], link=link, cam=cam, sleep_fn=lambda _: None,
        ),
    )

    assert summ['finished'] is True
    # First wheel pulse during approach MUST be rot_r (w[0]>0, w[1]<0, w[2]>0, w[3]<0), NOT back!
    wheel_rows = [row['wheels'] for row in link.sent_rows if any(abs(w) > 0 for w in row['wheels'])]
    assert wheel_rows, 'expected at least one wheel pulse'
    first_w = wheel_rows[0]
    assert first_w[0] > 0 and first_w[1] < 0 and first_w[2] > 0 and first_w[3] < 0, f'expected rot_r, got {first_w}'


def _make_colored_cube_jpeg(bgr: tuple[int, int, int], cx: int = 270, cy: int = 386, size: int = 90) -> bytes:
    img = np.full((480, 640, 3), (120, 120, 120), dtype=np.uint8)  # grey carpet floor matching real arena
    half = size // 2
    img[cy - half:cy + half, cx - half:cx + half] = bgr
    ok, buf = cv2.imencode('.jpg', img)
    assert ok
    return buf.tobytes()


@pytest.mark.parametrize(
    ('color', 'bgr', 'other_color'),
    [
        ('blue', (230, 80, 20), 'red'),
        ('yellow', (20, 230, 235), 'blue'),
        ('green', (140, 215, 35), 'blue'),
    ],
)
def test_color_blue_and_yellow_detection_and_mock_pick(tmp_path: Path, color: str, bgr: tuple[int, int, int], other_color: str):
    cube_jpeg = _make_colored_cube_jpeg(bgr, cx=270, cy=386, size=90)
    b = grs.detect_color_raw(cube_jpeg, color=color)
    assert b is not None and abs(b[1] - 270.0) <= 2.0 and abs(b[2] - 386.0) <= 2.0
    assert grs.detect_color_raw(cube_jpeg, color=other_color) is None
    assert grs.detect_color_raw(_make_blank_green_jpeg(), color=color) is None

    # Mock full pick with --color blue / yellow.
    wb_calls: list[str | int] = []
    link = _FakeRobotLink()
    cam = _FakeCameraLink(lambda _n: cube_jpeg)
    out_dir = tmp_path / f'pick_{color}'
    summ = grs.execute_skill(
        mode='pick',
        rig='ras2',
        color=color,
        host='203.0.113.20',
        ssh_target='ras2',
        calibration='fake_cal.json',
        out_dir=out_dir,
        skip_far=True,
        check_battery_fn=lambda _t, _c, _m: 7600,
        set_wb_fn=lambda _t, _c, m: wb_calls.append(m),
        adapter_factory=lambda _r, _c: _IdentityAdapter(),
        session_factory=lambda **kw: grs.RobotSession(
            kw['host'], kw['cmd_port'], kw['cam_port'], kw['init_pwm'], kw['s4_cap'],
            kw['do_init'], kw['out_dir'], cap_s=kw['cap_s'], link=link, cam=cam, sleep_fn=lambda _: None,
        ),
    )
    assert summ['finished'] is True
    assert summ['color'] == color
    assert summ['wb_restored'] is True
    assert wb_calls[-1] == 'auto'
    assert summ['pan_hold_check']['ok'] is True
    assert summ['pan_hold_check']['color'] == color


def test_recorded_live_blue_cube_detection_zero_fp():
    blue_img = KIT_DIR / 'runs' / 'ras2_blue_check' / 'blue_check_auto.jpg'
    if blue_img.exists():
        b = grs.detect_color_raw(blue_img.read_bytes(), color='blue')
        assert b is not None and b[0] >= 800, f'expected solid blue cube blob, got {b}'
        assert grs.detect_color_raw(blue_img.read_bytes(), color='red') is None

    empty_or_red = KIT_DIR / 'runs' / 'ras2_newfloor_check' / 'far_auto_wb.jpg'
    if empty_or_red.exists():
        assert grs.detect_color_raw(empty_or_red.read_bytes(), color='blue') is None

    # Verify wall poster / empty carpet / AE-brightened green wall frames still produce 0 FP.
    for rel in (
        'ras2_newfloor_check/auto_wb.jpg',
        'ras2_arena_check/wall_pan_1500.jpg',
        'dec31_ras1_blue_to_door12_v3/check_far_1500.jpg',
        'dec31_ras1_blue_to_door12_v3/check_wall_1000.jpg',
        'dec31_ras1_blue_to_door12_v3/reoriented_far.jpg',
    ):
        p = KIT_DIR / 'runs' / rel
        if p.exists():
            assert grs.detect_color_raw(p.read_bytes(), color='blue') is None, f'blue FP on {rel}'

    # Verify blown-out white top-face glare recovery on real pick4 golden_ras2.jpg + ras1 blue_pick_7 + dec31!
    glared_blue = KIT_DIR / 'runs' / 'relay_b1_ras2_blue_pick4' / 'golden_ras2.jpg'
    if glared_blue.exists():
        b_glare = grs.detect_color_raw(glared_blue.read_bytes(), color='blue')
        assert b_glare is not None
        assert b_glare[0] >= 9000, f'expected full top+side blue cube area >= 9000, got {b_glare}'
        assert 345.0 <= b_glare[2] <= 368.0, f'expected recovered cy ~ 352..356 (not bottom-biased 386), got {b_glare}'

    for rel, min_a in (
        ('relay_leg2_ras1_blue_pick_7/golden_ras1.jpg', 9000),
        ('dec31_ras1_blue_to_door12_v2/golden_ras1.jpg', 9000),
        ('dec31_ras1_blue_to_door12_v4/golden_ras1.jpg', 10000),
        ('dec31_check_ras1/far_auto.jpg', 2500),
    ):
        p = KIT_DIR / 'runs' / rel
        if p.exists():
            b_pos = grs.detect_color_raw(p.read_bytes(), color='blue')
            assert b_pos is not None and b_pos[0] >= min_a, f'expected solid blue cube in {rel}, got {b_pos}'


def test_blue_rejects_purple_sonar_led():
    """Neighbor MasterPi purple/violet sonar LEDs (H >= 125) must NOT trigger color='blue' (#469 widened to 101..122)."""
    assert grs.COLOR_PROFILES['blue']['hue_ranges'] == ((101, 122),)
    assert grs.COLOR_PROFILES['blue']['s_min'] == 80
    assert grs.COLOR_PROFILES['blue']['v_min'] == 120
    img = np.full((480, 640, 3), (55, 55, 55), dtype=np.uint8)
    # Paint a bright purple/violet patch (HSV H ~ 130..140 -> BGR (230, 60, 180)).
    img[220:300, 260:340] = (230, 60, 180)
    ok, buf = cv2.imencode('.jpg', img)
    assert ok
    assert grs.detect_color_raw(buf.tobytes(), color='blue') is None


def test_green_cube_detection_rejects_forest_walls_and_blue_cubes():
    # Synthetic dark forest-green wall + thin bright top-edge highlight -> MUST return None!
    im_wall = np.full((480, 640, 3), (55, 55, 55), dtype=np.uint8)
    im_wall[20:340, 0:640] = (28, 85, 22)     # dark forest-green wall (V=85)
    im_wall[25:33, 100:260] = (120, 210, 40)  # thin wide top-edge highlight (asp=20 -> rejected!)
    ok, buf_wall = cv2.imencode('.jpg', im_wall)
    assert ok
    assert grs.detect_color_raw(buf_wall.tobytes(), color='green') is None

    # Bright green cube in bottom-left/bottom-right NEAR must NOT trip wall proximity!
    im_gcube = np.full((480, 640, 3), (55, 55, 55), dtype=np.uint8)
    im_gcube[340:440, 120:240] = (140, 215, 35)
    im_gcube[340:440, 400:520] = (140, 215, 35)
    ok_g, buf_g = cv2.imencode('.jpg', im_gcube)
    assert ok_g
    prox_g = grs.analyze_wall_proximity(buf_g.tobytes())
    assert prox_g['left_blocked'] is False and prox_g['right_blocked'] is False and prox_g['both_blocked'] is False

    # Real recorded ugrp1 green-cube positive frames & 0-FP negative wall/blue frames!
    runs = KIT_DIR / 'runs'
    for rel in (
        'ugrp1_green_check/far_pan_1500.jpg',
        'ugrp1_green_check/far_pan_1250.jpg',
        'ugrp1_green_check/far_pan_1750.jpg',
        'ugrp1_green_zprobe/golden_near_warped.jpg',
    ):
        p = runs / rel
        if p.exists():
            b = grs.detect_color_raw(p.read_bytes(), color='green')
            assert b is not None and b[0] >= 1800, f'expected solid green cube in {rel}, got {b}'

    for rel in (
        'ugrp1_green_check/far_pan_2000.jpg',
        'ugrp1_green_check/wall_pan_1500.jpg',
        'ugrp1_green_check/wall_pan_2000.jpg',
        'ras2_arena_check/wall_pan_1500.jpg',
        'ras1_arena_check/wall_pan_1500.jpg',
        'ras2_newfloor_check/far_auto_wb.jpg',
        'dec31_check_ras1/far_auto.jpg',
    ):
        p = runs / rel
        if p.exists():
            assert grs.detect_color_raw(p.read_bytes(), color='green') is None, f'FP on {rel}'


def test_red_connected_glare_fill_synthetic_and_live():
    # Synthetic dark-grey carpet + blown-out white top square touching a red side strip
    # PLUS a detached white wall poster elsewhere (must NOT be filled!).
    img = np.full((480, 640, 3), (55, 55, 55), dtype=np.uint8)
    img[20:140, 460:580] = (250, 250, 250)  # detached white poster -> must be ignored
    img[300:380, 220:320] = (250, 250, 250)  # blown-out white cube top (y=300..380)
    img[380:410, 220:320] = (20, 20, 235)    # red cube side strip (y=380..410)
    ok, buf = cv2.imencode('.jpg', img)
    assert ok
    b = grs.detect_color_raw(buf.tobytes(), color='red')
    assert b is not None and b[0] >= 10000
    assert abs(b[1] - 270.0) <= 2.0 and abs(b[2] - 355.0) <= 3.0

    assert grs.COLOR_PROFILES['red']['hue_ranges'] == ((0, 2), (162, 179))
    assert grs.COLOR_PROFILES['red']['s_min'] >= 120
    runs = KIT_DIR / 'runs'
    for rel, min_area in (
        ('dec31_ras2_demo_red_pick3/far_not_found.jpg', 1400),
        ('dec31_ras2_red_pick/near_not_found.jpg', 9000),
        ('dec31_ras2_red_pick2/golden_ras2.jpg', 10000),
    ):
        p = runs / rel
        if p.exists():
            br = grs.detect_color_raw(p.read_bytes(), color='red')
            assert br is not None and br[0] >= min_area, f'expected glared red recovery in {rel}, got {br}'

    # 0 FP on negative frames (carpet, green wall, blue cube, green cube).
    for rel in (
        'ras2_newfloor_check/auto_wb.jpg',
        'ras2_arena_check/wall_pan_1500.jpg',
        'dec31_check_ras1/far_auto.jpg',
        'dec31_check_ras2/far_check.jpg',
        'ugrp1_green_check/far_pan_1500.jpg',
    ):
        p = runs / rel
        if p.exists():
            assert grs.detect_color_raw(p.read_bytes(), color='red') is None, f'red FP on {rel}'


def test_near_align_prioritizes_max_err_and_locks_monotonic_orbit(tmp_path: Path):
    """Verify max(|dx|,|dy|) axis priority, +-12/+-14 lock tol, and monotonic non-canceling diamond orbit."""
    # Frame 1: dx=+80 (cx=350 vs 270), dy=+25 (cy=411 vs 386) -> MUST strafe dx first (not dy!).
    # Frame 2: dx=+10, dy=+12 (within +-12/+-14 lock tol) but 40-deg diamond -> orbit 1 (str_r x2 + rot_l x1).
    # Frame 3: 30-deg diamond (still improving) -> orbit 2 MUST keep SAME str_r+rot_l direction (no flip!).
    # Frame 4: flat 0-deg at (275, 391) (dx=+6, dy=+6 <= 8.0) -> LOCKS cleanly!
    f_dx_big = _make_rotated_red_cube_jpeg(cx=350, cy=411, size=80, angle_deg=0.0)
    f_diam1 = _make_rotated_red_cube_jpeg(cx=280, cy=398, size=80, angle_deg=40.0)
    f_diam2 = _make_rotated_red_cube_jpeg(cx=276, cy=394, size=80, angle_deg=28.0)
    f_flat_ok = _make_rotated_red_cube_jpeg(cx=275, cy=391, size=80, angle_deg=0.0)

    seq = [f_dx_big, f_diam1, f_diam2, f_flat_ok, f_flat_ok, f_flat_ok, f_flat_ok, f_flat_ok, f_flat_ok]
    idx = {'i': 0}

    def frame_provider(_n: int) -> bytes:
        i = min(idx['i'], len(seq) - 1)
        idx['i'] += 1
        return seq[i]

    link = _FakeRobotLink()
    cam = _FakeCameraLink(frame_provider)
    summ = grs.execute_skill(
        mode='pick',
        rig='ras2',
        host='203.0.113.20',
        ssh_target='ras2',
        calibration='fake_cal.json',
        out_dir=tmp_path / 'near_align_monotonic',
        skip_far=True,
        check_battery_fn=lambda _t, _c, _m: 7600,
        set_wb_fn=lambda _t, _c, _m: None,
        adapter_factory=lambda _r, _c: _IdentityAdapter(),
        session_factory=lambda **kw: grs.RobotSession(
            kw['host'], kw['cmd_port'], kw['cam_port'], kw['init_pwm'], kw['s4_cap'],
            kw['do_init'], kw['out_dir'], cap_s=kw['cap_s'], link=link, cam=cam, sleep_fn=lambda _: None,
        ),
    )
    assert summ['finished'] is True
    wheel_rows = [row['wheels'] for row in link.sent_rows if any(abs(w) > 0 for w in row['wheels'])]
    # 1st pulse (for dx=+80, dy=+25): str_r = (+, -, -, +)
    w0 = wheel_rows[0]
    assert w0[0] > 0 and w0[1] < 0 and w0[2] < 0 and w0[3] > 0, f'expected str_r for larger dx, got {w0}'
    # Next 10 pulses = 2 monotonic orbits of (str_r x3 + rot_l x2), ZERO str_l self-cancellation!
    str_l_rows = [w for w in wheel_rows if w[0] < 0 and w[1] > 0 and w[2] > 0 and w[3] < 0]
    assert str_l_rows == []
    rot_l_rows = [w for w in wheel_rows if w[0] < 0 and w[1] > 0 and w[2] < 0 and w[3] > 0]
    assert len(rot_l_rows) == 4


def test_wall_proximity_ignores_scattered_carpet_specks_and_live_ras1():
    assert grs.NEAR_LOCK_DX_PX == 8.0
    assert grs.NEAR_LOCK_DY_PX == 8.0
    assert grs.DIAMOND_FLAT_ERR_DEG == 15.0
    # Synthetic grey carpet with scattered 4x4 dark-green specks in lower left/right (must NOT trigger blocked!).
    im = np.full((480, 640, 3), (55, 55, 55), dtype=np.uint8)
    for y in range(360, 460, 12):
        for x in range(20, 180, 20):
            im[y:y + 4, x:x + 4] = (30, 100, 30)
        for x in range(460, 620, 20):
            im[y:y + 4, x:x + 4] = (30, 100, 30)
    ok, buf = cv2.imencode('.jpg', im)
    assert ok
    prox = grs.analyze_wall_proximity(buf.tobytes())
    assert prox['left_blocked'] is False and prox['right_blocked'] is False and prox['both_blocked'] is False

    # Verify on real ras1 carpet frames from dec31_ras1_blue_to_door12_v2 if present!
    for rel in ('dec31_ras1_blue_to_door12_v2/golden_ras1.jpg', 'dec31_ras1_blue_to_door12_v2/verify_pan_1500.jpg'):
        p = KIT_DIR / 'runs' / rel
        if p.exists():
            pr = grs.analyze_wall_proximity(p.read_bytes())
            assert pr['left_blocked'] is False and pr['right_blocked'] is False and pr['both_blocked'] is False
            assert pr['left_y_max_frac'] < 0.35 and pr['right_y_max_frac'] < 0.35


def test_coarse_to_fine_speed_scaling_and_live_flush(tmp_path: Path):
    """Verify brisk coarse pulses (<=0.40, <=0.15s) when far, precision (0.35) when close, and live 1-frame flush."""
    link = _FakeRobotLink()

    class _LiveClockCam:
        def __init__(self) -> None:
            self.calls = 0
            self.closed = False

        def newest(self):
            self.calls += 1
            # Simulate live camera arrival timestamps (~0.02s ahead of t0) so flush=True discards 1 stale JPEG.
            return ({'t_arrival_laptop': time.monotonic() + 0.02 + 0.005 * self.calls}, f'frame-{self.calls}'.encode())

        def close(self) -> None:
            self.closed = True

    live_cam = _LiveClockCam()
    sleeps: list[float] = []
    session = grs.RobotSession(
        '127.0.0.1',
        8765,
        8766,
        grs.RIG_PRESETS['ras2']['near'],
        s4_cap=2400,
        do_init=False,
        out_dir=tmp_path,
        link=link,
        cam=live_cam,
        sleep_fn=lambda s: sleeps.append(s),
    )
    data = session.frame(wait=0.14, flush=True)
    assert data == b'frame-2'  # frame-1 flushed, fresh frame-2 returned!
    # Coarse pulse (speed=0.40, dur=0.14) allowed; server-rejected (>0.40) or dur (>0.15) refused.
    session.pulse('fwd', n=1, speed=0.40, dur=0.14, gap=0.08)
    with pytest.raises(ValueError, match='unsafe pulse'):
        session.pulse('fwd', n=1, speed=0.42, dur=0.14)
    with pytest.raises(ValueError, match='unsafe pulse'):
        session.pulse('fwd', n=1, speed=0.40, dur=0.16)
    session.close()


def test_blue_connected_glare_fill_synthetic():
    # Synthetic dark-grey carpet + blown-out white top square touching a blue bottom strip
    # PLUS a detached white wall poster elsewhere (must NOT be filled!).
    img = np.full((480, 640, 3), (55, 55, 55), dtype=np.uint8)
    img[20:140, 460:580] = (250, 250, 250)  # detached white poster -> must be ignored
    img[300:380, 220:320] = (250, 250, 250)  # blown-out white cube top (y=300..380)
    img[380:410, 220:320] = (230, 80, 20)    # blue cube side strip (y=380..410)
    ok, buf = cv2.imencode('.jpg', img)
    assert ok
    b = grs.detect_color_raw(buf.tobytes(), color='blue')
    assert b is not None
    # Full cube spans y=300..410 -> cy = 355.0, area ~ 11000 px (not 3000 px at y=395!).
    assert b[0] >= 10000
    assert abs(b[1] - 270.0) <= 2.0
    assert abs(b[2] - 355.0) <= 3.0


def _make_wall_side_jpeg(wall_side: str | None, cube_angle_deg: float | None = None) -> bytes:
    """Neutral dark-grey carpet frame with a synthetic green wall in upper left or right half."""
    img = np.full((480, 640, 3), (55, 55, 55), dtype=np.uint8)
    if wall_side == 'right':
        img[0:220, 340:640] = (40, 150, 40)
    elif wall_side == 'left':
        img[0:220, 0:300] = (40, 150, 40)
    if cube_angle_deg is not None:
        box = cv2.boxPoints(((270.0, 386.0), (80.0, 80.0), float(cube_angle_deg)))
        cv2.fillConvexPoly(img, np.int32(np.round(box)), (20, 20, 235))
    ok, buf = cv2.imencode('.jpg', img)
    assert ok
    return buf.tobytes()


def test_choose_open_orbit_direction_and_wall_safe_diamond_orbit(tmp_path: Path):
    # Green wall on RIGHT -> orbit LEFT ('str_l', 'rot_r') away from wall.
    assert grs.choose_open_orbit_direction(_make_wall_side_jpeg('right')) == ('str_l', 'rot_r')
    # Green wall on LEFT -> orbit RIGHT ('str_r', 'rot_l') away from wall.
    assert grs.choose_open_orbit_direction(_make_wall_side_jpeg('left')) == ('str_r', 'rot_l')
    # No wall (neutral grey carpet) -> default ('str_r', 'rot_l').
    assert grs.choose_open_orbit_direction(_make_wall_side_jpeg(None)) == ('str_r', 'rot_l')

    # End-to-end mocked NEAR_ALIGN with green wall on RIGHT + 45-deg diamond cube: must fire str_l + rot_r!
    diamond_right_wall = _make_wall_side_jpeg('right', cube_angle_deg=45.0)
    flat_right_wall = _make_wall_side_jpeg('right', cube_angle_deg=0.0)
    link = _FakeRobotLink()
    state = {'reads': 0}

    def frame_provider(_n: int) -> bytes:
        state['reads'] += 1
        return diamond_right_wall if state['reads'] == 1 else flat_right_wall

    cam = _FakeCameraLink(frame_provider)
    summ = grs.execute_skill(
        mode='pick',
        rig='ras2',
        host='203.0.113.20',
        ssh_target='ras2',
        calibration='fake_cal.json',
        out_dir=tmp_path / 'wall_safe_orbit',
        skip_far=True,
        check_battery_fn=lambda _t, _c, _m: 7600,
        set_wb_fn=lambda _t, _c, _m: None,
        adapter_factory=lambda _r, _c: _IdentityAdapter(),
        session_factory=lambda **kw: grs.RobotSession(
            kw['host'], kw['cmd_port'], kw['cam_port'], kw['init_pwm'], kw['s4_cap'],
            kw['do_init'], kw['out_dir'], cap_s=kw['cap_s'], link=link, cam=cam, sleep_fn=lambda _: None,
        ),
    )
    assert summ['finished'] is True
    wheel_rows = [row['wheels'] for row in link.sent_rows if any(abs(w) > 0 for w in row['wheels'])]
    # str_l = (-s, s, s, -s), rot_r = (s, -s, s, -s)
    str_l_rows = [w for w in wheel_rows if w[0] < 0 and w[1] > 0 and w[2] > 0 and w[3] < 0]
    rot_r_rows = [w for w in wheel_rows if w[0] > 0 and w[1] < 0 and w[2] > 0 and w[3] < 0]
    assert len(str_l_rows) == 3
    assert len(rot_r_rows) == 2


def test_side_wall_proximity_stop_and_reverse_guard(tmp_path: Path):
    # Right bottom corner wall extends below 0.72 * H -> right_blocked=True -> forces ('str_l', 'rot_r').
    img_r = np.full((480, 640, 3), (55, 55, 55), dtype=np.uint8)
    img_r[120:420, 440:640] = (30, 120, 30)  # right third green wall down to y=420 (> 0.72*480=345.6)
    img_r[0:180, 0:200] = (30, 120, 30)      # distant left wall high up (y <= 180)
    ok, buf_r = cv2.imencode('.jpg', img_r)
    assert ok
    s, r, prox = grs.choose_safe_orbit_direction(buf_r.tobytes())
    assert (s, r) == ('str_l', 'rot_r')
    assert prox['right_blocked'] is True and prox['left_blocked'] is False

    # Both bottom-left AND bottom-right corners jammed with close green walls -> both_blocked -> NO orbit pulses!
    img_both = np.full((480, 640, 3), (55, 55, 55), dtype=np.uint8)
    img_both[100:430, 0:190] = (30, 120, 30)
    img_both[100:430, 450:640] = (30, 120, 30)
    box = cv2.boxPoints(((270.0, 386.0), (80.0, 80.0), 45.0))
    cv2.fillConvexPoly(img_both, np.int32(np.round(box)), (20, 20, 235))
    ok2, buf_both = cv2.imencode('.jpg', img_both)
    assert ok2
    _, _, prox_both = grs.choose_safe_orbit_direction(buf_both.tobytes())
    assert prox_both['both_blocked'] is True

    link = _FakeRobotLink()
    cam = _FakeCameraLink(lambda _n: buf_both.tobytes())
    summ = grs.execute_skill(
        mode='pick',
        rig='ras2',
        host='203.0.113.20',
        ssh_target='ras2',
        calibration='fake_cal.json',
        out_dir=tmp_path / 'both_walls_stop_orbit',
        skip_far=True,
        check_battery_fn=lambda _t, _c, _m: 7600,
        set_wb_fn=lambda _t, _c, _m: None,
        adapter_factory=lambda _r, _c: _IdentityAdapter(),
        session_factory=lambda **kw: grs.RobotSession(
            kw['host'], kw['cmd_port'], kw['cam_port'], kw['init_pwm'], kw['s4_cap'],
            kw['do_init'], kw['out_dir'], cap_s=kw['cap_s'], link=link, cam=cam, sleep_fn=lambda _: None,
        ),
    )
    assert summ['finished'] is True
    # Must NOT have fired any strafe/orbit wheel pulses when both side walls are close!
    wheel_rows = [row['wheels'] for row in link.sent_rows if any(abs(w) > 0 for w in row['wheels'])]
    assert wheel_rows == []


def test_detect_carpet_doorway_gap_synthetic_and_live():
    # Synthetic doorway: dark green walls on left & right, continuous grey carpet in center gap.
    im_door = np.full((480, 640, 3), (95, 95, 95), dtype=np.uint8)
    im_door[0:280, 0:110] = (20, 95, 20)
    im_door[0:290, 440:640] = (20, 95, 20)
    ok, buf_door = cv2.imencode('.jpg', im_door)
    assert ok
    gap = grs.detect_carpet_doorway_gap(buf_door.tobytes())
    assert gap is not None
    assert 95 <= gap['x0'] <= 120 and 430 <= gap['x1'] <= 450
    assert gap['width_px'] >= 300 and gap['carpet_frac'] >= 0.9

    # Synthetic solid green wall with hanging white A4 poster -> MUST return None!
    im_poster = np.full((480, 640, 3), (95, 95, 95), dtype=np.uint8)
    im_poster[40:380, 0:640] = (20, 95, 20)
    im_poster[170:370, 180:330] = (248, 248, 248)  # white A4 sheet
    ok2, buf_poster = cv2.imencode('.jpg', im_poster)
    assert ok2
    assert grs.detect_carpet_doorway_gap(buf_poster.tobytes()) is None

    # Verify directly on REAL live arena frames if present!
    live_door = KIT_DIR / 'runs' / 'relay_b1_ras2_blue_pick6' / 'probes' / 'seg-000-survey-pan-1500-0.jpg'
    if live_door.exists():
        g_live = grs.detect_carpet_doorway_gap(live_door.read_bytes())
        assert g_live is not None, 'failed to detect real Doorway 2|1 gap'
        assert 50 <= g_live['x0'] <= 110 and 420 <= g_live['x1'] <= 480
        assert g_live['width_px'] >= 300 and g_live['carpet_frac'] >= 0.9

    live_poster = KIT_DIR / 'runs' / 'ras2_arena_check' / 'wall_pan_1500.jpg'
    if live_poster.exists():
        assert grs.detect_carpet_doorway_gap(live_poster.read_bytes()) is None

    # Synthetic upper-wall step-down doorway (opposite room's green wall visible through gap).
    im_step = np.full((480, 640, 3), (245, 245, 245), dtype=np.uint8)  # white ceiling
    im_step[380:480, :] = (95, 95, 95)                                  # grey carpet
    im_step[50:420, 0:150] = (20, 95, 20)                               # tall left foreground wall
    im_step[160:380, 150:470] = (20, 95, 20)                            # lower distant room green wall
    im_step[60:420, 470:640] = (20, 95, 20)                             # tall right foreground wall
    ok3, buf_step = cv2.imencode('.jpg', im_step)
    assert ok3
    g_step = grs.detect_carpet_doorway_gap(buf_step.tobytes())
    assert g_step is not None and g_step['method'] == 'upper_wall_step_down'
    assert 135 <= g_step['x0'] <= 165 and 455 <= g_step['x1'] <= 485

    # Verify upper-wall step-down directly on REAL live carry_wall doorway frames!
    ras1_door = KIT_DIR / 'runs' / 'relay_ras1_red_door_1' / 'doorway_standoff.jpg'
    if ras1_door.exists():
        g_r1 = grs.detect_carpet_doorway_gap(ras1_door.read_bytes())
        assert g_r1 is not None and g_r1['method'] == 'upper_wall_step_down'
        assert g_r1['width_px'] >= 300 and abs(g_r1['dx_px']) <= 60.0

    ras2_door = KIT_DIR / 'runs' / 'relay_b1_ras2_blue_door_4' / 'doorway_ready.jpg'
    if ras2_door.exists():
        g_r2 = grs.detect_carpet_doorway_gap(ras2_door.read_bytes())
        assert g_r2 is not None and g_r2['method'] == 'upper_wall_step_down'
        assert g_r2['width_px'] >= 200 and abs(g_r2['dx_px']) <= 60.0


def test_mocked_pick_and_door_place_carpet_detector_and_skip_pick(tmp_path: Path):
    """Default --door-detector carpet stays on server (no kill -TERM), approaches doorway, soft-places."""
    wb_calls: list[str | int] = []
    kill_called = []
    link = _FakeRobotLink()

    red_jpeg = _make_red_cube_jpeg(cx=270, cy=386, size=90)
    # Far doorway (width=200 px, centered) -> Close doorway (width=360 px >= 340 px, centered).
    def _make_door(width_px: int, cx: int = 320) -> bytes:
        im = np.full((480, 640, 3), (95, 95, 95), dtype=np.uint8)
        x0 = max(25, cx - width_px // 2)
        x1 = min(615, cx + width_px // 2)
        im[0:280, 0:x0] = (20, 95, 20)
        im[0:280, x1:640] = (20, 95, 20)
        ok, buf = cv2.imencode('.jpg', im)
        assert ok
        return buf.tobytes()

    door_far = _make_door(200)
    door_close = _make_door(360)
    state = {'door_reads': 0}

    def frame_provider(_n: int) -> bytes:
        if not wb_calls or wb_calls[-1] == 3800:
            return red_jpeg
        state['door_reads'] += 1
        return door_far if state['door_reads'] <= 2 else door_close

    cam = _FakeCameraLink(frame_provider)
    out_dir = tmp_path / 'carpet_door_mock'
    summ = grs.execute_skill(
        mode='pick-and-door-place',
        rig='ras2',
        host='203.0.113.20',
        ssh_target='ras2',
        calibration='fake_cal.json',
        door_detector='carpet',
        out_dir=out_dir,
        skip_far=True,
        check_battery_fn=lambda _t, _c, _m: 7600,
        set_wb_fn=lambda _t, _c, m: wb_calls.append(m),
        stop_server_fn=lambda _t, _c: kill_called.append(True),
        adapter_factory=lambda _r, _c: _IdentityAdapter(),
        session_factory=lambda **kw: grs.RobotSession(
            kw['host'], kw['cmd_port'], kw['cam_port'], kw['init_pwm'], kw['s4_cap'],
            kw['do_init'], kw['out_dir'], cap_s=kw['cap_s'], link=link, cam=cam, sleep_fn=lambda _: None,
        ),
    )

    assert summ['finished'] is True
    assert summ['door_detector'] == 'carpet'
    assert summ['wb_restored'] is True
    assert wb_calls == [3800, 'auto']
    assert kill_called == []  # stayed on masterpi_robot_server.py!
    assert len(link.init_calls) == 1
    assert summ['door_place']['detector'] == 'carpet'
    assert summ['door_place']['aligned_gap']['width_px'] >= 340
    assert (out_dir / 'doorway_aligned.jpg').exists()
    assert (out_dir / 'post_place_doorway.jpg').exists()

    # Verify ZERO blind back-wall retreats during approach, and bounded short post-place back pulses to clear doorway!
    s1_vals = [row['pwm']['1'] for row in link.sent_rows]
    first_closed = next(i for i, v in enumerate(s1_vals) if v <= 1700)
    reopen_idx = next(i for i in range(first_closed + 1, len(s1_vals)) if s1_vals[i] > 1700)
    approach_backs = [row for row in link.sent_rows[first_closed:reopen_idx] if all(w < 0 for w in row['wheels'])]
    assert approach_backs == []
    post_backs = [row for row in link.sent_rows[reopen_idx:] if all(w < 0 for w in row['wheels'])]
    assert 2 <= len(post_backs) <= 4 and all(max(r['duration_s']) <= 0.09 for r in post_backs)

    # Also test --skip-pick --handoff-pose with pick-and-door-place --door-detector carpet (ZERO init_servos!).
    link2 = _FakeRobotLink()
    cam2 = _FakeCameraLink(lambda _n: door_close)
    out_dir2 = tmp_path / 'carpet_door_skip_pick'
    summ2 = grs.execute_skill(
        mode='pick-and-door-place',
        rig='ras2',
        host='203.0.113.20',
        ssh_target='ras2',
        door_detector='carpet',
        skip_pick=True,
        handoff_pose_json='{"1":1480,"3":650,"4":2000,"5":1950,"6":1500}',
        out_dir=out_dir2,
        check_battery_fn=lambda _t, _c, _m: 7600,
        set_wb_fn=lambda _t, _c, _m: None,
        session_factory=lambda **kw: grs.RobotSession(
            kw['host'], kw['cmd_port'], kw['cam_port'], kw['init_pwm'], kw['s4_cap'],
            kw['do_init'], kw['out_dir'], cap_s=kw['cap_s'], link=link2, cam=cam2, sleep_fn=lambda _: None,
        ),
    )
    assert summ2['finished'] is True
    assert len(link2.init_calls) == 0
    assert (out_dir2 / 'post_place_doorway.jpg').exists()


def test_verify_pan_hold_shadowed_held_green_fallback():
    """Verify shadowed held green cube passes verify_pan_hold while keeping wall rejection strict."""
    # 1. Synthetic shadowed held green cube at bottom edge (H=80, S=240, V=125 < v_min=155).
    hsv = np.zeros((480, 640, 3), dtype=np.uint8)
    hsv[:, :] = (0, 0, 120)  # grey carpet
    hsv[456:480, 291:534] = (80, 240, 125)
    bgr_1250 = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    bgr_1500 = bgr_1250.copy()
    ok1, buf1 = cv2.imencode('.jpg', bgr_1250)
    ok2, buf2 = cv2.imencode('.jpg', bgr_1500)
    assert ok1 and ok2
    j1, j2 = buf1.tobytes(), buf2.tobytes()

    # Regular detect_color_raw stays strict (V >= 155) for FAR/NEAR wall safety!
    assert grs.detect_color_raw(j1, color='green') is None
    # verify_pan_hold triggers shadowed bottom-edge fallback and passes with ~0 px shift!
    held, info = grs.verify_pan_hold(j1, j2, color='green')
    assert held is True
    assert info['shadow_fallback'] is True
    assert info['shift_px'] < 5.0

    # 2. Synthetic shadowed green wall extending above 0.80*H (y=100 to 480) MUST be rejected.
    hsv_wall = np.zeros((480, 640, 3), dtype=np.uint8)
    hsv_wall[:, :] = (0, 0, 120)
    hsv_wall[100:480, 100:540] = (80, 210, 125)
    _, wbuf = cv2.imencode('.jpg', cv2.cvtColor(hsv_wall, cv2.COLOR_HSV2BGR))
    held_wall, wall_info = grs.verify_pan_hold(wbuf.tobytes(), wbuf.tobytes(), color='green')
    assert held_wall is False
    assert wall_info['blob_1250'] is None

    # 3. Live regression check on ugrp1 ACT green hold frames when present on disk.
    live_dir = Path(__file__).resolve().parent / 'runs' / 'dec31_ugrp1_act_green_id0_v2'
    p1250 = live_dir / 'verify_pan_1250.jpg'
    p1500 = live_dir / 'verify_pan_1500.jpg'
    if p1250.exists() and p1500.exists():
        held_live, live_info = grs.verify_pan_hold(p1250.read_bytes(), p1500.read_bytes(), color='green')
        assert held_live is True
        assert live_info['shadow_fallback'] is True
        assert live_info['shift_px'] < 5.0


def test_far_nose_probe_waits_for_near_settle(tmp_path):
    """Verify FAR_NOSE_PROBE waits >= 0.45s after moving FAR->NEAR before probing (#392)."""
    preset = grs.RIG_PRESETS['ugrp1']
    empty_jpg = _make_blank_green_jpeg()
    cube_jpg = _make_colored_cube_jpeg((40, 220, 40), cx=320, cy=365, size=80)
    sleeps: list[float] = []
    # 5 pan_order scans + 1 FAR_RECHECK_1500 return empty, then 7th frame (FAR_NOSE_PROBE) sees cube!
    n_empty = len(preset['pan_order']) + 1
    link = _FakeRobotLink()
    cam = _FakeCameraLink(lambda n: empty_jpg if n <= n_empty else cube_jpg)
    session = grs.RobotSession(
        '127.0.0.1', 8765, 8766, preset['far'], preset['s4_cap'],
        True, tmp_path, cap_s=60, link=link, cam=cam, sleep_fn=lambda s: sleeps.append(s),
    )
    grs._run_far_search_and_approach(session, _IdentityAdapter(), preset, 'ugrp1', color='green')
    # Last sleep before FAR_NOSE_PROBE frame must be >= 0.45s (and settle >= 0.35s right before it).
    assert sleeps[-1] >= 0.45
    assert sleeps[-2] >= 0.35
    assert session.pwm['3'] == preset['near']['3']
    assert session.pwm['4'] == preset['near']['4']
    session.close()


def test_wall_contact_stall_stops_hammering(tmp_path):
    """Verify 3 stalled same-direction pulses stop wall hammering, substitute rot, and abort cleanly (#396/#397)."""
    # 1. Unit check on rolling-window WallContactStallTracker (even after an initial good move!).
    tracker = grs.WallContactStallTracker()
    tracker.record_before_pulse('str_l', 250.0, 365.0)
    assert tracker.check_after_pulse(275.0, 365.0)[0] is False  # good +25 px move
    for cx_after in (275.5, 275.5, 276.0):
        tracker.record_before_pulse('str_l', cx_after - 0.5, 365.0)
        stalled, prog, sdir = tracker.check_after_pulse(cx_after, 365.0)
    assert stalled is True
    assert sdir == 'str_l'
    assert prog < 4.0
    assert 'str_l' in tracker.blocked_dirs

    # 2. End-to-end NEAR_ALIGN with a stationary cube on grey carpet (dx=-35 -> str_l jammed against invisible rear/side wall):
    # Must fire at most 3 str_l pulses (never hammering!), cap stiction boost to <= +0.01s,
    # substitute gentle rot_l, then abort cleanly with WallContactStallError when rot_l also stalls!
    preset = grs.RIG_PRESETS['ugrp1']
    carpet_im = np.full((480, 640, 3), (120, 120, 120), dtype=np.uint8)
    cx0, cy0 = int(preset['target_cx'] - 35), int(preset['target_cy'])
    carpet_im[cy0 - 40:cy0 + 40, cx0 - 40:cx0 + 40] = (40, 220, 40)
    ok_c, buf_c = cv2.imencode('.jpg', carpet_im)
    assert ok_c
    stuck_cube_jpg = buf_c.tobytes()
    link = _FakeRobotLink()
    cam = _FakeCameraLink(lambda _n: stuck_cube_jpg)
    out_dir = tmp_path / 'stall_test'
    summ = grs.execute_skill(
        mode='pick',
        rig='ugrp1',
        color='green',
        host='203.0.113.30',
        ssh_target='ugrp1',
        calibration='fake_cal.json',
        skip_far=True,
        out_dir=out_dir,
        check_battery_fn=lambda _t, _c, _m: 7500,
        set_wb_fn=lambda _t, _c, _m: None,
        adapter_factory=lambda _r, _c: _IdentityAdapter(),
        session_factory=lambda **kw: grs.RobotSession(
            kw['host'], kw['cmd_port'], kw['cam_port'], kw['init_pwm'], kw['s4_cap'],
            kw['do_init'], kw['out_dir'], cap_s=kw['cap_s'], link=link, cam=cam, sleep_fn=lambda _: None,
        ),
    )
    assert summ['finished'] is False
    assert summ['abort_reason'] == 'wall_contact_stall'
    wheel_rows = [r for r in link.sent_rows if any(w != 0.0 for w in r['wheels'])]
    # Classify wheel commands: str_l = (-,+,+,-), rot_l = (-,+,-,+)
    str_l_rows = [r for r in wheel_rows if r['wheels'][0] < 0 and r['wheels'][1] > 0 and r['wheels'][2] > 0 and r['wheels'][3] < 0]
    rot_l_rows = [r for r in wheel_rows if r['wheels'][0] < 0 and r['wheels'][1] > 0 and r['wheels'][2] < 0 and r['wheels'][3] > 0]
    assert len(str_l_rows) == 3  # stopped immediately after 3 stalled pulses!
    assert len(rot_l_rows) == 3  # substituted gentle rot_l, then aborted cleanly when rot_l stalled!
    # Stiction boost capped at +0.01s (base_dur=0.06 -> max 0.07s, NEVER 0.09s!).
    assert all(max(r['duration_s']) <= 0.071 for r in str_l_rows)


def test_near_align_side_wall_blocks_strafe(tmp_path):
    """Verify NEAR_ALIGN checks analyze_wall_proximity before str_l/str_r and never strafes into a visible wall (#397)."""
    # Left side wall extending down to bottom-left (y_max_frac > 0.72) + red cube at dx=-35 -> must substitute rot_l!
    preset = grs.RIG_PRESETS['ras2']
    wall_left_img = np.full((480, 640, 3), (120, 120, 120), dtype=np.uint8)
    wall_left_img[40:460, 0:180] = (40, 90, 30)  # close left dark-green wall panel -> left_blocked=True!
    cx = int(preset['target_cx'] - 35)
    cy = int(preset['target_cy'])
    wall_left_img[cy - 30:cy + 30, cx - 30:cx + 30] = (20, 20, 230)
    ok, buf = cv2.imencode('.jpg', wall_left_img)
    assert ok
    left_blocked_jpg = buf.tobytes()
    centered_jpg = _make_red_cube_jpeg(cx=int(preset['target_cx']), cy=int(preset['target_cy']), size=70)

    link = _FakeRobotLink()
    # First frame triggers side-wall check (substitutes rot_l), second frame is locked!
    cam = _FakeCameraLink(lambda n: left_blocked_jpg if n <= 1 else centered_jpg)
    session = grs.RobotSession(
        '127.0.0.1', 8765, 8766, preset['near'], preset['s4_cap'],
        True, tmp_path, cap_s=60, link=link, cam=cam, sleep_fn=lambda _: None,
    )
    grs.run_stage1_pick(session, _IdentityAdapter(), 'ras2', color='red', skip_far=True, skip_hold_check=True)
    wheel_rows = [r for r in link.sent_rows if any(w != 0.0 for w in r['wheels'])]
    str_l_rows = [r for r in wheel_rows if r['wheels'][0] < 0 and r['wheels'][1] > 0 and r['wheels'][2] > 0 and r['wheels'][3] < 0]
    rot_l_rows = [r for r in wheel_rows if r['wheels'][0] < 0 and r['wheels'][1] > 0 and r['wheels'][2] < 0 and r['wheels'][3] > 0]
    assert len(str_l_rows) == 0  # NEVER strafed into visible left wall!
    assert len(rot_l_rows) >= 1  # substituted gentle rot_l!
    session.close()


def test_sign_found_pan_last_dx_sign(tmp_path):
    """Verify found_pan < 1500 initializes last_dx = +100 (rot_r) instead of panned frame's negative dx (#395 Bug A)."""
    # Place AprilTag ID 2 on the LEFT edge of the frame (dx < 0) when seen at pan=1250 (right pan!).
    # After Phase C fails to see it at pan=1500, Phase D edge_recover MUST rotate rot_r (toward pan=1250), NOT rot_l!
    preset = grs.RIG_PRESETS['ras2']
    # ras2 pan_order starts with [1500, 1250, ...]: frame 1 (pan=1500) blank, frame 2 (pan=1250) shows ID 2 on left side (dx < 0)!
    # Phase C does 18 blank frames; then Phase D step 0 sees blank -> edge_recover MUST pulse rot_r; step 1 sees close centered ID 2!
    blank_safe = _make_blank_green_jpeg()
    # Make blank_safe NOT front_blocked (grey carpet + bright sky strip so wall clearance is False).
    im_safe = np.full((480, 640, 3), 120, dtype=np.uint8)
    im_safe[:60, :] = 245
    _, buf_safe = cv2.imencode('.jpg', im_safe)
    safe_blank_jpg = buf_safe.tobytes()

    # Build marker at left of image (cx ~ 120, dx = -200!) for pan=1250 detection, and centered large marker for arrival.
    tag_left_jpg = _make_aruco_frame_jpeg(2, marker_size=70, cx=120, cy=240, dict_name='apriltag36h11')
    tag_arrived_jpg = _make_aruco_frame_jpeg(2, marker_size=110, cx=320, cy=240, dict_name='apriltag36h11')

    # Frame schedule:
    # 1: pan=1500 -> blank
    # 2: pan=1250 -> tag_left_jpg (found_pan=1250, raw panned dx ~ -200!)
    # 3..20: Phase C (18 frames) -> blank
    # 21: Phase D step 0 -> blank (triggers edge_recover!)
    # 22+: Phase D step 1 -> tag_arrived_jpg (locks & places!)
    def frame_fn(n: int) -> bytes:
        if n == 2:
            return tag_left_jpg
        if n >= 22:
            return tag_arrived_jpg
        return safe_blank_jpg

    link = _FakeRobotLink()
    cam = _FakeCameraLink(frame_fn)
    handoff = {**preset['verify_closed'], '1': 1480}
    session = grs.RobotSession(
        '127.0.0.1', 8765, 8766, handoff, preset['s4_cap'],
        False, tmp_path, cap_s=60, link=link, cam=cam, sleep_fn=lambda _: None,
    )
    session.lock_gripper_for_carry()
    res = grs.run_stage2_sign_place(session, 'ras2', 2, 'right', marker_dict='apriltag36h11')
    assert res['sign'] == 2
    wheel_rows = [r for r in link.sent_rows if any(w != 0.0 for w in r['wheels'])]
    # Phase C pulses (18 rot_r) + Phase D step 0 edge_recover pulse (index 18) MUST be rot_r (+,-,+,-), NEVER rot_l!
    edge_row = wheel_rows[18]
    assert edge_row['wheels'][0] > 0 and edge_row['wheels'][1] < 0 and edge_row['wheels'][2] > 0 and edge_row['wheels'][3] < 0
    session.close()


def test_front_wall_clearance_on_sign2_lost(tmp_path):
    """Verify analyze_front_wall_clearance catches nose-to-wall frames and triggers pre-spin backoff (#394/#397/#398)."""
    # 1. Synthetic dark-green wall filling frame (nose-to-wall) -> front_blocked = True
    wall_im = np.full((480, 640, 3), (45, 75, 25), dtype=np.uint8)  # dark green wall
    _, wbuf = cv2.imencode('.jpg', wall_im)
    clr_wall = grs.analyze_front_wall_clearance(wbuf.tobytes())
    assert clr_wall['front_blocked'] is True

    # 2. Synthetic safe open room (bright ceiling + grey carpet, small wall strip) -> front_blocked = False
    safe_im = np.full((480, 640, 3), (125, 120, 120), dtype=np.uint8)
    safe_im[:80, :] = (240, 240, 240)
    safe_im[80:220, :] = (45, 75, 25)
    # Add realistic carpet texture so Laplacian variance is high
    rng = np.random.default_rng(7)
    safe_im[220:, :] = np.clip(safe_im[220:, :].astype(int) + rng.integers(-25, 26, safe_im[220:, :].shape), 0, 255).astype(np.uint8)
    _, sbuf = cv2.imencode('.jpg', safe_im)
    clr_safe = grs.analyze_front_wall_clearance(sbuf.tobytes())
    assert clr_safe['front_blocked'] is False

    # 3. Live regression checks when sweep artifacts exist on disk.
    runs = Path(__file__).resolve().parent / 'runs'
    for rel, expected in [
        ('dec31_sweep_ras2_act_red/sign2_lost.jpg', True),
        ('dec31_sweep_ras1_act_blue_v2/sign1_not_found.jpg', True),
        ('dec31_ras2_reinsert_check/wall_check.jpg', False),
    ]:
        p = runs / rel
        if p.exists():
            clr_live = grs.analyze_front_wall_clearance(p.read_bytes())
            assert clr_live['front_blocked'] is expected, (rel, clr_live)

    # 4. Pre-spin backoff in SIGN_SCAN: when pan sweep misses and front_blocked=True, backs up 1 pulse and finds tag!
    preset = grs.RIG_PRESETS['ras1']
    tag_arrived_jpg = _make_aruco_frame_jpeg(1, marker_size=110, cx=320, cy=240, dict_name='apriltag36h11')
    n_pan = len(preset['pan_order'])
    # Frames 1..n_pan: pan sweep misses (wall_im), Frame n_pan+1: _clear_front_wall_before_spin sees wall_im -> backs 1 pulse!
    # Frame n_pan+2: after 1 back pulse, tag_arrived_jpg appears -> skips spinning and places cleanly!
    link = _FakeRobotLink()
    cam = _FakeCameraLink(lambda n: wbuf.tobytes() if n <= n_pan + 1 else tag_arrived_jpg)
    handoff = {**preset['verify_closed'], '1': 1480}
    session = grs.RobotSession(
        '127.0.0.1', 8765, 8766, handoff, preset['s4_cap'],
        False, tmp_path, cap_s=60, link=link, cam=cam, sleep_fn=lambda _: None,
    )
    session.lock_gripper_for_carry()
    res = grs.run_stage2_sign_place(session, 'ras1', 1, 'left', marker_dict='apriltag36h11')
    assert res['sign'] == 1
    wheel_rows = [r for r in link.sent_rows if any(w != 0.0 for w in r['wheels'])]
    # First wheel command must be a gentle 'back' pulse to clear the front wall before spinning!
    assert all(w < 0 for w in wheel_rows[0]['wheels'])
    assert max(wheel_rows[0]['duration_s']) <= 0.08
    session.close()


def test_near_align_raw_upper_half_creeps_fwd(tmp_path):
    """When warped NEAR misses but raw sees cube in upper half (cy < 240), creep fwd instead of backing (#425/#426)."""
    preset = grs.RIG_PRESETS['ugrp1']
    assert preset['far_stop_cy'] == 435.0

    # Build a safe grey-carpet image with a bright green cube at top-center (cx=300, cy=60 < 240).
    rng = np.random.default_rng(11)
    top_im = np.full((480, 640, 3), (120, 120, 120), dtype=np.uint8)
    top_im = np.clip(top_im.astype(int) + rng.integers(-20, 21, top_im.shape), 0, 255).astype(np.uint8)
    top_im[25:95, 265:335] = (40, 225, 40)
    _, top_buf = cv2.imencode('.jpg', top_im)
    top_cube_jpg = top_buf.tobytes()

    locked_im = np.full((480, 640, 3), (120, 120, 120), dtype=np.uint8)
    cx_t, cy_t = int(preset['target_cx']), int(preset['target_cy'])
    locked_im[cy_t - 40:cy_t + 40, cx_t - 40:cx_t + 40] = (40, 225, 40)
    _, lock_buf = cv2.imencode('.jpg', locked_im)
    locked_jpg = lock_buf.tobytes()

    # Adapter crops top 120 px (simulating ugrp1 zoomed f_real=420 warp clipping y=25..95 out of warped FOV!).
    class _TopCropAdapter:
        def transform_frame(self, jpeg_bytes: bytes) -> bytes:
            im = cv2.imdecode(np.frombuffer(jpeg_bytes, np.uint8), cv2.IMREAD_COLOR)
            im[:120, :] = (120, 120, 120)
            _, b = cv2.imencode('.jpg', im)
            return b.tobytes()

    link = _FakeRobotLink()
    # Frame 1 & 2: cube in upper half of raw (warped=None) -> MUST creep fwd, NEVER back!
    # Frame 3+: cube enters warped NEAR lock -> finishes cleanly!
    cam = _FakeCameraLink(lambda n: top_cube_jpg if n <= 2 else locked_jpg)
    session = grs.RobotSession(
        '127.0.0.1', 8765, 8766, preset['near'], preset['s4_cap'],
        True, tmp_path, cap_s=60, link=link, cam=cam, sleep_fn=lambda _: None,
    )
    grs.run_stage1_pick(session, _TopCropAdapter(), 'ugrp1', color='green', skip_far=True, skip_hold_check=True)
    wheel_rows = [r for r in link.sent_rows if any(w != 0.0 for w in r['wheels'])]
    assert len(wheel_rows) == 2
    assert all(all(w > 0 for w in r['wheels']) for r in wheel_rows)  # BOTH pulses are gentle fwd!
    session.close()

    # Live regression check on Trial 1 failing frame when present on disk.
    reg_jpg = (
        Path(__file__).resolve().parent
        / 'runs'
        / 'live_3r_act_20261231_bugged_attempts'
        / '20261231T103239_cmas_3r_none_nemotron'
        / 'r1_s0_ugrp1'
        / 'near_not_found.jpg'
    )
    if reg_jpg.exists():
        raw_b = grs.detect_color_raw(reg_jpg.read_bytes(), color='green')
        assert raw_b is not None and raw_b[2] < 240.0, raw_b


def test_door_approach_lost_gap_backs_pans_and_saves_frames(tmp_path, monkeypatch):
    """DOOR_APPROACH caps blind lost rot to <=2, backs+pan-rescans, guards front wall, saves door_lost_step*.jpg (#429)."""
    preset = grs.RIG_PRESETS['ugrp1']
    # Open safe blank frame (not front-blocked).
    safe_im = np.full((480, 640, 3), (125, 120, 120), dtype=np.uint8)
    safe_im[:80, :] = (240, 240, 240)
    rng = np.random.default_rng(13)
    safe_im[220:, :] = np.clip(safe_im[220:, :].astype(int) + rng.integers(-25, 26, safe_im[220:, :].shape), 0, 255).astype(np.uint8)
    _, sbuf = cv2.imencode('.jpg', safe_im)
    safe_jpg = sbuf.tobytes()

    calls = {'n': 0}

    def fake_gap(_img, allow_partial: bool = False):
        calls['n'] += 1
        # Pan step 1 sees centered gap, then ALL approach/rescan frames lose it!
        if calls['n'] == 1:
            return {'method': 'carpet_gap', 'x0': 270, 'x1': 370, 'cx': 320.0, 'width_px': 100, 'dx_px': 10.0}
        return None

    monkeypatch.setattr(grs, 'detect_carpet_doorway_gap', fake_gap)
    link = _FakeRobotLink()
    cam = _FakeCameraLink(lambda _: safe_jpg)
    handoff = {**preset['verify_closed'], '1': 1480}
    session = grs.RobotSession(
        '127.0.0.1', 8765, 8766, handoff, preset['s4_cap'],
        False, tmp_path, cap_s=60, link=link, cam=cam, sleep_fn=lambda _: None,
    )
    session.lock_gripper_for_carry()
    with pytest.raises(RuntimeError, match='lost carpet doorway gap'):
        grs.run_stage2_carpet_door_place(session, 'ugrp1', 'right')
    wheel_rows = [r for r in link.sent_rows if any(w != 0.0 for w in r['wheels'])]
    rot_rows = [r for r in wheel_rows if r['wheels'][0] * r['wheels'][1] < 0]
    back_rows = [r for r in wheel_rows if all(w < 0 for w in r['wheels'])]
    assert len(rot_rows) <= 6, f'blind lost rotations exceeded cap of 6: {len(rot_rows)}'
    assert len(back_rows) >= 1, 'expected back pulse during lost-gap recovery'
    assert (tmp_path / 'door_lost_step0.jpg').exists()
    assert (tmp_path / 'doorway_lost.jpg').exists()
    session.close()


def test_far_search_raw_fallback_and_360_spin(tmp_path):
    """FAR_SEARCH falls back to detect_color_raw (ugrp1 bottom-edge pan_2250.jpg) & 360 chassis spin (#435)."""
    pan_jpg = Path(__file__).resolve().parent / 'fixtures/ugrp1_green_pan_2250.jpg'
    if pan_jpg.exists():
        br = grs.detect_color_raw(pan_jpg.read_bytes(), color='green')
        assert br is not None and br[0] >= 1000 and br[2] >= 420.0, br

    preset = grs.RIG_PRESETS['ugrp1']
    # Bottom-edge green cube cropped out by adapter warp -> detect_warped returns None, detect_color_raw finds it!
    raw_im = np.full((480, 640, 3), (120, 120, 120), dtype=np.uint8)
    raw_im[430:478, 290:350] = (40, 225, 40)
    _, raw_buf = cv2.imencode('.jpg', raw_im)
    raw_cube_jpg = raw_buf.tobytes()

    blank_im = np.full((480, 640, 3), (120, 120, 120), dtype=np.uint8)
    blank_im[:80, :] = (240, 240, 240)
    _, blank_buf = cv2.imencode('.jpg', blank_im)
    blank_jpg = blank_buf.tobytes()

    class _AlwaysBlankWarp:
        def transform_frame(self, _b: bytes) -> bytes:
            return blank_jpg

    # Case 1: Found on pan=2250 via raw fallback -> rotates rot_l then switches straight to NEAR!
    link = _FakeRobotLink()
    n_pan = len(preset['pan_order'])
    idx_2250 = preset['pan_order'].index(2250) + 1
    cam = _FakeCameraLink(lambda n: raw_cube_jpg if n >= idx_2250 else blank_jpg)
    session = grs.RobotSession(
        '127.0.0.1', 8765, 8766, preset['far'], preset['s4_cap'],
        True, tmp_path / 'raw_fb', cap_s=60, link=link, cam=cam, sleep_fn=lambda _: None,
    )
    grs._run_far_search_and_approach(session, _AlwaysBlankWarp(), preset, 'ugrp1', color='green')
    assert session.pwm['3'] == preset['near']['3']
    session.close()

    # Case 2: Missed all 7 pans + recheck + nose probe -> 360 spin finds cube on spin #2!
    link2 = _FakeRobotLink()
    cam2 = _FakeCameraLink(lambda n: raw_cube_jpg if n >= n_pan + 4 else blank_jpg)
    session2 = grs.RobotSession(
        '127.0.0.1', 8765, 8766, preset['far'], preset['s4_cap'],
        True, tmp_path / 'spin360', cap_s=60, link=link2, cam=cam2, sleep_fn=lambda _: None,
    )
    grs._run_far_search_and_approach(session2, _AlwaysBlankWarp(), preset, 'ugrp1', color='green')
    wheel_rows = [r for r in link2.sent_rows if any(w != 0.0 for w in r['wheels'])]
    assert any(r['wheels'][0] < 0 and r['wheels'][1] > 0 for r in wheel_rows)  # rot_l spin pulses
    assert session2.pwm['3'] == preset['near']['3']
    session2.close()


def test_b1_ras1_opposite_door_preturn_and_direction_pan(tmp_path):
    """Verify ras1 pre-turns away from entry doorway before locking exit doorway (B1) + 4-pulse retreat (B6)."""
    # Build a synthetic centered wide carpet doorway (width >= 360) with safe sky so front_blocked=False.
    rng = np.random.default_rng(19)
    door_im = np.full((480, 640, 3), (125, 120, 120), dtype=np.uint8)
    door_im[:75, :] = (242, 242, 242)
    door_im[75:430, :120] = (40, 90, 30)   # left green jamb
    door_im[75:430, 520:] = (40, 90, 30)   # right green jamb
    door_im[260:, 120:520] = np.clip(
        door_im[260:, 120:520].astype(int) + rng.integers(-22, 23, door_im[260:, 120:520].shape), 0, 255
    ).astype(np.uint8)
    _, dbuf = cv2.imencode('.jpg', door_im)
    door_jpg = dbuf.tobytes()

    # Even though frame 1 ALREADY shows the entry doorway (door_jpg), ras1 MUST pre-turn at least 4 rot_r
    # pulses first (ignoring the entry doorway on steps 0..3!) before accepting the opposite doorway!
    preset = grs.RIG_PRESETS['ras1']
    link = _FakeRobotLink()
    cam = _FakeCameraLink(lambda _n: door_jpg)
    handoff = {**preset['verify_closed'], '1': 1480}
    session = grs.RobotSession(
        '127.0.0.1', 8765, 8766, handoff, preset['s4_cap'],
        False, tmp_path / 'ras1_b1', cap_s=60, link=link, cam=cam, sleep_fn=lambda _: None,
    )
    session.lock_gripper_for_carry()
    res = grs.run_stage2_carpet_door_place(session, 'ras1', 'right')
    assert res['detector'] == 'carpet'
    wheel_rows = [r for r in link.sent_rows if any(w != 0.0 for w in r['wheels'])]
    # First 4 wheel commands MUST be rot_r (+,-,+,-) pre-turn away from entry doorway!
    for r in wheel_rows[:4]:
        assert r['wheels'][0] > 0 and r['wheels'][1] < 0 and r['wheels'][2] > 0 and r['wheels'][3] < 0
    session.close()


def test_b6_phase_c_sign_reverses_on_overshoot(tmp_path):
    """Verify Phase C drives rotation sign from phase_c_seen_dx after overshoot instead of spinning away (B6)."""
    preset = grs.RIG_PRESETS['ras2']
    im_safe = np.full((480, 640, 3), 120, dtype=np.uint8)
    im_safe[:70, :] = 242
    rng = np.random.default_rng(23)
    im_safe[200:, :] = np.clip(im_safe[200:, :].astype(int) + rng.integers(-25, 26, im_safe[200:, :].shape), 0, 255).astype(np.uint8)
    _, sbuf = cv2.imencode('.jpg', im_safe)
    safe_blank = sbuf.tobytes()

    # Frame 1 (pan=1500): blank; Frame 2 (pan=1250): tag found on right pan!
    # Frame 3 (Phase C step 0): robot overshot -> tag now at LEFT (cx=120, dx=-200)! Must pulse rot_l, NOT rot_r!
    # Frame 4+: tag centered & close (cx=320, size=110) -> finishes cleanly!
    tag_overshot_left = _make_aruco_frame_jpeg(2, marker_size=75, cx=120, cy=240, dict_name='apriltag36h11')
    tag_centered = _make_aruco_frame_jpeg(2, marker_size=110, cx=320, cy=240, dict_name='apriltag36h11')

    def frame_fn(n: int) -> bytes:
        if n == 1:
            return safe_blank
        if n in (2, 3):
            return tag_overshot_left
        return tag_centered

    link = _FakeRobotLink()
    cam = _FakeCameraLink(frame_fn)
    handoff = {**preset['verify_closed'], '1': 1480}
    session = grs.RobotSession(
        '127.0.0.1', 8765, 8766, handoff, preset['s4_cap'],
        False, tmp_path / 'phase_c_ov', cap_s=60, link=link, cam=cam, sleep_fn=lambda _: None,
    )
    session.lock_gripper_for_carry()
    res = grs.run_stage2_sign_place(session, 'ras2', 2, 'right', marker_dict='apriltag36h11')
    assert res['sign'] == 2
    wheel_rows = [r for r in link.sent_rows if any(w != 0.0 for w in r['wheels'])]
    # Phase C step 0 saw dx=-200 -> MUST rotate rot_l (-,+,-,+), reversing the initial rot_r!
    w0 = wheel_rows[0]['wheels']
    assert w0[0] < 0 and w0[1] > 0 and w0[2] < 0 and w0[3] > 0, f'expected rot_l reversal, got {w0}'
    session.close()


def test_b7_bottom_edge_large_green_and_comm_parsers(tmp_path):
    """Verify B7 bottom-edge green area >45k accepted, plus P1/P2 CMAS/OWN parser fixes in run_real_comm_exp.py."""
    # B7: Large close-up green cube at bottom edge (area ~ 60,000 px > 45k) detected cleanly in detect_color_raw.
    im = np.full((480, 640, 3), (120, 120, 120), dtype=np.uint8)
    im[260:480, 180:460] = (40, 225, 40)  # 220x280 = 61,600 px at bottom edge
    _, buf = cv2.imencode('.jpg', im)
    blob = grs.detect_color_raw(buf.tobytes(), color='green')
    assert blob is not None and blob[0] > 50000

    # P1 & P2: Verify run_real_comm_exp.py handles whitespace-stripped CMAS keys & dict-wrapped OWN actions.
    import run_real_comm_exp as rce
    import types

    class _FakePlanner:
        def __init__(self, mode: str):
            self.mode = mode
            self.calls = 0

        def call(self, prompt, mode, world, speaker_idx=None):
            self.calls += 1
            if mode == 'cmas':
                # P2: no space after comma in "Agent[0.5,1.5]"!
                reply = '[{"Agent[0.5,0.5]": "carry(box_green, sign0)"}, {"Agent[0.5,1.5]": "carry(box_green, sign1)"}]'
            else:
                # P1: OWN dict-wrapped actions!
                if speaker_idx == 0:
                    reply = '[{"Agent[0.5, 0.5]": "carry(box_green, sign0)"}, null]'
                else:
                    reply = '[null, {"action": "carry(box_green, sign1)"}]'
            return {'text': reply, 'prompt_tokens': 10, 'completion_tokens': 10, 'latency_s': 0.01}

    for mode in ('cmas', 'own'):
        out_m = tmp_path / f'parser_{mode}'
        orig_replay = rce.ReplayPlanner
        rce.ReplayPlanner = lambda _m=mode: _FakePlanner(_m)
        try:
            rc = rce.main([
                '--mode', mode, '--robots', 'ugrp1,ras1', '--sign-ids', '0,1',
                '--color', 'green', '--planner', 'replay', '--dry-run', '--out', str(out_m),
            ])
        finally:
            rce.ReplayPlanner = orig_replay
        assert rc == 0
        metrics_files = list(out_m.glob('*/trial_metrics.json'))
        assert len(metrics_files) == 1
        met = json.loads(metrics_files[0].read_text())
        assert met['delivered'] is True, (mode, met)
        assert met['invalid_entries'] == 0, (mode, met)


def test_blue_led_drift_red_orange_wheel_reject_shape_and_battery_retry(monkeypatch):
    """Regression suite for #469/#470/#471: blue H<=122, red orange-wheel reject, shape filter, battery retry."""
    import subprocess as _sp

    runs = Path(__file__).resolve().parent / 'runs'
    # 1. Blue Auto-WB LED hue drift (#469 BUG 1): recovers real blue cube on near_not_found.jpg with 0 LED FP.
    p_blue = runs / 'jan1_diag_ras2' / 'blue_door' / 'near_not_found.jpg'
    if p_blue.exists():
        b_blue = grs.detect_color_raw(p_blue.read_bytes(), color='blue')
        assert b_blue is not None and b_blue[0] >= 8000 and 180 <= b_blue[1] <= 310, b_blue

    # 2. Red orange-wheel/gripper FP rejection (#470 BUG 1): 0 FP on ras2 hardware, 100% pass on real red cubes.
    for neg_rel in (
        'jan1_diag_ras1/red_sign2/after_far.jpg',
        'jan1_diag_ras1/red_sign2/golden_ras1.jpg',
        'jan1_diag_ras1/survey2/door_far.jpg',
    ):
        pn = runs / neg_rel
        if pn.exists():
            assert grs.detect_color_raw(pn.read_bytes(), color='red') is None, f'unexpected FP on {neg_rel}'
    for pos_rel in (
        'dec31_sweep_ras2_act_red/golden_ras2.jpg',
        'dec31_ras2_act_demo_red_pick/golden_ras2.jpg',
        'jan1_auton_scan/ras1_pan1500.jpg',
    ):
        pp = runs / pos_rel
        if pp.exists():
            bp = grs.detect_color_raw(pp.read_bytes(), color='red')
            assert bp is not None and bp[0] >= 600, (pos_rel, bp)

    # 3. Non-bottom red/blue sprawling 39k chassis blob rejected (#470 BUG 2); bottom-edge close-up accepted.
    im_big = np.full((480, 640, 3), (120, 120, 120), dtype=np.uint8)
    im_big[40:240, 120:320] = (20, 20, 230)  # 200x200 = 40,000 px non-bottom
    _, buf_big = cv2.imencode('.jpg', im_big)
    assert grs.detect_color_raw(buf_big.tobytes(), color='red') is None

    im_bot = np.full((480, 640, 3), (120, 120, 120), dtype=np.uint8)
    im_bot[260:480, 200:440] = (20, 20, 230)  # 220x240 = 52,800 px bottom-edge close-up
    _, buf_bot = cv2.imencode('.jpg', im_bot)
    b_bot = grs.detect_color_raw(buf_bot.tobytes(), color='red')
    assert b_bot is not None and b_bot[0] > 45000

    # 4. check_battery_ssh retries once on TimeoutExpired (#469 BUG 3).
    calls = {'n': 0}

    def _fake_run(cmd, **kw):
        calls['n'] += 1
        assert kw.get('timeout') == 15
        if calls['n'] == 1:
            raise _sp.TimeoutExpired(cmd, 15)
        return _sp.CompletedProcess(cmd, 0, stdout='[7700, 7710, 7720]\n', stderr='')

    monkeypatch.setattr(grs.subprocess, 'run', _fake_run)
    mv = grs.check_battery_ssh('ras2', None, 6850)
    assert mv == 7700 and calls['n'] == 2


def test_ugrp1_diag_green_halo_poster_door_and_open_clearance():
    """Regression suite for #472/#473: green AE-wall halo 0/89 FP, top-poster doorway reject, open-carpet clearance."""
    runs = Path(__file__).resolve().parent / 'runs'
    ugrp1_diag = runs / 'jan1_diag_ugrp1'
    # 1. Green grey-carpet halo check: 0 FPs across ALL empty Room 0 frames (including 44k px s3_13.jpg)!
    if ugrp1_diag.exists():
        imgs = sorted(ugrp1_diag.glob('**/*.jpg'))
        assert len(imgs) >= 10
        fps = [str(p.relative_to(ugrp1_diag)) for p in imgs if grs.detect_color_raw(p.read_bytes(), color='green') is not None]
        assert fps == [], f'unexpected green wall FPs: {fps[:5]}'

    # 2. upper_wall_step_down rejects top-cropped white A4 AprilTag ID 0 posters (#472 BUG 2).
    for rel in ('locate_check/far_pan_1500.jpg', 'locate_check/far_pan_1750.jpg'):
        p = ugrp1_diag / rel
        if p.exists():
            assert grs.detect_carpet_doorway_gap(p.read_bytes()) is None, f'poster doorway FP on {rel}'

    # 3. analyze_front_wall_clearance returns front_blocked=False on 40 cm open carpet (#472 BUG 3).
    p_open = ugrp1_diag / 'pullout_rear_check' / 'facing_open.jpg'
    if p_open.exists():
        clr = grs.analyze_front_wall_clearance(p_open.read_bytes())
        assert clr['front_blocked'] is False, clr


def test_upgrade_a_doorway_jamb_skew_measurement_and_correction():
    """Upgrade A: detect_carpet_doorway_gap reports jamb skew & compute_doorway_skew_correction squares up."""
    # 1. Symmetric doorway -> aligned, no correction needed.
    im_sym = np.full((480, 640, 3), (95, 95, 95), dtype=np.uint8)
    im_sym[0:140, :] = (245, 245, 245)
    im_sym[60:380, 0:180] = (20, 95, 20)
    im_sym[62:380, 460:640] = (20, 95, 20)
    _, b_sym = cv2.imencode('.jpg', im_sym)
    g_sym = grs.detect_carpet_doorway_gap(b_sym.tobytes())
    assert g_sym is not None
    assert abs(g_sym['jamb_skew_top_px']) <= 10.0 and abs(g_sym['jamb_skew_h_px']) <= 15.0
    cmd_sym = grs.compute_doorway_skew_correction(g_sym)
    assert cmd_sym['needs_correction'] is False and cmd_sym['aligned'] is True

    # 2. Left jamb closer (higher/taller, top_y=20 vs 95) -> str_r + rot_l (and str_r suppressed if right_blocked).
    im_l = np.full((480, 640, 3), (95, 95, 95), dtype=np.uint8)
    im_l[0:140, :] = (245, 245, 245)
    im_l[20:420, 0:180] = (20, 95, 20)
    im_l[95:380, 460:640] = (20, 95, 20)
    _, b_l = cv2.imencode('.jpg', im_l)
    g_l = grs.detect_carpet_doorway_gap(b_l.tobytes())
    assert g_l is not None and g_l['jamb_skew_top_px'] >= 50.0 and g_l['jamb_skew_h_px'] <= -80.0
    cmd_l = grs.compute_doorway_skew_correction(g_l)
    assert cmd_l['needs_correction'] is True and cmd_l['closer_side'] == 'left'
    assert cmd_l['strafe_kind'] == 'str_r' and cmd_l['rot_kind'] == 'rot_l'
    cmd_l_blk = grs.compute_doorway_skew_correction(g_l, right_blocked=True)
    assert cmd_l_blk['needs_correction'] is False and cmd_l_blk['strafe_kind'] is None and cmd_l_blk['rot_kind'] is None

    # Carry-pose side clearance: far left wall with sky is NOT blocked; full-height close right wall IS blocked.
    clr_skew = grs.analyze_doorway_side_clearance(b_l.tobytes())
    assert clr_skew['right_blocked'] is False
    im_close_r = np.full((480, 640, 3), (95, 95, 95), dtype=np.uint8)
    im_close_r[0:140, 0:420] = (245, 245, 245)
    im_close_r[220:460, 0:200] = (20, 95, 20)
    im_close_r[0:460, 420:640] = (20, 95, 20)
    _, b_cr = cv2.imencode('.jpg', im_close_r)
    clr_cr = grs.analyze_doorway_side_clearance(b_cr.tobytes())
    assert clr_cr['left_blocked'] is False and clr_cr['right_blocked'] is True

    # 3. Right jamb closer (clipped top_y=0 vs left top_y=80) -> str_l + rot_r.
    cmd_r = grs.compute_doorway_skew_correction({
        'left_jamb_top_y': 80.0, 'right_jamb_top_y': 0.0,
        'left_jamb_h': 260.0, 'right_jamb_h': 390.0,
        'jamb_skew_top_px': -80.0, 'jamb_skew_h_px': 130.0,
    })
    assert cmd_r['needs_correction'] is True and cmd_r['closer_side'] == 'right'
    assert cmd_r['strafe_kind'] == 'str_l' and cmd_r['rot_kind'] == 'rot_r'


def test_upgrade_b_pinhole_doorway_advance_real_and_sim():
    """Upgrade B: pinhole doorway depth matches real t14/t15/t18 & ras2 benchmarks and MuJoCo sim calibration."""
    assert grs.compute_pinhole_doorway_advance(273, rig='ugrp1', in_sim_twin=False)['n_pulses'] == 18
    assert grs.compute_pinhole_doorway_advance(516, rig='ugrp1', in_sim_twin=False)['n_pulses'] == 2
    assert grs.compute_pinhole_doorway_advance(213, rig='ugrp1', in_sim_twin=False)['n_pulses'] == 24
    assert grs.compute_pinhole_doorway_advance(452, rig='ras2', in_sim_twin=False)['n_pulses'] == 14
    sim_close = grs.compute_pinhole_doorway_advance(275, rig='ugrp1', in_sim_twin=True)
    sim_far = grs.compute_pinhole_doorway_advance(230, rig='ras2', in_sim_twin=True)
    sim_mid = grs.compute_pinhole_doorway_advance(450, rig='ras2', in_sim_twin=True, is_middle=True)
    assert sim_close['n_pulses'] == 2
    assert 10 <= sim_far['n_pulses'] <= 16
    assert sim_mid['n_pulses'] == 18 and sim_mid['focal_px'] == 579.0


def test_upgrade_c_verify_pan_hold_blue_sliver_rejection():
    """Upgrade C: real-robot blue verify_pan_hold rejects shallow tip-pinch slivers < 5000 px."""
    # Small 45x45 (~2000 px) blue sliver at bottom edge.
    im_small = np.full((480, 640, 3), (95, 95, 95), dtype=np.uint8)
    im_small[435:480, 295:340] = (230, 80, 20)
    _, buf_s = cv2.imencode('.jpg', im_small)
    ok_real, info_real = grs.verify_pan_hold(buf_s.tobytes(), buf_s.tobytes(), color='blue', min_blue_area_px=5000)
    assert ok_real is False and 'blue_tip_pinch_area_' in info_real.get('reason', '')
    ok_sim, _ = grs.verify_pan_hold(buf_s.tobytes(), buf_s.tobytes(), color='blue', min_blue_area_px=0)
    assert ok_sim is True

    # Full 110x110 (~12,100 px) centered blue cube passes min_blue_area_px=5000 cleanly.
    im_big = np.full((480, 640, 3), (95, 95, 95), dtype=np.uint8)
    im_big[370:480, 265:375] = (230, 80, 20)
    _, buf_b = cv2.imencode('.jpg', im_big)
    ok_big, info_big = grs.verify_pan_hold(buf_b.tobytes(), buf_b.tobytes(), color='blue', min_blue_area_px=5000)
    assert ok_big is True and info_big['min_area_px'] >= 10000


def test_hillclimb_far_rot_blind_ring_falls_back_to_near_search(tmp_path):
    """Seeds 5/6 regression (#637): if FAR_SEARCH catches cube at pan!=1500 but FAR_ROT exhausts with None
    (cube dropped into 15-30 cm FAR blind ring), automatically fall back to NEAR_PAN_PROBE/NEAR_SPIN360."""
    preset = grs.RIG_PRESETS['ras2']
    blank_im = np.full((480, 640, 3), (120, 120, 120), dtype=np.uint8)
    blank_im[:80, :] = (240, 240, 240)
    _, b_blank = cv2.imencode('.jpg', blank_im)
    blank_jpg = b_blank.tobytes()

    blue_im = blank_im.copy()
    blue_im[350:430, 280:360] = (230, 80, 20)
    _, b_blue = cv2.imencode('.jpg', blue_im)
    blue_jpg = b_blue.tobytes()

    link = _FakeRobotLink()
    # Frame 1..5 (pan 1500, 1250, 1000, 750, 1750): blank; Frame 6 (pan=2000): blue cube!
    # Frames 7..42 (FAR_ROT 36 steps): blank (cube in blind ring!).
    # Frame 43+ (NEAR_PAN_PROBE pan=1500): blue cube visible in NEAR -> returns cleanly!
    cam = _FakeCameraLink(lambda n: blue_jpg if (n == 6 or n >= 43) else blank_jpg)
    session = grs.RobotSession(
        '127.0.0.1', 8765, 8766, preset['far'], preset['s4_cap'],
        True, tmp_path / 'blind_ring', cap_s=60, link=link, cam=cam, sleep_fn=lambda _: None,
    )
    grs._run_far_search_and_approach(session, _IdentityAdapter(), preset, 'ras2', color='blue')
    # Verify robot transitioned to NEAR pose (s3=500, s4=2400) via NEAR fallback!
    assert session.pwm['3'] == preset['near']['3'] and session.pwm['4'] == preset['near']['4']
    assert not (tmp_path / 'blind_ring' / 'after_far.jpg').exists()
    session.close()


def test_hillclimb_seed7_corner_span_rejected_and_skew_damped(tmp_path, monkeypatch):
    """Seed 7 regression (#637): reject fake room-corner upper_wall_step_down spans (spread>32 or floating jamb)
    and damp/exit DOOR_SKEW_ALIGN on left<->right sign-flip oscillation."""
    # 1. Real Seed 7 failing frame (if on disk) must NOT return the fake w=495 corner span.
    p_s7 = KIT_DIR / 'runs' / 'sim_twin_real_readiness_10seeds_20270101' / 'seed_07' / 'leg1_ugrp1' / 'doorway_aligned.jpg'
    if p_s7.exists():
        g_s7 = grs.detect_carpet_doorway_gap(p_s7.read_bytes())
        assert g_s7 is None or g_s7['width_px'] < 350, g_s7

    # 2. Synthetic corner span: floating left jamb above poster (bot_y=200) + 50px step inside valley -> rejected!
    im_corner = np.full((480, 640, 3), (245, 245, 245), dtype=np.uint8)
    im_corner[380:480, :] = (95, 95, 95)
    im_corner[40:200, 0:60] = (20, 95, 20)
    im_corner[210:420, 60:320] = (20, 95, 20)
    im_corner[270:420, 320:540] = (20, 95, 20)
    im_corner[30:440, 540:640] = (20, 95, 20)
    _, b_c = cv2.imencode('.jpg', im_corner)
    assert grs.detect_carpet_doorway_gap(b_c.tobytes()) is None

    # 3. DOOR_SKEW_ALIGN oscillation damping: alternating left/right skew exits after 2 flips (<=3 skew steps, not 8!).
    preset = grs.RIG_PRESETS['ugrp1']
    safe_im = np.full((480, 640, 3), (125, 120, 120), dtype=np.uint8)
    safe_im[:100, :] = (240, 240, 240)
    _, sbuf = cv2.imencode('.jpg', safe_im)
    safe_jpg = sbuf.tobytes()

    g_left = {
        'method': 'upper_wall_step_down', 'x0': 140, 'x1': 490, 'cx': 315.0, 'width_px': 350, 'dx_px': -5.0,
        'left_jamb_top_y': 40.0, 'right_jamb_top_y': 140.0, 'left_jamb_bot_y': 450.0, 'right_jamb_bot_y': 450.0,
        'left_jamb_h': 410.0, 'right_jamb_h': 310.0, 'jamb_skew_top_px': 100.0, 'jamb_skew_h_px': -100.0,
    }
    g_right = {
        'method': 'upper_wall_step_down', 'x0': 140, 'x1': 490, 'cx': 315.0, 'width_px': 350, 'dx_px': -5.0,
        'left_jamb_top_y': 140.0, 'right_jamb_top_y': 40.0, 'left_jamb_bot_y': 450.0, 'right_jamb_bot_y': 450.0,
        'left_jamb_h': 310.0, 'right_jamb_h': 410.0, 'jamb_skew_top_px': -100.0, 'jamb_skew_h_px': 100.0,
    }
    seq = [g_left, g_left, g_right, g_left, g_left]
    idx = {'i': 0}

    def _fake_gap(_img, allow_partial: bool = False):
        g = seq[min(idx['i'], len(seq) - 1)]
        idx['i'] += 1
        return g

    monkeypatch.setattr(grs, 'detect_carpet_doorway_gap', _fake_gap)
    link = _FakeRobotLink()
    cam = _FakeCameraLink(lambda _: safe_jpg)
    handoff = {**preset['verify_closed'], '1': 1480}
    session = grs.RobotSession(
        '127.0.0.1', 8765, 8766, handoff, preset['s4_cap'],
        False, tmp_path / 'skew_damp', cap_s=60, link=link, cam=cam, sleep_fn=lambda _: None,
    )
    session.lock_gripper_for_carry()
    grs.run_stage2_carpet_door_place(session, 'ugrp1', 'right')
    # Strafe pulses: iter 1 (left -> str_r n=2) + iter 2 (right flip#1 -> str_l n=1) + flip#2 exits -> total 3 strafes!
    strafes = [r for r in link.sent_rows if r['wheels'][0] != 0 and r['wheels'][0] == -r['wheels'][1] == -r['wheels'][2] == r['wheels'][3]]
    assert len(strafes) == 3, f'expected exactly 3 damped strafe pulses (2 + 1), got {len(strafes)}'
    session.close()


def test_sign_approach_pingpong_damped_and_accepts_close(tmp_path):
    """#646 regression: close tag (h>=target, |dx|<=130) accepts cleanly without ping-pong, and mid-range dx sign-flip halves rot to dur=0.04."""
    preset = grs.RIG_PRESETS['ras2']
    # Far alternating left/right frames (h=64 < 95, dx=-110 -> dx=+110) then close off-center (h=180 >= 95, dx=-115).
    f_l = _make_aruco_frame_jpeg(1, marker_size=64, cx=210, cy=240, dict_name='apriltag36h11')
    f_r = _make_aruco_frame_jpeg(1, marker_size=64, cx=430, cy=240, dict_name='apriltag36h11')
    f_close = _make_aruco_frame_jpeg(1, marker_size=180, cx=205, cy=240, dict_name='apriltag36h11')
    seq = [f_l, f_l, f_r, f_close]
    cam = _FakeCameraLink(lambda n: seq[min(n - 1, len(seq) - 1)])
    link = _FakeRobotLink()
    handoff = {**preset['verify_closed'], '1': 1480}
    session = grs.RobotSession(
        '127.0.0.1', 8765, 8766, handoff, preset['s4_cap'],
        False, tmp_path / 'sign_pingpong', cap_s=60, link=link, cam=cam, sleep_fn=lambda _: None,
    )
    session.lock_gripper_for_carry()
    res = grs.run_stage2_sign_place(session, 'ras2', 1, 'right', marker_dict='apriltag36h11')
    assert res['sign'] == 1
    rot_rows = [r for r in link.sent_rows if r['wheels'][0] != 0 and r['wheels'][0] == -r['wheels'][1]]
    assert len(rot_rows) == 2
    assert max(rot_rows[0]['duration_s']) == pytest.approx(0.12)
    assert max(rot_rows[1]['duration_s']) == pytest.approx(0.04)  # halved on sign-flip!
    session.close()


def test_uniform_pre_sign_scan_back_retreat_ugrp1(tmp_path):
    """#659 regression: ugrp1 also runs rear-guarded straight back retreat before SIGN_SCAN when pan misses."""
    preset = grs.RIG_PRESETS['ugrp1']
    safe_im = np.full((480, 640, 3), (125, 120, 120), dtype=np.uint8)
    safe_im[:80, :] = (240, 240, 240)
    _, sbuf = cv2.imencode('.jpg', safe_im)
    blank_jpg = sbuf.tobytes()
    tag0_jpg = _make_aruco_frame_jpeg(0, marker_size=140, cx=320, cy=240, dict_name='apriltag36h11')
    n_pan = len(preset['pan_order'])
    # Pan sweep misses (1..n_pan), prev_rs (n_pan+1) misses, after 1st back pulse (n_pan+2) tag 0 appears!
    cam = _FakeCameraLink(lambda n: blank_jpg if n <= n_pan + 1 else tag0_jpg)
    link = _FakeRobotLink()
    handoff = {**preset['verify_closed'], '1': 1480}
    session = grs.RobotSession(
        '127.0.0.1', 8765, 8766, handoff, preset['s4_cap'],
        False, tmp_path / 'ugrp1_pre_back', cap_s=60, link=link, cam=cam, sleep_fn=lambda _: None,
    )
    session.lock_gripper_for_carry()
    res = grs.run_stage2_sign_place(session, 'ugrp1', 0, 'right', marker_dict='apriltag36h11')
    assert res['sign'] == 0
    wheel_rows = [r for r in link.sent_rows if any(w != 0.0 for w in r['wheels'])]
    assert all(w < 0 for w in wheel_rows[0]['wheels']), f'expected initial back retreat on ugrp1, got {wheel_rows[0]}'
    session.close()
