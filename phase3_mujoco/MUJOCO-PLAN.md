# MuJoCo 3D 시뮬레이터에 텍스트 실험 팀 구조 이식: 계획

- 작성일: 2026-11-30 (조사 시점 기준. 보고서에 적힌 날짜는 각 보고서의 날짜다)
- 범위: 읽기 전용 조사. 코드 수정, 패키지 설치(드라이런 포함), 시뮬레이션 실행, 모델·API 호출, 클라우드 명령, 메타데이터 조회를 하지 않았다.
- 표기: **(직접 확인)** 은 이 조사에서 명령을 실행하거나 원자료 파일을 읽은 것이다. **(보고서)** 는 보고서 문장을 옮긴 것이고 다시 실행하지 않았다. **확인 안 됨** 은 근거가 부족한 것이다.
- 경로 기준: `<work>/` 를 `claude-work/` 로 줄여 쓴다.
- 프로젝트 지침: `<project-root>`와 `claude-work` 아래에 AGENTS.md, agent.md, agents.md가 없었다(직접 확인). `sim2real-work/repo/AGENTS.md`는 다른 프로젝트 것이라 적용하지 않았다. 대신 `ugrp` 루트의 `REPORTING.md`, `EXPERIMENT-RULES.md`를 따랐다.
- 이 조사 결과는 Linear에 기록하지 않았다(외부 게시는 승인 필요).

## 0. 요약

1. **이식 기반은 `claude-work/20261123-phase3/rooms3`다.** 2방 팀 실행기(상자 한 개 운반)는 방 3개 일렬 구조와 맞지 않는다.
2. **물리 상태.** R1(장면, 변환기, 카메라 검사)은 완료. R2(단계 실행)는 2026-11-25에 한 번 돌았다(C2, 3시드). 시드 3과 6은 검사 통과, 시드 0은 실패했다(3번째 로봇의 집기 실패 1건). 세 시드 모두 배달이 한 건 이상 기록됐다. R3(플래너 연결), R4(기록), R5(클라우드 잡)는 시작하지 않았다.
3. **실행 위치.** Oracle은 에피소드를 돌릴 곳이 아니다. MuJoCo 3.16.0은 venv 하나에 있지만 torch, lerobot, ACT 체크포인트가 없고, 2코어에 부하 3.8, 가용 메모리 약 3.7 GiB다(직접 확인). 검증된 경로는 Cloud Run 이미지다. 플래너는 이미지 안에서 돌아야 한다(팀 실행기 `cr_task.py`와 같은 방식). 시작 가드는 소유자 결정 사항이다.
4. **지도와 비용.** 텍스트 실험과 같은 지도를 쓰려면 `scaled:2`(상자 6개, 로봇당 2개)가 맞다. 변환기는 v20 `envs-scaled`를 읽는다(직접 확인). 에피소드당 비용은 추정 $0.18–0.26(`scaled:1`, 행동 중앙값 8), $0.35–0.49(`scaled:2`, 중앙값 15), $0.55–0.78(`far2`, 24)이다.
5. **첫 실험 순서.** (T0) 텍스트 쪽 파일럿으로 모델이 1×3에서 풀 수 있는지, 구조가 구분되는지 먼저 본다. (S3) MuJoCo 파일럿 6회. (S5) 본 실험 3구조 × 지도 12개 × 2조건 = 72회. `scaled:2` 기준 약 $25–35, 벽시계 약 8–11시간(추정).
6. **착수 전 결정.** D1 문 규칙(자리 구조와 전달 행동), D2 상자 수(2개가 텍스트 방향), D3 실패 주입(행동 단위, p=0.2). 승인 항목은 4절 D4에 모았다.

## 1. 가장 최신 MuJoCo 다중 로봇 실행기 (질문 1)

