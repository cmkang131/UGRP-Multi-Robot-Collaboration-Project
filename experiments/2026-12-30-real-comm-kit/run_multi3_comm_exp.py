#!/usr/bin/env python3
"""3-Block Simultaneous Multi-Object CMAS vs OWN Communication Experiment Orchestrator.

Runs 3 robots in a 3-room green-woodrock line (room0 --door01-- room1 --door12-- room2)
moving ALL 3 colored cubes (green, blue, red) simultaneously in one collaborative mission:
  - box_green : room0_start -> sign1  (ugrp1 -> door01 -> ras2 -> sign1)
  - box_blue  : room1_start -> sign2  (ras2  -> door12 -> ras1 -> sign2)
  - box_red   : room2_start -> sign0  (ras1  -> door12 -> ras2 -> door01 -> ugrp1 -> sign0)

Matches BOTH the physical 3-room lab arena and `sim_twin` `default` preset with zero manual reset.

Features:
- Collision-safe parallel execution: non-conflicting actions in a joint step run concurrently
  via ThreadPoolExecutor; actions sharing a doorway (door01 or door12) or box are automatically
  serialized into safe waves.
- Communication architectures:
  * cmas   : 1 central call writes joint multi-robot plan (HORIZON=4, MAX_ROUNDS=10).
  * own    : each robot calls the model in turn, writing only its own action list.
  * hybrid : starts in cmas for low nominal token/call cost; on central-to-r2 downlink
             ACK loss (drop_r2_persistent) or a stalled cmas round, automatically falls back
             to decentralized own mode for remaining rounds so robots finish autonomously.
- Crossover Faults (--fault):
  * none               : healthy communication.
  * drop_r2_persistent : fair physical Wi-Fi dead-zone around room1 (r2/ras2).
                         CMAS: central-to-r2 downlink is lost across ALL rounds (r2 idles).
                         OWN : wireless links to/from r2 are down (r2 hears no peer lists and
                         its list is not broadcast to peers), but r2 still plans and executes
                         autonomously from its own local room1 state!
  * order_change       : after the 1st executed action, 1 undelivered box's target sign changes
                         (default: box_red target sign0 -> sign1), discarding the rest of the
                         current plan and announcing the change in the next planning round.
- Works identically on physical robots (SSH battery >= 6850 mV preflight) and on our 1:1
  MuJoCo digital twin (`--no-ssh --hosts ugrp1=127.0.0.11,ras2=127.0.0.12,ras1=127.0.0.13
  --sim-calibration ...`).

The API key (~/.config/nvidia/api_key) is read per request and never printed, logged, or stored.
"""
from __future__ import annotations

import argparse
import copy
import glob
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

KIT = Path(__file__).resolve().parent
REPO_DEFAULT = Path(os.environ.get('UGRP_REPO_ROOT', str(KIT.parents[1])))
EXPECTED_SHAS = ('df6e93e59', 'b46421034', 'fedb4c244')
MODEL_DEFAULT = os.environ.get('UGRP_ACT_MODEL', str(Path.home() / 'models/solo-act-model-wide1-histmask-seg-step8000/actor'))
ACTOR_PY_DEFAULT = os.environ.get('UGRP_ACTOR_PYTHON', sys.executable)
SSH_CFG = Path(os.environ.get('UGRP_SSH_CONFIG', str(Path.home() / '.ssh/ugrp_robots.conf')))
NIM_URL = 'https://integrate.api.nvidia.com/v1/chat/completions'
NIM_MODEL_DEFAULT = 'nvidia/nemotron-3-nano-omni-30b-a3b-reasoning'
KEY_FILE = Path.home() / '.config/nvidia/api_key'
BATTERY_MIN_MV = 6850
GREEN_ROOM_SKILL = KIT / 'green_room_skill.py'
ACT_3COLOR_SKILL = KIT / 'act_3color_pick.py'
GREEN_ROOM_CONFIGS = {
    'ras1': 'ras1_green_20261223.json',
    'ras2': 'ras2_green_oof_v2.json',
    'ugrp1': 'ugrp1_exp.json',
}

HORIZON = 4
MAX_ROUNDS = 10
MAX_CALLS = 40

# ---- matched_protocol.py framing (extended to 3-room multi-box line) ---------------------------------
STATE_HEADING = 'Current board and doable actions:'
HISTORY_HEADING = 'Earlier executed state and action pairs:'
BREVITY = 'Respond concisely.'
JOINT_WRITER = 'Write a joint entry for every step, choosing the actions of all robots.'
OWN_WRITER = 'Write an individual entry for every step, choosing only the action of {speaker}.'
FORMAT = 'Assume the earlier entries have been executed. Return only the JSON list.'
JOINT_FORMAT = (
    'Each list entry is a joint JSON object mapping acting Agent[row, col] names to action strings. '
    'Use {} for an idle step. For step 0, every action MUST appear verbatim in that agent\'s "doable now" list.'
)
OWN_FORMAT = (
    'Each list entry is your own action string or the JSON literal null for a wait. '
    'For step 0, your action MUST appear verbatim in your "doable now" list (or null if empty); '
    'never write an action targeting another room\'s sign.'
)
OWN_DIALOGUE = "Earlier robots' lists in this planning round: "

GOAL = 'Deliver ALL 3 boxes (box_green, box_blue, box_red) to their destination signs.'
TASK = (
    'Three robots stand in a line of three rooms: room0 --(door01)-- room1 --(door12)-- room2. '
    'Each robot works ONLY inside its own room and can ONLY place at its own room destinations: '
    'Agent[0.5, 0.5] in room0 -> {door01, sign0}; '
    'Agent[0.5, 1.5] in room1 -> {door01, door12, sign1}; '
    'Agent[0.5, 2.5] in room2 -> {door12, sign2}. '
    'Physical floor-capacity rules: '
    '(1) Each doorway (door01, door12) holds AT MOST 1 box at a time. '
    '(2) While room1_start still holds its starting box (box_blue), room0 and room2 robots CANNOT push boxes into door01 or door12 — '
    'Agent[0.5, 1.5] (ras2) MUST clear box_blue out of room1_start to door12 FIRST! '
    'Always move each box TOWARD its target room (toward room0 via door01; toward room2 via door12; once in its target room, directly to its target sign). '
    'Never pull a box away from its target room, never assign an action outside a robot\'s room, and never move a DELIVERED box. '
    'Multiple robots may act in the same step if they do not share the same doorway.'
)

ACTION_RE = re.compile(r'^carry\((box_(?:green|blue|red|yellow)),\s*(door01|door12|sign\d+)\)$')


def agent(i: int) -> str:
    """Agent[row, col] name of robot i (0-based) in the 1x3 room line."""
    return f'Agent[0.5, {i + 0.5}]'


def parse_action(action: str) -> tuple[str, str] | None:
    """Parse `carry(box_<color>, <dest>)` -> `(box_name, dest)` or None."""
    m = ACTION_RE.fullmatch(str(action or '').strip())
    if not m:
        return None
    return m.group(1), m.group(2)


def default_door_direction(robot_idx: int, dest: str) -> str:
    """Physical scan direction (when facing North wall sign) to reach doorway `dest`."""
    if robot_idx == 0 and dest == 'door01':
        return 'right'
    if robot_idx == 1 and dest == 'door12':
        return 'right'
    if robot_idx == 1 and dest == 'door01':
        return 'left'
    if robot_idx == 2 and dest == 'door12':
        return 'left'
    raise ValueError(f'robot {robot_idx} cannot reach doorway {dest!r}')


