"""Simulated external services with deterministic fault injection.

Never performs real financial transactions or sends real notifications.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Any

from .models import (
    AdapterResult,
    Intent,
    ProcessInterrupted,
    ReadbackResult,
    TimeoutAfterExecution,
    TimeoutBeforeExecution,
)


class FaultMode(str, Enum):
    OK = "ok"
    TIMEOUT_BEFORE = "timeout_before"
    TIMEOUT_AFTER = "timeout_after"
    CRASH_AFTER = "crash_after"


class FaultInjector:
    """Consumes one fault mode per outbound call, then reverts to OK."""

    def __init__(self, modes: list[FaultMode | str] | None = None) -> None:
        self._modes: list[FaultMode] = [FaultMode(m) for m in (modes or [])]

    def next(self) -> FaultMode:
        if self._modes:
            return self._modes.pop(0)
        return FaultMode.OK

    def schedule(self, mode: FaultMode | str, times: int = 1) -> None:
        self._modes.extend([FaultMode(mode)] * times)

    @property
    def pending(self) -> int:
        return len(self._modes)


class PaymentAPI:
    """Tool A — refund payment. Authoritative readback by idempotency key."""

    name = "refund_payment"
    has_readback = True

    def __init__(
        self,
        native_idempotency: bool = True,
        faults: list[FaultMode | str] | None = None,
        *,
        idempotency_ttl_seconds: float | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.native_idempotency = native_idempotency
        self.faults = FaultInjector(faults)
        self.records: list[dict[str, Any]] = []
        self.calls = 0
        self._seq = 0
        self.idempotency_ttl_seconds = idempotency_ttl_seconds
        self._now_fn = now_fn or (lambda: datetime.now(UTC))

    def _now(self) -> datetime:
        value = self._now_fn()
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def _find_record_by_key(self, key: str) -> dict[str, Any] | None:
        for record in reversed(self.records):
            if record["idempotency_key"] == key:
                return record
        return None

    def _is_replay_expired(self, record: dict[str, Any]) -> bool:
        if record.get("idempotency_expired"):
            return True
        expires_at = record.get("idempotency_expires_at")
        if not expires_at:
            return False
        try:
            expiry = datetime.fromisoformat(str(expires_at))
        except ValueError:
            return True
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        return self._now() >= expiry.astimezone(UTC)

    def _find_by_key(self, key: str) -> dict[str, Any] | None:
        # Replay lookup honors idempotency-key expiry; readback uses the
        # transaction record lookup below and is not erased by key expiry.
        record = self._find_record_by_key(key)
        if record is None or self._is_replay_expired(record):
            return None
        return record

    def expire_idempotency_key(self, key: str) -> bool:
        """Fault/scenario helper: expire provider replay for one key now."""
        record = self._find_record_by_key(key)
        if record is None:
            return False
        record["idempotency_expires_at"] = self._now().isoformat()
        record["idempotency_expired"] = True
        return True

    def execute(self, intent: Intent, idempotency_key: str) -> AdapterResult:
        self.calls += 1
        mode = self.faults.next()
        if mode is FaultMode.TIMEOUT_BEFORE:
            raise TimeoutBeforeExecution("connection reset before dispatch")

        if self.native_idempotency:
            existing = self._find_by_key(idempotency_key)
            if existing is not None:
                return AdapterResult(
                    success=True,
                    effect_id=existing["effect_id"],
                    data={**existing, "replayed": True},
                )

        self._seq += 1
        now = self._now()
        expires_at = (
            now + timedelta(seconds=self.idempotency_ttl_seconds)
            if self.idempotency_ttl_seconds is not None
            else None
        )
        record = {
            "effect_id": f"refund-{self._seq}",
            "idempotency_key": idempotency_key,
            "entity": intent.entity,
            "target": intent.target,
            "amount": intent.amount,
            "status": "succeeded",
            "created_at": now.isoformat(),
            "observed_at": now.isoformat(),
            "version": 1,
            "idempotency_expires_at": expires_at.isoformat() if expires_at else None,
        }
        self.records.append(record)

        if mode is FaultMode.TIMEOUT_AFTER:
            raise TimeoutAfterExecution("refund executed but the response was lost")
        if mode is FaultMode.CRASH_AFTER:
            raise ProcessInterrupted("process crashed after refund commit")
        return AdapterResult(success=True, effect_id=record["effect_id"], data=record)

    def readback(self, intent: Intent, idempotency_key: str) -> ReadbackResult | None:
        observed_at = self._now().isoformat()
        record = self._find_record_by_key(idempotency_key)
        if record is None:
            return ReadbackResult(
                found=False,
                data={"observed_at": observed_at},
                observed_at=observed_at,
            )
        return ReadbackResult(
            found=True,
            data={**record, "observed_at": observed_at},
            observed_at=observed_at,
            version=int(record.get("version", 1)),
        )


class NotificationAPI:
    """Tool B — send notification. Irreversible, no reliable readback."""

    name = "send_external_notification"
    has_readback = False
    native_idempotency = False

    def __init__(self, faults: list[FaultMode | str] | None = None) -> None:
        self.faults = FaultInjector(faults)
        self.records: list[dict[str, Any]] = []
        self.calls = 0
        self._seq = 0

    def execute(self, intent: Intent, idempotency_key: str) -> AdapterResult:
        self.calls += 1
        mode = self.faults.next()
        if mode is FaultMode.TIMEOUT_BEFORE:
            raise TimeoutBeforeExecution("connection reset before dispatch")

        self._seq += 1
        record = {
            "effect_id": f"notification-{self._seq}",
            "idempotency_key": idempotency_key,
            "entity": intent.entity,
            "target": intent.target,
            "status": "sent",
        }
        self.records.append(record)

        if mode is FaultMode.TIMEOUT_AFTER:
            raise TimeoutAfterExecution("notification sent but the response was lost")
        if mode is FaultMode.CRASH_AFTER:
            raise ProcessInterrupted("process crashed after notification send")
        return AdapterResult(success=True, effect_id=record["effect_id"], data=record)

    def readback(self, intent: Intent, idempotency_key: str) -> ReadbackResult | None:
        return None