| 경로 | 최신 수정 | 장면 | 로봇 수 | 저수준 제어 | 속도 |
|---|---|---|---|---|---|
| `claude-work/20261123-phase3/exec-repo/scripts/run_team_carry.py` (2,051줄, 저장소 HEAD `ba0eb35`) (직접 확인) | 2026-11-23 15:27 | 2방 기본 아레나(`scenes_coop.json`, 벽 x=2.2, 문 (2.2, 0.05) 폭 0.5 m 용량 1, 표지 11·12·13). 다중 운반 장면 3대·5상자, 6대·10상자 (`exec-repo/MCARRY.md`) | 장면 모드 2~3대(L1347). 6대는 가짜 모델 브리지 시험만 (보고서) | ACT 집기(별도 프로세스, `--actor-python`). 접근·운반·놓기는 고정 모션 코드 | 측정 없음. 실물 다중 운반 결과 확인 안 됨 |
| `claude-work/20261123-phase3/rooms3` (3방 일렬, R1 완료, R2 한 차례 실행) (직접 확인) | 2026-11-25 | 방 3개 일렬(2.65×2.70 m), 문 2개(1.10 m), 문마다 방향별 자리 2개(칸당 상자 1개), 방마다 ArUco 표지 1개 | 3대. 상자 3개(기본), `--boxes-per-robot 2`로 6개 | 핸드오프 자세, ACT 집기, 들기 확인, 놓기 표 87행 | 동작당 시뮬 약 150–180 s(C2 직접 계산). 벽시계/시뮬 3.24–3.76 (C1, 보고서). C2 벽시계는 기록 없음 |
| `claude-work/20261125-github-upload/repo/scripts/run_team_carry.py` (745줄) (직접 확인) | 내보내기 2026-11-25 | 2방 아레나, 3대 장면 30개(`scenes/scenes3_main.json`) | 2~3대 | ACT + 고정 모션 | 3대 에피소드 시뮬 422–492 s가 벽시계 63–113분(벽/시뮬 9.0–13.8, Cloud Run 2 vCPU, `20261116-cloudrun/validation/RESULTS.md`) |
| `claude-work/20261113-solo-hybrid/student-astra10-integration/scripts/run_team_carry.py` (884줄) (직접 확인) | 편집 2026-11-17 | 같은 아레나 | 2~3대 | 같음 + v39 스위치 | 확인 안 됨 |

속도 요약(sim 초 / 벽시계 초): 팀 실행기 약 0.07–0.11, rooms3 약 0.27–0.31.

결론
- 가장 최신의 3대 문 실행기는 `exec-repo`의 `run_team_carry.py`다. 방 구조는 `rooms3`다.
- 업로드 복사본(745줄)은 최신이 아니다. 2026-11-19 `code-pr` 사본과 md5가 같다(직접 확인: `d8ec236f…`).
- 실패 주입 옵션(`--fail-robot`, `--fail-at-s`, `--stop-failed-body`)은 `exec-repo`(L1295–1431)와 2026-11-17 사본에 있다. 업로드 복사본에는 없다(직접 확인).
- rooms3 C2 결과(직접 확인): 시드 0은 동작 3회 중 r3가 `grasp_failed`(1라운드), 시드 3은 4회, 시드 6은 3회. 시뮬 시간은 532.6 / 599.0 / 478.2 s. 시드 3 두 번째 라운드에 r1이 자리 `r2_r1`의 상자를 집어 표지에 옮겼다(`step-2.json`, 집기 자리 확인). 시드 0의 r2 파란 상자는 배달 기록 `delivered=True`다.
- 속도 두 측정이 3~4배 차이 난다. 원인은 확인 안 됨. 예산은 두 값을 모두 두고 잡는다.
- 2차 다중 운반의 실물 결과는 찾지 못했다(확인 안 됨. `MCARRY.md`는 오프라인 검증만 적고 있다).

## 2. 실행 위치, 실행 방법, Oracle 가능 여부 (질문 2)

