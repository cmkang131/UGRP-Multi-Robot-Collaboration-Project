# 9대 실행 시간과 동등성 판정

기준일 2026-11-18. 기준 소스는 `phase2/exec-opt`의 `043709b`다. 대상은 같은 정답 계획, ACT 체크포인트, 초기 배치로 실행하는 540 시뮬초다. 시작부터 종료까지 3,600 벽초, 즉 평균 **6.67 벽초/시뮬초**가 목표다. 아래 판정선은 구현과 실험 전에 정했다.

## 채택 기준

| 검사항목 | 분모와 판정선 |
|---|---|
| 정확한 실행 | 같은 머신·드라이버·조건의 원본 두 번부터 대조한다. 9대 모두 매 제어 틱의 `commands.jsonl` 및 `student-inputs.jsonl`(RGB 이력 해시 포함)이 바이트 단위로 일치해야 한다. RGB 컬링 검증은 같은 상태의 원본/컬링 픽셀, 천장 타일 검증은 전체/선택 타일에서 검출된 로봇 ID와 실수 자세를 비교한다. 실행 경로, SHA, 벽시간이 들어간 메타데이터는 별도로 보존한다. |
| 집기·들기·낙하 | 고정 상자·체크포인트에 대해 독립적으로 생성한 시작 자세 256개를 사전 고정하고, 각 자세를 양쪽에 똑같이 준다. 실제 ACT·물리 평가기의 집기, 안정 들기, 낙하 각각의 로봇 시도당 비율과 짝지은 차이(변경−원본)를 낸다. 양·음 불일치 각각에 이항 정확구간(각 97.5%, Bonferroni)을 구해 차이의 보수적 95% 구간을 만든다. 세 지표 각각 0을 포함하고 전체가 ±2%p 안이어야 한다. 256쌍 전부 일치해도 구간은 약 ±1.70%p다. 같은 자세의 결정론적 재실행을 독립 표본으로 세지 않는다. 1차 약 3%는 **복구되지 않은 실패/로봇**이므로 여기의 1회 집기당 실패율과 분모가 다르다. |
| 시간 분포 | 3대·9대 각각 이동(선택 후 접근), 문 통과(운반 시작에서 통과까지), 집기(ACT 동작), 놓기(놓기 재생) 시간을 로봇별 시뮬초로 비교한다. 단계 참여·완료 여부가 같아야 하며 중앙값과 90백분위 차이는 각각 원본의 5%, 10% 이하로 한다. 틱 해상도 0.1초를 양쪽 허용치의 하한으로 사용한다. 정답 계획 장면별 종료 시각 차이는 ≤3 시뮬초. 짧은 측정의 cap 종료는 완료 표본에서 제외한다. |
| 관측·선택지 | 실제 고정 플래너 호출을 로봇·결정 종류·그 안의 순번으로 짝짓는다. 선택지 순서·키, 보인 상자 라벨/색/방향 관계, 표식 번호를 비교한다. 결정 누락·추가도 불일치로 세어 각 장면에서 ≤1%. 표본 수와 최초 불일치를 같이 낸다. 같은 틱의 RGB 해시와 발행 명령의 일치율도 별도 보고한다. |
| 정답 계획 | `P2_N03_S01`, `P2_N09_S01` 각각 시간 상한 전 정상 종료, 양쪽의 상자별 배달 구역·정오, 주문별 충족 수, 실제 배달 순서와 선후 규칙의 충족 여부가 같아야 한다. 원본이 실패하면 동등했는지와 과제 성공 여부를 따로 기록한다. 단기 실행에서는 이 항목을 판정할 수 없다. |

실행 오류·빈 모집단·누락 로그는 통과로 세지 않는다. ACT가 전혀 등장하지 않는 속도 구간으로 집기 동등성을 판정할 수 없다. 차이가 발견된 조합은 독립 스위치별 한 쌍으로 축소해 원인을 찾는다. 한 후보를 채택하려면 실제로 빨라지고 해당 기준을 모두 만족해야 한다.

## 비용 근거와 후보

VM2는 4 vCPU(물리 2코어+HT)다. 7.30–25.10 시뮬초의 독점 실행에서 3대 원본 11.37, 9대 원본 **45.073**, 9대 컬링+RGB 파일 쓰기 생략 **33.623** 벽초/시뮬초였다. 9대 원본의 640×480 렌더 21.204, 천장 1280×960 렌더 5.416, C 물리 13.635, 물리 주변 Python 1.753이다. C 물리 안에서 POS_PROJECT 약 39%, 충돌 약 24%, 제약 풀이 약 25%다. 세 구간 모두 ACT 추론은 0회다. 현재 브랜치에서 새로 잰 수치와 구분한다. [원 실행 조건](../../20261117-phase2-gate/speed/COMMANDS.txt) · [9대 원본](../../20261117-phase2-gate/speed/data/breakdown-t9a.txt) · [9대 컬링](../../20261117-phase2-gate/speed/data/breakdown-t9f.txt) · [3대 원본](../../20261117-phase2-gate/speed/data/breakdown-t3s.txt) · [미시 측정](../../20261117-phase2-gate/speed/data/bench-outputs.txt) · [물리 검토](../../20261117-phase2-gate/review-astra/REVIEW-ASTRA62-PHYS.md)

