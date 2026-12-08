# Real-World Sim2Real Stress Simulation Suite (Suites 2 & 3)

작성일: 2026-12-06 (UTC)

## 1. 시뮬레이터(`A=21.3k`) vs 실로봇(`A=12.5k`) 큐브 겉보기 크기 격차 원인 분석

`ras1_pick_01`(`d_hat=20.4 cm`, `A=12,505 px`)과 `ras2-pick-08`(`A=12,099 px`)에서 실물 큐브가 시뮬레이터(`A=21,289 px`) 대비 면적 **57–59%** (선형 **75–77%**)로 작게 보이는 원인을 MuJoCo 기하와 광학식으로 분해하면:

1. **물리적 큐브 크기 차이 (주원인, -32.0% 면적)**:
   - 시뮬레이터 (`sim/zone_arena.py:46`): `BOX_HALF = (0.017, 0.020, 0.016)` → **`34 mm (깊이) × 40 mm (파지 폭) × 32 mm (높이)`** 직육면체.
   - 실로봇 (`ras1`/`ras2`): **`30 × 30 × 30 mm`** 정육면체.
   - `NEAR_POSTURE` 하향 카메라(피치 ~50°)에서 정면 40 mm 면을 볼 때 투영 면적비 `A_real / A_sim_wide = 30*(30*cos50° + 30*sin50°) / [40*(32*cos50° + 34*sin50°)]` = **`0.680`** (-32.0%).
2. **카메라 초점거리 vs 스탠드오프 거리 (잔여 -15% 면적)**:
   - `ras1`은 stock 렌즈(`fx=619.52, fy=622.17`)와 `SimCameraWarp(f_real=620.8)`를 써서 `K_SIM`과 초점거리가 1:1 일치하므로 초점거리 격차는 아님.
   - `NEAR_POSTURE`에서 카메라 렌즈에서 큐브까지 실제 거리(`~12 cm`)가 `d_base ≈ 20 cm` 기준 1.0–1.5 cm 더 멀어지면 `(12/13)^2 = 0.852`(-14.8%) 축소됨.
   - 합성 면적비: `0.680 × 0.852 = 0.579` → 실측 `ras1` (`0.587`) 및 `ras2` (`0.568`)와 정확히 일치.
3. **MuJoCo 30 mm 파지 물리 주의점 (`sim/zone_cargo.py:39`)**:
   - MuJoCo 그리퍼 조(jaw)는 pulse `1500`에서 **`29 mm`**까지 닫힘 (`40 mm` 박스: 조당 `5.5 mm` 압축 = `6.6 N` 파지력; **`30 mm` 큐브: 조당 `0.5 mm` 압축 = `0.6 N`**).
   - 따라서 Suite 3는 물리 리프트(`lift_success`, `physical_success`)와 별도로 **시각적 ACT 반응(`arm_reached`, `gripper_closed`, `close_finger_lat_mm`, `max_finger_force_N`)**과 **접근 중 그리퍼 팁 충돌 안전성(`approach_bump_mm > 5 mm`, `approach_finger_contact_ticks`)**을 함께 기록하여 시각적 인계 거리 효과와 MuJoCo 29 mm 조 하한을 분리 측정함.

---

## 2. Suite 2 & Suite 3 구성 (모두 opt-in, 기본값 OFF)

- **신규 평가 모듈**: `harness/sim2real_stress_v1.py`
  - `scale_target_box_xml()`: MuJoCo XML의 대상 박스 `<geom type="box">`와 `<body pos z>`를 `30×30×30 mm`로 축소(바닥 밀착).
  - `strip_sim_camera_rim()`: 시뮬레이터 어안 검은 모서리를 회색 `(128,128,128)`으로 치환하여 실로봇 `SimCameraWarp` 환경 재현 (`UGRP_SEG5_SIM_RIM=0` vs `=1` 폐루프 A/B 검증용).
  - `wrap_aligner_target_distance()`: `face_align.py`를 수정하지 않고 `contact_x_m` 오프셋으로 인계 거리(`16/17/18/20 cm`)를 정밀 스윕.
  - `summarize_episode()` / `aggregate_condition()`: 리프트, 풀 성공, 팔 하강, 그리퍼 닫힘, 인계 시점 `A`/`cy`/`|lat|`/`fwd`, 접근 충돌(`approach_bump_mm`, `approach_finger_contact_ticks`) 집계.
