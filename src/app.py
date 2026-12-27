"""FastAPI service exposing deterministic catalog, FTS5 SOP search, approvals & HMAC webhooks."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

from src.engine import OperationsStore, load_tenant_config, verify_hmac_signature

BASE_DIR = Path(__file__).resolve().parent.parent


class ApprovalDraftIn(BaseModel):
    requester: str = Field(min_length=2)
    peer_replacement: str = Field(min_length=2)
    shift_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    floor_staff_remaining: int = Field(ge=0)
    reason: str = Field(min_length=2)


class ApprovalDecisionIn(BaseModel):
    decision: str
    confirmed: bool = False
    approver: str = Field(min_length=2)


def create_app(
    *,
    config_path: Path | None = None,
    knowledge_dir: Path | None = None,
    db_path: Path | None = None,
    ledger_path: Path | None = None,
    webhook_secret: str | None = None,
) -> FastAPI:
    cfg_path = config_path or Path(os.getenv("TENANT_CONFIG_PATH", str(BASE_DIR / "config.yaml")))
    know_dir = knowledge_dir or Path(os.getenv("TENANT_KNOWLEDGE_DIR", str(BASE_DIR / "knowledge")))
    sqlite_path = db_path or Path(os.getenv("OPS_DB_PATH", str(BASE_DIR / "ops_demo.db")))
    audit_path = ledger_path or Path(os.getenv("AUDIT_LEDGER_PATH", str(BASE_DIR / "audit_ledger.jsonl")))
    secret = webhook_secret if webhook_secret is not None else os.getenv("WEBHOOK_HMAC_SECRET", "demo-dev-secret")

    config = load_tenant_config(cfg_path)
    store = OperationsStore(sqlite_path, audit_path, config)
    indexed_docs = store.index_markdown_folder(know_dir)

    app = FastAPI(
        title=f"Deterministic Ops Assistant — {config['business']['name']}",
        version="1.0.0",
    )
    app.state.store = store
    app.state.webhook_secret = secret

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "business": config["business"]["name"],
            "catalog_items": len(config.get("catalog", [])),
            "indexed_sops": indexed_docs,
        }

    @app.get("/catalog/search")
    def catalog_search(q: str = "") -> dict[str, Any]:
        items = store.search_catalog(q)
        return {"business": config["business"]["name"], "count": len(items), "items": items}

    @app.get("/sop/search")
    def sop_search(q: str) -> dict[str, Any]:
        return store.search_sop(q)

    @app.post("/approvals/draft")
    def create_draft(body: ApprovalDraftIn) -> dict[str, Any]:
        return store.create_approval_draft(**body.model_dump())

    @app.post("/approvals/{approval_id}/decide")
    def decide(approval_id: int, body: ApprovalDecisionIn) -> dict[str, Any]:
        try:
            return store.decide_approval(
                approval_id=approval_id,
                decision=body.decision,
                confirmed=body.confirmed,
                approver=body.approver,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/webhooks/incoming")
    async def incoming_webhook(
        request: Request,
        x_hub_signature_256: str | None = Header(default=None),
        x_idempotency_key: str | None = Header(default=None),
    ) -> dict[str, Any]:
        raw_body = await request.body()
        if not verify_hmac_signature(raw_body, x_hub_signature_256, app.state.webhook_secret):
            raise HTTPException(status_code=401, detail="Invalid HMAC-SHA256 webhook signature.")
        if not x_idempotency_key:
            raise HTTPException(status_code=400, detail="Missing X-Idempotency-Key header.")
        if not store.register_idempotency_key(x_idempotency_key):
            return {"status": "duplicate_ignored", "idempotency_key": x_idempotency_key}
        return {"status": "accepted", "idempotency_key": x_idempotency_key, "bytes": len(raw_body)}

    return app


app = create_app()