아래 절감량의 단위는 벽초/시뮬초다. 별도 표시가 없으면 컬링 뒤 정상 구간을 기준으로 한 비용 상한 또는 조건부 산술이다. 같은 렌더나 물리 비용을 두 번 더할 수 없다.

| 후보 | 예상 절감 | 동일성 / 확인 방법 | 난이도·판단 |
|---|---:|---|---|
| 기존 `--render-cull` | 원본 대비 약 11.45(쓰기 생략 포함). 쓰기는 약 0.015 | 바이트 동일 후보. 무작위 비교 780장 차이 0, 실제 9대는 `--render-cull-verify`와 두 JSONL 대조 | 낮음, 재사용 |
| 로봇 프레임 주기 조절, 기존 `--render-on-demand` | 컬링 후 렌더 11.10 × 생략률. 절반이면 약 5.55, 2/3면 약 7.40 | 행동 변경. 기존 스위치도 이력·태그가 달라진다. 새 주기와 기존 대기 전용을 나눠 ACT 이력·결정·배달 대조 | 낮음, 독립 후보 |
| dt 0.25→0.5 또는 1 ms | 단독 0.5 ms는 정지 장면 C 물리 13.27→6.94, 약 6.33. 1 ms는 스텝 수 1/4이고 이동 중 비용·안정성 확인 안 됨 | 행동 변경. 0.1초 제어 주기 유지. 집기·미끄럼·타이밍·배달 대조 | 낮음, 단계적으로 시험 |
| noslip 10→3/0 | 정지 단독 10→0은 13.27→6.66, 약 6.61. dt와 곱으로 추정 | 행동 변경. 손가락 접촉·들기 후 낙하를 실제 ACT로 측정. 고정 파지에서 큰 미끄럼이 보고된 과거 프로필도 있음 | 낮음, 원본 10을 유지한 대조 우선 |
| 빈 천장 타일만 독립 생략 | 4.384 × 빈 타일 비율. 절반이면 약 2.19 | 컨트롤러 출력의 바이트 동일 후보. 겹치는 타일 중 카드가 보일 수 있는 타일 **전부** 유지. reader가 가장 큰 태그를 고르므로 단순 격자 절반 삭제는 검출·자세가 바뀜. 전체 검출과 동시 대조 | 낮음, 기존 기하 선택기 재사용 |
| 천장 주기 5→10틱 | 원래 8타일이면 약 2.19, 빈 타일 제거 후 남은 비용의 약 절반. 검출도 감소 | 행동 변경. 대기·문 점유와 누락률, 오래된 자세로 인한 항법 전환을 비교 | 낮음 |
| 오프스크린 MSAA, 기본 도형 테셀레이션 축소(해상도 보존) | 확인 안 됨. 두 렌더 비용 합 15.48의 10–30%를 줄인다는 가정이면 1.55–4.64 | 픽셀·행동 변경. 경계·원거리 태그, ACT·배달 대조 | 낮음. 픽셀 수만 줄인 미시 시험보다 장면 기하 비용도 겨냥 |
| OSMesa llvmpipe 스레드 1/2/4, surfaceless EGL 소프트웨어 | 이득 확인 안 됨. 10% 빨라지면 두 렌더 합 약 1.4 절감. OSMesa CPU/벽 비는 컬링 뒤 2.35(로봇), 2.61(천장) | 같은 Mesa에서 스레드만 변경은 바이트 동일 후보. EGL은 수치·픽셀 미세 차이 가능. 실제 GL_RENDERER와 RGB 해시, 단독 실행 시간 비교 | 낮음, 환경 스위치로 비교 |
| 로봇별 렌더 스레드/프로세스 | 2배면 로봇 렌더에서 최대 5.55, 현 VM의 남는 코어로 얻을 이득 확인 안 됨 | 바이트 동일 후보. 틱별 상태 스냅샷, 컨텍스트 소유권, 컬링 시 공유 `geom_group` 변경과 결정 순서 보장 필요. 동일성·RSS·CPU 비교 | 높음. 9개 컨텍스트와 llvmpipe 스레드의 경합 고려 |
| 렌더 컨텍스트 재사용·업로드 최소화 | 로봇 렌더러·공유 천장 렌더러 이미 재사용. 컬링 후 두 `update_scene` 합 약 0.056. 텍스처 재업로드 시간은 확인 안 됨 | 바이트 동일 후보. 컨텍스트 생성·업로드 횟수와 RGB 확인 | 낮음~중간. 매 틱 컨텍스트 재생성 가정은 근거 없음 |
| 해상도 절반 | 9대 정지 미시 벤치 640→320 로봇 170.5→160.5 ms, 1280→640 천장 220.1→177.8 ms. 원 호출 수에 적용하면 약 0.90+0.68 | 행동 변경. 보정행렬·리맵·ACT 입력 크기와 태그 검출 임계값을 함께 확인 | 중간, 우선순위 낮음 |
| 솔버 반복·허용오차 | 정지 상태 80→30은 약 0.02. 허용오차 완화의 이득 확인 안 됨 | 수치 미세 차이에서 행동 변경까지 가능. 실제 반복수·잔차, 파지 분포 확인 | 낮음 |
| 정적 물체·잠든 섬 | 고정 벽·바닥에는 적분 자유도가 없다. 정지 모델 sleep 실험 13.27→13.02, 약 0.25. 실제 수면 대상과 이동 중 비용 확인 안 됨 | 행동 변경. 잠든 섬의 접촉 읽기와 명령에 따른 기상 검증. 기존 `freeze_v1`에는 별도 wake 처리 | 중간. 정적/동적 접촉 일괄 제거 부적절 |
| 충돌 제외·비트 마스크·명시적 pair | 충돌 비용 상한 약 3.2. 실제 후보쌍·명시 pair가 줄어드는 수는 확인 안 됨 | 도달 불가능성이 증명된 쌍만 동일 후보. 멀리 있는 로봇도 나중에 문에서 만나며 손가락–상자 명시 pair를 보존해야 함. 접촉 geom ID·순서·힘·궤적 비교 | 높음 |
| island 풀이·MuJoCo 스레드풀 | 버전별 플래그/기본값과 이득 확인 안 됨. 제약 해결 25%만 2배면 약 1.7. 투영 비용도 변할 수 있음 | 수치 미세 차이 후보. 분리·접촉·합쳐지는 장면에서 섬 수, 궤적 및 ACT 비교 | 중간~높음. 실제 바인딩에서 플래그 확인 |
| 매 서브스텝 동일 바퀴 명령 재설정 생략 | 포트 루프 상한 1.15. 서보 보간, 시각, 물리 스텝을 유지하며 약 0.3–1.0 예상 | 바이트 동일 후보. 만료 경계·정지·부호 있는 0·다른 로봇 명령과 전체 로그 비교 | 낮음 |
| ACT 9개 워커 IPC, JPEG 쓰기 | 측정 구간 추론 대기 0, 파일 쓰기 원본 0.018. ACT 구간 이득 확인 안 됨 | 바이트 동일 후보. 실제 추론 횟수와 응답 대기, 입력 해시 비교. 캐시로 다른 이력·로봇 응답을 공유할 수 없음 | 중간. 현재 단기 병목에 기여 작음 |

