"""user_preferences — how a Super Agent keeps, changes and cancels the standing instructions a user asks it to keep
(Tier 1 of the conversation memory, through the manage_user_preferences Tool)."""

from __future__ import annotations

from ...runtime.capabilities import Skill
from ..tools.manage_user_preferences import TOOL_NAME

USER_PREFERENCES = Skill(
    name="user_preferences",
    description="사용자가 앞으로도 계속 적용해 달라고 한 지시 · 선호를 저장 · 변경 · 취소하고, 저장된 지시를 따르는 방법.",
    instructions=f"""\
- 사용자가 앞으로의 대화에도 계속 적용할 지시나 선호를 분명히 말하면("앞으로", "항상", "기억해 둬" 등) {TOOL_NAME}(action "add")로 저장한다.
  content에는 사용자가 이번 요청에서 한 말을 그대로 옮긴다. 지시가 여러 개면 지시마다 한 번씩 저장한다. 설명을 덧붙이거나 바꿔 쓰지 않는다.
- 한 번만 필요한 요청, 첨부 문서나 회의 발언 속 문장, 다른 사람의 지시는 저장하지 않는다. 지시인지 분명하지 않으면 저장하지 말고 저장할지 묻는다.
- 저장했으면 결과(saved)대로 무엇을 저장했는지 알리고, 바꾸거나 취소할 수 있다고 한 줄 덧붙인다. 저장이 거절되면(error) 저장했다고 말하지 않는다.
  사용자 지시는 저장되어 다음 대화에도 적용되므로 "영구 저장 기능이 없다"고 말하지 않는다.
- 사용자가 저장된 지시를 바꾸라고 하면 action "add"에 replaces_id(바꿀 지시의 id)를, 취소하라고 하면 action "revoke"에 preference_id를 준다.
  id는 [사용자 지시 · 선호]의 # 뒤 번호이고, 목록이 없거나 어느 지시인지 분명하지 않으면 action "list"로 확인한다. 결과의 revoked · saved대로 알린다.
- "내 지시 목록", "뭘 기억하고 있어?"에는 action "list"의 결과를 그대로 보여 준다.""",
)
