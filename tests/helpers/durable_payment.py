"""Durable simulated payment service shared across processes (test helper)."""

from __future__ import annotations

import os
import signal
import sqlite3
from datetime import UTC, datetime

from reconcile.models import (
    AdapterResult,
    Intent,
    ReadbackResult,
)


class DurablePaymentAPI:
    name = "refund_payment"
    has_readback = True

    def __init__(self, db_path: str, kill_after_effect: bool = False) -> None:
        self.db_path = str(db_path)
        self.kill_after_effect = kill_after_effect

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS effects ("
            "key TEXT PRIMARY KEY, entity TEXT, target TEXT, amount REAL)"
        )
        return conn

    def effect_count(self) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM effects").fetchone()[0])

    def execute(self, intent: Intent, idempotency_key: str) -> AdapterResult:
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    "INSERT OR IGNORE INTO effects(key, entity, target, amount) "
                    "VALUES(?,?,?,?)",
                    (idempotency_key, intent.entity, intent.target, intent.amount),
                )
        finally:
            conn.close()

        if self.kill_after_effect:
            os.kill(os.getpid(), signal.SIGKILL)

        return AdapterResult(
            success=True,
            effect_id=idempotency_key,
            data={
                "entity": intent.entity,
                "target": intent.target,
                "amount": intent.amount,
            },
        )

    def readback(self, intent: Intent, idempotency_key: str) -> ReadbackResult | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT entity, target, amount FROM effects WHERE key=?",
                (idempotency_key,),
            ).fetchone()
        finally:
            conn.close()
        observed_at = datetime.now(UTC).isoformat()
        if row is None:
            return ReadbackResult(
                found=False,
                data={"observed_at": observed_at},
                observed_at=observed_at,
            )
        return ReadbackResult(
            found=True,
            data={
                "entity": row[0],
                "target": row[1],
                "amount": row[2],
                "observed_at": observed_at,
                "version": 1,
            },
            observed_at=observed_at,
            version=1,
        )