**결과 동일 후보만** 적용한 단기 예상은 약 **29–33.6 s/s**(540초 환산 4.35–5.04시간)다. 33.6은 과거 측정, 29는 천장 빈 타일 약 절반·포트 약 0.8·Mesa 약 1.6 절감을 가정한 값이다. 현재 물리 C만 약 13.34라서 렌더 개선만으로 1시간은 불가능하다.

**의미 없는 차이 후보까지** 채택할 수 있다고 가정하면, 보통 조합(dt 0.5 ms, noslip 0, 렌더 횟수 절반 등)은 약 **13–19 s/s**(1.95–2.85시간)로 추산한다. 컬링 33.62에서 C 물리 13.34를 약 3.4로, 로봇 렌더 11.10을 5.55로, 천장 4.38을 1.10으로 두고 나머지 4.80을 그대로 두면 **14.85 s/s**다. 공격적인 예에서 C 물리 1.7, 로봇 2.2, 천장 0.6, 나머지 3.0만 남아도 **7.5 s/s**(67.5분)다. 이 경우에도 6.67을 넘는다. 초기화·후반 ACT까지 포함한 1시간과 모든 후보의 행동 동등성은 **확인 안 됨**이다.

## 구현과 로컬 검증

모든 새 실행 옵션의 기본값은 꺼짐이다. 팀과 단독 ACT 실행 모두 동일한 옵션을 받아 실제 frozen 장면의 MJCF에 적용하고, 빌드한 로봇의 `summary.json`에 요청값과 컴파일된 값을 기록한다. 정확도 실험에서 사용한 설정은 `receipt.json`과 로봇별 출력으로 추적할 수 있다.

