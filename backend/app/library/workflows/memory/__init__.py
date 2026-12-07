"""Conversation memory of a Super Agent: its direct conversations kept per user, embedded, and recalled by meaning.

    memory.py     SuperAgentMemory (runtime.memory.ConversationMemory): remember after a direct run, recall before one
    store.py      MemoryStore: mem_* tables in the system's own schema, search by meaning (pgvector) and by words (pg_trgm)
    embedding.py  embedding providers (OpenAI · Ollama), chosen by MEMORY_EMBED_*
    reembed.py    CLI: vectors of the configured model for chunks that lack one (after a model change)

The runtime calls it around a Super Agent's direct run; the user's standing instructions (Tier 1) are kept only
through the agent-visible manage_user_preferences Tool (library/tools/manage_user_preferences.py), at the user's request.
"""