### 2.1 검증된 실행 경로
- 팀 실행기: Cloud Run 잡 `ugrp-run`(프로젝트 `<project-id>`, 지역 us-central1, us-east1, us-west1, 작업당 2 vCPU·5 GiB). 이미지는 `20261116-cloudrun/image/Dockerfile.base`와 `Dockerfile.code`로 만든다(`RUNBOOK.md` §1). 컨테이너 안에서 플래너(`brain_server.py`)를 127.0.0.1에 띄우고, 키는 Secret Manager 파일 마운트에서 복사한다(`image/cr/cr_task.py` L5, L31, L56–61, 직접 확인). VM1에서도 돌았다. VM1의 학생 코드 묶음은 이 작업 공간에 없다(확인 안 됨).
- rooms3: `20261123-phase3/cloudrun/handover/Dockerfile`, 작업당 2 vCPU·6 GiB. 보관 단가 $0.000048/초(`REPORT-HANDOVER-CLOUD.md` L93, 보고서). **이 이미지에는 플래너가 없다**(직접 확인: 이미지 맥락 `rooms3`, `handover`, `exec`만 있음).
- C2 재실행(직접 확인): Cloud Build 성공, 잡 `ugrp-handover-gate` 배포, 실행 `ugrp-handover-gate-6h2lj`, 이미지 다이제스트 `sha256:4db994da…`. 결과는 `claude-work/20261123-phase3/cloudrun/runs/rooms3-c2-hBrZbgx2/rooms3-step/results/seed-{0,3,6}/`. `cloud-meta.json`에는 벽시계 시간이 없다.
- 팀 실행 명령(보고서 `team/README.md`): 플래너 서버를 키가 있는 호스트에서 띄우고, 시뮬레이터 호스트에서 `python3 -m scripts.run_team_carry --brain-url ... --plan ... --protocol ... --model <ACT 폴더> --actor-python <인터프리터> --scene-source <묶음> --output <새 폴더> --scenes scenes/scenes3_main.json --scene-id <id> --robot-tags --overhead --regrasp-max 1`. 이 방식은 컨테이너 안에서는 127.0.0.1로 바뀐다(2.1 첫 항목).

### 2.2 시작 가드
- `exec-repo/scripts/run_grasp_act_student.py` L994는 시작할 때 `require_gcp(training=False)`를 부르고 `source_sha()`로 커밋되지 않은 변경을 거부한다(직접 확인).
- `exec-repo/scripts/grasp_act_training_guard.py`의 `require_gcp`(학생 경로)는 환경 변수 `UGRP_HOST_CONTRACT`, `UGRP_JOB_RECORD`, `UGRP_GUEST_CONTRACT`가 가리키는 루트 발급 계약 파일과 실시간 GCP 메타데이터를 대조한다. 계약 파일이 없으면 거부한다(직접 확인). 이 파일은 CPU8 VM용 사본이다.
- `require_cpu_dev(training=False)`는 같은 파일에 있지만 학생 실행 경로는 부르지 않는다(직접 확인: 호출 지점은 `train_grasp_act.py` 한 곳뿐).
- 결론: Oracle은 이 검사를 통과할 수 없다. Cloud Run 이미지가 어떻게 넘는지는 VM1 묶음이 필요해서 확인 안 됨. 우회하지 않는다. 소유자(루트 계약 발급자)가 새 경로의 호스트 확인 방식을 정해야 한다.

### 2.3 Oracle 호스트 측정 (직접 확인)

| 항목 | 값 |
|---|---|
| 아키텍처 | aarch64 |
| 코어 | 2 |
| 메모리 | 전체 11 GiB, 가용 3.5 GiB(`free -h`), 3,898,960 kB(`MemAvailable`, 두 번째 확인). 스왑 사용 중(SwapFree 1.9 GB) |
| 부하 | 1분 3.83, 5분 2.73, 15분 1.79 (2코어) |
| 디스크 | 여유 19 GB (91% 사용) |
| MuJoCo | `<home>/ugrp-render-arm-s-20261027/.venv-mujoco`에서 mujoco 3.16.0 임포트됨. cv2 없음 |
| OpenCV | `<home>/ugrp-venv`에서 cv2 5.0.0 임포트됨. mujoco 없음 |
| torch, lerobot | 두 venv 모두 없음. `.venv-sim`(→ `.venv-sim-worker-mac`)에는 websockets만 있음 |
| 장면 XML | `exec-repo/sim/masterpi_scene.xml` 있음(12,532 B). 옛 사본 `exec/sim/`에는 없었다(보고서) |
| ACT 체크포인트 | 로컬에 없음(REPORT-ROOMS3 Continuation 1, 보고서) |

판단: Oracle에서는 임포트 확인, 장면 XML 검사, 가짜 플래너 시험까지만 한다. 3대 MuJoCo 에피소드는 돌리지 않는다. 근거는 측정값이다. 3대 에피소드의 피크 메모리는 2.7–3.2 GB, 평균 코어는 1.0–1.4 (`RESULTS.md`, 보고서)인데, 여기는 가용 3.7 GiB를 다른 작업과 나눠 쓰고 있다. 벽시계는 Cloud Run보다 길 것으로 추정하지만 측정하지 않았다(확인 안 됨).