| 스위치 | 실제 실행 동작 |
|---|---|
| `--wheel-deadlines` | 모든 서브스텝의 포트 tick·서보 보간·물리를 수행한다. 각 바퀴의 실제 기한을 넘기거나 포트의 stop/hold가 명령을 덮었을 때 바퀴 값을 다시 쓴다. |
| `--overhead-empty-tiles`, `--verify-overhead-tiles` | 장면의 실제 카드 geom 중심·반지름과 해당 틱의 카메라 시야 절두체로 빈 타일을 고른다. 카드가 기울거나 타일 경계에 걸쳐도 보일 수 있는 모든 타일을 원래 순서로 검출기에 준다. 반사·그림자 등 지원 밖 모델은 모든 타일을 사용한다. 검증 모드는 모든 타일을 촬영해 두 검출 결과의 딕셔너리를 대조한다. 누락 또는 오검출로 한 자세라도 달라지면 실행이 실패한다. |
| `--physics-dt-ms`, `--noslip-iterations`, `--solver-iterations`, `--solver-tolerance` | 같은 100 ms 제어 틱 안에서 선택한 물리 옵션을 사용한다. 0.25/0.5/1 ms는 틱당 400/200/100스텝에 해당한다. |
| `--physics-until-act` | 추가로 구현한 후보. 원 설정으로 모델을 만든 후 요청한 물리값으로 접근하고, **팀에서 첫 ACT 명령을 계산할 때 한 번** 원래 값을 복원한다. 이른 접근 궤적까지 달라질 수 있다. 절감은 첫 ACT 전 시간 비중 × 해당 물리 절감량이며, 540초 실행의 비중은 확인 안 됨이다. 설정을 복원한 월드 시각이 기록된다. |
| `--robot-render-every N`, `--overhead-every N` | 로봇 첫 프레임은 항상 찍고 이후 N틱마다 찍는다. `--render-on-demand`를 같이 켜면 그중 기존 대기 규칙에 해당하는 틱도 건너뛴다. 생략한 틱의 ACT 이력에는 직전 JPEG가 들어가며 태그 검출은 생략된다. 천장 자세 최초 확보 전에는 매 틱 시도한다. 이후 천장 주기만 변경한다. 두 카메라 해상도는 640×480, 1280×960이다. |
| `--render-offsamples`, `--render-segments` | 오프스크린 MSAA 샘플 수 또는 기본 도형의 slices·stacks를 변경한다. 새로운 RGB 경계와 표식 읽기를 동등성 실험에 포함한다. |
| `--decision-audit`, 단독 ACT의 `--audit-grasp-start` | 전자는 실제 `tell/decide` 경계에서 자기 상자와 선택지를 기록하고, 물리 월드에서 별도로 배달을 채점한다. 후자는 첫 ACT 명령을 계산한 뒤, 적용 전 차체·양쪽 손가락·상자의 자세를 평가용으로 남긴다. |

로컬 aarch64에서 과거 타임라인을 새 비교기로 재계산한 결과는 9대 원본 45.0734, 컬링 33.6225, 3대 원본 11.3684 s/s였다. 과거 해시 발췌는 9대 실행의 r1–r3만 싣고 있어 새 비교기는 9대 각각의 두 파일을 읽는다. [원 타임라인](../../20261117-phase2-gate/speed/data/t9a/timeline.jsonl) · [해시 발췌](../../20261117-phase2-gate/speed/data/commands-sha256.txt)

실제 `CameraRobotPort`와 시험용 시계·구동부를 조합한 0.1초 시험에서 명령을 받는 포트 2개와 대기 포트 1개를 움직였다. 바퀴 쓰기는 **802→11회**였다. 400개 서브스텝에서 세 포트의 바퀴·서보 상태를 직렬화한 SHA-256은 양쪽 모두 `3396c2cf12b6054003bd6e85167894d8aba0037af5af4410f6c6304a2949178e`였다. 물체 접촉은 이 시험의 측정 대상 밖이다.

로컬 소프트웨어 GL에서 고정된 삼각형 4,096개를 640×480으로 실제 그려 매번 RGB를 읽었다. 표 안의 두 수는 정순·역순에 얻은 31프레임 중앙값(ms)이다. OSMesa는 Mesa 25.1.7, EGL은 Mesa 25.2.8이며 둘 다 LLVM 20.1.2 llvmpipe였다. 측정한 372장 모두 RGB SHA-256이 `859294d6775855f9e9765599929fa17a29a32ad0faefdce182f695a2b42bf439`였다. VM의 CPU·Mesa와 MuJoCo 장면에서 얻을 값은 확인 안 됨이다. [원시 측정값](OPT-LOCAL-GL.jsonl) · [재현 프로그램](scripts/bench_exec_gl.py)

