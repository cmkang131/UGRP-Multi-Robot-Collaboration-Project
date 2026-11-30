# rooms3 planner 프롬프트 정렬 기록 (2D BoxNet2 대응)

`planner_adapter.render_prompt`의 문구가 어느 2D 원본에서 왔는지, 무엇을 왜 바꿨는지 적는다. 이 기록은 렌더링과 테스트로 확인한 내용만 담는다. 실제 모델이 이 형식을 따르는지는 확인 안 됨.

## 기준 원본

- 2D 작업 폴더: `/home/ubuntu/projects/ugrp/claude-work/20261127-colab/run/ugrp-nim/` (읽기 전용). 줄 번호는 이 폴더 기준.
- 검증된 실행 설정 (`runs/small-super/run.json`): `protocol=matched`, `env=boxnet2`, `horizon=5`, `plan_note=continue`, `state_position=after`, `cut_answer=prefix`, `failed_writer=idle`, `dropoff_rule=off`.
- 실제 전송 프롬프트: `runs/small-super/episodes/1x3_CMAS_static_env0/calls/00001.json`(중앙)과 `runs/small-super/episodes/1x3_OWN_static_env1/calls/00001.json`(개별)의 `messages`. 이 두 기록에서 전송된 문장을 직접 확인했다.
- `brain/` 패키지는 `boxnet2.py`와 `matched_protocol.py`가 import하지 않는다.

출처 분류 (표의 "분류" 열):

- **A**: 검증 실행에 실제로 전송된 문장 (`matched_protocol.py`, `boxnet2.py`).
- **B**: 2D 코드에 있으나 검증 실행에 전송되지 않은 문장 (`prompt_env1.py`).
- **C**: rooms3 전용. 2D에 대응 문장이 없거나, 요청 조건이거나, rooms3 문법에 맞춘 것.

## 구조별 출처

| 구조 | rooms3 문장 | 분류 | 2D 출처 |
|---|---|---|---|
| 리더 `leader` (2D 중앙 작성자, CMAS) | GOAL_TEXT | A | `matched_protocol.py:19` |
| | TASK_TEXT | A | `boxnet2.py:9-11` |
| | ACTIONS_TEXT의 예시 | A | `boxnet2.py:12` |
| | COLLISION_TEXT | A | `boxnet2.py:14-16` |
| | LEADER_WRITER | A | `matched_protocol.py:27` (JOINT_WRITER) |
| | LEADER_LIMIT | A | `matched_protocol.py:157` |
| | plan_note | A | `matched_protocol.py:163-164` (horizon 1은 `:160-161`) |
| | BREVITY, ASSUME_ALL | A | `matched_protocol.py:26`, `:34` (FORMAT) |
| | LEADER_FORMAT (라벨 줄 형식) | C | `matched_protocol.py:35` (JOINT_FORMAT)의 빈 단계 규칙을 라벨 줄로 바꿈 |
| | LEADER_EXAMPLE과 "Example reply:" 블록 | C | 형식 참고: `prompt_env1.py:112` (B) |
| 로봇별 `per_robot` (role `robot`, 2D 개별 작성자 OWN) | ROBOT_WRITER | A (앞부분) / B (마지막 문장) | `matched_protocol.py:28` (OWN_WRITER); "Do not name other robots or write their actions."는 `prompt_env1.py:111` (B) |
| | ROBOT_FORMAT | A | `matched_protocol.py:36` (OWN_FORMAT) |
| | ROBOT_LIMIT | A | `matched_protocol.py:157` |
| | plan_note | A | `matched_protocol.py:163-164` |
| | ASSUME_OWN | A (기본형) / B ("your own" 변형) | `matched_protocol.py:34`; `prompt_env1.py:107` |
| | ROBOT_EXAMPLE | C | 형식 참고: `prompt_env1.py:112` (B) |
| 임무 `mission` (intent 호출, 이어서 로봇별 호출) | INTENT_WRITER, INTENT_FORMAT, INTENT_LIMIT, INTENT_NOTE, INTENT_EXAMPLE | C | 2D에 대응 구조 없음. 2D 코드에서 intent·mission 문구를 검색해 0건 확인. INTENT_NOTE의 행동 순서는 `fake_model.alone()`을 명세로 옮김 |
| | 로봇 호출의 나머지 | 위 `per_robot`과 같음 | |

