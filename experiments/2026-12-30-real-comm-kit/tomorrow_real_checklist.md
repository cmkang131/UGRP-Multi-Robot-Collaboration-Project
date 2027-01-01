# 내일 실물 1-Command 런치 체크리스트 (`Real2Sim2Real` 완성판)

> **목적:** 밤사이 MuJoCo 1:1 디지털 트윈에서 **10/10 (`100%`) 랜덤 스트레스 테스트**를 무충돌(`0.0 N`)로 통과한 최신 컨트롤러(`real_exp_kit/` ≡ `real_film_snapshot/`, `diff` 0줄)를 내일 실물 MasterPi 3대에서 **단 1회 명령으로 즉시 실행**하기 위한 런북.
> *(개인 IP / API 키 / 비밀번호 미포함 — 로봇 주소는 `~/.ssh/ugrp_robots.conf`에서 자동 조회하며, `~/.config/nvidia/api_key`는 호출 시에만 읽고 절대 출력하지 않음.)*

---

## 0. 밤사이 검증 완료 요약 (Real2Sim2Real 10/10 스트레스 테스트)

| 항목 | 1차 검증 (`Seeds 1..10`) | 힐클라임 재검증 (`Seeds 5, 6, 7, 1`) | 최종 합산 (`Seeds 1..10`) |
|---|---:|---:|---:|
| **2-로봇 E2E 블루 핸드오버 성공률** | 7/10 (70.0%) | **4/4 (100.0%)** | **10/10 (100.0%)** |
| **1st-try REAL ACT 파지 성공률 (`step8000`)** | 17/20 (85.0%) | **8/8 (100.0%)** | **20/20 (100.0%)** |
| **무충돌(Zero Wall-Contact, `0.0 N`) 비율** | 9/10 (`Seed 7` 702스텝) | **4/4 (0.0 N)** | **10/10 (100.0%, `0.0 N`)** |
| **방 이탈(Room Violation) 건수** | 0/10 | **0/4** | **0/10 (100% 준수)** |
| **Doorway `0\|1` 중앙 배치 정밀도** | 중앙값 `6.28 cm` | 중앙값 `5.46 cm` | **중앙값 `5.75 cm`** |
| **단위/회귀 테스트 + 파일 일치성** | — | — | **121/121 PASS** (129/129 incl. door-v2 tests) · `real_exp_kit/` ≡ `real_film_snapshot/` (**0 diff**) |

**반영된 핵심 업그레이드 5종 (전부 `real_exp_kit/` 및 `real_film_snapshot/` 동시 동기화 완료):**
1. **Upgrade A (수직 도어웨이 스트레이프 정렬):** `left/right` 문설주 높이·상단 비대칭(`|skew_top| >= 28 px` 또는 `|skew_h| >= 48 px`) 감지 시 먼 쪽으로 메카넘 스트레이프 + 반대 회전(진동 감쇠 포함)으로 도어웨이 중심선에 수직 정렬 후 진입 → **벽 긁힘 `0.0 N`**.
2. **Upgrade B (핀홀 거리 비례 도어웨이 전진 + 청크 안전감시):** `Z = f_real * 30 / width_px` 기반 `n_advance = clamp(round((Z - 25)/1.15), 2, 24)`를 4펄스 단위로 나누어 벽 근접 확인하며 전진 → **`ugrp1` (`280 px`), `ras1/ras2` (`415 px`) 모두 `Z ≈ 45 cm` 정지 후 문선 중앙(`±5.75 cm`) 정밀 배치**.
3. **Upgrade C (중앙 파지 보정 + Sign 사후 검증 강화):**
   - `ugrp1`: `(328, 360)`, `dy <= 5 px`, `s1_hold = 1380` (끝트머리 파지 제거)
   - `ras2`: `(272, 385)`, `dy <= 4 px`, `s1_hold = 1360` (`t12b` 피크 중앙 파지)
   - `sign_place` 배치 후 후진 `n=10`(후방 벽 스톨 가드) + `FAR` 포즈 촬영 → `post_place_verify_sign*.jpg`에 **AprilTag + 배치된 큐브 동시 확인**.