| 백엔드 | 1스레드 | 2스레드 | 4스레드 |
|---|---:|---:|---:|
| OSMesa | 23.141 / 21.876 | 15.718 / 15.176 | 14.075 / 21.028 |
| EGL 소프트웨어 | 25.429 / 22.837 | 18.829 / 17.511 | 18.261 / 16.452 |

로컬 단위 시험은 시작 커밋 142개 중 131개 통과·11개 건너뜀, 구현 후 **164개 중 151개 통과·13개 건너뜀**, 양쪽 종료 코드 0이었다. OpenCV를 요구하는 기존 시험 11개와 MuJoCo를 요구하는 새 시험 2개가 해당한다. Python 3.12에서 워크트리 안에 설치 경로를 둔 `pip --user`는 패키지 인덱스 DNS 조회에 실패했다. 이 서버의 3대·9대 물리, ACT 성공률, 배달 결과, VM 실측 속도는 **확인 안 됨**이다. 아래 VM 단위 시험에는 실제 작은 접촉 장면의 qpos·qvel·warmstart 바이트 대조와 실제 렌더 픽셀 대조가 포함된다. [실행 경로 시험](tests/test_exec_opt.py) · [비교·평가 시험](tests/test_exec_opt_artifacts.py)

## VM 측정 명령

메인이 VM2에서 이 브랜치를 받은 checkout 루트의 **같은 Bash 셸**에서 실행하는 명령이다. `bench_exec_opt.py`는 기존 `~/hybrid/speed/dev_run13_speed.py`의 개발용 호스트 영수증·타이머를 재사용하고 checkout의 실제 HEAD를 넘긴다. `run_speed2.sh`의 고정 SHA와 기존 출력 삭제를 피하도록 매 측정마다 새 디렉터리를 만든다. 정답 계획과 로컬 CPU ACT 워커만 호출한다. 수치 설정을 하나씩 바꾸며 VM은 한 번에 한 실행에만 사용한다.

```bash
set -euo pipefail
TREE=$(git rev-parse --show-toplevel)
cd "$TREE"
export EXEC_OPT_TREE="$TREE" EXEC_OPT_HYBRID="$HOME/hybrid"
export EXEC_OPT_PYTHON="$HOME/ugrp-cpu/bin/python"
PY="$EXEC_OPT_PYTHON"
export PYTHONPATH="$TREE:$EXEC_OPT_HYBRID/graw/pyvendor"
export MUJOCO_GL=osmesa PYOPENGL_PLATFORM=osmesa HF_HUB_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1
unset LP_NUM_THREADS GALLIUM_DRIVER EXEC_OPT_WRAPPER
OUT=$(mktemp -d "$EXEC_OPT_HYBRID/speed/exec-opt-XXXXXXXX")
B=("$PY" -B "$TREE/scripts/bench_exec_opt.py")
C=("$PY" -B "$TREE/scripts/compare_exec_opt.py")
EXACT=(--render-cull --wheel-deadlines --overhead-empty-tiles)
"$PY" -B -m unittest discover -s tests -v
"$PY" -B -c 'import mujoco,cv2; print(mujoco.__version__, cv2.__version__); print([x for x in dir(mujoco.mjtEnableBit) + dir(mujoco.mjtDisableBit) if "ISLAND" in x or "SLEEP" in x]); print([x for x in dir(mujoco) if "threadpool" in x.lower()])'
```

**9대 단기 속도와 바이트 동일성.** `P2_N09_S01`을 각 30 시뮬초 실행한다. 아래의 첫 세 실행은 원본 자연 변동과 정확 후보를 대조한다. 네 번째 실행은 실제 픽셀 및 천장 검출을 이중 계산한다. 속도에는 앞의 세 실행을 쓴다. `streams`는 r1–r9 각각에서 두 JSONL의 모든 줄·마지막 줄바꿈·누락을 대조하고, 첫 불일치 줄과 시간 필드를 제외한 동작 또는 RGB 이력 해시 차이도 낸다.

```bash
"${B[@]}" team "$OUT/off-a" N09 30
"${B[@]}" team "$OUT/exact" N09 30 "${EXACT[@]}"
"${B[@]}" team "$OUT/off-b" N09 30
"${C[@]}" streams "$OUT/off-a" "$OUT/off-b" --robots 9 --exact
"${C[@]}" streams "$OUT/off-a" "$OUT/exact" --robots 9 --exact
"${C[@]}" speed "$OUT/off-a" "$OUT/exact" --robots 9 --from-s 7.3 --to-s 25.1
"${B[@]}" team "$OUT/verify" N09 30 --render-cull-verify --verify-overhead-tiles --wheel-deadlines
"${C[@]}" streams "$OUT/off-a" "$OUT/verify" --robots 9 --exact
"$PY" -B - "$OUT/verify/run" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
c = json.loads((p/'render-cull.json').read_text())
tiles = [v['ceiling_tiles'] for f in p.glob('out-*/summary.json')
         if 'ceiling_tiles' in (v := json.loads(f.read_text()))]
print(c['verify_compared'], c['verify_mismatched'], tiles)
assert c['verify_compared'] > 0 and c['verify_mismatched'] == c['verify_skipped_shape'] == 0
assert tiles and max(t['omitted'] for t in tiles) > 0 and all(t['checks'] > 0 and t['mismatches'] == 0 for t in tiles)
PY
```

