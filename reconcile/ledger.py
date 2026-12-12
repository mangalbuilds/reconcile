"""Durable SQLite ledger: operations, attempts, claims, verifications, queue."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .identity import new_secret
from .models import AttemptState, Intent, OperationState
from .states import check_attempt_transition, check_operation_transition

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS operations (
    operation_id TEXT PRIMARY KEY,
    client_key TEXT NOT NULL UNIQUE,
    token TEXT NOT NULL UNIQUE,
    intent_hash TEXT NOT NULL,
    tool TEXT NOT NULL,
    entity TEXT NOT NULL,
    target TEXT NOT NULL,
    amount REAL,
    canonical_intent TEXT NOT NULL,
    state TEXT NOT NULL,
    conflict_candidate INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS attempts (
    attempt_id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL REFERENCES operations(operation_id),
    state TEXT NOT NULL,
    dispatch_marker INTEGER NOT NULL DEFAULT 0,
    failure_reason TEXT,
    result_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS claims (
    operation_id TEXT PRIMARY KEY REFERENCES operations(operation_id),
    owner TEXT NOT NULL,
    fence INTEGER NOT NULL DEFAULT 1,
    lease_until TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS verifications (
    verification_id INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_id TEXT NOT NULL REFERENCES operations(operation_id),
    attempt_id TEXT,
    source TEXT NOT NULL,
    found INTEGER NOT NULL,
    evidence_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS human_queue (
    operation_id TEXT PRIMARY KEY REFERENCES operations(operation_id),
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    resolved INTEGER NOT NULL DEFAULT 0,
    resolution TEXT
);

CREATE TABLE IF NOT EXISTS contracts (
    tool TEXT PRIMARY KEY,
    draft_json TEXT NOT NULL,
    provenance TEXT NOT NULL,
    approved INTEGER NOT NULL DEFAULT 0,
    approved_by TEXT,
    approved_at TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_operations_scope ON operations(tool, entity, target, state);
CREATE INDEX IF NOT EXISTS idx_attempts_operation ON attempts(operation_id);
CREATE INDEX IF NOT EXISTS idx_attempts_state ON attempts(state);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _utc_after(seconds: int) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()


class Ledger:
    def __init__(self, path: str | Path = "reconcile.db") -> None:
        self.path = str(path)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ---------------------------------------------------------------- secret
    def get_or_create_secret(self) -> str:
        row = self.conn.execute("SELECT value FROM meta WHERE key='hmac_secret'").fetchone()
        if row is not None:
            return str(row["value"])
        secret = new_secret()
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES('hmac_secret', ?)", (secret,)
            )
        row = self.conn.execute("SELECT value FROM meta WHERE key='hmac_secret'").fetchone()
        return str(row["value"])

    # ------------------------------------------------------------ operations
    def create_operation(
        self,
        operation_id: str,
        client_key: str,
        token: str,
        intent: Intent,
        conflict_candidate: bool = False,
        note: str | None = None,
    ) -> None:
        now = _now()
        with self.conn:
            self.conn.execute(
                """INSERT INTO operations(
                    operation_id, client_key, token, intent_hash, tool, entity, target,
                    amount, canonical_intent, state, conflict_candidate, note,
                    created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    operation_id,
                    client_key,
                    token,
                    intent.intent_hash(),
                    intent.tool,
                    intent.entity,
                    intent.target,
                    intent.amount,
                    intent.canonical_json(),
                    OperationState.OPEN.value,
                    1 if conflict_candidate else 0,
                    note,
                    now,
                    now,
                ),
            )

    def get_operation(self, operation_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM operations WHERE operation_id=?", (operation_id,)
        ).fetchone()

    def get_operation_by_client_key(self, client_key: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM operations WHERE client_key=?", (client_key,)
        ).fetchone()

    def set_operation_state(
        self, operation_id: str, new_state: OperationState, note: str | None = None
    ) -> None:
        row = self.get_operation(operation_id)
        if row is None:
            raise KeyError(operation_id)
        check_operation_transition(OperationState(row["state"]), new_state)
        with self.conn:
            self.conn.execute(
                "UPDATE operations SET state=?, note=COALESCE(?, note), updated_at=? "
                "WHERE operation_id=?",
                (new_state.value, note, _now(), operation_id),
            )

    def list_operations(self, limit: int = 200) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT * FROM operations ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        )

    def list_open_in_scope(self, tool: str, entity: str, target: str) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT * FROM operations WHERE tool=? AND entity=? AND target=? AND state=?",
                (tool, entity, target, OperationState.OPEN.value),
            ).fetchall()
        )

    def list_unresolved_in_scope(
        self, tool: str, entity: str, target: str
    ) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                """SELECT * FROM operations
                   WHERE tool=? AND entity=? AND target=? AND state IN (?,?)""",
                (
                    tool,
                    entity,
                    target,
                    OperationState.OPEN.value,
                    OperationState.ESCALATED.value,
                ),
            ).fetchall()
        )

    def clear_conflict_candidate(self, operation_id: str, note: str) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE operations SET conflict_candidate=0, note=?, updated_at=? "
                "WHERE operation_id=?",
                (f"conflict_cleared:{note}", _now(), operation_id),
            )
        self.resolve_queue(operation_id, note)

    # -------------------------------------------------------------- attempts
    def create_attempt(self, operation_id: str) -> str:
        attempt_id = f"{operation_id}-a{int(datetime.now(UTC).timestamp() * 1000)}"
        suffix = 0
        while self.get_attempt(attempt_id) is not None:
            suffix += 1
            attempt_id = (
                f"{operation_id}-a{int(datetime.now(UTC).timestamp() * 1000)}-{suffix}"
            )
        now = _now()
        with self.conn:
            self.conn.execute(
                """INSERT INTO attempts(
                    attempt_id, operation_id, state, dispatch_marker,
                    created_at, updated_at
                ) VALUES(?,?,?,?,?,?)""",
                (attempt_id, operation_id, AttemptState.CREATED.value, 0, now, now),
            )
        return attempt_id

    def get_attempt(self, attempt_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)
        ).fetchone()

    def latest_attempt(self, operation_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM attempts WHERE operation_id=? ORDER BY created_at DESC LIMIT 1",
            (operation_id,),
        ).fetchone()

    def list_attempts(self, operation_id: str) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT * FROM attempts WHERE operation_id=? ORDER BY created_at",
                (operation_id,),
            ).fetchall()
        )

    def set_attempt_state(
        self,
        attempt_id: str,
        new_state: AttemptState,
        reason: str | None = None,
        result: dict[str, Any] | None = None,
    ) -> None:
        row = self.get_attempt(attempt_id)
        if row is None:
            raise KeyError(attempt_id)
        check_attempt_transition(AttemptState(row["state"]), new_state)
        result_json = json.dumps(result) if result is not None else row["result_json"]
        with self.conn:
            self.conn.execute(
                "UPDATE attempts SET state=?, failure_reason=COALESCE(?, failure_reason), "
                "result_json=?, updated_at=? WHERE attempt_id=?",
                (new_state.value, reason, result_json, _now(), attempt_id),
            )

    def mark_dispatched(self, attempt_id: str) -> None:
        """Persist the send marker before the network call (conservative)."""
        row = self.get_attempt(attempt_id)
        if row is None:
            raise KeyError(attempt_id)
        current = AttemptState(row["state"])
        if current is AttemptState.CREATED:
            check_attempt_transition(current, AttemptState.ATTEMPTING)
            current = AttemptState.ATTEMPTING
        check_attempt_transition(current, AttemptState.DISPATCHED)
        with self.conn:
            self.conn.execute(
                "UPDATE attempts SET state=?, dispatch_marker=1, updated_at=? WHERE attempt_id=?",
                (AttemptState.DISPATCHED.value, _now(), attempt_id),
            )

    # ---------------------------------------------------------------- claims
    def acquire_claim(self, operation_id: str, owner: str, lease_seconds: int = 60) -> int | None:
        now = _now()
        lease_until = _utc_after(lease_seconds)
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            row = self.conn.execute(
                "SELECT * FROM claims WHERE operation_id=?", (operation_id,)
            ).fetchone()
            if row is not None and row["lease_until"] > now and row["owner"] != owner:
                self.conn.rollback()
                return None
            fence = (int(row["fence"]) + 1) if row is not None else 1
            self.conn.execute(
                """INSERT INTO claims(operation_id, owner, fence, lease_until)
                   VALUES(?,?,?,?)
                   ON CONFLICT(operation_id) DO UPDATE SET
                     owner=excluded.owner, fence=excluded.fence,
                     lease_until=excluded.lease_until""",
                (operation_id, owner, fence, lease_until),
            )
            self.conn.commit()
            return fence
        except Exception:
            self.conn.rollback()
            raise

    def release_claim(self, operation_id: str, owner: str) -> None:
        # Keep the fence epoch; only expire the lease so the next owner increments it.
        with self.conn:
            self.conn.execute(
                "UPDATE claims SET owner='', lease_until=? WHERE operation_id=? AND owner=?",
                (_now(), operation_id, owner),
            )

    def get_claim(self, operation_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM claims WHERE operation_id=?", (operation_id,)
        ).fetchone()

    # --------------------------------------------------------- verifications
    def record_verification(
        self,
        operation_id: str,
        attempt_id: str | None,
        source: str,
        found: bool,
        evidence: dict[str, Any] | None = None,
    ) -> None:
        with self.conn:
            self.conn.execute(
                """INSERT INTO verifications(
                    operation_id, attempt_id, source, found, evidence_json, created_at
                ) VALUES(?,?,?,?,?,?)""",
                (operation_id, attempt_id, source, 1 if found else 0, json.dumps(evidence or {}), _now()),
            )

    def list_verifications(self, operation_id: str) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT * FROM verifications WHERE operation_id=? ORDER BY verification_id",
                (operation_id,),
            ).fetchall()
        )

    # ------------------------------------------------------------ human queue
    def add_queue(self, operation_id: str, reason: str) -> None:
        with self.conn:
            self.conn.execute(
                """INSERT INTO human_queue(operation_id, reason, created_at)
                   VALUES(?,?,?)
                   ON CONFLICT(operation_id) DO UPDATE SET reason=excluded.reason""",
                (operation_id, reason, _now()),
            )

    def list_queue(self, resolved: bool = False) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT q.*, o.tool, o.entity, o.target, o.amount, o.state "
                "FROM human_queue q JOIN operations o ON o.operation_id=q.operation_id "
                "WHERE q.resolved=? ORDER BY q.created_at",
                (1 if resolved else 0,),
            ).fetchall()
        )

    def resolve_queue(self, operation_id: str, resolution: str) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE human_queue SET resolved=1, resolution=? WHERE operation_id=?",
                (resolution, operation_id),
            )

    # -------------------------------------------------------------- contracts
    def save_contract_draft(self, tool: str, draft: dict[str, Any], provenance: str) -> None:
        with self.conn:
            self.conn.execute(
                """INSERT INTO contracts(tool, draft_json, provenance, created_at)
                   VALUES(?,?,?,?)
                   ON CONFLICT(tool) DO UPDATE SET
                     draft_json=excluded.draft_json,
                     provenance=excluded.provenance,
                     approved=0, approved_by=NULL, approved_at=NULL""",
                (tool, json.dumps(draft), provenance, _now()),
            )

    def get_contract(self, tool: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM contracts WHERE tool=?", (tool,)
        ).fetchone()

    def approve_contract(self, tool: str, approved_by: str) -> sqlite3.Row | None:
        with self.conn:
            self.conn.execute(
                "UPDATE contracts SET approved=1, approved_by=?, approved_at=? WHERE tool=?",
                (approved_by, _now(), tool),
            )
        return self.get_contract(tool)

    def list_contracts(self) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM contracts ORDER BY tool").fetchall())

    # -------------------------------------------------------------- recovery
    def recover_stale(self) -> list[dict[str, str]]:
        """Classify in-flight attempts after a crash.

        No send marker -> ABORTED (safe to retry). Send marker present ->
        UNKNOWN (the action may have happened; verify, never blindly retry).
        """
        rows = self.conn.execute(
            "SELECT * FROM attempts WHERE state IN (?,?)",
            (AttemptState.ATTEMPTING.value, AttemptState.DISPATCHED.value),
        ).fetchall()
        recovered: list[dict[str, str]] = []
        for row in rows:
            new_state = (
                AttemptState.UNKNOWN if row["dispatch_marker"] else AttemptState.ABORTED
            )
            check_attempt_transition(AttemptState(row["state"]), new_state)
            with self.conn:
                self.conn.execute(
                    "UPDATE attempts SET state=?, failure_reason=?, updated_at=? "
                    "WHERE attempt_id=?",
                    (new_state.value, "recovered_after_restart", _now(), row["attempt_id"]),
                )
            recovered.append(
                {"attempt_id": row["attempt_id"], "operation_id": row["operation_id"], "state": new_state.value}
            )
        return recovered