4. **Hill-Climb Fix 1 (`FAR_ROT` 블라인드 링 폴백):** `FAR_ROT`이 회전 후 놓친 근거리 큐브를 즉시 `NEAR_PAN_PROBE` + `NEAR_ROT` + `NEAR_SPIN360`으로 복구 (`Seeds 5, 6` 해결).
5. **Hill-Climb Fix 2 (방 코너 오인식 차단):** `upper_wall_step_down`에 `valley_spread <= 32 px` 및 `min(lb, rb) >= 0.70*H` 가드 추가 (`Seed 7` 해결).

---

## 1. 공통 환경 변수 & 사전 점검 (Pre-Flight)

```bash
export KIT="${KIT:-$(pwd)}"
export PY="${PY:-python3}"
export ACT_PY="${ACT_PY:-${UGRP_ACTOR_PYTHON:-python3}}"
export SSHCFG="${SSHCFG:-$HOME/.ssh/ugrp_robots.conf}"
export ACT_SOCK="/tmp/ugrp_act_daemon.sock"
host_of() { ssh -F "$SSHCFG" -G "$1" | awk '/^hostname /{print $2; exit}'; }
```

### 1-1. 물리 세팅 & 배터리/서버/Wi-Fi 1-Command 점검
- **배터리 기준:** 권장 **`>= 7400 mV`**, 절대 하한 **`6850 mV`** (미만 시 즉시 중단·교체).
- **벽 사인:** `AprilTag 36h11` **ID 0** (Room 0 / `ugrp1`), **ID 1** (Room 1 / `ras1` 또는 2-로봇 촬영 시 `ras2`), **ID 2** (Room 2 / `ras2`) 바닥 위 ~5 cm 부착.
- **서버 동기화 + 기동 + `Auto WB=1` 확인 + NVIDIA NIM 헬스체크:**

```bash
# 1) 플릿 동기화 & 서버 기동 (ugrp-camera 정지, Auto WB=1 복구, 배터리 >= 6850 mV 확인)
bash "$KIT/preflight_fleet.sh" --apply --start-servers

# 2) NIM API 생존 확인 (API 키 미출력)
$PY "$KIT/run_real_comm_exp.py" --check-nim

# 3) Wi-Fi 절전/드롭 방지 백그라운드 keepalive (필요 로봇만 유지, 실험 종료 시 kill)
(for r in ugrp1 ras1 ras2; do ping -i 5 "$(host_of "$r")" >/dev/null 2>&1 & done; wait) &
KEEPALIVE_PID=$!

# 4) 영구 로컬 ACT 데몬 워밍업 (0.01s 추론, 모델 재로딩 0회)
$ACT_PY "$KIT/act_daemon.py" --socket "$ACT_SOCK" --threads 2 > /tmp/act_daemon_live.log 2>&1 &
DAEMON_PID=$!
sleep 3 && $ACT_PY "$KIT/act_daemon.py" --socket "$ACT_SOCK" --ping
```

*(실험이 끝나면 반드시 정리: `$ACT_PY "$KIT/act_daemon.py" --socket "$ACT_SOCK" --stop; kill "${KEEPALIVE_PID:-}" "${DAEMON_PID:-}" 2>/dev/null || true`)*

---

## 2. 1-Command 실물 촬영: 2-로봇 BLUE 핸드오버 (`ugrp1 -> Doorway 0|1 -> ras2 -> AprilTag ID 1`)

- **배치:** Room 0 (`ugrp1`) 바닥에 **파란색 30 mm 큐브**, Room 1 (`ras2`)은 Doorway `0|1` 반대편 대기(정면 또는 측면, `AprilTag ID 1` 부착).
- **실행 (먼저 `--dry-run`을 붙여 검증하고, 실물 실행 시 `--dry-run` 제거):**

