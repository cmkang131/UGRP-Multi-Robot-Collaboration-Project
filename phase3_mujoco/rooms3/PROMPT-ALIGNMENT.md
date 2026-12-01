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
| | ROBOT_FORMAT | A / C | `matched_protocol.py:36` (OWN_FORMAT)의 앞부분. "or wait for a step in which the robot does nothing."는 C(아래 대기 행) |
| | ROBOT_LIMIT | A→C | `matched_protocol.py:157`. "actions"를 "steps"로 바꾸고 "an action or a wait takes one step."를 붙였다(아래 대기 행) |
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
| "Return a JSON list for the next {horizon} steps in execution order." (`matched_protocol.py:157`) | "Plan at most {horizon} steps for each robot, in execution order; an action or a wait takes one step." | A→C | rooms3는 로봇당 HORIZON 단계 이하만 받는다(`_judge`의 over_horizon). 대기도 한 단계이므로 "actions"가 아니라 "steps"로 쓴다. "JSON list" 문구 제거 |
| "Use {} for an idle step." (`matched_protocol.py:35`), "or the JSON literal null for a wait." (`:36`) | 할 일 없는 로봇은 라벨만 쓴 줄 `rN:`("If the robot has nothing to do, reply with its label alone, rN:."). 리더는 모든 로봇에 한 줄 | A→C | 2D의 빈 항목(`{}`, `null`)에 대응한다. 빈 응답은 content가 null이면 `_parse`가 LLMError를 낸다(`llm_nim.py:262`). 이 오류는 재시도 없이 `serve`(`llm_nim.py:378-383`)와 `Broker.__call__`(`:345`)을 지나 `episode.py:117`에서 빠져나와 `run_llm_episode.py:279-280`(except 절)에서 status error가 된다. (이전 판은 `episode.py:115`와 `run_llm_episode.py:273-274`를 가리켰다. 115는 이 호출이 있던 줄이었고, 273-274는 모델 설정 줄이어서 빗나갔다.) 설명 문구(예: "(no actions)")는 syntax 거부가 된다. 라벨만 쓴 줄은 segment가 0개라 거부가 없다(`_segments`) |
| "Use {} for an idle step." (`matched_protocol.py:35`), "or the JSON literal null for a wait." (`:36`) | "A robot may write wait for a step in which it does nothing, and its later actions keep their steps." | C | 2D의 빈 단계(`{}`)와 대기(`null`)에 대응하는 rooms3 문법이 `wait`이다(`wait()`도 받는다, `planner_adapter.WAIT_RE`). `wait`은 한 단계를 차지하고 요청을 보내지 않는다. 로봇의 k번째 단계(허용 행동 또는 wait)가 k단계 요청이다(`step_requests`, `planner_adapter.py:310`). 거부된 구문은 단계를 쓰지 않는다(이전 동작 유지). 대기도 HORIZON 안에 든다(`_judge`). 이전 판은 "no gaps" 문장으로 빈 단계를 막았고, 이 때문에 "wait 후 행동"을 적을 수 없었다. 모든 로봇이 기다리는 단계는 `episode.run_steps`가 건너뛰고 뒤 단계를 계속 실행한다(이전에는 `break`해서 뒤 행동이 버려졌다) |
| "Include an agent only if it has a task next." (`prompt_env1.py:98`) | "Give every robot one line: a robot with no task next gets its label alone, rN:." | B→C | 검증 실행에 전송되지 않은 문장이다. 라벨 줄 형식에 맞춰 한 로봇당 한 줄로 바꿨다 |
| "Assume the earlier entries have been executed. Return only the list." (`matched_protocol.py:34`) | "Assume the earlier actions have been executed." 및 "Reply with only these lines." | A→C | 요청된 응답 규칙. 파서는 라벨 없는 줄(leader)과 형식 밖 줄을 거부한다 |
| "Assume your own earlier entries have been executed." (`prompt_env1.py:107`) | "Assume your own earlier actions have been executed." | B→C | per_robot 호출용 변형. 위 matched 문장과 같은 뜻 |
| "Respond concisely." (`matched_protocol.py:26`) | 유지 | A | 2D 출처 그대로 |
| "The job may need more than {horizon} steps ..." (`matched_protocol.py:163-164`) | 유지 (horizon 1도 포함) | A | 검증된 실행이 `plan_note=continue`를 썼다. 전송 기록에도 있다 |
| "Earlier robots' lists in this planning round: {}" (`prompt_env1.py:103`, 사용: `matched_protocol.py:152`) | 생략 | A→C | 전송됐으나 rooms3 `per_robot` 호출은 서로의 목록을 보지 않는다(`planners.PerRobot`) |
| "Avoid conflicts with these lists." (`prompt_env1.py:106`) | 생략 | B | 전송되지 않았고, 피어 목록이 없으므로 해당 없음 |
| "Current board and doable actions:" (`matched_protocol.py:17`) | "Current board:" | A→C | rooms3 보드에는 가능 행동 목록이 없다. 보드 텍스트 자체는 바꾸지 않았다 |
| "Earlier executed state and action pairs:" 이력 블록 (`matched_protocol.py:18`) | 구현 (아래 "실행 이력 블록") | A→C | 처음에는 생략했다. 이후 요청에 따라 넣었다 |
| "Example#1: {example}" (`prompt_env1.py:112`) | "Example reply:" 블록. 리더 예시는 `r2:`(할 일 없는 로봇) 줄과 `r3: wait; move(red, door[3,2])`(대기 한 번) 줄을 포함하고, 로봇 예시는 `move(red, target)` 한 줄 | B→C | 문 예시는 로봇 방마다 다르다. `move(blue, door[1,2])`를 모든 로봇에 보이면 r3에는 `not_your_door`이고, double 보드에서는 r2도 거부된다(`_request`). 그래서 방 번호에 무관한 예시만 남겼다 |
| (없음) | INTENT_LIMIT: "Each robot then plans at most {horizon} actions, in execution order." | C | 요청된 "각 프롬프트의 로봇당 HORIZON 상한"을 의도 호출에도 쓴다. 파서의 over_horizon 규칙과 맞춘다 |
| (없음) | 의도 wait의 응답은 `rN:` 줄 (INTENT_NOTE) | C | 리더·로봇과 같은 라벨 빈 응답 규칙. 의도 호출의 `rN: wait` 줄은 의도 호출에서만 쓴다 |
| 줄 순서: 이력과 보드 뒤에 작성 지시 (`state_position=after`) | 고정 규칙 뒤에 호출별 줄(ROBOT, INTENT), 보드는 맨 마지막 | A→C | AGENTS.md 캐시 규칙: 바뀌지 않는 부분을 앞에 둔다. `parse_prompt`는 키 줄과 BOARD 헤더로 읽으므로 순서 변화에 영향이 없다 |
| 2D 호출 기록의 system 메시지 "You are a helpful assistant." | 보내지 않음 | A→C | rooms3 `llm_nim`은 user 메시지 하나만 보낸다(`llm_nim.py:198`, 테스트가 확인). 2D 출처 파일은 확인하지 않았다 |
| INTENT_WRITER, INTENT_FORMAT, INTENT_NOTE | 새 문장 | C | 2D에 없다. deliver·pass·wait를 move 문법으로 풀어 쓰고, 첫 행동 규칙은 `fake_model.alone()`의 동작에 맞췄다 |

