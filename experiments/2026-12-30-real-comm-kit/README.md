# Real-Robot Green-Room, Zero-Shot 3-Color ACT & `CMAS vs OWN` Experiment Kit (2026-12-30 / 2026-12-31)

Self-contained real-robot skill runner, zero-shot 3-color × 3-robot ACT Transformer policy executor, multi-robot `CMAS vs OWN` communication-architecture harness, fleet preflight helper, calibrated green-room configs, and printable AprilTag 36h11 wall-sign cut-guides for UGRP MasterPi robots (`ras1`, `ras2`, `ugrp1`). Uses only each robot's onboard wrist camera — no overhead camera required.

---

## Directory Index

| Path | Description |
| --- | --- |
| `green_room_skill.py` | Unified 4-mode physical skill CLI (`pick`, `pick-and-sign-place`, `pick-and-door-place`, `door-to-pick`) with deterministic or `--pick-policy act` dispatch, 4-color cube detection (`red`, `blue`, `green`, `yellow`), carpet doorway + AprilTag `36h11` / ArUco `4x4_50` auto-detection, wall-collision & visual-stall guards, speedups, diamond-angle auto-orbit, and RAW pan-hold verification. |
| `act_3color_pick.py` | Zero-shot 3-color (`red`/`blue`/`green` + `yellow`) × 3-robot (`ras1`/`ras2`/`ugrp1`) closed-loop ACT Transformer (`step8000`) executor via color-agnostic `seg5_v1` target injection, per-rig optical canonicalization, bidirectional canonical servo calibration (hard raw `s4 <= 2400`), wall-safe approach, and optional doorway / AprilTag sign placement. |
| `test_green_room_skill.py` | Offline unit & mocked-session test suite (**54 tests**) covering per-rig `s4` caps, color profiles, dark-green-wall rejection, shadow-fallback pan-hold checks, diamond auto-orbit, wall-collision & visual-stall guards, WB transitions, `--skip-pick --handoff-pose` carry invariants, carpet doorway & AprilTag/ArUco sign recovery. |
| `test_act_3color_pick.py` | Offline & real-ACT-model verification suite (**27 tests**) covering bidirectional canonical-to-rig servo calibration (`ras1`, `ras2`, `ugrp1`), optical canonicalization, `seg5_v1` injection, wheel-speed clamping (`<= 0.40`), safety invariants, and real `step8000` actor inference. |
| `run_real_comm_exp.py` | Multi-robot `CMAS` vs `OWN` experiment orchestrator (2-robot or 3-robot room line; `none`, `drop_r2`, `order_change` faults; `--pick-policy deterministic|act`; `--skill-mode mixed|sign|door`; live NVIDIA NIM `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` or offline `replay`; markdown comparison aggregator). |
| `preflight_fleet.sh` | Zero-motion fleet readiness & sync script (SSH reachability, active-session idle guard, `/dev/video0` lock check, I2C battery voltage gate `>= 6850 mV`, Auto WB=1 restore, optional `--apply --start-servers`). |
| `REAL_EXP_PLAYBOOK.md` | Fast-track operator runbook from wall-sign printing through fleet preflight, single-skill smoke checks, and live `CMAS vs OWN` trials. |
| `configs/ras1_green_20261223.json` | Calibrated `ras1` green-room profile (`servos.4.offset_pwm = -100`, 0-FP `WB=3800 K` red HSV/glare mask, wheel deadband fix). |
| `configs/ras2_green_oof_v2.json` | Calibrated `ras2` green-room profile (`servos.4.offset_pwm = 0`, `s4 <= 2400` safe cap, continuous wheel curve). |
| `configs/ugrp1_exp.json` | Calibrated `ugrp1` profile (`servos.4.offset_pwm = 0`, `s4 <= 2400` safe cap). |
| `markers/apriltag36h11_id0_1_2_80mm_A4.pdf` | Printable A4 100%-scale cut-guide PDF for `AprilTag 36h11` IDs `0, 1, 2` at **80 mm × 80 mm** (recommended). |
| `markers/apriltag36h11_id0_1_2_120mm_A4.pdf` | Printable A4 100%-scale PDF for `AprilTag 36h11` IDs `0, 1, 2` at **120 mm × 120 mm**. |
| `markers/page-{2,3,4}.png` | Rendered `ArUco DICT_4X4_50` sign fixtures (IDs `11`, `12`, `13`) used by offline detection tests. |
| `fixtures/*.jpg` | Real wrist-camera test frames (`ras1` blue, `ras2` red, `ugrp1` green, green-wall negative, close-up overlays) used by `test_act_3color_pick.py`. |