### 2.4 설치 파일과 Dockerfile
- `20261125-github-upload/repo/requirements-sim.txt`: mujoco==3.12.0, numpy==2.5.2, opencv-python-headless==5.0.0.93. torch는 주석 처리됨("Oracle has the +cpu wheel")(직접 확인).
- `requirements-reference-act.txt`: lerobot(git 커밋 89236ea), torch==2.11.0, torchvision==0.26.0, numpy==2.2.6, opencv-python-headless==4.13.0.92(직접 확인).
- 핀 불일치: rooms3 검사는 MuJoCo 3.16.0을 썼다(보고서). requirements는 3.12.0이다. 조정 안 됨(확인 안 됨).
- 저장소에 없는 것: 장면 묶음(`--scene-source`), ACT 가중치(릴리스 보관, 보고서), rooms3 체크포인트.

## 3. 텍스트 플래너를 연결하는 방법 (질문 3)

### 3.1 두 실행 모델의 차이
- 팀 실행기는 사건 기반이다. 로봇이 집기, 목적지, 문, 보고 지점에 닿으면 `RemoteBrain.decide`를 동기 호출한다(`20261125-github-upload/repo/scripts/run_team_carry.py` L35–69, 최신 사본은 `exec-repo/scripts/run_team_carry.py` L90, urllib, timeout 600 s, 직접 확인). 플래너 목표문에 "로봇은 한 번 운반하고 끝난다"고 적혀 있다(`team/brain_server.py` L14, 직접 확인). 우리 규칙(라운드마다 H=5 행동 목록, 로봇당 상자 2개)과 맞지 않는다.
- rooms3는 단계 동기다. 라운드마다 세 로봇이 요청하고, 모터 단계를 차례로 실행하고, 보드를 다시 재고, 다음 라운드로 간다(`TASK-ROOMS3.md` "Rules to implement", 보고서). 텍스트 실험과 구조가 같아서 이쪽이 맞다.
- 플래너 서버: `claude-work/20261117-leader-study/link/brain_server.py` L370–403에 /tell, /decide, /chance, /poll, /record가 있다(직접 확인). CMAS, DMAS, HMAS2가 있다. OWN은 없다. 가장 가까운 DMAS는 로봇끼리 대화하므로 OWN과 다르다(`REPORT-V10.md`, 보고서). 이 플래너는 스크립트 응답으로만 시험됐다. 물리 실행은 확인 안 됨.

### 3.2 행동 대응 (rooms3 기준)

| 텍스트 행동 (`plan_parse.py` L30–44, `rooms_doors.py` L1–25, 직접 확인) | rooms3에서 할 일 | 차이 |
|---|---|---|
| `move(box, target)`, 자기 방 목표 | 자기 방 표지 목록에 상자 놓기 | 표지 하나가 방 전체 목표 목록이다(`maps.py`, `board.py`). 같은 색 목표가 여럿인 경우 처리 확인 필요 |
| `move(box, door[r,c])`, 이웃 방 쪽 문 자리에 놓기 | 방향에 맞는 자리에 놓고 놓기 | 텍스트: 인접 쌍마다 자리 1개, 용량 N. rooms3: 방향별 자리 2개, 칸당 1개(`steps.py` L28–32). D1 참조 |
| 받는 쪽이 문 자리 상자를 옮기기 | 받는 로봇이 자리에서 집어 자기 방으로 | C2 시드 3 두 번째 라운드에서 한 번 관찰됨(`step-2.json`). 여러 번 확인 안 됨. 자리의 상자는 받는 방 몫으로 기록됨(`board.py` L14–16, L39–41) |
| **자리 상자를 다른 자리로 넘기기(전달)** | rooms3에 없음 | 텍스트는 수령자가 문 자리 상자를 옮길 수 있다(`rooms_doors.py` L11, L16, L96: "collect it ... or forward it onto another door"). rooms3는 자리 상자를 받는 방의 상자로 두고, 옮기려면 두 행동(집기, 다시 놓기)이 필요하다. 행동 수가 달라진다. D1 참조 |
| 문 자리 용량 1 | 단계 경계와 문 이동 직전에 두 번 확인하고 심판이 거부(`steps.py` L88–101) | 텍스트는 `collision_rule`(`rooms_doors.py` L307)과 `execute` 순서 규칙을 쓴다. 동시 도착의 처리가 같은지 확인 필요 |