## 실행 이력 블록 (2D `Earlier executed state and action pairs:`)

이전 라운드의 결과를 계획기에 알려 주는 블록이다. 구현은 `planner_adapter.feedback_block`이며, 세 구조가 같은 문자열을 받는다.

### 2D가 실제로 보낸 것 (읽기 전용 폴더 `20261127-colab/run/ugrp-nim/` 기준, 줄 번호)

| 항목 | 2D 위치 | 내용 |
|---|---|---|
| 제목 | `matched_protocol.py:18` | `HISTORY_HEADING = "Earlier executed state and action pairs:"` |
| 이력 조립 | `matched_protocol.py:125-127` | `past = state_action_history(...)`, `history = HISTORY_HEADING + "\n" + past` |
| 배치 | `matched_protocol.py:153` | `state_position == "after"`이면 이력 다음에 보드 |
| 쌍과 창 | `prompt_env1.py:7-8`, `:14-25` | 토큰은 `ceil(바이트/4)`. 가장 최근의 연속 구간을 시간 순으로 `StateN:`·`ActionN:` 쌍으로, 창 안에서만 |
| 실행된 것만 기록 | `horizon.py:654-655` | `responses.append(json.dumps(executed_plan))`, `states.append(state)`. `executed_plan`은 실제로 움직인 로봇의 행동이다(`horizon.py:644`) |
| 거부는 기록하지 않음 | `horizon.py:623-628` | 불가능한 행동이 있으면 그 단계부터 버리고 `return`한다. 이력에 넣지 않는다 |
| 거부 문구 (같은 라운드의 재작성 턴에만) | `horizon.py:290-298`, `:227`; `matched_protocol.py:38`; `boxnet2.py:147` | "First-step actions are not doable now. Doable actions now: ..."; "Your assigned task for ... is not in the doable action list;"; "Revise your list using the same board and writer assignment." |
| 가능 행동 목록 | `boxnet2.py:82-89` | 보드의 각 줄에 "I can do [...]". rooms3 보드에는 없다 |
| 검증 실행 설정 | `runs/small-super/run.json` | `history_method: authors`, `history: _w_only_state_action_history`, `history_window: 100000`, `failed_writer: idle`, `max_stalled_rounds: 3`, `state_position: after` |
| 실제 전송 예 | `runs/small-super/episodes/1x3_OWN_static_env0/calls/00004.json`의 `messages` 중 user 항목 | 계획 라운드 2, OWN 호출. 이력에 State1·Action1, State2·Action2가 있고, Action은 로봇들의 실행 행동을 한 dict에 담는다 |