class MultiBoxWorld:
    """3-room, 3-box collaborative handover world (room0 --door01-- room1 --door12-- room2)."""

    def __init__(
        self,
        robots: list[str] | tuple[str, ...] = ('ugrp1', 'ras2', 'ras1'),
        sign_ids: list[int] | tuple[int, ...] = (0, 1, 2),
        initial_boxes: dict[str, str] | None = None,
        targets: dict[str, str] | None = None,
    ):
        self.robots = list(robots)
        if len(self.robots) != 3 or len(set(self.robots)) != 3:
            raise ValueError(f'MultiBoxWorld requires 3 distinct robots, got {self.robots}')
        self.sign_ids = [int(s) for s in sign_ids]
        if len(self.sign_ids) != 3 or len(set(self.sign_ids)) != 3 or any(s < 0 for s in self.sign_ids):
            raise ValueError(f'sign_ids must be 3 distinct non-negative ints, got {self.sign_ids}')
        self.signs = [f'sign{s}' for s in self.sign_ids]
        self.sign_to_room = {self.signs[i]: i for i in range(3)}
        self.sign_id_of_room = {i: self.sign_ids[i] for i in range(3)}

        self.boxes: dict[str, str] = dict(initial_boxes) if initial_boxes is not None else {
            'box_green': 'room0_start',
            'box_blue': 'room1_start',
            'box_red': 'room2_start',
        }
        self.targets: dict[str, str] = dict(targets) if targets is not None else {
            'box_green': self.signs[1],
            'box_blue': self.signs[2],
            'box_red': self.signs[0],
        }
        self.box_order = list(self.boxes.keys())

    def clone(self) -> 'MultiBoxWorld':
        w = MultiBoxWorld(
            robots=self.robots,
            sign_ids=self.sign_ids,
            initial_boxes=dict(self.boxes),
            targets=dict(self.targets),
        )
        w.box_order = list(self.box_order)
        return w

    def places(self, i: int) -> list[str]:
        """Places physically reachable by robot i (0=room0, 1=room1, 2=room2)."""
        if i == 0:
            return ['room0_start', 'door01', self.signs[0]]
        if i == 1:
            return ['room1_start', 'door01', 'door12', self.signs[1]]
        if i == 2:
            return ['room2_start', 'door12', self.signs[2]]
        raise ValueError(f'invalid robot index {i}')

    def destinations(self, i: int) -> list[str]:
        """Legal placement targets for robot i (adjacent doorways + own room sign)."""
        return [p for p in self.places(i) if not p.endswith('_start')]

    def is_box_delivered(self, box_name: str) -> bool:
        return self.boxes[box_name] == self.targets[box_name]

    @property
    def delivered_count(self) -> int:
        return sum(1 for b in self.box_order if self.is_box_delivered(b))

    @property
    def delivered(self) -> bool:
        return self.delivered_count == len(self.box_order)

    def _place_coord(self, place: str) -> float:
        """1D room-line coordinate: room0/sign0=0.0, door01=0.5, room1/sign1=1.0, door12=1.5, room2/sign2=2.0."""
        if place in ('room0_start', self.signs[0]):
            return 0.0
        if place == 'door01':
            return 0.5
        if place in ('room1_start', self.signs[1]):
            return 1.0
        if place == 'door12':
            return 1.5
        if place in ('room2_start', self.signs[2]):
            return 2.0
        return 1.0

    def doable(self, i: int) -> list[str]:
        """All legal carry actions for robot i on undelivered boxes currently reachable in room i.

        Physical floor-capacity & progress rules enforced here:
        1. Terminal room signs (`sign_i`) accept ONLY the box whose target destination is `sign_i`.
        2. Each doorway (`door01`, `door12`) holds AT MOST 1 box at a time (cannot place into an occupied doorway).
        3. Center-room clearance: while `room1_start` still holds a box (`box_blue`), outside robots (room0/room2)
           cannot push cubes into `door01`/`door12` toward room1 (prevents cube-on-cube physical blocking of ras2).
        4. Monotone room-line progress: every carry must strictly reduce 1D distance to the box's target room
           (prevents backwards doorway ping-pong or pulling an already-handed-over box back across a room).
        """
        reach = set(self.places(i))
        dests = self.destinations(i)
        occupied_doors = {loc for loc in self.boxes.values() if loc.startswith('door')}
        room1_start_occupied = any(loc == 'room1_start' for loc in self.boxes.values())
        acts: list[str] = []
        for b in self.box_order:
            loc = self.boxes[b]
            if self.is_box_delivered(b) or loc not in reach:
                continue
            tgt_coord = float(self.sign_to_room[self.targets[b]])
            cur_dist = abs(self._place_coord(loc) - tgt_coord)
            for d in dests:
                if d == loc:
                    continue
                if d.startswith('sign') and d != self.targets[b]:
                    continue
                if abs(self._place_coord(d) - tgt_coord) >= cur_dist - 1e-6:
                    continue
                if d.startswith('door'):
                    if d in occupied_doors:
                        continue
                    if i in (0, 2) and room1_start_occupied:
                        continue
                acts.append(f'carry({b}, {d})')
        return acts

    def touched_doorways(self, robot_idx: int, action: str) -> set[str]:
        """Set of doorways (`door01`/`door12`) physically entered by `action` (pick source or place dest)."""
        parsed = parse_action(action)
        if not parsed:
            return set()
        box_name, dest = parsed
        src = self.boxes.get(box_name, '')
        out = set()
        if src.startswith('door'):
            out.add(src)
        if dest.startswith('door'):
            out.add(dest)
        return out

    def apply(self, robot_idx: int, action: str) -> dict[str, Any]:
        """Apply a legal action, returning metadata (box, src, dest, is_handover, delivered_now)."""
        act = action.strip()
        if act not in self.doable(robot_idx):
            raise ValueError(f'illegal action for robot {robot_idx} ({self.robots[robot_idx]}): {act!r}')
        parsed = parse_action(act)
        assert parsed is not None
        box_name, dest = parsed
        src = self.boxes[box_name]
        self.boxes[box_name] = dest
        delivered_now = self.is_box_delivered(box_name)
        return {
            'box': box_name,
            'src': src,
            'dest': dest,
            'is_handover': dest.startswith('door'),
            'delivered_now': delivered_now,
        }

    def next_hop_for_box(self, box_name: str) -> tuple[int, str] | None:
        """Return `(robot_idx, dest)` for the next shortest-path hop of `box_name`, or None if delivered."""
        if self.is_box_delivered(box_name):
            return None
        loc = self.boxes[box_name]
        tgt = self.targets[box_name]
        tgt_room = self.sign_to_room[tgt]

        # Determine which room holds the box and how to step toward tgt_room
        if loc in ('room0_start', self.signs[0]):
            cur_room = 0
            dest = tgt if tgt_room == 0 else 'door01'
            return (cur_room, dest)
        if loc in ('room1_start', self.signs[1]):
            cur_room = 1
            if tgt_room == 1:
                return (1, tgt)
            return (1, 'door01' if tgt_room == 0 else 'door12')
        if loc in ('room2_start', self.signs[2]):
            cur_room = 2
            dest = tgt if tgt_room == 2 else 'door12'
            return (cur_room, dest)
        if loc == 'door01':
            if tgt_room == 0:
                return (0, tgt)
            if tgt_room == 1:
                return (1, tgt)
            return (1, 'door12')
        if loc == 'door12':
            if tgt_room == 2:
                return (2, tgt)
            if tgt_room == 1:
                return (1, tgt)
            return (1, 'door01')
        return None

    def board(self, local_robot_idx: int | None = None) -> str:
        """Render the board state for the planner.

        When `local_robot_idx` is set (fair isolated-robot local view under `drop_r2_persistent`),
        only boxes currently physically reachable in that robot's room are shown as observed,
        while remote boxes are marked `not_in_room1 (link_down)`.
        """
        lines = [f'Boxes ({self.delivered_count}/{len(self.box_order)} delivered):']
        local_places = set(self.places(local_robot_idx)) if local_robot_idx is not None else None
        for b in self.box_order:
            loc = self.boxes[b]
            tgt = self.targets[b]
            tgt_room = self.sign_to_room[tgt]
            status = 'DELIVERED' if self.is_box_delivered(b) else 'pending'
            if local_places is not None and loc not in local_places:
                lines.append(f'- {b}: outside room{local_robot_idx} (link down) -> target {tgt} (room{tgt_room}, {status})')
            else:
                lines.append(f'- {b}: at {loc} -> target {tgt} (room{tgt_room}, {status})')

        if local_robot_idx is not None:
            i = local_robot_idx
            lines.append(
                f'{agent(i)} ({self.robots[i]}) is in room{i}; reaches {self.places(i)}; '
                f'doable now: {self.doable(i)}'
            )
        else:
            for i, r in enumerate(self.robots):
                lines.append(
                    f'{agent(i)} ({r}) is in room{i}; reaches {self.places(i)}; '
                    f'doable now: {self.doable(i)}'
                )
        return '\n'.join(lines)