---

## Honest Verified Results

### A. Dec 31 — Zero-Shot 3-Color × 3-Robot Real ACT, Wall/Stall Guards & 30-Trial NIM Dry-Run Verification

All items below were independently audited on 2026-12-31 with zero retraining of the `solo-act-model-wide1-histmask-seg-step8000` ACT checkpoint:

| Verification Item | Scope | Verified Outcome | Key Measurements / Notes |
| --- | --- | --- | --- |
| **Zero-Shot 3-Color × 3-Robot Real ACT Picks** | **Live hardware** (`ras1`, `ras2`, `ugrp1`; `red`, `blue`, `green`) | **4/4 audited REAL ACT picks rigid-held** (`policy=="act"`, zero retraining) | Audited pan-hold shifts: **`0.50 px`** (`ras2` red), **`1.41 px`** (`ras1` blue), **`1.50 px`** (`ugrp1` green, shadow-fallback verified + placed at `AprilTag ID 0` `finished=True`), **`1.58 px`** (`ras2` red demo). All 4 respected **`max_raw_s4 <= 2313 <= 2400`** and `wb_restored==true`. (Note: in 2 of the 4 combined sweep runs, Stage 1 pick succeeded cleanly while Stage 2 sign search timed out before wall-guard/speedup tuning.) |
| **Wall-Collision & Visual-Stall Guards + Speedup** | Code + offline regression | **Verified** | Added wall-collision and visual-stall guards, runtime wheel-speed clamping (`0.0` or `[0.31, 0.40]` in `act_3color_pick.py`, `[0.33, 0.40]` in `green_room_skill.py`), and **2.5–3.5×** motion/vision speed optimization. |
| **Offline Unit & Real-ACT Model Suites** | Offline + real `step8000` weights | **81 / 81 PASS** (+ 8/8 Dec 23 door-v2 tests = **89/89**) | `test_green_room_skill.py`: **54 passed**; `test_act_3color_pick.py`: **27 passed**; `py_compile` (all 5 `.py` files) + `bash -n preflight_fleet.sh` PASS. |
| **Live NVIDIA NIM `CMAS vs OWN` Planning Benchmark** | **Dry-run planning benchmark** (30 trials, `--pick-policy act`, live NIM + replay) | **30 / 30 `R0 = 1.00`**, `aborted = 0`, `fault_recovered = 100%` | Live `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` (`--check-nim` HTTP 200, **`0.419 s`**): 18/18 live NIM (9/9 `cmas` + 9/9 `own`) + 12/12 `replay`. On 3-robot `none`/`drop_r2`/`order_change`: **`CMAS` = 2 LLM calls / ~744–762 prompt tokens (`invalid = 0`)** vs **`OWN` = 6–18 LLM calls / ~2,476–8,093 prompt tokens**. *(Dry-run planning benchmark — live 3-robot physical execution runs once robot batteries finish charging.)* |

### B. Dec 30 — Baseline Deterministic `ras2` Green-Room & NIM Verification

| Verification Item | Verified Outcome | Key Measurements / Notes |
| --- | --- | --- |
| **`ras2` calibrated floor-touch & alignment** | Calibrated in `RIG_PRESETS['ras2']` | `s3=1155`, `s4=1930`, `s5=2410`, `target_cx=270` (`servos.4.offset_pwm = 0`, hard cap `s4 <= 2400`). |
| **`ras2` Red 30 mm cube pick (deterministic)** | **2 / 2 rigid holds** | Pan-hold shift **`0.71 px`** (including FAR-search repeat). |
| **`ras2` Blue 30 mm cube pick (deterministic)** | **1 / 1 rigid hold** | Pan-hold shift **`0.5 px`** with automatic diamond-orientation orbit. |
| **`ras2` Blue cube → `AprilTag 36h11 ID 0` E2E placement** | **1 / 1 `finished=true`** | Full `pick-and-sign-place` (`--color blue --sign 0 --marker-dict auto`), zero `init_servos` while carrying. |
| **Dec 30 NIM & dry-run matrix** | Verified | `12/12` dry-run matrix PASS (`CMAS`/`OWN` × faults). |