확인된 사실: 2D의 다음 라운드 프롬프트에는 실행된 행동과 그 결과 상태만 있다. 거부된 행동은 다음 라운드에 나타나지 않는다. 2D가 같은 거부를 되풀이하지 않게 하는 주된 장치는 보드의 "I can do" 목록이다. rooms3 보드에는 이 목록이 없으므로(`board_text` 설계), 거부 이유를 따로 알려 준다.

### rooms3 이식

| 부분 | rooms3 | 분류 | 이유 |
|---|---|---|---|
| 제목 | `Earlier executed state and action pairs:` 그대로 | A | 2D 문구 그대로 |
| `StateN:` | 그 라운드 시작 때의 카메라 보드(`log["board_text"]`)를 한 줄로 쓴다. BOARD 머리말과 END BOARD 줄은 뺀다 | A→C | 2D는 단계마다 상태를 보낸다. rooms3 기록은 라운드마다다. 한 줄로 쓰는 이유는 `parse_prompt`가 `BOARD 1x3`을 처음 찾는 방식을 깨지 않기 위해서다 |
| `ActionN:` | 그 라운드에 실제로 실행된 행동을 단계 순서대로 JSON 목록에 담는다. 예: `[{"r1": "move(blue, door[1,2])", "r3": "move(red, target)"}]`. 행동이 없는 단계는 빼고, 행동이 없는 라운드는 `[]` | A→C | 2D의 JSON 행동 dict 형식을 따른다. 행동 결과(moved·failed)는 뺀다(아래 "빠뜨린 것") |
| 깊이 | 모든 이전 라운드, 2D와 같은 창(100000 토큰, `prompt_env1.history_tokens` 방식) | A | 사용자 지시는 "이전 라운드만, 단 2D 깊이가 다르면 2D를 따르고 무엇을 골랐는지 말하라"였다. 2D 깊이는 이력 전체이므로 2D를 골랐다 |
| 로봇 범위 | 모든 로봇의 실행 행동 | A | 2D OWN 호출(`00004.json`)도 모든 로봇의 실행 행동을 보낸다 |
| 거부 줄 | `Not doable now (rejected in the previous round, not carried out):` 아래 이전 라운드의 `rejections`만. 없으면 `none.` | C | 2D에는 다음 라운드에 거부를 알리는 블록이 없다(위 확인 사실). 사용자 요구에 따라 넣었다. 제목과 문구는 2D 재작성 문구의 "not doable now"를 따랐다 |
| 거부 이유 문구 | `REASON_TEXT`: 사용자가 준 네 문장(`target_not_observed`, `occupied_pad`, `box_not_observed`, `already_at_destination`), `rules.py`의 나머지 코드(`box_claimed`, `pad_reserved`, `not_a_neighbour`), 기록 없음(`unknown`) | C | `rules.resolve`, `rules.plan_round`, `steps.run_step`이 내는 코드 전체. 단 하나는 프롬프트에 넣지 않는다: `rules.plan_round`의 `box_unmatched`(카메라 트랙에 맞는 기준 몸체가 없음)는 기준 측정에서 나온 판정이라 `planner_adapter._rejection_lines`가 건너뛴다. 로그와 `rejection_reasons`에는 남는다. 계획기는 이 요청을 거부 줄에서도 실행 이력(`ActionN`)에서도 보지 못한다(실행했다가 실패한 파지는 `ActionN`에 나온다). 이 코드도 보이게 하려면 `rules.REFEREE_ONLY_REASONS`에서 빼고 `REASON_TEXT`에 문구를 넣으면 된다 |
| 모르는 코드 | "not carried out (reason code <코드>)"로 출력한다. 예외를 내지 않는다 | C | 모르는 코드 때문에 클라우드 에피소드가 오류로 끝나면 안 된다 |
| 위치 | `Current board:` 바로 앞 | C | AGENTS.md 캐시 순서(바뀌지 않는 규칙 → 바뀌는 부분 → 보드). 보드는 항상 맨 끝이다 |
| 1라운드 | 블록 없음. 프롬프트 바이트가 이전과 같다 | 편차 | 2D는 1라운드에도 제목만 보낸다. 1라운드 프롬프트를 바꾸지 않으려고 뺐다 |
| 같은 문자열 | 리더 호출 1회, 로봇별 호출, 임무의 의도 호출과 로봇 호출 모두 같은 블록 | C | 공정 비교 요구. 로봇별 호출도 모든 로봇의 이력을 본다(2D OWN과 같다) |

