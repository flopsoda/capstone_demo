-- Entities the news is tagged with (news/entities.py): the companies a system knows (its company data) and the
-- subjects its users watch. id is the Enterprise KG's id for the same company (org:<normalized name>), so
-- news_mentions.entity_ref and the graph name one company the same way.
CREATE TABLE news_entities (
    id            text PRIMARY KEY,                -- org:삼성전자
    name          text NOT NULL,                   -- 삼성전자
    aliases       text[] NOT NULL DEFAULT '{}',    -- every name that refers to it (the name included): 삼성전자, Samsung Electronics
    exclude       text[] NOT NULL DEFAULT '{}',    -- other names that contain an alias but are someone else: 삼성전자서비스
    context       text[] NOT NULL DEFAULT '{}',    -- words that confirm an ambiguous alias (business, products, people)
    ambiguous     boolean NOT NULL DEFAULT false,  -- an alias alone is not enough: a context word must appear too
    source        text NOT NULL,                   -- company_data | watchlist
    tagged_until  timestamptz,                     -- articles discovered / fetched up to here are tagged (NULL: none yet)
    updated_at    timestamptz NOT NULL DEFAULT now()
);

-- The words a request's terms were widened with (news/expand.py), kept so the same query never asks the model twice.
CREATE TABLE news_query_expansions (
    query       text PRIMARY KEY,                  -- the normalized query (text.target)
    expansions  jsonb NOT NULL,                    -- {term: [other words for it]}
    method      text NOT NULL,                     -- llm | none (the model did not answer: retried after a day)
    created_at  timestamptz NOT NULL DEFAULT now()
);
