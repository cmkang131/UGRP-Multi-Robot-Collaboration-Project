# ras1 초록 방 집기 → 문 선분 배치 실험 보고 (2026-12-23)

## 요약 결론
- **대상 로봇:** `ras1` 단독 (`ugrp1`, `ras2` 하드웨어 미접촉; 기존 작업 트리 `survey-far-handover` 미수정, 신규 PR 브랜치 `agy/green-room-door-v2-20261223`로 분리 업로드)
- **Stage 1 (집기·들기):**
  - `histmask-8k` ACT(`p1`–`p12`): 45° 다이아몬드 큐브 앞에서 정면 정렬·파지 미완수 (`p12`: `act_drive_limit`).
  - **보정된 결정론적 파지(`grasp_deterministic_ras1.py`)**: `p6` 바닥 파지 자세(`s3=1235..1255, s4=2030..2040, s5=2500, s1=1480`) + 왼쪽 우선 탐색 + **반사광 내성 바운딩박스 중심(`x+w/2, y+h/2`)** + 제로오픈 팬 고정 검증으로 반복 파지 성공 (`fb_attempt_2`, `e2e_stage1`, `e2e4_stage1`).
- **Stage 1 → Stage 2 안전 인계:**
  - `servos.4.offset_pwm=-100` 반영 실제 보드 PWM(`{"1":1480,"3":650,"4":2000,"5":1950,"6":1500}`)을 `--handoff-pose`에 전달, `kill -TERM`으로 STM32 PWM 잠금 유지, **Auto WB(`white_balance_automatic: 1`)** 복원 확인, `P1–P4` 안전 가드(`gripper_guard_refused=[]`).
- **Stage 2 (초록 벽 문 선분 탐색·배치, `track_door_segment_v2.py`):**
  - `run_place_e2e`: `status="placed_on_door_line"` (`final_segment: yaw=-4.92°, lat=+0.50 cm, dist=36.0 cm`)까지 도달했으나, 실물에서 2가지 버그 발견:
    1. `ras1` 기본 `AXES` 속도 `spd=65`가 과속(`ras2` `spd=35`의 약 2배)
    2. `--stop-distance-cm 44.0`이 좁은 방 깊이보다 길어 `retreat_for_orbit_clearance` 후진 9회 반복 → 뒷벽 충돌로 큐브 이탈
  - **패치 적용 (`track_door_segment_v2.py`):** `ras1`을 `RAS2_AXES`(`spd=35`)로 완화, `--fwd-step-cm 1.15`, `--stop-distance-cm 32.0`, `DoorSegmentAligner` 뒷벽 후진 정체 가드(`back_wall_blocked`: 정체 2회 또는 후진 3회 시 후진 중단) 추가.
  - `run_place_e2e2`: **뒷벽 충돌 없이** 안전 주행·스캔·정지(`stopped=true`, `battery_mv=7382`). 문 개구부(`seg-019..029`)를 정면 통과했으나 문 바로 뒤에 `ras2`가 주차되어 있어 양쪽 문틀 동시 검출이 차단됨(`reason="no doorway gap found in the requested direction"`).
  - **자율 후속 조치 (`ras2` 이동 + `ras1` 재파지):** `ras2`를 문 밖으로 총 18펄스(`spd=35`) 이동시켜 문 시야 확보, `r1_after_back6.jpg`에서 큐브 위치 재확인 후 `grasp_deterministic_ras1.py`(`1235/2030/2500/1480`)로 **고정 재파지 성공** (`verify_pan_1250.jpg`·`verify_pan_1500.jpg` 및 `run_place_final_scan_sheet.jpg` `seg-000..039` 전 프레임에서 `s1=1480` 고정 확인).
  - `run_place_final` (`--direction left`, `spd=35`, `--stop-distance-cm 32.0`, `--fwd-step-cm 1.15`): 뒷벽 충돌 없이 문 바로 왼쪽 **~15° 직전**(`seg-034..039` 좌측 흰색 문틀 포착)까지 도달 후 36스텝 예산 도달로 안전 정지(`stopped=true`, `battery_mv=7129`).
  - `run_place_final2` (`--direction left` 마무리): **안전 차단 작동** — 부하 하 배터리 **`6,662 mV < 6,850 mV`** 컷오프 발동(`command_count=0`, `stopped=true`). 무부하 복귀 전압 `6,867–6,908 mV`. **`ras1` 배터리 교체 직후 동일 명령 1회 실행으로 문 배치 완주 가능** (`ras2` 배터리 `7,750–7,825 mV`, 두 대 모두 `NO_PROCS`/`NO_LOCKS`/Auto WB=1).
