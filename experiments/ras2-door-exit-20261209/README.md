# RAS2 무부하 틈 탐색·통과

## PowerShell 한 번 실행

UGRP 프로젝트 폴더에서 실행한다.

```powershell
& '.\experiments\ras2-door-exit-20261209\run_ras2_door.ps1'
```

로봇을 짐 없이 세트장 안에 두고 이동 경로를 비운다. 명령은 RAS2의 기존 V2 설치본에 SSH 한 번으로 접속한다. 비밀번호는 SSH 프롬프트에서 입력한다. 실행에 필요한 동안만 `ugrp-camera.service`를 정지한다. 전용 터널에서 카메라 준비를 확인한 다음 탐색·접근·통과를 실행하고, 종료하면 해당 서버를 정지하고 이번에 정지시킨 카메라 서비스를 복구한다. 틈을 찾지 못하면 제자리 탐색을 종료한다. 로그는 `outputs/ras2-door-날짜-시간/`에 저장된다. `-ObserveOnly`는 사진 한 장만 확인하고, `-StopAtDoor`는 문 앞에서 정지한다.

`Connection timed out`이면 RAS2가 `192.168.137.11:22`에서 응답하는지 확인한다. 이 런처는 파일을 다시 복사하지 않는다. 설치본이 없으면 Pi에 V2 런타임을 한 번 설치해야 한다.

2026-12-09 검증에서 PowerShell 5.1 구문과 Pi용 셸 구문을 확인했다. 로컬 가짜 서버에서 카메라 준비 신호 전달, `-ObserveOnly` JPEG 수신, 실행기가 연 서버의 `shutdown` 응답을 확인했다. 원본은 `outputs/ras2-door-launcher-check/`에 있고, 마지막 관측 결과는 `outputs/ras2-door-20261209-180736-369/summary.json`에 있다. 실행기 SHA-256은 `a194f1d5da6bd01b2936ecaeecb43343a37cab18f11546d132ecb42046973139`다. 실제 RAS2의 SSH 포트가 타임아웃돼 새 실행기의 실물 확인은 미실행이다.

## 코드 구성

`ras2_through_door.py`는 `sim2real-align-dr-20261208`의 현승 코드에서 카메라 투영, 바퀴 펄스, RAS2 실물 입출력을 사용한다. 출발 자세를 자기 좌표계 원점으로 두고 열린 틈을 모르는 상태로 시작한다. 새 영상마다 초록색 벽 사이를 확인하며, 틈을 처음 보면 회전을 멈춘 뒤 여러 영상에서 양쪽 끝을 대조한다. 틈이 확인되면 차체를 그쪽으로 향하게 하고, 짧은 펄스마다 바퀴와 고정 카메라의 이동 공간을 확인하며 접근·통과한다.

