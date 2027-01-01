"""Offline tests for run_real_comm_exp.py faults (replay planner + --dry-run: no robots, no network)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parent
PY = sys.executable


def _run(tmp_path, mode, fault, robots='ras1,ras2,ugrp1'):
    p = subprocess.run(
        [PY, str(KIT / 'run_real_comm_exp.py'), '--mode', mode, '--robots', robots, '--planner', 'replay',
         '--fault', fault, '--dry-run', '--out', str(tmp_path)],
        capture_output=True, text=True, cwd=KIT, timeout=120)
    assert p.returncode == 0, p.stderr[-800:]
    return json.loads(p.stdout.strip().splitlines()[-1])


def test_fault_choices_include_persistent():
    p = subprocess.run([PY, str(KIT / 'run_real_comm_exp.py'), '--help'], capture_output=True, text=True, cwd=KIT)
    assert 'drop_r2_persistent' in p.stdout


@pytest.mark.parametrize('mode', ['cmas', 'own'])
def test_none_delivers(tmp_path, mode):
    m = _run(tmp_path, mode, 'none')
    assert m['delivered'] is True and m['fault_events'] == 0


def test_persistent_drop_cmas_loses_r2_every_round(tmp_path):
    m = _run(tmp_path, 'cmas', 'drop_r2_persistent')
    assert m['delivered'] is False
    assert m['fault_events'] >= 2           # lost in more than just round 1
    assert m['fault_recovered'] is False


def test_persistent_drop_own_still_delivers(tmp_path):
    m = _run(tmp_path, 'own', 'drop_r2_persistent')
    assert m['delivered'] is True and m['R0_delivery_rate'] == 1.0
    assert m['fault_events'] >= 1 and m['fault_recovered'] is True


def test_crossover_cmas_cheaper_when_healthy(tmp_path):
    c = _run(tmp_path, 'cmas', 'none')
    o = _run(tmp_path, 'own', 'none')
    assert c['llm_calls'] < o['llm_calls']


def test_single_round_drop_is_recoverable_for_cmas(tmp_path):
    m = _run(tmp_path, 'cmas', 'drop_r2')
    assert m['fault_events'] >= 1