### 빠뜨린 것과 그 이유

- 행동 결과(`moved`, `executed_failed`와 사유 `missed_landing`, `grasp_identity`, 물리 단계 코드): 기준 측정(referee)에서 나온 판정이라 계획기 입력에 넣지 않는다(AGENTS.md: 접촉·성공 판정과 시뮬레이터 상태 금지). 결과는 다음 라운드의 `StateN`(카메라 보드)에 나타난다.
- 주입된 실패(`failures`, `injected_failure`): 시뮬레이터가 넣은 사건이다. 블록에 넣지 않는다. 주입된 실패는 실행으로 세지 않으므로 `Action` 줄에도 없다.
- 계획기 문법 거부(`syntax`, `unknown_colour`, `no_such_door`, `not_your_door`, `over_horizon`, `unlabelled`, `unknown_robot`, `not_your_robot`): 요청된 범위(`rejections`) 밖이다. 같은 계획을 되풀이하는 원인이 될 수 있으므로 넣을지는 사용자 결정이 필요하다(확인 안 됨 참고).
- 거부 사유 `occupied_pad`는 기준 쪽 문 장소 점유에서 나올 수 있다(`rules.py:89`, `steps.py:63`). 사용자가 요청한 문구이므로 넣었다.

### 확인

- 단위 테스트 (`test_llm_nim`, `test_run_llm_episode`, `test_planner_adapter`, `test_planners`, `test_episode`): 143개 통과, 3개 건너뜀. 대기 변경으로 11개를 추가했다(직전 판 132개). `test_grasp_retry` 27개 통과. 건너뜀 3개는 `handover` 패키지가 필요한 명령 줄·물리 테스트다(이 환경에는 `handover`가 없다).
- `cloudrun/test_cloudrun`: 29개 통과(PILOT_CELLS 테스트 7개 추가, 직전 판 22개).
- 돌연변이 5개: 블록 제거, 임무 로봇 호출에서 블록 제거, 루프가 이력을 넘기지 않음, 모든 라운드의 거부를 보냄, 행동 결과를 출력함. 모두 해당 테스트가 실패했다.
- 1라운드 프롬프트: 시드 0·3·6 × 단일·이중 보드마다 리더, 의도, 로봇 3개, 임무 로봇 3개를 `h1`·`h5`로 렌더링한 96개의 SHA-256이 변경 전과 같다(대기 변경 이전 판의 기록이다. 대기 변경에서 리더·로봇 문구가 바뀌어 다시 세지 않았다. 대기 판 샘플 확인은 아래 `### 확인` 절의 대기 판 항목 참고).
- 오프라인 CLI (`python3 -m rooms3.episode --structure {leader,per_robot,mission} --seed 3`): 세 구조 모두 완료, 5라운드, 3개 배달, 종료 코드 0. 행동 로그는 이전과 같고 `prompt_chars`만 늘었다. 리더 13087→16478, 로봇별 36786→47217, 임무 55334→68898(5라운드 합계, 가짜 모델 기준). 가짜 모델은 헤더와 보드만 읽으므로 결정은 바뀌지 않는다.
- 대기 판, 직전 커밋 0049d86e를 `git archive`로 다시 만든 트리와 비교: 세 구조 모두 완료, 5라운드, 3개 배달, 종료 코드 0. 행동 로그는 0049d86e와 같고 `prompt_chars`만 다르다: 리더 16478→16483, 로봇별 47217→48507, 임무 68898→70188(5라운드 합계, 가짜 모델). 샘플 생성기는 0049d86e 트리에서 이전 `prompts-sample.txt`와 바이트 단위로 같다. 대기 판 샘플에서 임무 의도 블록은 이전과 같고 나머지 세 블록의 문구가 바뀌었다.
- 샘플: 1라운드 스크립트 `r1: move(blue, door[1,2]); r2: move(red, target); r3: move(blue, target)`(시드 3, 단일 보드, 실패 주입 0)로 2라운드를 만들었다. 거부 두 가지(`target_not_observed`, `box_not_observed`)가 보인다. 기록은 실제 호출 경로에서 잡았고 렌더링 결과와 바이트 단위로 같다(`scratchpad/prompt-round2-sample.txt`).
- 이중 보드: 같은 스크립트로 2라운드 프롬프트가 전달되고 파싱되는 것을 확인했다(단위 테스트에는 없다). 행동 표기 `door[a,b]`는 로봇 쪽 방 번호가 먼저 오며, 두 보드 모드 모두에서 문법에 맞는다.

