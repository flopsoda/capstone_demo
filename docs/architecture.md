# Architecture

이 문서는 이 repository의 architecture **Single Source of Truth**다.
"우리가 무엇을 만들고 있는지, 현재 어디까지 구현되어 있는지, 앞으로 어떤 구조를 지향하는지"를 설명한다.

문서 전체에서 **Current implementation**(지금 코드에 있는 것)과 **Target architecture**(지향하는 구조)를 구분해서 적는다.
둘이 다른 곳은 [10. 현재 구현과 목표 구조의 차이](#10-현재-구현과-목표-구조의-차이)에 모아 두었다.

기준 시점: 2026-10-27 (Phase 8까지 완료: 두 Agent System backend + 제품 UI 둘 + Demo Monitor, mock scenario · 옛 단일 앱 제거. Step 1~8 전부 real.
이후 미팅 에이전트의 회의 기록 업무 — Postgres 회의 저장소, 회의록 작성 · 진행 추적 · 일정 Tool, 요청자(principal) 전달 — 추가: 11장 12 · 13번 결정).

---

## 1. 프로젝트 목적

대기업 C-level 경영진을 위한 **Multi-Agent Decision Support System / Agent Platform의 prototype**이다.
단순한 M&A 챗봇이나 고정 workflow demo가 아니다.

- 경영진은 자연어로 요청한다.
- 그룹 Super Agent가 요청을 이해하고 계열사 Super Agent에게 A2A로 검토를 요청한다.
- 계열사 Super Agent는 자기 전문 Agent들에게 업무를 위임하고 결과를 종합한다.
- 전문 Agent는 자신에게 허용된 Workflow Tool로 실제 데이터를 조회·분석한다.

현재는 이 구조를 **NeuroEdge 인수 검토**라는 대표 요청으로 시연한다. 처음에는 mock으로 재생되던 단계를 한 Step씩 실제 Agent 실행으로 교체했고,
지금은 모든 Step이 실제 실행이며 mock 경로는 없다 ([7장](#7-개발-전략-vertical-slice)).

---

## 2. 전체 Multi-Agent 구조

### 개념 구조 (Target)

```text
User / Executive
       │
       ▼
Group Super Agent
       │
       │ A2A
       ▼
Subsidiary Super Agent
       │
       ├── Meeting Agent ──▶ run_meeting_context_retrieval
       ├── News Agent ─────▶ run_news_briefing · manage_news_watchlist
       └── Management Advisory Agent ──▶ query_enterprise_kg · run_mna_review · record_advisory_opinion
                                         └─(조회 전용 위임)▶ Meeting / News Agent
                │
                ▼
       Enterprise / External Data
```

### 현재 demo scenario의 구조

```text
그룹 회장 (Chairman)
       ↓
그룹 슈퍼에이전트 (Group Super)          ← REAL (Group system, :8001; Group UI `/group`)
       ├── delegation → 그룹 미팅 / 뉴스 / 경영자문 에이전트 (Group 데이터)   ← REAL (Phase 5b)
       ⇅ A2A (HTTP)                      ← REAL (Group Tool → K `/api/a2a/run`; UI는 relay된 K lifecycle로 A2A 세션을 그림)
K전자 슈퍼에이전트 (K Electronics Super)  ← backend REAL (K system, :8000)
       ↓ delegation
       ├── 미팅 에이전트 (Meeting)         ← backend REAL (LangGraph)
       ├── 뉴스 에이전트 (News)            ← backend REAL (LangGraph)
       └── 경영자문 에이전트 (Advisory)    ← backend REAL (LangGraph)
```

Agent 식별자는 backend와 frontend가 같은 문자열을 쓴다:
`chairman`, `group_super`, `k_super`, `meeting`, `news`, `advisory`
(frontend: `src/types/agent.ts`의 `AgentId`, backend: 각 agent 모듈의 `AGENT_ID`와 각 system `registry.py`의 `allowed_agents`).

---

## 3. 핵심 개념

### 3.1 Super Agent

Super Agent는 단순 workflow router가 아니다.
자연어 요청을 이해하고, **어떤 전문 Agent에게 무엇을 맡길지 스스로 판단**하며, 전문 Agent에게 **자연어로** 업무를 위임한다.

```text
K Electronics Super
    ├─ delegate_to_meeting_agent(task: str)
    ├─ delegate_to_news_agent(task: str)
    └─ delegate_to_advisory_agent(task: str)
```

- 별도의 중앙 Planner / Router 노드가 판단을 대신하는 구조는 기본 architecture로 두지 않는다. **Agent 자체가 판단 주체**다.
- 위임은 LLM의 실제 tool calling으로 일어난다. 위임 문장(`task`)은 LLM이 작성하므로 실행마다 달라질 수 있다.
- Super Agent는 직접 분석하거나 답을 지어내지 않는다 (K Super system prompt 규칙).

**Current implementation** — `backend/app/runtime/agent_core.py`(Super core) + `backend/app/systems/k_electronics/agents/k_super.py` · `souls/k_super.md`(정체성)
- Phase 1(2026-10-12)에서 Specialist와 같은 방식으로 **공통 super core**를 두었다: `agent_core.SuperAgent(agent_id, display_name, system_prompt, tools)`,
  `build_super_graph(spec)`(LangGraph `StateGraph(MessagesState)`, 노드 `model` / `tools`), `run_super(spec, graph, request, invocation=...)`.
  `k_super.py`에는 `AGENT_ID` · `IDENTITY` · Registry 조회 · `SPEC` · `build_k_super()` · `run_k_super()`만 있다.
- 호출 맥락(invocation)은 `"a2a"`(다른 Agent System의 Super Agent가 보낸 요청, 기본값) | `"direct"`(사용자 직접 대화)이며 `agent_core.SUPER_INVOCATION_CONTEXT` 한 문단으로 모델에게 알린다.
  근거 검사(위임 1회 이상)는 `a2a`에서만 한다. API: `POST /api/a2a/run`이 `a2a`, `POST /api/agents/k-super/run`이 `direct` (Phase 4).
- Registry가 허용한 Capability: Skill `specialist_delegation`(위임 지침), Tool `delegate_to_meeting_agent`, `delegate_to_news_agent`, `delegate_to_advisory_agent`. Skill은 `backend/app/library/skills/`, 위임 Tool은 `backend/app/systems/k_electronics/tools/`에 있다 ([4장](#4-capability-registry)).
- `tools → model` 루프. 위임 결과(`ToolMessage`)를 받은 모델이 다시 판단해 다음 위임을 결정한다. 위임 순서와 `task` 문장은 모델이 정한다.
  Skill이 "한 번에 하나의 전문 에이전트에게만 위임하고 결과를 받은 뒤 다음을 판단"하도록 지시하므로 현재 scenario에서는 Meeting → News → Advisory가 **순차**로 일어난다 (병렬 위임 없음).
- **이전 결과의 전달은 모델의 판단이다.** Skill이 "앞서 받은 결과 중 이번 업무에 필요한 사실이 있으면 위임 문장에 담으라"고 지시할 뿐,
  Meeting / News 결과를 추출해 고정 template에 끼워 넣는 코드는 없다. Advisory 위임 `task`에 회의 기준과 외부 리스크가 어떻게 들어가는지는 실행마다 다를 수 있다.
- **종료 조건은 모델의 판단이다.** `tools` 노드 뒤에는 무조건 `model`로 돌아가는 엣지만 있다 (`graph.add_edge("tools", "model")`).
  매 `model` 턴에서 모델은 원 요청과 지금까지 받은 전문 Agent 결과를 보고 (a) 위임 Tool을 호출하거나 (b) Tool 호출 없이 최종 응답을 쓴다.
  (b)이면 `route_on_tool_calls`가 `END`로 보내고, 그 응답이 `run_k_super()`의 반환값이자 `agent_end(k_super).response`(Step 6)다.
  "등록된 위임 Tool을 모두 호출했는가"를 보는 코드는 없다. Registry의 Tool 목록은 checklist가 아니며, 요청에 따라 일부 전문 Agent만 쓸 수 있다
  (`tests/test_agents.py`: 회의 결정사항만 묻는 요청은 Meeting 위임 한 번 뒤 바로 답한다).
- 종합은 K Super LLM이 자기 message history(원 요청 + 위임 `ToolMessage`들)를 보고 쓴다. 별도 Synthesis Tool / Agent, 결과 aggregation 구조, 고정 template은 없다.
  어떤 항목을 어떻게 쓰는지는 실행마다 다를 수 있다. 출력 형식 규칙(한국어, 마크다운 없이 줄바꿈과 "- " 목록)은 `IDENTITY`(SOUL 파일 `souls/k_super.md`)에 있다.
- 남은 검사는 근거 검사 둘뿐이다: 위임 Tool을 하나도 호출하지 않고 응답하면(K Super가 스스로 지어낸 답) `AgentError("k_super", ...)`,
  최종 응답이 비어 있으면 `AgentError`. mock으로 대체하지 않는다.
- **대화 기억 (2026-11-21, 2026-12-07 2-Tier 개선, `runtime/memory.py` · `library/workflows/memory/`).** Super Agent는 사용자와의 직접 대화를 사용자별로 계속 기억한다.
  `SuperAgent(…, memory=MEMORY)`(system의 `__init__.py`: `SuperAgentMemory(MemoryStore(MEETING_STORE))`, 그 system의 schema 안 `mem_*` 테이블)이면
  `run_super`가 `direct` 호출에서만 (1) 시작할 때 **2-Tier**로 기억을 불러온다:
  - **Tier 1 (상시 지시 · 선호, `mem_preferences`)**: `extractor.py`(`MEMORY_EXTRACT_PREFERENCES=llm|rule|off`)가 대화에서 추출해 최신 상태로 유지(충돌 시 `superseded`, 철회 시 `revoked`)하는 사용자 규칙·선호를 주제 유사도와 무관하게 `[사용자 지시 · 선호]` 블록으로 항상 주입한다.
  - **Tier 2 (에피소드 대화, `mem_turns` · `mem_chunks` · `mem_embeddings`)**: 현재 요청(짧은 문장이나 "그 회사 · 아까 · 해당" 같은 지시어가 있으면 `[이전 대화]`의 직전 실질 발화로 보강)과 가까운 과거 대화를 OpenAI 임베딩 + pgvector 코사인(주, Tier 1 활성 시 기본 0.36 · 비활성 시 0.30)과 pg_trgm 낱말(보조)로 찾아 RRF + 시간 감쇠(`MEMORY_RECENCY_DAYS`, 기본 30일)로 합쳐 최대 4개를 오래된 것부터 시각과 함께 `[관련 과거 대화]`로 붙인다.
  (LangGraph `config["configurable"]["memory_context"]` — state에 넣지 않음), (2) `agent_end` 뒤에 현재 요청 · 최종 응답 · 위임/A2A한 내용을 `run_id`당 한 번 저장·임베딩하고, 상시 지시·선호 변경 사항을 추출해 반영한다.
  요청에 gateway가 붙인 `[이전 대화]`에 이미 있는 대화는 주입하지 않는다(최근 대화와 중복 방지). 문단은 "지금 요청과 다르면 지금 요청, 과거 지시끼리 다르면 최근 것,
  회사 데이터의 근거로 쓰지 말고 필요하면 다시 위임"을 알린다. 조회는 기존 이벤트 `tool_start` / `tool_end`(tool `recall_conversation_memory`, `args.auto = true`, `result`에 `memories` · `preferences`)로
  보고되며 모델이 부르는 Tool이 아니다 (위임 Tool 목록 · 근거 검사 · A2A는 그대로). 기억·추출이 실패하면 기억 없이 답한다.
  누구의 기억인가: principal의 email(gateway 서명). principal이 없으면(로컬 UI) `MEMORY_ANONYMOUS_USER`를 줄 때만. A2A run(`origin = "a2a"`)은 읽지도 쓰지도 않는다 —
  배포에서는 사용자가 Group Super와만 대화하므로 Group의 기억만 쌓인다. 임베딩 제공자는 `MEMORY_EMBED_PROVIDER`(openai | ollama | none)로 바꾸고, 벡터는 모델별 행
  (`mem_embeddings(chunk_id, model)`)이라 모델을 바꾸면 `python -m app.library.workflows.memory.reembed --schema grp`가 새 모델의 벡터를 채운다 (그 전에는 낱말로만 찾음).

### 3.2 Specialist Agent

Meeting / News / Advisory Agent는 함수가 아니라 **각각 독립된 conversational Agent**다.

```text
자연어 요청 수신
    ↓
요청 이해 (LLM)
    ↓
허용된 capability/tool 중 필요한 것 선택 (LLM tool calling)
    ↓
Workflow Tool 실행
    ↓
결과 해석 (LLM)
    ↓
자연어 응답
```

같은 Agent core가 두 경로에서 쓰인다:

```text
Super Agent → Specialist Agent   (delegation)
User        → Specialist Agent   (직접 대화)
```

**Current implementation** — `backend/app/runtime/agent_core.py` + `backend/app/systems/k_electronics/agents/{meeting,news,advisory}.py` (Group도 같은 core: `systems/group/agents/`)
- 세 Agent는 `runtime/agent_core.py`의 **공통 specialist core** 하나를 쓴다: `Specialist(agent_id, display_name, system_prompt, tools)` 값 객체,
  `build_specialist_graph(spec)`(LangGraph `StateGraph(MessagesState)`, `model ⇄ tools` 루프), `run_specialist(spec, graph, task, invocation=...)`.
  Agent 파일에는 `AGENT_ID` · `IDENTITY` · Registry 조회(`SYSTEM_PROMPT`, `TOOLS`) · `build_*_agent()` · `run_*_agent()`만 있다.
  `IDENTITY`의 본문은 SOUL 파일(`systems/<system>/souls/<모듈 이름>.md`)이고 `runtime/souls.load_soul(__file__)`이 import 시점에 읽는다 (2026-11-27, 내용 변경 없이 코드 문자열에서 옮김).
- Registry가 허용한 Capability:
  - Meeting: Skill `meeting_context_analysis`(조회·정리 · 브리핑 지침), `meeting_minutes_writing`(transcript → 초안 → 확정 지침), `meeting_follow_up`(진행 추적 · 갱신 · 일정 지침),
    Tool `run_meeting_context_retrieval`, `save_meeting_minutes`, `run_action_item_tracking`, `update_action_item`, `run_meeting_schedule` ([3.3](#33-workflow-tool)).
  - News: Skill `news_briefing`(뉴스 브리핑 · 기업 리스크 보고 지침, 응답 형식), Tool `run_news_briefing`(뉴스 Tool 하나: 주제 동향 브리핑, `company`를 주면 그 기업 기사만, `purpose="risk"`면 기업 리스크 `company_risk`까지), `manage_news_watchlist`(사용자별 관심 목록과 일간 · 주간 브리핑). News Agent는 외부 뉴스만 다루며 회의 저장소 · 기업 검토 자료를 읽지 않는다 (둘을 잇는 일은 결과를 함께 가진 Super Agent의 몫).
  - Advisory (2026-11-22 재설계): Skill `mna_feasibility_review`(스스로 조사 → Tool로 계산 → 직접 판단 → 기록 · 보고서), `enterprise_knowledge`(지식 그래프를 근거별로 읽는 지침),
    Tool `query_enterprise_kg` · `run_mna_review`(사실 · 수치만, 권고 없음) · `record_advisory_opinion` · `add_advisory_details`(판단 검증 · 저장 · 보고서 참조, 두 번에 나눠 기록) · `lookup_advisory_reviews`(저장된 이전 판단),
    `ask_meeting_agent` · `ask_news_agent`(미팅 · 뉴스 Agent에 대한 **조회 전용 위임** — Specialist가 다른 Specialist를 부르는 유일한 경로, 3.4).
    최종 권고는 Advisory LLM이 정한다. K와 Group의 경영자문 Agent는 같은 Skill · Tool factory · workflow를 쓰고, SOUL 파일(정체성)과 Agent 파일의 재귀 한도(40)만 다르다.
- **호출 맥락(invocation)** 은 `"delegation" | "direct"` 두 가지다. 같은 그래프가 쓰이고, 호출 맥락은 LangGraph `config["configurable"]`로 실행마다 전달된다 (state에 넣지 않는다).
  - 모델에게는 system context 끝에 한 문단(`agent_core.INVOCATION_CONTEXT`)으로 알려 준다: delegation이면 "슈퍼에이전트에게 돌아가는 보고이므로 Tool 결과에 근거하라", direct면 "인사·개념 질문에는 Tool 없이 답하고 데이터가 필요한 업무면 Tool을 쓰라".
  - delegation(`delegate_to_*` Tool 안, 기본값)에서 Workflow Tool 없이 답하면 `AgentError(agent_id, ...)`. 데이터에 근거하지 않은 보고서가 K Super에 올라가면 안 되기 때문이다.
  - direct(`POST /api/agents/{meeting,news,advisory}/run`)에서는 이 검사를 하지 않는다. Tool 호출 여부는 모델이 Skill 지침에 따라 결정한다.
    예: 경영자문 탭에서 "earn-out이 뭐야?"는 Tool 없이, "뉴로엣지 인수를 CTO 관점에서 검토해줘"는 `run_mna_review`로 계산한 뒤 답한다 (`tests/test_agents.py`).
- 전문 Agent는 Tool 호출이 항상 강제되는 함수형 Agent가 아니라 독립적으로 대화 가능한 conversational Agent다. 위 검사는 delegation 경로의 보고 품질 보호 장치일 뿐이다.

### 3.3 Workflow Tool

Workflow Tool은 **Agent가 아니다**.
전문 Agent가 실제 업무를 수행하기 위해 사용하는 **고정적이거나 반고정적인 업무 절차**이며, Registry 관점에서는 **Tool Capability**다 ([4장](#4-capability-registry)).

```text
Meeting Agent   → run_meeting_context_retrieval · save_meeting_minutes · run_action_item_tracking · update_action_item · run_meeting_schedule
                  · manage_mail_outbox · run_task_requests (K만) · correct_transcript · run_decision_review (Group만)
News Agent      → run_news_briefing · manage_news_watchlist
Advisory Agent  → query_enterprise_kg · run_mna_review · record_advisory_opinion · add_advisory_details · lookup_advisory_reviews (+ ask_meeting_agent · ask_news_agent: 조회 전용 위임)
```

- Agent는 **어떤** capability를 쓸지 판단한다. 선택된 Tool **내부**의 반복적·결정적 절차는 LLM 자유 추론에 맡기지 않는다.
- `run_mna_review` 내부에는 `기업 데이터 → 현금흐름 전망 DCF · 민감도 → 가격 대비 가치 → 고객 · 계약 · 기술 · 인력 지표 → 시나리오 재계산 → 회의 기준 대조` 계산이 캡슐화되어 있다.
  권고는 계산하지 않는다 (판단은 Agent). 이 내부 단계를 Agent-visible Tool 여러 개로 쪼개지 않는다.
- Workflow Tool은 데이터 경계이기도 하다. Agent는 fixture / DB를 직접 만지지 않는다.

**Current implementation** — Agent-visible Tool과 내부 workflow를 분리한다.
- **회의 저장소 (2026-10-27).** 미팅 Tool 다섯 개는 Postgres 회의 저장소를 쓴다. `library/workflows/meeting_store.MeetingStore(schema, seed)`가 system마다 하나 있고
  (`systems/<system>/__init__.py`의 `MEETING_STORE`: K는 schema `kelec`, Group은 `grp`), 연결은 `MEETINGS_DATABASE_URL`이다. 처음 쓸 때 schema(`meeting_schema.sql`, 테이블 15개)가 없으면 만들고,
  회의가 하나도 없으면 그 system의 `data/meetings.json`으로 채운다 (`MEETINGS_SEED_MEETINGS=0`이면 예시 회의 없이 빈 채로 시작하고 임직원 연락처만 넣는다 — 2026-11-04).
  fixture의 Action Item은 마지막 진행 메모(`note` → `action_item_updates`)를, 연락처는 주소를 바꿔 넣을 환경변수(`email_env`, 예: `DEMO_MAIL_KELEC_CFO`)를 가질 수 있다 —
  fixture 주소는 배달되지 않는 `example.com`이고, 시연은 팀이 관리하는 주소를 환경변수로 넣는다 (2026-11-18, 최종 시나리오 02). seed는 빈 schema에서만 돌므로 이미 채워진 저장소에는 반영되지 않는다. 배포에서는 system마다 DB role이 따로라 Group은 K의 schema를 읽을 수 없다.
  Tool factory는 `path` 대신 store를 받는다: `make_<tool>(store)`. workflow 함수는 `store`와 `viewer`를 인자로 받는 함수이고 LLM 없이 테스트한다 (`tests/test_meeting_records.py`, 테스트 DB 필요).
- **요청자(viewer).** 모든 미팅 workflow는 `Viewer(email, name, groups, clearance, can_write)`로 거른다. Tool은 이를 모델 인자가 아니라 run에서 읽는다
  (`library/tools/meeting_access.current_viewer()` ← `RunContext.principal` · `origin`, [6장](#6-backend와-frontend의-책임)). 등급 규칙은 gateway `shared/access.py`와 같다:
  `classification <= clearance AND (allowed_groups IS NULL OR 겹침)`을 SQL 안에서 먼저 적용하므로 볼 수 없는 회의는 읽히지도 않는다.
  principal이 없는 요청(로컬 UI · 테스트)은 `MEETINGS_ANONYMOUS_CLEARANCE`(배포 0, 로컬 예시 4)를 쓴다. 다른 system의 A2A 요청으로 시작된 run(`origin = "a2a"`)은 읽기만 한다 — 예외는 업무 요청 접수(`submit`, 11장 18번)와 기존 할 일의 리마인더(`remind`, 11장 21번)뿐이다.
- `run_meeting_context_retrieval(query, topics, meeting_id?, date_from?, date_to?)` → `library/workflows/meeting_context_retrieval.retrieve_meeting_context`:
  열람 가능한 회의 중 **확정 회의록**만(id로 한 회의를 볼 때는 초안 포함) 키워드 점수(topic 3점, title 2점, decision 1점, 절대/상대 threshold)와
  **의미 검색(임베딩 + pgvector 코사인, `meeting_embeddings.py`, SQL 안에서 `VISIBLE` 권한 필터 선적용)**을 RRF로 합쳐 고른다 (2026-12-07 추가; 임베딩 미설정 · 장애 시 키워드 단독 폴백).
  확정·정정(`save_meeting_minutes`) 시 자동 임베딩하며 미임베딩 확정 회의는 조회 시 지연 임베딩한다 (`python -m app.library.workflows.meeting_embeddings --schema grp` 일괄 실행 가능).
  반환 dict의 기존 key(`matched`, `meetings[].id · date · title · decisions[{speaker, statement}] · open_action_items[{text, owner}]`)는 유지하고
  `summary`, 결정의 `ref`(예: `MTG-2026-09-15-D1`) · `kind`, `open_issues`, Action Item의 `id · due · status · overdue_days`, 검색 메타정보(`search`)를 더했다 (frontend 렌더 · gateway 감사로그 호환).
- `save_meeting_minutes(title, date, summary, decisions?, action_items?, attendees?, topics?, body?, classification, location?, meeting_id?, finalize, correction_reason?)` → `meeting_minutes.save_minutes`:
  처음엔 초안, `finalize=true`면 확정하되 담당 · 기한이 빠진 Action Item이 있으면 확정하지 않고 `warnings`로 알린다. 확정본은 `correction_reason`이 있을 때만 정정되고
  이전 버전은 `minutes_revisions`에 snapshot으로 남으며, 기존 Action Item은 지우지 않는다. 결정은 `decision | resolution(outcome · 찬반 수 · dissents) | criterion | opinion | issue`,
  이전 결정을 바꾸면 `supersedes`, 쟁점을 해결하면 `resolves`(ref). 사람 · 조직 이름은 디렉터리(`people` · `org_units`)에서 찾고 없으면 등록해 `new_directory_entries`로 알린다.
- `run_action_item_tracking(query?, owner?, status?, due_before?, due_within_days?, overdue_only, meeting_id?, mine)` → `action_items.track_action_items`: 회의를 가로질러
  지연 일수 큰 순 → 기한 순, 같은 범위의 상태별 건수(`summary`)와 기준일(`as_of`, 요일 포함 — 모델은 오늘 날짜를 모른다)을 준다. 조회만 한다.
- `update_action_item(item_id, status?, note?, due?, owner?, remind?)` → `action_items.update_action_item`: 변경마다 `action_item_updates`에 누가 · 언제 · 이전/새 상태 · 메모를 남긴다. 모르는 id면 `candidates`. `remind=true`는 담당자에게 지금 리마인더(진행 상황 확인) 메일을 보낸다 — 사용자가 시켰거나 대화에서 담당자 확인 의사를 밝혔을 때(11장 22번) (`outbox.queue_nudge_mail`: 확정된 회의록의 열린 할 일 · 사람 담당 · 확정 권한, 할 일마다 하루 한 번, 매일 아침 기한 알림과 별개).
  A2A run은 `remind`만 쓸 수 있다: `status` · `due` · `owner` · 리마인더 없는 `note`는 거부하고, 할 일 행은 바꾸지 않으며, 이력에 "리마인더 메일 (다른 Agent System 요청)"을 남긴다 (11장 21번).
- `run_meeting_schedule(action = list | draft | create | update | cancel, ...)` → `meeting_schedule.meeting_schedule`: 외부 캘린더 동기화 없는 사내 일정.
  `draft`(2026-11-04)는 저장 · 메일 없이 예약 요청을 점검한다: 같은 주제의 지난 회의에서 참석자 · 장소 · 이어지는 안건을 채우고(assumed), 빠진 것(missing: title · date · start · attendees), 여러 사람에 맞거나 기록에 없는 이름(unclear, 후보), 겹치는 회의(conflicts)를 돌려준다. 끝 시각이 없으면 1시간. Skill은 complete면 바로 create, 아니면 빠진 것만 묻고 화면이 예약 양식을 띄운다 (gateway `schedule_form` 카드, 관제의 '+ 회의 예약'과 같은 양식 → desk `schedule` create).
  `create`의 `carry_over_from`은 이전 회의의 보류 안건과 미결 쟁점(`issue`)을 새 회의 안건으로 이월한다. 시각은 한국 시간이며 `list`는 `today`(요일 포함)를 준다.
  예약된 회의의 회의록은 같은 id로 `save_meeting_minutes`에 쓴다.
- **회의 후속 기능 (2026-10-28, 11장 결정 14~19).**
  - **schema migration.** `meeting_schema.sql`이 version 1이고, `library/workflows/meeting_migrations/NNN_name.sql`을 `MeetingStore`가 처음 연결할 때 순서대로 적용해
    schema마다 `schema_migrations`에 남긴다 (`002_delivery_and_review.sql`: `transcripts.source_ref`, `compliance_flags`, `outbox`, `task_requests`; `003_outbox_reject_without_address.sql`: 주소 없는 메일도 반려 가능; `004_autonomous_mail.sql`: `staff_directory`, 승인 대기 메일을 발송 대기로; `005_attendance.sql`: 회의별 목소리 라벨 `people.speaker_meeting_id`, 출석 확인 `checkin_sessions` · `checkin_attendees`, `meeting_participants.checked_in_at`; `006_decision_watch.sql`: 결정의 전제 · 조건 `decision_premises`, 그 전제를 흔든 기사 · 보고 `premise_signals`, 메일 종류 `alert`; `007_subjects.sql`: 회의 주제 `meetings.subject`; `008_meeting_embeddings.sql`: 확정 회의록 임베딩 `meeting_embeddings`). 적용된 파일은 고치지 않고 다음 번호를 추가한다.
  - **확정 권한.** 회의록 확정 · 정정, Compliance 검토, 메일 재발송 · 취소 · 주소 정정, 업무 요청 접수는 `meeting_store.can_confirm`: 그 회의의 의장 · 간사(참석자 role, `people.email` = 요청자 email)
    또는 `MEETINGS_CONFIRM_GROUPS`(기본 `secretary,executive`, 로컬 데모는 `*`) 그룹. 참석자 판단은 그 호출의 참석자 변경 **전** 상태로 한다. 권한이 없으면 초안으로 저장하고 `warnings`로 알린다 (정정은 거부).
  - **Compliance.** `compliance.py`의 결정적 규칙(미공개 중요정보 · 담합 · 부정청탁 · 회계 부정 · 기록 은폐 · 부당노동행위 · 개인정보)이 회의록 요약 · 본문 · 결정과 연결된 transcript 발언을 검사해
    `compliance_flags`(open)를 만든다. open이 있으면 확정하지 않는다. `save_meeting_minutes(flag_reviews=[{id: "CF-n", status: cleared | acknowledged, note}])`로 확정 권한자가 검토한다
    (acknowledged는 조치 내용 note 필수). 문장을 고쳐 다시 저장하면 그 open 항목은 다시 검사되어 사라진다. 판정이 아니라 검토 요청이다.
  - **transcript.** speech-service가 회의 녹음(화자 라벨 transcript)을 30일 보관하며 id를 텍스트 첫 줄(`[transcript_id: TR-…]`)에 붙인다. 모델은 `save_meeting_minutes(transcript_id=)`로 id만 넘기고
    `transcripts.py`가 내부망(`SPEECH_SERVICE_URL`, Bearer `SPEECH_API_KEY`)으로 가져와 `transcripts` · `transcript_segments`에 복사한다(만료 `MEETINGS_TRANSCRIPT_RETENTION_DAYS`, 기본 365일).
    결정 · Action Item의 `source_time`("03:15")이 그 발언에 연결된다. 가져오지 못하면 경고만 하고 저장은 한다.
  - **메일 발송함.** `outbox.py`: 확정 · 정정 → 참석자 회의록 메일 + 사람 담당자 업무 배정 메일, `run_meeting_schedule` create · update · cancel → 참석자 안내 메일, 매일 아침 → 기한 알림
    (D-3 · D-1 · 당일 · 경과 다음 날부터 매주, 아직 안 보낸 이전 알림은 대체). **Agent가 주소를 스스로 찾아 승인 없이 바로 보낸다** (2026-10-30, 11장 17번):
    `approved`(`approved_by = 'agent'`)로 쌓이고 배경 작업이 발송한다. 받는 주소는 `people.email` → gateway 디렉터리(`DIRECTORY_URL`, Bearer `INTERNAL_API_KEY`)에서 이름이 정확히 한 명인
    로그인 등록 이메일 → 임직원 · 외부 연락처 `staff_directory`(system fixture `data/meetings.json`의 `directory`로 seed; 이름이 같고 직함이 맞는 한 명, 이름 없이 역할로만 기록된 사람은
    "외부 자문위원 (OO회계법인)"처럼 그 기관에서 그 역할을 가진 한 명) 순으로 찾고, 찾은 주소는 `people.email`에 남긴다. 주소를 추측하지 않는다: 아무 데서도 못 찾으면 `needs_address`로 두고
    매일 아침 다시 찾는다. 목소리가 등록되지 않은 발언자("화자 A" · "화자 B" …, 예전 변환본은 "미확인 화자 N")에게는 메일을 만들지 않고, 그런 라벨이 담당인 할 일은 실제 담당자를 정해야 확정된다. 사람은 실패한 메일 다시 보내기(`resend`) · 안 보낸 메일 취소(`reject`) · 주소 정정(`set_address`, 바로 다시 보냄)만 한다.
    부서 담당 Action Item은 주소가 없어 배정 메일을 만들지 않고 그렇게 알린다.
  - **메일로 진행 보고 (2026-11-04, `mail_actions.py`).** 업무 배정 · 기한 알림 · 리마인더 메일은 HTML로도 보내고 **완료 · 진행 중 · 막힘** 버튼을 붙인다 (텍스트 본문에는 같은 링크).
    버튼은 gateway의 로그인 없는 화면 `MEETINGS_ACTION_URL/<token>?s=<상태>`를 연다 (Group만 이 값을 가짐; 없거나 `PRINCIPAL_SIGNING_KEY`가 없으면 버튼 없이 보냄).
    token = 할 일 id · 받는 사람(person id) · 만료(30일) + `PRINCIPAL_SIGNING_KEY`에서 파생한 키의 HMAC — 회사 계정이 없는 외부 담당자도 쓸 수 있게 하려는 것이다.
    링크를 여는 것(GET)은 할 일을 보여 주기만 하고(회사 메일의 보안 검사가 링크를 미리 열기 때문, RFC 8058의 원클릭 구독 취소와 같은 이유), 화면에서 '보내기'(POST)를 눌러야
    gateway → `POST /api/mail-action {token, status, note}` → `mail_actions.act`가 상태를 바꾸고 `action_item_updates`에 그 담당자의 이메일로 "메일로 보고: 메모"를 남긴다.
    막힘은 메모(이유)가 있어야 하고, 할 일의 담당이 바뀌면 이전 담당자의 링크는 쓸 수 없다. 관제의 활동에는 상태 변경과 메일 보고가 "진행 보고 — 누가: 상태 · 할 일 (메일) — 메모"로 보인다.
    회신 메일을 읽어 반영하는 것(메일 수신)은 아직 없다.
  - **출석 확인 · 참석자 확인 (2026-11-03, `attendance.py`).** 녹음만으로는 말하지 않은 참석자를 알 수 없다. 회의지원 채팅에 녹음을 올리면 화면이 출석 확인(`CHK-…`)을 열고
    30초마다 바뀌는 코드(HMAC)를 담은 QR을 띄운다. 참석자가 휴대폰으로 찍으면 gateway가 로그인 계정(이메일 · 이름 · Keycloak id)으로 출석시킨다 (지금 코드와 직전 3개까지 유효, 3시간 뒤 마감).
    회의록 요청 문장에 그 코드가 들어가고 `save_meeting_minutes(checkin_code=)`가 받는다 (없으면 같은 사람이 12시간 안에 연 출석 확인). 출석한 계정은 말하지 않았어도 참석자(`attended`, `checked_in_at`)가 되고,
    모델이 이름으로만 적은 같은 이름의 사람은 그 계정으로 합친다. 저장 결과의 `attendance`(출석 · 발언 여부, 이름 모를 목소리, 말하지 않은 참석자, 목소리 하나 · 조용한 출석자 하나일 때의 추정)를 보고 모델이 사용자에게 묻는다.
    목소리 라벨("화자 A")은 그 회의 안에서만 한 사람이다 (`people.speaker_meeting_id`; 005가 기존에 공유되던 라벨을 회의마다 나눴다). 회의 카드에서 라벨의 이름을 정하면(`assign`) 그 회의의 발언 · 발언자 · 담당 · 참석자와
    회의록 글의 라벨이 그 사람으로 바뀌고, 그 사람이 출석할 때 목소리 학습에 동의했으면 speech-service가 그 목소리를 voiceprint로 익힌다(`transcripts.learn_voice`). 확정된 회의록은 정정으로만 바꾼다.
    담당이 없는 '각자' 할 일은 참석자마다 한 건으로 나눈다(`split`). `recall`은 이번 참석자들이 이전 회의에서 맡아 아직 열린 일과 같은 사람들이 있던 회의의 미결 쟁점이다 (저장 결과와 회의 카드). 이 회의의 주제(`meetings.subject`)로 열린 이전 회의가 있으면 그 주제 안에서만 찾는다.
  - **녹음 변환본 교정 (2026-11-03, `transcript_correction.py`, `library/tools/correct_transcript.py`).** 음성 인식은 용어 · 이름을 잘못 듣고("에젠드")
    한국어 띄어쓰기를 깨뜨린다. Group의 `/api/agents/meeting/run`은 Meeting Agent가 요청을 읽기 전에 `TRANSCRIPT_CORRECTION.prepare`를 돌린다:
    요청의 `[현재 요청]` 부분에 있는 변환본 줄(`[mm:ss] 화자: …`)만 ① 고정 치환(`data/transcript_glossary.json`의 replacements) ② 모델 교정
    (30줄씩 · 앞뒤 3줄 맥락 · 용어와 이름 목록 = 이 녹음의 출석자 + 임직원 디렉터리, 고친 줄만 JSON으로)으로 고치고, 변환본 뒤에 "[자동 교정] …"을 붙인다.
    문장을 다시 쓴 교정(원문 글자의 60% 미만이 남거나 길이가 30% 넘게 바뀜)은 버린다. 모델 호출이 실패하거나 답을 읽을 수 없는 구간은 치환만 남기고
    "[자동 교정 실패] …"로 알리며, Skill은 그때 `correct_transcript(transcript_id)`를 한 번 불러(speech-service에 보관된 원문을 다시 교정) 그 결과로 쓰게 한다.
    교정 단계는 `correct_transcript`의 tool_start / tool_end(`args.auto = true`)로 보고된다 (새 이벤트 타입 없음; gateway는 고친 줄 수 · 예 · 실패 구간을 단계에 표시).
    원래 변환본은 speech-service와 `transcript_segments`에 그대로 남는다. `TRANSCRIPT_CORRECTION=0`이면 자동 단계를 끈다 (Tool은 남음).
    Super Agent 위임 경로(`run_meeting_agent`의 delegation)에는 변환본이 오지 않으므로 이 단계가 없다.
  - **배경 작업.** `jobs.start_meeting_jobs`(app lifespan, `MEETINGS_BACKGROUND_JOBS=1`일 때만): 매분 발송 대기 메일을 SMTP(`SMTP_*`, 미설정이면 대기)로 발송(5회 실패하면 failed,
    발송 대기가 된 지 3일이 지난 메일은 늦게 보내지 않고 failed — 메일 서버를 나중에 설정했을 때 지난 안내가 한꺼번에 나가지 않도록),
    매일 `MEETINGS_DAILY_HOUR`(9시 KST)부터 기한 알림 · 주소 재조회 · 만료 transcript 삭제, system이 결정 감시를 주면 `MEETINGS_WATCH_INTERVAL`(600초)마다 새 기사 대조 (시작할 때 한 번 먼저),
    system이 관심 목록 브리핑을 주면 `NEWS_BRIEFING_INTERVAL`(600초)마다 할 때가 된 브리핑 만들기(`news_watch.run_due`). schema별 advisory lock.
  - **결정 감시 (2026-11-03, `decision_watch.py`, Tool `run_decision_review` · Skill `decision_review`, Group).** 회의록의 결정(결정 · 의결 · 기준)에 회의에서 밝힌 전제 · 조건을
    `save_meeting_minutes`의 `decisions[].premises`(kind premise | condition, `review_when`, `watch` 단어)로 남긴다. 배경 작업이 system 뉴스 저장소(데이터 파일로 등록된 기사와 피드로 모은 기사, 조회 기간의 최신 300건 — 2026-11-21; 저장소가 없으면 `data/news.json`)의 새 기사를
    `watch` 단어로 거른 뒤 system의 chat model에게 전제마다 broken · at_risk · none을 묻고(전제 × 기사 한 번씩, 모델 오류면 at_risk · 단어 일치), 흔들린 전제는 상태를 바꾸고
    그 회의 참석자에게 `alert` 메일을 (결정 · 기사마다 한 번) 보낸다. `run_decision_review(query, topics, decision_ref)`는 질문 · 새 계획과 관련된 결정을 하나씩 점수 매겨
    근거 발언 · 전제 상태 · 들어온 신호를 주고, 계획의 금액(조 · 억)을 결정 금액과 코드로 비교해 넘으면 `conflicts`, 전제가 흔들렸으면 재검토 회의안을 붙인다. 이후 결정이 이전 결정을 대신하면(`supersedes`) 이전 결정의 신호는 더 세지 않는다.
  - **주제와 관제 (2026-11-03, `subjects.py`, `meeting_control.py`).** 회의마다 주제(`meetings.subject`, 예: 천안 신공장 · 뉴로엣지 인수)가 있다: 저장할 때 Agent가 준 이름, 이어지는 회의(carry over)의 주제,
    쓰고 있는 주제와 회의명 단어 일치, 아니면 회의명에서 '회의 · 검토 · 준비' 같은 말을 뺀 것 순서. 007 전에 저장된 회의는 관제를 처음 열 때 같은 규칙으로 정한다 (`fill_missing`, 오래된 회의부터).
    `meeting_control.control()`은 회사의 모든 회의를 한 화면으로: 주제마다 상태(alarm 이상 · warn 주의 · ok, 이유 · 지금 유효한 결정 · 다음 회의), 회의 목록(진행 중 · 기록 대기(지난 날짜에 예약된 채 회의록이 없음) · 예정 · 완료, 녹음 · 회의록 · 결정 · 분공 진행 · 메일),
    담당자별 할 일(같은 email · 이름은 한 사람, 소속은 `staff_directory`, 할 일마다 마지막 기록 — 메일 보고 · 리마인더 등), 날짜별 활동(녹음 → 초안 → 확정 · 결정 변경 · 신호 · 메일 · 진행 보고)을 준다.
  - **업무 요청 (A2A).** `run_task_requests`(K): 다른 system의 A2A run은 `submit`만 할 수 있고(`task_requests` pending, 요청한 system = run의 `caller`),
    K의 확정 권한자가 `accept`(담당 · 기한 필수, 지정 회의 또는 따로 만든 접수 기록에 Action Item 생성 + 배정 메일) · `reject`한다. A2A `list`는 그 system이 보낸 요청과 연결된 Action Item 진행만 보여 준다.
- **News Agent의 데이터와 파이프라인.** News Agent는 외부 뉴스만 다룬다(회의 저장소 · 기업 검토 자료를 읽지 않음). 뉴스는 system의 뉴스 저장소 하나에 있다:
  system이 처음 쓸 때 `data/news.json`의 기사 · 사건 · 분석을 초기 데이터로 등록하고(`news/seed.py`), 언론사 RSS로 모은 기사가 같은 테이블에 쌓인다. 요청은 둘을 구분하지 않고 같은 검색 · 묶기 · 분석을 거친다(데모 모드 · 데모 구분 필드 없음).
  기본 조회 기간은 120일(`NEWS_LOOKBACK_DAYS`)이다. 시나리오 기사는 원래 날짜(2026-09-10 ~ 10-14) 그대로 저장된다.
- `backend/app/library/workflows/news/`: 뉴스 파이프라인(요청 시 수집 · 주기 수집 공용, Agent-visible 아님).
  `feeds.py` — 언론사 자체 RSS 2.0 / Atom / 뉴스 sitemap을 한 파서로 읽음(EUC-KR, 깨진 XML 허용, 추적 파라미터를 뺀 URL이 기사 identity), 기본 목록 `feeds.json`(언론사 29곳, 피드 36개). 검색 API(네이버 · Google 뉴스 등)는 쓰지 않는다.
  `fetch.py` — 자체 User-Agent, robots.txt(RFC 9309, protego; 4xx = 제한 없음, 5xx · 연결 실패 = 전체 불허), 시간 제한, 3MB 상한, host별 간격. 차단(401/403/429 등) · 봇 확인 페이지 · robots 불허는 우회하지 않고 상태로 기록.
  `extract.py` — trafilatura 본문(`deduplicate=False`: 문서 간 중복 제거 캐시가 다른 매체의 같은 통신사 문단을 지우므로) + 한국어 기사 공통 정제(저작권 문구, 기자 이메일 · 문단 끝 서명, 많이 본 뉴스, 등록 · 수정 시각 줄, 맨 위 제목 반복, 언론사 기계 요약과 그 안내문 등; 실측 178건에서 잔여물 85건 → 2건) → `content_level`(full ≥ 400자 / partial ≥ 150자 / snippet = 페이지·피드 설명 / title). "AI 학습·활용 금지" 고지는 `usage_notice`로 기록하고 그 기사는 LLM에 본문 앞부분만 넘긴다.
  `store.py` — `NewsStore(schema, seed=path, companies=path)`: system별 schema(K `kelec_news`, Group `grp_news`), `NEWS_DATABASE_URL`(없으면 `MEETINGS_DATABASE_URL`), `sql/NNN_*.sql`을 순서대로 한 번씩 적용하고 `schema_version`에 기록, 그 뒤 `seed` 파일을 프로세스당 한 번 반영(고정 키 upsert라 재시작 · 반복 등록해도 중복 없음), `companies`(`data/companies.json`)의 기업을 엔티티로 등록(`entities.py`). 테이블: `news_outlets`, `news_feeds`, `news_articles`(id = RSS 기사는 `art_` + 정규화 URL의 sha256, 등록 기사는 파일의 id; 출처 URL(링크 없는 등록 기사는 NULL) · 발견 · 수집 시각 · 수집 결과(등록 기사 `imported`) · 본문 · content_level), `news_mentions`(표면형 + KG가 채울 `entity_ref`), `news_events`(UUID) · `news_event_articles`(기사는 한 사건에 한 번 배정되고 유지), `news_article_analysis` · `news_event_analysis`(대상 · 분석기 버전별), `news_ingest_runs`, `news_article_embeddings`(기사 · 모델별 벡터, pgvector `public.vector`, 임베딩한 텍스트의 content_level — 본문을 새로 얻으면 다시 임베딩; `sql/003`), `news_entities`(기업 엔티티: KG와 같은 id `org:<정규화 이름>`, 이름 · 별칭 · 제외 이름 · 확인 낱말 · 동명 여부, 어디까지 태깅했는지) · `news_query_expansions`(질의별로 모델이 준 다른 표기, `sql/004`). pgvector 확장이 없으면 `StoreUnavailable`.
  다른 구성요소(Enterprise KG)가 읽는 인터페이스: `get_article(s)`, `get_event`, `events_for(surface | entity_ref)`, `provenance` — 안정 id, LLM · 네트워크 없음.
  `embed.py` — 의미 검색용 임베딩: 로컬 Ollama의 `embeddinggemma`(`NEWS_EMBED_MODEL`, `none`이면 끔; `NEWS_EMBED_URL`). 텍스트는 제목 + 본문 앞 500자(AI 이용 고지 기사는 첫머리 200자, 본문 없으면 요약). 모델의 검색용 프롬프트("task: search result | query: " / "title: none | text: ")를 붙인다. 실패하면 `EmbedUnavailable`, 60초 동안 다시 부르지 않음.
  `seed.py` — 초기 등록: 기사(파일 id · 날짜 · 매체 → 도메인 맵), 사건(`event` 키의 uuid5), 기사별 분석(`companies`의 각 이름을 대상으로, `method: imported`), 언급(`companies` → `news_mentions` 표면형). 등록 뒤에는 다른 기사와 같다(사건 유지, 같은 버전 분석 재사용).
  `pipeline.py` — `ingest()`: TTL(15분)이 지난 피드만 수집 → 모든 항목을 피드 데이터로 저장(같은 URL은 한 번) → 지금 필요한 기사(요청: 피드 제목 · 설명이 질의의 낱말 묶음을 필요한 만큼 맞춘 것, 남는 자리는 피드 텍스트가 질의와 의미가 가까운 것; 주기 수집: 전부)의 본문만 시간 · 건수 예산(요청 12초 · 15건) 안에서 가져옴 → 추출 결과 저장 → 벡터가 없거나 텍스트가 나아진 기사를 최신순으로 임베딩(8건씩, 요청 64건 · 3초, 주기 수집은 저장소 전체). 실패는 기록하고 계속, 예산을 넘긴 기사는 다음 실행으로 남김.
  `gather()`: 요청 하나 = 질의의 낱말 묶음(`expand.py`) → `ingest(묶음)` → 질의가 부른 엔티티를 새 기사에 태깅 → 저장소 전체를 두 방식으로 검색해 합침(이전 요청 · 주기 수집이 모은 기사 재사용): 키워드(묶음마다 그 낱말이나 다른 표기가 제목 · 설명 · 본문 또는 기사가 연결된 이름(`news_mentions`)에 있으면 맞음, 엔티티 묶음은 그 엔티티로 태깅된 기사만; 묶음 1~2개면 모두, 3개부터는 하나 빼고 맞으면 되는 기간 내 기사(`text.required`) — 단 질의가 엔티티를 부르면 그 엔티티(여럿이면 그중 하나)로 태깅된 기사만, 공백 · 가운뎃점 · 하이픈 무시("원·달러" = "원달러"), 맞힌 묶음이 많은 순(제목에서 맞으면 두 배) · 같으면 최신순)와 의미(질의 벡터와 코사인 유사도 상위 30건 중 0.35 이상 · 1위와 0.08 이내) → RRF(1/(60+순위) 합)로 순위. 질의어를 지우지 않는다. `widen=False`(기업 리스크)면 의미 검색은 키워드로 찾은 기사의 순서만 바꾸고 새 기사를 넣지 않는다. 기업 요청의 나머지 낱말(`focus`, 예: "삼성전자 HBM"의 HBM — 리스크 종류 낱말과 어느 뉴스에나 쓰이는 말(`expand.GENERIC`: 최근 · 이슈 · 소식 …)은 빼고)을 모두 가진 기사가 3건 이상이면 그 기사로 좁히고, 아니면 그 기업 기사 전부를 둔다(`search.focus` · `focused`). 임베딩 모델을 못 쓰면 키워드만(`coverage.search.mode = "keyword"`, 오류 · 안내문) → 중복 제거 → 질의어 언급 저장 → 사건 배정(`cluster.py`) → `freshness`(이번에 발견 · 본문 수집 · 재사용 건수) · `coverage`(`ok` / `partial` / `low`, `search`: 방식 · 낱말 묶음(`groups`, `groups_required`) · 키워드 / 의미 / 의미로만 찾은 건수 · 모델 · 이번에 임베딩한 수).
  `cluster.py` — 중복(같은 링크 · 같은 매체의 같은 본문 · 거의 같은 제목), 전재(다른 매체의 같은 본문 · 거의 같은 첫 문단 → `syndicated_from`, 첫 줄의 통신사 표기 "(서울=연합뉴스)"는 그 통신사의 보도로 셈)와 사건(질의어를 뺀 제목 bigram 유사도 ≥ 0.25 또는 같은 본문 · 비슷한 첫 문단, 3일 안). 이미 사건이 있는 기사(등록 기사 포함)는 그대로 두고 새 기사만 배정하므로 사건 id는 바뀌지 않는다.
  `analysis.py` — 대상(요청 주제)에 대한 분석을 서로 다른 질문으로 나눔: 기사별 `stance`(보도 관점 favorable / critical / neutral / unknown — 본문(또는 AI 이용 고지 시 첫머리)이 있을 때만 판단, 요약 · 제목만이면 unknown) · `article_type`(report / opinion / press_release / wire_copy) · `risk`(보도 관점과 독립) · `key_facts` · `entities`, 사건별 `impact`(positive / negative / mixed / neutral / unknown) · 근거 기사 id가 붙은 `evidence_facts` · `implication`(경영적 의미), 매체별 `outlet_tone`(그 매체 기사들의 stance 집계, 전재 · unknown 제외, 2건 미만 판단 보류)과 사건 안의 `stance_by_outlet` · `divergent_coverage`.
  **근거 구절 확인 (2026-12-07):** 사건 분석의 사실마다 LLM이 근거 기사에서 그대로 옮긴 `quote`를 함께 내고, `verify_quote`가 그 구절이 인용한 기사의 제목 · text에 글자 그대로 있는지 확인한다(공백 · 따옴표 · 문장부호만 무시, 6자 미만은 증거로 보지 않음; 다른 기사에 있으면 그 기사 id로 고침). 없거나 원문에 없는 사실은 버리고 `unverified_facts`로 세며, 남은 사실이 없으면 규칙 사실(기사 자신의 문장)을 쓴다. 사실마다 `verified`. 분석기 버전 `event-v2`.
  LLM(기사 8건 단위 배치, 병렬 3)이 답하고 규칙이 먼저 값을 채우며 스키마에 안 맞는 답은 필드 단위로 버린다. 기사 분석은 `news_article_analysis`에 (기사, 대상, `article-v1`)로 저장해 다음 요청에서 재사용, 사건 분석은 `news_event_analysis`에 저장(KG 참조용). 등록 기사의 분석은 초기 데이터로 들어온 것(`method: imported`)을 같은 방식으로 재사용한다.
  `labels.py` — 리스크 분류(일반 10종: 고객 집중도, 법적 분쟁, 핵심인력, 노사, 규제, 주가 반응, 생산 차질, 재무 · 실적, 지배구조, 보안 · 안전 사고)와 종류별 확인 사항(`CHECK_POINTS`, M&A · 투자 검토는 이 목록을 렌즈로 씀), 키워드 규칙. `text.py` — 질의어 · 낱말 묶음(`Group`) · 필요한 묶음 수 · 제목 유사도.
  `entities.py` — 기업 엔티티와 태깅: 별칭이 따로 선 이름일 때만 언급으로 셈(앞에 글자가 붙지 않고, 뒤에는 조사만 — "삼성전자가"는 맞고 "삼성전자서비스" · "SK하이닉스"의 "SK"는 아님, 이름 안 띄어쓰기 허용), 제외 이름 안의 언급은 빼고, 동명(`ambiguous`)이면 확인 낱말이 함께 있어야 함. 규칙이라 모델 호출 없음.
  `tag(store)`가 엔티티마다 마지막 태깅 뒤 발견 · 수집된 기사만 보고 `news_mentions.entity_ref`를 채운다(이름이 바뀌면 조회 기간 전체를 다시, 등록 기사는 파일의 기업 목록대로 연결). 기업 데이터의 기업과 사용자가 지켜보는 대상이 엔티티다. 엔티티 행을 잠가(`FOR UPDATE`) 한 번에 한 태깅만, 마지막 표시보다 20분 앞(`TAG_OVERLAP`: 수집 한 번이 시작 시각으로 기록하는 기사)부터 (시각, id) 순으로 5000건씩 끝까지 보고, 새로 연결한 기사 수를 돌려준다.
  `expand.py` — 질의의 낱말 묶음: 엔티티 이름이면(여러 낱말의 이름은 가장 긴 연속 낱말로: "SK 하이닉스", "Samsung Electronics") 그 엔티티(태깅된 기사), 리스크 종류의 요청 낱말(`RISK_CATEGORY_KEYWORDS`, 예: 핵심인력 · 이탈)이면 기사가 쓰는 낱말(`ARTICLE_CUES`, 예: 이직 · 퇴사 · 사임)로 넓히고 같은 종류의 낱말은 한 묶음, 나머지 낱말은 채팅 모델이 준 다른 표기(영문 · 한글 표기, 약칭, 띄어쓰기, 같은 뜻의 말; 상위어 금지 — 낱말의 일부("가온반도체"의 "반도체")는 버림, 최대 4개, 15초 제한)로 넓힌다. 엔티티 낱말은 질의어 언급 저장(`save_mentions`)에서 빼 태깅한 행을 덮어쓰지 않는다. 모델 답은 질의별로 저장해 다시 묻지 않고, 답이 없으면 하루 뒤 다시 묻는다.
  `collect.py` — 주기 수집 CLI(`python -m app.library.workflows.news.collect --schema grp_news --schema kelec_news [--watch 분] [--embed-only]`): schema마다 차례로 같은 `ingest()`를 모든 피드 · 큰 예산으로(임베딩 포함) 돌리고 엔티티를 태깅한다. 한 schema의 실패는 기록하고 다음으로. `--embed-only`는 수집 없이 저장소의 미임베딩 기사만. 사건 · 분석은 요청이 그 주제를 물을 때 만든다.
- `backend/app/library/tools/run_news_briefing.py`: `make_run_news_briefing(store)` → `@tool("run_news_briefing")`, 인자 `query: str, purpose: str = "general", days: int | None, company: str | None, topics: list[str] | None`(days를 비우면 조회 기간 전체 120일, 최대도 그 값).
  News Agent의 뉴스 Tool은 이것 하나다(2026-12-06, 12장 22번). 기업 · 산업 · 시장 · 규제 · 인물 등 어떤 주제든 받는다. `news_briefing.run_news_briefing`(`gather` → 사건별 브리핑). `company`를 주면 `gather(company, meaning=query, widen=False)`로 그 기업 기사만(다른 기업 기사는 의미가 가까워도 들어오지 않음), 분석 대상도 그 기업이고, `purpose="risk"`면 같은 기사 · 분석으로 기업 리스크 view(`company_risk`, `topics` = 우선 확인할 리스크 주제)를 함께 돌려준다.
  저장소가 없거나 연결되지 않으면 `{"error": ...}` 결과. LLM 호출은 90초 제한, 실패 · 시간 초과면 규칙 결과. 질의의 다른 표기도 같은 모델에 묻는다(`expand.py`).
- `backend/app/library/workflows/news_briefing.py`: 브리핑 view. 사건(topic)마다 중요도 0~100(독립 보도 매체 수 + 최신성 + 제목의 검색어 비율) → 상위 사건의 기사 분석(`analysis.py`, 사건당 최대 6건) → 사건 분석(요약 · 근거 사실 · 영향 · 시사점, 전체 `trend` · `so_what`, `analysis: "rule" | "llm"`, `article_analysis`: 기사 분석 방법) →
  응답(`topics[]` 중요도 순, topic마다 `event_id` · `impact`(+ 호환용 `sentiment`) · `evidence_facts` · `key_facts` · `implication` · `stance_by_outlet` · `divergent_coverage` · `independent_outlet_count`(전재 · 통신사 기사를 한 번만 센 매체 수, 중요도도 이 수로) · `evidence`(본문 / 요약 / 제목만 기사 수) · 기사별 `url` · `content_level` · `stance` · `article_type` · `syndicated_from` · `timeline`,
  `verification`(독립 보도 매체 2곳 이상 = `confirmed` "확인됨 (독립 보도 n곳)", 1곳 = `single_source` "단독 보도", 확인된 · 버려진 사실 수 — 2026-12-07), `negative_alerts` = 중요도 50 이상인 부정 영향 topic, `outlet_tone`, `content_levels` 건수, `freshness` · `coverage`). `purpose="risk"`면 topic마다 `risk{category,label,level}`과 `check_points`. 분석 뒤 LLM 중요도(high +15 / low −10)와 `risk` HIGH(+15)로 점수를 조정한다.
- `backend/app/library/workflows/company_risk_news_analysis.py`: 기업 리스크 view(`run_news_briefing`의 `company_risk`). `company_risk(rows, query, company, topics, llm, store)`: 파이프라인이 그 기업으로 찾은 기사 중 제목에 기업명이 있는 기사부터 검색 순서(요청 목적과의 의미 유사도 + 최신)로 40건을 `analysis.py`로 분석(기업 기준 risk · stance · 사실, 저장소의 같은 버전 분석 재사용)하고 `risk_articles()`로 workflow의 기사 모양(사건 = 사안 `issue`, 나머지는 규칙 라벨)으로 바꿔 순수 함수 `analyze_company_risk_news(query, company, topics, articles=...)`에 넣는다. `outlet_tone`은 리스크 유무가 아니라 기사별 stance로 센다. 결과는 `risks[]` 계약(`source.id` = 기사 id: RSS `art_…`, 등록 기사는 파일의 id).
  `company`를 기사 `companies` alias와 대조해 대상 기업 기사만 남기고, `query`/`topics`에서 리스크 category 키워드(`labels.RISK_CATEGORY_KEYWORDS`)를 찾아 좁힌다. 키워드가 없으면 그 기업의 모든 리스크를 돌려준다.
  같은 사안의 후속 보도(`issue`가 같음: 파이프라인의 영속 사건 id)는 리스크 하나로 묶는다: 수준은 보도 중 가장 높은 것, 대표 보도(`headline` · `summary` · `source`)는 그 수준의 최신 보도, `key_facts`는 모든 보도의 사실(최대 6개).
  정렬은 HIGH → MEDIUM → LOW, 같은 수준이면 대표 보도 최신순. `"risk": null`인 기사는 리스크가 아닌 우호적 보도로 `positive_signals`에 따로 담는다.
  반환은 dict (`matched` = 리스크 수, `risks[]`에 `category, label, level, headline, summary, key_facts, source{id,date,name,url?}` + `report_count, outlet_count, first_reported, last_reported, trend`(단일 보도 / 확대 / 완화 / 지속; 분류된 기사는 매체마다 표현이 달라 완화로 보지 않는다), 규칙으로 분류한 기사가 3곳 이상 매체에 실리면 수준을 한 단계 올리고 `escalated_by_coverage`로 표시, `timeline[]`(오래된 순), `check_points[]`(리스크 종류별 확인 사항), `positive_signals[]`: 같은 이야기는 하나로 묶고 `outlet_count`가 큰 순, `outlet_tone[]`: 매체별 부정·긍정·중립 기사 수와 논조 — 우호/비우호/중립, 기사 2건 미만은 판단 보류).
  뉴스는 공개 자료라 호출 사용자(principal)에 따라 결과가 달라지지 않는다.
- **관심 목록과 정기 브리핑 (2026-12-06, `library/workflows/news_watch.py`, Tool `manage_news_watchlist`).** 사용자(run의 principal, 모델 인자 아님)마다 지켜볼 기업 · 주제(최대 10개)를 두고(`news_watches`, `sql/005`),
  기업은 엔티티로(`entities.py`: 그 이름이 따로 쓰인 기사만, 기업 데이터의 엔티티가 있으면 그것을 그대로 씀 — 사용자 · 모델의 별칭으로 모든 사용자의 기업 이름을 바꾸지 않음, 그 밖은 별칭을 더함, 추가할 때 조회 기간 전체를 태깅), 그 밖은 주제로 본다. 남은 한계: 엔티티는 system 전체가 함께 쓰므로, 일반 낱말(예: 반도체)을 기업으로 등록하면 모든 사용자의 질의에서 그 낱말이 엔티티가 되어 따로 선 낱말로만 맞는다("AI반도체"는 안 맞음). Tool 설명이 특정 기업만 company로 넣게 한다. `purpose="risk"`면 기업의 리스크 항목도, `cadence`는 `daily` | `weekly`.
  브리핑 하나(`build`) = 대상마다 뉴스 브리핑 workflow(`run_news_briefing`, 기업은 `company`, 기간 1일 · 7일, 상위 3개 사건) → 출처 번호(같은 기사는 같은 번호, 매체 · 날짜 · 제목 · 링크만 — 기사 원문은 넣지 않음), 독립 보도 매체가 1곳인 사건(`verification` `single_source`)은 "단독 보도"로 표시 →
  So-What: 지식 그래프(`KGStore.query`, 사용자가 볼 수 있는 회의 기록만 — 목록을 바꿀 때의 그룹 · 등급을 저장해 배경 작업에서도 같은 권한으로 읽음)의 유효한 결정 · 전제 · 보도된 관계 · 판정된 영향을
  채팅 모델에 주고 "우리에게 어떤 의미인가"를 1~2문장으로, 근거 [번호]와 결정 ref를 문장 안에(주지 않은 번호 · ref는 버림). 모델이 없거나 답이 쓸 수 없으면 브리핑의 so_what과 "관련 회사 기록(영향 판정 아님)"으로 결정을 나열한다.
  결과는 일반 텍스트와 구조(`news_briefings`: 대상별 주제 · 리스크 · so-what · 회사 기록, 출처 목록)로 저장한다. 배경 작업(`run_due`, 메일 발송이 기다리지 않도록 별도 스레드)이 매일 `NEWS_BRIEFING_HOUR`(7시 KST)부터 일간,
  `NEWS_BRIEFING_WEEKDAY`(0 = 월요일)에 주간 브리핑을 사용자마다 한 번 만든다((사용자, 주기, 기간 끝) 고유). Tool의 `briefing`은 최근 브리핑을 돌려주고, 없거나 하루가 지났거나(또는 `refresh`) 만들 때의 권한(`content.access`: 업무 역할 · 열람 등급)이 지금 사용자와 다르면 지금 만든다(등급이 내려간 사용자에게 예전 등급의 결정을 보여 주지 않음). 요청할 때마다 목록의 저장된 권한도 지금 것으로 바꾼다.
  A2A · 조회 전용 위임으로 온 요청은 목록을 읽기만 한다. 브리핑은 채팅에서 읽는다 — 메일 · 메신저 발송과 브리핑 사이의 경보는 아직 없다(12장 32번).
- **경영자문 (2026-11-22 재설계, `library/workflows/advisory/`).** 정보 수집 · 판단은 Advisory LLM이, 사실 확인 · 계산은 Tool이, 일관성 확인은 검증기가 맡는다.
  예전 규칙 기반 workflow(`mna_review` · `mna_scenario` · `mna_executive_summary`, 임계값으로 권고를 확정)는 지웠다.
  - `run_mna_review(query, company, price_trillion_krw?, scenarios?, criteria?)` → `analysis.analyze`: 기업 데이터(system의 `data/companies.json`, **합성 데이터** — `data_room.source`)에서
    연도별 계획(매출 · 영업이익 · FCF)으로 DCF(명시 기간 FCF + Gordon 잔존가치, WACC · 영구성장률은 데이터) · 순차입금 · 주주가치 · 민감도 표를 계산하고, 평가 가격(기본 최초 요구가, 제안가 · 임의 가격)의
    DCF 대비 프리미엄, 운전자본 부족 · 조정 가격, 고객 비중 · 확정 발주 비율, 기술 · 특허 분쟁 · 핵심인력 · 통합비용, 데이터가 밝힌 미확인 사항(`open_items`)을 돌려준다. 수치마다 id(`A1.dcf.equity_value`)와 표시값이 있다.
    `scenarios`(최대 4)는 같은 모델에 재무 동인을 바꿔 다시 계산한다: 최대 고객 매출 손실률(연도별 비중 전망 × 손실률, 매출 변화 × 공헌이익률로 이익 · FCF 반영), 매출 · 이익률 변화, WACC, 영구성장률, 특허 손실(주주가치 차감), 가격.
    새 사건 · What-if를 동인으로 옮기는 것은 모델의 일이다 (사건 유형별 코드 없음). `criteria`(회의에서 확인한 가격 상한 · 최소 Time-to-Market)는 대조만 한다(`checks[].met`).
    `persona_lenses`는 같은 근거에서 관점별로 먼저 볼 수치 id다. 모르는 인자 이름은 오류로 돌려준다(흔한 다른 이름은 받아 준다).
  - **근거 장부** (`runtime/evidence.py`): Specialist 실행마다 하나. 기록을 읽는 Tool(회의 조회 · 할 일 · 뉴스 Tool(`company_risk`의 기사 포함) · KG · `run_mna_review`)이 읽은 것을 그 id로 넣고(`library/tools/evidence_items.py`),
    다른 Agent에게 위임한 실행의 장부는 끝날 때 호출자 장부에 합쳐진다. message state가 아니다 (어느 Agent의 history에도 들어가지 않는다).
  - `record_advisory_opinion` → `opinion.check` → `store.save`: 모델의 판단 핵심(권고 · 평가 가격 · 한 줄 결론 · 종합 · 근거 · 조건 · 이전 판단 대비 변경)을 기록하고,
    이어서 `add_advisory_details`(→ `opinion.check_details` → `store.add_details`)가 같은 실행에서 기록한 판단에 CEO/CFO/CTO 관점 · 위험 · 불확실성 · 보고서 장별 문단을 더한다.
    두 번으로 나눈 이유: 설정된 모델(Ollama Cloud `deepseek-v4.1-flash`)은 약 1,500토큰짜리 Tool 호출 하나를 내보내지 못하고 빈 응답을 돌려주지만, 700~900토큰짜리 둘은 통과한다(같은 입력으로 3/3 대 0/3 확인).
    검증은 판단을 바꾸지 않고 일관성만 본다: 인용 id가 이번 실행 장부에 있는가, 적은 금액(조 · 억) · %가 장부의 수치(또는 인용한 근거끼리의 차이 · 합 · 비율)와 맞는가,
    충족하지 못한 회의 기준을 다뤘는가, 평가 가격을 계산했는가, 관점마다 그 관점의 수치를 인용했는가, 조건부 진행에 조건이 있는가, 재평가가 이전 판단 id와 변경 설명을 갖는가.
    실패하면 `accepted: false` + problems를 모델에게 돌려주고 모델이 고쳐 다시 기록한다. 통과하면 판단과 근거 사본(인용한 기록 + 계산 전체)을 저장하고, 판단에 `report: true`가 있으면 두 번째 기록이 보고서 참조(`artifacts`)를 돌려준다.
  - **판단 저장소** (`advisory/store.py`, system의 회의 schema 안 `adv_reviews` · `adv_schema_version`, `advisory/sql/NNN`): 판단 id `ADV-YYYY-MM-DD-NN`, 등급 = 인용한 회의의 최고 등급,
    읽기 = 등급이 덮이고 인용한 회의를 모두 볼 수 있는 사용자만. `lookup_advisory_reviews`가 이전 판단을 조회하고 그 근거를 `판단id:근거id`로 장부에 넣는다 (재평가의 비교 근거).
  - **투자심의 보고서** (`advisory/report.py`, fpdf2 · 나눔고딕): 저장된 판단과 근거 사본만으로 그리고(모델 호출 없음, 수치는 저장된 표시값), 데이터가 없는 장은 뺀다.
    표지 · 경영진 결론(권고 · KPI · 관점별 판단 · 근거) · 이전 판단 대비 변경(재평가) · 재무 · 기업가치와 가격 · 고객과 계약 · 기술 · 특허 · 인력 · 위험과 조건 · 부록(근거 목록 · 가정).
    파일은 Agent 간에 오가지 않는다: 참조만 오가고, PDF는 열 때 `advisory/delivery.report_pdf`가 저장소의 접근 규칙으로 만든다 (엔드포인트는 6장).
- **Enterprise KG (2026-11-21, `library/workflows/kg/`, Tool `query_enterprise_kg` · Skill `enterprise_knowledge`, 경영자문 Agent만).**
  system마다 자기 회의 저장소와 뉴스 저장소로 만든 지식 그래프 하나 (`systems/<system>/__init__.py`의 `KG_STORE = KGStore(MEETING_STORE, NEWS_STORE, aliases=data/companies.json)`).
  테이블은 그 system의 회의 schema(`kelec` / `grp`) 안의 `kg_*`이고 자기 migration 기록(`kg_schema_version`, `kg/sql/NNN_*.sql`)을 가진다 —
  배포의 DB role은 schema를 만들 수 없고, 회의에서 나온 사실은 그 회의의 접근 규칙으로 걸러야 하기 때문이다. 다른 system의 데이터는 읽지 않는다.
  - **원시층 / 해석층.** `kg_mentions`(이름이 쓰인 그대로 · 문맥 · 추출기 버전) · `kg_claims`(출처 하나의 진술: subject —predicate→ object, 원래 관계어 ·
    qualifiers · 사건 id · 시점 · 원문 · 추출기, 회의에서 나온 것은 `meeting_id`)가 원시층이다. `kg_sources`(출처별 내용 해시)가 같으면 다시 만들지 않고,
    다르면 그 출처의 진술을 통째로 바꾼다. 해석층(`kg_nodes`의 엔티티 · `kg_aliases` · `kg_mention_links` · `kg_facts` · `kg_fact_support`)은
    `kg/resolve.py`가 원시층 전체에서 다시 만든다 (`KGStore.rebuild(resolver=…)`: 모델 호출 없이 다른 해석 알고리즘으로 바꿔 볼 수 있음).
  - **변환.** 회의(확정 회의록만): 결정 · 전제 · 할 일 · 참석자 · 말한 사람 · 결정 대체(supersedes) · 쟁점 해결을 LLM 없이 그대로 (`structural`),
    회의 글(회의명 · 주제 · 결정 · 전제 · 할 일)에 나온 알려진 이름은 별칭 사전으로 `CONCERNS`. 결정 감시가 판정한 기사 × 전제(`premise_signals`)는 `AFFECTS`(`assessed`).
    뉴스(회사 데이터에 등록된 기사, 또는 이 system의 기업 · 회의가 다루는 기업 이름이 제목 · 요약에 있는 조회 기간 안의 기사가 속한 사건):
    기사 → 사건(`PART_OF`), 기사가 다루는 이름(분석의 entities, 등록 기사의 기업, 별칭 사전 — `MENTIONS`), 그리고 사건마다 chat model 한 번으로 뽑은
    관계(`reported`: 고정 어휘 ACQUIRES · INVESTS_IN · SUPPLIES_TO · PARTNERS_WITH · COMPETES_WITH · SUES · REGULATES · EXECUTIVE_OF · ADOPTS · OTHER,
    원래 표현 · 상태 active | planned | ended | end_review | extended · 날짜 · 만료 예정일(`ends_on`) · 근거 기사 · 근거 문장, `news-rel-v3`).
    관계 진술의 날짜(`stated_at`)는 그것을 전한 기사의 날짜이고, 모델이 준 날짜 · 만료일은 qualifiers(`date` · `ends_on` · `reported_on`)에 따로 둔다. 추출 결과는 입력 해시로 `kg_extractions`에 남아 같은 입력을 다시 보내지 않는다.
    답을 읽을 수 없거나 동기화당 호출 수(`KG_LLM_BUDGET`, 30)를 넘으면 그 사건은 구조만 들어가고 다음 동기화에서 다시 시도한다.
  - **해석 (규칙 `rules-v2`).** 엔티티: 이름 정규화(띄어쓰기 · 법인 표기 제거) 후 같은 이름 또는 한 출처가 같은 대상이라고 준 다른 표기(aliases)로 묶고,
    회사 데이터의 기업과 회의 디렉터리의 사람 · 조직이 seed다 (seed 둘은 합치지 않고, 사람과 기업은 이름이 같아도 합치지 않는다).
    관계: 동의어 · 역관계를 정규 관계어로 (CUSTOMER_OF → SUPPLIES_TO, 방향 반전). 사실: (주어, 관계, 목적어)가 같아도 **뉴스 사건이 다르면 다른 사실**
    (같은 두 기업의 소송 두 건), 같은 사건의 여러 기사는 한 사실의 여러 출처다. 다만 종료 · 종료 검토 · 연장만 전하는 사건은 새 사실이 아니라 같은 당사자 · 관계의
    앞선 사실에 붙는다("2028년까지 연장"이 그 계약의 만료일을 옮긴다). 상태(`resolve.claim_state` → `reconcile`): 모델의 ended는 종료일이 보도일 뒤이거나
    예정 표현(만료 예정 · 만료되며)이면 만료 예정일(`ends_on`)이 있는 유효 관계로, 검토 · 예고 표현(해지 검토 · 중단 가능성 · 해지 통보)이면 종료 검토 중인
    유효 관계(`end_review_since`)로 읽고, 완료 표현(종료했다 · 중단됐다)이 있으면 그대로 종료로 읽는다. 가장 최근 보도가 받아들여진 ended면 끝난 관계
    (`valid_to`는 그 종료일), 연장은 만료일을 최근 보도의 것으로 바꾸고, 같은 날 보도가 엇갈리면 `contradicted`, 대체된 결정은 `superseded`, 끝난 할 일의 담당은 `ended`, 문제없음으로 닫힌 신호는 `dismissed`.
  - **갱신.** `KGStore.sync(ask)`: 바뀐 출처만 → 해석층 재구성, 별칭 사전이 바뀌면(새 기업 이름) 한 번 더 — 같은 데이터로 다시 돌리면 아무것도 쓰지 않는다.
    projector · extractor 버전이 바뀌면 모든 출처를 다시 투영한다: 새 추출이 아직 없으면 그 사건의 이전 추출 결과로 투영하고 다음 동기화에서 새로 묻는다
    (모델 없이도 이미 쌓인 데이터가 새 규칙으로 다시 해석된다).
    배경 작업(`jobs.py`, `KG_SYNC_INTERVAL` 600초, `MEETINGS_BACKGROUND_JOBS=1`일 때)과 CLI(`python -m app.library.workflows.kg.build`)가 같은 함수를 쓴다.
  - **조회.** `query_enterprise_kg(query, entities?)` → 엔티티(별칭), 그 기업을 다룬 회의의 결정(상태 · 대체 · 전제) · 후속 업무, 보도된 관계(사건별 · 상태 변화 · 근거 기사),
    보도된 관계의 현재 상태 문장(`state`: 유효 · 만료 예정 · 종료 검토 중 · 종료됨 · 보도 엇갈림, 만료 예정일이 지났는데 종료 보도가 없으면 확인 필요), 판정된 영향(`assessed_impacts`), 단순 연관(`associations`: 같은 기업을 다루는 뉴스 사건과 결정, "영향 판정 아님"), 뉴스 사건, 회의 목록(gateway 감사로그의 `meetings[].id`).
    회의에서 나온 노드와 진술은 `meeting_store.VISIBLE`(등급 · allowed_groups)을 SQL 안에서 먼저 적용하고(그 회의의 지금 값으로), 뉴스는 공개다.
    경영자문 Agent는 그 결과를 근거별로 구분해 읽고, 회의 기준은 `run_mna_review`의 `criteria`로, 보도된 관계 변화는 `scenarios`로 옮기며 판단 기록에 결정 ref · 기사 id를 인용한다.
    KG는 미팅 · 뉴스 Agent 호출을 대신하지 않는다: 상세 기록 · 최신 뉴스 · 판단을 좌우하는 불확실한 관계는 경영자문 Agent가 `ask_meeting_agent` · `ask_news_agent`로 확인한다 (필요할 때만, 고정 순서 없음).
    Super Agent에는 이 Tool이 없다: 기업 지식 분석이 필요하면 경영자문 Agent에게 위임한다 (위임 Tool 설명에 적음).

### 3.4 Agent Delegation과 A2A의 차이

이 프로젝트에서 둘은 **같은 의미가 아니다**.

| 구분 | 의미 | 예 | frontend `CommunicationType` |
| --- | --- | --- | --- |
| **Internal Agent Delegation** | 같은 조직/시스템 내부에서 Super Agent가 자기 전문 Agent에게 업무를 맡기는 것 | K Super → Meeting / News / Advisory | `delegation` |
| **A2A** | 독립된 Agent System 또는 조직 경계를 넘는 통신 | Group Super ⇅ K Super | `a2a` |

- Specialist Agent 호출을 A2A라고 부르지 않는다.
- Delegation은 backend에서 `delegation_start` / `delegation_end` 이벤트로 드러난다. 일반 `tool_start`로 보고하지 않는다. UI 입장에서 위임은 Agent 간 handoff이기 때문이다.

**Current implementation**
- Delegation: K Super에 허용된 Tool `delegate_to_meeting_agent` / `delegate_to_news_agent` / `delegate_to_advisory_agent`(`systems/k_electronics/tools/`, 라이브러리 factory `library/tools/delegation.make_delegate_tool`로 생성)가 같은 프로세스 안에서 `run_meeting_agent(task)` / `run_news_agent(task)` / `run_advisory_agent(task)`를 호출한다.
  경영자문 Agent도 같은 factory로 만든 `ask_meeting_agent` / `ask_news_agent`(`read_only=True`)로 미팅 · 뉴스 Agent에게 **조회 전용** 위임을 한다 (2026-11-22). 위임 Tool은 `metadata.handoff`로 표시되어 Specialist core가 `tool_start/end` 대신 위임 이벤트만 낸다.
- A2A (Phase 5a): Group system의 Tool `request_k_electronics_review`(`systems/group/tools/`)가 `runtime/a2a.request_review()`로 K의 `POST /api/a2a/run`을 HTTP 호출한다.
  `a2a_start(group_super → k_super, request)` emit → K의 NDJSON 스트림을 읽으며 K의 lifecycle 이벤트를 `relayed: true`로 자기 run에 다시 emit(관찰용) → 마지막 `agent_end`의 `response`를 꺼내 `a2a_end` emit 후 반환.
  Group Super의 `ToolMessage`에는 그 최종 텍스트만 들어간다. K의 `error`는 `AgentError("k_super", ...)`로 전파되어 Group run이 중단된다. 연결 실패도 같다.
  K의 주소는 `K_ELECTRONICS_A2A_URL`(기본 `http://localhost:8000/api/a2a/run`). 테스트는 `make_client`를 K app의 TestClient로 바꿔 프로세스 안에서 같은 경로를 돈다.
  요청자의 `principal`과 gateway 서명 `principal_token`을 그대로 넘긴다. 같은 Tool로 업무 전달("업무 요청: …")과 전달한 업무의 진행 조회도 한다 (K 미팅 에이전트의 `run_task_requests`).
  Group UI(`/group`)는 이 경로를 그대로 쓴다: `a2a_start` / relayed K 이벤트 / `a2a_end`가 채팅 옆 A2A 세션창이 된다 (Phase 7).

---

## 4. Capability Registry

### 개념

`Capability`는 Agent가 사용할 수 있는 능력의 상위 개념이고, 두 종류가 있다.

```text
Capability
├─ Skill   업무 지침 / playbook. Agent의 system context에 들어간다.
└─ Tool    실제 호출 가능한 실행 기능. LLM tool calling으로 노출된다.
```

Agent 파일마다 자기만의 Capability universe를 하드코딩하지 않는다.
시스템 전체에 하나의 **Capability Registry**가 있고, 각 Agent는 그중 **자신에게 허용된 subset**만 받아 쓴다.

```text
Registry
   ↓ AGENT_ID 기준 조회
Skills → compose_system_prompt(identity, skills)  → SystemMessage
Tools  → get_chat_model().bind_tools(tools)       → LLM tool calling
```

Registry가 답하는 질문: 어떤 Capability가 있는가 / Skill인가 Tool인가 / 어떤 Agent가 쓸 수 있는가 / 구현은 무엇인가.
Registry의 대상은 **Agent가 직접 사용할 수 있는 Capability**뿐이다. Tool 내부의 workflow 단계나 helper는 등록하지 않는다.

### Current implementation — `backend/app/runtime/capabilities.py` + `library/` + `systems/k_electronics/`

```text
runtime/capabilities.py   Skill(name, description, instructions) · Capability(impl, allowed_agents) · Registry(capabilities) — 조회·검증 메커니즘 (system 중립)
library/
  skills/                 Skill 본문 (specialist_delegation.py, meeting_context_analysis.py, news_briefing.py, mna_feasibility_review.py)
  tools/                  Tool factory: make_run_meeting_context_retrieval(path) 등 — 이름 · 설명 · schema의 source of truth, 데이터는 path로 바인딩
  workflows/              Tool 내부 구현 workflow (순수 함수, LangChain 의존 없음, store 경로를 path로 받음). Agent-visible 아님
systems/k_electronics/
  registry.py             이 system의 CAPABILITIES 튜플 (권한의 source of truth) · REGISTRY = Registry(CAPABILITIES) · get_capability / capabilities_for / skills_for / tools_for
  tools/                  delegate_to_*.py (K Super의 위임 Tool) · run_*.py (라이브러리 factory를 data/에 바인딩한 instance)
  data/                   meetings.json · news.json · companies.json
```

| Capability | kind | allowed_agents | 구현 |
| --- | --- | --- | --- |
| `specialist_delegation` | skill | `k_super` | `library/skills/specialist_delegation.py` |
| `delegate_to_meeting_agent` | tool | `k_super` | `systems/k_electronics/tools/delegate_to_meeting_agent.py` → `agents/meeting.run_meeting_agent` |
| `delegate_to_news_agent` | tool | `k_super` | `systems/k_electronics/tools/delegate_to_news_agent.py` → `agents/news.run_news_agent` |
| `delegate_to_advisory_agent` | tool | `k_super` | `systems/k_electronics/tools/delegate_to_advisory_agent.py` → `agents/advisory.run_advisory_agent` |
| `meeting_context_analysis` | skill | `meeting` | `library/skills/meeting_context_analysis.py` |
| `meeting_minutes_writing` | skill | `meeting` | `library/skills/meeting_minutes_writing.py` |
| `meeting_follow_up` | skill | `meeting` | `library/skills/meeting_follow_up.py` |
| `run_meeting_context_retrieval` | tool | `meeting` | `systems/k_electronics/tools/run_meeting_context_retrieval.py` = `library/tools/...make_run_meeting_context_retrieval(MEETING_STORE)` → `library/workflows/meeting_context_retrieval.retrieve_meeting_context` |
| `save_meeting_minutes` | tool | `meeting` | `make_save_meeting_minutes(MEETING_STORE)` → `library/workflows/meeting_minutes.save_minutes` |
| `run_action_item_tracking` | tool | `meeting` | `make_run_action_item_tracking(MEETING_STORE)` → `library/workflows/action_items.track_action_items` |
| `update_action_item` | tool | `meeting` | `make_update_action_item(MEETING_STORE)` → `library/workflows/action_items.update_action_item` |
| `run_meeting_schedule` | tool | `meeting` | `make_run_meeting_schedule(MEETING_STORE)` → `library/workflows/meeting_schedule.meeting_schedule` |
| `correct_transcript` | tool | `meeting` (Group) | `make_transcript_correction(MEETING_STORE, data/transcript_glossary.json, agent="meeting").tool` → `library/workflows/transcript_correction.correct_lines` |
| `decision_review` | skill | `meeting` (Group) | `library/skills/decision_review.py` |
| `run_decision_review` | tool | `meeting` (Group) | `make_decision_watch(MEETING_STORE, data/news.json).tool` → `library/workflows/decision_watch.review_decisions` (같은 객체의 `scan()`이 배경 작업의 기사 대조) |
| `news_briefing` | skill | `news` | `library/skills/news_briefing.py` |
| `run_news_briefing` | tool | `news` | `systems/k_electronics/tools/run_news_briefing.py` = `make_run_news_briefing(NEWS_STORE)` → `library/workflows/news_briefing.run_news_briefing` (기업 리스크는 `company_risk_news_analysis.company_risk`) |
| `manage_news_watchlist` | tool | `news` | `systems/k_electronics/tools/manage_news_watchlist.py` = `make_news_watch(NEWS_STORE, KG_STORE).tool` → `library/workflows/news_watch.manage` (같은 객체의 `run_due`가 배경 작업의 브리핑) |
| `mna_feasibility_review` | skill | `advisory` | `library/skills/mna_feasibility_review.py` |
| `run_mna_review` | tool | `advisory` | `systems/k_electronics/tools/run_mna_review.py` = `make_run_mna_review(data/companies.json)` → `library/workflows/advisory/analysis.analyze` |
| `enterprise_knowledge` | skill | `advisory` | `library/skills/enterprise_knowledge.py` |
| `query_enterprise_kg` | tool | `advisory` | `systems/k_electronics/tools/query_enterprise_kg.py` = `make_query_enterprise_kg(KG_STORE)` → `library/workflows/kg/query.query_graph` |
| `record_advisory_opinion` · `add_advisory_details` · `lookup_advisory_reviews` | tool | `advisory` | `systems/k_electronics/tools/advisory_reviews.py` = `make_advisory_review_tools(ADVISORY_STORE)` → `library/workflows/advisory/{opinion,store}` |
| `ask_meeting_agent` · `ask_news_agent` | tool | `advisory` | `systems/k_electronics/tools/ask_*_agent.py` = `make_delegate_tool(..., read_only=True)` (미팅 · 뉴스 Agent는 위임 Tool이 없어 사슬은 Super → advisory → meeting/news에서 끝난다) |

Group system의 Registry(`systems/group/registry.py`)는 같은 메커니즘으로 자기 내용을 가진다 (Phase 5a·5b):
`group_super` ← Skill `subsidiary_review`(Group 전용) · `specialist_delegation`(라이브러리), Tool `request_k_electronics_review`(A2A client) · `delegate_to_{meeting,news,advisory}_agent`(Group 전용 설명, 라이브러리 factory `library/tools/delegation.make_delegate_tool`);
`meeting` / `news` / `advisory` ← 라이브러리 Skill + 라이브러리 Tool factory를 `systems/group/data/` · Group 회의 저장소(schema `grp`)에 바인딩한 instance (경영자문은 K와 같은 Tool 6개).
어느 Tool을 쓸지(자기 Specialist 위임 vs K전자 A2A)는 Registry 제한 없이 요청과 Tool 설명에 따른 모델 판단이다.

설계 규칙:

- **Tool은 LangChain `BaseTool` 그 자체**다. 이름 · description · argument schema는 `@tool` 정의가 source of truth이고 Registry는 이를 중복 정의하지 않는다.
- **Skill은 `Skill` dataclass**(이름, 설명, 지침 텍스트)다. Agent 고유의 정체성 / 출력 형식 규칙은 Agent의 SOUL 파일(`souls/<모듈 이름>.md`, Agent 파일의 `IDENTITY`)에 남고, "이 업무를 어떻게 수행하는가"만 Skill이다.
- **권한(`allowed_agents`)은 system의 `registry.py`에만** 있다. Skill / Tool 모듈은 자기가 누구에게 허용되는지 모른다.
- **라이브러리는 system을 모른다.** Skill 본문과 Tool factory는 `library/`에 있고, system이 factory에 자기 데이터 경로를 넘겨 Tool instance를 만든 뒤 자기 Registry에 등록한다 (`tests/test_boundaries.py`).
- Agent 파일은 `skills_for(AGENT_ID)` / `tools_for(AGENT_ID)`만 호출한다 (`k_super.py`, `meeting.py`, `news.py`, `advisory.py`의 `SYSTEM_PROMPT`, `TOOLS`).
  Skill / Tool 모듈을 Agent 파일에서 직접 import하지 않는다.
- 위임 Tool은 대상 Agent의 `run_*` 함수를 **호출 시점에 import**한다. 대상 Agent도 Registry를 쓰므로 module-level import는 순환이 된다.
  이 덕분에 `k_super.py`는 `meeting.py` / `news.py` / `advisory.py`를 import하지 않는다.
- Registry는 import 시 이름 중복과 빈 `allowed_agents`를 거부한다. `tests/test_capabilities.py`가 Registry 내용과 Agent ↔ Registry 일치를 검증한다.

frontend에 있던 Workflow 이름 · 내부 단계 상수(`WORKFLOWS`, `MNA_REVIEW_STAGES`, `AGENTS[id].workflow`, `mockResults.ts`)는 Step 5가 real이 되면서 제거했다.
UI에 보이는 Workflow 이름은 모두 backend `tool_start` 이벤트의 실제 이름이다.

---

## 5. Agent State와 Context 경계

### LangGraph message-state 원칙

- Agent의 기본 state는 **message history**다. 현재 prototype은 `MessagesState`를 그대로 쓴다.
- Agent별 결과를 state field로 계속 늘리는 구조(`meeting_result`, `news_result`, `advisory_result`, ...)는 **지양**한다.
- 여러 Agent가 공유해야 하는 구조화 데이터가 분명히 필요해지면, agent-specific field 대신 범용 `artifacts` / `context` / `working memory` 같은 구조를 검토한다. 아직 도입하지 않았다.

### Agent 간 context 경계

각 Agent는 자기 message history를 가진 독립 Agent다.

```text
K Super MessagesState
  Human(A2A request)
  AI(tool_call: delegate_to_meeting_agent)
  Tool(Meeting Agent의 최종 응답 텍스트만)
  AI(tool_call: delegate_to_news_agent)      ← Meeting 결과를 보고 다시 판단
  Tool(News Agent의 최종 응답 텍스트만)
  AI(tool_call: delegate_to_advisory_agent)  ← 두 결과를 보고, 필요한 맥락을 task 문장에 직접 써서 위임
  Tool(Advisory Agent의 최종 응답 텍스트만)

Meeting Agent MessagesState   ← 별도 그래프, 별도 history (News / Advisory Agent도 동일)
  Human(task)
  AI(tool_call: run_meeting_context_retrieval)
  Tool(조회 결과 JSON)
  AI(최종 응답)
```

- 전문 Agent 내부의 LLM 메시지 / Tool Call / Tool Result는 K Super history에 **병합하지 않는다**.
- 상위 Agent에는 필요한 결과(최종 응답)만 `ToolMessage`로 전달한다.

사용자와의 대화 이력은 이 경계와 별개다: 직접 대화의 요청에만 gateway가 "[이전 대화]"를 붙여 오고(11장 22번), Super Agent는 그것으로 대상을 정한 뒤
전문 Agent · 다른 system에는 이력 없이 자기완결적인 업무 문장만 보낸다. 그보다 오래된 대화는 Super Agent의 대화 기억(3.1)이 관련된 것만 골라 system context에 붙인다
(message state가 아니라 run의 config로; 전문 Agent에는 가지 않는다).

**Current implementation**: 위 그대로다. `delegate_to_*` Tool은 `run_*_agent()`의 반환 문자열만 돌려주고, K Super는 그것을 `ToolMessage`로 받는다.
Tool 결과의 구조화 데이터(dict)는 이벤트(`tool_end.result`)로 UI에 전달될 뿐, 상위 Agent state에는 들어가지 않는다.
Advisory는 필요한 Meeting / News 결과를 스스로 조회한다(조회 전용 위임, 최종 답변만 받음). 근거 id의 확인은 run 단위 근거 장부(`runtime/evidence.py`)가 맡고, 이것도 message state가 아니다.

---

## 6. Backend와 Frontend의 책임

### 원칙

**Backend가 Agent 실행의 source of truth다. Frontend는 Agent가 실제로 무엇을 실행했는지를 시각화한다.**

```text
Backend                       Frontend
  Agent / Tool 실행               실행 상태 표시
  실제 lifecycle 발생             실제 tool name 표시
  실제 request / task             실제 request / task 표시
  실제 tool arguments / result    실제 arguments / result 표시
  실제 agent response             실제 response 표시
```

Frontend가 "Meeting Agent니까 이 Workflow를 실행했겠지"라고 추측하거나, 실행되지 않은 workflow를 하드코딩해 보여주는 구조는 지향하지 않는다.
Transport(NDJSON, SSE, WebSocket 등)는 implementation detail이다. 핵심은 **실제 backend lifecycle이 frontend 상태의 source of truth**라는 것이다.

### Current implementation — backend lifecycle 이벤트

`backend/app/runtime/events.py`

- Agent 코드는 실제 lifecycle 시점에 `emit(event)`를 호출한다. emitter는 `contextvars`로 주입되어 실행 밖에서는 no-op이다.
- `stream_run(fn, run=RunContext)`은 Agent를 worker thread에서 돌리고 이벤트를 발생 즉시 yield한다. 마지막은 `done` 또는 `error`.
  `RunContext(run_id, system, root_agent, origin, trace_id)`는 `new_run()`으로 만들고, run 안에서 emit된 모든 이벤트에 `run_id` · `system` · `origin` · (`trace_id`)가 찍힌다.
  이미 찍혀 있는 필드는 유지한다(다른 system에서 relay된 이벤트). `AgentError`가 아닌 예외는 `root_agent`로 귀속한다.
- **관찰 채널 (Phase 3).** `stream_run`은 요청자 큐뿐 아니라 프로세스 전역 `HUB`(`EventHub`)에도 모든 이벤트를 publish한다. `runtime/api.py`의 `sse_events()`가 그것을 `text/event-stream`으로 흘리며(15초 keep-alive), 각 system의 app이 `GET /api/events`로 연다.
  요청을 보낸 쪽이 누구든(사용자 직접 채팅, 다른 system의 A2A 요청) 이 프로세스에서 일어나는 run은 전부 보인다. 늦게 구독한 관찰자에게 과거 이벤트를 replay하지는 않는다.
- `collect_events(fn)`은 테스트용 동기 수집기다.
- `AgentError(agent, message)`로 실패한 Agent를 지목한다. 지목되지 않은 예외는 run의 `root_agent`(K: `k_super`, Group: `group_super`, 직접 대화는 그 Agent)로 귀속된다.

| 이벤트 | payload | 발생 위치 |
| --- | --- | --- |
| `agent_start` | `agent, request` | `agent_core.run_super`(K Super / Group Super), `agent_core.run_specialist`(Meeting / News / Advisory) 시작 |
| `agent_token` | `agent, text` | `agent_core.invoke_model`: 모델이 텍스트를 쓰는 동안 조각마다 (tool call 인자는 텍스트가 아니므로 흐르지 않음). 조각을 합친 메시지가 그래프에 들어가므로 판단 로직은 `invoke`와 같다 |
| `a2a_start` | `from, to, request` | Group의 A2A client Tool 진입 (Phase 5a) |
| `a2a_end` | `from, to, response, artifacts?` | 위 Tool 반환 직전. 그 사이의 K 이벤트는 `relayed: true`로 relay된다. `artifacts`: relay된 K Tool 결과에 있던 보고서 참조(`kind: report, id, system, title, filename, recommendation(_label), classification`), 있을 때만 |
| `delegation_start` | `from, to, task` | `delegate_to_*` 진입 |
| `delegation_skipped` | `from, to, reason` | 위임 Tool 진입 시 `principal.agents`에 `to`가 없으면 (`reason: permission`), `to`가 이미 위임 사슬 안에 있으면 (`reason: cycle`). 전문 Agent는 실행되지 않고 위임한 Agent는 나머지로 답한다 |
| `tool_start` | `agent, tool, args` | `agent_core.execute_tool_calls` (Specialist의 Workflow Tool). Super Agent의 직접 대화에서는 `run_super`의 기억 조회(`recall_conversation_memory`, `args.auto`) |
| `tool_end` | `agent, tool, result` | 위 Tool 실행 직후 |
| `agent_end` | `agent, response` | 각 Agent 정상 종료 |
| `delegation_end` | `from, to, response` | 위임 Tool 반환 직전 |
| `error` | `agent, message` | `stream_run`이 예외를 변환 |
| `done` | – | 정상 종료 |

K Super 실행 한 번(Step 3·4·5·6)의 현재 scenario에서의 실제 이벤트 순서 (`tests/test_agents.py`가 검증). 위임 횟수와 대상은 요청에 따라 달라진다:

```text
agent_start(k_super)
→ delegation_start(k_super→meeting)  → agent_start(meeting)  → tool_start → tool_end → agent_end(meeting)  → delegation_end
→ delegation_start(k_super→news)     → agent_start(news)     → tool_start → tool_end → agent_end(news)     → delegation_end
→ delegation_start(k_super→advisory) → agent_start(advisory) → tool_start → tool_end → agent_end(advisory) → delegation_end
→ agent_end(k_super, response=최종 검토 결과)   ← Step 6
→ done
```

Step 번호는 backend에 없다. 이벤트 종류도 Step 3과 같다 (새 이벤트 타입 없음). Step 6의 신호는 K Super의 `agent_end`이며 `response`가 비어 있지 않다.

### Current implementation — API

`backend/app/systems/k_electronics/app.py` (FastAPI; `backend/app/main.py`가 `uvicorn app.main:app`용으로 재노출)

| Endpoint | 역할 |
| --- | --- |
| `GET /api/health` | 상태 확인 (`system` 포함) |
| `GET /api/events` | 관찰 채널. 이 프로세스의 모든 run 이벤트를 SSE로 스트리밍 (Demo Monitor · 플랫폼 UI의 외부 실행 표시용) |
| `POST /api/a2a/run` `{request, trace_id?, caller?, principal?}` | **A2A 수신 표면.** 다른 system의 Super Agent가 보낸 요청으로 K Super 실행(`invocation="a2a"`, 필요한 전문 Agent에게 순차 위임 후 최종 검토 결과 작성). lifecycle을 NDJSON으로 스트리밍하고 `agent_end(k_super).response`가 A2A 응답이다. `trace_id` · `caller`는 이벤트 stamp로만 쓰인다 (업무 payload 아님). `principal`은 상대 system이 대신 요청하는 사용자다: K는 자기 자료에 그 사용자의 등급을 적용하고, 이 run에서는 회의 기록을 바꾸지 않는다 (예외: 업무 요청 접수, 기존 할 일의 리마인더 메일 — 11장 18번 · 21번) |
| `POST /api/a2a/reports` `{id, principal?, principal_token?}` (K) · `POST /api/reports` `{id, principal?}` (K 자체 사용자) | 저장된 경영자문 판단의 투자심의 보고서 PDF. 그 사용자가 판단을 볼 수 있어야 한다(인용한 회의의 등급 · 그룹). 없거나 못 보면 404, 글꼴 · 저장소 없음 503 |
| `POST /api/reports` `{system?, id, principal?, principal_token?}` (Group) | Group 사용자의 보고서 열람 · 내려받기. Group 판단은 자기 저장소에서, K전자 판단(`system: k_electronics`)은 K의 `/api/a2a/reports`에서 같은 서명 사용자로 가져와 그대로 돌려준다 (gateway가 이 엔드포인트를 중계해야 Open WebUI에서 열 수 있음) |
| `POST /api/agents/k-super/run` `{request}` | 사용자 → K Super 직접 대화 (`invocation="direct"`, 위임 없이 답해도 된다). 같은 Agent core |

`backend/app/systems/group/app.py` (FastAPI, `uvicorn app.systems.group.app:app --port 8001`)

| Endpoint | 역할 |
| --- | --- |
| `GET /api/health` | 상태 확인 (`system: group`) |
| `GET /api/events` | 관찰 채널 (relay된 K 이벤트 포함) |
| `POST /api/agents/group-super/run` `{request}` | 사용자 → Group Super 직접 대화. 자기 Specialist에게 위임하거나 A2A Tool로 K에 요청하고 그룹 판단을 쓴다. NDJSON 스트림에 `delegation_*`(Group) · `a2a_start` · relayed K 이벤트 · `a2a_end` · `agent_end(group_super)`가 흐른다 |
| `POST /api/agents/{meeting,news,advisory}/run` `{request}` | 사용자 → Group의 전문 Agent 직접 대화 (`invocation="direct"`, Group 데이터). 같은 Agent core |

K system에도 같은 모양의 `POST /api/agents/{meeting,news,advisory}/run`이 있다 (K 데이터).

Group system에는 Agent를 거치지 않는 **회의 업무 화면용** `POST /api/desk/{overview,mail,flags,items,meeting,schedule,report,minutes,checkin,attendance,watch,control,finalize}`도 있다 (2026-10-30, `library/workflows/meeting_desk`;
`watch`는 전제가 흔들린 결정, `control`은 관제(`meeting_control`), `finalize`는 저장된 초안을 Agent 없이 확정(메일 발송)한다 — 2026-11-03;
`checkin` open · status · close · join과 `attendance` assign · add · remove, `items`의 `action: split`은 2026-11-03, `library/workflows/attendance`). `meeting`은 `attendance` · `recall`도 준다.
요청자(principal) 대신 메일 버튼의 서명된 token으로 담당자를 정하는 `POST /api/mail-action {token, status?, note?}`도 있다 (2026-11-04, `library/workflows/mail_actions`, gateway `/meetings/act/<token>`).
`report` `{meeting_id, kind: minutes|report}`는 저장된 회의록으로 만든 **회의록(양식) · 회의 결과 보고서(개조식) PDF**를 돌려준다 (`library/workflows/meeting_report`, fpdf2 + 나눔 글꼴;
양식은 data.go.kr에 공개된 공공데이터전략위원회 회의록 · 회의 결과를 따름). 같은 PDF가 회의록 메일에 첨부되고, 의장 · 간사 메일에는 결과 보고서도 붙는다.
배포에서는 이 desk API를 Open WebUI 채팅 안의 회의 카드가 부른다 (gateway가 회의 Tool 결과로 답변 끝에 카드 블록을 붙이고 Open WebUI 스크립트가 그림). 회의록 저장 Tool은 회의 시각(start_time · end_time)도 받는다.
사람이 회의 기록과 Agent가 보낸 메일을 목록으로 보고 Compliance 검토 · Action Item 완료 · 실패한 메일 다시 보내기를 직접 누르는 경로다. body는 run과 같은 `principal` / `principal_token`(+ action · mail_ids · reviews · item_id …)이고,
미팅 Tool과 같은 workflow 함수 · 권한 규칙(VISIBLE · can_confirm · can_write)을 쓴다. 배포에서는 gateway의 `/meetings/` 화면이 Open WebUI 로그인 사용자로 이것을 부른다.

모든 run 요청 body는 선택 필드 `principal {email, name, groups, clearance, agents}`와 `principal_token`을 받는다 (`runtime/schemas`). gateway가 Keycloak 로그인 사용자로 채우고,
`agents`는 그 사용자가 쓸 수 있는 전문 Agent id(gateway 권한표; 없으면 제한 없음)로, 위임 Tool이 그 밖의 Agent에는 위임하지 않는다 (11장 20번).
`PRINCIPAL_SIGNING_KEY`(gateway와 backend가 공유)로 HS256 서명한 `principal_token`을 함께 보낸다. `runtime/api.run_identity`가 `runtime/principal.trusted_principal`로 확인한다:
키가 있으면 서명이 맞는 토큰의 사용자만 쓰고, 토큰 없이 사용자를 보내거나 서명 · 만료가 틀리면 **401**, 둘 다 없으면 익명(`MEETINGS_ANONYMOUS_CLEARANCE`). 키가 없으면(로컬 UI · 테스트) `principal`을 그대로 쓴다.
`new_run(..., principal=, principal_token=)`이 `RunContext`에 담는다. 이벤트에는 찍히지 않으며 Agent(LLM)에게도 보이지 않는다. Tool이 `current_run()`으로 읽는다.
Group의 A2A Tool은 자기 run의 principal과 토큰을 K의 `/api/a2a/run`에 그대로 넘긴다 (`runtime/a2a.request_review(..., principal=, principal_token=)`) — K도 같은 키로 검증한다.

### Current implementation — frontend 반영

- `src/live/api.ts` — NDJSON 스트림 클라이언트. `error` 이벤트는 `LiveRunError(agent, message)`로 던진다.
- `src/live/agentEvents.ts` — backend 이벤트 → 기존 `ScenarioEvent`로 변환. 예약·추측 없이 도착한 이벤트만 상태로 바꾼다.
  Workflow 결과 렌더링(`toolResultBlocks`)은 Tool 이름별 `switch`(meeting, news, advisory)이고, 모르는 Tool은 JSON으로 표시한다.
  렌더러가 예상하지 못한 결과 형태(필드 누락, 새 mode, 예외)는 그 결과만 JSON으로 표시한다: 렌더 문제로 run 전체가 중단되지 않는다.
  `run_mna_review`는 평가 가격 배지 · 주요 수치 · 회의 기준 대조 · 시나리오로(권고 없음), `record_advisory_opinion`은 모델의 권고 배지 · 판단 id · 보고서 참조(또는 고칠 점)로 그린다. 값은 전부 backend 결과다.
  보고서 열람 · 내려받기 화면은 배포 UI(Open WebUI, navitech)의 몫이다 (Vite UI에는 두지 않음).
  한 K Super 실행에 위임이 여러 번 있어도 같은 변환이 반복된다. `delegation_end`의 `session_close`에는 UI 전용 `delay`가 있어 다음 세션 창이 열리기 전에 이전 창이 접힌다.
- `src/state/runState.ts` — reducer가 `nodes / edges / messages / sessions` 상태를 만들고, `createEventQueue`가 도착하는 이벤트를 **도착 순서대로 즉시 적용**한다. 이벤트의 `delay`는 상태 변경을 늦추지 않고 다음 이벤트만 보류한다. 제품 UI(탭마다 하나)와 Demo Monitor가 같은 것을 쓴다.
- 실패 시 backend가 지목한 Agent를 error로 표시하고 실행을 **중단**하며 열린 세션을 닫는다. mock으로 대체하지 않는다.

| backend 이벤트 | UI |
| --- | --- |
| `agent_start`(super) | 노드 status "요청 분석 중..." |
| `delegation_start` | delegation 세션 열림(실제 위임 문장) · 대상 노드 active · edge active |
| `agent_token` | 세션(또는 전사)에서 그 Agent의 응답 초안이 제목 없이 제자리에서 자란다(`message_delta`, 깜빡이는 caret). `agent_end`의 최종 메시지(제목 있음)가 초안을 대체하고, tool call · 위임 · A2A로 넘어가면 초안은 제목 없는 진행 메모로 확정된다(`message_commit`) |
| `tool_start` | 노드/세션에 실제 Workflow 이름, status "실행 중" |
| `tool_end` | 세션에 Workflow 인자·결과 메시지 |
| `agent_end`(specialist) | 세션에 최종 응답, 노드 completed, edge completed |
| `delegation_end` | 세션 닫힘, 위임자 status "결과 수신" |
| `agent_end`(super) | 열린 세션(또는 전사)에 그 Super의 최종 응답 메시지(실제 `response` 문자열 그대로). 노드 completed는 `a2a_end`(상대 Super) 또는 run의 `done`(root)이 담당 |
| `a2a_start` / `a2a_end` | A2A 세션 열림(실제 요청문) · 상대 Super 노드 active / 세션 닫힘(result = 실제 응답) · 상대 노드 completed |
| `error` | 해당 노드 error, 오류 메시지, 열린 세션 닫힘, `error` 상태 |

모든 탭이 직접 대화다(`platform/usePlatformChats.ts`). mock 응답 경로는 없다. 직접 대화에서 Tool 없이 답하면 `tool_start`가 없으므로 Workflow 이름 없이 응답 메시지만 붙는다.

### Current implementation — 제품 UI (Phase 7, `/group` · `/k`)

`src/platform/`:
- `config.ts` — 플랫폼마다 다른 것만: 제목, 탭 4개(id · 라벨 · backend 경로 · 헤더 · 예시 요청), `resolveAgent`. `GROUP_PLATFORM`은 자기 Specialist를 `group_*` id로 보여 relay된 K Specialist(`meeting` 등)와 구분한다. `K_PLATFORM`은 backend id 그대로.
- `usePlatformChats.ts` — 탭마다 전사 · 세션 상태(`RunnerState`)를 유지한다. `send(tab, text)`는 그 탭의 backend 엔드포인트에 NDJSON 요청을 보내고, 도착하는 이벤트를 같은 mapper · reducer로 적용한다(사용자 메시지 추가 → root `agent_start` → 이벤트 → `agent_complete`, 실패 시 backend가 지목한 Agent로 `scenario_error`). 탭을 바꿔도 각 전사가 남는다.
- `PlatformApp.tsx` — Header · Sidebar(설정의 탭) · ChatPanel · `SessionWindows`. 그래프 · Step · toolbar 없음. A2A / 위임 세션창은 채팅 옆에 열렸다가 요청 카드로 접힌다 (제품 기능).
- `reducer`의 `scenario_error`는 열려 있던 세션을 모두 닫는다 (다음 요청이 옛 세션으로 라우팅되지 않도록).
- `useInboundRuns.ts` — A2A 수신 표면이 있는 플랫폼(K)에서 자기 backend의 관찰 채널을 구독해 `origin: a2a`(relay 아님) run을 Super 탭에 보여 준다: root `agent_start`에 "외부 A2A 요청 · 그룹" A2A 세션을 열고(요청문), 이후 이벤트를 같은 mapper로 적용(위임 창 중첩, K Super 응답 스트리밍), `done`에 "응답 반환"으로 닫는다. Sidebar 배지는 큐가 비워진 뒤 꺼진다.
- `src/main.tsx`: `/group`(기본) · `/k` · `/monitor`.
- 검증(headless): `/group`에서 예시 요청 → A2A 세션창 안에 K의 위임 창이 차례로 열리고 닫힘 → "그룹 최종 판단" 메시지, 같은 시간 `/monitor`는 8/8 완료. `/k`에서 뉴스 직접 채팅(Tool 결과 + 응답)과 K Super 직접 채팅(미팅 위임 창 → "K전자 검토 결과").

### Current implementation — Demo Monitor (Phase 6, `/monitor`)

테스트 · 발표용 관찰 화면이며 제품 UI의 navigation에 없다. `src/main.tsx`가 URL 경로로 화면을 고른다 (`/monitor` → `DemoMonitor`, `/k` → K UI, 그 외 → Group UI). 라우터 의존성은 없다.

- `src/live/api.ts` `subscribeAgentEvents(url)`: backend `GET /api/events`(SSE)를 브라우저 `EventSource`로 구독한다. Vite dev proxy는 `/api` → :8000(K), `/group-api` → :8001(Group, `/api`로 rewrite).
- `src/hooks/useDemoObserver.ts`: Group backend의 관찰 채널 하나를 구독한다. relay 덕분에 K의 lifecycle도 같은 채널에 흐른다.
  그 system에서 시작된 run(relay되지 않은 첫 `agent_start`)이 오면 새 화면을 시작하고(요청문을 사용자 메시지로), 그 run과 `trace_id`가 같은 relayed 이벤트를 포함해 모든 이벤트를 도착 순서대로 같은 mapper · reducer에 적용한다.
  `done`이면 root Agent completed + `scenario_complete`, `error`면 backend가 지목한 Agent로 `scenario_error`(relay된 K의 오류가 먼저 오면 그것을 쓴다). 아무것도 시작하지 않는다.
- `src/monitor/steps.ts`: Step 1~8 해석(11장 8번 표). backend에는 Step이 없다.
- `src/live/agentEvents.ts`의 mapper는 `a2a_start`(A2A 세션 열림 · 상대 Super 노드 active · A2A edge) / `a2a_end`(세션 닫힘, result = 상대의 최종 응답, 상대 노드 completed)를 알고,
  `resolveAgent(system, agent)` 옵션으로 backend id를 화면의 `AgentId`로 바꾼다. 전체 그래프에서는 Group system의 `meeting` / `news` / `advisory`가 `group_meeting` / `group_news` / `group_advisory`가 된다 (`resolveForFullGraph`).
- `src/types/agent.ts`: `AgentId`에 `group_meeting` · `group_news` · `group_advisory` 추가. 그래프는 `GraphUniverse`(노드 · 좌표 · pool)를 받으며 `DEFAULT_UNIVERSE`(6노드, `AgentGraph`의 기본값)와 `FULL_UNIVERSE`(9노드 · pool 둘, Monitor가 사용)가 있다.
- 검증: headless Chromium으로 `/monitor`를 열고 curl로 Group에 요청을 보내면 Step 1 → 8이 실제 이벤트로만 전진하고, Group 회장 · Group Super · K Super · K Specialist 3개가 completed, 호출되지 않은 Group Specialist는 idle로 남는다.

---

## 7. 개발 전략: vertical slice

전체를 한 번에 다시 쓰지 않는다. 처음에는 deterministic 8-step demo의 mock Step을 **한 Step씩 실제 실행으로 교체**했고(Step 3 → 4 → 5 → 6),
2026-10-12에는 그 위에서 **두 Agent System으로의 재편을 Phase 단위**로 진행했다 ([11장](#11-목표-구조와-전환-계획-2026-10-12-결정)).
각 단계는 그 시점의 데모가 그대로 동작하는 상태로 끝나야 하며, 동작 변화 없는 정비(Phase 1·2)와 기능 추가를 섞지 않는다.

- 실패 시 mock fallback은 하지 않는다. backend가 꺼져 있거나 Agent가 실패하면 실행은 오류 상태로 멈춘다.
- mock scenario 파일(`scenarioEvents.ts` 등)과 옛 단일 앱은 Phase 8에서 제거했다. 남아 있는 고정 문장은 예시 요청(`platform/config.ts`)뿐이다.

---

## 8. 데모 scenario와 구현 상태

데모 scenario: **NeuroEdge(뉴로엣지) 인수 검토**. 고정된 scenario 파일은 없다. Group UI의 그룹 슈퍼에이전트 탭에 요청(예시 요청 버튼)을 보내면 Group Super가 실제로 판단해 실행한다.
아래 Step은 Demo Monitor가 실제 이벤트에서 해석하는 표시이며, 어떤 Step이 어떤 순서로 나오는지는 Agent들의 실제 행동이 정한다.

| Step | 내용 | 상태 | 실행 주체 |
| --- | --- | --- | --- |
| 1 | 회장 → Group Super. 인수 검토 요청 | **REAL** | Group UI(`/group`) → `POST /group-api/agents/group-super/run` (Group backend :8001). Group Super `agent_start` |
| 2 | Group Super → K Super. A2A 인수안 검토 요청 | **REAL** | Group Super의 Tool `request_k_electronics_review` → K `POST /api/a2a/run` (HTTP). 요청문은 Group Super가 쓴다. `a2a_start` → A2A 세션 |
| 3 | K Super → Meeting Agent → `run_meeting_context_retrieval` | **REAL** | K backend :8000. K 이벤트는 Group 스트림에 relay되어 A2A 세션 안에 위임 세션으로 보인다 |
| 4 | K Super → News Agent → `run_news_briefing`(`company`, `purpose="risk"`) | **REAL** | 같은 K Super 실행 안에서 Meeting 결과 수신 후 순차 위임 |
| 5 | K Super → Advisory Agent → (KG · 미팅 · 뉴스 조회) → `run_mna_review` → `record_advisory_opinion` | **REAL** | Advisory가 필요한 근거를 직접 조사(조회 전용 위임은 Step 3·4로 표시) · 계산 · 판단 · 기록, 보고서 참조 |
| 6 | K Super가 전문 Agent 결과 종합 → K전자 차원의 최종 검토 결과 | **REAL** | 같은 K Super 실행의 마지막 `model` 턴. Tool 호출 없이 응답 → `agent_end(k_super)` |
| 7 | K Super → Group Super. A2A 응답 | **REAL** | K의 최종 응답 텍스트만 Group Tool이 반환 → `a2a_end` → A2A 세션 닫힘(result = 실제 응답) |
| 8 | Group Super → 회장. 그룹 투자심의 최종 판단 | **REAL** | Group Super의 마지막 `model` 턴 → `agent_end(group_super)`. Group Super가 자기 Specialist에게도 위임할 수 있다(모델 판단) |

Step 번호는 Demo Monitor(`/monitor`)만 표시한다. 제품 UI에는 Step도 그래프도 없다.

직접 대화 탭 (모두 REAL, 플랫폼별):

| 플랫폼 UI | 탭 | backend |
| --- | --- | --- |
| Group (`/group`) | 그룹 슈퍼에이전트 · 경영자문 · 뉴스 · 미팅 | `/group-api/agents/{group-super,advisory,news,meeting}/run` (:8001, Group 데이터) |
| K Electronics (`/k`) | K전자 슈퍼에이전트 · 경영자문 · 뉴스 · 미팅 | `/api/agents/{k-super,advisory,news,meeting}/run` (:8000, K 데이터) |

Super 탭도 직접 대화다(`invocation="direct"`). 인사에는 Tool 없이 답하고, 검토 요청에는 위임 · A2A 세션이 채팅 옆 창으로 열린다.

---

## 9. Step 3·4·5·6의 현재 architecture

의도:

```text
K Electronics Super
    ↓ LLM 판단 (tool calling)
delegate_to_meeting_agent(task)
    ↓
Meeting Agent
    ↓ LLM 판단 (tool calling)
run_meeting_context_retrieval(query, topics)
    ↓
meetings.json
    ↓
Meeting Agent 최종 응답 (한국어)
    ↓ ToolMessage
K Super
    ↓ LLM 판단 (Meeting 결과를 보고 다음 위임 결정)
delegate_to_news_agent(task)
    ↓
News Agent
    ↓ LLM 판단 (tool calling)
run_news_briefing(query, purpose="risk", company, topics)
    ↓
news.json
    ↓
News Agent 최종 응답 (한국어)
    ↓ ToolMessage
K Super
    ↓ LLM 판단 (Meeting · News 결과 중 Advisory에 필요한 맥락을 task 문장에 직접 씀)
delegate_to_advisory_agent(task)
    ↓
Advisory Agent
    ↓ LLM 판단 (필요한 근거만, 순서 고정 없음 — 2026-11-22)
query_enterprise_kg · lookup_advisory_reviews · ask_meeting_agent / ask_news_agent (조회 전용)
    ↓ LLM 판단 (회의 기준 → criteria, 새 사건 · What-if → scenarios)
run_mna_review(query, company, price_trillion_krw, scenarios, criteria)  — 수치만, 권고 없음
    ↓ LLM 판단 (CEO · CFO · CTO 관점, 최종 권고)
record_advisory_opinion(...)  — 검증 → 저장 → (report) 보고서 참조
    ↓
Advisory Agent 최종 응답 (한국어)
    ↓ ToolMessage
K Super
    ↓ LLM 판단 (요청의 항목에 대한 결과가 모두 있음 → 추가 위임 없음)
최종 검토 결과 (Tool 호출 없는 AI 응답, 한국어) → END, agent_end(k_super)
```

위 흐름에서 위임 대상과 횟수는 요청이 정한다. 코드에는 "Meeting → News → Advisory" 순서도, "세 번 위임 후 종료"도 없다.

코드 대응:

| 단계 | 코드 |
| --- | --- |
| A2A 요청 도착 | Group Super의 Tool `request_k_electronics_review` → `runtime/a2a.request_review()` → K `POST /api/a2a/run` |
| API | `systems/k_electronics/app.py` `a2a_run` → `ndjson_run(lambda: run_k_super(request, invocation="a2a"), new_run(system="k_electronics", root_agent="k_super", origin="a2a", trace_id, caller))` |
| K Super LLM 판단 | `agent_core.build_super_graph`의 `call_model`: `SystemMessage(SPEC.system_prompt + 호출 맥락)` + `bind_tools(SPEC.tools)`. 둘 다 `k_super.py`가 Registry에서 `skills_for` / `tools_for("k_super")`로 받은 것 |
| 위임 | `agent_core.build_super_graph`의 `run_tools` → `systems/k_electronics/tools/delegate_to_*.invoke` → `delegation_start` emit → `run_*_agent(task)` |
| 전문 Agent LLM 판단 | `agent_core.build_specialist_graph`의 `call_model` (각 Agent 모듈이 Registry에서 받은 `SYSTEM_PROMPT`, `TOOLS` + 호출 맥락 문단) |
| Workflow Tool 실행 | `agent_core.execute_tool_calls` → `tool_start` emit → `systems/k_electronics/tools/run_*`(library factory instance).invoke → `library/workflows/*` → `tool_end` emit |
| 응답 | `agent_core.run_specialist`: delegation이면 Tool 호출 검사 → `final_response` → `agent_end` emit → 반환 → `delegation_end` emit → `ToolMessage` |
| 다음 위임 / 종료 | `agent_core.build_super_graph`: `tools → model` 고정 엣지. 다음 `model` 턴이 Tool을 호출하면 `route_on_tool_calls` → `tools`, 아니면 → `END` |
| 종합 (Step 6) | 마지막 `model` 턴의 AI 응답. `agent_core.run_super`가 근거 검사(`a2a`: 위임 1회 이상, 응답 비어 있지 않음) 후 `agent_end(k_super, response)` emit |
| UI 반영 | K 이벤트가 Group Tool에 의해 relay → Group UI: `agentEvents.ts` mapper → `state/runState.ts` reducer(A2A 세션 안의 위임 세션). Demo Monitor: 같은 mapper · reducer + `monitor/steps.ts`(Step 3 / 4 / 5 / 6) |

LLM: `backend/app/runtime/llm.py` — 기본은 `ChatOllama`, Ollama Cloud(`https://ollama.com`), 기본 모델 `deepseek-v4.1-flash`, `OLLAMA_API_KEY` 필요. `LLM_PROVIDER=openai`이면 `ChatOpenAI`로 OpenAI 호환 API(`OPENAI_API_KEY` · `OPENAI_MODEL` · `OPENAI_BASE_URL`, 예: Groq의 `openai/gpt-oss-120b`)를 쓴다. 키는 `backend/.env`에 두고 Git에 넣지 않는다.

테스트:

| 파일 | LLM 필요 | 검증 내용 |
| --- | --- | --- |
| `backend/tests/test_workflow.py` | 아니오 (테스트 DB) | 회의 조회 workflow — 회의 저장소 seed 위에서 기존 검색 결과 그대로, 등급 필터(대외비 회의는 사내 사용자에게 읽히지 않음), id · 기간 조회 |
| `backend/tests/test_meeting_records.py` | 아니오 (테스트 DB) | 회의록 초안 → 확정(담당 · 기한 없으면 확정 안 됨) → 정정(사유 필수, snapshot, Action Item 유지), 쓰기 권한(등급 · A2A), 진행 조회(지연 순 · 건수 · 담당 · 기간 · 키워드), 갱신 이력과 후보, 일정 예약 · 이월 · 취소, viewer가 run의 principal에서 오는지, system별 저장소 분리, 저장소 없음 → 오류 결과 |
| `backend/tests/test_news_workflow.py` | 아니오 (테스트 DB) | 뉴스 리스크 view(`run_news_briefing`의 `company_risk`)를 초기 데이터가 등록된 system 저장소로 (기업 이름 · 연결된 영문 이름, category 필터, 정렬, 후속 보도 묶기 · 추세, 확인 사항, 우호적 보도, 등록 기사의 id · 날짜 · 매체 유지, 저장소 없음 → 오류), NeuroEdge · Group 결과가 `tests/news_risk_golden.json`과 같은지(회귀 방지) |
| `backend/tests/test_news_briefing.py` | 아니오 | 브리핑 view (단계 순서, 다른 매체의 같은 이야기 = 한 topic, 기사 · 사건 LLM 분석과 실패 시 규칙(stance는 추측하지 않음), 근거 기사 id 검증, 근거 구절이 원문에 없는 사실은 버림 · 잘못 인용한 기사 id 바로잡음 · 숫자가 바뀐 구절은 불일치, 매체 1곳 = 단독 보도 · 독립 매체 2곳 = 확인됨 · 통신사 기사 전재 두 곳 = 단독 보도, 같은 사건을 매체마다 다르게 보도하면 기사별 stance · 매체별 논조가 갈림(topic 값 복사 회귀 방지), risk와 stance 독립, risk purpose, 시나리오 기사가 같은 파이프라인 · 등록된 분석으로 브리핑됨, `days` 기본값 = 조회 기간 · 상한) |
| `backend/tests/test_news_pipeline.py` | 아니오 (가짜 웹, 저장소 테스트는 테스트 DB) | 피드 파싱(RSS · Atom · sitemap · EUC-KR · 깨진 XML), URL identity, 본문 추출 · 정제 · fallback · `usage_notice`, robots · 차단 · 봇 확인 페이지 · 연결 오류, schema 버전 적용, 발견 · 본문 예산 · TTL · 중복 저장 방지 · 실패 기록 · 본문 검색 |
| `backend/tests/test_news_live.py` | 아니오 (가짜 웹 + 테스트 DB) | 요청 한 번으로 전체 파이프라인, 두 번째 요청은 저장소 재사용(요청 0건) · 사건 id 유지, 다른 매체 후속 보도가 기존 사건에 합류, live 브리핑의 출처 · freshness · coverage, 두 Tool의 live 계약(`risks[].source.id`), live 리스크 view가 기사별 risk · stance를 씀, 기사 분석 저장 · 재사용(두 번째 요청은 사건 분석만), 통신사 기사 독립 보도 1회 집계, DB 중단 시 오류 결과, 초기 데이터 반복 등록 시 중복 없음 · id · 날짜 · 사건 유지 · KG 조회, 등록 기사와 RSS 기사가 한 저장소에서 함께 검색 · 분석(모델에는 분석이 없는 새 기사만), 하이브리드 검색(가짜 임베더: 키워드가 놓친 기사를 의미로 찾음 · 벡터 저장과 재사용 · 양쪽에서 찾은 기사 우선 · 모델 장애 시 키워드 fallback · 의미 검색이 다른 기업 기사를 리스크에 넣지 않음), 실제 `embeddinggemma`로 개념형 질의(로컬 Ollama 없으면 skip) |
| `backend/tests/test_news_entities.py` | 아니오 (테스트 DB) | 엔티티 id = KG id, 이름 규칙(조사 · 긴 이름 · 띄어쓰기 · 제외 이름 · 동명의 확인 낱말), 태깅(새 기사만 · 이름이 바뀌면 전체 · 엔티티 검색은 태깅된 기사만 · 먼저 시작한 수집이 저장한 기사도 · 같은 시각 기사가 배치 경계에 걸려도), 여러 낱말 기업 이름 · 엔티티가 없는 기사는 다른 낱말이 맞아도 제외, 낱말 묶음 대부분 맞춤 · 맞힌 순, 리스크 낱말 · 모델 표기 확장(질의별 저장 · 실패 시 하루 뒤), N2 질의("K바이오 핵심인력 이탈"), 주기 수집의 여러 schema · 태깅 |
| `backend/tests/test_news_watch.py` | 아니오 (테스트 DB) | 관심 목록(사용자별, 기업 = 엔티티, 로그인 · 쓰기 권한), 브리핑의 출처 번호(같은 기사 같은 번호) · 단독 보도 표시 · 리스크 · 새 소식 없음 · 일반 텍스트, So-What(회사 기록의 유효한 결정만 · 모델 답에서 주지 않은 번호 · ref 버림 · 규칙 fallback), `briefing` 재사용과 하루 지나면 새로 · 등급이 바뀌면 새로, 사용자 별칭이 기업 데이터 엔티티를 바꾸지 않음, 배경 작업(시각 전 없음 · 사용자마다 한 번 · 주간 요일), 실제 브리핑 workflow로 K 등록 기사(11/17 공급계약 중단) 브리핑 |
| `backend/tests/test_advisory_judgement.py` | 아니오 | 경영자문 계산(DCF가 데이터의 현금흐름에서 계산 · 데이터를 바꾸면 값이 바뀜, 고객 손실 시나리오가 매출 · FCF · 가치 · 발주 비율로 이어짐, 가격 · 할인율 · 특허 손실, 권고 없음), 판단 검증(모르는 id · 근거 없는 수치 · 미충족 회의 기준 · 관점별 수치 · 조건 · 평가 가격 · 재평가), 근거 장부 합치기, 조회 전용 위임(A2A run에서도 쓰기 없음), 순환 위임 거부, 위임 Tool은 tool 이벤트 대신 위임 이벤트 |
| `backend/tests/test_advisory_reviews.py` | 아니오 (테스트 DB) | scripted model로 경영자문이 미팅 Agent에 직접 조회 → 계산 → 근거 없는 수치 거부 후 고쳐 기록 → 저장(등급 3 · 회의 코드) → 낮은 등급은 못 봄, 재평가가 이전 판단을 조회 · 인용, 조회 위임 중 리마인더 거부, 보고서 참조가 K → Group A2A로(코드로 수집, a2a_end · 답변 첨부 줄) · Group `/api/reports`가 K에서 PDF를 가져옴, K `/api/a2a/reports`의 등급 확인 |
| `backend/tests/test_advisory_report.py` | 아니오 (나눔 글꼴 없으면 렌더 테스트 skip) | 투자심의 보고서 PDF (최초 · 재평가 + 이전 판단 · 데이터가 적은 기업 · 근거 없는 판단에서도 생성, 파일명, 주 분석 선택) |
| `backend/tests/test_advisory.py` | 아니오 | K · Group 경영자문 Agent를 scripted model로: lifecycle 이벤트가 답변 생성 전에 스트림에 도착, Tool 후 실패 시 이미 보낸 이벤트 보존, Tool `error` → 모델의 자체 정정, 가격 · 시나리오가 같은 모델로 계산(권고 없음, 분석 id 구분), K Super → 경영자문 위임(A2A 수신 경로) |
| `backend/tests/test_capabilities.py` | 아니오 | Registry 내용(kind, allowed_agents), Tool 정의가 source of truth, Agent가 Registry subset을 쓰는지, Skill이 system prompt에 들어가는지 |
| `backend/tests/test_souls.py` | 아니오 | 모든 Agent의 `IDENTITY`가 `load_soul(__file__)` 호출 하나로만 정해지고(AST 검사) `SYSTEM_PROMPT`가 SOUL 파일 + Registry Skill로 조립되는지, Agent 없는 SOUL 파일이 없는지, BOM · CRLF 파일도 같은 prompt가 되는지, 없거나 빈 · UTF-8이 아닌 파일이면 시작 시 실패하는지 |
| `backend/tests/test_k_super.py` | 아니오 | `route_on_tool_calls`(tool call → tools, 일반 응답 → END), `tools → model` 고정 엣지, scripted model(`agent_core.get_chat_model` patch) + stub 위임 Tool로 만든 그래프(`k_super.build_k_super` patch)로 `run_k_super`: 일부 전문 Agent만 쓰고 답해도 정상 종료 · 위임 없는 응답과 빈 응답은 `AgentError` |
| `backend/tests/test_events.py` | 아니오 | emit / collect / stream / error 귀속(root_agent) / run 식별자 stamp(relay된 stamp 유지) / HUB publish·subscribe·keep-alive / SSE 형식 / `.env` 경로 |
| `backend/tests/test_k_app.py` | 아니오 | K app 표면을 scripted model로 end-to-end: `/api/a2a/run`이 K Super → Meeting → Tool 체인을 돌리고 trace_id · caller · origin을 stamp, 위임 없는 답은 `error`, `/api/agents/k-super/run`은 위임 없이 답해도 정상 |
| `backend/tests/test_group.py` | 아니오 | Group Registry 내용(12개), Agent가 Registry subset을 쓰는지, 위임 Tool의 from/to, Group Tool instance가 Group 데이터만 읽는지(K와 분리), A2A Tool이 K lifecycle을 relay하고 최종 응답만 반환, K 실패·연결 실패를 `k_super`로 귀속, Group app → K app 프로세스 내 end-to-end, Group Super → 자기 Specialist 위임, Specialist 직접 endpoint |
| `backend/tests/test_group_workflows.py` | 아니오 (회의 · 뉴스는 테스트 DB) | 라이브러리 workflow 3개를 Group 데이터로 실행 |
| `backend/tests/test_boundaries.py` | 아니오 | import 경계: runtime은 library·systems를, library는 systems를, system은 다른 system을 import하지 않음. system마다 registry.py와 data/ 존재 |
| `backend/tests/conftest.py` | – | 모든 테스트에서 `MEETINGS_DATABASE_URL` · `NEWS_DATABASE_URL`을 지운다. `meeting_db` fixture: `MEETINGS_TEST_DATABASE_URL`(이름에 test가 든 버릴 DB)의 `kelec` · `grp` schema를 지우고 다시 seed. `news_db`: 같은 DB의 `kelec_news` · `grp_news`를 지움(처음 쓸 때 `data/news.json`으로 다시 등록). 변수가 없으면 해당 테스트 skip. 실제 언론사 피드는 읽지 않음(테스트가 준 피드만), 임베딩 모델 끔(`NEWS_EMBED_MODEL=none`), localhost 밖 네트워크 차단 |
| `backend/tests/test_agents.py` | 예 (`OLLAMA_API_KEY` 없으면 skip, 테스트 DB 필요) | Meeting / News / Advisory Agent 단독 실행, K Super 직접 대화(인사에는 위임 없이 · 회의 기준 요청에는 Meeting 위임), Group Super → K A2A 실제 왕복(relay된 K 위임 세 건, 그룹 판단; Group 자체 위임은 허용) · Group 직접 인사 · Group 미팅 에이전트 직접 대화(Group 데이터), 미팅 에이전트가 transcript로 회의록 초안을 저장(확정하지 않음) · 지연 Action Item 조회, K Super가 NeuroEdge 요청에 Meeting → News → Advisory를 각각 별도 model 턴에서 순차 위임하고 Advisory task에 회의 기준·외부 리스크를 담았는지(`context_signals`), 마지막에 Tool 호출 없는 최종 응답(본실사 판단 포함)으로 끝나는지, 회의 결정사항만 묻는 요청에는 Meeting에게만 위임하고 답하는지, NDJSON API, 경영자문 직접 대화의 개념 질문(Tool 없음) / 실제 검토(Tool 사용), delegation 경로의 Tool 검사 |

---

## 10. 현재 구현과 목표 구조의 차이

| 영역 | Current implementation | Target architecture |
| --- | --- | --- |
| Capability 정의 | 각 system의 `registry.py`에서 Agent별 Skill / Tool subset 제공. frontend에 Workflow 이름 상수 없음 | 같음 |
| K Super 그래프 | `tools → model` 루프. 모델이 Tool 없이 응답하면 `END`, 그 응답이 종합 결과 | 같음 |
| Group Super | REAL (Group system + Group UI) | 같음 |
| A2A | REAL: Group Tool → K `/api/a2a/run` HTTP, 최종 응답만 Agent에 전달, lifecycle은 관찰용 relay. Group UI가 Group backend를 쓴다 | 같음 |
| Meeting 데이터 | Postgres 회의 저장소(system별 schema, fixture로 seed, 번호 migration). 회의록 · 결정 · Action Item · 진행 이력 · 일정 · 녹음 transcript(id로 가져와 1년 보관) · Compliance 검토 · 메일 발송함 · 다른 system의 업무 요청. 키워드 + 임베딩(pgvector) 하이브리드 RRF 조회 | + 메일 회신으로 진행 갱신 |
| 사용자 맥락 | gateway가 서명한 `principal_token`의 사용자를 run이 들고 Tool이 읽음 (A2A로 그대로 전달). 미팅 Tool만 사용 | 다른 Tool(뉴스 · 자문 자료 등급)도 같은 규칙 |
| News 데이터 | system별 Postgres 뉴스 저장소(`kelec_news` / `grp_news`, 사건 영속, 키워드 + 임베딩 하이브리드 검색) 하나: `data/news.json`을 초기 데이터(기사 · 사건 · 분석 · 언급)로 등록하고 언론사 RSS · 뉴스 sitemap → 본문 추출로 모은 기사를 같은 테이블에 쌓는다. 요청 시 수집 + 주기 수집 CLI가 같은 파이프라인, 조회 기간 기본 120일 | 검색 API 등 추가 출처(미결정). KG의 엔티티 id를 `news_mentions.entity_ref`에 되돌려 쓰기(미구현, 지금은 KG 쪽 `kg_mention_links`에만 있음) |
| Advisory 데이터 | `data/companies.json` 고정 fixture + 결정적 규칙 evaluator | 실제 재무 모델 / 밸류에이션 / 실사 데이터 (evaluator만 교체) |
| Workflow 결과 렌더링 | `toolResultBlocks`가 Tool 이름별 `switch` (meeting, news, advisory 전용 렌더) | Tool이 늘어나도 frontend가 Tool별 지식을 과도하게 갖지 않는 방식 (미결정) |
| Super Agent의 대화 기억 | 2-Tier 기억: 직접 대화를 사용자별로 저장 · 임베딩(pgvector + pg_trgm RRF · 시간 감쇠 · 지시어 보강)하고, 상시 지시 · 선호(`mem_preferences`)를 별도 추출 · 충돌 갱신 · 철회해 주제 무관 자동 주입 (A2A 제외) | 에피소드 대화 요약 · 통합, 지시의 유효기간, gateway `chat_id`로 대화 단위 구분, 삭제 동기화 (미결정) |
| 상위 Agent로의 결과 전달 | 최종 응답 문자열만 `ToolMessage`. Advisory에 필요한 이전 결과는 K Super가 쓴 `task` 문장으로만 전달. 종합도 K Super가 history의 텍스트만 보고 쓴다 | 필요 시 범용 `artifacts` / `context` 구조 (미결정) |
| K Super 최종 응답의 frontend 표시 | `agent_end.response` 문자열을 그대로 메시지로 표시 (줄바꿈 유지) | 같음 또는 구조화 표시 (미결정, 12장 4·5번) |
| 오류 귀속 | `AgentError`가 없으면 run의 `root_agent`로 귀속 | 실행 중인 Agent에 정확히 귀속 |

---

## 11. 목표 구조와 전환 계획 (2026-10-12 결정)

Step 7·8을 real로 바꾸는 대신, 시스템을 **같은 플랫폼 기반 위의 독립된 Agent System 두 개**로 재편한다.
이 장은 결정된 목표와 단계다. 각 단계가 끝나면 그 시점의 사실을 8장·10장과 이 장의 상태 표에 반영한다.

### 목표 구조

| 실행 단위 | 성격 | 내용 | 이벤트 소스 |
| --- | --- | --- | --- |
| K Electronics backend (현 :8000) | 제품 | 공통 runtime + K system. 직접 채팅 4개(K Super 포함), A2A 수신 표면, 관찰 채널 | 자기 run |
| Group backend (:8001) | 제품 | 공통 runtime + Group system. 직접 채팅 4개, K전자에 대한 A2A client, 관찰 채널 | 자기 run |
| Group UI | 제품 | 탭 4개(Group Super · 경영자문 · 뉴스 · 미팅) + 협업 세션창. 그래프 없음 | Group backend의 요청자 NDJSON 스트림 |
| K UI | 제품 | 탭 4개(K Super · 경영자문 · 뉴스 · 미팅) + 협업 세션창. 그래프 없음. 외부 A2A 요청은 K Super 탭에 수신 카드 + Sidebar 배지 | K backend의 요청자 스트림 + 관찰 채널(`origin: a2a` run만) |
| Demo Monitor | 테스트·발표 전용 | 그래프 · Step 1~8 · 노드 상태 · A2A/위임 edge. 제품 navigation에 없는 별도 URL | Group backend의 관찰 채널 |

소유 경계:

| 영역 | 공통 runtime | 공용 Capability 라이브러리 | 각 system 소유 |
| --- | --- | --- | --- |
| Agent core | Specialist core · Super core · invocation 개념 | | `AGENT_ID` · `IDENTITY` · SPEC |
| Capability | `Skill` / `Capability` 타입, Registry 메커니즘 | 회의 · 외부 리스크 · M&A 검토 · 위임 Skill 본문, 데이터 경로를 받는 workflow 함수, Tool factory | Registry 내용(`CAPABILITIES`, `allowed_agents`), 라이브러리 Tool을 자기 데이터에 바인딩한 instance, `delegate_to_*`, A2A client Tool |
| Data | | 뉴스 피드 목록(`news/feeds.json`), schema SQL | fixture 파일, Postgres의 자기 schema(회의 `kelec` / `grp`, 뉴스 `kelec_news` / `grp_news`) (K와 Group이 같은 구조의 데이터를 따로 가진다. Group이 K 데이터를 읽지 않는다) |
| 이벤트 · API | emit / run context(run_id · system · origin · trace) / stream_run / 관찰 hub + SSE / NDJSON 래퍼 / A2A 요청·응답 형식 | | 엔드포인트 목록, 포트, 오류 귀속 기본 Agent |
| Frontend | NDJSON client · SSE client · mapper · reducer · Sidebar/ChatPanel/SessionWindows · 표시 이름 catalog | | 플랫폼 설정(탭, 헤더, backend 주소), Tool별 결과 렌더 |

두 system은 서로의 Agent · Tool · Workflow · Data · Registry를 import하거나 호출하지 않는다 (import 경계 테스트로 고정).

### 결정 사항

1. **A2A 프로토콜.** Group Super의 Capability Tool(K전자 검토 요청)이 K backend의 A2A 수신 엔드포인트를 HTTP로 호출한다. K는 `POST /api/a2a/run`에서 NDJSON lifecycle 스트림을 돌려주고 `agent_end(k_super).response`가 최종 응답이다.
   Group Super **Agent**는 최종 응답 텍스트만 `ToolMessage`로 받는다. K의 lifecycle 이벤트는 Group Tool이 **관찰 정보로** 자기 run에 다시 emit한다(`system` 태그 + relayed 표시). Group UI는 이것으로 A2A 세션 안에 K의 위임 세션을 중첩해 그린다.
2. **관찰 채널.** runtime의 프로세스 내 hub가 `stream_run`의 이벤트를 복사하고, 각 backend가 `GET /api/events`를 SSE로 연다. 요청자 스트림은 그대로 유지한다.
3. **Agent id.** `meeting` · `news` · `advisory` 같은 id는 system 내부 이름으로 유지하고, runtime이 모든 이벤트에 `system` 태그를 붙인다. id 개명은 하지 않는다.
4. **Super Agent invocation.** Specialist와 같은 규칙: `direct`(사용자 직접 대화)는 근거 검사 없이 Skill 지침에 따르고, `a2a`(A2A 수신)에서만 "위임 1회 이상 · 응답 비어 있지 않음" 검사.
5. **Group Super의 Capability.** A2A client Tool **과** 자기 Specialist 3개에 대한 `delegate_to_*` Tool을 모두 가진다. NeuroEdge 요청에서 K전자 A2A를 택하는 것은 Registry 제한이나 하드코딩이 아니라 요청 내용과 Skill/Tool 설명에 따른 모델 판단이다.
6. **오류 전파.** K 실패는 Group에서 `k_super`로 귀속한 `AgentError`로 중단한다. mock 대체 없음.
7. **Specialist 재사용.** Specialist core · Skill 본문 · workflow 함수 · Tool의 이름/설명/schema는 공용 라이브러리. system마다 새로 쓰는 것은 정체성 문장, Registry 등록, 데이터 파일, Tool 바인딩뿐이다.
8. **Step 1~8.** backend에는 없다. Demo Monitor가 이벤트를 해석한다: Group `agent_start` → 1, `a2a_start` → 2, relayed `delegation_start`(meeting/news/advisory) → 3/4/5, relayed `agent_end(k_super)` → 6, `a2a_end` → 7, Group `agent_end` → 8.
9. **Frontend.** Vite 앱 하나, URL 경로로 Group UI · K UI · Demo Monitor 선택, dev proxy 둘. 의존성 추가 없음.
10. **의존성.** backend runtime 의존성에 `httpx` 추가(A2A client · 프로세스 내 end-to-end 테스트).
11. **K UI의 외부 A2A 실행 표시 (결정 · 구현됨).** Sidebar의 K Super 항목에 "외부 요청 처리 중 · 그룹" 배지 + K Super 탭 전사에 "외부 A2A 요청 · 그룹" 세션 카드(요청문, 그 아래 열리는 위임 창, 응답 반환으로 접힘). 탭 전환이나 자동 창 띄우기는 없다.
12. **회의 저장소 (2026-10-27 결정 · 구현됨).** 미팅 에이전트의 회의 기록은 JSON fixture가 아니라 Postgres다: DB 하나에 system마다 schema와 DB role을 따로 둔다 (K `kelec`, Group `grp`).
    fixture는 seed로만 쓴다. backend 의존성에 `psycopg[binary]` 추가. Tool은 회의록 작성(초안 → 확정 → 정정), Action Item 진행 조회 · 갱신, 사내 일정(외부 캘린더 동기화 없음)까지 다섯 개.
    회의록 항목은 공공기록물법 시행령 제18조②(참석자 · 배석자, 안건, 발언 요지, 결정 사항과 표결 내용)와 상법 제391조의3(반대자와 반대 이유, 출석자 서명)을 기준으로 잡았다.
13. **요청자 전달 (2026-10-27 결정 · 구현됨, 2026-10-28 수정).** gateway가 run 요청에 `principal`을 담고, runtime은 그것을 `RunContext`에 두며, Tool이 읽는다 (모델 인자로 받지 않음).
    A2A는 principal을 넘기되 수신 측은 읽기만 한다 — 예외는 18번의 업무 요청 접수(`submit`)와 21번의 리마인더(`remind`)뿐이다.
14. **서명된 요청자 (2026-10-28 결정 · 구현됨, 12장 옛 13번).** gateway가 principal을 `PRINCIPAL_SIGNING_KEY`로 HS256 서명해 보내고 backend는 키가 있으면 서명된 값만 믿는다. A2A는 토큰을 그대로 전달한다.
    표준 라이브러리로 검증한다 (의존성 추가 없음). mTLS는 하지 않는다.
15. **확정 권한 (2026-10-28 결정 · 구현됨, 12장 옛 14번).** 회의록 확정 · 정정 · Compliance 검토 · 메일 재발송 · 취소 · 업무 요청 접수 = 그 회의의 의장 · 간사 + secretary · executive 그룹 (`MEETINGS_CONFIRM_GROUPS`).
    초안 저장은 지금처럼 미팅 에이전트를 쓸 수 있는 사용자 누구나. 의결기구(`formal`)의 표결 · 서명 강제는 아직 없다.
16. **녹음 transcript와 보존 기간 (2026-10-28 결정 · 구현됨, 12장 옛 15번).** speech-service가 transcript를 id로 30일 보관하고 그 id를 텍스트 첫 줄에 붙인다. 미팅 Tool은 id만 받아 내부망으로 가져와 복사한다.
    보존: transcript 1년(이후 결정 · Action Item의 근거 링크만 비워짐), Open WebUI의 원본 녹음 파일 30일(배포의 retention 작업). 회의록 · 결정 · Action Item은 계속 보관.
17. **사람에게 가는 채널 = 메일, Agent가 주소를 찾아 바로 발송 (2026-10-28 결정, 2026-10-30 변경 · 구현됨).** 처음에는 Agent가 만든 메일을 간사가 승인해야 나갔으나,
    2026-10-30 사용자 결정으로 승인 단계를 없앴다: Agent가 받는 사람의 주소를 스스로 찾고(로그인 등록 이메일 → 임직원 · 외부 연락처), 메일을 작성해 바로 보낸다 (기한 알림 포함).
    주소를 못 찾으면 추측하지 않고 매일 다시 찾는다. 사람은 실패 · 오류가 있을 때만 다시 보내기 · 취소 · 주소 정정을 한다. 메일 회신을 읽어 진행을 갱신하는 것은 아직 없다.
18. **A2A 업무 요청 (2026-10-28 결정 · 구현됨).** 다른 system의 A2A run은 업무 요청을 `pending`으로 접수만 할 수 있고, 수신 system의 확정 권한자가 확인해야 정식 Action Item이 된다.
    배포(Open WebUI)에는 K 쪽 확인 창구가 없다: 2026-10-28에 둔 "K전자 회의지원 Agent"는 2026-10-30에 메뉴를 회의지원 하나로 합치면서 뺐다 (사용자 결정).
    따라서 배포에서 보낸 업무 요청은 K 저장소에 `pending`으로 남는다. 확인은 K system의 미팅 에이전트를 직접 쓰는 화면(Vite K UI, 결과는 JSON — 12장 17번)에서만 된다.
19. **회의 저장소 migration (2026-10-28 결정 · 구현됨, 12장 옛 16번).** 번호 붙은 SQL 파일 + schema별 `schema_migrations` (새 도구 없음). `meeting_schema.sql`은 version 1로 고정한다.
20. **Super Agent의 권한 · 기록 작업 (2026-10-30 결정 · 구현됨).** gateway가 principal(서명 토큰 포함)에 사용자가 쓸 수 있는 전문 Agent(`agents`)를 담는다.
    위임 Tool(`library/tools/delegation`)은 그 밖의 Agent에는 위임하지 않고 `delegation_skipped`를 보낸 뒤 Super Agent에게 "권한이 없어 빠졌다고 밝히라"는 결과를 돌려준다 —
    전에는 gateway가 권한 없는 `delegation_start`에서 응답을 끊었다 (그 검사는 안전장치로 남김). A2A로 받은 K Super의 위임도 같은 토큰으로 거른다.
    Skill `specialist_delegation`: 조회 · 분석만 위임하고, 기록 · 발송(회의록 확정, 일정, 메일, 업무 전달)은 요청이 시켰을 때만 — 아니면 "다음에 할 수 있는 일"로 제안한다.
    (2026-11-18 수정: 리마인더 메일만은 22번처럼 사용자의 뜻으로 판단한다. 기록을 바꾸는 일은 그대로 명시적 지시만.)
21. **A2A 리마인더 (2026-11-18 결정 · 구현됨).** 최종 시나리오 02("그룹이 K전자에 미완료 업무 확인을 요청 → K전자 미팅 에이전트가 담당자에게 확인 메일")를 위해
    13번의 "A2A 수신 측은 읽기만"에 두 번째 예외를 둔다: A2A run은 기존 Action Item에 `update_action_item(remind=true)`만 할 수 있다.
    상태 · 기한 · 담당은 바꿀 수 없고(같은 호출에 섞이면 거부), 할 일 행도 갱신하지 않는다. 리마인더는 전달된 사용자에게 15번의 확정 권한(확정 그룹 또는 그 회의의 의장 · 간사)이 있을 때만,
    할 일마다 하루 한 번(기존 dedupe)이다. 그리고 A2A 요청 원문(`RunContext.request`, K의 `/api/a2a/run`이 받은 그대로)에 그 할 일의 업무명 단어나
    담당자 이름 · 직함이 나와 있어야 한다(`action_items.names_item`) — "그 인수 건 담당자들에게"처럼 대상을 뭉뚱그린 요청에 미팅 에이전트가 할 일을
    골라(실험에서는 다른 회의의 할 일까지) 보내지 않도록, 모델이 아니라 받은 요청으로 확인한다 (2026-11-18 추가). 이력(`action_item_updates`)에 "리마인더 메일 (다른 Agent System 요청)"과 요청 문구를 남기고, 메일 본문의 요청한 사람은 전달된 사용자(없으면 "다른 Agent System의 요청").
    Skill `meeting_follow_up`이 이런 요청을 업무 요청 접수(`submit`)가 아니라 리마인더로 처리하게 한다.
22. **리마인더 메일의 자율 실행과 대화 이력 계약 (2026-11-18 결정 · 구현됨).** 경영자를 돕는 비서형 동작을 위해, 리마인더(진행 상황 확인) 메일은
    직접 시키지 않아도 사용자의 뜻으로 보낸다 — 받는 사람이 정해진 업무의 담당자이고 하루 한 번만 나가는 알림이라서다. 판단은 사용자와 대화하는
    Super Agent(또는 직접 대화 중인 미팅 에이전트)만 하고, 위임 · A2A에는 대상 업무 · 담당자와 "진행 상황 확인 메일을 보내 달라"를 명시한 지시를 보낸다.
    기준(`specialist_delegation`, `meeting_follow_up`)은 순서대로: ① 대상 — 지연 · 미완료 업무가 업무명이나 담당자 이름으로 나왔는가(아니면 보내지 않고
    미완료 업무를 보여 주며 묻는다) ② 뜻 — 담당자 쪽에 확인 · 문의하려는 뜻이면 보낸다(질문이 함께 있어도) ③ 그 밖에 이유 · 현황 질문은 최신 현황을
    조회해 답하고, 감상에는 답만 한다. 회신을 읽는 기능은 없으므로 "회신이 오면 보고하겠다"고 하지 않는다. 내용 없이 "새 소식이 있다"고만 하면
    되묻지 않고 그 사안을 맡은 쪽에 최신 뉴스 확인과 반영을 맡긴다. 프롬프트가 놓친 대상 확인은 21번의 요청 원문 검사가 받는 쪽에서 막는다.
    권한(15번) · A2A 경계(21번) · 하루 한 번 dedupe는 그대로다. 회의록 확정 · 일정 · 업무 배정 같은 기록 변경은 20번대로 명시적 지시만.
    대화 이력은 Open WebUI가 가지고 gateway(navitech `agents/remote.py build_request`)가 요청 앞에 "[이전 대화] … [현재 요청] …"으로 붙인다.
    backend는 세션을 두지 않는다: 직접 대화의 호출 맥락 문단(`agent_core.HISTORY_CONTEXT`)이 "이전 대화는 대상을 이해하는 데만, 현재 요청만 수행,
    끝낸 발송 · 저장은 다시 하지 않음"을 알리고, 위임 · A2A 문장은 이전 대화 없이도 이해되게 대상과 조건을 풀어 쓴다. 사용자에게 보이는 이름은
    '리마인더 메일 · 진행 상황 확인 메일'이다 (메일 제목 `[진행 상황 확인]`; 내부 식별자 `remind` · kind `reminder` · dedupe `nudge:`는 그대로).

### 전환 단계와 상태

| Phase | 내용 | 상태 |
| --- | --- | --- |
| 0 | 결정 문서화 (이 장) | 완료 |
| 1 | 동작 변화 없는 runtime 정비: Super core 추출(invocation) · run context · Registry 메커니즘/내용 분리 · workflow 데이터 경로 매개변수 | 완료 |
| 2 | 디렉터리 경계 이동(runtime / 라이브러리 / K system) + import 경계 테스트 | 완료 |
| 3 | 관찰 hub + SSE (별도 run 시작 이벤트는 두지 않음: root Agent의 `agent_start`에 `origin` · `caller`가 찍힌다) | 완료 |
| 4 | K Super의 두 표면: A2A 수신(`a2a`) · 직접 채팅(`direct`) | 완료 |
| 5a | Group system: Group Super + A2A client Tool + Group app | 완료 |
| 5b | Group Specialist 3개 + Group 데이터 + Group Super의 `delegate_to_*` | 완료 |
| 6 | Demo Monitor | 완료 |
| 7 | 제품 UI(Group · K) | 완료 |
| 8 | 정리 · 문서 (옛 단일 앱 · scenario mock · `/api/k-super/run` 제거, reducer를 `state/runState.ts`로) | 완료 |
| 8+ | K UI의 외부 A2A 실행 표시 (11번 결정, 12장 11번) | 완료 |
| 9 | 회의 후속 기능: 서명된 요청자 · 확정 권한 · Compliance 검토 · transcript 연결과 보존 · 메일 발송함과 기한 알림 · A2A 업무 요청 · migration (14~19번 결정) | 완료 (2026-10-28) |
| 9+ | 최종 시나리오 02: A2A 리마인더 (21번 결정), 리마인더 자율 실행 · 대화 이력 계약 (22번), 소유 기준 라우팅 | 완료 (2026-11-18) |

각 Phase가 끝날 때 현재 데모가 그대로 동작해야 한다는 규칙으로 진행했다 (Phase 7 전까지는 옛 단일 frontend의 mock Step 1·2·7·8을 유지).

---

## 12. Current limitations / Next architectural work

구현 전에 결정이 필요한 지점이다. 코드에서 조용히 확정하지 말고 명시적으로 결정한다.

1. **Step 경계 (결정됨).** Step은 **Demo Monitor 전용** 표시 개념이다 (`src/monitor/steps.ts`, 11장 8번 표). backend와 제품 UI에는 Step이 없다.
2. **K Super 위임 정책 (Step 4에서 내린 결정과 남은 부분).** `tools → model` 루프로 바꿨고, 위임은 **순차**다: Skill이 "한 번에 하나"를 지시하고 `tests/test_agents.py`가 각 위임이 별도 model 턴에서 일어남을 검증한다.
   모델이 한 턴에 여러 tool call을 보내면 `run_tools`는 그대로 순차 실행한다 (거부하지 않음). 이벤트 순서는 그래도 순차다.
   **종료 조건 (Step 6에서 내린 결정)**: "허용된 위임 Tool을 모두 호출"하는 임시 규칙(`_after_tools`, `pending_delegations`)을 제거했다.
   매 `model` 턴이 다음 행동을 정하고, Tool 호출 없는 응답이 곧 종료다. 어떤 전문 Agent를 쓸지는 Skill `specialist_delegation`의 지침(요청의 항목 ↔ 위임 Tool 설명)에 따른 모델 판단이며,
   `tests/test_agents.py`가 NeuroEdge 요청(세 Agent 모두)과 회의 결정사항만 묻는 요청(Meeting만)으로 확인한다. 모델이 필요한 Agent를 빠뜨리거나 불필요한 Agent를 부르는 것을 막는 코드는 없다 (의도적).
   병렬 위임과 frontend session stack(중첩 전제)의 형제 세션 처리는 여전히 열려 있다. Group Super도 같은 core · 같은 정책이며, 자기 Specialist 위임과 K전자 A2A 중 무엇을 쓸지는 Tool 설명에 따른 모델 판단이다 (NeuroEdge 요청에서 K A2A를 고르고, K 응답 뒤 그룹 미팅 기록을 추가로 참조한 실행도 있었다).
3. **위임 Tool ↔ 대상 Agent의 순환 의존 (Step 5에서 내린 결정과 남은 부분).** `delegate_to_*` Tool은 대상 Agent의 `run_*`를 호출 시점에 import해서 순환을 끊는다 ([4장](#4-capability-registry)).
   Step 5에서 **공통 specialist core**, Phase 1에서 **공통 super core**를 도입했다 (`agent_core.SuperAgent` / `build_super_graph` / `run_super`, [3.1](#31-super-agent)). Agent 파일은 정체성(SOUL 파일을 읽는 한 줄)과 Registry 조회만 갖는다.
   Phase 5b에서 위임 Tool이 6개(K 3 + Group 3)가 되면서 `library/tools/delegation.make_delegate_tool(name, description, from_agent, to_agent, run)` factory를 두었다. 각 system의 `delegate_to_*.py`는 Agent-visible 설명(`DESCRIPTION`)과 `FROM_AGENT` / `TO_AGENT`, runner 조회만 갖는다.
   `tests/test_agents.py`의 `_NoToolGraph`처럼 `build_*_agent`를 monkeypatch하는 테스트가 있으므로 `run_*_agent`는 그래프를 모듈 전역 이름으로 조회한다.
4. **Workflow 결과의 frontend 렌더링.** Tool별 `switch`를 계속 늘릴지, backend가 표시 힌트를 함께 보낼지, 범용 렌더로 갈지.
5. **상위 Agent로 전달할 구조화 결과 (2026-11-22 일부 결정 · 구현됨).** Advisory는 필요한 Meeting / News 결과를 K Super에게서 받지 않고 직접 조회한다(조회 전용 위임, 최종 답변만).
   근거 확인을 위한 구조화 데이터는 message state가 아니라 run 단위 **근거 장부**(`runtime/evidence.py`)에 모인다 — 하위 Agent의 장부는 끝날 때 호출자 장부에 합쳐지고, 어느 Agent의 history에도 들어가지 않는다.
   A2A는 여전히 텍스트 응답이 계약이고, 하나만 더했다: K Advisory의 보고서 **참조**(Tool 결과의 `artifacts`)를 Group의 A2A Tool이 relay된 이벤트에서 코드로 골라 `a2a_end.artifacts`와 답변 끝 첨부 줄로 전한다(파일은 오가지 않음).
   남은 것: 권고 코드 · 조건 목록 같은 구조화 결과를 A2A payload로 넘기는 일반 구조는 없다 (Group Super는 K의 답변 텍스트로 판단한다).
6. **Group Super와 A2A (결정 · 구현됨).** 별도 프로세스(Group backend)의 Group Super가 Capability Tool로 K backend의 A2A 수신 표면을 HTTP 호출한다 ([3.4](#34-agent-delegation과-a2a의-차이), [11장](#11-목표-구조와-전환-계획-2026-10-12-결정)).
   남은 것: A2A 프로토콜 자체는 이 레포 안의 약속(NDJSON lifecycle + 최종 응답)이며 표준 A2A 프로토콜은 아니다. K의 주소는 환경변수(`K_ELECTRONICS_A2A_URL`) 하나이고 peer 목록 · 인증 · 재시도는 없다.
7. **오류 귀속.** `stream_run`이 `AgentError` 외 예외를 run의 `root_agent`로 귀속한다 (Phase 1). 실행 중인 하위 Agent까지 정확히 지목하려면 실행 중 Agent 추적이 필요하다 (미해결). A2A 경계를 넘는 실패는 Group 쪽에서 `k_super`로 귀속되고, K의 원래 오류는 relay된 이벤트로 함께 보인다.
8. **Agent 식별자 동기화.** backend `AGENT_ID` 문자열과 frontend `AgentId`가 수동으로 일치해야 한다. frontend는 모르는 id의 이벤트를 조용히 버린다. `monitor/steps.ts`와 `platform/config.ts`도 같은 id를 쓴다.
   backend 안에서도 `systems/k_electronics/registry.py`(`allowed_agents`)와 `systems/k_electronics/tools/delegate_to_*.py`(`from` / `to`)가 같은 문자열을 리터럴로 가진다. Registry가 Agent 모듈을 import할 수 없기 때문이며, `tests/test_capabilities.py`가 일치를 검증한다.
   **2026-10-12 결정 · 구현됨**: 두 system이 같은 Specialist id를 쓰므로 id는 system 내부 이름으로 두고 runtime이 이벤트에 `system` 태그를 붙인다. frontend는 `resolveAgent(system, agent)`로 화면용 id를 정한다 (Group의 Specialist는 `group_*`).
9. **Advisory의 관점과 판단 (2026-11-22 결정 · 구현됨).** CEO · CFO · CTO는 Agent도 Tool 인자도 아니고, 경영자문 LLM이 한 번의 판단 기록(`record_advisory_opinion.personas`) 안에서 구분해 쓰는 관점이다.
   같은 근거를 공유하되 관점마다 먼저 볼 수치(`persona_lenses`)가 다르고, 검증기는 각 관점이 그 관점의 수치를 인용했는지 본다. 최종 권고는 LLM이 정한다 (Tool에 권고 없음).
   남은 것: 관점별 독립 LLM 호출 · 관점 간 토론은 하지 않았다 (한 번의 구조화된 기록).
10. **Advisory 호출 맥락의 2중 전달 (2026-11-22 해소).** `context` 자유 텍스트와 키워드 신호 추출을 없앴다. 회의 기준은 `run_mna_review.criteria`(숫자), 새 사건 · What-if는 `scenarios`(재무 동인)로 모델이 옮긴다.
11. **K UI에서 외부 A2A 실행의 표시 (결정 · 구현됨).** `src/platform/useInboundRuns.ts`가 K의 `/api/events`를 구독해 `origin: a2a` run을 K Super 탭 상태에 같은 mapper · reducer로 흘려 넣는다(세션 카드 + 위임 창 + 응답 반환), Sidebar에는 배지. 배지는 전사 재생이 따라잡은 뒤 꺼진다. 남은 제약: 사용자가 K Super 탭에서 직접 대화하는 동시에 외부 요청이 오면 한 전사에 섞인다.
12. **Demo Monitor의 소스.** Monitor는 Group 관찰 채널 하나만 구독한다(relay 덕분에 K lifecycle 포함). K UI에서 직접 시작한 K 실행은 Monitor에 보이지 않는다. 필요해지면 K 채널도 구독하고 relay된 복사본을 걸러낸다.

---

13. ~~principal의 신뢰 경계~~ → 11장 14번으로 결정 · 구현 (서명된 `principal_token`). 남은 것: 키 회전 절차, 내부망 전송 자체의 암호화(mTLS)는 없다.
14. ~~회의 기록 쓰기 권한의 세분화~~ → 11장 15번. 남은 것: 의결기구(`meeting_series.formal`)의 표결 · 출석자 서명 강제는 schema에만 있다.
    참석자 role(의장 · 간사)은 초안을 쓰는 사람이 적을 수 있으므로, 한 호출 안에서 자기를 간사로 적고 확정하는 것만 막는다 (다음 호출에서는 인정된다). role 지정 자체를 확정 권한자로 제한할지는 미결정.
15. ~~녹음 transcript와 보존 기간~~ → 11장 16번.
16. ~~회의 저장소 schema 변경~~ → 11장 19번.
17. **새 미팅 Tool 결과의 frontend 렌더.** Vite 제품 UI의 `toolResultBlocks`는 `run_meeting_context_retrieval`만 전용 렌더가 있고 나머지 여섯 Tool(`manage_mail_outbox` · `run_task_requests` 포함) 결과는 JSON으로 보인다 (4번과 같은 문제).
    배포의 사용자 화면은 Open WebUI라 Agent의 텍스트 응답으로 보인다.
18. **메일 회신과 진행 갱신.** 슬라이드의 "이메일 회신 → 진행 상황 갱신"은 없다 (IMAP 수신 · 회신과 Action Item 매칭 · 회신자 확인이 필요). 지금은 담당자가 Agent에게 직접 알린다.
19. **Compliance 규칙의 한계.** 키워드 · 정규식 규칙이라 돌려 말한 발언은 놓치고 일상 표현에도 걸릴 수 있다 (검토자가 cleared로 닫는다). LLM 판정을 더할지, 규칙을 법무팀이 관리하게 할지는 미결정.
20. **조직 이름 담당.** `resolve_owner`는 "팀 · 본부 · 실 …"로 끝나는 이름만 조직으로 보므로 "K전자" 같은 회사명 담당은 사람으로 등록되어 배정 메일이 주소 필요 상태가 된다.
    계열사에 배정된 업무는 A2A 업무 요청으로 전달하는 것이 맞는 경로다 (11장 18번).
21. **주제 추론의 한계.** 주제는 회의명 단어로 정하므로 회의명이 매번 다른 정기 회의("10/13 회의")는 회의마다 다른 주제가 되고, 회의명이 겹치면 다른 사업이 한 주제로 묶일 수 있다.
    Agent가 `save_meeting_minutes(subject=)`로 이름을 주면 그것을 쓴다. 주제를 사람이 고치는 화면은 아직 없다.
22. **뉴스 Tool 하나로 (2026-12-06 결정 · 구현됨).** 기업 리스크 Tool(`run_company_risk_news_analysis`)을 없애고 `run_news_briefing(company=, purpose="risk", topics=)`로 합쳤다(선택지 (b)). 리스크 view는 결과의 `company_risk`(이전 `risks[]` 계약 그대로)이고, frontend는 브리핑 렌더 안에서 그것을 그리며 근거 장부도 그 기사들을 넣는다. Skill도 `news_briefing` 하나(기업 리스크 보고 형식 포함)다.
    계기: 측정(2026-11-25)에서 "K바이오 핵심인력 이탈 뉴스와 영향"을 News Agent가 브리핑 Tool로 보내 기사가 없다고 답했다(N2, 3/3 실패) — Tool 고르기와 질의어 모두 맞아야 하는 검색이 겹친 실패. 지금은 Tool이 하나이고 검색이 낱말 묶음 대부분이면 된다(`expand.py`, `test_news_entities.py`).

23. **뉴스 수집 범위 (RSS만).** 실제 뉴스는 언론사 29곳의 RSS · 뉴스 sitemap에서만 모은다(검색 API 없음, 팀 결정). 피드는 최근 항목(수 시간~며칠)만 주므로 좁은 주제나 과거 기사는 저장소에 쌓인 만큼만 찾는다. 결과의 `coverage`(`low` · `search`)가 이를 밝힌다.
    주기 수집 CLI를 계속 돌리면 저장소가 쌓여 나아진다. 검색 API(네이버 등)를 더할지는 약관(API 결과의 저장 금지 조항)과 함께 다시 정해야 한다. 두 system이 같은 피드를 각자 수집 · 저장한다(system별 schema의 대가). 공용 뉴스 서비스로 옮길 때는 URL 기반 기사 id가 그대로 이어진다.
24. **"AI 학습·활용 금지" 고지가 있는 기사.** 본문은 저장해 중복 · 전재 · 사건 판단에 쓰고, LLM에는 본문 첫머리(200자)만 넘긴다(`usage_notice`). 이 해석이 충분한지는 팀(필요하면 법률) 확인이 필요하다. 원문 전체를 외부에 다시 내보내는 기능은 없다(결과에는 출처 URL과 짧은 요약 · 사실만).
25. **뉴스 분석의 비용과 지연.** 브리핑 한 번에 LLM 호출이 기사 분석(새 기사 8건당 1회, 병렬 3) + 사건 분석 1회다. 기사 분석은 (기사, 대상, `article-v1`)로 저장해 같은 대상의 다음 요청은 사건 분석만 부른다. 분석 프롬프트를 바꾸면 버전을 올려야 하고, 과거 기사 재분석 작업은 없다.
    요청 시 본문 수집은 15건 · 12초 예산이라, 기사가 많은 주제는 처음 몇 번의 요청에서 요약 수준 기사가 남는다(주기 수집이 채움).
26. **뉴스 저장소의 크기와 정리.** 보존 기간 · 정리 작업은 두지 않았다(이번 범위의 결정). 피드 항목은 모두 저장되고 본문은 필요할 때 채워지므로, 오래 돌리면 테이블이 계속 커진다. 필요해지면 오래된 기사 삭제(사건 · 분석은 cascade)나 본문만 비우는 작업을 더한다.

27. **시나리오 뉴스의 통합 (2026-11-16 결정 · 구현됨).** demo/live 모드를 없애고 가상 뉴스(`data/news.json`)를 각 system 뉴스 저장소의 초기 데이터로 등록한다. 가상 · 실제를 구분하는 필드는 두지 않는다(News Agent와 KG가 같은 방식으로 조회).
    기사 id · 날짜 · 매체 · 사건 · 분석 라벨은 파일 그대로 유지하고, 링크가 없는 기사는 `url` NULL(`sql/002`). 그 결과 (a) 가상 기업 이름이 실제 기사와 부분 문자열로 겹치면 함께 검색된다(예: "K그룹" ↔ "SK그룹", "K바이오" ↔ 산업 통칭 "K바이오"; 이번 범위에서 고치지 않음).
    (b) 기사 날짜가 고정이라 기본 조회 기간(120일)이 지나면 시나리오 기사가 빠진다(가장 오래된 2026-09-10 기사는 2027-01-08까지 포함; 발표 2026-11-27 기준 충분). (c) 등록 분석에는 리스크 category만 있어 라벨은 표준 이름(예: "특허 소송" → "법적 분쟁")으로 나온다.
28. **뉴스 의미 검색 (2026-11-16 결정 · 구현됨).** 키워드 검색에 임베딩 검색(로컬 Ollama `embeddinggemma`, pgvector)을 RRF로 합친다. 일반어를 지우고 다시 찾던 방식(`relaxed_terms`)은 없앴다.
    남은 점: (a) 유사도 기준(0.35 · 1위와 0.08)은 저장된 한국어 기사 약 3천 건과 질의 12개로 맞춘 값이라, 관련 기사가 없는 질의("AI 기본법")에는 관련성 낮은 기사가 섞이고 기업명 질의("뉴로엣지 리스크")는 일부 기사를 놓칠 수 있다(키워드가 보완). 평가 세트를 늘려 다시 맞출 수 있다.
    (b) 의미 검색은 비슷한 주제의 다른 기업 기사를 가져온다("삼성전자 HBM" → SK하이닉스 HBM). 브리핑에서는 관련 기사로 쓰고, 기업 리스크에서는 순서에만 쓴다. (c) 임베딩 모델은 서버마다 로컬 Ollama가 필요하다(Ollama Cloud는 임베딩 미제공). 없으면 키워드 검색으로 동작한다.
    배포(navitech compose, 2026-12-06)는 `ollama` 서비스의 양자화 모델 `embeddinggemma:300m-qat-q8_0`을 쓴다(한국어 질의 4쌍에서 원본과 코사인 차이 0.03 이내, CPU에서 1.4배 빠름 — 기준값은 같은 것을 씀).
    Ollama는 임베딩 요청을 하나씩 처리해 질의가 진행 중인 묶음 뒤에서 기다리므로, 저장 기사 임베딩은 8건씩 보내고(`pipeline.BATCH_EMBED`) 질의 임베딩 제한은 8초다.
    (d) 벡터는 전체 비교(정확 검색)다. 기사가 10만 건을 넘으면 모델별 HNSW 인덱스를 더한다. (e) 저장 기사가 많을 때 요청 한 번은 최신 64건까지만 임베딩하므로 주기 수집이나 `--embed-only`가 나머지를 채워야 의미 검색 범위가 넓어진다.
29. **Enterprise KG의 남은 점 (2026-11-21).** (a) 해석은 규칙 v2다: 이름이 다르게 쓰인 같은 기업(약칭 · 오타)은 한 출처가 함께 적지 않으면 합쳐지지 않고,
    다른 뉴스 사건으로 나뉜 같은 사실은 합치지 않는다(보수적, 종료 · 검토 · 연장만 전하는 사건은 예외로 가장 최근의 앞선 사실에 붙는다 — 같은 당사자의 계약이
    둘 이상이면 어느 계약인지 구분하지 못한다). 상태 표현 규칙은 한국어 낱말 목록(`resolve._DONE` · `_FUTURE` · `_REVIEW` · `_EXTEND`)이라 다른 표현은 모델의 상태를 따른다. 바꿀 자리는 `kg/resolve.py`의 네 함수다. (b) 보도끼리의 모순은 같은 날 상태가 엇갈릴 때만 표시하고,
    단일값 관계(대표이사 교체 등)의 자동 종료는 없다. (c) 뉴스 범위는 회사 데이터의 기업과 회의가 다루는 기업으로 한정한다 — 그 밖의 기업 기사는 그래프에 들어오지 않는다.
    (d) 판정된 영향은 결정 감시(`premise_signals`)에서만 온다. 결정 감시는 system 뉴스 저장소를 읽지만(`run_decision_review.store_articles`) 배경 작업은
    Group에서만 돈다 — K전자에서도 돌리려면 K의 결정 감시 바인딩과 알림 메일 동작을 함께 정해야 한다(미결정). fixture 회의에는 전제가 없어, 전제를 적은 회의를 저장해야 판정된 영향이 생긴다. (e) 엔티티의 존재(이름)는
    권한과 관계없이 보인다; 회의에서만 나온 기업이라도 그 회의를 볼 수 없는 사용자에게는 결정 · 연관 · 판정이 나오지 않을 뿐 이름은 찾아진다.
30. **대화 기억의 남은 점 (2026-11-21).** (a) gateway가 Open WebUI의 `chat_id`를 backend에 보내지 않아(navitech `agents/remote.py`의 body는 request · principal · 토큰뿐)
    기억은 대화 단위가 아니라 사용자 단위이고, 같은 대화의 최근 턴 제외는 `[이전 대화]` 글자 일치로 한다 — gateway가 `chat_id`를 보내면 대화 단위 제외 · 표시가 가능하다(navitech 수정 필요).
    (b) Open WebUI에서 대화를 지워도 기억은 남는다(삭제 동기화 · 보존 기간 없음, 이번 범위의 결정). (c) 배포 서버의 Ollama(2026-12-06부터 뉴스 의미 검색용 `ollama` 서비스)를 기억에도 쓰려면
    `MEMORY_EMBED_PROVIDER=ollama`, `MEMORY_EMBED_URL=http://ollama:11434`로 바꾼 뒤 `memory.reembed`를 한 번 돌린다 (그 전까지는 OpenAI 키가 있으면 OpenAI, 없으면 낱말 검색).
    (d) 의미 검색 기준(코사인 0.3)은 OpenAI 모델로 잰 값이라 모델을 바꾸면 다시 맞춰야 한다. (e) 기억은 기록 당시의 권한을 따로 두지 않는다: 같은 사용자의 대화만 찾으므로
    사용자의 등급이 나중에 내려가도 예전 답변의 내용은 그 사용자에게 다시 보일 수 있다.
    (f) navitech 연동 확인(2026-11-21, 로컬 docker compose + Open WebUI): navitech `docker-compose.yml`은 Agent backend에 `MEMORY_*` · `KG_*` 환경 변수를 넘기지 않아
    그대로 배포하면 기억이 낱말 검색으로만 동작한다(`MEMORY_EMBED_PROVIDER` · `MEMORY_EMBED_API_KEY`(또는 `MEMORY_EMBED_URL`) 전달 필요, navitech 수정).
    (g) gateway(`agents/remote.py` `_translate`)는 모든 Tool을 "Tool 이름 실행 {args JSON}" · "완료"로 생각 블록에 보이므로 기억 조회도
    `recall_conversation_memory 실행 {"auto": true}`로 보이고 찾은 기록 수는 보이지 않는다 — 자동 기억 조회에 한국어 표시(예: "이전 대화 기억 확인 · 관련 기록 N건")를 두려면 navitech 수정이 필요하다.
31. **경영자문 재설계의 남은 점 (2026-11-22).** (a) DCF는 단순 모델(명시 기간 FCF + Gordon)이고 시나리오의 매출 변화 영향은 공헌이익률로 근사한다(법인세 · 운전자본 효과 없음). 기업 데이터는 합성이다.
    (b) 판단 검증의 수치 검사는 조 · 억 · %만 보고, 인용한 근거끼리의 차이 · 합 · 비율까지 허용한다(그 밖의 계산은 Tool로 하게 함). 날짜 · 개월 · 명 같은 수치와 문장의 논리는 검사하지 않는다.
    (c) Specialist → Specialist 위임은 경영자문 → 미팅 · 뉴스(조회 전용)만 있다. 미팅 · 뉴스 Agent에는 위임 Tool이 없어 사슬은 최대 Super → advisory → meeting/news이고, `make_delegate_tool`이 위임 사슬로 되돌아가는 위임도 막는다.
        조회 전용은 `Viewer.peer=False · can_write=False`로 강제된다(A2A 예외인 리마인더 · 업무 요청 접수도 막힘). Demo Monitor는 경영자문의 조회 위임도 Step 3 · 4로 표시한다(제목만 다름).
    (d) 실제 모델(Ollama Cloud `deepseek-v4.1-flash`)은 긴 Tool 호출을 내보내지 못하고 빈 턴을 낸다(약 1,500토큰 이상에서 체계적으로). 그래서 판단 기록을 두 Tool로 나눴고,
        그래도 생기는 빈 턴은 Specialist core가 reasoning 끄기 + 한 줄 재촉으로 최대 4번 다시 묻는다(재촉 문장은 history에 남지 않음). 다른 모델로 바꾸면 이 제약을 다시 확인한다.
        제공자가 끝내지 않는 호출도 있어(2026-11-25 운영 측정, `gemma4:31b-cloud`: 경영자문 21회 중 5회에서 다시 묻는 한 번이 약 8분) LLM 호출에 `LLM_TIMEOUT_SECONDS`(기본 120초)를 두고,
        Specialist core는 시간이 다 된 턴을 빈 턴과 같이 다시 묻는다. Super Agent 턴은 다시 묻지 않고 오류로 끝난다.
        또 모델이 거부된 판단 기록을 고치지 않고 답하려 하면, 기록 Tool이 `metadata.answer_check`로 선언한 확인을 Specialist core(`agent_core.answer_checks`)가 실행해 한 번 되돌려 보낸다
        (Tool 순서를 강제하지 않음: 기록을 시도했다가 거부된 경우에만). 그래도 기록하지 못하면 모델은 그 사실을 밝히고, 보고서 참조는 나오지 않는다.
        모델이 인자 이름을 흔히 다르게 쓰는 경우(시나리오 이름 · 중첩, 회의 기준 · 관점 필드 이름, 조건 문자열)는 받아 주고, 모르는 이름은 오류로 돌려준다.
    (e) Open WebUI에 보고서 카드 · 내려받기를 띄우려면 navitech gateway · loader.js 변경이 필요하다(`a2a_end.artifacts` → 카드, `POST /api/reports` 중계). Vite UI에는 보고서 열람 화면을 두지 않았다.
    (f) 보고서 PDF는 나눔고딕이 있어야 만든다(`REPORT_FONT_DIR`, agent-backend 이미지에는 `fonts-nanum`). 저장된 판단은 지우지 않는다(보존 기간 없음).
32. **뉴스 브리핑의 전달과 경보 (미결정, 2026-12-06).** 관심 목록 브리핑은 저장되고 채팅(`manage_news_watchlist` `briefing`)에서 읽는다. 산학협력 제안서의 "정해진 시각의 브리핑 메일 · 메신저 발송"과
    브리핑 사이의 경보(부정 보도 급증, HIGH 리스크, 결정 전제를 흔드는 기사)는 아직 없다. 정할 것: (a) 채널 — 회의 메일 발송함(`outbox`, 회의 schema · `kind` 제약)을 넓힐지, 뉴스 전용 발송을 둘지, 메신저(Telegram 등) 봇;
    (b) 경보 기준(임계값) — 무엇을 셀지(대상별 부정 기사 수 · 독립 매체 수 · 리스크 수준 · 평소 대비 증가)와 하루 최대 횟수 · 중복 억제; (c) 받는 사람의 설정(조용한 시간, 채널 선택).
    결정 감시(`decision_watch.py`)는 이미 결정 전제를 흔드는 기사를 메일로 알리는 경보이므로 같은 발송 경로를 쓰는 것이 자연스럽다. 브리핑은 기사 원문을 담지 않는다(제목 · 매체 · 날짜 · 링크와 시스템의 요약 · 분석만).

---

## 13. 이 문서의 유지

- Step이 real로 바뀌거나 architecture 결정이 내려지면 이 문서의 해당 표를 같은 커밋에서 갱신한다.
- "Current implementation"에는 코드에 있는 것만 적는다. 계획은 "Target architecture" 또는 12장에 적는다.
- 실행 방법과 파일별 상세는 `README.md`에 있다. 개발 규칙은 `AGENTS.md`, Claude 전용 지침은 `CLAUDE.md`다.