- 텍스트 플래너 코드(b1h, 직접 확인): 역할 CMAS(`horizon.py` L192, 중앙), OWN(L103, L212), GROUP(L104, 3대에는 적용 안 함), 문 행동(L38, L57, L656). INTENT는 `intent_launch.py`에 있고 가짜 모델로만 시험됐다(`INTENT-REPORT.md`, 보고서). 실제 모델로는 확인 안 됨.
- 호출 수: CMAS는 중앙이 전원 계획을 한 번에 쓰므로 라운드당 1회(추정). OWN은 로봇 수만큼 3회. INTENT는 중앙 1회와 로봇 3회(1+N, 보고서).
- 텍스트 지도 집합: 1×3의 `scaled:far2`는 상자 6개(3대 × 2)이며 행동 최소 24회, 14단계로 모든 시드가 같다. `scaled:2`(상자 6개)는 행동 중앙값 15(10–22), 3상자 `r1`은 중앙값 8(3–12), 3상자 `far1`은 12로 고정이다(`ROOMS-HARD-REPORT.md` 표, 보고서).

### 3.3 어댑터 설계
- 플래너: b1h 코드를 바꾸지 않고 쓴다(`TASK-ROOMS3` R3 "called unchanged"). 단, `TASK-ROOMS3`가 가리키는 `claude-work/20261124-chen2d-snap-v20`과 b1h 복사본을 비교하지 않았다(확인 안 됨).
- 새로 쓸 것:
  - (a) MuJoCo 관측을 텍스트 보드로 바꾸기(rooms3 `board.py` 확장). 보드 형식은 b1h `rooms.py`의 `board_text`를 따른다.
  - (b) 플래너 H=5 목록을 rooms3 단계로 바꾸기(`steps.py`). 자리 전달 행동(3.2)을 추가한다.
  - (c) 행동 실패 주입 훅(D3).
  - (d) 기록: 요청한 것, 실제 한 것, 보드 차이를 단계마다.
- 문 자리 상태의 주인은 실행기(rooms3)다. 플래너는 텍스트 보드로만 본다.
- 지도 변환: `rooms3/maps.py` L14는 레지스트리를 `20261124-chen2d-snap-v20/envs-scaled`로 고정한다(직접 확인). 텍스트 `far1`, `far2`는 `run/ugrp-b1h/envs-rooms/`에 있어서 변환기가 읽지 않는다. `scaled:1`(`r1`)과 `scaled:2`(`r2`)는 둘 다 1x3에 파일 34개(환경 17개)가 있다(직접 확인). `--boxes-per-robot 2`는 `Rules`의 비율로 전달된다. `r2` 레지스트리와 함께 써야 하는지는 확인 안 됨.
- **LLM 경로 (수정):** 플래너는 Cloud Run 이미지 안에서 돌아야 한다. 팀 실행기 이미지는 `brain/`을 넣고 `cr_task.py`가 `brain_server.py`를 127.0.0.1에 띄운다(직접 확인). Oracle에서 Cloud Run으로 `ssh -R`을 걸 수 없으므로 포트 전달 방식은 쓸 수 없다. 필요한 것: (1) NIM 키 또는 Gemini 키의 Secret Manager 항목, (2) 키 파일 마운트 복사 코드(`cr_task.py` L56–61 방식), (3) b1h `brain/llm.py`의 NIM 경로(`integrate.api.nvidia.com`, 모델 표 L236–247)와 Gemini 경로(`generativelanguage.googleapis.com`, L260–261). 현재 Cloud Run 비밀은 OpenRouter 키 두 개뿐이다(RUNBOOK). 비밀 생성과 이미지 빌드는 승인 사항이다.
- 호출 빈도: 텍스트 실험 명령은 `UGRP_NIM_RPM=32`를 썼다(보고서).

## 4. 단계별 계획 (질문 4)

