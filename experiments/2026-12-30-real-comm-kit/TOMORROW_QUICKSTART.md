# Tomorrow Morning 1-Command Launch Runbook (내일 바로 실행용 퀵스타트)

> **Goal**: Run the full **6-trial 3-Robot Ping-Pong `CMAS vs OWN` Real ACT Experiment** (`ugrp1` Room 0 ↔ `ras1` Room 1 ↔ `ras2` Room 2) using **zero-shot 3-color ACT (`solo-act-model-wide1-histmask-seg-step8000/actor`)** + **live NVIDIA NIM (`nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`)**, with automatic `comparison_table.md` and `comparison_charts.png` generation.

---

## 0. Pre-Launch Checklist (전날 밤 / 아침 2분 점검)

- [ ] **배터리 완충 (Overnight Full Charge)**: 3대 모두 완충 (**`>= 8,100 mV`**, 특히 오늘 `6,686 mV`로 급락했던 **`ras1` 배터리 팩** 교체/완충 필수!).
- [ ] **네트워크 / 핫스팟 (Network & Tailscale)**: 공유기/핫스팟 ON -> 3대 전원 ON -> 1분 대기 후 `tailscale status`에서 `ugrp1`, `ras1`, `ras2` 모두 `active` 확인.
- [ ] **아레나 배치 (1×3 Arena Setup)**:
  - **Room `ID 0`**: `ugrp1` 중앙 배치 + **GREEN 큐브** `ugrp1` 정면 ~25 cm 바닥 배치 + `AprilTag 36h11 ID 0` 벽면 부착 확인.
  - **Room `ID 1`**: `ras1` 중앙 배치 + `AprilTag 36h11 ID 1` 벽면 부착 확인 (다른 큐브는 치워두면 깔끔).
  - **Room `ID 2`**: `ras2` 중앙 배치 + `AprilTag 36h11 ID 2` 벽면 부착 확인.
  - 출입구 `0|1` (ugrp1→ras1) 및 `1|2` (ras1→ras2) 장애물 없음 확인.

---

## 1. Exact 3 Launch Commands (아침 실행 3단계)

작업 디렉토리 이동:
```bash
cd experiments/2026-12-30-real-comm-kit
```

### Step 1 — Fleet Preflight & Start Servers (3/3 GO, `>= 7,800 mV` 확인)
```bash
bash preflight_fleet.sh --apply --start-servers
```
- 출력 표에서 `ugrp1`, `ras1`, `ras2` **3/3 `GO`**, `AUTO_WB = 1 (OK)`, `SERVER = UP`, 배터리 `>= 7,800 mV` 권장 (하드 안전 컷오프 `6,850 mV`).
- *(선택)* NIM 헬스체크 (API 키 출력 없음):
  ```bash
  python3 run_real_comm_exp.py --check-nim
  ```

### Step 2 — Full 6-Trial 3-Robot Ping-Pong Real ACT Suite (원커맨드 본 실험!)
```bash
bash run_3r_live_suite.sh --color green --out runs/live_3r_act_final
```
자동 실행 순서 (Ping-Pong으로 사람 리셋 최소화):
| Trial | Mode | Fault | Direction & Robots | Signs | Door Directions |
|---:|---|---|---|---|---|
| 1 | `CMAS` | `none` | Forward `0→1→2` (`ugrp1,ras1,ras2`) | `0,1,2` | `ugrp1=right,ras1=right,ras2=left` |
| 2 | `OWN` | `none` | Reverse `2→1→0` (`ras2,ras1,ugrp1`) | `2,1,0` | `ras2=left,ras1=left,ugrp1=right` |
| 3 | `CMAS` | `drop_r2` | Forward `0→1→2` (`ugrp1,ras1,ras2`) | `0,1,2` | `ugrp1=right,ras1=right,ras2=left` |
| 4 | `OWN` | `drop_r2` | Reverse `2→1→0` (`ras2,ras1,ugrp1`) | `2,1,0` | `ras2=left,ras1=left,ugrp1=right` |
| 5 | `CMAS` | `order_change` | Forward `0→1→2` (reroutes → `ID 1`) | `0,1,2` | `ugrp1=right,ras1=right,ras2=left` |
| 6 | `OWN` | `order_change` | Reverse `2→1→0` (reroutes → `ID 1`) | `2,1,0` | `ras2=left,ras1=left,ugrp1=right` |

