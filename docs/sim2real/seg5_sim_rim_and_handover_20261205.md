# `seg5_v1` Sim Circular Lens Rim (`UGRP_SEG5_SIM_RIM=1`) & Real-Robot Handover Notes

작성일: 2026-12-05 (UTC)

## 1. 배경 (`ras1_pick_01` 오프라인 ACT 정체 원인 규명)

실로봇(`ras1`)의 첫 가드 적용 파지 시도(`ras1_pick_01`, `solo-act-model-wide1-histmask-seg-step8000`)에서 로봇은 정중앙(`cx=292.9, cy=316.1`)으로 접근·인계에 성공하고 PR #738 stop-first(`late_s=1.01 ms`)로 폭주 없이 정지했으나, ACT가 팔을 내리지 않고(`pwm3=500, pwm4=2500`) 바퀴 데드존 경계값(`w=[-0.31, 0, 0, -0.32]`)만 출력하다 `act_drive_limit`으로 중단되었습니다.

실제 인계 프레임(`00185.jpg`)에 대한 오프라인 2×2×2 + rim 반사실적(counterfactual) 추론 결과, 세 가지 시각 인계 불일치가 원인으로 확인되었습니다:

1. **약 30° 큐브 yaw (`skip_face_align: true`)**: 큐브가 정면(0° yaw)이 아닌 경우 크기·위치·rim과 무관하게 `histmask-8k`와 `step4000` 모두 팔을 내리지 않음.
2. **실물 30 mm 큐브의 작은 겉보기 면적 (`A=12,780` @ `20.4 cm` vs 시뮬레이터 `~20,100–21,300`)**: 시뮬레이터(40 mm 큐브) 기준 20 cm 인계는 실물 30 mm 큐브에서 면적이 ~40% 작아 팔 하강 임계치에 미달함.
3. **시뮬레이터 원형 어안 렌즈 검은 테두리(`(0,0,0)` 13,391 px) 누락 (`histmask-8k`에 결정적)**: 시뮬레이터의 모든 학습 프레임에는 `raw_fisheye_remap(640, 480)` 외곽의 검은 테두리(~13.4k px at 320×240)가 존재함. 반면 실로봇에서는 `sim_camera_warp`가 외곽을 회색 `(128,128,128)`으로 채우고 `UGRP_DARK_V_MAX=0`이 검은색 클래스를 비활성화하여 외곽 테두리가 완전히 사라짐.
   - 정면 정렬(+30° 보정) + 1.3× 확대(`A≈21.5k`)된 실제 `00185.jpg`에서:
     - **rim 없음**: `histmask-8k` 정체(`p3: 500→515, p4: 2500→2468`)
     - **`UGRP_SEG5_SIM_RIM=1` 적용**: 바퀴 정지(`w=[0,0,0,0]`)와 동시에 즉시 전체 팔 하강(`p3: 520→675, p4: 2500→1830, p5: 1287→2163`) — 시뮬레이터 성공 프레임(`p3: 680, p4: 1819, p5: 2176`)과 5 PWM 이내 일치.

## 2. 구현 내용 (모두 opt-in, 기본값 OFF)

1. **`UGRP_SEG5_SIM_RIM=1`** (`harness/seg_frontend_v1.py`, `solo_pipeline/harness/seg_frontend_v1.py`)
   - 기본값 OFF: 미설정 또는 `'0'`일 때 기존 `seg5_v1` 출력과 비트 단위 동일.
   - `'1'` 설정 시 `sim_rim_mask()`(`@lru_cache(maxsize=1)`)로 시뮬레이터 `raw_fisheye_remap(640, 480)` + `INTER_AREA (320, 240)` + `< 45` 기준의 정확한 13,391 px 외곽 마스크를 `(0, 0, 0)`으로 칠함 (시뮬레이터 렌더 프레임 대비 IoU 0.992, 유효 FOV 내 오탐 0 px).
