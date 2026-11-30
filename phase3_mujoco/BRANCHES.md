# phase3_mujoco: MuJoCo rooms3 장면과 팀 실행기 사본

3D(MuJoCo) 스레드를 GitHub에서 읽을 수 있도록 올린 사본이다. 새 코드와 새 실행 결과는 없다. 이 사본에서 시험이나 시뮬레이션은 실행하지 않았다(확인 안 됨).

## 위치

- 저장소: https://github.com/cmkang131/UGRP-Multi-Robot-Collaboration-Project
- 브랜치: `phase3/mujoco-rooms3-20261130` (기준 `main` 240faec)
- 초안 PR로만 올렸다. `main`에 병합하지 않았다.
- 받기: `git clone --depth 1 --branch phase3/mujoco-rooms3-20261130 https://github.com/cmkang131/UGRP-Multi-Robot-Collaboration-Project.git`

## 구성과 원본 커밋

| 경로 | 내용 | 원본 |
|---|---|---|
| `phase3_mujoco/exec-repo/` | 팀 실행기 사본(2~3대 운반). 핵심 파일은 `scripts/run_team_carry.py`다. `RemoteBrain`(플래너 동기 호출), `--fail-robot`·`--fail-at-s` 실패 주입을 담고 있다. 나머지는 `harness/`, `sim/`, `configs/`, `maps/`, `tests/`, `third_party/` | 실행기 로컬 저장소의 커밋 `ba0eb35`(로컬 브랜치 `phase3/handover-cloud`, GitHub에는 없음). `git archive`로 추출 |
| `phase3_mujoco/rooms3/` | 방 3개 일렬 장면. 문 2개(폭 1.10 m), 방마다 로봇 1대, 상자 기본 3개 또는 로봇당 2개. `motors.py`, `board.py`, `steps.py`, `checks.py`, `camera_rig.py`, `tests/`, `scenes/seed-{0,3,6}/`(scene.xml, assets, map) | 커밋 없음. 2026-11-25 작업 폴더 상태를 그대로 복사 |
| `phase3_mujoco/rooms3/verification/` | 요약 파일만: `*-tests.txt`, `c1-comparison.json`, `SHA256SUMS`, `C1-SHA256SUMS`, `C2-SHA256SUMS` | 같은 작업 폴더 |
| `phase3_mujoco/rooms3/results/rooms3-c2/seed-{0,3,6}/check.json` | 2026-11-25 rooms3 단계 재실행(클라우드 코호트 `rooms3-c2-hBrZbgx2`)의 검사 결과 3개 | 실행 결과 폴더에서 `check.json`만 |
| `phase3_mujoco/reports/` | `REPORT-ROOMS3.md`, `TASK-ROOMS3.md` | 작업 폴더 `20261123-phase3/` |
| `phase3_mujoco/MUJOCO-PLAN.md` | 3D 이식 계획(2026-11-30 조사) | 작업 폴더 `20261127-colab/` |

`check.json`에 적힌 값: 시드 0 `status=failed`, 시드 3 `passed`, 시드 6 `passed`. 세 시드 모두 `calibration_status=STRUCTURAL_ONLY_DYNAMICS_UNCALIBRATED`(동역학 미보정), `station_tilt=ignore`, MuJoCo 3.16.0이다. 시뮬 시간은 532.6 / 599.0 / 478.2 s다.

## 두 실행기의 차이

- 팀 실행기(`exec-repo`)는 사건 기반이다. 로봇이 집기·목적지·문 지점에 닿을 때마다 플래너를 동기 호출한다.
- rooms3는 단계 동기다. 라운드마다 세 로봇이 요청하고, 동작을 차례로 실행하고, 보드를 다시 재고, 다음 라운드로 간다. 텍스트 실험과 구조가 같다(계획 문서 3.1).
- 팀 실행기는 플래너(LLM 서버)가 필요하다. 이미지 안에서 `brain_server.py`를 띄운다. rooms3의 C2 실행에는 플래너가 없었다(계획 문서 2.1, R3 미착수). 이 사본에는 플래너가 없다.

