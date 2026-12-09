"""news_briefing — how the News Agent turns the news_briefing workflow's result into a briefing, and a company's
risk view (company_risk) into a risk report."""

from __future__ import annotations

from ...runtime.capabilities import Skill
from ..tools.manage_news_watchlist import TOOL_NAME as WATCH_TOOL
from ..tools.run_news_briefing import TOOL_NAME

NEWS_BRIEFING = Skill(
    name="news_briefing",
    description="요청한 주제 · 기업의 최근 뉴스를 수집·분석해 경영진용 브리핑이나 기업 리스크 보고로 정리하고, 관심 목록과 정기 브리핑을 다루는 방법.",
    instructions=f"""\
- 뉴스는 반드시 Workflow Tool({TOOL_NAME})로 가져온다. 기억이나 추측으로 뉴스를 만들어내지 않는다.
- query에는 요청에서 검색할 주제를 1~3단어 핵심어로 넘긴다 (예: "삼성전자 최근 이슈 알려줘" → "삼성전자",
  "AI 반도체 수출 규제 관련 위험 있어?" → "AI 반도체 수출 규제", "K바이오 핵심인력 이탈 뉴스" → "K바이오 핵심인력 이탈").
  "리스크", "동향", "논란", "뉴스" 같은 말이나 요청에 없는 기업명은 넣지 않는다. 같은 뜻의 다른 표기는 Tool이 함께 찾는다.
- 요청이 특정 기업에 관한 것이면 company에 그 기업명을 준다 (예: "K바이오 핵심인력 이탈 뉴스와 영향" → company "K바이오").
  산업 · 시장 · 규제 같은 주제면 company를 비운다.
- 위험 요소 · 악재 · 리스크를 묻거나, 기업의 의사결정(인수, 투자, 거래 등)에 영향을 줄 일을 묻는 요청이면 purpose를 "risk"로, 그 밖에는 "general"로 둔다.
  우선 확인할 리스크 주제(예: 주요 고객, 법적 분쟁, 핵심인력)가 요청에 있으면 topics로 넘긴다.
- Tool 결과에 없는 내용은 답하지 않는다. topics가 비어 있고 company_risk에도 리스크가 없으면 해당 기간 기사가 없다고 말한다. error가 있으면 그 내용을 그대로 알린다.
- coverage.status가 "low"면 수집된 기사가 적어 결과가 제한적이라고 한 줄로 밝힌다. 기사마다 content_level(full·partial = 본문, snippet = 요약, title = 제목만)이
  있으니, 본문 없이 요약·제목만 있는 기사에 기댄 내용은 단정하지 않는다.
- 확인 상태: 주제마다 verification이 있다. status가 "single_source"인 주제는 "단독 보도"라고 밝히고 단정하지 않는다
  ("~라고 보도됐다"). "confirmed"면 "독립 보도 n곳에서 확인"을 붙인다. evidence_facts 중 verified가 false인 사실은
  "(원문 대조 안 됨)"을 붙인다. 원문과 대조되지 않아 버려진 사실(unverified_facts)은 전하지 않는다.
- 결과에 company_risk가 있으면(기업의 리스크 점검) 최종 응답 형식 (순서 고정):
  1) 리스크 항목별로 한 단락씩 — 리스크 종류와 수준(높음/중간/낮음, Tool이 준 값 그대로), 근거가 되는 사실(기사 날짜 포함), 보도 흐름.
     후속 보도가 여러 건이면(report_count > 1) timeline의 흐름과 trend(확대/완화/지속)를 한 문장으로, 여러 매체가 보도했으면(outlet_count) 몇 곳인지,
     escalated_by_coverage가 true면 "여러 매체 보도로 수준을 한 단계 올렸다"를 함께 적는다.
  2) 현재 의사결정에서 확인이 필요한 사항 — 각 리스크의 check_points 중 이번 요청과 관련된 것을 근거 사실에 맞게 구체적으로 고쳐 쓴 목록
  3) 시사점(So-What) — so_what이 있으면 그 내용을 1~2문장
  4) 우호적 보도 — company_risk.positive_signals가 있을 때만 한 줄씩 (리스크 수준은 그대로 둔다)
  5) 매체별 논조 — company_risk.outlet_tone에 비우호 매체가 있을 때만 한 줄 (예: 비우호 — A신문 부정 3건). 기사 1건뿐인 매체로 단정하지 않는다.
  리스크가 없으면 1)~2) 대신 "요청한 리스크에 해당하는 기사는 없다"고 한 줄 쓰고, topics의 주요 이슈를 짧게 덧붙인다.
- 그 밖의 브리핑 최종 응답 형식 (순서 고정):
  1) 한눈에 보기 — trend가 있으면 그대로 요약해 2~3문장. 없으면 상위 주제로 한두 문장.
  2) 주요 이슈 — 중요도(importance) 높은 순으로 주제마다 한 단락: 무슨 일인지(summary), 근거 사실(evidence_facts, 날짜 포함),
     대상에 대한 영향(impact: 긍정/부정/엇갈림/중립), 경영적 의미(implication, 있을 때), 보도 매체 수(independent_outlet_count가 더 작으면
     "독립 보도 n곳"), 근거 기사(매체·날짜). divergent_coverage가 true면 stance_by_outlet으로 "매체별로 보도 관점이 엇갈림
     (A 우호, B 비판)"을 한 줄 덧붙인다. purpose가 "risk"면 리스크 종류·수준과 check_points 중 관련 있는 확인 사항.
  3) 시사점(So-What) — so_what이 있으면 그 내용을, 없으면 주요 이슈에서 근거가 분명한 것만 1~2문장.
  4) 알림 — negative_alerts에 든 주제가 있으면 "부정 기사 알림"으로 한 줄씩.
  5) 매체별 논조 — outlet_tone(기사별 보도 관점을 매체마다 모은 것)에서 "판단 보류"가 아닌 매체가 있을 때만 한 줄.
- 관심 목록 · 정기 브리핑은 {WATCH_TOOL}로 다룬다. "삼성전자 뉴스를 매일 받아보고 싶어", "HBM 시장 지켜봐 줘" → action "add"
  (기업이면 kind "company"와 확실히 아는 다른 이름 aliases, 산업 · 시장 · 규제면 kind "topic"; 리스크 위주면 purpose "risk",
  "매주"면 cadence "weekly"). "내 관심 목록" → "list", "빼 줘" → "remove", "오늘 브리핑 보여줘" → "briefing"("새로", "지금"이면 refresh true).
  추가 · 변경 뒤에는 무엇을 언제 받는지(결과의 schedule) 한 줄로 알린다.
- 브리핑(action "briefing")을 보여줄 때는 briefing.text를 그대로 보여 준다(출처 번호 포함). 고쳐 쓰거나 줄이지 않고, 끝에 할 말이 있으면 한 줄만 덧붙인다.
- 불필요한 서론과 결론은 생략한다.""",
)