- **러너 훅**: `scripts/run_grasp_act_student.py`에 `--box-size-mm`, `--sim-gray-corners`, `--handover-distance-m` 및 `POSE_LOG=1` 추가 (모두 기본 OFF).
- **통합 실행기**: `scripts/run_sim2real_stress_suite.py`

---

## 3. GCP CPU MuJoCo VM 실행 명령

```bash
# 1) 드라이런 (잡 매니페스트 및 조건 수 확인 — MuJoCo 불필요)
python3 scripts/run_sim2real_stress_suite.py \
  --suite all \
  --plans-dir <PLANS_DIR> \
  --protocol <PROTOCOL_JSON> \
  --histmask-model <HISTMASK_ACTOR_DIR> \
  --step4000-model <STEP4000_ACTOR_DIR> \
  --wheel-dr-config configs/wheel_dr/measured_ras2_ugrp1_20261205.json \
  --sim-python <SIM_PYTHON> \
  --actor-python <ACTOR_PYTHON> \
  --out <OUT_DIR> \
  --dry-run

# 2) Suite 2: 40 wide-eval plans + measured_ras2_ugrp1_20261205.json WheelDR (align_only_v1 far)
python3 scripts/run_sim2real_stress_suite.py \
  --suite suite2 \
  --plans-dir <PLANS_DIR> \
  --protocol <PROTOCOL_JSON> \
  --histmask-model <HISTMASK_ACTOR_DIR> \
  --wheel-dr-config configs/wheel_dr/measured_ras2_ugrp1_20261205.json \
  --sim-python <SIM_PYTHON> \
  --actor-python <ACTOR_PYTHON> \
  --out <OUT_DIR> \
  --jobs 10

# 3) Suite 3: 30mm 큐브 + 16/17/18/20 cm 인계 스윕 (histmask no-rim vs sim-rim vs step4000, 16 seeds)
python3 scripts/run_sim2real_stress_suite.py \
  --suite suite3 \
  --plans-dir <PLANS_DIR> \
  --protocol <PROTOCOL_JSON> \
  --histmask-model <HISTMASK_ACTOR_DIR> \
  --step4000-model <STEP4000_ACTOR_DIR> \
  --sim-python <SIM_PYTHON> \
  --actor-python <ACTOR_PYTHON> \
  --out <OUT_DIR> \
  --suite3-seeds 91000,91001,91002,91003,91004,91005,91006,91007,91008,91009,91010,91011,91012,91013,91014,91015 \
  --suite3-distances 0.16,0.17,0.18,0.20 \
  --jobs 10
```

---

## 4. MuJoCo 폐루프 검증 결과 (Suite 1–3, 2026-12-06, 총 264/264 `rc=0`)

### 4.1 Suite 1: `align-osc-fix` 고이득 스트레스 조건 D & E (80/80 `rc=0`)

프로토콜: 40개 wide-eval 플랜 (`seeds 91000..91039`, cyan 20 / red 20), `solo-act-model-wide1-histmask-seg-step8000`, `--align-only-v1 far`, `cap_s=200`, `rot=2.5x, fwd=1.5x, strafe=1.5x, carry=1`, `lat=+0.14` (D) / `lat=-0.14` (E).

| 지표 | Pre-fix D (`p5d`) | `align-de-fix` D (`p5d_fix`) | **`align-osc-fix` D (`p5d_osc`)** | Pre-fix E (`p5e`) | `align-de-fix` E (`p5e_fix`) | **`align-osc-fix` E (`p5e_osc`)** |
|---|---:|---:|---:|---:|---:|---:|
| **Physical Lift** | 11/40 (27.5%) | 35/40 (87.5%) | **37/40 (92.5%)** | 9/40 (22.5%) | 28/40 (70.0%) | **35/40 (87.5%)** |
| **Full (lift + release)** | 11/40 | 35/40 | **37/40 (92.5%)** | 9/40 | 25/40 | **35/40 (87.5%)** |
| **색상별 (cyan / red)** | 1/20 / 10/20 | 16/20 / 19/20 | **18/20 / 19/20** | 1/20 / 8/20 | 10/20 / 18/20 | **17/20 / 18/20** |
| **`aligned_wide_face`** | 11/40 | 35/40 | **39/40** | 9/40 | 25/40 | **37/40** (+1 narrow) |
| **`alignment_budget`** | 0/40 | 5/40 | **1/40** (`91033`) | 0/40 | 11/40 | **0/40** |
| **`quality_exhausted`** | 29/40 | 0/40 | **0/40** | 31/40 | 1/40 | **2/40** (`91021`, `91033`) |
| **정렬 펄스 중앙값** | 29 | 10 | **11.0** | 30 | 18 | **11.0** |

