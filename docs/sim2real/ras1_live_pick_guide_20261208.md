# `ras1` 실물 Pick 빠른 실행 가이드 (2026-12-08)

이 문서는 `ras1`에서 실측 보정된 설정([`configs/real_robot/ras1.json`](../../configs/real_robot/ras1.json))과
나무 바닥 오검출 방지 HSV 필터·정밀 중앙 정렬(`harness/approach_align_only_parts/face_align.py`)을 이용해
팀원이 바로 실물 30 mm 빨간 큐브 집기를 재현할 수 있도록 정리한 실행 가이드입니다.

---

## 1. 사전 준비

### 1) 저장소 및 모델 가중치
1. 최신 `sim2real/unified-calibration-layer` 브랜치를 받습니다.
2. GitHub Release [`act-wide-retrain-20261205`](https://github.com/cmkang131/UGRP-Multi-Robot-Collaboration-Project/releases/tag/act-wide-retrain-20261205)에서
   **`solo-act-model-wide1-histmask-seg-step8000`** 모델 번들을 내려받아 로컬 폴더(예: `models/solo-act-model-wide1-histmask-seg-step8000/actor`)에 풉니다.
3. 노트북/워크스테이션의 Python 가상환경에 `torch`, `lerobot`, `opencv-python`, `numpy`가 설치되어 있어야 합니다.

### 2) `ras1` 라즈베리파이 서버 실행
`ras1`에 SSH로 접속해 기본 카메라/앱 서비스를 중지한 뒤, 보정 파일과 함께 로봇 서버를 실행합니다.
(`configs/real_robot/ras1.json`을 Pi 쪽에도 반드시 최신 버전으로 동기화해야 `servos.4.offset_pwm = -100`과 stop-first 실행기가 적용됩니다.)

```bash
# ras1 (Raspberry Pi) 내부에서 실행
sudo systemctl stop ugrp-camera.service 2>/dev/null || true
python3 scripts/masterpi_robot_server.py \
  --board i2c \
  --calibration configs/real_robot/ras1.json \
  --cmd-port 8765 \
  --camera-port 8766
```

---

## 2. 실행 전 안전 확인 (배터리 + 정지 리치 확인)

### Step 1 — 배터리 및 카메라 상태 점검 (구동 없음)
배터리 전압이 **`>= 6.9 V`** 인지 확인합니다 (6.9 V 미만에서는 서보 토크 저하 및 셧다운 위험).

```bash
python3 scripts/masterpi_fleet_check.py <pi-ssh-alias> --json runs/ras1-fleet.json
```

### Step 2 — 정지 핀치 리치 점검 (바퀴 0, 선택 사항)
로봇 정면 약 **18–20 cm** 위치에 30 mm 빨간 큐브를 두고, 바퀴를 움직이지 않은 채
`servos.4.offset_pwm = -100`이 적용된 ACT grasp 포즈 `(s3=1290, s4=2065->1965, s5=2495)`가
큐브를 정상적으로 잡고 들어올리는지 10초 만에 확인할 수 있습니다.

```bash
# 드라이런 (로봇 연결 없이 적용될 PWM 시퀀스만 출력)
python3 scripts/real_reach_check.py \
  --calibration configs/real_robot/ras1.json \
  --mode pinch --dry-run

# 실물 정지 핀치·리프트 확인 (바퀴 정지, 카메라 스냅샷 저장)
python3 scripts/real_reach_check.py \
  --host <pi-host> \
  --calibration configs/real_robot/ras1.json \
  --mode pinch \
  --out runs/ras1-reach-check
```

---

## 3. 실물 Guarded Pick 실행 명령

30 mm 빨간 큐브를 `ras1` 정면 약 **18–25 cm** (좌우 ±4 cm, 각도 ±15° 이내)에 놓고 아래 명령을 실행합니다.

```bash
UGRP_SEG5_SIM_RIM=1 \
UGRP_FACE_ALIGN_CX_TARGET=305.0 \
UGRP_FACE_ALIGN_CX_TOL_PX=14.0 \
python3 scripts/real_skill_test.py pick \
  --side real \
  --host <pi-host> \
  --calibration configs/real_robot/ras1.json \
  --align-only-v1 far \
  --kind red \
  --model models/solo-act-model-wide1-histmask-seg-step8000/actor \
  --actor-python <path-to-act-venv-python> \
  --actor-threads 4 \
  --cap-s 70 \
  --out runs/ras1-pick-01
```

> **실물 검증 결과 (`ras1_pick_06`, 2026-12-08)**: 위 명령과 `configs/real_robot/ras1.json` 그대로
> `--align-only-v1 far` 정렬(41 pulses, `aligned_wide_face`) → `restore` → `histmask-8k` ACT 도달·파지·리프트까지
> 완전 자율 집기 성공 (`finished=true`, `abort_reason=null`, `act_drive_ticks=0`, `grasp=37.2 s`, 리프트 후 집게 고정 유지 확인).

### Out-of-FOV / Non-Front Pick (`SurveyApproach`)

큐브가 정면 카메라 시야 밖(예: 좌우 ±40°~±60°, 거리 ~35~50 cm)에 놓여 있어도 `--align-only-v1 far`를 빼고 `SurveyApproach` + `UGRP_SURVEY_FAR_HANDOVER=1`을 켜면 **360° 팬 탐색 → 회전·접근 → 정면 정렬 → `FAR` 인계 → `histmask-8k` 파지·리프트** 전 과정을 자동으로 수행합니다.

```bash
UGRP_SURVEY_LOOK_DOWN=1 \
UGRP_SURVEY_FAR_HANDOVER=1 \
UGRP_FACE_ALIGN_TARGET_M=0.198 \
UGRP_FACE_ALIGN_CX_TARGET=305.0 \
UGRP_FACE_ALIGN_CX_TOL_PX=14.0 \
UGRP_SEG5_SIM_RIM=1 \
python3 scripts/real_skill_test.py pick \
  --side real \
  --host <pi-host> \
  --calibration configs/real_robot/ras1.json \
  --kind red \
  --model models/solo-act-model-wide1-histmask-seg-step8000/actor \
  --actor-python <path-to-act-venv-python> \
  --actor-threads 4 \
  --cap-s 150 \
  --out runs/ras1-pick-survey
```

> **실물 검증 결과 (`ras1_pick_08m_survey`, 2026-12-08)**: 정면 카메라 `0 red px`의 완전 시야 밖(`-59.6°` 우측, `0.447 m`) 상태에서
> `survey`(56 ticks, 나무 바닥 오검출 0) → `approach`(201 ticks, `arrived`) → `align`(330 ticks, 44 pulses) → `handover_far`(10 ticks) → `histmask-8k` ACT 파지·리프트까지
> 5단계 전 과정 자율 집기 성공 (`finished=true`, `abort_reason=null`, `act_drive_ticks=0`, `grasp=68.6 s`, 리프트 후 집게 고정 유지 확인).

---

## 4. 핵심 보정값 및 안전 가드 요약

| 항목 | 적용 값 (`configs/real_robot/ras1.json` + env) | 이유 |
|---|---|---|
| 바퀴 매핑 | `M1=FL:+1, M2=FR:+1, M3=RL:+1, M4=RR:+1`, 보드 속도 `35` | 실측 16쌍 단펄스 벤치 검증 (직진 11.45 mm / 횡이동 11.43 mm / 회전 4.43° per 0.10 s) |
| 팔꿈치 서보 오프셋 (T04) | `servos.4.offset_pwm = -100` (`2065 -> 1965`) | 시뮬 URDF 대비 짧은 `ras1` 실물 팔꿈치 도달 거리를 +1.8 cm 보정 (18.3 cm 정지 핀치·리프트 검증) |
| 카메라 피치 테이블 | `camera_pitch_table` (`[500, 2500, -9.8]` 등 8개 자세) | `FaceAligner` 기본 목표 `0.203 m`로 실물 18.3 cm 최적 인계 지점(`y1≈454`)에 정지 (`ras1_pick_06` 자율 리프트 검증) |
| 나무 바닥 오검출 방지 | `red_hue_max = 0`, `red_hue_min_high = 158`, `red_sat_min = 150`, `red_v_min = 150`, `red_glare_sat_min = 35` | 기존 RGB 규칙의 나무 바닥 82k px 오검출을 제거하면서 천장 반사광에서도 큐브 윗면 유지 (시뮬 기본값 불변) |
| 시야 밖 탐색·접근 (Stage 2) | `skip_face_align = false`, `area_scale = 0.5`, `approach_contact_target_m = 0.22`, `UGRP_SURVEY_FAR_HANDOVER=1`, `UGRP_FACE_ALIGN_TARGET_M=0.198` | 시야 밖(`-59.6° / 0.45 m`) 탐색 → `approach` → `FaceAligner` → `FAR` 인계 → ACT 리프트 전 과정 연동 (`ras1_pick_08m_survey` 검증) |
| 정밀 중앙 정렬 | `UGRP_FACE_ALIGN_CX_TARGET=305.0`, `UGRP_FACE_ALIGN_CX_TOL_PX=14.0`, `face_align_wide_edge_m=0.0` | 30 mm 큐브 기준 횡오차를 ±14 px 이내로 축소, 정사각형 큐브에서 불필요한 90° 공전 비활성화 |
| ACT `seg5` 입력 정합 | `UGRP_SEG5_SIM_RIM=1`, `dark_v_max = 0`, `seg5_clean = true` | `histmask-8k`가 학습한 검정 어안 테두리 분포를 실물 워프 프레임에 일치 |
| 안전 가드 (PR #738) | `executor.py` 바퀴 우선 정지, `act_max_lateral_run=3`, `act_max_cube_shift_px=40`, `lost_stop_ticks=6`, `act_max_drive_ticks=12`, `abort_on_approach_fail=true` | ACT 이탈·폭주·정렬 실패 시 즉시 바퀴 정지 및 중단 |

---

## 5. 문제 해결 체크리스트

- **나무 바닥에서 정렬이 엉뚱한 곳을 향함**: `--calibration configs/real_robot/ras1.json`이 전달되어 `UGRP_RED_HUE_MAX=0`이 켜졌는지 확인합니다.
- **팔이 큐브보다 조금 짧거나 김**: 먼저 `scripts/real_reach_check.py --mode sweep`으로 `servos.4.offset_pwm`을 `-100` 부근(예: `-120 ~ -180`)에서 확인하고, Pi 쪽 `ras1.json`을 업데이트한 뒤 서버를 재시작합니다.
- **ACT가 정지(stall)하거나 너무 앞으로 감**: `UGRP_SEG5_SIM_RIM=1`이 환경변수로 설정되었는지 확인합니다.
- **비상 정지**: 터미널에서 `Ctrl+C`를 누르면 클라이언트가 즉시 `stop_all`을 전송하고 연결을 종료합니다.
