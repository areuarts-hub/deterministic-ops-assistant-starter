"""Companion Model Context Protocol (MCP) Server with strict Human-in-the-Loop guardrails.

Intentionally omits destructive delete/cancel tools (enforced by automated test suite).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as _MCPServerCls  # mcp >= 2.0
except ImportError:
    from mcp.server.fastmcp import FastMCP as _MCPServerCls  # mcp 1.x

from src.engine import OperationsStore, load_tenant_config

BASE_DIR = Path(__file__).resolve().parent.parent

mcp = _MCPServerCls("deterministic-ops-assistant")

REGISTERED_TOOL_NAMES = (
    "search_catalog",
    "search_sop_no_hallucination",
    "create_approval_draft",
    "decide_approval_guarded",
)


def _get_store() -> OperationsStore:
    cfg = load_tenant_config(BASE_DIR / "config.yaml")
    store = OperationsStore(BASE_DIR / "ops_demo.db", BASE_DIR / "audit_ledger.jsonl", cfg)
    store.index_markdown_folder(BASE_DIR / "knowledge")
    return store


@mcp.tool()
def search_catalog(query: str) -> dict[str, Any]:
    """Deterministically query product prices and SKUs from tenant config.yaml (0% hallucination)."""
    store = _get_store()
    items = store.search_catalog(query)
    return {"business": store.config["business"]["name"], "count": len(items), "items": items}


@mcp.tool()
def search_sop_no_hallucination(query: str) -> dict[str, Any]:
    """Search internal Markdown SOP manuals via SQLite FTS5/BM25. Logs undocumented gaps instead of guessing."""
    store = _get_store()
    return store.search_sop(query)


@mcp.tool()
def create_approval_draft(
    requester: str,
    peer_replacement: str,
    shift_date: str,
    floor_staff_remaining: int,
    reason: str,
) -> dict[str, Any]:
    """Create a pending shift/leave approval draft with automatic minimum floor-coverage alert."""
    store = _get_store()
    return store.create_approval_draft(
        requester=requester,
        peer_replacement=peer_replacement,
        shift_date=shift_date,
        floor_staff_remaining=floor_staff_remaining,
        reason=reason,
    )


@mcp.tool()
def decide_approval_guarded(
    approval_id: int, decision: str, confirmed: bool, approver: str
) -> dict[str, Any]:
    """Finalize an approval ONLY when explicit human `confirmed=True` is passed; writes to JSONL audit ledger."""
    store = _get_store()
    return store.decide_approval(
        approval_id=approval_id,
        decision=decision,
        confirmed=confirmed,
        approver=approver,
    )


if __name__ == "__main__":
    mcp.run()