- **D+E 합산 진전**: Lift `20/80 (25.0%)` → `63/80 (78.8%)` → **`72/80 (90.0%)`**; Full `20/80` → `60/80` → **`72/80 (90.0%)`**.
- `TURN_DURATION_LADDER`가 `rot=2.5x` 부호 반전 진동 시 펄스 폭을 `0.05 s` 미만(`0.035 / 0.025 / 0.020 s`)으로 자동 단축하여 `alignment_budget` 타임아웃을 `16/80 → 1/80` (E에서는 **`0/40`**)으로 제거함.

### 4.2 Suite 2: 연속 실측 `WheelDR` 폐루프 (`suite2_wheel_dr`, 40/40 `rc=0`)

프로토콜: 40개 wide-eval 플랜 (`seeds 91000..91039`), `histmask-8k`, `--align-only-v1 far` (`align-osc-fix` 포함), 에피소드별 연속 `UGRP_WHEEL_DR_CONFIG=configs/wheel_dr/measured_ras2_ugrp1_20261205.json`, `cap_s=200`.

| 항목 | 결과 |
|---|---|
| **Physical Lift** | **`37/40` (92.5%, Wilson 95% `0.80–0.97`)** |
| **Full (lift + release)** | **`37/40` (92.5%)** |
| **색상별 (cyan / red)** | **cyan `18/20`, red `19/20`** |
| **정렬 종료 상태** | `aligned_wide_face = 37`, `aligned_unverified_face = 2`, `quality_exhausted = 1` (`91033`), **`alignment_budget = 0/40`** |
| **인계 및 안전성** | `arm_reached = 40/40`, `gripper_closed = 40/40`, 인계 `fwd` 중앙값 **`207.5 mm`**, `\|lat\|` 중앙값 **`3.84 mm`**, `approach_bump (>5 mm) = 0/40 (0.0 mm)`, `approach_finger_contact = 0/40`, 최대 파지력 중앙값 **`5.2 N`** |

- 실로봇 측정 기반 연속 `WheelDR` 환경에서도 명목 조건(`p5nom`, `38/40`)과 1 에피소드 차이의 **92.5% 풀 리프트+릴리스** 성능을 유지함 (실패 3건: `91000`, `91003` `lift_not_stable`; `91033` `quality_exhausted`).

### 4.3 Suite 3: `30×30×30 mm` 큐브 인계 거리 스윕 & `UGRP_SEG5_SIM_RIM` A/B (144/144 `rc=0`)

프로토콜: 12개 균형 시드 (`91000..91011`, red 6 + cyan 6) × 4개 인계 거리 (`16, 17, 18, 20 cm`) × 3개 조건 (`histmask_gray_norim`, `histmask_gray_simrim`, `step4000_gray_norim`), `--box-size-mm 30,30,30`, `--sim-gray-corners`, `--align-only-v1 look_down`, `UGRP_DARK_V_MAX=0`, `cap_s=200`.

*참고*: MuJoCo `sim/zone_cargo.py:39`의 `29 mm` 조 하한 때문에 `30 mm` 큐브 물리 리프트는 전 조건 `0/12`이므로, **핑거 협지(`F > 0.1 N`), `Fmed`/`Fmax`, 닫힘 시점 핑거-큐브 오차 `(dx_past, |dy|, dz)`**로 실제 파지 정확도를 평가함.