def partition_step_waves(world: MultiBoxWorld, step: dict[int, str]) -> list[list[tuple[int, str]]]:
    """Partition one joint step `{robot_idx: action}` into collision-safe parallel waves.

    Two actions may run concurrently in the same wave ONLY IF:
    - They operate on distinct boxes, AND
    - They do NOT touch the same doorway (`door01` or `door12`) as pick source OR place dest.
    """
    remaining = [(i, step[i].strip()) for i in sorted(step)]
    waves: list[list[tuple[int, str]]] = []
    while remaining:
        wave: list[tuple[int, str]] = []
        used_doors: set[str] = set()
        used_boxes: set[str] = set()
        deferred: list[tuple[int, str]] = []
        for idx, act in remaining:
            parsed = parse_action(act)
            if not parsed:
                wave.append((idx, act))
                continue
            box_name, _ = parsed
            doors = world.touched_doorways(idx, act)
            if (box_name in used_boxes) or bool(doors & used_doors):
                deferred.append((idx, act))
            else:
                wave.append((idx, act))
                used_boxes.add(box_name)
                used_doors |= doors
        if not wave:
            # Safety fallback: always make progress
            wave.append(deferred.pop(0))
        waves.append(wave)
        remaining = deferred
    return waves


def build_prompt(
    world: MultiBoxWorld,
    history: list[dict[str, Any]],
    mode: str,
    speaker: str | None = None,
    earlier: dict[str, Any] | None = None,
    announcement: str = '',
    local_robot_idx: int | None = None,
) -> str:
    examples = (
        f'Example actions are carry(box_green, door01), carry(box_blue, door12), '
        f'carry(box_green, {world.signs[1]}), and carry(box_red, {world.signs[0]}).'
    )
    intro = '\n'.join([GOAL, TASK, examples]) + '\n\n'
    board = (announcement + '\n' if announcement else '') + STATE_HEADING + '\n' + world.board(local_robot_idx=local_robot_idx)
    if local_robot_idx is not None:
        local_hist = [h for h in history if agent(local_robot_idx) in (h.get('action') or {})]
        hist_str = json.dumps(local_hist[-6:]) if local_hist else '[]'
    else:
        hist_str = json.dumps(history[-10:]) if history else '[]'
    hist = HISTORY_HEADING + '\n' + hist_str
    writer = JOINT_WRITER if mode == 'cmas' else OWN_WRITER.format(speaker=speaker)
    if mode == 'own':
        writer += '\n' + OWN_DIALOGUE + json.dumps(earlier or {})
    shape = OWN_FORMAT if mode == 'own' else JOINT_FORMAT
    out = [writer, f'Return a JSON list for the next {HORIZON} steps in execution order.', shape, FORMAT, BREVITY]
    return intro + board + '\n' + hist + '\n' + '\n'.join(out)


def parse_list(text: str) -> list[Any] | None:
    """First JSON list in reply (ignoring <think>...</think> blocks); None if unreadable."""
    text = re.sub(r'<think>.*?</think>', '', text or '', flags=re.S)
    starts = [m.start() for m in re.finditer(r'\[', text)]
    for s in starts:
        depth = 0
        for j in range(s, len(text)):
            depth += text[j] == '['
            depth -= text[j] == ']'
            if depth == 0:
                try:
                    v = json.loads(text[s:j + 1])
                    if isinstance(v, list):
                        return v
                except json.JSONDecodeError:
                    pass
                break
    return None


# ---- Planners ----------------------------------------------------------------------------------------
class ReplayMultiPlanner:
    """Deterministic shortest-path multi-box planner (supports both global CMAS/OWN and local isolated OWN)."""

    name = 'replay'

    def _plan_steps(
        self,
        world: MultiBoxWorld,
        *,
        local_robot_idx: int | None = None,
    ) -> list[dict[int, str]]:
        sim = world.clone()
        steps: list[dict[int, str]] = []
        for _ in range(HORIZON):
            if sim.delivered:
                break
            step: dict[int, str] = {}
            used_doors: set[str] = set()
            if local_robot_idx is not None:
                # Isolated robot sees ONLY boxes currently in its own room
                reach = set(sim.places(local_robot_idx))
                for b in sim.box_order:
                    if sim.is_box_delivered(b) or sim.boxes[b] not in reach:
                        continue
                    hop = sim.next_hop_for_box(b)
                    if hop is not None and hop[0] == local_robot_idx:
                        cand_act = f'carry({b}, {hop[1]})'
                        if cand_act in sim.doable(local_robot_idx):
                            step[local_robot_idx] = cand_act
                            break
            else:
                for b in sim.box_order:
                    hop = sim.next_hop_for_box(b)
                    if hop is None:
                        continue
                    r_idx, dest = hop
                    if r_idx in step:
                        continue
                    act = f'carry({b}, {dest})'
                    if act not in sim.doable(r_idx):
                        continue
                    doors = sim.touched_doorways(r_idx, act)
                    if doors & used_doors:
                        continue
                    step[r_idx] = act
                    used_doors |= doors
            if not step:
                break
            steps.append(step)
            for r_idx, act in step.items():
                sim.apply(r_idx, act)
        return steps

    def call(
        self,
        prompt: str,
        mode: str,
        world: MultiBoxWorld,
        speaker_idx: int | None = None,
        local_robot_idx: int | None = None,
    ) -> dict[str, Any]:
        steps = self._plan_steps(world, local_robot_idx=local_robot_idx)
        if mode == 'cmas':
            plan: list[Any] = [{agent(i): a for i, a in st.items()} for st in steps]
            while len(plan) < HORIZON:
                plan.append({})
        else:
            assert speaker_idx is not None
            plan = [st.get(speaker_idx) for st in steps]
            while len(plan) < HORIZON:
                plan.append(None)
        text = json.dumps(plan)
        return {
            'text': text,
            'prompt_tokens': len(prompt) // 4,
            'completion_tokens': len(text) // 4,
            'tokens_estimated': True,
            'latency_s': 0.0,
            'http_status': None,
        }