완료 시 자동 생성:
- `runs/live_3r_act_final/comparison_table.md`
- `runs/live_3r_act_final/comparison_charts.png` (200 DPI, Okabe-Ito 2×2 chart)

### Step 3 — Single-Trial Resume / Recovery & Post-Run Repo Sync
- 특정 Trial만 재개 (서버 재시작 없이 빠르게 이어서 실행, 예: Trial 3~6만):
  ```bash
  bash run_3r_live_suite.sh --color green --only 3,4,5,6 --no-fleet-apply --out runs/live_3r_act_final
  ```
- 결과 표/차트만 재생성:
  ```bash
  python3 run_real_comm_exp.py --aggregate runs/live_3r_act_final
  python3 plot_comm_results.py runs/live_3r_act_final
  ```
- 실험 완료 후 최종 포트폴리오 레포(`UGRP-Sim2Real-MultiRobot-Final`)에 라이브 결과 반영:
  ```bash
  FINAL_REPO="${FINAL_REPO:-<path/to/UGRP-Sim2Real-MultiRobot-Final>}"
  cp runs/live_3r_act_final/comparison_table.md "$FINAL_REPO/results/live_3r_comparison_table.md"
  cp runs/live_3r_act_final/comparison_charts.png "$FINAL_REPO/results/figures/cmas_vs_own_3r_live_chart.png"
  # Privacy-check images (no faces/hands/IPs) before committing & pushing to origin main!
  ```

---

## 2. Verified Hardware Safety & Robustness Guards (오늘 검증 완료)

| Guard | Value / Behavior |
|---|---|
| **Battery hard cutoff** | `>= 6,850 mV` (`check_battery_ssh` 6-sample I2C glitch filter + preflight gate) |
| **Wrist servo 4 cap** | `raw s4 <= 2,400` enforced on every pose, smooth move, and 10 Hz ACT tick |
| **Wheel speed & pulse cap** | `0.0` or `[0.31, 0.40]`, `dur <= 0.15 s` (`<= 0.10 s` in ACT ticks), wheels stopped + `Auto WB=1` restored in `finally` |
| **Mid-carry abort protection** | If Stage 2 fails while holding a cube (`handoff_pose` / `pan_hold_check.ok`), `run_real_comm_exp.py` aborts immediately — never re-runs open-gripper `init_servos` to drop the cube; also aborts after 2 consecutive failures on the same robot |
| **Visual wall & stall guards** | `WallStallTracker` / `WallContactStallTracker`: stiction boost capped at 1× `+0.01 s`; rolling 3-pulse window (`< 4.0 px`, fine-pulse `dur <= 0.06` scaled to `< 2.0 px`); stagnant-only cumulative cap; `analyze_wall_proximity` blocks strafing into visible side walls |
| **Cube search & approach** | `FAR_SEARCH` raw fallback (`detect_color_raw` catches bottom-edge cubes clipped by `ugrp1` warp) + wall-guarded 360° chassis spin; `NEAR` upper-half raw `fwd` creep (`cy < 240`); conservative diamond orbit (`> 24°`, max 2 orbits) + blur re-read |
| **Doorway & sign safety** | `analyze_front_wall_clearance` pre-spin backoff + checked before every `DOOR_APPROACH` `fwd`/`rot`; off-center gap centering (`|dx| <= 80`) before approach; lost-gap blind `rot` capped `<= 2` + back & pan re-scan + `door_lost_step{N}.jpg` snapshots; `SIGN` `found_pan` `last_dx` sign fix |
| **Real ACT policy** | `--pick-policy act` (`solo-act-model-wide1-histmask-seg-step8000/actor`), zero hardcoded fallback, OOD retract guard (`MAX_ACT_SLEW_PWM=120`), bottom-edge blue/red glare recovery, background model loading + lazy `seg5` cache |
