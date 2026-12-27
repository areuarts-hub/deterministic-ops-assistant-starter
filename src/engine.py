"""Deterministic SQLite WAL + FTS5 (BM25) knowledge & approval state engine.

Core design principle:
  - Prices, catalogs, permissions, idempotency keys, and approvals live in deterministic
    Python + SQLite WAL (0% LLM fabrication).
  - Internal SOP manuals are retrieved via exact FTS5 lexical search; undocumented queries
    are explicitly logged as missing instead of hallucinated.
  - Irreversible approvals require explicit `confirmed=True` and append to a local JSONL ledger.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml


def load_tenant_config(config_path: Path) -> dict[str, Any]:
    with config_path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if "business" not in data or "catalog" not in data:
        raise ValueError("Invalid tenant config.yaml: requires `business` and `catalog` keys.")
    return data


def verify_hmac_signature(payload_bytes: bytes, signature_header: str | None, secret: str) -> bool:
    """Constant-time HMAC-SHA256 webhook verification."""
    if not signature_header or not secret:
        return False
    provided = signature_header.removeprefix("sha256=").strip()
    expected = hmac.new(secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()
    return hmac.compare_digest(provided, expected)


class OperationsStore:
    """SQLite WAL + FTS5 deterministic store with idempotency and JSONL audit trail."""

    def __init__(self, db_path: Path, ledger_path: Path, config: dict[str, Any]) -> None:
        self.db_path = db_path
        self.ledger_path = ledger_path
        self.config = config
        self.conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self.conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute("PRAGMA synchronous=NORMAL;")
        cur.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS sop_fts USING fts5(
                doc_id UNINDEXED,
                title,
                body,
                tokenize='unicode61 remove_diacritics 2'
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS missing_queries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                query TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS webhook_idempotency (
                idempotency_key TEXT PRIMARY KEY,
                received_at TEXT NOT NULL
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS approvals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                requester TEXT NOT NULL,
                peer_replacement TEXT NOT NULL,
                shift_date TEXT NOT NULL,
                floor_staff_remaining INTEGER NOT NULL,
                status TEXT NOT NULL,
                reason TEXT NOT NULL,
                created_at TEXT NOT NULL,
                decided_at TEXT
            );
            """
        )
        self.conn.commit()

    def index_markdown_folder(self, knowledge_dir: Path) -> int:
        """Index all Markdown SOP files into SQLite FTS5."""
        cur = self.conn.cursor()
        cur.execute("DELETE FROM sop_fts;")
        indexed = 0
        if knowledge_dir.exists():
            for md_file in sorted(knowledge_dir.glob("*.md")):
                text = md_file.read_text(encoding="utf-8")
                title_match = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
                title = title_match.group(1).strip() if title_match else md_file.stem
                cur.execute(
                    "INSERT INTO sop_fts (doc_id, title, body) VALUES (?, ?, ?);",
                    (md_file.name, title, text),
                )
                indexed += 1
        self.conn.commit()
        return indexed

    def search_catalog(self, query: str) -> list[dict[str, Any]]:
        """Deterministic catalog & synonym lookup straight from tenant config.yaml."""
        q = query.strip().lower()
        if not q:
            return list(self.config.get("catalog", []))
        matches = []
        for item in self.config.get("catalog", []):
            haystack = " ".join(
                [
                    str(item.get("sku", "")),
                    str(item.get("name", "")),
                    str(item.get("category", "")),
                    " ".join(item.get("aliases", [])),
                ]
            ).lower()
            if q in haystack or any(tok in haystack for tok in q.split() if len(tok) >= 3):
                matches.append(item)
        return matches

    def search_sop(self, query: str, limit: int = 3) -> dict[str, Any]:
        """Exact lexical FTS5/BM25 retrieval. Never fabricates; logs gaps to `missing_queries`."""
        tokens = [t for t in re.findall(r"[A-Za-zÀ-ÿ0-9]+", query) if len(t) >= 3]
        if not tokens:
            return {"found": False, "logged_to_missing": False, "matches": [], "message": "Empty query"}

        fts_expr = " OR ".join(f'"{tok}"' for tok in tokens)
        rows = self.conn.execute(
            """
            SELECT doc_id, title,
                   snippet(sop_fts, 2, '[', ']', '...', 24) AS excerpt,
                   bm25(sop_fts) AS rank
            FROM sop_fts
            WHERE sop_fts MATCH ?
            ORDER BY rank
            LIMIT ?;
            """,
            (fts_expr, limit),
        ).fetchall()

        if not rows:
            now = datetime.now(timezone.utc).isoformat()
            self.conn.execute(
                "INSERT INTO missing_queries (query, created_at) VALUES (?, ?);",
                (query.strip(), now),
            )
            self.conn.commit()
            return {
                "found": False,
                "logged_to_missing": True,
                "matches": [],
                "message": "Not documented in SOP manuals. Logged for manager review instead of guessing.",
            }

        return {
            "found": True,
            "logged_to_missing": False,
            "matches": [dict(r) for r in rows],
        }

    def register_idempotency_key(self, key: str) -> bool:
        """Return True if key is new, False if duplicate webhook retry."""
        try:
            self.conn.execute(
                "INSERT INTO webhook_idempotency (idempotency_key, received_at) VALUES (?, ?);",
                (key, datetime.now(timezone.utc).isoformat()),
            )
            self.conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def create_approval_draft(
        self,
        *,
        requester: str,
        peer_replacement: str,
        shift_date: str,
        floor_staff_remaining: int,
        reason: str,
    ) -> dict[str, Any]:
        min_floor = int(self.config.get("business", {}).get("min_floor_staff", 2))
        floor_alert = floor_staff_remaining < min_floor
        now = datetime.now(timezone.utc).isoformat()
        cur = self.conn.execute(
            """
            INSERT INTO approvals
                (requester, peer_replacement, shift_date, floor_staff_remaining, status, reason, created_at)
            VALUES (?, ?, ?, ?, 'pending_confirmation', ?, ?);
            """,
            (requester, peer_replacement, shift_date, floor_staff_remaining, reason, now),
        )
        self.conn.commit()
        return {
            "approval_id": cur.lastrowid,
            "status": "pending_confirmation",
            "floor_coverage_alert": floor_alert,
            "min_floor_staff": min_floor,
            "business": self.config["business"]["name"],
        }

    def decide_approval(
        self, *, approval_id: int, decision: str, confirmed: bool, approver: str
    ) -> dict[str, Any]:
        """Human-in-the-loop guardrail: requires `confirmed=True` and appends to JSONL ledger."""
        if decision not in {"approved", "rejected"}:
            raise ValueError("Decision must be 'approved' or 'rejected'.")
        if not confirmed:
            raise PermissionError(
                "Irreversible state change blocked: explicit human approval (`confirmed=true`) is required."
            )

        row = self.conn.execute("SELECT * FROM approvals WHERE id = ?;", (approval_id,)).fetchone()
        if not row:
            raise LookupError(f"Approval draft #{approval_id} not found.")
        if row["status"] != "pending_confirmation":
            raise ValueError(f"Approval #{approval_id} already finalized as '{row['status']}'.")

        decided_at = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "UPDATE approvals SET status = ?, decided_at = ? WHERE id = ?;",
            (decision, decided_at, approval_id),
        )
        self.conn.commit()

        ledger_entry = {
            "timestamp": decided_at,
            "business": self.config["business"]["name"],
            "approval_id": approval_id,
            "decision": decision,
            "approver": approver,
            "requester": row["requester"],
            "shift_date": row["shift_date"],
        }
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with self.ledger_path.open("a", encoding="utf-8") as lf:
            lf.write(json.dumps(ledger_entry, ensure_ascii=False) + "\n")

        return {"ok": True, **ledger_entry}