| 조건 (`30×30×30 mm`, `n=12`) | 인계 `fwd` | `A640` / `cy` | Bump / Contact | `F > 0.1 N` | `Fmed` / `Fmax` | 핑거-큐브 `(dx_past, \|dy\|, dz)` | ACT `mov%` |
|---|---:|---:|:---:|---:|---:|---|---:|
| `histmask_gray_simrim_16cm` | 168.1 mm | 5080 / 411 | `0/12` / `0/12` | `0/12` | 0.00 / 0.00 N | `+32.2 mm, 4.2 mm, +8.2 mm` | 36.2% |
| `histmask_gray_simrim_17cm` | 173.8 mm | 6924 / 396 | `0/12` / `0/12` | `0/12` | 0.00 / 0.00 N | `+26.5 mm, 3.4 mm, +8.1 mm` | 35.5% |
| **`histmask_gray_simrim_18cm`** | 185.6 mm | 7612 / 360 | `0/12` / `0/12` | **`10/12`** | **0.71 / 1.03 N** | `+15.1 mm, 1.8 mm, +8.5 mm` | 34.5% |
| **`histmask_gray_simrim_20cm`** | **206.4 mm** | **7110 / 293** | **`0/12` / `0/12`** | **`12/12`** | **1.03 / 3.18 N** | **`-5.1 mm, 0.1 mm, +8.3 mm`** | **34.9%** |
| `histmask_gray_norim_16cm` | 168.1 mm | 5080 / 411 | `0/12` / `0/12` | `0/12` | 0.00 / 0.00 N | (큐브 너머 과전진) | — |
| `histmask_gray_norim_17cm` | 173.8 mm | 6924 / 396 | `0/12` / `0/12` | `0/12` | 0.00 / 0.00 N | (큐브 너머 과전진) | — |
| `histmask_gray_norim_18cm` | 185.6 mm | 7612 / 360 | `0/12` / `0/12` | `6/12` | 0.20 / 1.21 N | `+17.4 mm, 8.1 mm, +7.7 mm` | 36.4% |
| `histmask_gray_norim_20cm` | 206.4 mm | 7110 / 293 | `0/12` / `0/12` | `6/12` | 0.22 / 3.18 N | `+17.5 mm, 4.5 mm, +7.9 mm` | 35.0% |
| `step4000_gray_norim_16cm` | 168.1 mm | 5080 / 411 | `0/12` / `0/12` | `0/12` | 0.00 / 0.00 N | — | — |
| `step4000_gray_norim_17cm` | 173.8 mm | 6924 / 396 | `0/12` / `0/12` | `0/12` | 0.00 / 0.00 N | — | — |
| `step4000_gray_norim_18cm` | 185.6 mm | 7612 / 360 | `0/12` / `0/12` | `3/12` | 0.00 / 1.17 N | `+18.4 mm, 6.2 mm, +12.4 mm` | 1.7% |
| `step4000_gray_norim_20cm` | 206.4 mm | 7110 / 293 | `0/12` / `0/12` | `1/12` | 0.00 / 2.95 N | `+49.9 mm, 6.1 mm, +34.5 mm` | 1.7% |

#### 실로봇 배포 핵심 결론 (Suite 3)

1. **`19–20 cm` 인계 + `UGRP_SEG5_SIM_RIM=1` + `histmask-8k`가 `12/12` 정중앙 파지(bullseye)**: `dx_past = -5.1 mm`, **`|dy| = 0.1 mm`**, `12/12` 핑거 협지 (`Fmed = 1.03 N`, `Fmax = 3.18 N`), 접근 충돌 `0/12`.
2. **인계 거리를 `16–17 cm`로 단축 금지**: 접근 단계 충돌은 `0/12`이나, ACT 폐루프 파지 궤적이 30 mm 큐브 너머로 **`+26.5..+32.2 mm` 과전진(overshoot)** 하여 3개 arm 전체에서 **`0/12` 협지**로 완전히 빗나감.
3. **`UGRP_SEG5_SIM_RIM=1`의 결정적 효과**: rim을 제거한 `histmask_gray_norim_20cm`은 `+22.6 mm` 더 과전진(`dx_past = +17.5 mm`, `|dy| = 4.5 mm`)하며 협지율이 절반(`6/12`)으로 하락.
4. **`histmask-8k + UGRP_SEG5_SIM_RIM=1`이 `gseg-step4000`을 압도**: `20 cm`에서 `12/12` vs `1/12` (`18 cm`에서 `10/12` vs `3/12`). `histmask-8k`는 바퀴를 능동적으로 사용해(`mov = 34.9%`) 파지 포켓에 진입하는 반면, `step4000`은 바퀴가 거의 정지(`mov = 1.7%`)하고 팔이 높게 머묾(`dz = +34.5 mm`).
