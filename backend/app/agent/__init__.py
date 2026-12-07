"""Server-side LLM Agent (Gemini Flash by default).

Layers (top -> bottom):
  routers/agent.py            HTTP: /api/v1/agent/{chat,media,confirm,cancel,session,status}
  agent/orchestrator.py       one user turn: context -> LLM (function calling) -> validated tools -> response
  agent/tools/*               Tool Registry; every tool wraps an EXISTING service function (inventory_service, ...)
  agent/confirmations.py      data changes only through a server-side confirmation (id, TTL, idempotency)
  agent/session.py            per-session context in SQLite (history, last product, drafts, pending work)
  agent/llm/*                 provider interface + Gemini / Mock / Ollama implementations

The LLM never writes the database: tools that change data only PREPARE a confirmation; the change runs when the
client calls /agent/confirm (or the person says a plain "yes" while that confirmation is pending).
"""