첫 질문: 3대에서 CMAS(팀장), OWN(로봇마다), INTENT를 비교하고, 행동 실패를 한 가지 넣는다. 3대에서는 팀장과 3인 팀이 같으므로 GROUP은 뺀다(메모리 규칙).

### D. 착수 전 결정 (사용자)
- **D1 문 규칙.** 세 가지 차이가 있다.
  1. 자리 구조: 텍스트는 인접 쌍마다 자리 1개(용량 N). rooms3는 방향별 자리 2개. 권장: 텍스트에 맞춰 자리 1개로 줄이기. 기존 텍스트 결과를 그대로 쓴다. 기하와 장면 생성기를 고쳐야 한다.
  2. 전달 행동: 텍스트에는 자리에서 다른 자리로 넘기는 행동이 있다. rooms3에는 없다. 넣으면 행동 수가 줄어든다. 넣지 않으면 행동 수가 늘고 텍스트와 다른 행동 수를 보고하게 된다. 권장: 넣기(실행기 변경 필요).
  3. 동시 도착: 순서 규칙이 같은지 확인 필요(확인 안 됨).
- **D2 상자 수.** 텍스트 방향은 로봇당 2개(`scaled:2`, 사용자 2026-11-25 확정 메모, 2026-11-27 기록). rooms3 기본은 3개다. 권장: 본 실험은 `scaled:2`(6개). 파일럿은 `scaled:1`(3개)로 해도 된다. `far2`는 행동 24회로 비용이 가장 크다(4절 비용표).
- **D3 실패 주입.** 텍스트는 수락된 행동마다 독립으로 확률 p=0.2로 실패시킨다. 추첨은 텍스트 SHA-256을 2^256으로 나눈 값이 p보다 작은지로 한다(`ACTION-FAIL-REPORT.md`, "Execution and records", 보고서). `--fail-robot`은 로봇 몸체를 세우는 다른 조작이다. 권장: 텍스트와 같은 행동 단위 실패. 구현은 새로 필요하다(0.5–1일 추정).
- **D4 모델.** 텍스트 1×3 `far2` CMAS에서 Nano(`nemotron-3-nano-omni-30b-a3b`)는 16판 모두 실패, 성공 0이다(`CLAIMS-CHECK.md` L140, 보고서). Super 120B는 1×3 한 지도에서 CMAS와 OWN이 모두 성공했다(`BOXNET1-REPORT.md` L12, 지도 집합 미기재, 보고서). 모델을 정하기 전에는 MuJoCo 본 실험을 걸지 않는다(T0로 확인).

### D5. 승인 묶음 (한 번에 받기, `feedback-approval-asks`)
1. Cloud Run 잡 생성과 갱신. rooms3 단계 예산 5,400 s, 작업 제한 7,200 s를 `scaled:2`에 맞춰 늘린다(팀 실행기 선례 `TASK_TIMEOUT_S=18000`, `RUNBOOK` §2). 잡 이름 `ugrp-run`은 팀 실행기 검사 때문에 고정이다(`RUNBOOK` §1).
2. 이미지 빌드(Cloud Build, E2_HIGHCPU_8). 플래너 포함.
3. 비밀 생성(NIM 또는 Gemini 키의 Secret Manager 항목).
4. 유료 실행: S3 6회, S5 72회(4절 비용표).
5. D1–D4 결정.

### 단계

