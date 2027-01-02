#!/usr/bin/env python3
"""Unit tests for run_multi3_comm_exp.py (3-block simultaneous multi-object CMAS vs OWN)."""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

KIT = Path(__file__).resolve().parent
if str(KIT) not in sys.path:
    sys.path.insert(0, str(KIT))

import run_multi3_comm_exp as m3  # noqa: E402


def _make_args(tmp_path: Path, **overrides):
    p = m3.build_parser()
    base = [
        '--mode', overrides.pop('mode', 'cmas'),
        '--fault', overrides.pop('fault', 'none'),
        '--planner', overrides.pop('planner', 'replay'),
        '--dry-run',
        '--out', str(tmp_path),
    ]
    a = p.parse_args(base)
    a.parsed_sign_ids = [0, 1, 2]
    a.parsed_door_directions = {}
    for k, v in overrides.items():
        setattr(a, k, v)
    return a


def test_multibox_world_initial_places_and_doable():
    w = m3.MultiBoxWorld()
    assert w.delivered_count == 0
    assert not w.delivered
    assert w.places(0) == ['room0_start', 'door01', 'sign0']
    assert w.places(1) == ['room1_start', 'door01', 'door12', 'sign1']
    assert w.places(2) == ['room2_start', 'door12', 'sign2']
    # Center-room clearance: while box_blue is still at room1_start, r0/r2 cannot push into door01/door12
    assert w.doable(0) == []
    assert w.doable(2) == []
    assert w.doable(1)[0] == 'carry(box_blue, door12)'
    assert 'carry(box_blue, door12)' in w.doable(1)
    # Robot 0 cannot touch box_blue or box_red
    assert not any('box_blue' in x or 'box_red' in x for x in w.doable(0))

    # Once ras2 clears box_blue -> door12, room0->door01 unlocks, while door12 (occupied by blue) blocks red->door12!
    w.apply(1, 'carry(box_blue, door12)')
    assert 'carry(box_green, door01)' in w.doable(0)
    assert 'carry(box_blue, sign2)' in w.doable(2)
    assert 'carry(box_red, door12)' not in w.doable(2)  # door12 capacity = 1 box max!

    # Once ras1 clears box_blue -> sign2, door12 is empty and red->door12 unlocks!
    w.apply(2, 'carry(box_blue, sign2)')
    assert 'carry(box_red, door12)' in w.doable(2)


def test_multibox_world_apply_and_delivered_guard():
    w = m3.MultiBoxWorld()
    w.apply(1, 'carry(box_blue, door12)')  # clear room1_start first
    info = w.apply(0, 'carry(box_green, door01)')
    assert info['is_handover'] is True
    assert info['delivered_now'] is False
    assert w.boxes['box_green'] == 'door01'

    info2 = w.apply(1, 'carry(box_green, sign1)')
    assert info2['is_handover'] is False
    assert info2['delivered_now'] is True
    assert w.delivered_count == 1
    # Delivered box must NOT appear in doable() anymore
    assert not any('box_green' in x for x in w.doable(1))
    with pytest.raises(ValueError):
        w.apply(1, 'carry(box_green, door01)')


def test_doorway_conflict_serialization_and_parallel_non_conflicting():
    w = m3.MultiBoxWorld()
    # ugrp1 -> door01, ras2 -> door12, ras1 -> door12
    # Wave 0: (0 -> door01) || (1 -> door12) [disjoint doorways!]
    # Wave 1: (2 -> door12) [conflicts with ras2 on door12 -> serialized!]
    step = {
        0: 'carry(box_green, door01)',
        1: 'carry(box_blue, door12)',
        2: 'carry(box_red, door12)',
    }
    waves = m3.partition_step_waves(w, step)
    assert len(waves) == 2
    assert waves[0] == [(0, 'carry(box_green, door01)'), (1, 'carry(box_blue, door12)')]
    assert waves[1] == [(2, 'carry(box_red, door12)')]

    # When all 3 robots deliver to their own room signs (zero doorway conflict) -> 1 parallel 3-way wave!
    w2 = m3.MultiBoxWorld(
        initial_boxes={'box_green': 'room1_start', 'box_blue': 'room2_start', 'box_red': 'room0_start'},
    )
    step_all_signs = {
        0: 'carry(box_red, sign0)',
        1: 'carry(box_green, sign1)',
        2: 'carry(box_blue, sign2)',
    }
    waves2 = m3.partition_step_waves(w2, step_all_signs)
    assert len(waves2) == 1
    assert len(waves2[0]) == 3