## 이전 실행 방법(계획 문서 기준, 이 사본에서 재확인하지 않음)

- 팀 실행기: Cloud Run 잡 `ugrp-run`, 프로젝트 `<project-id-N>`, 지역 us-central1·us-east1·us-west1, 작업당 2 vCPU·5 GiB. 이미지는 `20261116-cloudrun/image/Dockerfile.base`와 `Dockerfile.code`로 빌드한다(계획 문서가 인용한 RUNBOOK §1). 컨테이너 안에서 플래너(`brain_server.py`)를 127.0.0.1에 띄운다. 두 Dockerfile과 RUNBOOK은 이 사본에 없다.
- rooms3: `20261123-phase3/cloudrun/handover/Dockerfile`, 작업당 2 vCPU·6 GiB(계획 문서). 이 Dockerfile은 이 사본에 없다. 같은 역할의 파일이 PR #731 브랜치 `phase3/boxnet-limits-20261125`의 `phase3_boxnet/handover/cloudrun/handover/Dockerfile`에 있다. 다만 SHA-256이 다르므로 같은 파일이라고 보지 않는다(공개용 치환 또는 이후 수정으로 추정, 확인 안 됨).
- C2 재실행(계획 문서): Cloud Build 성공, 잡 `ugrp-handover-gate` 배포, 실행 `ugrp-handover-gate-6h2lj`, 이미지 다이제스트 `sha256:4db994da…`(전체 값은 계획 문서 참조). 시드 3·6 통과, 시드 0 실패.
- 팀 실행 명령은 계획 문서 2.1에 있다. 이 명령은 `scenes/scenes3_main.json`과 `--scene-source` 묶음을 요구하는데, 둘 다 이 사본에 없다.

## 실행에 필요하지만 이 사본에 없는 것

- ACT 체크포인트. 팀 실행기는 `--model`(ACT 폴더)로 받는다. rooms3 검사는 환경 변수 `HANDOVER_ACT_MODEL`(기본값 `handover/runtime/act`, `rooms3/check_step.py`)로 받는다. 계획 문서에 따르면 로컬에 없다. 이 사본의 `exec-repo/configs/model_artifacts.json`에는 항목 13개가 있다. 각 항목에 해시 필드가 있고, 12개에 GitHub Release 자산 URL이 있다(예: `act-pair-carry-seed18-20260918`, `grasp-act-solo-main-f609979c`). 두 실행이 어느 체크포인트를 썼는지는 확인 안 됨. 자산의 존재와 해시도 이 사본에서 확인하지 않았다(확인 안 됨).
- 장면 묶음(`--scene-source`)과 `scenes/scenes3_main.json`.
- 텍스트 플래너 `brain_server.py`(다른 작업 폴더의 파일)와 LLM 키. 키는 Secret Manager에 있고 저장소에 넣지 않는다.
- 시작 가드 계약 파일: `UGRP_HOST_CONTRACT`, `UGRP_JOB_RECORD`, `UGRP_GUEST_CONTRACT`가 가리키는 루트 발급 파일(계획 문서 2.2).
- Cloud Run 이미지 빌드 파일과 잡 템플릿(위의 Dockerfile 세 개, `job.yaml.in` 등).
- 버전 불일치: rooms3 검사는 MuJoCo 3.16.0으로 했다. 저장소 루트(main)의 `requirements-sim.txt`는 `mujoco==3.12.0`이다. 조정하지 않았다.

## 올리지 않은 것