2. **`PickBrain`의 `align_only='far'` + `UGRP_HANDOVER_PREWARM=1` 충돌 방지** (`real_robot/pick_brain.py`)
   - `--align-only-v1 far`는 정렬 후 `FAR_POSTURE` 복귀 및 `act_clock=0.1 s` 리베이스로 ACT에 인계하므로, 환경 변수 `UGRP_HANDOVER_PREWARM=1`이 켜져 있더라도 `handover == 'far'`인 경우에는 `ACT_HANDOVER_PWM (NEAR_POSTURE)` + `t=15.0 s` 덮어쓰기를 건너뛰도록 가드 추가 (`SurveyApproach` 및 `--align-only-v1 look_down` 동작은 변경 없음).

## 3. 실로봇(30 mm 큐브) 권장 인계 설정 (2026-12-06 Suite 3 폐루프 검증 반영)

> **중요 (단일 프레임 추정 정정)**: 초기 오프라인 단일 프레임 면적 추정에서는 30 mm 큐브의 겉보기 면적을 시뮬레이터(40 mm 박스)와 맞추기 위해 `15.5–16.5 cm`로 인계 거리를 당기는 방안을 검토했으나, **폐루프 MuJoCo Suite 3 (`30×30×30 mm` 큐브, 144/144 `rc=0`) 검증 결과 `16–17 cm` 인계는 ACT가 큐브를 `+26.5..+32.2 mm` 과전진(overshoot)하여 3개 모델/조건 모두 `0/12` 핑거 협지로 실패**했습니다. 반면 기존 **`19–20 cm` 인계 + `UGRP_SEG5_SIM_RIM=1` + `histmask-8k`** 조합이 **`12/12` 정중앙 협지(bullseye)**를 달성했습니다.

- **정면 정렬 필수**: `align_only_v1` (D/E 복구 + 고이득 진동 억제 `align-osc-fix` 포함) 또는 `FaceAligner`를 활성화하여 인계 시 큐브 yaw를 `±4°` 이내로 맞춤 (`skip_face_align: true` 지양).
- **권장 인계 거리 — `19–20 cm` 유지 (`16–17 cm` 단축 금지)**:
  - **`20 cm` + `UGRP_SEG5_SIM_RIM=1` + `histmask-8k`**: `0/12` 접근 충돌, **`12/12` 핑거 협지** (`Fmed = 1.03 N`, `Fmax = 3.18 N`), 핑거-큐브 닫힘 오차 **`dx_past = -5.1 mm`, `|dy| = 0.1 mm`** (서브밀리미터 중앙 정렬). *(MuJoCo `sim/zone_cargo.py:39`의 29 mm 조 하한 때문에 물리 리프트는 0/12이나, 실로봇 MasterPi 그리퍼는 `<20 mm`까지 닫힘.)*
  - **`18 cm` + `UGRP_SEG5_SIM_RIM=1` + `histmask-8k`**: `10/12` 핑거 협지 (`Fmed = 0.71 N`, `dx_past = +15.1 mm`, `|dy| = 1.8 mm`). 허용 하한이나 `19–20 cm` 대비 전진 오차가 큼.
  - **`16–17 cm` (사용 금지)**: 접근 중 물리 충돌은 `0/12`이나, ACT 폐루프 파지 궤적이 30 mm 큐브 너머로 **`+26.5..+32.2 mm` 과전진**하여 `histmask_simrim`, `histmask_norim`, `step4000_norim` 모두 **`0/12` 핑거 협지**로 빗나감.
- **`histmask-8k` 실기 실행 시 `UGRP_SEG5_SIM_RIM=1` 필수**:
  - `20 cm`에서 rim을 끈 `histmask_gray_norim`은 `histmask-8k`가 **`+22.6 mm` 더 과전진**(`dx_past = +17.5 mm`, `|dy| = 4.5 mm`)하며 핑거 협지가 절반(`6/12`, `Fmed = 0.22 N`)으로 하락.
  - `gseg-step4000` (no-rim)은 `20 cm`에서 바퀴 정체(`mov = 1.7%`) 및 과도한 팔 높이(`dz = +34.5 mm`, `dx_past = +49.9 mm`)로 `1/12` 협지에 그침.
  - 따라서 목재 바닥 + `UGRP_DARK_V_MAX=0` 실로봇 환경에서는 **`19–20 cm` 인계 + `UGRP_SEG5_SIM_RIM=1` + `histmask-8k`** 조합을 표준으로 사용 (상세 수치는 `docs/sim2real/sim2real_stress_suite_20261206.md` 참조).