## 문구 변경과 이유

| 2D 원문 (출처) | rooms3 문장 | 분류 | 이유 |
|---|---|---|---|
| "Match all boxes to their color-coded targets." (`matched_protocol.py:19`) | 같은 뜻에 "every box must end on the sign of a room whose sign wants its colour. Boxes reach other rooms only through door places." 추가 | A→C | 요청된 목표 정의. 칸 대신 표지판과 문 장소 |
| "color" | "colour" | A→C | rooms3 코드와 보드 표기 통일 |
| "1x1 square identified by its center coordinates" (`boxnet2.py:9`) | "one room: robot rN is in room N, and the rooms are in a row (room 1 is the west end)" | A→C | 세계가 격자가 아니라 한 줄의 방 |
| "move one box on a corner ... to ... or to a matching target in its square" (`boxnet2.py:9-11`) | "move one box in its room, or one box on a door place next to its room, to a door place next to its room, or to its target" | A→C | rooms3는 모서리 대신 문 장소 |
| "Each square can contain multiple targets." (`boxnet2.py:11`) | "Each room can contain multiple boxes." | A→C | rooms3 방의 표지판은 하나이고 원하는 색 목록을 가진다 |
| "Example actions are move(box_blue, position[0.0, 1.0]) and move(box_blue, target_blue)." (`boxnet2.py:12`) | "Actions are move(<colour>, target) and move(<colour>, door[a,b]) ... Example actions are move(red, target) and move(red, door[1,2])." | A→C | rooms3 문법: 색 접두사 `box_`와 좌표가 없다 |
| (없음) | "target is the sign of the robot's own room, and the sign must want that colour." | C | 요청 조건. 2D의 "matching target in its square"에 해당 |
| (없음) | DOOR_TEXT `single`/`double` | C | `rules.py` `resolve`와 `doors.py` 근거. single은 공유 장소, double은 방향 장소(보내는 방만 사용, 받는 방 소유). 보드 첫 줄의 모드 문구로 고른다 |
| "[Do remember that each corner ...]" (`boxnet2.py:14-16`) | 같은 구조, corner를 door place로 | A→C | 칸 용량 1은 rooms3에서 문 장소에만 있다(`rules.pad_free`). 같은 문에 두 상자를 놓는 충돌은 `rules.plan_round`도 막는다 |
| "Agent[0.5, 0.5]" 등 이름 | "rN" | C | rooms3 라벨 문법(`_segments`, `parse_leader`) |
| "Write a joint entry for every step, choosing the actions of all robots." (`matched_protocol.py:27`) | "Write one line for every robot, choosing the actions of all robots." | A→C | 관절 JSON 항목 대신 로봇당 한 줄 |
| "Write an individual entry for every step, choosing only the action of {speaker}." (`matched_protocol.py:28`) | "... choosing only the actions of your robot, the one named on the ROBOT line below." | A→C | 같은 이유. 호출마다 다른 로봇 이름은 고정 문장 뒤의 ROBOT 줄로 옮겼다 |
| "Return a JSON list for the next {horizon} steps in execution order." (`matched_protocol.py:157`) | "Plan at most {horizon} actions for each robot, in execution order." | A→C | rooms3는 로봇당 HORIZON개 이하만 받는다(`_judge`의 over_horizon). "JSON list" 문구 제거 |
| "Use {} for an idle step." (`matched_protocol.py:35`), "or the JSON literal null for a wait." (`:36`) | 할 일 없는 로봇은 라벨만 쓴 줄 `rN:`("If the robot has nothing to do, reply with its label alone, rN:."). 리더는 모든 로봇에 한 줄 | A→C | 2D의 빈 항목(`{}`, `null`)에 대응한다. 빈 응답은 content가 null이면 `_parse`가 LLMError를 낸다(`llm_nim.py:262`). 이 오류는 재시도 없이 `serve`(`llm_nim.py:378-383`)와 `Broker.__call__`(`:345`)을 지나 `episode.py:115`에서 빠져나와 `run_llm_episode.py:273-274`에서 status error가 된다. 설명 문구(예: "(no actions)")는 syntax 거부가 된다. 라벨만 쓴 줄은 segment가 0개라 거부가 없다(`_segments`) |
| (없음) | "A robot's actions run one per step from the first step, with no gaps, ..." | C | rooms3에는 중간의 빈 단계를 적을 문법이 없다. 로봇의 k번째 허용 행동이 k단계 요청이다(`step_requests`, `planner_adapter.py:271`) |
| "Include an agent only if it has a task next." (`prompt_env1.py:98`) | "Give every robot one line: a robot with no task next gets its label alone, rN:." | B→C | 검증 실행에 전송되지 않은 문장이다. 라벨 줄 형식에 맞춰 한 로봇당 한 줄로 바꿨다 |
| "Assume the earlier entries have been executed. Return only the list." (`matched_protocol.py:34`) | "Assume the earlier actions have been executed." 및 "Reply with only these lines." | A→C | 요청된 응답 규칙. 파서는 라벨 없는 줄(leader)과 형식 밖 줄을 거부한다 |
| "Assume your own earlier entries have been executed." (`prompt_env1.py:107`) | "Assume your own earlier actions have been executed." | B→C | per_robot 호출용 변형. 위 matched 문장과 같은 뜻 |
| "Respond concisely." (`matched_protocol.py:26`) | 유지 | A | 2D 출처 그대로 |
| "The job may need more than {horizon} steps ..." (`matched_protocol.py:163-164`) | 유지 (horizon 1도 포함) | A | 검증된 실행이 `plan_note=continue`를 썼다. 전송 기록에도 있다 |
| "Earlier robots' lists in this planning round: {}" (`prompt_env1.py:103`, 사용: `matched_protocol.py:152`) | 생략 | A→C | 전송됐으나 rooms3 `per_robot` 호출은 서로의 목록을 보지 않는다(`planners.PerRobot`) |
| "Avoid conflicts with these lists." (`prompt_env1.py:106`) | 생략 | B | 전송되지 않았고, 피어 목록이 없으므로 해당 없음 |
| "Current board and doable actions:" (`matched_protocol.py:17`) | "Current board:" | A→C | rooms3 보드에는 가능 행동 목록이 없다. 보드 텍스트 자체는 바꾸지 않았다 |
| "Earlier executed state and action pairs:" 이력 블록 (`matched_protocol.py:18`) | 생략 | A→C | 전송됐으나 rooms3에는 이력이 없다. 요청 범위 밖이라 미대응 |
| "Example#1: {example}" (`prompt_env1.py:112`) | "Example reply:" 블록. 리더 예시는 `r2:`(할 일 없는 로봇) 줄을 포함하고, 로봇 예시는 `move(red, target)` 한 줄 | B→C | 문 예시는 로봇 방마다 다르다. `move(blue, door[1,2])`를 모든 로봇에 보이면 r3에는 `not_your_door`이고, double 보드에서는 r2도 거부된다(`_request`). 그래서 방 번호에 무관한 예시만 남겼다 |
| (없음) | INTENT_LIMIT: "Each robot then plans at most {horizon} actions, in execution order." | C | 요청된 "각 프롬프트의 로봇당 HORIZON 상한"을 의도 호출에도 쓴다. 파서의 over_horizon 규칙과 맞춘다 |
| (없음) | 의도 wait의 응답은 `rN:` 줄 (INTENT_NOTE) | C | 리더·로봇과 같은 라벨 빈 응답 규칙. 의도 호출의 `rN: wait` 줄은 의도 호출에서만 쓴다 |
| 줄 순서: 이력과 보드 뒤에 작성 지시 (`state_position=after`) | 고정 규칙 뒤에 호출별 줄(ROBOT, INTENT), 보드는 맨 마지막 | A→C | AGENTS.md 캐시 규칙: 바뀌지 않는 부분을 앞에 둔다. `parse_prompt`는 키 줄과 BOARD 헤더로 읽으므로 순서 변화에 영향이 없다 |
| 2D 호출 기록의 system 메시지 "You are a helpful assistant." | 보내지 않음 | A→C | rooms3 `llm_nim`은 user 메시지 하나만 보낸다(`llm_nim.py:198`, 테스트가 확인). 2D 출처 파일은 확인하지 않았다 |
| INTENT_WRITER, INTENT_FORMAT, INTENT_NOTE | 새 문장 | C | 2D에 없다. deliver·pass·wait를 move 문법으로 풀어 쓰고, 첫 행동 규칙은 `fake_model.alone()`의 동작에 맞췄다 |