- `exec-repo`: 추적되던 `__pycache__/*.pyc` 4개와 `__pycache__` 디렉터리 3개, 실험·교정 기록 JSONL 5개(`OPT-LOCAL-GL.jsonl`, `calibration/masterpi/{chassis,hand_eye,servo,task}_trials.jsonl`), `.git` 이력.
- `rooms3`: `verification/`의 실행 폴더 7개(`c1-camera`, `c1-local-archive`, `c1-local-step-archive`, `c1-step`, `native-final`, `native-seed-0`, `native-yczLA7`, 파일 75개)와 로그 3개(`c1-local-archive.log`, `c1-local-step-archive.log`, `native-main.log`). `TASK-ROOMS3-DRAFT.md`(초안).
- `cloudrun/runs/`의 나머지: 다른 코호트(`rooms3-c1-2j5AueoF`, `handover-*`, `p3v8-*`), `cloud-meta.json`, `step-*.json`. `check.json`만 남겼다.
- 다른 보고서(`REPORT-HANDOVER-*`, `REPORT-PROBE3D.md`, `REPORT-V8`~`V11` 등)와 TASK 파일. rooms3와 3D 계획에 직접 관련된 두 개만 남겼다.
- 체크포인트·가중치·영상·프레임·로그·가상환경·컨테이너 이미지. 5 MB를 넘는 파일은 없다. 가장 큰 파일은 `sim/assets/floor_light_textured_v1/floor.png`(4.4 MB)다.
- 중복 메쉬는 그대로 두었다. `rooms3/scenes/*/assets/fuji_roller.stl`은 `exec-repo/sim/assets/masterpi_drive_friction_v2/fuji_roller.stl`과 크기가 같다.

## 공개용 치환

- 서버 절대 경로: 작업 루트 `<work>`, 프로젝트 루트 `<project-root>`, 홈 `<home>`. 셸 스크립트는 `$HOME`, systemd 유닛은 `%h`를 쓴다(셸과 유닛 안에서 `<...>`가 리다이렉션이 되지 않도록).
- 클라우드와 계정: GCP 프로젝트 ID `<project-id-N>`(같은 번호는 같은 프로젝트), 버킷 `gs://<bucket>`, 서비스 계정 `<service-account>`, 아카이브 사용자 `<archive-user>`, 로봇 장치 사용자 `<robot-user>`, 로봇 호스트명 `<robot-host>.local`, 사용자 이름 `<user>`, 개인 계정 `<account-1>`·`<account-2>`·`<account-3>`·`<account-5>`, 다른 GitHub 계정 `<github-account>`, 호스트 IP `<host>`.
- 운영 기록의 UUID(노션 페이지, 세션 ID 등)와 실행 식별자는 `<record-id>`. Azure 구독·역할·VM ID는 `<azure-id>`.
- 치환 후에도 남긴 예외는 다음과 같다. 이 저장소의 GitHub 이름 `cmkang131`과 저장소 URL·릴리스 URL(모델 자산 URL 포함), 제3자 패키지(`third_party/`)의 메인테이너 연락처와 라이선스 표기, 루프백 주소, 패키지 버전 문자열, 형태 검사의 허위 양성(파이썬 식, 폰트 파일명, C++ 헤더 가드 등). 검토 목록은 값의 해시만 담고 저장소에는 넣지 않았다.
- 치환된 경로와 계정은 실행 전에 환경 변수나 로컬 값으로 채워야 한다. 이 사본은 그대로 실행되지 않는다.
- 원본과 바이트가 다르다. 치환한 파일이 있고 일부 파일을 뺐다. 원본 해시에 고정한 시험과 `SHA256SUMS`는 맞지 않을 수 있다(확인 안 됨).

## 이 사본에서 확인한 것

- 이 폴더의 파일 3,223개(`exec-repo` 3,144, `rooms3` 75, `reports` 2, 계획 1, 이 파일 BRANCHES.md 1), 합계 약 36 MB.
- 구문 분석 모두 성공: Python 1,875개, JSON 404개, XML 8개, 셸 10개, YAML 3개.
- 장면 로드(읽기 전용, 시뮬레이션 안 함): MuJoCo 3.16.0으로 `rooms3/scenes/seed-{0,3,6}/scene.xml` 3개 모두 로드했다. scene.xml 3개는 원본과 바이트가 같다.
- 비밀 검사: 키 접두사, 비밀키 블록, 키 대입, Bearer 등은 미해결 0건. 긴 16진수와 Base64 후보는 형태별로 분류했고, 잔여 항목은 손으로 확인했다.
- 확인 안 됨: rooms3 단위 시험, 팀 실행기 시험, 시뮬레이션, 클라우드 실행, 치환 후 실행 가능 여부.