def test_doorway_pick_and_place_same_doorway_conflict():
    """Picking FROM door01 and placing AT door01 in the same step must serialize!"""
    w = m3.MultiBoxWorld(
        initial_boxes={'box_green': 'door01', 'box_blue': 'room0_start', 'box_red': 'room2_start'},
        targets={'box_green': 'sign1', 'box_blue': 'sign2', 'box_red': 'sign0'},
    )
    step = {
        0: 'carry(box_blue, door01)',   # places at door01
        1: 'carry(box_green, sign1)',   # picks from door01
    }
    waves = m3.partition_step_waves(w, step)
    assert len(waves) == 2


def test_parallel_executor_runs_concurrently_for_disjoint_doorways(tmp_path: Path):
    """Verify ThreadPoolExecutor actually overlaps non-conflicting robots in wall-clock time."""
    a = _make_args(tmp_path, mode='cmas', fault='none', dry_run=False, no_ssh=True, operator_auto=True, allow_sha=True)
    active = 0
    max_concurrent = 0
    lock = threading.Lock()

    class MockParallelExecutor:
        def run(self, robot_idx, action, out_dir):
            nonlocal active, max_concurrent
            with lock:
                active += 1
                max_concurrent = max(max_concurrent, active)
            time.sleep(0.08)
            with lock:
                active -= 1
            return {'ok': True, 'wall_s': 0.08, 'frames': 0}

    metrics = m3.run_trial(a, executor_override=MockParallelExecutor())
    assert metrics['delivered'] is True
    assert metrics['delivered_boxes'] == 3
    assert metrics['parallel_steps'] >= 1
    assert max_concurrent >= 2


def test_cmas_vs_own_replay_none_both_deliver_cmas_fewer_calls(tmp_path: Path):
    m_cmas = m3.run_trial(_make_args(tmp_path, mode='cmas', fault='none', planner='replay'))
    m_own = m3.run_trial(_make_args(tmp_path, mode='own', fault='none', planner='replay'))

    assert m_cmas['delivered'] is True
    assert m_cmas['delivered_boxes'] == 3
    assert m_cmas['R0_delivery_rate'] == 1.0
    assert m_cmas['box_delivery_rate'] == 1.0
    assert m_cmas['handovers'] == 4

    assert m_own['delivered'] is True
    assert m_own['delivered_boxes'] == 3
    assert m_own['R0_delivery_rate'] == 1.0
    assert m_own['handovers'] == 4

    # Under healthy links, CMAS uses strictly fewer LLM calls & prompt tokens than OWN
    assert m_cmas['llm_calls'] < m_own['llm_calls']
    assert m_cmas['prompt_tokens'] < m_own['prompt_tokens']


def test_crossover_drop_r2_persistent_own_wins_over_cmas(tmp_path: Path):
    """Fair Wi-Fi dead-zone crossover: CMAS loses r2 commands -> 0/3; OWN r2 acts locally -> 3/3!"""
    m_cmas = m3.run_trial(_make_args(tmp_path, mode='cmas', fault='drop_r2_persistent', planner='replay'))
    m_own = m3.run_trial(_make_args(tmp_path, mode='own', fault='drop_r2_persistent', planner='replay'))

    assert m_cmas['delivered'] is False
    assert m_cmas['delivered_boxes'] == 0
    assert m_cmas['R0_delivery_rate'] == 0.0
    assert m_cmas['fault_events'] >= 1
    assert m_cmas['fault_recovered'] is False

    assert m_own['delivered'] is True
    assert m_own['delivered_boxes'] == 3
    assert m_own['R0_delivery_rate'] == 1.0
    assert m_own['fault_events'] >= 1
    assert m_own['fault_recovered'] is True


def test_order_change_replanning_both_cmas_and_own(tmp_path: Path):
    m_cmas = m3.run_trial(_make_args(tmp_path, mode='cmas', fault='order_change', planner='replay'))
    m_own = m3.run_trial(_make_args(tmp_path, mode='own', fault='order_change', planner='replay'))

    assert m_cmas['delivered'] is True
    assert m_cmas['delivered_boxes'] == 3
    assert m_cmas['fault_events'] == 1
    assert m_cmas['fault_recovered'] is True
    assert m_cmas['targets']['box_red'] == 'sign1'

    assert m_own['delivered'] is True
    assert m_own['delivered_boxes'] == 3
    assert m_own['fault_events'] == 1
    assert m_own['fault_recovered'] is True
    assert m_own['targets']['box_red'] == 'sign1'


