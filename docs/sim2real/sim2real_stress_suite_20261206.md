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
