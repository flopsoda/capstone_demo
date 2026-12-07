"""manage_user_preferences — the K Electronics system's instance, bound to its Super Agent's conversation memory."""

from __future__ import annotations

from ....library.tools.manage_user_preferences import make_user_preferences_tool
from .. import MEMORY

manage_user_preferences = make_user_preferences_tool(MEMORY)