## 다른 파일

- `planners.py`: 변경 없음. 세 구조의 모든 호출이 `_ask`에서 `pa.render_prompt`를 쓴다(`planners.py:29-31`).
- `fake_model.py`: 변경 없음. `parse_prompt`가 헤더와 보드를 그대로 읽는다.
- 파서, `parse_board_text`, 보드 텍스트(`board_text`): 변경 없음. 보드 텍스트는 2D `boxnet2.board_text`(`boxnet2.py:82-89`)와 다르며, 이 차이는 요청에 따라 그대로 두었다.

## 확인 범위

- 테스트: `tests/test_planner_adapter.py`의 `PromptAlignment` 15개. 목표·표지판 문장, 라벨 형식 줄, 횟수 상한, 라벨만 쓴 빈 응답, 문 규칙의 모드별 문장, 예시 줄, 샘플 보드의 응답(0개 거부, 1단계 물리 수행 가능)을 확인한다. 함께 돈 모듈(`test_llm_nim`, `test_run_llm_episode`, `test_planner_adapter`, `test_planners`, `test_episode`)은 115개 통과, 3개 건너뜀. `test_r1`, `test_r2`, `test_r2_motors`, `test_step_budget`은 `cv2`·`handover` 누락으로 가져오기에 실패하며, 변경 전후 같다.
- 돌연변이 확인: 목표 문장 삭제, 보드를 가운데로 옮김, 할 일 없는 로봇의 라벨 줄 삭제, 문 모드 고정, 의도 설명 문장을 모든 로봇 프롬프트에 넣기, 횟수 상한 삭제, 예시 줄 오류, 라벨 형식·응답 문장 변경 등 14개 변형은 모두 테스트가 실패했고, 원본은 통과했다.
- 오프라인 CLI (`python3 -m rooms3.episode`, 가짜 모델, 시드 3): 세 구조 모두 완료(5라운드, 3개 배달, 파싱 거부 0). 같은 명령을 e5bde716 트리에서 돌린 로그와 비교하면 `prompt_chars`만 다르다. 가짜 모델은 프롬프트 문구를 읽지 않으므로 이 확인은 회귀 확인이다.
- 프롬프트 길이: 리더 호출당 약 2.6k자(이전 약 0.6k자), 로봇 호출도 약 4배로 늘었다. 비용 영향은 실제 토큰으로 확인 안 됨.
- 확인 안 됨: 실제 NIM 모델이 이 형식을 따르는지. 모델이 "(no actions)" 같은 설명 문구를 쓰면 `syntax` 거부가 생길 수 있다. 실제 모델 실행은 이 변경에 포함하지 않았다.