확인 안 됨:

- 실제 NIM 모델이 블록을 보고 거부된 계획을 되풀이하지 않는지.
- 실제 토큰 비용. 위 글자 수는 가짜 모델 기준이며, 이력이 라운드마다 늘어나므로 뒤 라운드일수록 비용이 커진다. 한 라운드 깊이로 줄이는 것은 `_history_pairs`의 입력을 `rounds[-1:]`로 바꾸는 한 줄이다.
- 물리 경로: `run_llm_episode`의 실제 MuJoCo 실행. 이 환경에는 `handover`가 없어 실행하지 않았다. `play_round`와 `rounds_loop`의 전달은 스텁 테스트로만 확인했다.
- 계획기 문법 거부를 블록에 넣을지 여부(사용자 결정).
- 실제 모델이 `wait`을 쓰는지, 대기가 있는 계획이 실행 결과를 어떻게 바꾸는지. 가짜 모델만 돌렸다.
- 잡기 재시도의 실제 물리 경로: `motors.py`는 이 환경에 mujoco·handover가 없어 가져오지 못했다(`py_compile`만 확인). 실패 한 번의 시간은 측정하지 않았다. 틱 수 계산(확인 안 됨): 시도당 최대 접근 2200틱 + 파지 900틱 + 정착 31틱, 물러나기 최대 932틱(idle 12 + 역방향 drive 최대 230×4). 시도 2회의 최악은 7194틱, 4회는 15320틱(약 2.1배). 상위 `Policy.pick`과 같은 물러나기·재탐색이며, 접근 단계에서 나온 중단은 재시도하지 않는다(이전과 같다).

## 다른 파일

