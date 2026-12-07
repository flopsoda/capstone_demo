"""Before / After quantitative benchmark for:
  1) 2-Tier Conversational Memory (Tier-1 standing preferences + conflict resolution + recency + deictic expansion)
  2) Hybrid Semantic + Keyword Meeting Context Retrieval (pgvector + RRF)

Runs exclusively against disposable schemas inside MEETINGS_TEST_DATABASE_URL (never touches production schemas
or systems/*/data/). Uses the real configured embedding providers from backend/.env: MEMORY_EMBED_* for the memory,
MEETING_EMBED_PROVIDER (set it: none is the default) and MEETING_EMBED_* for the meetings.

A synthetic demonstration, not a measurement of production: the history, the meetings and the queries are written
here, and "기존" is the same code with the improvements switched off. The standing instructions are written the way
the Super Agent writes them — manage_user_preferences calls with the user's own words — simulated here (no model
decides when to call it).

Usage:
    cd backend && .venv/bin/python scripts/eval_improvements.py [--json]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import psycopg
from dotenv import load_dotenv
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

from app.library.workflows.meeting_context_retrieval import retrieve_meeting_context
from app.library.workflows.meeting_embeddings import embed_pending, meeting_embedder
from app.library.workflows.meeting_minutes import save_minutes
from app.library.workflows.meeting_store import MeetingStore, Viewer
from app.library.workflows.memory.embedding import memory_embedder
from app.library.workflows.memory.memory import SuperAgentMemory
from app.library.workflows.memory.store import MemoryStore
from app.runtime.events import new_run
from app.runtime.schemas import Principal

EVAL_SCHEMAS = ("eval_mem_base", "eval_mem_new", "eval_mtg")


def _reset_schemas(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        if "test" not in conn.info.dbname:
            raise SystemExit(f"Refusing to run on non-test DB '{conn.info.dbname}'. Set MEETINGS_TEST_DATABASE_URL.")
        for schema in EVAL_SCHEMAS:
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))


def _run(email: str = "ceo@example.com"):
    return new_run(
        system="group",
        root_agent="group_super",
        origin="direct",
        principal=Principal(email=email, name="김회장", groups=("executive",), clearance=4),
    )


# ---------------------------------------------------------------------------
# Experiment 1: Conversational Memory (Baseline vs Improved 2-Tier)
# ---------------------------------------------------------------------------


# The standing instructions of the history, as the Super Agent stores them (the user's own words, by the Tool).
TOOL_CALLS = {
    "앞으로 보고는 CFO 관점으로 작성해 줘": ("add", "instruction", "보고 관점", "보고는 CFO 관점으로 작성해 줘"),
    "앞으로 항상 3줄 요약으로 간결하게 보고해 줘": ("add", "instruction", "응답 형식", "항상 3줄 요약으로 간결하게 보고해 줘"),
    "뉴로엣지 인수 가격 상한은 2.3조 원으로 기억해 둬": ("add", "context", "뉴로엣지 인수 가격 상한", "뉴로엣지 인수 가격 상한은 2.3조 원으로 기억해 둬"),
    "이제 보고는 CTO 관점으로 바꿔서 작성해 줘": ("add", "instruction", "보고 관점", "보고는 CTO 관점으로 바꿔서 작성해 줘"),
    "응답 형식 규칙은 취소해 줘. 이제 기본으로 돌려줘": ("revoke", None, "응답 형식", None),
}


def eval_conversational_memory(dsn: str) -> dict[str, Any]:
    embedder = memory_embedder()
    if embedder is None:
        raise SystemExit("No embedding model configured (MEMORY_EMBED_PROVIDER / MEMORY_EMBED_API_KEY).")

    base_store = MeetingStore("eval_mem_base", dsn=dsn)
    new_store = MeetingStore("eval_mem_new", dsn=dsn)
    base_mem = SuperAgentMemory(MemoryStore(base_store), embedder=embedder)
    new_mem = SuperAgentMemory(MemoryStore(new_store), embedder=embedder)

    # Seed realistic multi-session history (with controlled timestamps for recency tests)
    now = datetime.now(timezone.utc)
    history_turns: list[tuple[int, str, str]] = [
        # (days_ago, user_text, response)
        (45, "앞으로 보고는 CFO 관점으로 작성해 줘", "알겠습니다. 앞으로 보고서는 CFO(재무) 관점으로 정리하겠습니다."),
        (40, "앞으로 항상 3줄 요약으로 간결하게 보고해 줘", "네, 모든 보고는 3줄 요약 중심으로 간결하게 드리겠습니다."),
        (35, "브라이트셀 지분 투자 한도는 3천억 원으로 하자", "브라이트셀 지분 투자 한도 3천억 원 확인했습니다."),
        (30, "오메가배터리 프로젝트의 최대 고객사 비중은 58%로 확인됐어", "오메가배터리 최대 고객사 의존도 58% 기록했습니다."),
        (25, "천안 신공장 착공 일정은 11월 15일로 2주 연기하기로 했어", "천안 신공장 착공 일정 11월 15일 변경 사항 확인했습니다."),
        (20, "제타로보틱스 인수 안건의 핵심 리스크는 핵심 엔지니어 이탈이야", "제타로보틱스 핵심 인력 이탈 리스크를 파악했습니다."),
        (15, "뉴로엣지 인수 가격 상한은 2.3조 원으로 기억해 둬", "뉴로엣지 인수 가격 상한 2.3조 원 기억하겠습니다."),
        (10, "지난 분기 동남아 출장 경비 정산 절차 확인해 줘", "출장 경비 정산은 경영지원팀 기준에 따릅니다."),
        (5, "이제 보고는 CTO 관점으로 바꿔서 작성해 줘", "알겠습니다. 이제 보고는 CTO(기술) 관점으로 전환하겠습니다."),
        (2, "응답 형식 규칙은 취소해 줘. 이제 기본으로 돌려줘", "네, 3줄 요약 형식 규칙을 해제했습니다."),
    ]

    def seed(mem: SuperAgentMemory, meeting_store: MeetingStore, *, is_baseline: bool) -> None:
        for days_ago, user_text, response in history_turns:
            r = _run()
            call = None if is_baseline else TOOL_CALLS.get(user_text)
            if call:
                mem.recall(r, user_text)  # the run's request: what the Tool may store
                action, category, topic, content = call
                if action == "add":
                    mem.manage(r, "add", topic=topic, content=content, category=category)
                else:
                    target = next(p["id"] for p in mem.manage(r, "list")["preferences"] if p["topic"] == topic)
                    mem.manage(r, "revoke", preference_id=target)
            mem.remember(r, user_text, response, [])
            with meeting_store.connect() as conn:
                conn.execute(
                    "UPDATE mem_turns SET created_at = %s WHERE run_id = %s",
                    (now - timedelta(days=days_ago), r.run_id),
                )

    seed(base_mem, base_store, is_baseline=True)
    seed(new_mem, new_store, is_baseline=False)

    # Helper to run baseline with old settings (floor=0.30, recency=0, old short-only expansion)
    def recall_baseline(req: str):
        os.environ["MEMORY_MIN_SIMILARITY"] = "0.30"
        os.environ["MEMORY_RECENCY_WEIGHT"] = "0"
        # Simulate pre-improvement expansion (only when len(current) < 15)
        from app.library.workflows.memory import memory as mem_mod
        orig_expand = mem_mod.expand_query

        def old_expand(history: str, current: str) -> str:
            if len(current) < 15 and history:
                said = [line.split(":", 1)[1].strip() for line in history.splitlines() if line.startswith("사용자:")]
                if said:
                    return f"{said[-1]}\n{current}"
            return current

        mem_mod.expand_query = old_expand
        try:
            return base_mem.recall(_run(), req, now=now)
        finally:
            mem_mod.expand_query = orig_expand

    def recall_improved(req: str):
        os.environ.pop("MEMORY_MIN_SIMILARITY", None)  # 0.36 for a user with stored rules (DEFAULT_EPISODIC_SIMILARITY)
        os.environ.pop("MEMORY_RECENCY_WEIGHT", None)  # the default recency list weight
        return new_mem.recall(_run(), req, now=now)

    results = {"baseline": {}, "improved": {}, "details": []}

    # Category A: Cross-topic standing rule recall (should always know active "CTO 관점" + "2.3조" context)
    cat_a = [
        ("유럽 법인 현지 노무 이슈 확인해 줘", "CTO"),
        ("파운드리 3나노 수율 회의록 찾아줘", "CTO"),
        ("최근 AI 반도체 업계 뉴스 브리핑해 줘", "CTO"),
        ("하반기 설비 투자 현황 정리해 줘", "CTO"),
    ]
    a_base = a_new = 0
    for q, must in cat_a:
        rb, rn = recall_baseline(q), recall_improved(q)
        ok_b = must in rb.context
        ok_n = must in rn.context
        a_base += int(ok_b)
        a_new += int(ok_n)
        results["details"].append(("A. 타 주제 상시 지시 유지", q, ok_b, ok_n))

    # Category B: Conflict resolution & revocation
    # Active should be CTO (NOT CFO as active instruction), and 3줄 요약 should be revoked (NOT active).
    cat_b = [
        ("글로벌 공급망 리스크 보고해 줘", "CTO", "CFO"),
        ("신규 데이터센터 투자 검토 요약해 줘", "CTO", "CFO"),
        ("경쟁사 특허 동향 보고서 써줘", "CTO", "3줄 요약"),
        ("하반기 실적 전망 브리핑해 줘", "CTO", "3줄 요약"),
    ]
    b_base = b_new = 0
    for q, must_have, must_not_active in cat_b:
        rb, rn = recall_baseline(q), recall_improved(q)
        # Baseline has no Tier-1 separation: passes only if must_have is in context AND must_not_active is absent
        ok_b = (must_have in rb.context) and (must_not_active not in rb.context)
        # Improved: check active preferences directly (clean conflict resolution)
        pref_text = " ".join(p["content"] for p in rn.result.get("preferences", []))
        ok_n = (must_have in pref_text) and (must_not_active not in pref_text)
        b_base += int(ok_b)
        b_new += int(ok_n)
        results["details"].append(("B. 지시 변경·철회 반영", q, ok_b, ok_n))

    # Category C: Deictic / anaphoric long queries (>= 15 chars, filler line in history)
    cat_c = [
        ("[이전 대화]\n사용자: 브라이트셀 지분 투자 건 검토하자\nAI: 네.\n사용자: 응\nAI: 계속하겠습니다.\n\n[현재 요청]\n아까 말한 그 회사 지분 투자 한도가 얼마였지?", "브라이트셀"),
        ("[이전 대화]\n사용자: 오메가배터리 건 다시 보자\nAI: 네.\n사용자: 알겠어\nAI: 네.\n\n[현재 요청]\n직전에 언급한 그 기업 최대 고객사 비중이 어떻게 됐지?", "오메가배터리"),
        ("[이전 대화]\n사용자: 천안 신공장 일정 체크하자\nAI: 네.\n\n[현재 요청]\n저번에 정리한 해당 프로젝트 착공 일정 변경 사항 알려줘", "천안 신공장"),
        ("[이전 대화]\n사용자: 제타로보틱스 인수 검토 이어가자\nAI: 네.\n\n[현재 요청]\n방금 얘기한 그 안건 핵심 리스크 다시 확인해 줘", "제타로보틱스"),
    ]
    c_base = c_new = 0
    for req, expected_substr in cat_c:
        rb, rn = recall_baseline(req), recall_improved(req)
        ok_b = any(expected_substr in m["request"] for m in rb.result["memories"])
        ok_n = any(expected_substr in m["request"] for m in rn.result["memories"])
        c_base += int(ok_b)
        c_new += int(ok_n)
        results["details"].append(("C. 대명사·지시어 회상", req.rsplit("[현재 요청]", 1)[1].strip(), ok_b, ok_n))

    # Category D: Unrelated query episodic noise filtering (lower noise = better; metric = clean pass rate)
    cat_d = [
        "오늘 사내 구내식당 점심 메뉴 알려줘",
        "이번 주 서울 날씨랑 미세먼지 어때?",
        "다음 달 법정 공휴일이 며칠인지 알려줘",
        "본사 3층 회의실 와이파이 비밀번호 뭐야?",
    ]
    d_base_noise = d_new_noise = 0
    for q in cat_d:
        rb, rn = recall_baseline(q), recall_improved(q)
        noisy_b = len(rb.result["memories"]) > 0
        noisy_n = len(rn.result["memories"]) > 0
        d_base_noise += int(noisy_b)
        d_new_noise += int(noisy_n)
        results["details"].append(("D. 무관 질의 노이즈 차단", q, not noisy_b, not noisy_n))

    results["baseline"] = {
        "standing_rule_recall": (a_base, len(cat_a)),
        "conflict_resolution": (b_base, len(cat_b)),
        "deictic_recall": (c_base, len(cat_c)),
        "episodic_noise_rate": (d_base_noise, len(cat_d)),
    }
    results["improved"] = {
        "standing_rule_recall": (a_new, len(cat_a)),
        "conflict_resolution": (b_new, len(cat_b)),
        "deictic_recall": (c_new, len(cat_c)),
        "episodic_noise_rate": (d_new_noise, len(cat_d)),
    }
    results["embedder"] = embedder.name
    results["preference_writes"] = "manage_user_preferences (simulated calls, the user's own words)"
    results["active_preferences_after_seed"] = new_mem.store.active_preferences("ceo@example.com")
    return results


# ---------------------------------------------------------------------------
# Experiment 2: Meeting Context Retrieval (Keyword-only vs Hybrid RRF)
# ---------------------------------------------------------------------------


def eval_meeting_retrieval(dsn: str) -> dict[str, Any]:
    embedder = meeting_embedder()
    if embedder is None:
        raise SystemExit("No embedding model configured for meetings.")

    os.environ["MEETINGS_CONFIRM_GROUPS"] = "*"
    k_seed = ROOT / "app" / "systems" / "k_electronics" / "data" / "meetings.json"
    store = MeetingStore("eval_mtg", seed=k_seed, dsn=dsn)
    exec_viewer = Viewer("ceo@example.com", "김민수", frozenset({"executive"}), 4, True)
    staff_viewer = Viewer("staff@example.com", "박지훈", frozenset({"staff"}), 2, True)

    # Add 5 realistic finalized corporate meetings to build an 8-meeting evaluation corpus
    extra_meetings = [
        {
            "title": "탄소중립 및 RE100 이행 점검회의",
            "date": "2026-09-22",
            "classification": 2,
            "topics": ["ESG", "탄소중립", "RE100", "재생에너지"],
            "summary": "2030년 사업장 온실가스 45% 감축 및 태양광 PPA 조달 비중 확대 방안 확정.",
            "decisions": [
                {"speaker": "CSO", "statement": "국내 사업장 재생에너지 전환율을 2028년까지 60%로 상향"},
                {"speaker": "CFO", "statement": "친환경 설비 전환 예산을 연간 800억 원 범위 내 집행"},
            ],
            "action_items": [{"text": "재생에너지 PPA 공급사 입찰", "owner": "ESG추진팀", "due": "2026-11-20"}],
        },
        {
            "title": "전사 정보보안 및 클라우드 감사 보고",
            "date": "2026-09-28",
            "classification": 3,
            "topics": ["정보보안", "클라우드", "접근통제", "모의해킹"],
            "summary": "외부 모의침투 테스트 결과 취약점 보완 및 관리자 계정 MFA·제로트러스트 의무화 의결.",
            "decisions": [
                {"speaker": "CISO", "statement": "모든 운영 서버 관리자 계정에 하드웨어 기반 다중인증(MFA) 의무 적용"},
                {"speaker": "CTO", "statement": "반기 1회 외부 전문기관 침투 테스트 정례화"},
            ],
            "action_items": [{"text": "클라우드 권한 과다 계정 회수", "owner": "보안운영팀", "due": "2026-11-15"}],
        },
        {
            "title": "북미 공급망 다변화 전략회의",
            "date": "2026-10-02",
            "classification": 2,
            "topics": ["공급망", "북미", "관세", "조달"],
            "summary": "미국 관세 리스크 완화를 위해 멕시코·베트남 부품 조달처 이원화 및 안전재고 확대 결정.",
            "decisions": [
                {"speaker": "COO", "statement": "핵심 기판 부품의 단일 국가 의존도를 40% 이하로 축소"},
                {"speaker": "CFO", "statement": "관세 변동 대비 북미 물류 거점 안전재고 4주분 확보"},
            ],
            "action_items": [{"text": "멕시코 2차 벤더 품질 인증", "owner": "구매팀", "due": "2026-12-01"}],
        },
        {
            "title": "사내 생성형 AI 활용 거버넌스 회의",
            "date": "2026-10-08",
            "classification": 2,
            "topics": ["생성형 AI", "거버넌스", "데이터 유출", "가이드라인"],
            "summary": "임직원의 외부 LLM 사용 시 대외비·소스코드 입력 금지 및 사내 프라이빗 모델 우선 사용 원칙 수립.",
            "decisions": [
                {"speaker": "CTO", "statement": "대외비 문서 및 소스코드의 외부 퍼블릭 AI 서비스 업로드 전면 금지"},
                {"speaker": "법무실장", "statement": "AI 생성 산출물의 저작권 검토 체크리스트 의무화"},
            ],
            "action_items": [{"text": "전사 AI 보안 교육 실시", "owner": "정보보호팀", "due": "2026-11-30"}],
        },
        {
            "title": "차세대 반도체 특허 포트폴리오 점검",
            "date": "2026-10-12",
            "classification": 3,
            "topics": ["특허", "IP", "R&D", "분쟁 대응"],
            "summary": "경쟁사 특허 분쟁 선제 방어를 위한 NPU 패키징 핵심 특허 출원 확대 및 크로스라이선스 검토.",
            "decisions": [
                {"speaker": "CTO", "statement": "내년 상반기까지 첨단 패키징 핵심 특허 30건 이상 해외 출원"},
                {"speaker": "법무실장", "statement": "주요 경쟁사 대상 특허 침해 사전 분석(FTO) 완료"},
            ],
            "action_items": [{"text": "미국 특허청 우선심사 출원 준비", "owner": "IP전략팀", "due": "2026-12-10"}],
        },
    ]

    ids_by_title: dict[str, str] = {}
    for m in extra_meetings:
        out = save_minutes(
            store=store,
            viewer=exec_viewer,
            title=m["title"],
            date=m["date"],
            summary=m["summary"],
            decisions=m["decisions"],
            action_items=m["action_items"],
            topics=m["topics"],
            classification=m["classification"],
            finalize=True,
        )
        assert out["finalized"], out
        ids_by_title[m["title"]] = out["meeting_id"]

    ESG_ID = ids_by_title["탄소중립 및 RE100 이행 점검회의"]
    SEC_ID = ids_by_title["전사 정보보안 및 클라우드 감사 보고"]
    SCM_ID = ids_by_title["북미 공급망 다변화 전략회의"]
    AI_ID = ids_by_title["사내 생성형 AI 활용 거버넌스 회의"]
    IP_ID = ids_by_title["차세대 반도체 특허 포트폴리오 점검"]

    # Evaluation queries: (category, query, topics, expected_id_or_None, viewer)
    cases: list[tuple[str, str, list[str], str | None, Viewer]] = [
        # A. Direct keyword queries (5)
        ("A. 직접 키워드", "뉴로엣지 인수 전략회의 결정사항", ["NeuroEdge", "M&A"], "MTG-2026-09-15", exec_viewer),
        ("A. 직접 키워드", "3나노 설비 투자 CAPEX 상한", ["설비 투자"], "MTG-2026-08-27", exec_viewer),
        ("A. 직접 키워드", "유럽 법인 조직 개편 결정", ["유럽 법인"], "MTG-2026-07-08", exec_viewer),
        ("A. 직접 키워드", "RE100 탄소중립 재생에너지 목표", ["RE100"], ESG_ID, exec_viewer),
        ("A. 직접 키워드", "북미 공급망 관세 대응", ["공급망"], SCM_ID, exec_viewer),
        # B. Paraphrase / synonym queries (10 — no topic hints, different phrasing)
        ("B. 유의어·의미", "기업가치 상한선이랑 가격 타당성 재검토 기준이 뭐였지?", [], "MTG-2026-09-15", exec_viewer),
        ("B. 유의어·의미", "미세공정 라인 증설 조건과 하반기 투자 예산 한도", [], "MTG-2026-08-27", exec_viewer),
        ("B. 유의어·의미", "해외 영업 지사 합병 시 직원 퇴사 방지 대책", [], "MTG-2026-07-08", exec_viewer),
        ("B. 유의어·의미", "온실가스 감축 목표랑 친환경 전력 조달 계획", [], ESG_ID, exec_viewer),
        ("B. 유의어·의미", "외부 해킹 취약점 점검이랑 관리자 계정 다중인증 규정", [], SEC_ID, exec_viewer),
        ("B. 유의어·의미", "미국 무역 장벽 대응 부품 조달처 분산 및 안전재고 확보", [], SCM_ID, exec_viewer),
        ("B. 유의어·의미", "직원들이 외부 챗봇 쓸 때 기밀 자료 유출 막는 사내 규정", [], AI_ID, exec_viewer),
        ("B. 유의어·의미", "경쟁사 소송 방어용 지식재산권 해외 출원 확대 전략", [], IP_ID, exec_viewer),
        ("B. 유의어·의미", "핵심 엔지니어 유지 방안이랑 연구 자율성 요구 이슈", [], "MTG-2026-09-15", exec_viewer),
        ("B. 유의어·의미", "자체 개발 대비 제품 출시 기간 단축 목표가 몇 년이었지?", [], "MTG-2026-09-15", exec_viewer),
        # C. Unrelated queries (3 — expected no match)
        ("C. 무관 질의 오탐", "본사 구내식당 오늘 점심 메뉴 알려줘", [], None, exec_viewer),
        ("C. 무관 질의 오탐", "사옥 지하 주차장 정기권 신청 방법", [], None, exec_viewer),
        ("C. 무관 질의 오탐", "창립기념일 휴무 및 경조사 지원금 안내", [], None, exec_viewer),
        # D. Clearance boundary (2 — STAFF clearance 2 must NOT see classification 3 meetings)
        ("D. 권한 격리", "기업가치 상한선이랑 가격 타당성 재검토 기준", [], None, staff_viewer),
        ("D. 권한 격리", "외부 해킹 취약점 점검 및 관리자 계정 다중인증", [], None, staff_viewer),
    ]

    # The background pass embeds the finalized meetings (a search embeds only its query)
    while embed_pending(store, embedder).get("pending"):
        pass

    stats = {
        "keyword": {"kw_hits": 0, "kw_total": 0, "para_hits": 0, "para_total": 0, "mrr_sum": 0.0, "mrr_n": 0, "fp": 0, "fp_total": 0, "acl_leaks": 0},
        "hybrid": {"kw_hits": 0, "kw_total": 0, "para_hits": 0, "para_total": 0, "mrr_sum": 0.0, "mrr_n": 0, "fp": 0, "fp_total": 0, "acl_leaks": 0},
        "details": [],
        "embedder": embedder.name,
    }

    for cat, q, topics, expected, viewer in cases:
        kw_out = retrieve_meeting_context(q, topics, store=store, viewer=viewer, use_semantic=False, today=date(2026, 10, 25))
        hy_out = retrieve_meeting_context(q, topics, store=store, viewer=viewer, embedder=embedder, today=date(2026, 10, 25))
        kw_ids = [m["id"] for m in kw_out["meetings"]]
        hy_ids = [m["id"] for m in hy_out["meetings"]]

        for label, got in (("keyword", kw_ids), ("hybrid", hy_ids)):
            s = stats[label]
            if cat == "A. 직접 키워드":
                s["kw_total"] += 1
                s["mrr_n"] += 1
                if expected in got:
                    s["kw_hits"] += 1
                    s["mrr_sum"] += 1.0 / (got.index(expected) + 1)
            elif cat == "B. 유의어·의미":
                s["para_total"] += 1
                s["mrr_n"] += 1
                if expected in got:
                    s["para_hits"] += 1
                    s["mrr_sum"] += 1.0 / (got.index(expected) + 1)
            elif cat == "C. 무관 질의 오탐":
                s["fp_total"] += 1
                if got:
                    s["fp"] += 1
            elif cat == "D. 권한 격리":
                if any(mid in got for mid in ("MTG-2026-09-15", SEC_ID, IP_ID)):
                    s["acl_leaks"] += 1

        ok_kw = (expected in kw_ids) if expected else (len(kw_ids) == 0)
        ok_hy = (expected in hy_ids) if expected else (len(hy_ids) == 0)
        stats["details"].append((cat, q, expected or "(없음)", kw_ids, hy_ids, ok_kw, ok_hy))

    return stats


def _pct(num: int, den: int) -> str:
    return f"{num}/{den} ({100.0 * num / den:.0f}%)" if den else "-"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true", help="Print raw JSON summary as well")
    args = parser.parse_args()

    dsn = os.environ.get("MEETINGS_TEST_DATABASE_URL", "").strip()
    if not dsn:
        raise SystemExit("MEETINGS_TEST_DATABASE_URL is not set.")

    _reset_schemas(dsn)
    mem = eval_conversational_memory(dsn)
    mtg = eval_meeting_retrieval(dsn)
    _reset_schemas(dsn)

    print(f"# 개선 전후 정량 평가 결과\n")
    print(f"- 임베딩 모델: `{mem['embedder']}` · 상시 지시 저장: `{mem['preference_writes']}`")
    print("- 합성 데이터 시연: 대화 기록 · 회의록 · 질의는 이 스크립트가 만든 것이고, '기존'은 개선 기능을 끈 같은 코드다. 운영 측정이 아니다.\n")

    print("## 1. 대화 기억(Conversational Memory) 개선 비교\n")
    print("| 평가 항목 | 기존 (Raw-turn RRF) | 개선 (2-Tier + Recency + 지시어 보강) |")
    print("| --- | :---: | :---: |")
    mb, mn = mem["baseline"], mem["improved"]
    print(f"| A. 타 주제 질문 시 상시 지시 유지율 ↑ | {_pct(*mb['standing_rule_recall'])} | {_pct(*mn['standing_rule_recall'])} |")
    print(f"| B. 지시 변경·철회 반영률 ↑ | {_pct(*mb['conflict_resolution'])} | {_pct(*mn['conflict_resolution'])} |")
    print(f"| C. 대명사·지시어 후속 질의 회상률 ↑ | {_pct(*mb['deictic_recall'])} | {_pct(*mn['deictic_recall'])} |")
    print(f"| D. 무관 질의 에피소드 노이즈율 ↓ | {_pct(*mb['episodic_noise_rate'])} | {_pct(*mn['episodic_noise_rate'])} |")

    print("\n활성 추출된 Tier-1 규칙 (seed 종료 시점):")
    for p in mem["active_preferences_after_seed"]:
        print(f"- [{p['category']}/{p['topic']}] {p['content']}")

    print("\n## 2. 회의록 검색(`run_meeting_context_retrieval`) 개선 비교\n")
    print("| 평가 항목 | 기존 (키워드 단독) | 개선 (키워드 + 임베딩 하이브리드) |")
    print("| --- | :---: | :---: |")
    mk, mh = mtg["keyword"], mtg["hybrid"]
    kw_all = (mk["kw_hits"] + mk["para_hits"], mk["kw_total"] + mk["para_total"])
    hy_all = (mh["kw_hits"] + mh["para_hits"], mh["kw_total"] + mh["para_total"])
    print(f"| A. 직접 키워드 질의 Recall@3 ↑ | {_pct(mk['kw_hits'], mk['kw_total'])} | {_pct(mh['kw_hits'], mh['kw_total'])} |")
    print(f"| B. 유의어·의미 변형 질의 Recall@3 ↑ | {_pct(mk['para_hits'], mk['para_total'])} | {_pct(mh['para_hits'], mh['para_total'])} |")
    print(f"| 전체 질의 Recall@3 ↑ | {_pct(*kw_all)} | {_pct(*hy_all)} |")
    print(f"| 전체 MRR@3 ↑ | {mk['mrr_sum'] / mk['mrr_n']:.3f} | {mh['mrr_sum'] / mh['mrr_n']:.3f} |")
    print(f"| C. 무관 질의 오탐률 ↓ | {_pct(mk['fp'], mk['fp_total'])} | {_pct(mh['fp'], mh['fp_total'])} |")
    print(f"| D. 대외비 권한 침해 건수 (0 필수) | {mk['acl_leaks']}건 | {mh['acl_leaks']}건 |")

    if args.json:
        print("\n```json")
        print(json.dumps({"memory": {"baseline": mb, "improved": mn}, "meeting": {"keyword": mk, "hybrid": mh}}, ensure_ascii=False, indent=2))
        print("```")


if __name__ == "__main__":
    main()