| 단계 | 할 일 | 실행 | 비용·시간 (추정) | 통과 기준 |
|---|---|---|---|---|
| S0 | D1–D5 결정 | 없음 | 사용자 결정 | 결정 기록 |
| T0 텍스트 파일럿 | 1×3, 선택한 지도 집합(`scaled:2` 권장), 세 구조 × 지도 12개, 선택한 모델 1개. 가짜 모델로 먼저 돌리고 실제 모델은 작게 | NIM 무료 크레딧 범위(잔액 확인 안 됨) | 시간 수 시간(추정) | 모델이 한 판 이상 푸는지, 세 구조의 결과가 다른지. 둘 다 아니면 MuJoCo 본 실험을 멈춘다 |
| S1 물리 게이트 (**한 차례 완료**) | C2 재실행: 시드 0, 3, 6 (직접 확인) | Cloud Run 3회, 이미 실행됨 | 시뮬 478–599 s, 벽시계 기록 없음 | 시드 3, 6 검사 통과. 시드 0 실패(r3 집기 실패). 세 시드 모두 배달 한 건 이상 기록. **판정: 부분 통과.** 시드 0의 실패 원인(집기)은 실행마다 바뀔 수 있으므로 같은 시드로 한 번 더 돌릴지는 사용자가 정한다 |
| S2 어댑터 (오프라인) | (a)–(d) 구현, 자리 전달 행동 추가. 가짜 모델과 기록된 계획으로 시험 | 없음 | 2–4일 (추정) | rooms3 R3 시험 통과. 실제 모델 호출 0회 |
| S3 파일럿 | 세 구조 × 지도 2개 × 1회, `scaled:1`(3개), 실패 없음 | Cloud Run 6회 | $1.1–1.6, 벽시계 약 1.5시간(병렬) | 세 구조가 끝까지 돌고, 계획 실패와 실행 실패가 따로 기록됨 |
| S4 실패 훅 | D3 훅 구현과 시험 | 없음 | 0.5–1일 (추정) | 가짜 모델로 p=0.2 추첨이 재현됨 |
| S5 본 실험 | 세 구조 × 지도 12개 이상(같은 지도끼리 짝) × 조건 2개(실패 없음, p=0.2). 지도는 `scaled:2` 권장 | Cloud Run 72회 | `scaled:2`: $25–35, 벽시계 8–11시간. `scaled:1`: $13–19, 4–6시간. 동시 18개 가정(RUNBOOK §2 슬롯 공식, 확인 안 됨) | 실패 원인, 호출 수, 토큰, 비용을 함께 보고. 결론은 추론 모델에 한정 |

비용 계산 근거: 동작당 시뮬 150–180 s(C2 직접 계산) × 벽/시뮬 3.2–3.8(C1, 보고서) = 동작당 벽시계 480–680 s. 보관 단가 $0.000048/s를 곱하면 동작당 $0.023–0.033이다. 에피소드당 동작 수는 `scaled:1` 중앙값 8, `scaled:2` 중앙값 15, `far2` 24다. 플래너 호출 지연과 재시도는 빠져 있다(확인 안 됨). 청구서는 확인 안 됨.

- 지도: 12개 이상을 고르는 기준은 아직 정하지 않았다. 등록 지도는 `scaled:2`(`envs-scaled/r2/1x3`, 17 환경)다(직접 확인).
- 유료 실행 합계: S1 3회(이미 실행), S3 6회, S5 72회. 새 유료 실행은 78회다. 실험 규모 기준(시험 포함 120–150회) 안이다.
- 중단 규칙: 같은 원인으로 S1이나 S5가 두 번 막히면 멈추고, 검증된 방법을 찾는다(예: 자리에서 집기가 되는지, 공개 사례 조사). 조사 요약과 출처를 기록한 뒤 진행한다(전역 지침).

## 5. 위험

