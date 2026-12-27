"""Automated test suite proving zero-hallucination retrieval, HMAC, idempotency,
human-in-the-loop `confirmed=true` gates, and 0-code-edit tenant cloning.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path

from fastapi.testclient import TestClient

from src.app import create_app
from src.mcp_tools import REGISTERED_TOOL_NAMES

BASE_DIR = Path(__file__).resolve().parent.parent


def _sign(payload: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def test_deterministic_catalog_and_synonym_lookup(tmp_path: Path) -> None:
    app = create_app(
        config_path=BASE_DIR / "config.yaml",
        knowledge_dir=BASE_DIR / "knowledge",
        db_path=tmp_path / "test.db",
        ledger_path=tmp_path / "ledger.jsonl",
        webhook_secret="unit-secret",
    )
    client = TestClient(app)

    res = client.get("/catalog/search", params={"q": "cuernito"})
    assert res.status_code == 200
    data = res.json()
    assert data["business"] == "Café Sierra Demo"
    assert data["count"] == 1
    assert data["items"][0]["sku"] == "PAN-01"
    assert data["items"][0]["price"] == 58.0


def test_sqlite_fts5_sop_retrieval_and_zero_hallucination_missing_log(tmp_path: Path) -> None:
    app = create_app(
        config_path=BASE_DIR / "config.yaml",
        knowledge_dir=BASE_DIR / "knowledge",
        db_path=tmp_path / "test.db",
        ledger_path=tmp_path / "ledger.jsonl",
        webhook_secret="unit-secret",
    )
    client = TestClient(app)

    found = client.get("/sop/search", params={"q": "retrolavado espresso"}).json()
    assert found["found"] is True
    assert found["logged_to_missing"] is False
    assert found["matches"][0]["doc_id"] == "operacion_barra.md"

    missing = client.get("/sop/search", params={"q": "criptomonedas bitcoin reembolso"}).json()
    assert missing["found"] is False
    assert missing["logged_to_missing"] is True
    assert missing["matches"] == []


def test_webhook_hmac_signature_and_idempotency_guard(tmp_path: Path) -> None:
    secret = "super-secret-key"
    app = create_app(
        config_path=BASE_DIR / "config.yaml",
        knowledge_dir=BASE_DIR / "knowledge",
        db_path=tmp_path / "test.db",
        ledger_path=tmp_path / "ledger.jsonl",
        webhook_secret=secret,
    )
    client = TestClient(app)
    payload = b'{"event":"message.upsert","id":"msg-901"}'

    # 1. Invalid HMAC is rejected with 401
    bad = client.post(
        "/webhooks/incoming",
        content=payload,
        headers={"X-Hub-Signature-256": "sha256=invalid", "X-Idempotency-Key": "msg-901"},
    )
    assert bad.status_code == 401

    # 2. Valid HMAC accepted first time
    sig = _sign(payload, secret)
    first = client.post(
        "/webhooks/incoming",
        content=payload,
        headers={"X-Hub-Signature-256": sig, "X-Idempotency-Key": "msg-901"},
    )
    assert first.status_code == 200
    assert first.json()["status"] == "accepted"

    # 3. Retried duplicate webhook safely ignored
    dup = client.post(
        "/webhooks/incoming",
        content=payload,
        headers={"X-Hub-Signature-256": sig, "X-Idempotency-Key": "msg-901"},
    )
    assert dup.status_code == 200
    assert dup.json()["status"] == "duplicate_ignored"


def test_human_in_the_loop_confirmed_gate_and_jsonl_audit_ledger(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    app = create_app(
        config_path=BASE_DIR / "config.yaml",
        knowledge_dir=BASE_DIR / "knowledge",
        db_path=tmp_path / "test.db",
        ledger_path=ledger,
        webhook_secret="unit-secret",
    )
    client = TestClient(app)

    draft = client.post(
        "/approvals/draft",
        json={
            "requester": "Ana",
            "peer_replacement": "Luis",
            "shift_date": "2026-12-30",
            "floor_staff_remaining": 1,
            "reason": "Cita médica",
        },
    )
    assert draft.status_code == 200
    draft_data = draft.json()
    assert draft_data["floor_coverage_alert"] is True
    aid = draft_data["approval_id"]

    # Blocked without explicit confirmed=True
    blocked = client.post(
        f"/approvals/{aid}/decide",
        json={"decision": "approved", "confirmed": False, "approver": "Manager"},
    )
    assert blocked.status_code == 403

    # Allowed when confirmed=True and persisted to JSONL audit ledger
    ok = client.post(
        f"/approvals/{aid}/decide",
        json={"decision": "approved", "confirmed": True, "approver": "Manager"},
    )
    assert ok.status_code == 200
    assert ok.json()["decision"] == "approved"

    entries = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
    assert len(entries) == 1
    assert entries[0]["approval_id"] == aid
    assert entries[0]["approver"] == "Manager"


def test_zero_code_edit_white_label_tenant_switch(tmp_path: Path) -> None:
    """Proves cloning to a second business requires 0 Python code edits — only YAML + Markdown."""
    alt_cfg = tmp_path / "clinic_config.yaml"
    alt_cfg.write_text(
        """
business:
  name: "Clínica Norte Demo"
  timezone: "America/Mexico_City"
  currency: "MXN"
  min_floor_staff: 3
catalog:
  - sku: "CON-01"
    name: "Consulta General"
    category: "Servicios"
    price: 650.00
    aliases: ["consulta", "cita"]
""",
        encoding="utf-8",
    )
    alt_know = tmp_path / "clinic_docs"
    alt_know.mkdir()
    (alt_know / "citas.md").write_text(
        "# Política de Citas\nReagendar requiere 24 horas de aviso previo.", encoding="utf-8"
    )

    app = create_app(
        config_path=alt_cfg,
        knowledge_dir=alt_know,
        db_path=tmp_path / "clinic.db",
        ledger_path=tmp_path / "clinic.jsonl",
        webhook_secret="clinic-secret",
    )
    client = TestClient(app)
    assert client.get("/health").json()["business"] == "Clínica Norte Demo"
    assert client.get("/catalog/search", params={"q": "cita"}).json()["items"][0]["price"] == 650.0
    assert client.get("/sop/search", params={"q": "reagendar"}).json()["found"] is True


def test_mcp_server_intentionally_excludes_destructive_tools() -> None:
    for tool_name in REGISTERED_TOOL_NAMES:
        low = tool_name.lower()
        assert "delete" not in low
        assert "cancel" not in low
        assert "drop" not in low
        assert "destroy" not in low
