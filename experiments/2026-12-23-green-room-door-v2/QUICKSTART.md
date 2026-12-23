# Green-Room Pick & Doorway-Line Place — Quickstart (`ras2` / `ras1`)

초록 방(green room)에서 3 cm 빨간 큐브를 집고(`Stage 1`), 닫힌 집게를 유지한 채 초록 벽 문을 찾아 문 선분에 놓는(`Stage 2`) 재현 패키지입니다.

## 0. 사전 준비 (Prerequisites)
- 로봇과 호스트 PC가 같은 LAN 또는 Tailscale에 연결되어 있고, SSH 별칭(`<SSH_HOST>`, 예: `ras2` 또는 `ras1`)이 설정되어 있어야 합니다.
- 배터리 전압이 **`6,850 mV` 이상**인지 확인하세요.
- `ugrp-camera.service` 등 `/dev/video0`를 점유하는 프로세스가 있다면 먼저 중지하세요.
- 호스트 PC에 `ugrp-green-room-pick-and-door-place-20261223.tar.gz`를 풀고, 아래 릴리스 디렉터리에서 실행합니다.

```bash
tar -xzf ugrp-green-room-pick-and-door-place-20261223.tar.gz
cd ugrp-green-room-pick-and-door-place-20261223
sha256sum -c ../SHA256SUMS.txt   # 체크섬 확인
```

## 1. 로봇(Pi)으로 Stage 2 번들 및 설정 복사
로봇 `~/ugrp_sim2real`에 기존 MasterPi 런타임(`scripts/masterpi_robot_server.py`, `scripts/masterpi_control.py`)이 있다고 가정합니다.

```bash
# <SSH_HOST>: ras2 또는 ras1
ssh <SSH_HOST> "mkdir -p ~/ugrp_door_v2 ~/ugrp_sim2real/configs/real_robot"
scp -r stage2/* <SSH_HOST>:~/ugrp_door_v2/
scp configs/ras2_green_oof_v2.json configs/ras1_green_20261223.json <SSH_HOST>:~/ugrp_sim2real/configs/real_robot/
```

## 2. Stage 1 — 빨간 큐브 탐색·정렬·파지·팬 고정 검증

### 2-1. 로봇에서 서버 실행
- **`ras2`**:
```bash
ssh <SSH_HOST> "cd ~/ugrp_sim2real && nohup python3 scripts/masterpi_robot_server.py \
  --board i2c --calibration configs/real_robot/ras2_green_oof_v2.json \
  --port 8765 --camera-port 8766 --log ras2_server.jsonl > /tmp/ras2_server.log 2>&1 < /dev/null &"
```
- **`ras1`**: `--calibration`만 `configs/real_robot/ras1_green_20261223.json`으로 바꿉니다.

### 2-2. 호스트 PC에서 Stage 1 실행 (`grasp_deterministic.py`)
`<REPO_ROOT>`는 `real_robot/` 모듈이 들어 있는 레포 경로, `<ROBOT_IP>`는 로봇 IP입니다. 큐브가 이미 가까이 보이면 `--skip-far`를 붙일 수 있습니다.

- **`ras2`** (`servos.4.offset_pwm = 0`, `s4 <= 2400` 자동 제한):
```bash
python3 grasp_deterministic.py \
  --rig ras2 \
  --host <ROBOT_IP> \
  --ssh-target <SSH_HOST> \
  --calibration configs/ras2_green_oof_v2.json \
  --repo-root <REPO_ROOT> \
  --out-dir ./stage1_out_ras2
```

- **`ras1`** (`servos.4.offset_pwm = -100`, 논리 `s4=2030` -> 물리 `1930`):
```bash
python3 grasp_deterministic.py \
  --rig ras1 \
  --host <ROBOT_IP> \
  --ssh-target <SSH_HOST> \
  --calibration configs/ras1_green_20261223.json \
  --repo-root <REPO_ROOT> \
  --out-dir ./stage1_out_ras1
```

실행 후 **`stage1_out_*/verify_pan_1250.jpg`** 와 **`verify_pan_1500.jpg`** 를 열어 큐브가 집게 안에 흔들림 없이 고정되어 있는지 눈으로 확인하세요.

## 3. 안전한 인계 + Stage 2 — 초록 벽 문 탐색·선분 배치