---

## Quickstart

### 1. Offline Verification (No Hardware Needed)

```bash
python3 -m py_compile green_room_skill.py test_green_room_skill.py act_3color_pick.py test_act_3color_pick.py run_real_comm_exp.py
bash -n preflight_fleet.sh
python3 -m pytest -q test_green_room_skill.py

# With a torch+lerobot venv and ACT checkpoint path:
UGRP_ACT_MODEL=<path/to/solo-act-model-wide1-histmask-seg-step8000/actor> \
  <act-venv-python> -m pytest -q test_act_3color_pick.py
```

### 2. Environment & Preflight

Configure SSH aliases (`ras1`, `ras2`, `ugrp1`) in `~/.ssh/ugrp_robots.conf` (or set `UGRP_SSH_CONFIG` / `SSHCFG`) and place your NVIDIA NIM key in `~/.config/nvidia/api_key` (mode `0600`).

```bash
export UGRP_REPO_ROOT="$(cd ../.. && pwd)"   # repo root containing real_robot/
export UGRP_ACT_MODEL="<path/to/solo-act-model-wide1-histmask-seg-step8000/actor>"
export UGRP_ACTOR_PYTHON="<path/to/.venv-act/bin/python>"

# NIM connectivity check
python3 run_real_comm_exp.py --check-nim

# Read-only fleet check (zero writes, zero motion)
bash preflight_fleet.sh

# Sync configs/runtime, restore Auto WB=1, and start robot servers
bash preflight_fleet.sh --apply --start-servers
```

### 3. Single-Skill Smoke Test (Dry-Run First)

```bash
# Deterministic or --pick-policy act dry-run check (zero motion)
python3 green_room_skill.py pick-and-sign-place \
  --rig ras2 --color blue --pick-policy act --host <RAS2_IP> --ssh-target ras2 \
  --calibration configs/ras2_green_oof_v2.json \
  --sign 2 --marker-dict apriltag36h11 --min-battery-mv 6850 \
  --out-dir ./runs/smoke_ras2_tag2 --dry-run

# Remove --dry-run for live execution once preflight reports GO.
```

### 4. Multi-Robot `CMAS vs OWN` Experiment

```bash
# Offline dry-run with AprilTag 36h11 IDs 0,1,2 and --pick-policy act
python3 run_real_comm_exp.py --mode cmas --robots ugrp1,ras1,ras2 \
  --sign-ids 0,1,2 --marker-dict apriltag36h11 --pick-policy act \
  --skill-mode mixed --planner replay --dry-run

# Live run + comparison table aggregation (see REAL_EXP_PLAYBOOK.md for full fault sweep)
python3 run_real_comm_exp.py --mode cmas --robots ugrp1,ras1,ras2 \
  --sign-ids 0,1,2 --marker-dict apriltag36h11 --pick-policy act \
  --skill-mode mixed --fault none --planner nemotron --out ./runs/live_3r
python3 run_real_comm_exp.py --aggregate ./runs/live_3r
```

See [REAL_EXP_PLAYBOOK.md](REAL_EXP_PLAYBOOK.md) for the full step-by-step live runbook.

---

## Mandatory Hardware Safety Invariants

- **Battery cutoff**: Hard abort below **`6,850 mV`** (with I2C glitch filtering for `5000..9000 mV`).
- **Servo `s4` mechanical limit**: `ras2` and `ugrp1` (`servos.4.offset_pwm = 0`) enforce **`s4 <= 2400`** across all static presets and runtime commands; `ras1` (`offset_pwm = -100`) enforces logical `s4 <= 2500` (raw `s4 <= 2400`).
- **Wheel-speed clamping**: All runtime wheel commands are clamped to `<= 0.40`.
- **Carrying gripper lock**: `init_servos` is **never** called while holding a cube (`s1 <= 1700` preserved until floor-touch release).
- **White balance handoff**: `red` Stage 1 pick uses `WB=3800 K`; `blue`/`green`/`yellow` pick, Stage 2 doorway/sign search, and `finally` cleanup always restore **`Auto WB=1`**.
- **Secrets hygiene**: API keys and SSH credentials are never printed, logged, or committed.
