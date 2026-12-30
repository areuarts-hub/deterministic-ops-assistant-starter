# Deterministic Ops Assistant Starter (FastAPI + SQLite FTS5 + MCP)

A **config-driven, zero-hallucination hybrid AI operations starter** built in Python (**FastAPI, SQLite WAL + FTS5/BM25, HMAC webhook auth, idempotency, human-in-the-loop `confirmed=true` gates, and Model Context Protocol**).

> **Sanitized Open-Source Reference:** Uses fictional *Café Sierra Demo* data to demonstrate the exact production architectural pattern used in real hospitality/SMB operations — zero private business data or credentials.

![Deterministic Ops Assistant Starter Demo](assets/demo-readme-loop.gif)

## Why Hybrid Deterministic + AI?

Most AI agent demos fail in real operations because they rely on LLM memory for prices, shift schedules, and permissions. This architecture draws a hard boundary:

```mermaid
flowchart TD
    IN["WhatsApp / Telegram / MCP Client"] -->|"HMAC-SHA256 + Idempotency Key"| API["FastAPI / MCP Router"]
    API --> CAT["1. Prices & Catalogs -> YAML / SQL (0% Hallucination)"]
    API --> SOP["2. SOP Manuals -> SQLite FTS5 / BM25 (Unmatched -> missing_queries)"]
    API --> GATE["3. Approvals -> confirmed=true Gate + JSONL Audit Ledger"]
```

## Key Production Patterns Demonstrated

1. **0-Code-Edit White-Label Cloning:** Swap `config.yaml` and `knowledge/*.md` to deploy for a completely different business (verified in `test_zero_code_edit_white_label_tenant_switch`).
2. **Deterministic Lexical SOP Retrieval (`SQLite WAL + FTS5`):** Never guesses undocumented policies — logs gaps cleanly to `missing_queries`.
3. **Webhook Hardening:** Constant-time `HMAC-SHA256` signature validation + SQLite idempotency deduplication against retried webhooks.
4. **Human-in-the-Loop Safety:** Irreversible state transitions require explicit `confirmed=true`, emit floor-coverage alerts, and append to an immutable JSONL audit ledger.
5. **Safe Companion MCP Server (`src/mcp_tools.py`):** Intentionally omits destructive `delete`/`cancel` tools (enforced by unit test).

## Quickstart & Automated Tests

```bash
uv run --with fastapi --with pydantic --with pyyaml --with mcp --with pytest --with httpx pytest -v
```

Run the API locally:
```bash
uv run --with fastapi --with pydantic --with pyyaml --with uvicorn uvicorn src.app:app --reload
```

## License

MIT — built by **Carlos Arturo Eugenio Cabrera** ([LinkedIn](https://www.linkedin.com/in/carlos-arturo-eugenio-cabrera-753356296/)).