> **절대 `init_servos`를 호출하지 마세요.** 서버를 `kill -TERM`으로 종료하면 STM32 보드가 닫힌 집게 PWM을 그대로 유지합니다. 그리고 Stage 2 전에 **반드시 Auto WB(`white_balance_automatic=1`)를 복원**해야 합니다.

```bash
# 1) 서버 정상 종료(집게 잠금 유지) + Auto WB 복원
ssh <SSH_HOST> "pkill -TERM -f masterpi_robot_server.py; sleep 1; \
  v4l2-ctl -d /dev/video0 -c white_balance_automatic=1 -c auto_exposure=3; \
  v4l2-ctl -d /dev/video0 -C white_balance_automatic"
```

### 3-1. **`ras2`** Stage 2 실행
(`--ras2-optics` 경로는 로봇 내 `red_block_20261112` 보정 폴더입니다.)
```bash
POSE='{"1":1480,"3":650,"4":2000,"5":1950,"6":1500}'
ssh <SSH_HOST> "python3 ~/ugrp_door_v2/experiments/2026-11-12-green-wall/track_door_segment_v2.py \
  ~/ugrp_door_v2/run_place_ras2 \
  --rig ras2 \
  --runtime ~/ugrp_sim2real/scripts \
  --ras2-optics ~/MasterPi/tools/red_block_20261112 \
  --direction right \
  --stop-distance-cm 34.0 \
  --fwd-step-cm 1.0 \
  --handoff-pose '$POSE' \
  --min-battery-mv 6850 \
  --prepare-camera --move --place-on-door-line"
```

### 3-2. **`ras1`** Stage 2 실행
(`ras1`은 `servos.4.offset_pwm = -100`이므로 실제 보드 `s4`는 `2000`입니다. 방향은 `left` 또는 `right`로 먼저 `--move` 없이 프로브해 선택하세요. `--lens`는 로봇의 카메라 렌즈 보정 JSON, `--ras2-optics`는 `geometry.py`/`poses.py`가 들어 있는 폴더 경로이며, `camera-chain.json`은 `green_wall_mapper.py`와 같은 폴더에 이미 포함돼 있습니다.)
```bash
POSE='{"1":1480,"3":650,"4":2000,"5":1950,"6":1500}'
ssh <SSH_HOST> "python3 ~/ugrp_door_v2/experiments/2026-11-12-green-wall/track_door_segment_v2.py \
  ~/ugrp_door_v2/run_place_ras1 \
  --rig ras1 \
  --runtime ~/ugrp_sim2real/scripts \
  --lens <RAS1_LENS_JSON> \
  --ras2-optics ~/MasterPi/tools/red_block_20261112 \
  --direction left \
  --stop-distance-cm 32.0 \
  --fwd-step-cm 1.15 \
  --handoff-pose '$POSE' \
  --min-battery-mv 6850 \
  --prepare-camera --move --place-on-door-line"
```

완료 후 `~/ugrp_door_v2/run_place_*/result.json`, 마지막 `align-*.jpg`, `*-post-place-verify-*.jpg`를 확인하세요.

## 4. 핵심 안전·주의사항 표

| 항목 | `ras2` | `ras1` | 이유 |
| --- | --- | --- | --- |
| `servos.4.offset_pwm` | `0` (`s4 <= 2400` 엄수) | `-100` (논리 `2030` = 물리 `1930`) | 잘못된 `s4` 상한 초과 시 팔 간섭/과부하 |
| 배터리 하한 | `6,850 mV` | `6,850 mV` | 2S Li-ion 과방전·SD 손상 방지 |
| 화이트밸런스 | Stage 1: `3800 K` / Stage 2: **Auto(`1`)** | 동일 | Auto에서 바닥 오검출, 3800 K에서 문 미검출 |
| 큐브 각도 | 정면(flat face, `3.0 cm`) 권장 | 동일 | 45° 다이아몬드(`4.24 cm`)는 집게 폭 초과로 미끄러짐 |
| Stage 2 가드 | `spd=35`, `back_wall_blocked` | `spd=35`, `back_wall_blocked` | 뒷벽 반복 충돌로 인한 큐브 이탈 방지 |

## 5. 오프라인 단위 테스트
```bash
python3 -m pytest -q test_door_v2_unit.py
```
