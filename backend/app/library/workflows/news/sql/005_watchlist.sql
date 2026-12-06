-- What each user watches and the briefings made for them (news_watch.py). A watch belongs to one user (the run's
-- principal); the user's groups and clearance are kept with it, so a scheduled briefing reads of the meeting
-- records (the Enterprise KG's decisions) only what that user may read.
CREATE TABLE news_watches (
    id              bigserial PRIMARY KEY,
    owner           text NOT NULL,                     -- the user's email
    owner_name      text NOT NULL DEFAULT '',
    owner_groups    text[] NOT NULL DEFAULT '{}',      -- as of the user's last change to the list
    owner_clearance integer NOT NULL DEFAULT 0,
    subject         text NOT NULL,                     -- as the user named it: 삼성전자, HBM 시장
    entity_id       text REFERENCES news_entities(id) ON DELETE SET NULL,  -- a company: the articles tagged with it
    purpose         text NOT NULL DEFAULT 'general' CHECK (purpose IN ('general', 'risk')),
    risk_topics     text[] NOT NULL DEFAULT '{}',      -- purpose risk: the kinds of risk to look at first
    cadence         text NOT NULL DEFAULT 'daily' CHECK (cadence IN ('daily', 'weekly')),
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (owner, subject)
);

-- One briefing: a user's watched subjects over one period, with numbered sources.
CREATE TABLE news_briefings (
    id          bigserial PRIMARY KEY,
    owner       text NOT NULL,
    cadence     text NOT NULL CHECK (cadence IN ('daily', 'weekly', 'now')),
    period_from timestamptz NOT NULL,
    period_to   timestamptz NOT NULL,
    content     jsonb NOT NULL,                        -- subjects (topics, risks, so-what, company records) and citations
    text        text NOT NULL,                         -- the briefing as plain text (chat, mail)
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (owner, cadence, period_to)
);
CREATE INDEX news_briefings_owner ON news_briefings (owner, created_at DESC);
