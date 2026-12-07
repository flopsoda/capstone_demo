-- Standing user instructions, preferences and persistent context extracted from direct exchanges.
-- Kept separately from episodic turns (mem_turns) so standing rules are always applied regardless
-- of topic similarity, and superseded cleanly when the user changes or revokes a rule.

CREATE TABLE mem_preferences (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_key          text NOT NULL,
    category          text NOT NULL CHECK (category IN ('instruction', 'preference', 'context')),
    topic             text NOT NULL,              -- normalized slot key, e.g. '보고 관점', '응답 형식'
    content           text NOT NULL,              -- concise natural-language rule or preference
    status            text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded', 'revoked')),
    source_turn_id    bigint REFERENCES mem_turns(id) ON DELETE SET NULL,
    superseded_by_id  bigint REFERENCES mem_preferences(id) ON DELETE SET NULL,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX mem_preferences_user_active ON mem_preferences (user_key, updated_at DESC) WHERE status = 'active';