시작 커밋 자체와 새 코드의 기본 실행을 대조할 때는 VM 측정 출력 안에 읽기용 참조 checkout을 만든다. 이 명령은 `off-a`와 같은 소스 독립 입력, 스위치, 호스트를 사용한다.

```bash
git worktree add --detach "$OUT/ref-043709b" 043709b
EXEC_OPT_TREE="$OUT/ref-043709b" "${B[@]}" team "$OUT/start-commit" N09 30
"${C[@]}" streams "$OUT/start-commit" "$OUT/off-a" --robots 9 --exact
```

**렌더러와 물리 단독 효과.** GL 진단은 그래픽 경로와 해시를 먼저 확인한다. MuJoCo EGL 컨텍스트 생성 실패 시 해당 로그와 종료 상태를 보존한다. 시간 창 비교는 같은 양 끝 시각에 누적 벽시간을 선형 보간하고 실제 양옆 표본을 함께 출력한다. `receipt.json`은 프로세스 시작·모델 로드·종료까지 포함한 별도의 벽시간을 제공한다.

```bash
for backend in osmesa egl; do
  for n in 1 2 4; do
    if ! PYOPENGL_PLATFORM="$backend" EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 LP_NUM_THREADS="$n" \
      "$PY" -B scripts/bench_exec_gl.py > "$OUT/gl-$backend-$n.json" 2> "$OUT/gl-$backend-$n.log"; then
      cat "$OUT/gl-$backend-$n.log" >&2
    fi
    if ! MUJOCO_GL="$backend" EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 LP_NUM_THREADS="$n" \
      "${B[@]}" team "$OUT/mesa-$backend-$n" N09 30 "${EXACT[@]}"; then
      continue
    fi
    if ! "${C[@]}" streams "$OUT/exact" "$OUT/mesa-$backend-$n" --robots 9 --exact > "$OUT/mesa-$backend-$n/identity.json"; then
      cat "$OUT/mesa-$backend-$n/identity.json"
    fi
    "${C[@]}" speed "$OUT/exact" "$OUT/mesa-$backend-$n" --robots 9
  done
done
```

```bash
screen() {
  local label=$1
  shift
  if ! "${B[@]}" team "$OUT/$label" N09 30 "${EXACT[@]}" "$@"; then return 0; fi
  "${C[@]}" speed "$OUT/exact" "$OUT/$label" --robots 9 > "$OUT/$label/speed-comparison.json"
  "${C[@]}" streams "$OUT/off-a" "$OUT/$label" --robots 9 > "$OUT/$label/stream-differences.json"
}
screen dt050       --physics-dt-ms 0.5
screen dt100       --physics-dt-ms 1
screen slip3       --noslip-iterations 3
screen slip0       --noslip-iterations 0
screen iterations  --solver-iterations 30
screen tolerance   --solver-tolerance 1e-6
screen idle-images --render-on-demand
screen own2        --robot-render-every 2
screen ceiling10   --overhead-every 10
screen msaa0       --render-offsamples 0
screen segments12  --render-segments 12
screen approach    --physics-dt-ms 0.5 --noslip-iterations 3 --physics-until-act
```

**행동이 달라질 수 있는 조합.** 다음 배열은 시험할 조합 한 개다. 동일성·속도 문턱을 넘은 조합에만 채택 판정을 내린다. 다른 후보를 검증할 때는 배열을 바꾸고 새 `OUT`에서 대조쌍을 만든다. 30초 구간은 차이가 발생하는 로봇과 틱을 좁히는 용도다. 결정이 없었던 구간에는 결정 비교기가 종료 코드 2를 낸다.

```bash
CANDIDATE=("${EXACT[@]}" --physics-dt-ms 0.5 --noslip-iterations 3 --render-on-demand --overhead-every 10)
"${B[@]}" team "$OUT/mix" N09 30 "${CANDIDATE[@]}"
"${C[@]}" speed "$OUT/off-a" "$OUT/mix" --robots 9
"${C[@]}" streams "$OUT/off-a" "$OUT/mix" --robots 9 > "$OUT/mix/stream-differences.json"
"${B[@]}" team "$OUT/obs-off" N09 40 --decision-audit
"${B[@]}" team "$OUT/obs-on"  N09 40 --decision-audit "${CANDIDATE[@]}"
if ! "${C[@]}" decisions "$OUT/obs-off" "$OUT/obs-on" --robots 9 > "$OUT/short-decisions.json"; then
  cat "$OUT/short-decisions.json"
fi
```

