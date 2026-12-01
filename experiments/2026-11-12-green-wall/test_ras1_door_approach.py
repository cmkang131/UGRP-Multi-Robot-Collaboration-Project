import math

import numpy as np
import pytest

from run_ras1_door_approach import blocked, choose_step, choose_wall_step


class VisibleProjection:
    use_raw = False

    def ground_pixels(self, points):
        return np.array([[180., 306.], [485., 308.]])


def door(heading=0., distance=.31, lateral=0.):
    n = np.array([math.cos(heading), math.sin(heading)])
    t = np.array([-n[1], n[0]])
    center = distance*n + lateral*t
    return dict(toward=n.tolist(), center=center.tolist(), wall_plane_m=distance,
                jambs=[(center + side*t).tolist() for side in (-.095,.095)])


def test_turns_body_toward_door_normal():
    assert choose_step(door(heading=-.45), VisibleProjection(), .22)[0] == 'rotate-right'


def test_corrects_lateral_alignment_before_forward():
    assert choose_step(door(lateral=.07), VisibleProjection(), .22)[0] == 'forward'
    action, _, _, bound = choose_step(door(), VisibleProjection(), .22)
    assert action == 'right'
    assert .31 - bound[0] >= .22


def test_stops_at_the_target_and_refuses_threshold_overrun():
    assert choose_step(door(distance=.222), VisibleProjection(), .22) is None
    with pytest.raises(ValueError, match='outside'):
        choose_step(door(distance=.095), VisibleProjection(), .13)


def test_obstacles_on_the_near_side_veto_the_step():
    opening = door()
    assert blocked(opening, [[.1,.03]], 'right', np.array([.06,0.]))
    assert not blocked(opening, [[.34,.03]], 'right', np.array([.06,0.]))


def test_corrects_four_degrees_even_at_the_requested_distance():
    move = choose_step(door(heading=math.radians(-4.1), distance=.197),
                       VisibleProjection(), .195)
    assert move[0] == 'rotate-right'


@pytest.mark.parametrize('scenario', ['no_wall', 'visible_door', 'follow_wall'])
def test_one_run_searches_aligns_and_stops(monkeypatch, tmp_path, scenario):
    import json
    import sys
    from contextlib import nullcontext
    from types import SimpleNamespace

    import run_ras1_door_approach as runner

    pose = {3:740, 4:2320, 5:1320, 6:1500}
    moves, stops, camera_commands = [], [], []
    class Camera:
        def set(self, *_):
            pass

        def read(self):
            return True, np.full((480, 640, 3), 120, dtype=np.uint8)

        def release(self):
            pass

    class Servo:
        def write_servo(self, joint, value, _duration):
            pose[joint] = value
            camera_commands.append((joint, value))

    states = [
        door(heading=-.47, distance=.45, lateral=-.08),
        door(heading=math.radians(-4.1), distance=.31, lateral=.05),
        door(heading=math.radians(-.8), distance=.31, lateral=.05),
        door(heading=math.radians(-.8), distance=.31, lateral=.014),
        door(heading=math.radians(-.8), distance=.224, lateral=.014),
    ]

    def simulate_geometry(_images, _projection):
        completed = len(moves) - (2 if scenario == 'follow_wall' else 0)
        if scenario == 'no_wall' or completed < 0 or (completed == 0 and pose[6] != 1170):
            raise ValueError('no visible door')
        if completed == 4 and pose[3] == 740:
            raise ValueError('door feet left the frame')
        return dict(states[completed], width_m=.19)

    def simulate_wall(_images, _projection):
        if scenario == 'follow_wall' and len(moves) < 2 and pose[6] == 1500:
            return dict(toward=[1.,0.], wall_plane_m=.31, span_m=[-.20,.30])
        raise ValueError('no visible wall')

    driver = SimpleNamespace(
        ControlError=RuntimeError,
        MotorTransport=object,
        ServoTransport=Servo,
        load_pose_state=lambda: dict(pose),
        acquire_actuator_lease=lambda **_: nullcontext(),
        stop_all=lambda _, context: stops.append(context),
        probe_hardware=lambda: {'battery_mv': 7550},
        drive_speeds=lambda action, _: action,
        _run_motion=lambda _, action, __: moves.append((action,pose[6])),
    )
    monkeypatch.setitem(sys.modules, 'masterpi_control', driver)
    monkeypatch.setattr(runner.socket, 'gethostname', lambda: 'ras1')
    monkeypatch.setattr(runner.cv2, 'VideoCapture', lambda *_: Camera())
    monkeypatch.setattr(runner, 'CameraProjection', lambda *_: VisibleProjection())
    monkeypatch.setattr(runner, 'geometry', simulate_geometry)
    monkeypatch.setattr(runner, 'wall_geometry', simulate_wall)
    monkeypatch.setattr(runner, 'obstacle_points', lambda *_: [])
    monkeypatch.setattr(runner.time, 'sleep', lambda _: None)
    monkeypatch.setattr(runner.signal, 'signal', lambda *_: None)
    monkeypatch.setattr(runner.signal, 'alarm', lambda *_: None)
    lens = tmp_path/'lens.json'
    lens.write_text('{}')
    args = SimpleNamespace(output=tmp_path/'run', runtime=tmp_path,
                           lens=lens, stop_distance_cm=22., move=True)

    assert runner.run(args) == (scenario == 'no_wall')
    result = json.loads((args.output/'result.json').read_text())
    assert result['stopped']
    assert stops[-1] == 'door-approach-final'
    assert pose[6] == 1500
    if scenario == 'no_wall':
        assert not moves
        assert result['status'] == 'hold'
        assert not result['observations']
        return
    actions = ['rotate-right', 'rotate-right', 'forward', 'right']
    if scenario == 'follow_wall':
        actions = ['backward', 'backward', *actions]
        assert [item['phase'] for item in result['commands'][:2]] == ['follow_green_wall'] * 2
    assert moves == [(action,1500) for action in actions]
    assert (3,650) in camera_commands
    assert abs(result['observations'][-1]['heading_deg']) < 2.
    assert result['observations'][-1]['label'].startswith('finish-')
    assert result['status'] == 'in_front_of_door'



def test_wall_search_keeps_a_side_and_rejects_an_obstacle_or_unsupported_end():
    wall = dict(toward=[1.,0.], wall_plane_m=.31, span_m=[-.25,.30])
    command = choose_wall_step([wall], [], direction=-1, previous=wall)
    assert command[0] == 'backward'
    assert command[3] == -1
    with pytest.raises(ValueError, match='no supported clear step'):
        choose_wall_step([wall], [[.04,-.07]], direction=-1, previous=wall)
    with pytest.raises(ValueError, match='no supported clear step'):
        choose_wall_step([dict(wall, span_m=[-.085,.30])], [], direction=-1, previous=wall)
    corner = dict(toward=[0.,-1.], wall_plane_m=.14, span_m=[-.24,.42])
    with pytest.raises(ValueError, match='no supported clear step'):
        choose_wall_step([wall, corner], [], direction=-1, previous=wall)


def test_ras2_uses_its_own_translation_mapping():
    from run_ras1_door_approach import RAS2_AXES

    wall = dict(toward=[1., 0.], wall_plane_m=.31, span_m=[-.25,.30])
    assert choose_wall_step([wall], [], direction=-1, axes=RAS2_AXES)[:2] == ('backward', 35)
    assert choose_step(door(distance=.31), VisibleProjection(), .22, RAS2_AXES)[:2] == ('right', 35)