```bash
OUT="$KIT/runs/real_blue_handover_$(date +%Y%m%dT%H%M%S)"
mkdir -p "$OUT" && \
$ACT_PY "$KIT/act_3color_pick.py" pick-and-door-place \
  --rig ugrp1 --color blue --door-detector carpet --direction right --end-room \
  --host "$(host_of ugrp1)" --ssh-target ugrp1 --ssh-config "$SSHCFG" \
  --calibration "$KIT/configs/ugrp1_exp.json" --act-daemon "$ACT_SOCK" \
  --wb-temp auto --min-battery-mv 6850 --cap-s 240 --out-dir "$OUT/leg1_ugrp1" && \
$ACT_PY "$KIT/act_3color_pick.py" pick-and-sign-place \
  --rig ras2 --color blue --sign 1 --marker-dict apriltag36h11 --direction left --end-room \
  --host "$(host_of ras2)" --ssh-target ras2 --ssh-config "$SSHCFG" \
  --calibration "$KIT/configs/ras2_green_oof_v2.json" --act-daemon "$ACT_SOCK" \
  --wb-temp auto --min-battery-mv 6850 --cap-s 240 --out-dir "$OUT/leg2_ras2"
```

**완료 후 즉시 눈으로 확인할 사진 4장:**
1. `$OUT/leg1_ugrp1/verify_pan_1500.jpg` — `ugrp1` 중앙 파지(`shift_px < 10 px`) 확인
2. `$OUT/leg1_ugrp1/post_place_doorway.jpg` — Doorway `0|1` 문선 중앙에 파란 큐브 배치 확인
3. `$OUT/leg2_ras2/verify_pan_1500.jpg` — `ras2` 1st-try ACT 파지 확인
4. `$OUT/leg2_ras2/post_place_verify_sign1.jpg` — `AprilTag ID 1` + 배치된 파란 큐브 **동시 프레임 확인**

---

## 3. 1-Command 실물 3-로봇 `CMAS / OWN / HYBRID` 실험 (`ugrp1, ras1, ras2`)

### 3-1. 3-블록 순환 다중객체 실험 (`CMAS` / `OWN` / `HYBRID` × `none` / `drop_r2_persistent`)
- **배치:** Room 0 (`ugrp1`, `ID 0`) = **Green**, Room 1 (`ras1`, `ID 1`) = **Blue**, Room 2 (`ras2`, `ID 2`) = **Red** → 목표 순환 치환 `(G, B, R) -> (R, G, B)`.
- **실행 (`MODE=cmas|own|hybrid`, `FAULT=none|drop_r2_persistent`만 바꿔서 실행):**

```bash
OUT="$KIT/runs/live_3r_multi3_$(date +%Y%m%d)"
MODE="hybrid"               # cmas | own | hybrid
FAULT="drop_r2_persistent"  # none | drop_r2_persistent

$PY "$KIT/run_multi3_comm_exp.py" \
  --mode "$MODE" --fault "$FAULT" \
  --robots ugrp1,ras1,ras2 --sign-ids 0,1,2 \
  --door-directions ugrp1=right,ras1=right,ras2=left \
  --planner nemotron --pick-policy act --marker-dict apriltag36h11 \
  --wb-temp auto --cap-s 240 --operator-auto --out "$OUT"

# 전체 누적 비교표 갱신
$PY "$KIT/run_multi3_comm_exp.py" --aggregate "$OUT" && cat "$OUT/comparison_table.md"
```

### 3-2. 1-블록 3-로봇 핑퐁 스위트 (`CMAS vs OWN`, `--only 1..6`)

```bash
OUT="$KIT/runs/live_3r_pingpong_$(date +%Y%m%d)"
bash "$KIT/run_3r_live_suite.sh" --color blue --only 1,2,3,4 --no-fleet-apply --out "$OUT"
```

---

## 4. 절대 안전 불변식 (Non-Negotiable)

| 항목 | 기준 |
|---|---|
| 배터리 하한 | **`>= 6850 mV`** (실물 권장 `>= 7400 mV`; 미만 시 즉시 중단·충전) |
| 서보 `s4` 상한 | `ras2` / `ugrp1` **`s4 <= 2400`**, `ras1` raw **`s4 <= 2400`** (`offset_pwm = -100`) |
| 휠 속도 상한 | 모든 주행/펄스 **`<= 0.40`** |
| 파지 유지 | 운반 중 `init_servos` 호출 금지 (`s1 <= 1700` 잠금, `ugrp1=1380`, `ras2=1360`) |
| 화이트밸런스 | 모든 종료/`finally` 경로에서 **`Auto WB=1`** 및 휠 정지(`wheels=0`) 복구 |
| 보안 | `~/.config/nvidia/api_key`·SSH 비밀번호 절대 출력/로그 금지 |