짧은 실행에서 빨랐던 조합은 순서를 교차해 세 쌍을 다시 잰다. 양쪽 시간과 쌍별 절감률을 남기고 중앙 절감률이 양수인 후보를 후속 시험 대상으로 삼는다. 특정 Mesa 설정을 후보에 포함했다면 켬 실행에만 같은 환경변수를 적용하고, 집기·완주 시험까지 그 환경을 유지한다.

```bash
for rep in 1 2 3; do
  if (( rep % 2 )); then order=(off on); else order=(on off); fi
  for mode in "${order[@]}"; do
    flags=()
    if [[ "$mode" == on ]]; then flags=("${CANDIDATE[@]}"); fi
    "${B[@]}" team "$OUT/timing-$mode-$rep" N09 30 "${flags[@]}"
  done
  "${C[@]}" speed "$OUT/timing-off-$rep" "$OUT/timing-on-$rep" --robots 9 > "$OUT/timing-$rep.json"
done
"$PY" -B - "$OUT" <<'PY'
import json, pathlib, statistics, sys
root = pathlib.Path(sys.argv[1])
vals = [json.loads((root / f'timing-{i}.json').read_text())['wall_saving_percent'] for i in (1, 2, 3)]
print('paired wall savings (%)', vals, 'median', statistics.median(vals))
assert statistics.median(vals) > 0
PY
```

**짝지은 실제 ACT 집기.** seed90721의 상자·체크포인트·장면 seed를 고정하고 시작 평면 위치 ±2.5 cm, yaw ±0.07 rad를 고정 난수열에서 뽑는다. 원래 허용된 0.6–1.1 m 범위를 지킨다. 시작부터 ACT가 제어하며 양쪽에 같은 계획 파일을 사용한다. 첫 ACT 시점의 차체·손가락 둘·상자에서 최대 위치 차이 2 mm, 회전 차이 1°를 넘으면 자세 대조 실패로 처리한다. 집기는 양손가락 힘 기준, 들기는 기존 3초 안정 기준을 쓴다. 낙하는 안정 들기 후 의도한 놓기 전 양손가락 하중이 0.1 N 미만이면서 공중(바닥 간격 >12 mm) 또는 바닥(≤6 mm)인 경우다. 후진·회전·전진은 `--carry-v1`의 동일 구간을 사용한다. 들기 후 낙하·놓기 중 어느 것도 관측되지 않은 검열 사례는 판정을 보류한다. 원본의 실제 들기가 0회이면 채택할 수 없다.

각 95% 구간은 지표별 구간이다. 표본이 256개인 이 고정 상자·지정 자세 분포에 대한 결과이며, 다른 상자와 장면에 대한 확인은 아래 3대·9대 실험으로 이어진다. 8쌍을 먼저 실행해 ACT 호출, 물리 집기와 낙하 관측, 예상 비용을 확인한다. 시범 분석의 종료 코드 2는 채택 문턱 미달을 뜻하며, 출력의 `error`는 별도로 해소해야 한다.

```bash
EP="$EXEC_OPT_HYBRID/cover-dev20/episode/seed90721"
[[ -d "$EP" ]] || EP="$EXEC_OPT_HYBRID/cover-new12/episode/seed90721"
"${C[@]}" poses "$EP/plan.json" "$OUT/poses" --n 256
grasp_pairs() {
  local i id
  for ((i=$1; i<$2; i++)); do
    printf -v id '%03d' "$i"
    if (( i % 2 == 0 )); then
      "${B[@]}" grasp "$OUT/grasp-off/$id" "$OUT/poses/$id.json" 90
      "${B[@]}" grasp "$OUT/grasp-on/$id"  "$OUT/poses/$id.json" 90 "${CANDIDATE[@]}"
    else
      "${B[@]}" grasp "$OUT/grasp-on/$id"  "$OUT/poses/$id.json" 90 "${CANDIDATE[@]}"
      "${B[@]}" grasp "$OUT/grasp-off/$id" "$OUT/poses/$id.json" 90
    fi
  done
}
grasp_pairs 0 8
if "${C[@]}" grasp "$OUT/grasp-off" "$OUT/grasp-on" --plans "$OUT/poses" --n 8 > "$OUT/pilot.json"; then
  cat "$OUT/pilot.json"
else
  cat "$OUT/pilot.json"
  "$PY" -B -c 'import json,sys; assert "error" not in json.load(open(sys.argv[1]))' "$OUT/pilot.json"
fi
grasp_pairs 8 256
if ! "${C[@]}" grasp "$OUT/grasp-off" "$OUT/grasp-on" --plans "$OUT/poses" --n 256 > "$OUT/grasp-gate.json"; then
  cat "$OUT/grasp-gate.json"
fi
```