def test_command_builder_exact_directions_and_sim_flags(tmp_path: Path):
    a = _make_args(
        tmp_path,
        mode='cmas',
        dry_run=True,
        no_ssh=True,
        hosts='ugrp1=127.0.0.11,ras2=127.0.0.12,ras1=127.0.0.13',
        sim_calibration='ugrp1=/tmp/u.json,ras2=/tmp/r2.json,ras1=/tmp/r1.json',
    )
    w = m3.MultiBoxWorld()
    ex = m3.MultiBoxExecutor(a, lambda *_, **__: None, w)

    # Room 0 ugrp1 -> door01: right, --end-room, --sign 0, --color green
    argv0, meta0 = ex.command(0, 'carry(box_green, door01)', tmp_path / 'o0')
    assert meta0['subcmd'] == 'pick-and-door-place'
    assert '--direction' in argv0 and argv0[argv0.index('--direction') + 1] == 'right'
    assert '--end-room' in argv0 and '--middle-room' not in argv0
    assert argv0[argv0.index('--color') + 1] == 'green'
    assert argv0[argv0.index('--sign') + 1] == '0'
    assert '--ssh-target' not in argv0  # --no-ssh skips SSH args!

    # Room 1 ras2 -> door12: right, --middle-room, --sign 1, --color blue
    argv1r, _ = ex.command(1, 'carry(box_blue, door12)', tmp_path / 'o1r')
    assert argv1r[argv1r.index('--direction') + 1] == 'right'
    assert '--middle-room' in argv1r
    assert argv1r[argv1r.index('--sign') + 1] == '1'
    assert argv1r[argv1r.index('--color') + 1] == 'blue'

    # Room 1 ras2 -> door01: left, --middle-room, --sign 1, --color red
    argv1l, _ = ex.command(1, 'carry(box_red, door01)', tmp_path / 'o1l')
    assert argv1l[argv1l.index('--direction') + 1] == 'left'
    assert '--middle-room' in argv1l
    assert argv1l[argv1l.index('--color') + 1] == 'red'

    # Room 2 ras1 -> door12: left, --end-room, --sign 2, --color red
    argv2d, _ = ex.command(2, 'carry(box_red, door12)', tmp_path / 'o2d')
    assert argv2d[argv2d.index('--direction') + 1] == 'left'
    assert '--end-room' in argv2d
    assert argv2d[argv2d.index('--sign') + 1] == '2'

    # Room 2 ras1 -> sign2: pick-and-sign-place, --sign 2, --marker-dict apriltag36h11
    argv2s, meta2s = ex.command(2, 'carry(box_blue, sign2)', tmp_path / 'o2s')
    assert meta2s['subcmd'] == 'pick-and-sign-place'
    assert argv2s[argv2s.index('--sign') + 1] == '2'
    assert '--marker-dict' in argv2s and argv2s[argv2s.index('--marker-dict') + 1] == 'apriltag36h11'


def test_hybrid_nominal_matches_cmas_and_fault_auto_falls_back_to_own(tmp_path: Path):
    """HYBRID stays in CMAS on healthy links (0 fallback, CMAS call count) and falls back to OWN on drop_r2_persistent."""
    m_cmas_ok = m3.run_trial(_make_args(tmp_path, mode='cmas', fault='none', planner='replay'))
    m_hyb_ok = m3.run_trial(_make_args(tmp_path, mode='hybrid', fault='none', planner='replay'))
    m_hyb_flt = m3.run_trial(_make_args(tmp_path, mode='hybrid', fault='drop_r2_persistent', planner='replay'))

    assert m_hyb_ok['delivered'] is True
    assert m_hyb_ok['delivered_boxes'] == 3
    assert m_hyb_ok['fallback_triggered'] is False
    assert m_hyb_ok['cmas_rounds'] == m_cmas_ok['cmas_rounds']
    assert m_hyb_ok['own_rounds'] == 0
    assert m_hyb_ok['llm_calls'] == m_cmas_ok['llm_calls']

    assert m_hyb_flt['delivered'] is True
    assert m_hyb_flt['delivered_boxes'] == 3
    assert m_hyb_flt['R0_delivery_rate'] == 1.0
    assert m_hyb_flt['fault_recovered'] is True
    assert m_hyb_flt['fallback_triggered'] is True
    assert m_hyb_flt['fallback_round'] == 1
    assert m_hyb_flt['fallback_reason'] == 'downlink_ack_loss_r2'
    assert m_hyb_flt['cmas_rounds'] == 1
    assert m_hyb_flt['own_rounds'] >= 1


def test_aggregate_table_written_and_contains_rows(tmp_path: Path):
    m3.run_trial(_make_args(tmp_path, mode='cmas', fault='none'))
    m3.run_trial(_make_args(tmp_path, mode='own', fault='drop_r2_persistent'))
    m3.run_trial(_make_args(tmp_path, mode='hybrid', fault='drop_r2_persistent'))
    tbl = tmp_path / 'comparison_table.md'
    assert tbl.exists()
    txt = tbl.read_text()
    assert 'Multi-3-Box CMAS vs OWN Comparison' in txt
    assert '| cmas | 3 | none |' in txt
    assert '| own | 3 | drop_r2_persistent |' in txt
    assert '| hybrid | 3 | drop_r2_persistent |' in txt