class NemotronPlanner:
    name = 'nemotron'

    def __init__(self, model: str, thinking: bool, max_tokens: int):
        self.model, self.thinking, self.max_tokens = model, thinking, max_tokens
        if not KEY_FILE.exists() or not KEY_FILE.read_text().strip():
            raise SystemExit(f'--planner nemotron needs a non-empty {KEY_FILE}')

    def call(
        self,
        prompt: str,
        mode: str,
        world: MultiBoxWorld,
        speaker_idx: int | None = None,
        local_robot_idx: int | None = None,
    ) -> dict[str, Any]:
        body = {
            'model': self.model,
            'messages': [{'role': 'user', 'content': prompt}],
            'temperature': 0.0,
            'max_tokens': self.max_tokens,
            'chat_template_kwargs': {'enable_thinking': self.thinking},
        }
        data = json.dumps(body).encode()
        t0, last = time.monotonic(), None
        for attempt in range(14):
            req = urllib.request.Request(
                NIM_URL,
                data=data,
                method='POST',
                headers={
                    'Content-Type': 'application/json',
                    'Accept': 'application/json',
                    'Authorization': 'Bearer ' + KEY_FILE.read_text().strip(),
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=75) as r:
                    j = json.loads(r.read())
                msg = j['choices'][0]['message']
                u = j.get('usage') or {}
                return {
                    'text': msg.get('content') or '',
                    'prompt_tokens': u.get('prompt_tokens'),
                    'completion_tokens': u.get('completion_tokens'),
                    'tokens_estimated': False,
                    'latency_s': round(time.monotonic() - t0, 2),
                    'http_status': 200,
                    'attempts': attempt + 1,
                    'finish_reason': j['choices'][0].get('finish_reason'),
                }
            except urllib.error.HTTPError as e:
                last = e.code
                if e.code not in (429, 500, 502, 503, 504):
                    break
            except (urllib.error.URLError, TimeoutError) as e:
                last = type(e).__name__
            time.sleep(min(12, 2 ** attempt))
        return {
            'text': '',
            'prompt_tokens': 0,
            'completion_tokens': 0,
            'tokens_estimated': False,
            'latency_s': round(time.monotonic() - t0, 2),
            'http_status': last,
            'error': 'transport',
        }


def check_nim(model: str) -> int:
    if not KEY_FILE.exists() or not KEY_FILE.read_text().strip():
        print(json.dumps({'ok': False, 'model': model, 'error': 'missing_api_key'}))
        return 1
    body = {
        'model': model,
        'messages': [{'role': 'user', 'content': 'Return only JSON: {"ok": true}'}],
        'temperature': 0.0,
        'max_tokens': 32,
        'chat_template_kwargs': {'enable_thinking': False},
    }
    req = urllib.request.Request(
        NIM_URL,
        data=json.dumps(body).encode(),
        method='POST',
        headers={
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'Authorization': 'Bearer ' + KEY_FILE.read_text().strip(),
        },
    )
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            status = getattr(r, 'status', 200)
            j = json.loads(r.read())
        u = j.get('usage') or {}
        print(json.dumps({
            'ok': status == 200,
            'model': model,
            'http_status': status,
            'latency_s': round(time.monotonic() - t0, 3),
            'prompt_tokens': u.get('prompt_tokens') or 0,
            'completion_tokens': u.get('completion_tokens') or 0,
        }))
        return 0 if status == 200 else 1
    except Exception as e:
        print(json.dumps({'ok': False, 'model': model, 'error': f'{type(e).__name__}: {e}'}))
        return 1


def resolve_calibration(config_dir: Path, robot: str, sim_calibration: str = '') -> Path:
    if sim_calibration:
        if '=' in sim_calibration:
            cal_map = dict(kv.split('=', 1) for kv in sim_calibration.split(',') if kv.strip())
            if robot in cal_map:
                return Path(cal_map[robot])
        else:
            return Path(sim_calibration)
    if robot in GREEN_ROOM_CONFIGS:
        return config_dir / GREEN_ROOM_CONFIGS[robot]
    return config_dir / f'{robot}_exp.json'


def ssh(host: str, cmd: str, timeout: int = 25) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ['ssh', '-F', str(SSH_CFG), '-o', 'ConnectTimeout=4', '-o', 'BatchMode=yes', host, cmd],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


class MultiBoxExecutor:
    """Executes `carry(box_<color>, door01|door12|signN)` via `act_3color_pick.py` or `green_room_skill.py`."""

    def __init__(self, a: argparse.Namespace, log_fn, world: MultiBoxWorld):
        self.a = a
        self.log = log_fn
        self.world = world
        self.hosts = dict(kv.split('=', 1) for kv in a.hosts.split(',') if kv.strip()) if a.hosts else {}

    def host_of(self, robot: str) -> str:
        if robot in self.hosts:
            return self.hosts[robot]
        for block in SSH_CFG.read_text().split('Host ')[1:]:
            lines = block.split('\n')
            if lines[0].strip() == robot:
                for ln in lines:
                    if ln.strip().startswith('HostName'):
                        return ln.split()[1]
        raise SystemExit(f'no host for {robot}; pass --hosts {robot}=<ip>')

    def preflight(self, robot: str) -> tuple[bool, dict[str, Any]]:
        if getattr(self.a, 'no_ssh', False):
            host = self.host_of(robot)
            try:
                with socket.create_connection((host, 8765), timeout=3.0):
                    pass
                return True, {'battery_mv': 8200, 'server': f'sim_tcp://{host}:8765'}
            except Exception as e:
                return False, {'battery_mv': None, 'server': '', 'error': f'sim tcp preflight failed ({host}:8765): {e}'}
        remote = (
            'python3 -c \'import json,os,subprocess,sys,time; '
            'sys.path.insert(0, os.path.expanduser("~/ugrp_sim2real/scripts")); '
            'import masterpi_control as mc; vals=[]\n'
            'for _ in range(6):\n'
            '    try:\n'
            '        v = mc.probe_hardware().get("battery_mv")\n'
            '        if isinstance(v, (int, float)) and 5000 <= v <= 9000: vals.append(int(v))\n'
            '    except Exception:\n'
            '        pass\n'
            '    time.sleep(0.08)\n'
            'srv = subprocess.run(["pgrep", "-af", "scripts/masterpi_robot_server.py"], capture_output=True, text=True).stdout.strip()\n'
            'srv = "\\n".join(l for l in srv.splitlines() if "pgrep" not in l)\n'
            'print(json.dumps({"vals": vals, "server": srv[:300]}))\''
        )
        try:
            p = ssh(robot, remote, timeout=25)
            lines = [ln.strip() for ln in p.stdout.splitlines() if ln.strip()]
            data = json.loads(lines[-1]) if lines and lines[-1].startswith('{') else None
        except Exception as e:
            return False, {'battery_mv': None, 'server': '', 'error': f'preflight ssh failed: {e}'}
        if not isinstance(data, dict):
            return False, {'battery_mv': None, 'server': '', 'error': f'preflight parse failed: {p.stderr.strip()[-160:]}'}
        vals = [int(v) for v in (data.get('vals') or []) if 5000 <= int(v) <= 9000]
        srv = str(data.get('server') or '').strip()
        mv = min(vals) if vals else None
        info = {'battery_mv': mv, 'server': srv[:300]}
        if mv is None:
            return False, dict(info, error='battery read failed (0 valid I2C samples)')
        if mv < BATTERY_MIN_MV:
            return False, dict(info, error=f'battery {mv} mV < {BATTERY_MIN_MV} mV cutoff!')
        if not srv:
            return False, dict(info, error='masterpi_robot_server.py not running')
        return True, info

    def command(
        self,
        robot_idx: int,
        action: str,
        out_dir: Path,
        *,
        skip_battery_check: bool = False,
        skip_wb_init: bool = False,
    ) -> tuple[list[str], dict[str, Any]]:
        a = self.a
        robot = self.world.robots[robot_idx]
        parsed = parse_action(action)
        if not parsed:
            raise ValueError(f'cannot build command for invalid action {action!r}')
        box_name, dest = parsed
        color = box_name.split('_', 1)[1]
        is_door = dest.startswith('door')
        subcmd = 'pick-and-door-place' if is_door else 'pick-and-sign-place'
        own_sign_id = self.world.sign_id_of_room[robot_idx]
        sign_arg = own_sign_id if is_door else int(dest[4:])
        cfg = resolve_calibration(a.config_dir, robot, getattr(a, 'sim_calibration', ''))
        host = self.host_of(robot) if not a.dry_run else f'<{robot}-host>'

        if a.pick_policy == 'act':
            argv = [
                a.actor_python, str(ACT_3COLOR_SKILL), subcmd,
                '--rig', robot,
                '--color', color,
                '--model', a.model,
            ]
        else:
            argv = [
                sys.executable, str(GREEN_ROOM_SKILL), subcmd,
                '--rig', robot,
                '--color', color,
            ]

        direction = None
        if is_door:
            door_overrides = getattr(a, 'parsed_door_directions', None) or {}
            direction = door_overrides.get(f'{robot}:{dest}') or door_overrides.get(robot) or default_door_direction(robot_idx, dest)
            argv += ['--door-detector', 'carpet', '--direction', direction]
            if robot_idx == 1:
                argv.append('--middle-room')
            else:
                argv.append('--end-room')

        argv += ['--host', host]
        if not getattr(a, 'no_ssh', False):
            argv += ['--ssh-target', robot, '--ssh-config', str(SSH_CFG)]
        argv += [
            '--calibration', str(cfg),
            '--repo-root', str(a.repo),
            '--sign', str(sign_arg),
            '--wb-temp', str(a.wb_temp),
        ]
        if subcmd == 'pick-and-sign-place':
            argv += ['--marker-dict', a.marker_dict]
        argv += [
            '--out-dir', str(out_dir),
            '--min-battery-mv', str(BATTERY_MIN_MV),
            '--cap-s', str(a.cap_s),
        ]
        if skip_battery_check:
            argv.append('--skip-battery-check')
        if skip_wb_init:
            argv.append('--skip-wb-init')
        if a.dry_run:
            argv.append('--dry-run')

        meta = {
            'robot': robot,
            'color': color,
            'dest': dest,
            'subcmd': subcmd,
            'direction': direction,
            'sign': sign_arg,
            'is_middle': robot_idx == 1,
        }
        return argv, meta

    def run(self, robot_idx: int, action: str, out_dir: Path) -> dict[str, Any]:
        robot = self.world.robots[robot_idx]
        if self.a.dry_run:
            argv, meta = self.command(robot_idx, action, out_dir)
            self.log('skill_command', action=action, cmd=shlex.join(argv), **meta)
            return {'ok': True, 'dry_run': True, 'wall_s': 0.0, 'frames': 0, **meta}

        ok, info = self.preflight(robot)
        self.log('preflight', robot=robot, ok=ok, **info)
        if not ok:
            return {'ok': False, 'error': info.get('error'), 'abort': True}

        argv, meta = self.command(
            robot_idx,
            action,
            out_dir,
            skip_battery_check=True,
            skip_wb_init=(str(self.a.wb_temp).lower() == 'auto'),
        )
        self.log('skill_command', action=action, cmd=shlex.join(argv), **meta)
        env = dict(os.environ)
        if getattr(self.a, 'no_ssh', False):
            env['UGRP_SIM_TWIN'] = '1'
        t0 = time.monotonic()
        p = subprocess.run(argv, cwd=KIT, env=env)
        summ: dict[str, Any] = {}
        if (out_dir / 'summary.json').exists():
            summ = json.loads((out_dir / 'summary.json').read_text())
        frames = sorted(glob.glob(str(out_dir / 'rgb' / '*.jpg'))) or sorted(glob.glob(str(out_dir / '*.jpg')))
        if frames:
            shutil.copy(frames[-1], out_dir.parent / f'{out_dir.name}_last_frame.jpg')
        res: dict[str, Any] = {
            'rc': p.returncode,
            'wall_s': round(time.monotonic() - t0, 1),
            'finished': summ.get('finished'),
            'abort_reason': summ.get('abort_reason'),
            'frames': len(frames),
            'last_frame': str(out_dir.parent / f'{out_dir.name}_last_frame.jpg') if frames else None,
            **meta,
        }
        abort_txt = str(summ.get('abort_reason') or '')
        mid_carry_msg = bool(re.search(r'lost carpet doorway gap|sign.*not found|lost sign', abort_txt, re.I))
        held = (
            bool(summ.get('gripper_closed_at_exit'))
            or bool(summ.get('handoff_pose'))
            or bool((summ.get('pan_hold_check') or {}).get('ok'))
            or mid_carry_msg
        )
        res['gripper_closed_at_exit'] = bool(summ.get('gripper_closed_at_exit'))
        if self.a.operator_auto:
            res['ok'] = bool(summ.get('finished')) and not summ.get('abort_reason') and p.returncode == 0
            res['judged_by'] = 'summary_auto'
        else:
            ans = input(f'[{robot}] {action}: did {meta["color"]} reach {meta["dest"]}? [y/n/q] ').strip().lower()
            if ans == 'q':
                res.update(ok=False, abort=True, judged_by='operator')
            else:
                res.update(ok=ans == 'y', judged_by='operator')
        if not res['ok'] and held and not res.get('abort'):
            res['abort'] = True
            res['error'] = f"failed_mid_carry: {abort_txt or 'unknown'}"
        return res


def _meter(m: dict[str, Any], r: dict[str, Any]) -> None:
    m['llm_calls'] += 1
    m['prompt_tokens'] += r.get('prompt_tokens') or 0
    m['completion_tokens'] += r.get('completion_tokens') or 0
    m['llm_latency_s'] += r.get('latency_s') or 0.0


def _unwrap_own_entry(val: Any, r_idx: int, robots: list[str]) -> str | None:
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, dict) and val:
        ag_compact = re.sub(r'\s+', '', agent(r_idx))
        rb_name = robots[r_idx]
        for k, v in val.items():
            kc = re.sub(r'\s+', '', str(k).strip())
            if isinstance(v, str) and (
                kc in (ag_compact, rb_name, 'action', 'cmd', 'command')
                or kc.startswith(ag_compact)
            ):
                return v.strip()
        if len(val) == 1:
            sole = next(iter(val.values()))
            if isinstance(sole, str):
                return sole.strip()
    return None