- `planners.py`, `episode.py`, `run_llm_episode.py`: 이력 블록을 전달하는 인자만 추가했다(`feedback`, `history`, 기본값 `None` 또는 빈 튜플). 1라운드의 호출은 이전과 같다. 세 구조의 모든 호출이 `_ask`에서 `pa.render_prompt`를 쓴다(`planners.py:29-31`).
- `fake_model.py`: 변경 없음. `parse_prompt`가 헤더와 보드를 그대로 읽는다.
- 파서, `parse_board_text`, 보드 텍스트(`board_text`): 변경 없음. 보드 텍스트는 2D `boxnet2.board_text`(`boxnet2.py:82-89`)와 다르며, 이 차이는 요청에 따라 그대로 두었다.
- 대기 행동 판(이번 변경): `planner_adapter.py`(`Parsed.wait`, `WAIT_RE`, `_judge`, `step_count`, `step_requests`), `episode.py`(`run_steps`는 모든 로봇이 기다리는 단계를 건너뛰고, `start_round`는 대기를 `parse_rejections`에 넣지 않는다). 의도 호출(INTENT_*)과 ACTIONS_TEXT는 바꾸지 않았다. 이 판에서 리더·로봇 프롬프트 문구가 바뀌어 위 "1라운드 프롬프트 SHA-256" 확인은 그 이전 판의 기록이다.
- 잡기 재시도(같은 판): `rooms3/grasp_retry.py`(새 모듈, `GRASP_ATTEMPTS = 4`, `pick_donor`)와 `motors.py`의 `MovePolicy.pick`. 상위 `Policy.pick`(`exec-repo/harness/handover_policy.py`)의 `for attempt in (1, 2)`를 대체한다. 실패 후 복구(물러나기 `idle(12, OPEN_PWM)`, 시작 자세로 역방향 `drive`, 다음 시도의 재탐색)는 상위와 같다. 상위 파일은 고치지 않았다.

## 확인 범위

- 테스트: `tests/test_planner_adapter.py`의 `PromptAlignment` 15개. 목표·표지판 문장, 라벨 형식 줄, 횟수 상한, 라벨만 쓴 빈 응답, 문 규칙의 모드별 문장, 예시 줄, 샘플 보드의 응답(0개 거부, 1단계 물리 수행 가능)을 확인한다. 함께 돈 모듈(`test_llm_nim`, `test_run_llm_episode`, `test_planner_adapter`, `test_planners`, `test_episode`)은 143개 통과, 3개 건너뜀(이력 블록 테스트 11개와 대기 테스트 11개 포함, 아래 "실행 이력 블록"의 확인 참고). `test_grasp_retry` 27개 통과. `test_r1`, `test_r2`, `test_r2_motors`, `test_step_budget`은 `cv2`·`handover` 누락으로 가져오기에 실패하며, 변경 전후 같다.
- 돌연변이 확인: 목표 문장 삭제, 보드를 가운데로 옮김, 할 일 없는 로봇의 라벨 줄 삭제, 문 모드 고정, 의도 설명 문장을 모든 로봇 프롬프트에 넣기, 횟수 상한 삭제, 예시 줄 오류, 라벨 형식·응답 문장 변경 등 14개 변형은 모두 테스트가 실패했고, 원본은 통과했다.
- 오프라인 CLI (`python3 -m rooms3.episode`, 가짜 모델, 시드 3): 세 구조 모두 완료(5라운드, 3개 배달, 파싱 거부 0). 같은 명령을 e5bde716 트리에서 돌린 로그와 비교하면 `prompt_chars`만 다르다. 가짜 모델은 프롬프트 문구를 읽지 않으므로 이 확인은 회귀 확인이다.
- 프롬프트 길이: 리더 호출당 약 2.6k자(이전 약 0.6k자), 로봇 호출도 약 4배로 늘었다. 비용 영향은 실제 토큰으로 확인 안 됨.
- 확인 안 됨: 실제 NIM 모델이 이 형식을 따르는지. 모델이 "(no actions)" 같은 설명 문구를 쓰면 `syntax` 거부가 생길 수 있다. 실제 모델 실행은 이 변경에 포함하지 않았다.