상자 없이 시험할 수 있게 집기·놓기를 호출하는 대신 카메라를 기존 `arm:far` PWM에 고정한다. 기본 `ras2_pick_20261205.json`의 실측 원본 어안 영상과 정면 자세의 피치 보정을 사용한다. `RealIO`와 Pi의 명령 서버는 기존 바퀴·서보 보정과 펄스 만료를 적용한다. 틈의 위치와 차체 이동은 자기 RGB와 발행한 바퀴 명령으로 추정한다. [검출](https://github.com/cmkang131/UGRP-Multi-Robot-Collaboration-Project/blob/sim2real-align-dr-20261208/harness/place_memory_v1.py#L56-L116) · [탐색·정렬·통과](https://github.com/cmkang131/UGRP-Multi-Robot-Collaboration-Project/blob/sim2real-align-dr-20261208/harness/carry_nav_v1.py) · [RAS2 보정](https://github.com/cmkang131/UGRP-Multi-Robot-Collaboration-Project/blob/sim2real-align-dr-20261208/configs/real_robot/ras2_pick_20261205.json)

## RAS2에서 명령·카메라 서버 열기

RAS2에서 같은 브랜치 체크아웃을 열고 실행한다. 이미 같은 보정 파일로 서버가 동작 중이면 그 서버를 사용한다. 같은 바퀴와 카메라를 제어하는 클라이언트는 한 번에 하나만 실행한다. 처음에는 짐 없이 바퀴를 안전하게 띄운 채 정지를 확인하고, 바닥 시험은 정지 수단과 현장 감시를 확보한 상태에서 진행한다. [공식 구동 절차](https://github.com/cmkang131/UGRP-Multi-Robot-Collaboration-Project/blob/sim2real-align-dr-20261208/docs/sim2real/README.md#구동-전-체크리스트)

```bash
mkdir -p outputs
python3 scripts/ugrp_session.py run ras2-door-server -- \
  python3 scripts/masterpi_robot_server.py --board i2c --camera-port 8766 \
  --calibration configs/real_robot/ras2_pick_20261205.json \
  --log outputs/ras2-door-server.jsonl
```

시험을 마치면 이번 시험에서 시작한 Pi 서버 터미널에서 `Ctrl+C`를 누른다. 노트북 주행 실행기도 `Ctrl+C`를 받으면 정지 명령을 보내고 연결을 닫는다.

## Windows PowerShell에서 실행

기존 Windows 런처를 쓸 때는 첫 PowerShell 창에서 서버와 SSH 포워딩을 함께 시작한다. RAS2의 기존 SSH 계정으로 로그인한 뒤 창을 열어 둔다. 이 런처가 시작하는 Pi 서버는 `127.0.0.1`에 바인딩되며, 노트북은 SSH가 여는 로컬 `8765`와 `8766`에 연결한다.

```powershell
& '.\outputs\run_ras2_sim2real_windows.ps1' -Mode Server -RobotAddress ras2
```

`/dev/video0`이 `Device is busy`로 표시되면 Pi 서버가 `camera_start` 이벤트 전에 종료된다. Pi에 `ssh ras2@ras2`로 로그인해 `sudo fuser -v /dev/video0`의 PID와 `systemctl --user status ugrp-camera.service --no-pager -l`의 PID를 대조한다. 점유 프로세스가 이 서비스에 속하면 `systemctl --user stop ugrp-camera.service`로 정지하고 `sudo fuser -v /dev/video0`을 다시 실행해 장치가 비었는지 확인한다. 다른 프로세스가 점유하면 해당 작업의 터미널에서 종료한다. Windows 서버 창에서 `camera_start`를 확인한 뒤 관측 명령을 실행한다. 시험 후 이번에 정지시킨 `ugrp-camera.service`는 Pi에서 `systemctl --user start ugrp-camera.service`로 복구한다. [기존 RAS2 보정 절차](https://github.com/cmkang131/UGRP-Multi-Robot-Collaboration-Project/blob/sim2real-align-dr-20261208/docs/sim2real/tasks/T03b_short_pulse_bench.md#L109-L118)

두 번째 창에서 아래 명령을 실행한다. 앞 절의 Pi 직접 실행 명령으로 서버를 시작한 경우에는 `--host ras2` 또는 Pi IP를 사용한다. 재실행할 때는 새 `--out` 경로를 지정한다.

```powershell
$ugrp = "$env:USERPROFILE\Documents\ChatGPT\UGRP"
$repo = "$ugrp\outputs\sim2real-align-dr-20261208"
$python = "$ugrp\.venv-sim\Scripts\python.exe"
$runner = "$ugrp\experiments\ras2-door-exit-20261209\ras2_through_door.py"

& $python $runner --repo $repo --host 127.0.0.1 --observe-only --out "$ugrp\outputs\ras2-door-observe-01"
& $python $runner --repo $repo --host 127.0.0.1 --stop-at-door --out "$ugrp\outputs\ras2-door-align-01"
& $python $runner --repo $repo --host 127.0.0.1 --out "$ugrp\outputs\ras2-door-cross-01"
```

`--observe-only`는 카메라 자세를 맞추고 정지 영상 한 장의 후보를 저장한다. `--stop-at-door`는 문 앞 정지까지 시험한다. 전체 시험에는 로봇을 세트장 안의 시작 위치에 다시 놓는다. 출구가 검출되지 않아 원본 코드가 `search_move`를 제안하면 실물 실행기는 `door_not_found_search_move_blocked`로 종료한다. `summary.json`의 `pass_commands_completed`는 통과 펄스의 전송 완료를 뜻한다. 차체가 완전히 빠져나왔는지는 현장에서 확인한다. 탐색과 정렬에는 `summary.json`의 `nav.steps`와 `vision`, `commands.jsonl`, `look-frames/`의 관측 JPEG를 사용한다.

## 2026-12-09 17:44 RAS2 벽 방향 이동

실행한 `carry_nav_v1.py`, `place_memory_v1.py`, `ground_projection.py`, 펄스 생성기는 참조 브랜치의 대응 파일과 일치했다. 이 주행의 로그에 검출된 문은 없었다. 제어 시간 25.3초에 원본 `CarryNav`의 `move_to_look_elsewhere`가 진입했고, `open_m=4.0`인 방향을 선택해 `left:177.46,fwd:1.000`을 생성했다. 회전 펄스 35개와 전진 펄스 72개가 전송된 뒤 두 번째 탐색 중에 실행이 중단됐다. 1m는 계획 거리이며 실측 이동 거리는 기록되지 않았다.

`00254-search_move.jpg`는 벽이 화면을 채운다. 원본 검출기에 이 JPEG를 넣으면 중앙 200개 열 중 벽 조건을 통과한 열이 0개이고 `open_distance()`는 4m를 돌려준다. 이 프레임 중앙 상부의 중앙값은 OpenCV HSV의 H=95로, 원본 벽 검출의 H=55–85 범위 밖이다. 해당 JPEG는 단계 전환 프레임이다. 첫 탐색의 각 정지점이 저장되지 않아, 출구가 실제 시야에 들어왔는지와 해당 프레임에서 거부된 조건은 미확인이다. [원본 거리 계산](https://github.com/cmkang131/UGRP-Multi-Robot-Collaboration-Project/blob/sim2real-align-dr-20261208/harness/place_memory_v1.py#L119-L140) · [원본 탐색 이동](https://github.com/cmkang131/UGRP-Multi-Robot-Collaboration-Project/blob/sim2real-align-dr-20261208/harness/carry_nav_v1.py#L525-L565)

원본 파일은 그대로 두고 RAS2 실행기가 `search_move` 계획을 바퀴 명령으로 펴기 전에 종료하도록 수정했다. 카메라가 출구를 찾았을 때의 접근·정렬·통과는 원본 상태 기계를 사용한다. 각 관측 JPEG와 관측 단계별 저장 후보 수를 기록한다. 수정한 실행기는 실물에서 다시 구동하지 않았다.

실물 원본은 `outputs/ras2-door-cross-20261209-174402/`에 있다. `summary.json` SHA-256은 `5d58797eadf56d7330b9fbf985387292f122d96c2d2a9baabfb0917e747fba8c`, `commands.jsonl` SHA-256은 `0f1b26a858cd5651ca5b618412e924fcf4e1cb21d951cb6e9fb3c98f04732b23`이다.

수정 파일 SHA-256은 `2f04007ed16675adda9d18124abf2454a82529d7a39bf0391e65234f2ccfd3e4`다. 보존된 `00254-search_move.jpg`를 각 관측에 반복 입력하는 가짜 보드 재현에서 원본은 같은 `left:177.46,fwd:1.000`을 골라 전진 펄스 72개를 발행했다. 수정 실행기는 전진 펄스 0개로 종료했다. 수정 실행기의 별도 합성 영상 시험에서는 문 앞 정지 358틱과 통과 명령 완료 449틱을 확인했다. 원본과 수정 결과는 `outputs/ras2-door-offline-20261209/missed-wall-original/result.json` (`39c9f3b7887aa87e401abc433e26e91d22f6e3a5dc9c8cb0ee35b994b47455be`) 및 `outputs/ras2-door-offline-20261209/missed-wall-fixed/result.json` (`633e36bb2a80e65daf894e2865e2b382239fb3527ee44af0f2733f4764f5895b`)에 있다.

## 2026-12-09 19:01 벽 모서리 오검출

`ras2-door-20261209-190106-573`에서 36 JPEG를 72회 검출에 사용했다. `00113`–`00115`에는 실제 틈 양쪽 끝이 보인다. 원본 검출이 수용한 세 후보는 `00189`에서 두 개, `00190`에서 한 개였고, 두 사진 모두 막힌 벽 모서리를 찍었다. `no_clear_way_to_door`는 그 위치로 향한 원본 경로 검사에서 발생했다. 처음 로깅된 `FATAL`은 이 주행 판정이 기록된 뒤의 Pi 카메라 종료 메시지다.

RAS2 관측 경로에만 청록색 벽을 기존 검출기의 초록색 범위로 맞추는 처리를 추가하고 빈손 실행의 하단 화물 가림을 제거했다. 원본 JPEG 사용 시 피치는 보정 파일의 워프 6°와 잔차 8°를 합한 14°로 바꿨다. 최신 두 실물 기록을 재생한 결과, 원본 후보 3개와 4개가 모두 제거됐다. `00113`–`00115`의 양쪽 끝을 수정된 투영으로 계산한 폭은 약 0.233m였다. 줄자로 잰 실제 폭은 없으며 원본 근거리 허용 범위 0.40–0.62m를 유지했다. 합성 청록색 벽과 0.52m 틈 시험에서 문 앞 정지 337틱, 통과 명령 종료 423틱을 확인했다. 실물 재주행은 미실행이다. [피치 실측 기록](https://github.com/cmkang131/UGRP-Multi-Robot-Collaboration-Project/blob/sim2real-align-dr-20261208/experiments/sim2real-20261205-T03b-ras2/posture_pitch_table/README.md)

PowerShell 실행기는 Pi 서버가 정상 종료할 때 카메라 전송 스레드를 기다리고 OpenCV 캡처를 닫는다. 로컬 가짜 서버에서 연결과 종료 명령을 확인했고, Pi 초기화 코드의 셸·Python 구문을 검사했다. 실제 Pi에서 종료 오류가 사라지는지는 미확인이다.

실물 원본 `outputs/ras2-door-20261209-190106-573/summary.json` SHA-256 `295aaebdb44bbb8589d85c4dca428b758f62228dbd5f4add28a21b88a45f1c8e`. 재생 결과 `outputs/ras2-door-launcher-check/real-ras2-corrected-replay.json` SHA-256 `713e1f5cfa40989757c214a104eabd02c1c7f0a07141cf85d373c36fa5e4c0e5`. 주행 실행기 SHA-256 `8e8c8475572bd27c28ef382d5e0bceb0abbf260c3d63d62569c35d10b239fb02`. PowerShell 실행기 SHA-256 `86cb05bddc60ad97cc2b8deb179fea7f87b0956507e2401afdfdcbfa6dca62cd`.

## 2026-12-09 최초 실행기 오프라인 검증

Windows Python 3.12.10, NumPy 2.5.2, OpenCV 5.0.0. 참조 브랜치 SHA `9dbd814b6fc9045636defe1f7caac973c60c7905`. 로컬 실행기 SHA-256 `bd1f9b2b9c921d874e3ba2337fb51add7566c3f76b6277c54a237c0b927f161f`. 합성 장면은 참조 코드의 명목 바퀴 이동량과 RAS2 프로파일을 사용한 가짜 보드로 검증했다. 실물 주행과 MuJoCo 물리는 확인하지 않았다.

| 검사 | 결과 | 로컬 원본과 SHA-256 |
|---|---|---|
| 합성 영상에서 탐색·정렬·통과 | 449틱, `pass_commands_completed`, 합성 문 평면 통과 | `outputs/ras2-door-offline-20261209/synthetic-through_door-final/result.json`, `f91066575ea54d3262babad0d492099975a0828f3bd72d3a26063dcb0558d9c1` |
| 합성 영상에서 문 앞 정지 | 358틱, `in_front_of_door`, 합성 문 앞 정지 | `outputs/ras2-door-offline-20261209/synthetic-door-final/result.json`, `d67b351cb4404010e2cb183ac507ad79dcfcc9240b2e4812d493245e55edb181` |
| 가짜 Pi CLI 관측과 탐색 시간 상한 | 바퀴 명령 없는 관측, 탐색 중 `cap_end`, 두 실행 모두 서버 정지 수신. 최종 실행의 최소 전송 간격 0.109초 | `outputs/ras2-door-offline-20261209/cli-observe-final/summary.json`, `68cc277e361a63295df4b80d4e1af65041120849dc5a81be220787b5fb2b94bd` · `outputs/ras2-door-offline-20261209/cli-cap-final/summary.json`, `8ca539ebff3e165fa58b3d2b00be9aa3cfb61899f04ac9606962b89c22c52dda` |

원본 브랜치의 관련 테스트는 3개가 통과했다. 수정하지 않은 `RealIO`의 Windows 전송 간격 검사는 최소 0.094초로 실패했다. 새 실행기는 직전 실제 전송 시각을 기준으로 0.1초가 지났는지 다시 확인한다. 오프라인 검증 코드는 로컬 `outputs/ras2-door-offline-20261209/source/`에 있다.

## 2026-12-09 19:12 탐색 후 틈 방향 복귀와 중앙 정렬

시각 관측과 통과 가능 판정을 구분한다. 회전 탐색 중 별개 프레임 두 장 이상에서 양쪽 벽 끝이 보인 시야를 저장한다. 회전을 마치면 선택한 관측 이후의 회전 펄스를 역방향으로 보내 그 시야로 돌아간다. 멈춘 뒤 카메라로 틈을 다시 읽고 방향을 보정한다. 접근은 기존 경로 검사와 문 축을 사용한다. 통과 직전에 양쪽 끝을 다시 읽어 카메라의 중앙선 이탈과 차체 직진선의 측면 여유를 확인한다. 폭, 중앙 정렬, 장애물 조건을 만족해야 전진한다.

19:12 실물 주행은 원본 근거리 폭 검사에서 후보가 없어 정지했다. 저장된 실물 영상 36장 재생에서 수정 실행기는 112번째 틱의 관측을 기억하고, 탐색 종료 후 그 방향으로 돌아가는 회전 펄스 42개를 계획했다. 이 영상의 추정 폭은 0.236–0.238m였고 원본 근거리 통과 범위 0.40–0.62m를 유지했다. 실물 복귀 회전과 통과는 재실행하지 않았다.

0.52m 틈의 합성 영상 검증에서 방향 복귀와 중앙 검사 뒤 통과 명령을 456틱, 문 앞 정지를 423틱에 완료했다. 폭 0.24m의 입력과 중앙에서 0.13m 벗어난 입력에서는 통과를 허용하지 않았다. 결과는 `outputs/ras2-door-offline-20261209/synthetic-through_door-ras2-centre-v2/`와 `synthetic-door-ras2-centre-v2/`에 있다.

실물 원본 `outputs/ras2-door-20261209-191217-527/summary.json` SHA-256 `60cd29432b2db53977c271193cc903cc81cbfab541463968afef297f7865ab2f`. 실물 영상 재생 `outputs/ras2-door-launcher-check/replay-191217-centre.json` SHA-256 `074490408dba5ff6566a0820e57feffa8a7c82a6a411516f2346856742a20f99`. 실행 코드 SHA-256 `8d424daa1ec9be69af37ff5fe224b63607692fc2ffe79612f96536944fd67466`.

## 2026-12-09 19:24 실물 방향 복귀 확인

19:24 실물 실행에서 탐색을 마치고 틈 방향으로 돌아갔다. 마지막 사진에 틈이 다시 보였고, 카메라가 본 틈 중심의 좌우 각도 차이는 약 1.0°였다. 재관측 폭 추정값 0.230m에서 `opening_width_outside_verified_range`로 종료했다. 직선 이동 펄스는 0개였다. 틈에 접근한 뒤의 차체 중앙 정렬과 통과는 이 주행에서 평가하지 않았다. 폭은 영상 추정값이며 줄자로 잰 실측값은 확인되지 않았다.

로컬 원본 `outputs/ras2-door-20261209-192430-268/`의 `summary.json` SHA-256 `37553392440544677f9a22a31a349093b679440a4043caa76ec0cc3c95e6d7cb`, `commands.jsonl` SHA-256 `ff176705d2788f17265f523e42ec56aa24b50500931e6fe9f2758a64f6212986`, 마지막 관측 `00366-lower.jpg` SHA-256 `6eef1664de8177afb45e5d1f228dfec249fd89ee119b73b35b7b96dea4f893d4`.

## 2026-12-09 바퀴로 실행하는 다섯 단계

1. 탐색에서 확인한 틈 양 끝을 저장한다. 다시 돌아본 영상에서 양 끝의 중점과 틈의 면을 계산한다.
2. `face_opening`에서 차체를 회전해 카메라가 틈을 향하게 한다.
3. `centre_opening`에서 차체와 고정 카메라를 틈 중앙선으로 옮긴다. 카메라의 차체 장착 위치를 목표점에 반영하며 원래 경로 충돌 검사를 사용한다.
4. `align_normal`에서 바닥 평면에 투영한 카메라 방향을 바깥쪽을 향한 틈의 법선과 맞춘다. 회전 후 측정에서 중앙선 이탈이 생기면 중앙 맞추기로 돌아간다.
5. `pass`에서 새 영상의 폭과 직진 여유를 확인하고 직진한다. 원래의 통과 가능 폭 범위를 적용하는 시점을 중앙선 및 법선 정렬 뒤로 옮겼다. 카메라 자세는 초기화 한 번 뒤 고정된다.

합성 영상에서 0.52m 틈 통과 481틱, 문 앞 정지 448틱을 확인했다. 두 시험의 모든 PWM이 같았고 통과 단계에서 바퀴에 같은 명령이 전달됐다. 0.24m 틈 시험에서는 중앙선 이탈 추정이 5.0cm에서 0.5cm로 줄었고 법선 방향 오차는 0.01° 이하로 측정됐다. 해당 시험은 408틱에 폭 조건으로 종료됐고 틈을 넘지 않았다. 이 수치는 합성 영상에서의 추정이며 수정본의 실물 재주행은 수행하지 않았다.

실행기 SHA-256 `631094a70fe0489dd59eee1a816ae2e921340ed7f53d06fb66549c2fc200f512`. 원본 로그는 `outputs/ras2-door-offline-20261209/`에 있다. `synthetic-through_door-ras2-wheel-stages/result.json` SHA-256 `161f008fd6aef38750b7ae8ca2affcd495b2329b435fda68aa88ea2ef6cf1bd3`, `synthetic-door-ras2-wheel-stages/result.json` SHA-256 `283e2c629cdf52a5195ba14f3e485d8ac3e9080b0ea0659c89ba74ac63f97018`, `synthetic-narrow-ras2-wheel-stages-near/result.json` SHA-256 `dcbd6e0b402dfaca5a03c48f073d43458daeafa8fcd0a0f59d24d78140e5d097`.

## 2026-12-09 21:35와 21:46 주행 재검토

21:35 주행의 132번 사진은 틈이 왼쪽에서 잘렸고 151번 사진은 오른쪽에서 잘렸다. 당시 30° 간격의 정지 영상에는 그 중간 위치가 없었다. 21:46에는 마지막 스캔에서 틈을 다시 봤지만 화면 중심 오차 약 3.19°가 당시 한 펄스 허용 범위 안이라 실제 복귀 보정이 0펄스였다. 이어서 중앙선 목표 한 곳에서 장애물 점까지 0.185m로 계산돼 0.20m 기준에서 정지했다. 두 실행에 법선 정렬 또는 통과 명령은 없었다.

한 바퀴의 명목 회전량은 유지하고 15°마다 사진을 얻도록 바꿨다. 양쪽 잘린 뷰가 연달아 나오면 두 방향 사이까지 차체를 회전시키고, 그 자리에서 양쪽 끝을 새로 확인해야 이동을 시작한다. 목표가 보인 뒤 남은 방향 오차는 회전 펄스 하나의 절반을 기준으로 보정한다. 중앙 이동 후보가 막히면 기존 정지 거리 후보 중 다른 위치를 같은 여유거리 기준으로 확인한다.

실물 저장 영상 재생에서 21:35 기록의 두 시야 사이로 복귀하는 회전과 21:46 기록의 추가 회전 1펄스를 계획했다. 21:46의 원래 관측 위치에서는 0.50m 앞 정지 위치가 여유거리 검사를 통과했다. 수정 후 그 위치로 실제 이동한 결과는 아직 없다. 합성 0.52m 틈에서 직진 통과 637틱과 중앙·법선 정렬 후 문 앞 정지 604틱을 확인했다. 합성 0.24m 틈에서는 중앙·법선 정렬 후 폭 검사에서 564틱에 종료했다.

원본과 결과는 `outputs/`에 보관한다. 21:35와 21:46의 `summary.json` SHA-256은 각각 `5be3768c0eb792e4c9460e7b7df130b5c895f05c4522e25ba029ea99498ea1f6`, `4e9544a3551d007a6c858d224a8dbf038dfb0e1bc93f30e1a34f967837428a7f`다. 진단 `ras2-door-launcher-check/replay-dec9-turn-and-route.json` SHA-256 `25f54c6fe042273047a895eed45b41470c0b567527b4104447930004bb511579`. 실행기 SHA-256 `a81019d5030267775b5f56be04c8b88a999c4e0b260930fcf5ef8a0a140c2b62`.

## 2026-12-09 틈 방향 복귀와 면적 비교

21:58 실물 로그에서 기존 코드는 탐색 행 33을 선택하고 오른쪽으로 69펄스를 보냈다. 이후 카메라가 틈을 다시 발견하지 못해 `remembered_opening_not_reacquired`로 종료했다. 탐색 행 353의 카메라 영상에는 틈이 거의 화면 중앙에 보였다.

탐색은 한 바퀴의 명목 회전량을 유지한다. 같은 정지점에서 얻은 여러 영상의 틈 면적 중앙값으로 방향을 고르고, 탐색이 끝난 뒤 짧은 쪽으로 회전한다. 회전량은 바퀴 명령으로 추정하며 실제 각도는 정지 후 새 영상으로 보정한다. 중앙선에 도달하면 한 자리에서 예상 정면과 좌우 한 펄스 방향을 각각 본다. 어안 보정 영상에서 양쪽 벽 끝으로 둘러싸인 영역의 픽셀을 센다. 중앙선과 직진 여유 조건을 충족한 관측 중 면적이 가장 큰 방향을 선택한다. 면적은 움직인 뒤 다시 확인하며, 원래의 0.40–0.62m 폭 범위와 경로 여유를 충족할 때 직진한다.

실행 코드 커밋 `f9b8a1300900ebe93d91ca3650dd2560c9690956`, 실행기 SHA-256 `6919d65d0a2fc94d2acd38d342ae9ae266d691150ef180a1276c8e24092bd943`. Windows Python 3.12.10, OpenCV 5.0.0, NumPy 2.5.2, RAS2 V2 보정과 참조 코드 `9dbd814b6fc9045636defe1f7caac973c60c7905`를 사용했다. 실물 영상 재생과 명목 바퀴 이동량 기반 가짜 보드로 검증했다. 실제 바닥에서의 회전량, 폭, 통과는 미확인이다.

결과 원본은 `outputs/ras2-door-offline-20261209/ras2-aperture-verified-20261209-222018-552/`에 있다.

| 검사 | 결과 | 결과 파일과 SHA-256 |
|---|---|---|
| 21:58 실물 관측 재생 | 행 353의 88,133px² 관측 선택, 오른쪽 9펄스 계획. 해당 관측의 영상 추정 폭은 0.266m | `ras2-215849-replay.json` · `1a7311c3453fc7c31f88a1f3ae7de368fed6c12316040aed58a221c39537611f` |
| 0.52m 합성 틈 | 716틱, 틈 중앙선에서 정렬 후 직진으로 문 평면 통과 | `wide.json` · `e4cd5ae90bd45e2c92e2fa2ecd0642e4fedf1db474dde2689dc3473d1b28c28d` |
| 문 앞 정지 모드 | 622틱, 면적 정렬 후 문 앞 정지 | `stop.json` · `26a8edbbae28ee15446f00cc45650302e9bee8b92bb29a8cb703af6cd8135a08` |
| 0.24m 합성 틈 | 643틱, 면적 정렬 후 폭 검사에서 정지 | `narrow.json` · `d476661e6dc8e32ed419e7928277de2d460ff9efe4322f3bdf635642cca65b7d` |
| 면적 비교 | 두 유효 뷰에 1000px²와 2000px²를 입력했고, 면적이 큰 방향으로 돌아가는 명령을 확인 | `largest-side-view.json` · `d0ea8b5c564745271c4953489d1c3bf4327cd6da2587d406a401fdbb9a4942b4` |

가짜 보드의 카메라 PWM은 모든 틱에서 일정했다. 21:58 실물 원본 `outputs/ras2-door-20261209-215849-712/summary.json` SHA-256 `822712a48b86d3962a0f9f497c8f4ce955767368f156ad6f54879b72614b4892`. 재현 스크립트 `outputs/ras2-door-offline-20261209/source/check_ras2_area.py` SHA-256 `4228f37dbd0d8ee427374605009ea91adb8fcc5356ffe13e8126f60538d4738e`.

## 2026-12-09 탐색 조기 종료와 접근 중 회피

22:24 주행에서 첫 저장 영상에 틈이 보였다. 이전 실행기는 탐색을 마치고 9펄스를 돌아간 뒤 틈을 다시 발견하지 못해 `remembered_opening_not_reacquired`로 끝났다.

새 실행기는 첫 틈 관측에서 바퀴를 멈추고 새 프레임으로 확인한다. 고정 카메라로 초록색 벽 밑선과 틈을 추적한다. 차체 및 바퀴와 카메라 돌출부를 각각 여유가 있는 바닥 영역으로 모델링해 다음 회전의 쓸림과 전진 약 8.5cm 구간을 확인한다. 위험이 예상되면 먼저 정지하고, 회전 경로가 비어 있고 전진 여유가 늘어나는 방향으로 한 펄스씩 회전한다. 회전 여유가 없으면 정지한다.

차체 영역은 저장소 도면의 185×162mm, 카메라 영역은 고정 자세의 투영과 35mm 여유를 사용했다. 최소 통과 폭 추정값은 0.25m다. 양쪽 끝이 시야에서 벗어나면 최근 관측과 펄스 이동량을 최대 0.80m까지 사용하면서 새 영상의 벽 검사를 계속한다. 전방 RGB에서 가려진 옆면과 뒤쪽 벽은 이전 관측으로 추정한다. 실제 RAS2의 회피와 통과는 재주행하지 않았다.

실행 코드 커밋 `cc88e8412cfb4eea5525cdce86e653ba4d82bbd7`, 실행기 SHA-256 `dd8c69ec552597c31565851fd8975883f40b6c2e597ab93d2f59580d10d371df`. Windows Python 3.12.10, OpenCV 5.0.0, NumPy 2.5.2, RAS2 V2 보정과 참조 코드 `9dbd814b6fc9045636defe1f7caac973c60c7905`를 사용했다.

| 검사 | 결과 | 로컬 결과 파일 |
|---|---|---|
| 22:24 실물 영상 재생 | 첫 영상에서 틈을 잠정 검출해 회전 0펄스, 같은 프레임을 반복 입력해도 대기. 저장된 두 개별 프레임에서 틈을 확인하고 단계 전환 | `archived-frames.json` |
| 0.52m 합성 틈 | 4펄스 탐색, 97틱 통과. 중심에서 0.14m 옆으로 출발했을 때 6펄스 탐색, 106틱 통과. 두 시험에서 가짜 보드의 바퀴와 카메라가 문설주에 닿지 않음 | `wide.json` · `offset.json` |
| 문 앞 정지와 0.24m 합성 틈 | 정지 모드는 67틱에 문 앞 정지. 좁은 틈은 86틱에 폭 검사로 중단 | `stop-at-door.json` · `narrow.json` |
| 바퀴 또는 카메라 충돌 예상 | 벽 점을 좌우에 각각 입력한 네 모델 시험에서 정지 후 반대 방향으로 회전해 통과. 회전 여유가 없는 별도 시험은 무이동 종료 | `avoid-camera-*.json` · `avoid-wheel-*.json` · `blocked.json` |

관측 영상, 명령과 결과는 `outputs/ras2-door-offline-20261209/ras2-reactive-verified-20261209-225618-670/`에 보관한다. 결과 SHA-256은 `archived-frames.json` `5c8d9dc90bff37ebc00f9c439757aeb617c08603410812de9253137bf6ec293f`, `wide.json` `0494c6fb540d50e4105ba5d73f6cb577c592ac00e257a12e418d11d59c0b01c4`, `offset.json` `b8ea9595aa6c72c4037a267931223975e7f1a6c2f74f8cb20b2584ff9cc56602`, `blocked.json` `873086a745eb68c451c42c4b5bd12586dd90644ea609f62601b3f765705f6ebb`이다. 재현 스크립트 `outputs/ras2-door-offline-20261209/source/check_ras2_reactive.py` SHA-256 `be86ede9e95ede47363204aea41080657bb90316410f7c80d10ee84d8d3cd724`. 22:24 실물 원본 `outputs/ras2-door-20261209-222411-519/summary.json` SHA-256 `98f0fb193c382c081d90ebe25a6bd390750b1573ec3afaa4e39fd0d84484a293`.

루프백 가짜 서버에서 관측 모드와 시간제한 종료, 양쪽 실행의 서버 정지 수신을 확인했다. 시간제한 실행의 최소 전송 간격은 0.125초다. `outputs/ras2-door-offline-20261209/`의 `cli-observe-reactive-34e1fa/summary.json` SHA-256 `42d92ab7286568b3c179855ce20a55520769fb04462aa644aae7a9a5f93a7fdc`, `cli-cap-reactive-34e1fa/summary.json` SHA-256 `0e84894627c1e06039cf2b4c1fcde20a587e4230ccc4506c1e802108aa6d5844`.

## 2026-12-09 첫 검출 후 정지 유지

23:13 실물 실행에서 카메라 73프레임 중 틈 후보는 한 프레임에서 잡혔다. 9.093초에 정지 명령이 적용됐고 9.250초에 다시 왼쪽 회전 명령이 적용됐다. 카메라 프레임 102와 104의 JPEG는 당시 저장 간격에 포함되지 않았다.

첫 틈 후보를 저장하는 즉시 바퀴를 정지한다. 최소 4제어 주기 동안 정지를 유지한 뒤 새 프레임에서 두 벽 끝을 대조한다. 중간에 검출이 사라져도 후보를 최대 8제어 주기까지 유지한다. 같은 틈을 재확인하면 접근 단계로 넘어가고, 확인 시간 안에 다시 보이지 않으면 제자리 탐색을 재개한다. 첫 정지와 확인 중 영상을 저장한다.

실행 코드 커밋 `b4ea7d318ea0afa2c712e00ef26374dd1f2b19f6`, 실행기 SHA-256 `017e2a361d9ca15d457b1d46dbf6fdfda2c5a88c34e45cf04680286b715713d8`. 앞 절과 같은 Windows 환경과 보정을 사용했다. 22:24 실물 JPEG에 미검출과 중복 프레임을 삽입해 최초 검출부터 4주기 후 재검출까지 바퀴 명령이 0임을 확인했다. 한 장에서만 보인 입력에서는 8주기 후 회전이 재개됐다. 합성 0.52m 틈은 회전 4펄스에서 탐색을 멈추고 통과했으며, 총 100틱이 걸렸다. 실제 RAS2 재주행은 하지 않았다.

검증 원본은 `outputs/ras2-door-offline-20261209/ras2-search-hold-20261209-232340-798/`에 있다. SHA-256은 `intermittent-detection.json` `5c4e1d2b809a870f92f4894f6897e2258937895809d4aa197508bf547c34efa0`, `single-detection-timeout.json` `a9d2d5f6d464ace451777ef9babc71f7f83fafb48c5b178fefb4d54cde961394`, `wide.json` `b0bfba53275b57ecddb1bd5d0fc72f50fa6bac69c00d29d13692351126352ce7`이다. 재현 코드 `outputs/ras2-door-offline-20261209/source/check_ras2_search_hold.py` SHA-256 `a3db89c15deb22cef2aae0d47052c1a4c2d93e259470f90d9223f945c6d74d1f`. 23:13 실물 바퀴 명령 `outputs/ras2-door-20261209-231356-845/commands.jsonl` SHA-256 `c5bf294ff6a1df181afd477dee852d74df025c0de65bca9f8cb1876905ce1383`.