def _resolve_agent_idx(name: Any, robots: list[str]) -> int | None:
    nm = str(name).strip()
    nm_compact = re.sub(r'\s+', '', nm)
    for i in range(len(robots)):
        ag = agent(i)
        ag_c = re.sub(r'\s+', '', ag)
        if (
            nm in (ag, robots[i], f'{ag} ({robots[i]})')
            or nm.startswith(ag)
            or nm_compact in (ag_c, re.sub(r'\s+', '', f'{ag}({robots[i]})'))
            or nm_compact.startswith(ag_c)
        ):
            return i
    return None


def run_trial(a: argparse.Namespace, *, planner_override: Any = None, executor_override: Any = None) -> dict[str, Any]:
    robots = [r.strip() for r in a.robots.split(',') if r.strip()]
    stamp = time.strftime('%Y%m%dT%H%M%S')
    tid = f"{stamp}_{a.mode}_multi3_{a.fault}_{a.planner}{'_dry' if a.dry_run else ''}"
    tdir = Path(a.out) / tid
    tdir.mkdir(parents=True, exist_ok=True)
    ev = open(tdir / 'events.jsonl', 'w')
    log_lock = threading.Lock()
    t_start = time.monotonic()

    def log(kind: str, **kw: Any) -> None:
        row = {'t': round(time.monotonic() - t_start, 3), 'event': kind, **kw}
        with log_lock:
            ev.write(json.dumps(row, default=str) + '\n')
            ev.flush()

    sha = subprocess.run(['git', '-C', str(a.repo), 'rev-parse', '--short', 'HEAD'], capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(['git', '-C', str(a.repo), 'status', '--porcelain'], capture_output=True, text=True).stdout.strip()
    if not any(sha.startswith(s) for s in EXPECTED_SHAS) and not a.dry_run and not getattr(a, 'allow_sha', False):
        raise SystemExit(f'repo at {sha}, expected one of {EXPECTED_SHAS} (pass --allow-sha to override)')

    world = MultiBoxWorld(robots=robots, sign_ids=a.parsed_sign_ids)
    planner = planner_override or (
        ReplayMultiPlanner() if a.planner == 'replay' else NemotronPlanner(a.nim_model, a.thinking, a.max_tokens)
    )
    execu = executor_override or MultiBoxExecutor(a, log, world)

    log(
        'trial_start',
        trial=tid,
        mode=a.mode,
        robots=robots,
        sign_ids=a.parsed_sign_ids,
        fault=a.fault,
        planner=a.planner,
        dry_run=a.dry_run,
        pick_policy=a.pick_policy,
        marker_dict=a.marker_dict,
        wb_temp=a.wb_temp,
        initial_boxes=dict(world.boxes),
        targets=dict(world.targets),
        horizon=HORIZON,
        max_rounds=MAX_ROUNDS,
        parallel=not getattr(a, 'sequential', False),
        repo_sha=sha,
        repo_dirty=bool(dirty),
        model=a.nim_model if a.planner == 'nemotron' else None,
    )

    history: list[dict[str, Any]] = []
    m: dict[str, Any] = {
        'llm_calls': 0,
        'prompt_tokens': 0,
        'completion_tokens': 0,
        'tokens_estimated': a.planner == 'replay',
        'handovers': 0,
        'actions_executed': 0,
        'actions_failed': 0,
        'invalid_entries': 0,
        'unreadable': 0,
        'rounds': 0,
        'parallel_steps': 0,
        'parallel_actions': 0,
        'serialized_door_conflicts': 0,
        'fault_events': 0,
        'cmas_rounds': 0,
        'own_rounds': 0,
        'llm_latency_s': 0.0,
        'skill_wall_s': 0.0,
    }
    active_mode = 'cmas' if a.mode in ('cmas', 'hybrid') else 'own'
    fallback_triggered = False
    fallback_round: int | None = None
    fallback_reason: str | None = None
    announcement, order_changed, aborted = '', False, None
    consec_robot_fail: dict[str, int] = {}
    consec_stalls = 0
    _idle_strs = {'', '{}', 'null', 'none', 'wait', 'idle'}

    for rnd in range(1, MAX_ROUNDS + 1):
        if world.delivered or m['llm_calls'] >= MAX_CALLS:
            break
        m['rounds'] = rnd
        r2_isolated = (a.fault == 'drop_r2_persistent')
        lost_r2_in_round = 0

        # ---- Planning ----
        joint: list[dict[int, str]] = []
        if active_mode == 'cmas':
            m['cmas_rounds'] += 1
            prompt = build_prompt(world, history, 'cmas', announcement=announcement)
            r = planner.call(prompt, 'cmas', world)
            _meter(m, r)
            plan = parse_list(r['text'])
            log('llm_call', round=rnd, role='leader', active_mode='cmas', prompt=prompt, reply=r['text'],
                **{k: v for k, v in r.items() if k != 'text'})
            if plan is None:
                m['unreadable'] += 1
                plan = []
            for entry in plan[:HORIZON]:
                step: dict[int, str] = {}
                if isinstance(entry, dict):
                    for name, act in entry.items():
                        idx = _resolve_agent_idx(name, robots)
                        if idx is not None and isinstance(act, str) and act.strip().lower() not in _idle_strs:
                            step[idx] = act.strip()
                joint.append(step)
            if r2_isolated:
                for step in joint:
                    if 1 in step:
                        lost = step.pop(1)
                        log('fault', round=rnd, fault_kind='drop_r2_persistent', lost_command=lost, robot=robots[1])
                        m['fault_events'] += 1
                        lost_r2_in_round += 1
        else:
            m['own_rounds'] += 1
            earlier: dict[str, Any] = {}
            lists: dict[int, list[Any]] = {}
            for i, rb in enumerate(robots):
                is_r2 = (i == 1 and r2_isolated)
                prompt = build_prompt(
                    world,
                    history,
                    'own',
                    speaker=agent(i),
                    earlier={} if is_r2 else earlier,
                    announcement='' if is_r2 else announcement,
                    local_robot_idx=1 if is_r2 else None,
                )
                r = planner.call(
                    prompt,
                    'own',
                    world,
                    speaker_idx=i,
                    local_robot_idx=1 if is_r2 else None,
                )
                _meter(m, r)
                own = parse_list(r['text'])
                log('llm_call', round=rnd, role=rb, active_mode='own', isolated=is_r2, prompt=prompt, reply=r['text'],
                    **{k: v for k, v in r.items() if k != 'text'})
                if own is None:
                    m['unreadable'] += 1
                    own = []
                lists[i] = own[:HORIZON]
                if is_r2:
                    log('fault', round=rnd, fault_kind='drop_r2_persistent', lost_broadcast=lists[i], robot=rb)
                    m['fault_events'] += 1
                else:
                    earlier[agent(i)] = lists[i]
            max_len = max((len(v) for v in lists.values()), default=0)
            for s in range(min(HORIZON, max_len)):
                step_own: dict[int, str] = {}
                for i, v in lists.items():
                    if s < len(v):
                        unwrapped = _unwrap_own_entry(v[s], i, robots)
                        if unwrapped is not None and unwrapped.lower() not in _idle_strs:
                            step_own[i] = unwrapped
                joint.append(step_own)

        announcement = ''
        log('joint_plan', round=rnd, active_mode=active_mode, plan=[{robots[i]: x for i, x in st.items()} for st in joint])

        # ---- Execution (collision-safe parallel waves) ----
        progressed = False
        for s, step in enumerate(joint):
            if world.delivered or aborted:
                break
            if not step:
                continue

            waves = partition_step_waves(world, step)
            if len(waves) > 1:
                m['serialized_door_conflicts'] += len(waves) - 1
                log(
                    'doorway_conflict_serialized',
                    round=rnd,
                    step=s,
                    waves=[[{robots[i]: act} for i, act in wv] for wv in waves],
                )

            for w_idx, wave in enumerate(waves):
                if world.delivered or aborted:
                    break
                # Filter against live doable(i) right before executing the wave
                runnable: list[tuple[int, str]] = []
                for i, act in wave:
                    if act not in world.doable(i):
                        m['invalid_entries'] += 1
                        log('invalid', round=rnd, step=s, wave=w_idx, robot=robots[i], action=act, doable=world.doable(i))
                    else:
                        runnable.append((i, act))
                if not runnable:
                    continue

                run_parallel = (len(runnable) >= 2) and not getattr(a, 'sequential', False)
                if run_parallel:
                    m['parallel_steps'] += 1
                    m['parallel_actions'] += len(runnable)
                    log('parallel_wave', round=rnd, step=s, wave=w_idx, actions={robots[i]: act for i, act in runnable})

                results: dict[int, dict[str, Any]] = {}
                t_wave0 = time.monotonic()
                if run_parallel:
                    with ThreadPoolExecutor(max_workers=len(runnable)) as pool:
                        futs = {
                            pool.submit(
                                execu.run, i, act, tdir / f'r{rnd}_s{s}_w{w_idx}_{robots[i]}'
                            ): (i, act)
                            for i, act in runnable
                        }
                        for fut in as_completed(futs):
                            i, _ = futs[fut]
                            results[i] = fut.result()
                else:
                    for i, act in runnable:
                        results[i] = execu.run(i, act, tdir / f'r{rnd}_s{s}_w{w_idx}_{robots[i]}')

                if run_parallel:
                    m['skill_wall_s'] += max((res.get('wall_s') or 0.0) for res in results.values())
                else:
                    m['skill_wall_s'] += sum((res.get('wall_s') or 0.0) for res in results.values())
                _ = t_wave0

                step_applied_actions: dict[str, str] = {}
                before_snapshot = dict(world.boxes)
                for i, act in runnable:
                    res = results[i]
                    log('skill_result', round=rnd, step=s, wave=w_idx, robot=robots[i], action=act,
                        **{k: v for k, v in res.items() if k not in ('robot', 'action')})
                    if res.get('abort'):
                        aborted = res.get('error') or 'operator_abort'
                        continue
                    if not res.get('ok'):
                        m['actions_failed'] += 1
                        consec_robot_fail[robots[i]] = consec_robot_fail.get(robots[i], 0) + 1
                        if consec_robot_fail[robots[i]] >= 2:
                            aborted = f"consecutive_skill_failures:{robots[i]}:{res.get('abort_reason') or 'unknown'}"
                        continue
                    consec_robot_fail[robots[i]] = 0
                    info = world.apply(i, act)
                    m['actions_executed'] += 1
                    if info['is_handover']:
                        m['handovers'] += 1
                    progressed = True
                    step_applied_actions[agent(i)] = act

                if step_applied_actions:
                    history.append({'state': before_snapshot, 'action': step_applied_actions})
                    log(
                        'state',
                        boxes=dict(world.boxes),
                        targets=dict(world.targets),
                        delivered_boxes=world.delivered_count,
                        delivered=world.delivered,
                    )

                if aborted:
                    break

                # Order-change fault: after first executed action, redirect 1 undelivered box's target sign
                if a.fault == 'order_change' and not order_changed and m['actions_executed'] >= 1 and not world.delivered:
                    order_changed = True
                    cand = next(
                        (b for b in ('box_red', 'box_green', 'box_blue') if not world.is_box_delivered(b)),
                        None,
                    )
                    if cand is not None:
                        old_tgt = world.targets[cand]
                        # Redirect to a different sign not equal to current box location
                        alt_signs = [sg for sg in world.signs if sg != old_tgt and sg != world.boxes[cand]]
                        new_tgt = world.signs[1] if (world.signs[1] in alt_signs) else alt_signs[0]
                        world.targets[cand] = new_tgt
                        announcement = f'Order change: the destination of {cand} is now {new_tgt} (was {old_tgt}).'
                        m['fault_events'] += 1
                        log(
                            'fault',
                            round=rnd,
                            fault_kind='order_change',
                            box=cand,
                            old=old_tgt,
                            new=new_tgt,
                            plan_discarded=True,
                        )
                        break

            if announcement or aborted:
                break

        if aborted:
            log('abort', reason=aborted)
            break

        # HYBRID automatic failover: if central downlink lost r2 command ACK or a cmas round stalled,
        # immediately transition to decentralized `own` mode for remaining rounds!
        if a.mode == 'hybrid' and active_mode == 'cmas' and not world.delivered:
            if lost_r2_in_round > 0:
                active_mode = 'own'
                fallback_triggered = True
                fallback_round = rnd
                fallback_reason = 'downlink_ack_loss_r2'
                log('hybrid_fallback', round=rnd, reason=fallback_reason, lost_r2_commands=lost_r2_in_round)
            elif not progressed and not announcement:
                active_mode = 'own'
                fallback_triggered = True
                fallback_round = rnd
                fallback_reason = 'cmas_round_stall'
                log('hybrid_fallback', round=rnd, reason=fallback_reason)

        if not progressed and not announcement and not world.delivered:
            consec_stalls += 1
            log('stall', round=rnd, consec_stalls=consec_stalls)
            if consec_stalls >= 3:
                log('stall_stop', round=rnd, reason='3_consecutive_stalls')
                break
        else:
            consec_stalls = 0

    wall = time.monotonic() - t_start
    total_boxes = len(world.box_order)
    delivered_boxes = world.delivered_count
    metrics: dict[str, Any] = {
        'trial': tid,
        'task': 'multi3',
        'mode': a.mode,
        'robots': robots,
        'n_robots': len(robots),
        'sign_ids': a.parsed_sign_ids,
        'fault': a.fault,
        'planner': a.planner,
        'pick_policy': a.pick_policy,
        'marker_dict': a.marker_dict,
        'dry_run': a.dry_run,
        'delivered': world.delivered,
        'delivered_boxes': delivered_boxes,
        'total_boxes': total_boxes,
        'R0_delivery_rate': 1.0 if world.delivered else 0.0,
        'box_delivery_rate': round(delivered_boxes / total_boxes, 4),
        'final_boxes': dict(world.boxes),
        'targets': dict(world.targets),
        'box_status': {b: world.is_box_delivered(b) for b in world.box_order},
        'wall_s': round(wall, 1),
        'aborted': aborted,
        'fault_recovered': (world.delivered if a.fault != 'none' else None),
        'fallback_triggered': (fallback_triggered if a.mode == 'hybrid' else None),
        'fallback_round': fallback_round,
        'fallback_reason': fallback_reason,
        **m,
        'llm_latency_s': round(m['llm_latency_s'], 2),
        'skill_wall_s': round(m['skill_wall_s'], 1),
        'repo_sha': sha,
        'judged_by': 'dry_run' if a.dry_run else ('summary_auto' if a.operator_auto else 'operator'),
    }
    (tdir / 'trial_metrics.json').write_text(json.dumps(metrics, indent=2) + '\n')
    log('trial_end', delivered=world.delivered, delivered_boxes=delivered_boxes, wall_s=metrics['wall_s'],
        llm_calls=metrics['llm_calls'], aborted=aborted)
    ev.close()
    aggregate(Path(a.out))
    return metrics


def aggregate(root: Path) -> list[str]:
    rows = [json.loads(p.read_text()) for p in sorted(Path(root).rglob('trial_metrics.json'))]
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault((r['mode'], r['n_robots'], r['fault'], r['planner'], r['dry_run']), []).append(r)
    out = [
        '# Multi-3-Box CMAS vs OWN Comparison',
        '',
        f'{len(rows)} trials in {root}. R0 = all-3-boxes delivered / trials; Box% = mean(delivered_boxes/3).',
        '',
        '| mode | robots | fault | planner | dry | R0 (n/N) | Box% | wall s (med) | LLM calls | prompt tok | '
        'comp tok | handovers | parallel waves | invalid | fault rec | fallback | aborted |',
        '|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|',
    ]
    for k in sorted(groups, key=str):
        g = groups[k]
        n = len(g)
        d = sum(1 for r in g if r.get('delivered'))
        med = sorted(r.get('wall_s', 0.0) for r in g)[n // 2]
        mean = lambda f: round(sum((r.get(f) or 0) for r in g) / n, 1)
        box_pct = round(100.0 * sum(r.get('box_delivery_rate', 0.0) for r in g) / n, 1)
        fr = [r for r in g if r.get('fault') != 'none']
        fr_str = f"{sum(bool(r.get('fault_recovered')) for r in fr)}/{len(fr)}" if fr else '-'
        fb_str = f"{sum(bool(r.get('fallback_triggered')) for r in g)}/{n}" if k[0] == 'hybrid' else '-'
        out.append(
            f"| {k[0]} | {k[1]} | {k[2]} | {k[3]} | {'yes' if k[4] else 'no'} | "
            f"{d}/{n} = {d / n:.2f} | {box_pct:.1f}% | {med} | {mean('llm_calls')} | "
            f"{mean('prompt_tokens')} | {mean('completion_tokens')} | {mean('handovers')} | "
            f"{mean('parallel_steps')} | {sum(r.get('invalid_entries', 0) for r in g)} | "
            f"{fr_str} | {fb_str} | {sum(bool(r.get('aborted')) for r in g)} |"
        )
    (Path(root) / 'comparison_table.md').write_text('\n'.join(out) + '\n')
    return out


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--mode', choices=('cmas', 'own', 'hybrid'))
    p.add_argument('--robots', default='ugrp1,ras2,ras1', help='3 robots in room0,room1,room2 order (default: ugrp1,ras2,ras1)')
    p.add_argument('--sign-ids', default='0,1,2', help='3 sign IDs for room0,room1,room2 (default: 0,1,2)')
    p.add_argument('--fault', choices=('none', 'drop_r2_persistent', 'order_change'), default='none')
    p.add_argument('--planner', choices=('nemotron', 'replay'), default='replay')
    p.add_argument('--nim-model', default=NIM_MODEL_DEFAULT)
    p.add_argument('--thinking', action='store_true')
    p.add_argument('--max-tokens', type=int, default=2048)
    p.add_argument('--pick-policy', choices=('act', 'deterministic'), default='act')
    p.add_argument('--marker-dict', choices=('auto', 'apriltag36h11', '4x4_50'), default='apriltag36h11')
    p.add_argument('--door-directions', default='', help='optional overrides robot=dir or robot:door=dir')
    p.add_argument('--wb-temp', default='auto')
    p.add_argument('--sequential', action='store_true', help='disable parallel wave ThreadPoolExecutor (debug)')
    p.add_argument('--check-nim', action='store_true')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--hosts', default='', help='robot=ip,...')
    p.add_argument('--no-ssh', action='store_true', help='skip SSH battery/WB checks (TCP :8765 only for sim_twin)')
    p.add_argument('--sim-calibration', default='', help='single path or robot=path,...')
    p.add_argument('--operator-auto', action='store_true')
    p.add_argument('--config-dir', type=Path, default=KIT / 'configs')
    p.add_argument('--repo', type=Path, default=REPO_DEFAULT)
    p.add_argument('--allow-sha', action='store_true')
    p.add_argument('--model', default=MODEL_DEFAULT)
    p.add_argument('--actor-python', default=ACTOR_PY_DEFAULT)
    p.add_argument('--cap-s', type=float, default=240.0)
    p.add_argument('--out', type=Path, default=KIT / 'runs' / 'multi3_comm_exp')
    p.add_argument('--aggregate', type=Path, help='only rebuild comparison_table.md under this directory')
    return p


def main(argv: list[str] | None = None) -> int:
    p = build_parser()
    a = p.parse_args(argv)
    if a.check_nim:
        return check_nim(a.nim_model)
    if a.aggregate:
        print('\n'.join(aggregate(a.aggregate)))
        return 0
    if not a.mode:
        p.error('--mode is required')
    robots = [r.strip() for r in a.robots.split(',') if r.strip()]
    if len(robots) != 3 or len(set(robots)) != 3:
        p.error('--robots must specify 3 distinct robots (room0,room1,room2)')
    try:
        sign_ids = [int(x.strip()) for x in a.sign_ids.split(',') if x.strip() != '']
    except ValueError:
        p.error('--sign-ids must be 3 comma-separated non-negative integers')
    if len(sign_ids) != 3 or len(set(sign_ids)) != 3 or any(s < 0 for s in sign_ids):
        p.error('--sign-ids must have 3 distinct non-negative integers')
    a.parsed_sign_ids = sign_ids

    door_dirs: dict[str, str] = {}
    if a.door_directions:
        for item in [x.strip() for x in a.door_directions.split(',') if x.strip()]:
            if '=' not in item:
                p.error(f'invalid --door-directions entry {item!r}')
            rk, dv = [s.strip() for s in item.split('=', 1)]
            if dv not in ('left', 'right'):
                p.error(f'direction must be left or right, got {dv!r}')
            door_dirs[rk] = dv
    a.parsed_door_directions = door_dirs

    if str(a.wb_temp).lower() != 'auto':
        try:
            int(a.wb_temp)
        except ValueError:
            p.error('--wb-temp must be "auto" or integer Kelvin')
    else:
        a.wb_temp = 'auto'

    for rb in robots:
        cfg = resolve_calibration(a.config_dir, rb, a.sim_calibration)
        if not cfg.exists() and not a.dry_run:
            p.error(f'missing calibration config {cfg}')

    m = run_trial(a)
    print(json.dumps({
        k: m[k] for k in (
            'trial', 'mode', 'fault', 'delivered', 'delivered_boxes', 'R0_delivery_rate',
            'box_delivery_rate', 'wall_s', 'llm_calls', 'prompt_tokens', 'completion_tokens',
            'handovers', 'parallel_steps', 'serialized_door_conflicts', 'invalid_entries',
            'fault_events', 'fault_recovered', 'fallback_triggered', 'fallback_round', 'aborted',
        )
    }))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