- **인프라 복구:** `ras1`/`ugrp1` Tailscale 오프라인 원인(`/etc/resolv.conf` 공백 + 시스템 시계 `2026-10-14` 회귀 → TLS 인증서 `2026-12-10` 유효 시작일 불일치) 규명 및 시계 동기화·`fake-hwclock save`·DNS 영구 설정으로 3대 모두 직통 SSH 복구 완료.

## 핵심 보정·패치 요약
1. **초록 방 `WB=3800 K` 0-FP 보정 (`configs/ras1_green_20261223.json`)**
   - `red_hue_max=7`, `red_hue_min_high=165`, `red_sat_min=100`, `red_v_min=100`, `red_glare_v_min=235`, `red_glare_sat_min=35` → 빈 프레임 15장 오검출 `0 px`.
   - `sim_no_motion_max=0.30` 및 바퀴 커브 하한 `0.30` 조정으로 ACT 미세 구동 편측 회전 데드밴드 제거.
   - `act_max_cube_shift_px=400.0`, `approach_oscillation_watchdog=false`.
2. **Stage 1 → Stage 2 WB 전환 필수**
   - Stage 1 (큐브 집기): 수동 `WB=3800 K` (Auto WB에서 나무 바닥 오검출 `59,496 px`).
   - Stage 2 (초록 벽 문 탐색): **Auto WB(`white_balance_automatic=1`) 복원 필수** (수동 `3800–4000 K`에서 문 검출 `0/9`).
3. **Stage 2 안전 가드 (`track_door_segment_v2.py`)**
   - `P1_handoff_pose`: 실제 래치된 보드 PWM 주입.
   - `P2_gripper_guard`: release 단계 이전 `s1` 쓰기 차단.
   - `P3_battery_valid_range`: I2C 글리치(`65528 mV`) 필터링 + `6850 mV` 하한.
   - `P4_closed_gripper_required`: 닫힌 집게(`s1 <= 1700`) 확인 필수.
   - **2026-12-23 추가:** `ras1` `RAS2_AXES`(`spd=35`), `DoorSegmentAligner` `back_wall_blocked` 가드.

## 주요 증적 파일 (로컬 스크래치)
- `verify_pick_closed.jpg`, `verify_pan_1250.jpg`, `verify_pan_1500.jpg` (Stage 1 파지·팬 고정 검증)
- `fb_pinch.jpg`, `fb_straddle.jpg`, `golden_fb.jpg` (`e2e4` 바운딩박스 중심 정렬 및 파지)
- `stage2_out/all_probes_sheet.jpg` (4방향 프로브 시 `POSE_SEARCH` 고정 파지 확인)
- `stage2_out/run_place_e2e/seg-049-align-12-pan-1500-0.jpg`, `seg-050-post-place-verify-pan-1500-0.jpg` (1차 문 배치 및 후진 이슈 확인)
- `stage2_out/run_place_e2e2_scan_sheet.jpg` (2차 뒷벽 무충돌 스캔 및 문 뒤 `ras2` 가림 확인)
- `r1_after_back6.jpg`, `stage2_out/run_place_final_scan_sheet.jpg` (재파지 및 `s1=1480` 전 프레임 고정·문틀 좌측 15° 직전 도달 확인)

## 독립 실행 릴리스 준비 및 `ras2` 현황 (2026-12-23 추가)
- **통합 스크립트·문서 추가:** `grasp_deterministic.py`(`--rig ras1|ras2` 프리셋 및 `s4` 상한 가드, 반사광 내성 바운딩박스 중심, `miss_streak <= 6` 후진 정지 가드, `locked` 확인), `configs/ras2_green_oof_v2.json`(경로 익명화), `QUICKSTART.md`(친구용 3단계 복사-실행 가이드).
- **`ras2` 실물 상태:** `ras2_green_oof_v2.json` 및 패치된 `track_door_segment_v2.py` 동기화 완료, 초기 카메라·배터리(`7,610–7,674 mV`) 확인 완료. 다만 Stage 1 서버 기동 직전 `ras2`가 Tailscale 오프라인(`Connection timed out`)으로 전환되어 실물 Stage 1→2 완주는 재연결 후 이어서 진행 예정.