**정답 계획 완료·이동 시간·관측·실제 순서.** 두 규모 모두 `--look-around-option`을 양쪽에 적용해 복구 행동을 허용한다. `--cap-s 900`은 공통 종료 상한이다. 540초는 예상 길이이므로 마지막 계획이 끝날 때까지 측정한다. 종료 코드 2는 미완료, 자료 부족 또는 문턱 초과를 뜻하며 원시 파일과 실패 결과를 보존한다.

시간은 첫 상자 선택→첫 ACT의 접근 시간, 첫 운반 명령→실제 문 통과 시각, ACT 및 놓기 재생 명령 행 수×0.1초로 계산한다. 결정 대조에는 순서가 있는 전체 선택지 문구·상자 목록과 같은 제어 틱에 직접 검출한 벽 표식·로봇 카드를 사용한다. 고정 플래너가 받은 입력과 카메라의 표식 검출을 별도 필드로 남긴다. 실제 배달 시각은 해당 상자가 최종 구역에서 바닥에 닿아 똑바로 정지하고 손가락 하중이 풀린 마지막 연속 구간이 3초에 이른 때다. 동시 배달은 한 그룹이다. 전체 순서·동시성, 원래 채점기의 주문별 개수와 상자별 구역·정오, `oracle.after` 각 선후관계 및 실제 과제 성공을 함께 출력한다.

```bash
for n in 3 9; do
  printf -v size 'N%02d' "$n"
  "${B[@]}" team "$OUT/full-off-$n" "$size" 900 --decision-audit --look-around-option --wall-cap-s 86400
  "${B[@]}" team "$OUT/full-on-$n"  "$size" 900 --decision-audit --look-around-option --wall-cap-s 86400 "${CANDIDATE[@]}"
  if ! "${C[@]}" team "$OUT/full-off-$n" "$OUT/full-on-$n" --robots "$n" > "$OUT/full-gate-$n.json"; then
    cat "$OUT/full-gate-$n.json"
  fi
done
```

마지막 속도 판정은 같은 9대 정답 계획에서 감사용 픽셀 이중 렌더와 배달 검사를 끄고 수행한다. VM의 기존 비계측 `dev_run13.py`가 다른 경로에 있으면 `EXEC_OPT_PLAIN_WRAPPER`로 지정할 수 있다. 없으면 앞서 사용한 계측 래퍼의 비용까지 포함한 시간으로 표기한다. 정상 종료·전체 벽초·실제 시뮬초·6.67 s/s·3,600초를 각각 확인한다.

```bash
PLAIN=${EXEC_OPT_PLAIN_WRAPPER:-"$EXEC_OPT_HYBRID/dev_run13.py"}
if [[ -f "$PLAIN" ]]; then export EXEC_OPT_WRAPPER="$PLAIN"; fi
"${B[@]}" team "$OUT/budget-off" N09 900 --look-around-option --wall-cap-s 86400
"${B[@]}" team "$OUT/budget-on"  N09 900 --look-around-option --wall-cap-s 86400 "${CANDIDATE[@]}"
for group in off on; do
  for rid in {1..9}; do
    for tape in commands student-inputs; do
      cmp "$OUT/full-$group-9/run/out-r$rid/$tape.jsonl" "$OUT/budget-$group/run/out-r$rid/$tape.jsonl"
    done
  done
done
"$PY" -B - "$OUT" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
load = lambda p: json.loads(p.read_text())
gates = [load(root / f'full-gate-{n}.json') for n in (3, 9)]
eligible = (load(root/'grasp-gate.json')['ok'] and all(g['ok'] for g in gates)
            and gates[1]['off']['task_success'] and gates[1]['on']['task_success'])
for group in ('off', 'on'):
    case = root / ('budget-' + group)
    receipt, team = load(case/'receipt.json'), load(case/'run/team.json')
    assert receipt['exit_code'] == 0 and team['status'] == 'complete' and len(team['finished']) == 9
    assert all(load(case/'run'/('out-'+r)/'summary.json')['termination'] == 'student_done' for r in team['robots'])
    wall, sim = receipt['wall_s'], team['end_s']
    print(group, 'wall_s', wall, 'sim_s', sim, 's/s', wall/sim,
          'qualified_hour_run', eligible and wall <= 3600 and wall/sim <= 3600/540)
PY
```