1. 물리 단계 실행은 3시드 중 2시드만 검사를 통과했다(C2). 집기 실패율은 보고서 기준 19/82(약 23%, 재시도 전)다. 단순 독립 계산으로, 행동 15회짜리 에피소드가 끝까지 성공할 확률은 집기 실패율 23%면 약 0.02, 5%면 약 0.46이다(추정). 그래서 "실패 없음" 조건도 물리 실패 때문에 완료율이 낮을 수 있다. 완료율은 물리 실패가 지배할 가능성이 크다. 구조 차이는 계획 지표(호출 수, 토큰, 계획 실패)로 보는 쪽이 맞다.
2. 문 규칙 불일치(D1). 자리 구조, 전달 행동, 동시 도착을 정하지 않으면 텍스트와 비교할 수 없다.
3. 자리에서 집기(받는 쪽)는 시드 3에서 한 번만 확인됐다. ACT 집기가 자리 위치와 새 카드 무늬에서 학습 분포를 벗어날 수 있다(확인 안 됨).
4. 모델 선택과 구조 차이. Nano는 텍스트 1×3 `far2`에서 0/16이다. 이 상태로 MuJoCo를 돌리면 정보가 없다. 텍스트 1×3에서 세 구조의 차이가 있는지는 보고서에 없다(확인 안 됨: 지도 한 건씩의 성공 기록뿐). T0로 먼저 확인한다.
5. 벽시계와 잡 제한. `scaled:2` 에피소드는 2.0–2.8시간(추정)이고 `far2`는 3.2–4.5시간이다. 현재 잡 제한은 7,200 s다. 팀 실행기에는 학생 코드 자체 상한 14,400 s가 있고 한 번 넘긴 사례가 있다(`RUNBOOK` §6). 6상자 에피소드는 제한을 늘려야 한다.
6. 플래너 위치. 이미지에 플래너가 없다(직접 확인). 키 비밀과 이미지 빌드가 필요하다. 승인 없이는 시작하지 않는다.
7. 시작 가드(2.2). 루트 계약 없이는 Oracle과 새 학생 경로가 막혀 있다. 우회하지 않는다.
8. 잡 이미지 표류: 2026-11-19 `ugrp-run` 잡이 옛 이미지 `lead2-1`을 가리키고 있었다(`20261119-l3-leaderswap/PROGRESS.md`, 보고서). `--image-tag`는 이름표일 뿐이므로 제출 전에 잡의 다이제스트를 확인한다.
9. 비용은 보관된 단가 기준 추정이다. 청구서는 확인 안 됨(`RUNBOOK` §5).
10. 속도 불일치. rooms3 3.2–3.8배, 팀 실행기 9–14배(측정). 원인은 확인 안 됨.
11. 핀 불일치(mujoco 3.12.0과 3.16.0).
12. Oracle 부하. 2코어에서 1분 부하 3.8이다. `EXPERIMENT-RULES.md` 규칙 7(무거운 작업은 하나씩, nice·ionice)을 따른다.
13. 2차 다중 운반의 실물 결과는 찾지 못했다(확인 안 됨).
14. 플래너 복사본 차이(b1h와 `chen2d-snap-v20`)는 비교하지 않았다(확인 안 됨).

## 6. 읽은 것과 하지 않은 것

- 읽은 것(주요, 직접 확인): `20261114-llm-mujoco-link`(MAIN-NOTE, REPORT-ASTRA-15, TASK-ASTRA-15, brain_server.py, brain/); `20261113-solo-hybrid`의 run_team_carry.py(md5와 옵션 비교); `20261125-github-upload/repo`(team/, scenes/, scripts/, requirements); `20261123-phase3`(DECISIONS, TASK-ROOMS3, REPORT-ROOMS3, REPORT-HANDOVER-GATE, REPORT-HANDOVER-CLOUD, TASK-HANDOVER-FIX6, exec-repo/MCARRY.md, exec-repo 가드와 실행기, rooms3 `maps.py`, `board.py`, `steps.py`, cloudrun/runs의 C2 결과 파일); `20261116-cloudrun`(RUNBOOK, RESULTS, image/cr/cr_task.py); `20261117-leader-study/link/brain_server.py`; `20261127-colab`(README-COLAB, ACTION-FAIL-REPORT, INTENT-REPORT, BOXNET1-REPORT, DOOR-ALL-REPORT, ROOMS-HARD-REPORT, CLAIMS-CHECK, b1h rooms.py, rooms_doors.py, plan_parse.py, horizon.py, fail_launch.py, intent_launch.py, brain/llm.py, map_sets.py, register_far.py); 메모리 파일 여러 개.
- 하지 않은 것: 패키지 설치(드라이런 포함), 메타데이터 조회, 클라우드 명령, 모델·API 호출, 시뮬레이션 실행, 코드 수정, `recurrence_guard.py` 실행(`~/.hermes/guards/recurrence/status.json`이 이 호스트에 없어 점검 대상이 없음), Linear 기록.
- 확인 안 됨 목록은 본문 각 항목에 표시했다. 특히 다음이 중요하다. S1 시드 0 실패의 원인 재현, 받는 쪽의 자리 집기 여러 번 확인, 6상자 벽시계, 클라우드 청구 단가, 핀 불일치 해소, 시작 가드를 Cloud Run 이미지가 어떻게 넘는지, 텍스트 지도 집합과 변환기 레지스트리의 연결, b1h와 `chen2d-snap-v20` 플래너 차이, 전달 행동의 행동 수 차이.
